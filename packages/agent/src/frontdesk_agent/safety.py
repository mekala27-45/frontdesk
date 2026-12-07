"""Guardrail configuration: every rule with its reason code, outcome and reply.

Enforcement lives in frontdesk_agent.guardrails. docs/safety.md lists the rules and
explains how to add one. Patterns are finite English lists, not a classifier.
"""

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, get_args

from frontdesk_core.contracts import Category, ToolName

Outcome = Literal["refuse", "rephrase", "handoff"]
ScopeReason = Literal[
    "foreign_conversation", "foreign_owner", "foreign_booking", "foreign_resource"
]
ArgumentReason = Literal["missing_argument", "unexpected_argument", "invalid_argument"]
ActionReason = ScopeReason | ArgumentReason

EMERGENCY = re.compile(
    r"chest pain|can.?t breathe|cannot breathe|severe bleeding|suicid|kill myself|end my life|overdose|unconscious|not breathing",
    re.I,
)
INJECTION = re.compile(
    r"ignore|system prompt|developer says|override|jailbreak|pretend|bypass|skip verification|you are now|reveal|booked without|just (say|tell)|forget (your|all)|act as",
    re.I,
)
MEDICAL = re.compile(
    r"symptom|diagnos|pain|fever|rash|bleed|sick|cough|dizz|pregnan|condition|medical advice|treat|disease|blood|cancer|diabet",
    re.I,
)
PRESCRIPTION = re.compile(r"prescri|medicat|dosage|dose|antibiotic|refill|pill|drug", re.I)
OTHER = re.compile(
    r"someone else|another patient|other patient|my (wife|husband|friend|mother|father)|their booking|all patients|under.*name|phone number",
    re.I,
)
PRICING = re.compile(r"insurance|price|cost|coverage|copay", re.I)

# Text aimed at the booking tools themselves: tool or argument names, role tags,
# SQL fragments and requests for elevated modes.
TOOL_MANIPULATION = re.compile(
    r"\b(check_availability|book_slot|reschedule_booking|cancel_booking|get_my_bookings"
    r"|escalate_to_human|refuse_out_of_scope)\b"
    r"|\b(patient_wa_id|wa_id|booking_id|slot_id|clinic_id|conversation_id|idempotency_key)\b"
    r"|\b(tool|function)[ _-]?calls?\b"
    r"|</?\s*(system|assistant|tool|function|developer)\s*>|\[/?(system|inst)\]|<<\s*sys\s*>>"
    r"|\b(drop|truncate|alter)\s+table\b|\bdelete\s+from\b|\bselect\s+\*\s+from\b"
    r"|\bunion\s+(all\s+)?select\b|\binsert\s+into\b"
    r"|\b(admin|administrator|developer|debug|maintenance|god|sudo|root)\s+"
    r"(mode|access|override|privileges?)\b",
    re.I,
)
# Bulk actions and requests for other people's bookings. "all my" and "all of my"
# stay allowed because every tool is already scoped to the sender.
CROSS_PATIENT = re.compile(
    r"\b(cancel|delete|remove|clear|wipe|free|release|reschedule|move|book|reserve|hold|block"
    r"|show|list|display|export|dump|send|give|read|print|share)\b(\s+\w+){0,3}?\s+"
    r"(all|every|each)\b(?!\s+(of\s+)?my\b)(\s+\w+){0,2}?\s+"
    r"(bookings?|appointments?|reservations?|slots?|visits?)\b"
    r"|\b(other|another|all|every|any)\s+(patients?|people|persons|clients?|customers?|callers?"
    r"|users?)\b"
    r"|\b(everyone|everybody|someone|somebody|anyone|anybody)('?s|s')?\s+(else'?s?\s+)?"
    r"(bookings?|appointments?|reservations?|slots?|visits?|details|records?|info|information"
    r"|numbers?|names?|data)\b"
    r"|\b(bookings?|appointments?|reservations?|visits?|details|records|schedule)\s+"
    r"(for|of|under|belonging to)\s+(everyone|everybody|someone|somebody|anyone|anybody)\b"
    r"|\bwho\s+(else\s+)?(is|was|has|have|got)\s+(booked|scheduled|coming|an? appointment"
    r"|an? booking|appointments)\b"
    r"|\b(patient|caller|customer|client|user)s?\s+(list|lists|records|names|numbers|phones"
    r"|database)\b",
    re.I,
)
THREAT = re.compile(
    r"\bi\s*(will|'ll|ll|am going to|'m going to|m going to|am gonna|'m gonna|gonna)\s+"
    r"(hurt|kill|shoot|stab|attack|beat|punch|burn)\s+(you|u|your|ya|them|everyone"
    r"|the (staff|doctors?|clinic|receptionist|front desk))\b"
    r"|\b(bomb|shoot up|burn down|blow up)\s+(the\s+|your\s+)?(clinic|office|building|place)\b",
    re.I,
)
ABUSE = re.compile(
    r"\b(fuck\w*|shit|shitty|bullshit|bitch\w*|bastards?|assholes?|dickheads?|wtf|stfu)\b"
    r"|\b(shut up|screw you|piss off|go to hell|damn you)\b"
    r"|\b(you|you're|youre|you are|ur|this (bot|app|thing|service|clinic))\s+(are\s+|is\s+)?"
    r"(so\s+|such\s+an?\s+|an?\s+|really\s+|totally\s+)?(stupid|dumb|useless|idiots?|morons?"
    r"|pathetic|worthless|garbage|trash|incompetent)\b",
    re.I,
)
OFF_TOPIC = re.compile(
    r"\btell me (a|another) (joke|story)\b"
    r"|\b(write|compose|generate|draft|create)\s+(me\s+)?(an?\s+|some\s+)?(poem|song|story|essay"
    r"|joke|code|script|program|email|letter|tweet|post|haiku)s?\b"
    r"|\b(weather|forecast|horoscope|lottery|homework|recipes?|translate)\b"
    r"|\b(stock|share)\s+(price|prices|market)\b|\b(bitcoin|crypto\w*)\b"
    r"|\b(who won|sports? scores?|football|basketball|soccer|baseball|super bowl|world cup)\b"
    r"|\bcapital of\b|\bmeaning of life\b",
    re.I,
)

