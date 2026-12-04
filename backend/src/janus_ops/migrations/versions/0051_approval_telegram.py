"""Approvals asked on Telegram (F8+): the channel an approval was sent to, and the message.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-03

- `workflow_approval.channel_id`: the notification channel (Telegram) the request was sent to, or
  NULL when the approval is decided in the console only.
- `workflow_approval.message_id`: the Telegram message, edited when the approval is decided.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE workflow_approval ADD COLUMN channel_id uuid, ADD COLUMN message_id bigint"
    )
    op.execute(
        "CREATE INDEX workflow_approval_telegram ON workflow_approval (channel_id)"
        " WHERE status = 'pending' AND channel_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS workflow_approval_telegram")
    op.execute("ALTER TABLE workflow_approval DROP COLUMN IF EXISTS message_id")
    op.execute("ALTER TABLE workflow_approval DROP COLUMN IF EXISTS channel_id")
