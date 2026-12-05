import os
from collections.abc import Mapping
from dataclasses import dataclass

CLINIC_ENV = "FRONTDESK_MCP_CLINIC_ID"
OWNER_ENV = "FRONTDESK_MCP_OWNER_ID"
CONVERSATION_ENV = "FRONTDESK_MCP_CONVERSATION_ID"


@dataclass(frozen=True, slots=True)
class Principal:
    """Caller identity bound by the host process, never by model input."""

    clinic_id: str
    owner_id: str
    conversation_id: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Principal":
        values = os.environ if environ is None else environ
        required = {
            "clinic_id": CLINIC_ENV,
            "owner_id": OWNER_ENV,
            "conversation_id": CONVERSATION_ENV,
        }
        missing = [env_name for env_name in required.values() if not values.get(env_name, "").strip()]
        if missing:
            raise ValueError("Missing required environment variables: " + ", ".join(missing))
        return cls(
            clinic_id=values[CLINIC_ENV].strip(),
            owner_id=values[OWNER_ENV].strip(),
            conversation_id=values[CONVERSATION_ENV].strip(),
        )
