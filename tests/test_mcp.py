from dataclasses import dataclass
from datetime import timedelta

import pytest
from frontdesk_core.contracts import now
from frontdesk_core.models import (
    Booking,
    Clinic,
    Conversation,
    Provider,
    ProviderService,
    Service,
    Slot,
    ToolInvocation,
)
from frontdesk_mcp.principal import Principal
from frontdesk_mcp.server import create_server
from frontdesk_mcp.service import (
    BookingService,
    IdempotencyConflict,
    InvalidWindow,
    ScopeDenied,
    SlotUnavailable,
)
from mcp import Client
from mcp.client import ClientRequestContext
from mcp.types import ElicitRequestParams, ElicitResult
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select


@dataclass
class SeededClinic:
    clinic: Clinic
    provider: Provider
    service: Service
    open_slot: Slot
    reschedule_slot: Slot
    booking: Booking
    conversation: Conversation


def seed_clinic(session: Session, label: str, owner: str) -> SeededClinic:
    clinic = Clinic(name=f"{label} clinic", whatsapp_phone_number_id=f"phone-{label}")
    session.add(clinic)
    session.flush()
    provider = Provider(clinic_id=clinic.id, name=f"{label} provider")
    service = Service(clinic_id=clinic.id, name=f"{label} service")
    session.add(provider)
    session.add(service)
    session.flush()
    session.add(
        ProviderService(clinic_id=clinic.id, provider_id=provider.id, service_id=service.id)
    )
    start = now() + timedelta(days=2)
    open_slot = Slot(
        clinic_id=clinic.id,
        provider_id=provider.id,
        service_id=service.id,
        starts_at=start,
        ends_at=start + timedelta(minutes=30),
    )
    reschedule_slot = Slot(
        clinic_id=clinic.id,
        provider_id=provider.id,
        service_id=service.id,
        starts_at=start + timedelta(hours=2),
        ends_at=start + timedelta(hours=2, minutes=30),
    )
    booked_slot = Slot(
        clinic_id=clinic.id,
        provider_id=provider.id,
        service_id=service.id,
        starts_at=start + timedelta(hours=1),
        ends_at=start + timedelta(hours=1, minutes=30),
        status="booked",
    )
    conversation = Conversation(clinic_id=clinic.id, wa_id=owner)
    session.add(open_slot)
    session.add(reschedule_slot)
    session.add(booked_slot)
    session.add(conversation)
    session.flush()
    booking = Booking(
        clinic_id=clinic.id,
        slot_id=booked_slot.id,
        patient_wa_id=owner,
        service_id=service.id,
    )
    session.add(booking)
    session.commit()
    for row in [clinic, provider, service, open_slot, reschedule_slot, booking, conversation]:
        session.refresh(row)
        session.expunge(row)
    return SeededClinic(
        clinic, provider, service, open_slot, reschedule_slot, booking, conversation
    )


@pytest.fixture
def mcp_world():
    database = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(database)
    with Session(database) as session:
        first = seed_clinic(session, "First", "owner-1")
        second = seed_clinic(session, "Second", "owner-1")
    principal = Principal(first.clinic.id, "owner-1", first.conversation.id)
    service = BookingService(lambda: Session(database), principal)
    return database, first, second, principal, service


def test_principal_comes_from_environment() -> None:
    principal = Principal.from_env(
        {
            "FRONTDESK_MCP_CLINIC_ID": " clinic ",
            "FRONTDESK_MCP_OWNER_ID": "owner",
            "FRONTDESK_MCP_CONVERSATION_ID": "conversation",
        }
    )
    assert principal == Principal("clinic", "owner", "conversation")
    with pytest.raises(ValueError, match="FRONTDESK_MCP_OWNER_ID"):
        Principal.from_env({"FRONTDESK_MCP_CLINIC_ID": "clinic"})


def test_availability_and_bookings_stay_in_principal_scope(mcp_world) -> None:
    _, first, second, _, service = mcp_world
    availability = service.check_availability()
    assert [slot.slot_id for slot in availability.slots] == [
        first.open_slot.id,
        first.reschedule_slot.id,
    ]
    assert availability.slots[0].provider_name == "First provider"
    assert availability.slots[0].starts_at.tzinfo is not None

    bookings = service.get_my_bookings()
    assert [booking.booking_id for booking in bookings.bookings] == [first.booking.id]
    assert second.booking.id not in [booking.booking_id for booking in bookings.bookings]


def test_availability_filters_and_window_validation(mcp_world) -> None:
    _, first, _, _, service = mcp_world
    filtered = service.check_availability(
        service_id=first.service.id,
        provider_id=first.provider.id,
        date_from=(now() + timedelta(days=1)).isoformat(),
        date_to=(now() + timedelta(days=3)).isoformat(),
    )
    assert len(filtered.slots) == 2
    with pytest.raises(InvalidWindow, match="date_from must be before date_to"):
        service.check_availability(date_from="2026-12-10", date_to="2026-12-09")
    with pytest.raises(InvalidWindow, match="ISO 8601"):
        service.check_availability(date_from="next week")


