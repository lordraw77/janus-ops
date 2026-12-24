"""Days the syslog messages are kept, set from the console

One row. `keep_days` NULL means "not set here": JANUS_SYSLOG_KEEP_DAYS of the receiver applies.

Revision ID: 0055
Revises: 0054
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE syslog_settings ("
        " id boolean PRIMARY KEY DEFAULT true CHECK (id),"
        " keep_days integer CHECK (keep_days BETWEEN 1 AND 3650),"
        " updated_by text,"
        " updated_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute("INSERT INTO syslog_settings (id) VALUES (true)")


def downgrade() -> None:
    op.execute("DROP TABLE syslog_settings")
