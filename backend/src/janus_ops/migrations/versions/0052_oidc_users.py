"""Users signed in through OpenID Connect (F8+).

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-07

- `app_user.oidc_issuer` / `oidc_subject`: the identity at the provider (`iss`, `sub`), unique as a
  pair. A user comes from LDAP (`ldap_dn`), OIDC (`oidc_subject`) or is the break-glass account.
- `app_user.oidc_roles`: the roles the user had at the last sign-in (they come from the provider's
  groups, read at sign-in), so the users page can show them and protect admins.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app_user ADD COLUMN oidc_issuer text, ADD COLUMN oidc_subject text,"
        " ADD COLUMN oidc_roles text[]"
    )
    op.execute(
        "ALTER TABLE app_user ADD CONSTRAINT app_user_oidc_pair"
        " CHECK ((oidc_issuer IS NULL) = (oidc_subject IS NULL))"
    )
    op.execute(
        "CREATE UNIQUE INDEX app_user_oidc_uq ON app_user (oidc_issuer, oidc_subject)"
        " WHERE oidc_subject IS NOT NULL"
    )
    op.execute("ALTER TABLE app_user DROP CONSTRAINT app_user_source")
    op.execute(
        "ALTER TABLE app_user ADD CONSTRAINT app_user_source CHECK ("
        " (is_breakglass::int + (ldap_dn IS NOT NULL)::int + (oidc_subject IS NOT NULL)::int) = 1)"
    )


def downgrade() -> None:
    op.execute("DELETE FROM app_user WHERE oidc_subject IS NOT NULL")
    op.execute("ALTER TABLE app_user DROP CONSTRAINT app_user_source")
    op.execute(
        "ALTER TABLE app_user ADD CONSTRAINT app_user_source"
        " CHECK (is_breakglass OR ldap_dn IS NOT NULL)"
    )
    op.execute("DROP INDEX IF EXISTS app_user_oidc_uq")
    op.execute("ALTER TABLE app_user DROP CONSTRAINT IF EXISTS app_user_oidc_pair")
    op.execute(
        "ALTER TABLE app_user DROP COLUMN IF EXISTS oidc_roles,"
        " DROP COLUMN IF EXISTS oidc_subject, DROP COLUMN IF EXISTS oidc_issuer"
    )
