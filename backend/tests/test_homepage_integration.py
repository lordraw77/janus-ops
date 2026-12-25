"""Homepage summary over real rows.

Real database + lldap (scripts/integration-test.sh).
"""

import pytest
from alembic import command

from janus_ops.db import alembic_config

from ._it import CONFIGURED, DB_URL, make_client, run_sql

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not CONFIGURED, reason="test database / lldap not configured"),
]

TOKEN = "h" * 40


@pytest.fixture(scope="module", autouse=True)
def schema() -> None:
    command.upgrade(alembic_config(DB_URL), "head")


def summary() -> dict:  # type: ignore[type-arg]
    with make_client(homepage_token=TOKEN) as c:
        r = c.get("/api/v1/homepage/summary", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200, r.text
        return r.json()  # type: ignore[no-any-return]


def test_counts_problems_and_leaves_out_downtimes() -> None:
    before = summary()
    node = run_sql(
        "INSERT INTO node (name, address) VALUES ('hp-node', '192.0.2.10') RETURNING id"
    )[0].id
    try:
        for name, kind, state in (("ping", "host", "crit"), ("disk", "metric", "warn")):
            check = run_sql(
                "INSERT INTO service_check (node_id, name, kind) VALUES (:n, :name, :k)"
                " RETURNING id",
                {"n": node, "name": name, "k": kind},
            )[0].id
            run_sql(
                "INSERT INTO check_state (check_id, state, hard_state) VALUES (:c, :s, :s)",
                {"c": check, "s": state},
            )
            run_sql(
                "INSERT INTO problem (check_id, state) VALUES (:c, :s)", {"c": check, "s": state}
            )

        after = summary()
        assert after["hosts"]["total"] == before["hosts"]["total"] + 1
        assert after["hosts"]["down"] == before["hosts"]["down"] + 1
        assert after["hosts"]["with_problems"] == before["hosts"]["with_problems"] + 1
        assert after["problems"]["crit"] == before["problems"]["crit"] + 1
        assert after["problems"]["warn"] == before["problems"]["warn"] + 1
        assert after["categories"]["resources"] == before["categories"]["resources"] + 1
        assert {"title": "hp-node · ping", "state": "CRIT"} in after["top"]

        run_sql(
            "INSERT INTO downtime (node_id, starts_at, ends_at, reason)"
            " VALUES (:n, now() - interval '1 minute', now() + interval '1 hour', 'test')",
            {"n": node},
        )
        quiet = summary()
        assert quiet["problems"]["total"] == before["problems"]["total"]
        assert quiet["problems"]["in_downtime"] == before["problems"]["in_downtime"] + 2
    finally:
        run_sql("DELETE FROM node WHERE id = :n", {"n": node})
