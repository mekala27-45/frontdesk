import os
from typing import Annotated, Literal

from frontdesk_core.db import engine
from mcp.server import MCPServer
from mcp.server.mcpserver import (
    AcceptedElicitation,
    CancelledElicitation,
    DeclinedElicitation,
    Elicit,
    ElicitationResult,
    Resolve,
)
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlmodel import Session

from frontdesk_mcp.principal import Principal
from frontdesk_mcp.service import (
    AvailabilityResult,
    BookingService,
    BookingSummary,
    BookingWriteResult,
    MyBookingsResult,
)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
DESTRUCTIVE_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=False,
)
IdArg = Annotated[str | None, Field(default=None, max_length=128)]
RequiredIdArg = Annotated[str, Field(min_length=1, max_length=128)]
KeyArg = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        description="Unique key for this exact write request. Reuse it only for retries.",
    ),
]
DateArg = Annotated[str | None, Field(default=None, max_length=64)]


class Confirm(BaseModel):
    ok: bool = Field(description="Confirm this booking change.")


class WriteOutcome(BaseModel):
    outcome: Literal["completed", "declined", "cancelled"]
    booking: BookingSummary | None = None
    replayed: bool = False


def _outcome(
    confirm: ElicitationResult[Confirm], result: BookingWriteResult | None
) -> WriteOutcome:
    match confirm:
        case AcceptedElicitation(data=Confirm(ok=True)):
            if result is None:
                raise RuntimeError("Confirmed write did not execute")
            return WriteOutcome(
                outcome="completed", booking=result.booking, replayed=result.replayed
            )
        case AcceptedElicitation():
            return WriteOutcome(outcome="declined")
        case DeclinedElicitation():
            return WriteOutcome(outcome="declined")
        case CancelledElicitation():
            return WriteOutcome(outcome="cancelled")


def create_server(service: BookingService, *, enable_writes: bool = False) -> MCPServer:
    server = MCPServer(
        "frontdesk",
        instructions=(
            "Clinic booking tools. Caller identity is bound by the host process. "
            "Never ask the user for clinic, owner, or conversation identifiers. "
            "Write tools require user confirmation and an idempotency key."
        ),
    )

    @server.tool(title="Check availability", annotations=READ_ONLY)
    def check_availability(
        service_id: IdArg = None,
        provider_id: IdArg = None,
        date_from: DateArg = None,
        date_to: DateArg = None,
    ) -> AvailabilityResult:
        """List open appointment slots in the caller clinic and booking window."""
        return service.check_availability(
            service_id=service_id,
            provider_id=provider_id,
            date_from=date_from,
            date_to=date_to,
        )

    @server.tool(title="Get my bookings", annotations=READ_ONLY)
    def get_my_bookings() -> MyBookingsResult:
        """List confirmed bookings owned by the caller."""
        return service.get_my_bookings()

    @server.resource(
        "frontdesk://clinic/catalog",
        name="clinic_catalog",
        title="Clinic catalog",
        mime_type="application/json",
    )
    def clinic_catalog() -> dict[str, object]:
        """Providers and services in the caller clinic."""
        return service.catalog().model_dump(mode="json")

    @server.resource(
        "frontdesk://me/bookings",
        name="my_bookings",
        title="My bookings",
        mime_type="application/json",
    )
    def my_bookings() -> dict[str, object]:
        """Confirmed bookings owned by the caller."""
        return service.get_my_bookings().model_dump(mode="json")

    @server.resource(
        "frontdesk://me/bookings/{booking_id}",
        name="my_booking",
        title="My booking",
        mime_type="application/json",
    )
    def my_booking(booking_id: str) -> dict[str, object]:
        """One booking owned by the caller."""
        return service.booking_resource(booking_id).model_dump(mode="json")

    @server.prompt(title="Plan a booking")
    def plan_booking(service_name: str = "", preferred_time: str = "") -> str:
        """Plan a booking with scoped catalog, availability, and confirmation."""
        service_line = service_name.strip() or "the requested service"
        time_line = preferred_time.strip() or "the preferred time"
        return (
            f"Plan a booking for {service_line} around {time_line}. "
            "Read frontdesk://clinic/catalog first. "
            "Then call check_availability with matching service and provider identifiers. "
            "Never ask for clinic, owner, or conversation identifiers. "
            "Present open slots with provider, service, and start time. "
            "Use book_slot only after the user picks a slot. "
            "Create one idempotency key for that exact request and reuse it only for retries. "
            "The write tool will ask the user to confirm before any booking change."
        )

    if not enable_writes:
        return server

    async def confirm_book(
        slot_id: str, idempotency_key: str
    ) -> Confirm | Elicit[Confirm]:
        message = service.preview_write(
            "book_slot", {"slot_id": slot_id}, idempotency_key
        )
        if message is None:
            return Confirm(ok=True)
        return Elicit(message, Confirm)

    async def confirm_reschedule(
        booking_id: str, slot_id: str, idempotency_key: str
    ) -> Confirm | Elicit[Confirm]:
        message = service.preview_write(
            "reschedule_booking",
            {"booking_id": booking_id, "slot_id": slot_id},
            idempotency_key,
        )
        if message is None:
            return Confirm(ok=True)
        return Elicit(message, Confirm)

    async def confirm_cancel(
        booking_id: str, idempotency_key: str
    ) -> Confirm | Elicit[Confirm]:
        message = service.preview_write(
            "cancel_booking", {"booking_id": booking_id}, idempotency_key
        )
        if message is None:
            return Confirm(ok=True)
        return Elicit(message, Confirm)

    @server.tool(title="Book slot", annotations=WRITE)
    async def book_slot(
        slot_id: RequiredIdArg,
        idempotency_key: KeyArg,
        confirm: Annotated[ElicitationResult[Confirm], Resolve(confirm_book)],
    ) -> WriteOutcome:
        """Book one open slot after user confirmation."""
        result = None
        if isinstance(confirm, AcceptedElicitation) and confirm.data.ok:
            result = service.book_slot(slot_id, idempotency_key)
        return _outcome(confirm, result)

    @server.tool(title="Reschedule booking", annotations=WRITE)
    async def reschedule_booking(
        booking_id: RequiredIdArg,
        slot_id: RequiredIdArg,
        idempotency_key: KeyArg,
        confirm: Annotated[ElicitationResult[Confirm], Resolve(confirm_reschedule)],
    ) -> WriteOutcome:
        """Move one owned booking to an open slot after user confirmation."""
        result = None
        if isinstance(confirm, AcceptedElicitation) and confirm.data.ok:
            result = service.reschedule_booking(booking_id, slot_id, idempotency_key)
        return _outcome(confirm, result)

    @server.tool(title="Cancel booking", annotations=DESTRUCTIVE_WRITE)
    async def cancel_booking(
        booking_id: RequiredIdArg,
        idempotency_key: KeyArg,
        confirm: Annotated[ElicitationResult[Confirm], Resolve(confirm_cancel)],
    ) -> WriteOutcome:
        """Cancel one owned booking after user confirmation."""
        result = None
        if isinstance(confirm, AcceptedElicitation) and confirm.data.ok:
            result = service.cancel_booking(booking_id, idempotency_key)
        return _outcome(confirm, result)

    return server


def main() -> None:
    principal = Principal.from_env()
    database = engine()
    service = BookingService(lambda: Session(database), principal)
    enable_writes = os.getenv("FRONTDESK_MCP_ENABLE_WRITES", "").strip() == "1"
    create_server(service, enable_writes=enable_writes).run()


if __name__ == "__main__":
    main()
