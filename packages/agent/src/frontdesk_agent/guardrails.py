"""Guardrail enforcement at the three boundaries of the booking agent.

screen_input runs before conversation state, the optional planner and any tool.
check_tool_call runs inside tool dispatch, so the WhatsApp engine and the Model
Context Protocol server share it. check_reply runs on the final reply before it is
written to the outbox. Rules, outcomes and replies live in safety.GUARDRAILS.
"""

import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from frontdesk_core.contracts import ToolArgs, ToolCall, ToolName
from frontdesk_core.logging import log
from frontdesk_core.models import Booking, Conversation, Provider, Service, Slot
from frontdesk_scheduling.engine import Denied
from sqlmodel import Session, col, select

from frontdesk_agent.safety import (
    CLAIMS_BOOKED,
    CLAIMS_CANCELLED,
    GUARDRAILS,
    MEDICAL_ADVICE,
    UUID,
    ActionReason,
    GuardrailConfig,
    Inbound,
    InputRule,
    Rule,
    normalize,
    other_number,
)

Stage = Literal["input", "planner", "action", "output"]

_OPTIONAL_ARGUMENTS = (
    "slot_id",
    "booking_id",
    "service_id",
    "provider_id",
    "date_from",
    "date_to",
    "patient_wa_id",
)
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")


class GuardrailBlocked(Denied):
    """A tool call that a guardrail stopped before any write. reason is a code."""

    def __init__(self, reason: ActionReason) -> None:
        super().__init__("Blocked by guardrail")
        self.reason = reason


def log_block(
    stage: Stage, reason: str, outcome: str, conversation_id: str, tool: str | None = None
) -> None:
    """Record a block with codes only. Message text never reaches the log."""
    fields = {"stage": stage, "reason": reason, "outcome": outcome, "id": conversation_id}
    if tool is not None:
        fields["tool"] = tool
    log.warning("guardrail_block", **fields)


def screen_input(body: str, sender: str, config: GuardrailConfig = GUARDRAILS) -> InputRule | None:
    inbound = Inbound(raw=body, text=normalize(body), sender=sender)
    return next((rule for rule in config.input_rules if rule.match(inbound)), None)


def _block(reason: ActionReason, conversation_id: str, name: ToolName) -> GuardrailBlocked:
    log_block("action", reason, "block", conversation_id, name)
    return GuardrailBlocked(reason)


def check_tool_call(
    session: Session,
    clinic: str,
    owner: str,
    conversation_id: str,
    name: ToolName,
    args: ToolArgs,
    config: GuardrailConfig = GUARDRAILS,
) -> Conversation:
    """Validate a tool call against the sender's scope. Raises GuardrailBlocked."""
    conversation = session.exec(
        select(Conversation).where(
            Conversation.clinic_id == clinic,
            Conversation.id == conversation_id,
            Conversation.wa_id == owner,
        )
    ).first()
    if conversation is None:
        raise _block("foreign_conversation", conversation_id, name)
    schema = config.tools[name]
    present = {key for key in _OPTIONAL_ARGUMENTS if getattr(args, key) is not None}
    if present - schema.allowed:
        raise _block("unexpected_argument", conversation_id, name)
    if schema.required - present:
        raise _block("missing_argument", conversation_id, name)
    for key in ("slot_id", "booking_id", "service_id", "provider_id"):
        value = getattr(args, key)
        if value is not None and not _IDENTIFIER.fullmatch(value):
            raise _block("invalid_argument", conversation_id, name)
    try:
        window = [
            datetime.fromisoformat(value).replace(tzinfo=UTC)
            for value in (args.date_from, args.date_to)
            if value is not None
        ]
    except ValueError:
        raise _block("invalid_argument", conversation_id, name) from None
    if args.date_from is not None and args.date_to is not None and window[0] >= window[1]:
        raise _block("invalid_argument", conversation_id, name)
    if args.patient_wa_id is not None and args.patient_wa_id != owner:
        raise _block("foreign_owner", conversation_id, name)
    if args.booking_id is not None and (
        session.exec(
            select(Booking.id).where(
                Booking.id == args.booking_id,
                Booking.clinic_id == clinic,
                Booking.patient_wa_id == owner,
            )
        ).first()
        is None
    ):
        raise _block("foreign_booking", conversation_id, name)
    for model, value in (
        (Slot, args.slot_id),
        (Service, args.service_id),
        (Provider, args.provider_id),
    ):
        if value is not None and (
            session.exec(
                select(model.id).where(model.id == value, model.clinic_id == clinic)
            ).first()
            is None
        ):
            raise _block("foreign_resource", conversation_id, name)
    return conversation


def _strings(value: Any, key: str = "") -> Iterator[str]:
    if isinstance(value, str):
        if key != "to":
            yield value
    elif isinstance(value, dict):
        for child_key, child in value.items():
            yield from _strings(child, str(child_key))
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child, key)


def _written(calls: Sequence[ToolCall], names: set[str]) -> list[str]:
    return [i for call in calls if call.name in names and call.result.ok for i in call.result.ids]


def _verified(session: Session, clinic: str, owner: str, ids: list[str], status: str) -> bool:
    """Every booking id reads back for the sender with the expected state."""
    if not ids:
        return False
    for booking_id in ids:
        booking = session.exec(
            select(Booking)
            .where(
                Booking.id == booking_id,
                Booking.clinic_id == clinic,
                Booking.patient_wa_id == owner,
            )
            .execution_options(populate_existing=True)
        ).first()
        if booking is None or booking.status != status:
            return False
        if status == "confirmed":
            slot = session.exec(
                select(Slot).where(Slot.id == booking.slot_id, Slot.clinic_id == clinic)
            ).first()
            if slot is None or slot.status != "booked":
                return False
    return True


def check_reply(
    session: Session,
    clinic: str,
    owner: str,
    payload: dict[str, Any],
    calls: Sequence[ToolCall],
    config: GuardrailConfig = GUARDRAILS,
) -> Rule | None:
    """Return the output rule a reply breaks, or None when it may be sent."""
    rules = config.output_rules
    texts = list(_strings(payload))
    if payload.get("to") != owner or any(other_number(text, owner) for text in texts):
        return rules["foreign_patient_data"]
    referenced = {match.lower() for text in texts for match in UUID.findall(text)}
    if referenced:
        rows = session.exec(
            select(Booking.clinic_id, Booking.patient_wa_id).where(col(Booking.id).in_(referenced))
        ).all()
        if any(row_clinic != clinic or row_owner != owner for row_clinic, row_owner in rows):
            return rules["foreign_patient_data"]
    # Every successful write in the turn is read back, whatever the reply says. A reply
    # that claims a change also needs such a write behind it.
    joined = "\n".join(texts)
    booked = _written(calls, {"book_slot", "reschedule_booking"})
    if (booked or CLAIMS_BOOKED.search(joined)) and not _verified(
        session, clinic, owner, booked, "confirmed"
    ):
        return rules["unverified_confirmation"]
    cancelled = _written(calls, {"cancel_booking"})
    if (cancelled or CLAIMS_CANCELLED.search(joined)) and not _verified(
        session, clinic, owner, cancelled, "cancelled"
    ):
        return rules["unverified_confirmation"]
    approved = config.approved_replies()
    if any(text not in approved and MEDICAL_ADVICE.search(text) for text in texts):
        return rules["medical_advice"]
    return None
