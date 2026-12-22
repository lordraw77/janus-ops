"""AC-04 driver: enroll virtual hosts through the API, bootstrap the agent, time "online".

Run by scripts/agent-e2e.sh (needs a running Janus-Ops on JANUS_E2E_URL and a break-glass login).
Usage: driver.py KEYFILE NAME=ADDRESS[:PORT] ...
"""

import os
import sys
import time

import httpx2 as httpx

URL = os.environ["JANUS_E2E_URL"]
PASSWORD = os.environ["JANUS_E2E_PASSWORD"]
LIMIT_S = 60  # AC-04: the host becomes online within 60 s of the bootstrap request


def main() -> int:
    key = open(sys.argv[1]).read()
    c = httpx.Client(base_url=URL, timeout=180, headers={"Origin": URL})
    r = c.post("/api/v1/auth/login", json={"username": "breakglass", "password": PASSWORD})
    assert r.status_code == 200, r.text
    r = c.post(
        "/api/v1/credentials",
        json={"name": "e2e-key", "kind": "ssh_key", "username": "ops", "secret": key},
    )
    assert r.status_code == 201, r.text
    cred = r.json()["id"]
    failed = False
    for spec in sys.argv[2:]:
        name, _, addr = spec.partition("=")
        host, _, port = addr.partition(":")
        r = c.post(
            "/api/v1/nodes",
            json={
                "name": name,
                "address": host,
                "capabilities": [
                    {"kind": "ssh", "credential_id": cred, "config": {"port": int(port or 22)}},
                    {"kind": "agent"},
                ],
            },
        )
        assert r.status_code == 201, r.text
        node = r.json()["id"]
        started = time.monotonic()
        r = c.post(f"/api/v1/agents/{node}/bootstrap", json={})
        if r.status_code != 200:
            print(f"FAIL  {name}: bootstrap {r.status_code} {r.text[:200]}")
            failed = True
            continue
        view: dict = {}
        while time.monotonic() - started < LIMIT_S:
            view = c.get(f"/api/v1/agents/{node}").json()
            if view["status"] == "online":
                break
            time.sleep(0.5)
        took = time.monotonic() - started
        ok = view.get("status") == "online" and took <= LIMIT_S
        telemetry = 0
        if ok:  # wait for a telemetry sample (interval 10 s by default)
            for _ in range(40):
                chart = c.get(
                    f"/api/v1/telemetry/nodes/{node}",
                    params={"name": ["cpu.usage_pct", "mem.used_pct"], "range": "5m"},
                )
                if chart.status_code == 200 and any(s["points"] for s in chart.json()["series"]):
                    telemetry = 1
                    break
                time.sleep(1)
        print(
            f"{'PASS' if ok and telemetry else 'FAIL'}  {name}: {view.get('status')} in {took:.1f}s"
            f" arch={view.get('arch')} os={view.get('os')} version={view.get('version')}"
            f" telemetry={'yes' if telemetry else 'no'}"
        )
        failed |= not (ok and telemetry)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
