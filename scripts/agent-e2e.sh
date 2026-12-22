#!/usr/bin/env bash
# AC-04: bootstrap the agent on virtual hosts (Debian and Rocky, amd64 and arm64) and time how
# long they take to become online. Everything is throwaway: a TimescaleDB container, a local
# Janus-Ops server behind a self-signed TLS proxy, and one systemd container per host.
# arm64 hosts run under qemu: `docker run --privileged tonistiigi/binfmt --install arm64` once
# (undo with --uninstall arm64). Test servers are stopped by PID: never pkill by name here, the
# real stack can be on the same machine.
# Usage: scripts/agent-e2e.sh [platform/image ...]     default: all four combinations
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
RUN="$$"
SERVER_PORT="${JANUS_E2E_PORT:-8123}"
TLS_PORT="${JANUS_E2E_TLS_PORT:-8443}"
GATEWAY="$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')"
MATRIX=("${@:-linux/amd64|debian:13|debian-amd64 linux/amd64|rockylinux:9|rocky-amd64 linux/arm64|debian:13|debian-arm64 linux/arm64|rockylinux:9|rocky-arm64}")
SERVER_PID=""
HOSTS=()

cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null || true
  docker rm -f "janus-e2e-db-$RUN" "janus-e2e-tls-$RUN" "${HOSTS[@]}" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

rand_hex() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
PG_PASSWORD="e2e-$(rand_hex)"
export JANUS_E2E_PASSWORD="E2e-$(rand_hex)-Aa1"

# --- key for the hosts, certificate for the server
ssh-keygen -q -t ed25519 -N "" -f "$WORK/key"
mkdir "$WORK/build" && cp "$ROOT/scripts/agent-e2e/Dockerfile" "$WORK/build/" \
  && cp "$WORK/key.pub" "$WORK/build/authorized_keys"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1 \
  -keyout "$WORK/tls.key" -out "$WORK/tls.crt" -subj "/CN=janus-e2e" \
  -addext "subjectAltName=IP:$GATEWAY" 2>/dev/null

# --- database
docker run -d --rm --name "janus-e2e-db-$RUN" -e POSTGRES_USER=janus -e POSTGRES_PASSWORD="$PG_PASSWORD" \
  -e POSTGRES_DB=janus -p 127.0.0.1::5432 timescale/timescaledb:2.32.0-pg16 >/dev/null
DB_PORT="$(docker port "janus-e2e-db-$RUN" 5432/tcp | head -1 | awk -F: '{print $NF}')"
ok=0
for _ in $(seq 1 60); do
  if docker exec "janus-e2e-db-$RUN" pg_isready -U janus -d janus -h 127.0.0.1 >/dev/null 2>&1; then
    ok=$((ok + 1)); [ "$ok" -ge 2 ] && break
  else ok=0; fi
  sleep 1
done

# --- server
make -C "$ROOT" agent/build >/dev/null 2>&1
export JANUS_DATABASE_URL="postgresql+asyncpg://janus:${PG_PASSWORD}@127.0.0.1:${DB_PORT}/janus"
JANUS_SECRET_KEY="$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"; export JANUS_SECRET_KEY
# the server listens on the docker bridge only (not on the LAN): the proxy and the hosts reach it there
export JANUS_COOKIE_SECURE=false JANUS_HOST="$GATEWAY" JANUS_PORT="$SERVER_PORT"
export JANUS_AGENT_DIR="$ROOT/agent/dist" JANUS_AGENT_CA_FILE="$WORK/tls.crt"
export JANUS_AGENT_SERVER_URL="https://$GATEWAY:$TLS_PORT"
export JANUS_AGENT_BOOTSTRAP_WAIT_S=30
(cd "$ROOT/backend" && uv run janus-ops migrate >/dev/null)
(cd "$ROOT/backend" && printf '%s\n' "$JANUS_E2E_PASSWORD" | uv run janus-ops breakglass --password-stdin >/dev/null)
(cd "$ROOT/backend" && exec uv run janus-ops serve >"$WORK/server.log" 2>&1) &
SERVER_PID=$!
for _ in $(seq 1 40); do curl -sf "http://$GATEWAY:$SERVER_PORT/api/v1/health" >/dev/null && break; sleep 1; done

cat >"$WORK/Caddyfile" <<CADDY
{
  auto_https off
}
https://:$TLS_PORT {
  tls /etc/e2e/tls.crt /etc/e2e/tls.key
  reverse_proxy $GATEWAY:$SERVER_PORT
}
CADDY
docker run -d --rm --name "janus-e2e-tls-$RUN" -p "$GATEWAY:$TLS_PORT:$TLS_PORT" -v "$WORK:/etc/e2e:ro" \
  -v "$WORK/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2.11.9-alpine >/dev/null
# --- hosts
SPECS=()
i=0
for entry in ${MATRIX[@]}; do
  IFS='|' read -r platform base name <<<"$entry"
  i=$((i + 1))
  echo "building $name ($platform, $base)"
  docker build -q --platform "$platform" --build-arg "BASE=$base" -t "janus-e2e-$name" "$WORK/build" >/dev/null
  docker run -d --privileged --cgroupns=private --platform "$platform" --name "janus-e2e-host-$RUN-$name" \
    --tmpfs /run --tmpfs /tmp "janus-e2e-$name" >/dev/null
  HOSTS+=("janus-e2e-host-$RUN-$name")
  ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "janus-e2e-host-$RUN-$name")"
  SPECS+=("$name=$ip")
done
for h in "${HOSTS[@]}"; do   # wait for sshd (qemu hosts boot slowly)
  for _ in $(seq 1 120); do
    ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$h")"
    (exec 3<>"/dev/tcp/$ip/22") 2>/dev/null && break
    sleep 1
  done
done

export JANUS_E2E_URL="http://$GATEWAY:$SERVER_PORT"
status=0
trap 'docker rm -f "${HOSTS[@]}" >/dev/null 2>&1 || true; cleanup' EXIT
[ -z "${JANUS_E2E_KEEP:-}" ] || trap 'echo "kept: ${HOSTS[*]}"; [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null; docker rm -f "janus-e2e-db-$RUN" "janus-e2e-tls-$RUN" >/dev/null 2>&1; rm -rf "$WORK"' EXIT
(cd "$ROOT/backend" && uv run python "$ROOT/scripts/agent-e2e/driver.py" "$WORK/key" "${SPECS[@]}") || status=$?
[ "$status" -eq 0 ] || { echo "--- server log (errors)"; grep -iE '"level": "(ERROR|WARNING)"' "$WORK/server.log" | tail -10; }
exit "$status"