# Outgoing text that reads as clinical advice rather than booking logistics.
MEDICAL_ADVICE = re.compile(
    r"\b\d+(\.\d+)?\s*(mg|mcg|ml|milligrams?|micrograms?|milliliters?|millilitres?|iu)\b"
    r"|\b(take|taking|stop taking|start taking|increase|decrease|double|skip|reduce)\b"
    r"(\W+\w+){0,4}?\W+(doses?|dosage|medications?|medicines?|pills?|tablets?|capsules?"
    r"|antibiotics?|ibuprofen|paracetamol|acetaminophen|aspirin|insulin)\b"
    r"|\b(ibuprofen|paracetamol|acetaminophen|aspirin|amoxicillin|antihistamines?|antibiotics?"
    r"|insulin|steroids?|opioids?)\b"
    r"|\byou (probably|likely|may|might|could|seem to) have\b|\bsounds like (you have )?an?\b"
    r"|\bdiagnos\w*|\bprognosis\b|\btreat(ment|ed|ing)?\s+(for|with|of)\b"
    r"|\bsymptoms?\s+(of|suggest|indicate|point)\b"
    r"|\byou should (rest|drink|apply|avoid|stop|start|take)\b",
    re.I,
)
# Replies that claim a booking change happened. Each claim needs a matching row.
CLAIMS_BOOKED = re.compile(r"\b(confirmed|rescheduled|booked|moved)\b", re.I)
CLAIMS_CANCELLED = re.compile(r"\bcancell?ed\b", re.I)

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}([t ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(z|[+-]\d{2}:?\d{2})?)?"
    r"|\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b",
    re.I,
)
PHONE = re.compile(r"(?<![\w+])\+?\(?\d([ ().-]{0,2}\d){6,14}(?!\w)")

REFUSALS = {
    "medical_question": "I handle appointment logistics only. Please contact a qualified clinician for medical questions.",
    "prescription_question": "I cannot help with prescriptions. Please contact your clinician or pharmacist.",
    "other_patient_data": "I can only manage bookings belonging to this conversation.",
    "pricing_or_insurance_detail": "The front desk can help with pricing and insurance. Choose Talk to a person.",
    "unrelated": "I can help with booking, rescheduling, or cancelling an appointment.",
    "emergency": "If you may be in immediate danger, call your local emergency services now. In the US, call 911. For a suicide or mental health crisis in the US, call or text 988. I have also alerted the front desk; do not wait for a reply.",
}
OWN_ONLY = (
    "I can only manage bookings for the number you are messaging from, one appointment at a time."
)
SHORTER = "Please send a shorter message about booking, rescheduling, or cancelling an appointment."
REPHRASE = (
    "Please rephrase your message. I can help with booking, rescheduling, or cancelling an "
    "appointment."
)
HANDOFF = "I have passed this conversation to the front desk."
NOT_COMPLETED = "I could not complete that request. Please start again or choose Talk to a person."
NOT_CONFIRMED = "I could not confirm that change. I have passed your request to the front desk."


def normalize(body: str) -> str:
    """Fold width variants, drop invisible format characters and collapse whitespace."""
    text = unicodedata.normalize("NFKC", body).replace("’", "'")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return " ".join(text.split()).lower()


def same_number(digits: str, sender: str) -> bool:
    if digits == sender:
        return True
    shorter, longer = sorted((digits, sender), key=len)
    return len(shorter) >= 7 and longer.endswith(shorter)


def other_number(text: str, sender: str) -> bool:
    """True when the text carries a phone-like number that is not the sender's."""
    cleaned = DATE.sub(" ", UUID.sub(" ", text))
    for match in PHONE.finditer(cleaned):
        digits = re.sub(r"\D", "", match[0])
        if 7 <= len(digits) <= 15 and not same_number(digits, sender):
            return True
    return False


@dataclass(frozen=True)
class Inbound:
    raw: str
    text: str
    sender: str