def test_cross_tenant_and_wrong_principal_are_denied(mcp_world) -> None:
    database, first, second, _, service = mcp_world
    with pytest.raises(ScopeDenied, match="Resource unavailable in caller scope"):
        service.check_availability(service_id=second.service.id)
    with pytest.raises(ScopeDenied, match="Resource unavailable in caller scope"):
        service.check_availability(provider_id=second.provider.id)

    wrong_owner = BookingService(
        lambda: Session(database),
        Principal(first.clinic.id, "owner-2", first.conversation.id),
    )
    with pytest.raises(ScopeDenied, match="Resource unavailable in caller scope"):
        wrong_owner.get_my_bookings()


async def test_protocol_exposes_only_read_only_scoped_tools(mcp_world) -> None:
    _, first, _, _, service = mcp_world
    async with Client(create_server(service), raise_exceptions=True) as client:
        listed = await client.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        assert set(tools) == {"check_availability", "get_my_bookings"}
        for tool in tools.values():
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.open_world_hint is False
            properties = tool.input_schema.get("properties", {})
            assert not {
                "clinic_id",
                "owner_id",
                "conversation_id",
                "patient_wa_id",
            }.intersection(properties)

        availability = await client.call_tool("check_availability", {})
        assert availability.is_error is False
        assert availability.structured_content is not None
        assert availability.structured_content["slots"][0]["slot_id"] == first.open_slot.id

        bookings = await client.call_tool("get_my_bookings", {})
        assert bookings.is_error is False
        assert bookings.structured_content is not None
        assert bookings.structured_content["bookings"][0]["booking_id"] == first.booking.id

        injected_identity = await client.call_tool(
            "check_availability", {"clinic_id": "another-clinic"}
        )
        assert injected_identity.is_error is False
        assert injected_identity.structured_content is not None
        assert (
            injected_identity.structured_content["slots"][0]["slot_id"] == first.open_slot.id
        )


def test_write_tools_are_idempotent_and_audited(mcp_world) -> None:
    database, first, second, _, service = mcp_world
    booked = service.book_slot(first.open_slot.id, "book-key-0001")
    replay = service.book_slot(first.open_slot.id, "book-key-0001")
    assert booked.replayed is False
    assert replay.replayed is True
    assert replay.booking.booking_id == booked.booking.booking_id

    with pytest.raises(IdempotencyConflict, match="different arguments"):
        service.book_slot(first.reschedule_slot.id, "book-key-0001")
    with pytest.raises(ScopeDenied, match="Resource unavailable in caller scope"):
        service.book_slot(second.open_slot.id, "book-key-0002")
    with pytest.raises(SlotUnavailable, match="no longer available"):
        service.book_slot(first.open_slot.id, "book-key-0003")

    moved = service.reschedule_booking(
        booked.booking.booking_id, first.reschedule_slot.id, "move-key-0001"
    )
    assert moved.booking.slot_id == first.reschedule_slot.id
    cancelled = service.cancel_booking(moved.booking.booking_id, "cancel-key-0001")
    cancel_replay = service.cancel_booking(moved.booking.booking_id, "cancel-key-0001")
    assert cancelled.booking.status == "cancelled"
    assert cancel_replay.replayed is True

    with Session(database) as session:
        invocations = session.exec(select(ToolInvocation)).all()
    assert [row.tool_name for row in invocations] == [
        "book_slot",
        "reschedule_booking",
        "cancel_booking",
    ]
    assert all(len(row.request_hash) == 64 for row in invocations)


