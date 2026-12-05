import asyncio
import json
from datetime import timedelta

from frontdesk_core.contracts import now
from frontdesk_core.models import (
    Booking,
    Clinic,
    Conversation,
    Provider,
    ProviderService,
    Service,
    Slot,
)
from frontdesk_mcp.principal import Principal
from frontdesk_mcp.server import create_server
from frontdesk_mcp.service import BookingService
from mcp import Client
from mcp.client import ClientRequestContext
from mcp.types import ElicitRequestParams, ElicitResult
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


def build_demo_service() -> BookingService:
    database = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(database)
    with Session(database) as session:
        clinic = Clinic(name="Fictional demo clinic", whatsapp_phone_number_id="mcp-demo")
        session.add(clinic)
        session.flush()
        provider = Provider(clinic_id=clinic.id, name="Avery Lane")
        service = Service(clinic_id=clinic.id, name="Routine visit")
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
        booked_slot = Slot(
            clinic_id=clinic.id,
            provider_id=provider.id,
            service_id=service.id,
            starts_at=start + timedelta(hours=1),
            ends_at=start + timedelta(hours=1, minutes=30),
            status="booked",
        )
        conversation = Conversation(clinic_id=clinic.id, wa_id="demo-owner")
        session.add(open_slot)
        session.add(booked_slot)
        session.add(conversation)
        session.flush()
        session.add(
            Booking(
                clinic_id=clinic.id,
                slot_id=booked_slot.id,
                patient_wa_id="demo-owner",
                service_id=service.id,
            )
        )
        session.commit()
        principal = Principal(
            clinic_id=clinic.id,
            owner_id="demo-owner",
            conversation_id=conversation.id,
        )
    return BookingService(lambda: Session(database), principal)


async def confirm_demo(
    context: ClientRequestContext, params: ElicitRequestParams
) -> ElicitResult:
    return ElicitResult(action="accept", content={"ok": True})


async def run_demo() -> None:
    server = create_server(build_demo_service(), enable_writes=True)
    async with Client(
        server, raise_exceptions=True, elicitation_callback=confirm_demo
    ) as client:
        tools = await client.list_tools()
        resources = await client.list_resources()
        templates = await client.list_resource_templates()
        prompts = await client.list_prompts()
        catalog = await client.read_resource("frontdesk://clinic/catalog")
        prompt = await client.get_prompt(
            "plan_booking", {"service_name": "Routine visit", "preferred_time": "morning"}
        )
        availability = await client.call_tool("check_availability", {})
        assert availability.structured_content is not None
        slot_id = availability.structured_content["slots"][0]["slot_id"]
        booked = await client.call_tool(
            "book_slot",
            {"slot_id": slot_id, "idempotency_key": "demo-book-0001"},
        )
        replay = await client.call_tool(
            "book_slot",
            {"slot_id": slot_id, "idempotency_key": "demo-book-0001"},
        )
        bookings = await client.call_tool("get_my_bookings", {})
    print(
        json.dumps(
            {
                "tools": [tool.name for tool in tools.tools],
                "resources": [str(resource.uri) for resource in resources.resources],
                "resource_templates": [
                    template.uri_template for template in templates.resource_templates
                ],
                "prompts": [item.name for item in prompts.prompts],
                "catalog": json.loads(catalog.contents[0].text),
                "prompt": prompt.messages[0].content.text,
                "availability": availability.structured_content,
                "booked": booked.structured_content,
                "replay": replay.structured_content,
                "bookings": bookings.structured_content,
            },
            indent=2,
            sort_keys=True,
        )
    )


def main() -> None:
    asyncio.run(run_demo())


if __name__ == "__main__":
    main()
