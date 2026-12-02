"""GitOps over SSH (F8+): ssh repositories with a deploy key, and deploys without an agent.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-02

- `gitops_stack.repo_url` also accepts `ssh://user@host[:port]/path` and `user@host:path`
  (user name only: the key is a vault `ssh_key` credential, put on the node for the run only).
- `gitops_stack.via`: `agent` (default) or `ssh`, how the commands reach the node. `ssh` uses the
  node's SSH capability, so a node without an agent can be deployed to.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

URL_NEW = (
    "repo_url ~ '^https://[^@/\\s]+/' OR repo_url ~ '^ssh://[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(:[0-9]{1,5})?/[^\\s]+$'"
    " OR repo_url ~ '^[A-Za-z0-9._-]+@[A-Za-z0-9][A-Za-z0-9.-]*:[^\\s]+$'"
)


def upgrade() -> None:
    op.execute("ALTER TABLE gitops_stack DROP CONSTRAINT gitops_stack_repo_url_check")
    op.execute(
        f"ALTER TABLE gitops_stack ADD CONSTRAINT gitops_stack_repo_url_check CHECK ({URL_NEW})"
    )
    op.execute(
        "ALTER TABLE gitops_stack ADD COLUMN via text NOT NULL DEFAULT 'agent'"
        " CHECK (via IN ('agent', 'ssh'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE gitops_stack DROP COLUMN via")
    op.execute("DELETE FROM gitops_stack WHERE repo_url !~ '^https://'")
    op.execute("ALTER TABLE gitops_stack DROP CONSTRAINT gitops_stack_repo_url_check")
    op.execute(
        "ALTER TABLE gitops_stack ADD CONSTRAINT gitops_stack_repo_url_check"
        " CHECK (repo_url ~ '^https://[^@/\\s]+/')"
    )
