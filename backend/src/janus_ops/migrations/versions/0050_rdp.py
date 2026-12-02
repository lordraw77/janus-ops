"""RDP in the browser (F8+): the `rdp` capability, the `rdp_password` credential, `rdp.connect`.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-02

- Node capability `rdp` (Windows, or Linux with xrdp): port, security mode and certificate check in
  its config, a vault credential of kind `rdp_password` (user name, optionally `DOMAIN\\user`).
- Permission `rdp.connect`, given to operators (admin has every permission).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CRED_OLD = (
    "'ssh_key', 'ssh_password', 'sudo_password', 'proxmox_token', 'proxmox_password',"
    " 'fritzbox_password', 'docker_registry', 'snmp_v3', 'notification_secret', 'generic',"
    " 'postgres_password', 'git_token'"
)
CRED_NEW = CRED_OLD + ", 'rdp_password'"
CAP_OLD = "'agent', 'ssh', 'proxmox', 'docker', 'snmp'"
CAP_NEW = CAP_OLD + ", 'rdp'"


def _kinds(table: str, constraint: str, kinds: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}")
    op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {constraint} CHECK (kind IN ({kinds}))")


def upgrade() -> None:
    _kinds("credential", "credential_kind_check", CRED_NEW)
    _kinds("node_capability", "node_capability_kind_check", CAP_NEW)
    op.execute("INSERT INTO role_permission (role, permission) VALUES ('operator', 'rdp.connect')")


def downgrade() -> None:
    op.execute("DELETE FROM role_permission WHERE permission = 'rdp.connect'")
    op.execute("DELETE FROM node_capability WHERE kind = 'rdp'")
    op.execute("DELETE FROM credential WHERE kind = 'rdp_password'")
    _kinds("node_capability", "node_capability_kind_check", CAP_OLD)
    _kinds("credential", "credential_kind_check", CRED_OLD)
