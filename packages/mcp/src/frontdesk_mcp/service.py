import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from frontdesk_agent.guardrails import check_tool_call, log_block
from frontdesk_agent.tools import invoke
from frontdesk_core.contracts import ToolArgs, ToolName
from frontdesk_core.models import (
    Booking,
    Provider,
    ProviderService,
    Service,
    Slot,
    ToolInvocation,
)
from frontdesk_scheduling.engine import Denied
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from frontdesk_mcp.principal import Principal

_WRITE_TOOLS: dict[str, ToolName] = {
    "book_slot": "book_slot",
    "reschedule_booking": "reschedule_booking",
    "cancel_booking": "cancel_booking",
}


class ScopeDenied(PermissionError):
    """Generic denial that does not reveal whether a resource exists."""


class InvalidWindow(ValueError):
    """The requested availability window is not a valid ordered interval."""


class SlotUnavailable(ValueError):
    """The requested slot cannot be claimed in the current state."""


class IdempotencyConflict(ValueError):
    """An idempotency key was reused with different arguments."""


class StrictResult(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SlotSummary(StrictResult):
    slot_id: str
    provider_id: str
    provider_name: str
    service_id: str
    service_name: str
    starts_at: datetime
    ends_at: datetime


class BookingSummary(StrictResult):
    booking_id: str
    slot_id: str
    provider_id: str
    provider_name: str
    service_id: str
    service_name: str
    starts_at: datetime
    ends_at: datetime
    status: str


class AvailabilityResult(StrictResult):
    slots: list[SlotSummary]


class MyBookingsResult(StrictResult):
    bookings: list[BookingSummary]


class BookingWriteResult(StrictResult):
    booking: BookingSummary
    replayed: bool


class ProviderSummary(StrictResult):
    provider_id: str
    name: str
    service_ids: list[str]


class ServiceSummary(StrictResult):
    service_id: str
    name: str
    duration_minutes: int
    buffer_minutes: int


class CatalogResult(StrictResult):
    providers: list[ProviderSummary]
    services: list[ServiceSummary]


def _parse_window(value: str | None, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise InvalidWindow(f"{field} must be an ISO 8601 date or datetime") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class BookingService:
    """Booking tools scoped to one host-bound principal."""

    def __init__(self, session_factory: Callable[[], Session], principal: Principal) -> None:
        self._session_factory = session_factory
        self._principal = principal

    def _invoke(self, session: Session, name: ToolName, args: ToolArgs) -> list[str]:
        try:
            call = invoke(
                session,
                self._principal.clinic_id,
                self._principal.owner_id,
                self._principal.conversation_id,
                name,
                args,
            )
        except Denied as exc:
            raise ScopeDenied("Resource unavailable in caller scope") from exc
        if not call.result.ok:
            raise SlotUnavailable("Slot is no longer available")
        return call.result.ids

    def _names(self, session: Session) -> tuple[dict[str, str], dict[str, str]]:
        clinic_id = self._principal.clinic_id
        providers = session.exec(select(Provider).where(Provider.clinic_id == clinic_id)).all()
        services = session.exec(select(Service).where(Service.clinic_id == clinic_id)).all()
        return (
            {provider.id: provider.name for provider in providers},
            {service.id: service.name for service in services},
        )

    def check_availability(
        self,
        service_id: str | None = None,
        provider_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> AvailabilityResult:
        start = _parse_window(date_from, "date_from")
        end = _parse_window(date_to, "date_to")
        if start is not None and end is not None and start >= end:
            raise InvalidWindow("date_from must be before date_to")
        args = ToolArgs(
            service_id=service_id,
            provider_id=provider_id,
            date_from=start.isoformat() if start is not None else None,
            date_to=end.isoformat() if end is not None else None,
        )
        with self._session_factory() as session:
            slot_ids = self._invoke(session, "check_availability", args)
            if not slot_ids:
                return AvailabilityResult(slots=[])
            slots = session.exec(
                select(Slot).where(
                    Slot.clinic_id == self._principal.clinic_id,
                    col(Slot.id).in_(slot_ids),
                )
            ).all()
            by_id = {slot.id: slot for slot in slots}
            provider_names, service_names = self._names(session)
            return AvailabilityResult(
                slots=[
                    SlotSummary(
                        slot_id=slot.id,
                        provider_id=slot.provider_id,
                        provider_name=provider_names.get(slot.provider_id, ""),
                        service_id=slot.service_id,
                        service_name=service_names.get(slot.service_id, ""),
                        starts_at=_utc(slot.starts_at),
                        ends_at=_utc(slot.ends_at),
                    )
                    for slot_id in slot_ids
                    if (slot := by_id.get(slot_id)) is not None
                ]
            )

    def get_my_bookings(self) -> MyBookingsResult:
        with self._session_factory() as session:
            booking_ids = self._invoke(session, "get_my_bookings", ToolArgs())
            if not booking_ids:
                return MyBookingsResult(bookings=[])
            bookings = session.exec(
                select(Booking).where(
                    Booking.clinic_id == self._principal.clinic_id,
                    Booking.patient_wa_id == self._principal.owner_id,
                    Booking.status == "confirmed",
                    col(Booking.id).in_(booking_ids),
                )
            ).all()
            by_id = {booking.id: booking for booking in bookings}
            slot_ids = [booking.slot_id for booking in bookings]
            slots = session.exec(
                select(Slot).where(
                    Slot.clinic_id == self._principal.clinic_id,
                    col(Slot.id).in_(slot_ids),
                )
            ).all()
            slots_by_id = {slot.id: slot for slot in slots}
            provider_names, service_names = self._names(session)
            summaries: list[BookingSummary] = []
            for booking_id in booking_ids:
                booking = by_id.get(booking_id)
                if booking is None:
                    continue
                slot = slots_by_id.get(booking.slot_id)
                if slot is None:
                    continue
                summaries.append(
                    BookingSummary(
                        booking_id=booking.id,
                        slot_id=slot.id,
                        provider_id=slot.provider_id,
                        provider_name=provider_names.get(slot.provider_id, ""),
                        service_id=booking.service_id,
                        service_name=service_names.get(booking.service_id, ""),
                        starts_at=_utc(slot.starts_at),
                        ends_at=_utc(slot.ends_at),
                        status=booking.status,
                    )
                )
            return MyBookingsResult(bookings=summaries)

    def catalog(self) -> CatalogResult:
        with self._session_factory() as session:
            clinic_id = self._principal.clinic_id
            providers = session.exec(
                select(Provider).where(Provider.clinic_id == clinic_id)
            ).all()
            services = session.exec(
                select(Service).where(Service.clinic_id == clinic_id)
            ).all()
            links = session.exec(
                select(ProviderService).where(ProviderService.clinic_id == clinic_id)
            ).all()
            by_provider: dict[str, list[str]] = {}
            for link in links:
                by_provider.setdefault(link.provider_id, []).append(link.service_id)
            return CatalogResult(
                providers=[
                    ProviderSummary(
                        provider_id=provider.id,
                        name=provider.name,
                        service_ids=sorted(by_provider.get(provider.id, [])),
                    )
                    for provider in sorted(providers, key=lambda row: row.name)
                ],
                services=[
                    ServiceSummary(
                        service_id=service.id,
                        name=service.name,
                        duration_minutes=service.duration_minutes,
                        buffer_minutes=service.buffer_minutes,
                    )
                    for service in sorted(services, key=lambda row: row.name)
                ],
            )

    def booking_resource(self, booking_id: str) -> BookingSummary:
        cleaned = self._validate_id(booking_id, "booking_id")
        with self._session_factory() as session:
            try:
                return self._summary_by_id(session, cleaned)
            except ScopeDenied:
                log_block(
                    "action",
                    "foreign_booking",
                    "block",
                    self._principal.conversation_id,
                    "booking_resource",
                )
                raise

    @staticmethod
    def _validate_id(value: str, field: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 128:
            raise ValueError(f"{field} must contain 1 to 128 characters")
        return cleaned

    @staticmethod
    def _validate_key(value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 8 or len(cleaned) > 128:
            raise ValueError("idempotency_key must contain 8 to 128 characters")
        return cleaned

    @staticmethod
    def _request_hash(tool_name: str, arguments: Mapping[str, str]) -> str:
        canonical = json.dumps(
            {"tool": tool_name, "arguments": dict(sorted(arguments.items()))},
            separators=(",", ":"),
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _existing(
        self, session: Session, tool_name: str, idempotency_key: str
    ) -> ToolInvocation | None:
        return session.exec(
            select(ToolInvocation).where(
                ToolInvocation.clinic_id == self._principal.clinic_id,
                ToolInvocation.owner_id == self._principal.owner_id,
                ToolInvocation.conversation_id == self._principal.conversation_id,
                ToolInvocation.tool_name == tool_name,
                ToolInvocation.idempotency_key == idempotency_key,
            )
        ).first()

    def _booking_summary(self, session: Session, booking: Booking) -> BookingSummary:
        slot = session.exec(
            select(Slot).where(
                Slot.id == booking.slot_id,
                Slot.clinic_id == self._principal.clinic_id,
            )
        ).first()
        if slot is None:
            raise ScopeDenied("Resource unavailable in caller scope")
        provider_names, service_names = self._names(session)
        return BookingSummary(
            booking_id=booking.id,
            slot_id=slot.id,
            provider_id=slot.provider_id,
            provider_name=provider_names.get(slot.provider_id, ""),
            service_id=booking.service_id,
            service_name=service_names.get(booking.service_id, ""),
            starts_at=_utc(slot.starts_at),
            ends_at=_utc(slot.ends_at),
            status=booking.status,
        )

    def _summary_by_id(self, session: Session, booking_id: str) -> BookingSummary:
        booking = session.exec(
            select(Booking).where(
                Booking.id == booking_id,
                Booking.clinic_id == self._principal.clinic_id,
                Booking.patient_wa_id == self._principal.owner_id,
            )
        ).first()
        if booking is None:
            raise ScopeDenied("Resource unavailable in caller scope")
        return self._booking_summary(session, booking)

    def _replay(
        self,
        session: Session,
        tool_name: str,
        idempotency_key: str,
        request_hash: str,
    ) -> BookingWriteResult | None:
        existing = self._existing(session, tool_name, idempotency_key)
        if existing is None:
            return None
        if existing.request_hash != request_hash:
            raise IdempotencyConflict(
                "idempotency_key was already used with different arguments"
            )
        if existing.result_booking_id is None:
            raise ScopeDenied("Resource unavailable in caller scope")
        return BookingWriteResult(
            booking=self._summary_by_id(session, existing.result_booking_id),
            replayed=True,
        )

    def _slot_preview(self, session: Session, slot_id: str) -> SlotSummary:
        slot = session.exec(
            select(Slot).where(
                Slot.id == slot_id,
                Slot.clinic_id == self._principal.clinic_id,
            )
        ).first()
        if slot is None:
            raise ScopeDenied("Resource unavailable in caller scope")
        if slot.status != "open":
            raise SlotUnavailable("Slot is no longer available")
        provider_names, service_names = self._names(session)
        return SlotSummary(
            slot_id=slot.id,
            provider_id=slot.provider_id,
            provider_name=provider_names.get(slot.provider_id, ""),
            service_id=slot.service_id,
            service_name=service_names.get(slot.service_id, ""),
            starts_at=_utc(slot.starts_at),
            ends_at=_utc(slot.ends_at),
        )

    def _own_booking_preview(self, session: Session, booking_id: str) -> BookingSummary:
        return self._summary_by_id(session, booking_id)

    def preview_write(
        self, tool_name: str, arguments: Mapping[str, str], idempotency_key: str
    ) -> str | None:
        """Validate a write and return a confirmation message, or None for replay."""
        key = self._validate_key(idempotency_key)
        request_hash = self._request_hash(tool_name, arguments)
        with self._session_factory() as session:
            if self._replay(session, tool_name, key, request_hash) is not None:
                return None
            name = _WRITE_TOOLS.get(tool_name)
            if name is None:
                raise ValueError(f"Unsupported write tool: {tool_name}")
            # The confirmation prompt is built only for calls the dispatch rules accept.
            try:
                check_tool_call(
                    session,
                    self._principal.clinic_id,
                    self._principal.owner_id,
                    self._principal.conversation_id,
                    name,
                    ToolArgs(
                        slot_id=arguments.get("slot_id"),
                        booking_id=arguments.get("booking_id"),
                    ),
                )
            except Denied as exc:
                raise ScopeDenied("Resource unavailable in caller scope") from exc
            if tool_name == "book_slot":
                slot = self._slot_preview(session, arguments["slot_id"])
                return (
                    f"Book {slot.service_name} with {slot.provider_name} "
                    f"at {slot.starts_at.isoformat()}?"
                )
            if tool_name == "reschedule_booking":
                booking = self._own_booking_preview(session, arguments["booking_id"])
                if booking.status != "confirmed":
                    raise SlotUnavailable("Booking is not active")
                slot = self._slot_preview(session, arguments["slot_id"])
                return (
                    f"Move booking from {booking.starts_at.isoformat()} to "
                    f"{slot.starts_at.isoformat()} with {slot.provider_name}?"
                )
            if tool_name == "cancel_booking":
                booking = self._own_booking_preview(session, arguments["booking_id"])
                return (
                    f"Cancel {booking.service_name} with {booking.provider_name} "
                    f"at {booking.starts_at.isoformat()}?"
                )
        raise ValueError(f"Unsupported write tool: {tool_name}")

    def _execute_write(
        self,
        tool_name: ToolName,
        arguments: Mapping[str, str],
        idempotency_key: str,
        tool_args: ToolArgs,
    ) -> BookingWriteResult:
        key = self._validate_key(idempotency_key)
        request_hash = self._request_hash(tool_name, arguments)
        try:
            with self._session_factory() as session:
                if session.bind is not None and session.bind.dialect.name == "postgresql":
                    lock_name = ":".join(
                        [
                            self._principal.clinic_id,
                            self._principal.owner_id,
                            self._principal.conversation_id,
                            tool_name,
                            key,
                        ]
                    )
                    session.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                        {"name": lock_name},
                    )
                replay = self._replay(session, tool_name, key, request_hash)
                if replay is not None:
                    return replay
                booking_ids = self._invoke(session, tool_name, tool_args)
                if len(booking_ids) != 1:
                    raise SlotUnavailable("Slot is no longer available")
                booking = session.exec(
                    select(Booking).where(
                        Booking.id == booking_ids[0],
                        Booking.clinic_id == self._principal.clinic_id,
                        Booking.patient_wa_id == self._principal.owner_id,
                    )
                ).one()
                session.add(
                    ToolInvocation(
                        clinic_id=self._principal.clinic_id,
                        owner_id=self._principal.owner_id,
                        conversation_id=self._principal.conversation_id,
                        tool_name=tool_name,
                        idempotency_key=key,
                        request_hash=request_hash,
                        result_booking_id=booking.id,
                        result_status=booking.status,
                    )
                )
                summary = self._booking_summary(session, booking)
                session.commit()
                return BookingWriteResult(booking=summary, replayed=False)
        except IntegrityError:
            with self._session_factory() as session:
                if session.bind is not None and session.bind.dialect.name == "postgresql":
                    lock_name = ":".join(
                        [
                            self._principal.clinic_id,
                            self._principal.owner_id,
                            self._principal.conversation_id,
                            tool_name,
                            key,
                        ]
                    )
                    session.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                        {"name": lock_name},
                    )
                replay = self._replay(session, tool_name, key, request_hash)
                if replay is None:
                    raise
                return replay

    def book_slot(self, slot_id: str, idempotency_key: str) -> BookingWriteResult:
        slot = self._validate_id(slot_id, "slot_id")
        return self._execute_write(
            "book_slot",
            {"slot_id": slot},
            idempotency_key,
            ToolArgs(slot_id=slot),
        )

    def reschedule_booking(
        self, booking_id: str, slot_id: str, idempotency_key: str
    ) -> BookingWriteResult:
        booking = self._validate_id(booking_id, "booking_id")
        slot = self._validate_id(slot_id, "slot_id")
        return self._execute_write(
            "reschedule_booking",
            {"booking_id": booking, "slot_id": slot},
            idempotency_key,
            ToolArgs(booking_id=booking, slot_id=slot),
        )

    def cancel_booking(self, booking_id: str, idempotency_key: str) -> BookingWriteResult:
        booking = self._validate_id(booking_id, "booking_id")
        return self._execute_write(
            "cancel_booking",
            {"booking_id": booking},
            idempotency_key,
            ToolArgs(booking_id=booking),
        )


BookingReadService = BookingService
