"""Network watch: notify a channel when a new device shows up.

Revision ID: 0048
Revises: 0047
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE lan_settings ADD COLUMN notify_channel_id uuid"
        " REFERENCES notification_channel (id) ON DELETE SET NULL,"
        " ADD COLUMN notified_until timestamptz"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE lan_settings DROP COLUMN notify_channel_id, DROP COLUMN notified_until")