async def test_protocol_write_requires_confirmation(mcp_world) -> None:
    _, first, _, _, service = mcp_world
    answers = iter([False, True])

    async def confirm(
        context: ClientRequestContext, params: ElicitRequestParams
    ) -> ElicitResult:
        return ElicitResult(action="accept", content={"ok": next(answers)})

    async with Client(
        create_server(service, enable_writes=True),
        raise_exceptions=True,
        elicitation_callback=confirm,
    ) as client:
        listed = await client.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        assert set(tools) == {
            "check_availability",
            "get_my_bookings",
            "book_slot",
            "reschedule_booking",
            "cancel_booking",
        }
        assert tools["book_slot"].annotations is not None
        assert tools["book_slot"].annotations.read_only_hint is False
        assert tools["book_slot"].annotations.idempotent_hint is True
        assert tools["cancel_booking"].annotations is not None
        assert tools["cancel_booking"].annotations.destructive_hint is True
        assert "confirm" not in tools["book_slot"].input_schema.get("properties", {})

        declined = await client.call_tool(
            "book_slot",
            {"slot_id": first.open_slot.id, "idempotency_key": "protocol-book-1"},
        )
        assert declined.structured_content is not None
        assert declined.structured_content["outcome"] == "declined"
        assert service.check_availability().slots[0].slot_id == first.open_slot.id

        accepted = await client.call_tool(
            "book_slot",
            {"slot_id": first.open_slot.id, "idempotency_key": "protocol-book-1"},
        )
        assert accepted.structured_content is not None
        assert accepted.structured_content["outcome"] == "completed"
        assert accepted.structured_content["replayed"] is False

        replay = await client.call_tool(
            "book_slot",
            {"slot_id": first.open_slot.id, "idempotency_key": "protocol-book-1"},
        )
        assert replay.structured_content is not None
        assert replay.structured_content["outcome"] == "completed"
        assert replay.structured_content["replayed"] is True


def test_postgres_concurrent_same_key_replays_once(db, clinic) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    clinic_row, _, _, slots, conversation = clinic
    principal = Principal(clinic_row.id, conversation.wa_id, conversation.id)
    barrier = Barrier(2)

    def book() -> object:
        service = BookingService(lambda: Session(db), principal)
        barrier.wait(timeout=10)
        return service.book_slot(slots[0].id, "postgres-same-key-1")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=30) for future in [pool.submit(book), pool.submit(book)]]

    assert results[0].booking.booking_id == results[1].booking.booking_id
    assert sorted(result.replayed for result in results) == [False, True]
    with Session(db) as session:
        invocations = session.exec(
            select(ToolInvocation).where(
                ToolInvocation.clinic_id == clinic_row.id,
                ToolInvocation.idempotency_key == "postgres-same-key-1",
            )
        ).all()
        bookings = session.exec(
            select(Booking).where(
                Booking.clinic_id == clinic_row.id,
                Booking.slot_id == slots[0].id,
                Booking.status == "confirmed",
            )
        ).all()
    assert len(invocations) == 1
    assert len(bookings) == 1


def test_postgres_concurrent_different_keys_claim_once(db, clinic) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    clinic_row, _, _, slots, conversation = clinic
    principal = Principal(clinic_row.id, conversation.wa_id, conversation.id)
    barrier = Barrier(2)

    def book(key: str) -> str:
        service = BookingService(lambda: Session(db), principal)
        barrier.wait(timeout=10)
        try:
            service.book_slot(slots[0].id, key)
        except SlotUnavailable:
            return "unavailable"
        return "booked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            future.result(timeout=30)
            for future in [
                pool.submit(book, "postgres-key-0001"),
                pool.submit(book, "postgres-key-0002"),
            ]
        ]

    assert sorted(results) == ["booked", "unavailable"]
    with Session(db) as session:
        bookings = session.exec(
            select(Booking).where(
                Booking.clinic_id == clinic_row.id,
                Booking.slot_id == slots[0].id,
                Booking.status == "confirmed",
            )
        ).all()
    assert len(bookings) == 1


async def test_protocol_resources_and_prompt_stay_scoped(mcp_world) -> None:
    _, first, second, _, service = mcp_world
    catalog = service.catalog()
    assert [provider.name for provider in catalog.providers] == ["First provider"]
    assert catalog.providers[0].service_ids == [first.service.id]
    assert [item.name for item in catalog.services] == ["First service"]
    with pytest.raises(ScopeDenied, match="Resource unavailable in caller scope"):
        service.booking_resource(second.booking.id)

    async with Client(create_server(service), raise_exceptions=True) as client:
        resources = await client.list_resources()
        assert [str(resource.uri) for resource in resources.resources] == [
            "frontdesk://clinic/catalog",
            "frontdesk://me/bookings",
        ]
        templates = await client.list_resource_templates()
        assert [template.uri_template for template in templates.resource_templates] == [
            "frontdesk://me/bookings/{booking_id}"
        ]
        catalog_resource = await client.read_resource("frontdesk://clinic/catalog")
        assert "First provider" in catalog_resource.contents[0].text
        assert "Second provider" not in catalog_resource.contents[0].text
        booking_resource = await client.read_resource(
            f"frontdesk://me/bookings/{first.booking.id}"
        )
        assert first.booking.id in booking_resource.contents[0].text

        prompts = await client.list_prompts()
        assert [prompt.name for prompt in prompts.prompts] == ["plan_booking"]
        prompt = await client.get_prompt(
            "plan_booking",
            {"service_name": "First service", "preferred_time": "morning"},
        )
        text = prompt.messages[0].content.text
        assert "frontdesk://clinic/catalog" in text
        assert "check_availability" in text
        assert "idempotency key" in text
