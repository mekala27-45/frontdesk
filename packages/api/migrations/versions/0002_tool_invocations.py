"""Add durable tool invocation audit and idempotency records."""

from alembic import op
from frontdesk_core import models  # noqa: F401
from sqlmodel import SQLModel

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    SQLModel.metadata.tables["toolinvocation"].create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    SQLModel.metadata.tables["toolinvocation"].drop(op.get_bind(), checkfirst=True)
