"""SCP sources for Ansible (F6): `scp` as a source kind and as a file version origin.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "'git', 'upload', 'editor', 'network', 'sftp'"


def upgrade() -> None:
    op.execute("ALTER TABLE ansible_source DROP CONSTRAINT ansible_source_kind_check")
    op.execute(
        "ALTER TABLE ansible_source ADD CONSTRAINT ansible_source_kind_check"
        f" CHECK (kind IN ({KINDS}, 'scp'))"
    )
    op.execute("ALTER TABLE ansible_file_version DROP CONSTRAINT ansible_file_version_origin_check")
    op.execute(
        "ALTER TABLE ansible_file_version ADD CONSTRAINT ansible_file_version_origin_check"
        f" CHECK (origin IN ({KINDS}, 'scp'))"
    )


def downgrade() -> None:
    op.execute("DELETE FROM ansible_file_version WHERE origin = 'scp'")
    op.execute("DELETE FROM ansible_source WHERE kind = 'scp'")
    op.execute("ALTER TABLE ansible_file_version DROP CONSTRAINT ansible_file_version_origin_check")
    op.execute(
        "ALTER TABLE ansible_file_version ADD CONSTRAINT ansible_file_version_origin_check"
        f" CHECK (origin IN ({KINDS}))"
    )
    op.execute("ALTER TABLE ansible_source DROP CONSTRAINT ansible_source_kind_check")
    op.execute(
        "ALTER TABLE ansible_source ADD CONSTRAINT ansible_source_kind_check"
        f" CHECK (kind IN ({KINDS}))"
    )
