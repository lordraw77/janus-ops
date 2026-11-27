"""Cloud-init profiles for the Proxmox VM deploy.

Revision ID: 0047
Revises: 0046
Create Date: 2026-11-27

A profile is a named set of blocks (sudo, SSH password, keyboard, DNS, proxy, CA certificates,
custom) each with an on/off switch, plus the OS family it renders for. The YAML an upload came
from is not kept: it may hold a password, and the blocks are what the YAML is rendered from.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE pve_ci_profile (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            name        text NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 64),
            description text NOT NULL DEFAULT '' CHECK (length(description) <= 500),
            family      text NOT NULL CHECK (family IN ('debian', 'rhel')),
            blocks      jsonb NOT NULL,
            created_by  uuid REFERENCES app_user (id) ON DELETE SET NULL,
            created_at  timestamptz NOT NULL DEFAULT now(),
            updated_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE pve_ci_profile")
