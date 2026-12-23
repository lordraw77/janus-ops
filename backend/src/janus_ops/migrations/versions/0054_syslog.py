"""Syslog messages received from inventory nodes, kept in a TimescaleDB hypertable

Daily chunks, compressed after two days. The receiver drops the old chunks itself, so that
JANUS_SYSLOG_KEEP_DAYS can change without a migration. node_id has no foreign key on purpose:
a cascade delete over compressed chunks is expensive and can fail; the messages of a deleted
node are no longer listed and age out.

Revision ID: 0054
Revises: 0053
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE syslog_message ("
        " id bigint GENERATED ALWAYS AS IDENTITY,"
        " received_at timestamptz NOT NULL DEFAULT now(),"
        " node_id uuid NOT NULL,"
        " source_ip text NOT NULL,"
        " facility smallint NOT NULL,"
        " severity smallint NOT NULL,"
        " app text,"
        " message text NOT NULL)"
    )
    op.execute(
        "SELECT create_hypertable('syslog_message', 'received_at',"
        " chunk_time_interval => INTERVAL '1 day')"
    )
    op.execute("CREATE INDEX syslog_message_node ON syslog_message (node_id, received_at DESC)")
    op.execute(
        "ALTER TABLE syslog_message SET (timescaledb.compress,"
        " timescaledb.compress_segmentby = 'node_id',"
        " timescaledb.compress_orderby = 'received_at DESC')"
    )
    op.execute("SELECT add_compression_policy('syslog_message', INTERVAL '2 days')")


def downgrade() -> None:
    op.execute("DROP TABLE syslog_message")