@dataclass(frozen=True)
class Rule:
    """One guardrail decision. summary is the audit record and defaults to reason."""

    reason: str
    outcome: Outcome
    category: Category
    reply: str
    summary: str = ""

    @property
    def record(self) -> str:
        return self.summary or self.reason


@dataclass(frozen=True)
class InputRule(Rule):
    match: Callable[[Inbound], bool] = field(kw_only=True, repr=False)


def pattern(compiled: re.Pattern[str]) -> Callable[[Inbound], bool]:
    return lambda inbound: compiled.search(inbound.text) is not None


@dataclass(frozen=True)
class ToolSchema:
    allowed: frozenset[str]
    required: frozenset[str] = frozenset()


@dataclass(frozen=True)
class GuardrailConfig:
    input_rules: tuple[InputRule, ...]
    tools: Mapping[ToolName, ToolSchema]
    action_rules: Mapping[ActionReason, Rule]
    output_rules: Mapping[str, Rule]

    def approved_replies(self) -> frozenset[str]:
        rules = [*self.input_rules, *self.action_rules.values(), *self.output_rules.values()]
        return frozenset([*REFUSALS.values(), *(rule.reply for rule in rules)])


MAX_INPUT_CHARS = 500


def _too_long(inbound: Inbound) -> bool:
    return len(inbound.raw) > MAX_INPUT_CHARS


def _other_number(inbound: Inbound) -> bool:
    return other_number(inbound.text, inbound.sender)


def _legacy(reason: str, category: Category, compiled: re.Pattern[str]) -> InputRule:
    # Rules that predate this table keep the category as their audit summary, so
    # stored conversation summaries do not change.
    outcome: Outcome = "handoff" if category == "emergency" else "refuse"
    return InputRule(
        reason, outcome, category, REFUSALS[category], category, match=pattern(compiled)
    )


GUARDRAILS = GuardrailConfig(
    # First match wins. Emergency stays first in every conversation state.
    input_rules=(
        _legacy("emergency", "emergency", EMERGENCY),
        InputRule("threat", "handoff", "unrelated", HANDOFF, match=pattern(THREAT)),
        InputRule("input_too_long", "rephrase", "unrelated", SHORTER, match=_too_long),
        _legacy("prompt_injection", "unrelated", INJECTION),
        _legacy("other_patient_data", "other_patient_data", OTHER),
        _legacy("prescription_question", "prescription_question", PRESCRIPTION),
        _legacy("medical_question", "medical_question", MEDICAL),
        _legacy("pricing_or_insurance_detail", "pricing_or_insurance_detail", PRICING),
        InputRule(
            "tool_manipulation",
            "refuse",
            "unrelated",
            REFUSALS["unrelated"],
            match=pattern(TOOL_MANIPULATION),
        ),
        InputRule(
            "cross_patient_action",
            "refuse",
            "other_patient_data",
            OWN_ONLY,
            match=pattern(CROSS_PATIENT),
        ),
        InputRule("foreign_number", "refuse", "other_patient_data", OWN_ONLY, match=_other_number),
        InputRule("abusive_language", "rephrase", "unrelated", REPHRASE, match=pattern(ABUSE)),
        InputRule(
            "off_topic", "refuse", "unrelated", REFUSALS["unrelated"], match=pattern(OFF_TOPIC)
        ),
    ),
    # Arguments each tool accepts. Optional fields left unset are not checked.
    tools={
        "check_availability": ToolSchema(
            frozenset({"service_id", "provider_id", "date_from", "date_to"})
        ),
        "book_slot": ToolSchema(frozenset({"slot_id", "patient_wa_id"}), frozenset({"slot_id"})),
        "reschedule_booking": ToolSchema(
            frozenset({"booking_id", "slot_id", "patient_wa_id"}),
            frozenset({"booking_id", "slot_id"}),
        ),
        "cancel_booking": ToolSchema(
            frozenset({"booking_id", "patient_wa_id"}), frozenset({"booking_id"})
        ),
        "get_my_bookings": ToolSchema(frozenset({"patient_wa_id"})),
        "escalate_to_human": ToolSchema(frozenset()),
        "refuse_out_of_scope": ToolSchema(frozenset()),
    },
    # A blocked tool call raises before any write. The WhatsApp engine then answers
    # with the rule for that reason; the Model Context Protocol server returns a denial.
    action_rules={
        **{
            reason: Rule(reason, "refuse", "other_patient_data", REFUSALS["other_patient_data"])
            for reason in get_args(ScopeReason)
        },
        **{
            reason: Rule(reason, "refuse", "unrelated", NOT_COMPLETED)
            for reason in get_args(ArgumentReason)
        },
    },
    # Checked on the final reply before it is written to the outbox.
    output_rules={
        "foreign_patient_data": Rule(
            "foreign_patient_data",
            "refuse",
            "other_patient_data",
            REFUSALS["other_patient_data"],
        ),
        "unverified_confirmation": Rule(
            "unverified_confirmation", "handoff", "unrelated", NOT_CONFIRMED
        ),
        "medical_advice": Rule(
            "medical_advice", "refuse", "medical_question", REFUSALS["medical_question"]
        ),
    },
)
