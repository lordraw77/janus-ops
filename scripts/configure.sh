#!/usr/bin/env bash
# Janus-Ops — terminal UI that writes the Docker Compose configuration (deploy/.env).
#
# It asks for the public endpoint, the user directory, the optional services (compose profiles)
# and overlays, then writes deploy/.env with COMPOSE_FILE and COMPOSE_PROFILES, so that
# `cd deploy && docker compose up -d` starts exactly what was chosen. It starts nothing itself.
#
#   scripts/configure.sh                 configure deploy/ of this checkout
#   scripts/configure.sh --dir DIR       DIR holds compose.yaml (a copy of deploy/ is enough)
#   scripts/configure.sh --text          plain prompts instead of whiptail / dialog
#
# On an existing .env the current values are the defaults, secrets are never regenerated, lines the
# tool does not manage are kept, and the previous file is saved as .env.bak-<date>.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR=""
UI=""

usage() { sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die() { echo "configure: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || die "--dir needs a directory"; DIR="$2"; shift 2 ;;
    --text) UI=text; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

[ "${BASH_VERSINFO[0]}" -ge 4 ] || die "bash 4 or newer is needed"
if [ -z "$DIR" ]; then
  if [ -f "$SCRIPT_DIR/../deploy/compose.yaml" ]; then DIR="$SCRIPT_DIR/../deploy"; else DIR="$PWD"; fi
fi
[ -f "$DIR/compose.yaml" ] || die "no compose.yaml in $DIR (use --dir)"
DIR="$(cd "$DIR" && pwd)"
ENVFILE="$DIR/.env"

if [ -z "$UI" ]; then
  if command -v whiptail >/dev/null; then UI=whiptail
  elif command -v dialog >/dev/null; then UI=dialog
  else UI=text; fi
fi
[ -t 0 ] || [ "$UI" = text ] || die "not a terminal: use --text to read answers from a pipe"

# ------------------------------------------------------------------ widgets
# Each returns 1 on Cancel; the answer is in REPLY.
TITLE="Janus-Ops configuration"

box() { "$UI" --title "$TITLE" "$@" 3>&1 1>&2 2>&3; }

eof() { echo >&2; die "input ended: nothing was written"; }

msg() {
  if [ "$UI" = text ]; then printf '\n%b\n' "$1" >&2; else box --msgbox "$1" 18 74 || true; fi
}

input() { # prompt default
  if [ "$UI" = text ]; then
    printf '\n%b\n[%s] (- = empty): ' "$1" "$2" >&2
    IFS= read -r REPLY || eof
    case "$REPLY" in "") REPLY="$2" ;; -) REPLY="" ;; esac
  else
    REPLY="$(box --inputbox "$1" 14 74 -- "$2")" || return 1
  fi
}

# The current secret is never passed to the dialog program (it would show in `ps`).
password() { # prompt ; empty answer = keep
  if [ "$UI" = text ]; then
    printf '\n%b\n(empty = keep the current value): ' "$1" >&2
    IFS= read -rs REPLY || eof
    echo >&2
  else
    REPLY="$(box --passwordbox "$1\n\n(empty = keep the current value)" 14 74)" || return 1
  fi
}

yesno() { # prompt default(y|n) ; REPLY=y|n, returns 1 on Esc
  if [ "$UI" = text ]; then
    local hint="y/N"; [ "$2" = y ] && hint="Y/n"
    printf '\n%b [%s]: ' "$1" "$hint" >&2
    IFS= read -r REPLY || eof
    case "${REPLY:-$2}" in [yY]*) REPLY=y ;; *) REPLY=n ;; esac
  else
    local opts=()
    [ "$2" != n ] || opts=(--defaultno)
    local rc=0
    "$UI" --title "$TITLE" "${opts[@]}" --yesno "$1" 14 74 || rc=$?
    case "$rc" in 0) REPLY=y ;; 1) REPLY=n ;; *) return 1 ;; esac
  fi
}

menu() { # prompt default tag label [tag label ...]
  local prompt="$1" def="$2"; shift 2
  if [ "$UI" = text ]; then
    printf '\n%b\n' "$prompt" >&2
    local i
    for ((i = 1; i <= $#; i += 2)); do
      local j=$((i + 1))
      printf '  %-10s %s\n' "${!i}" "${!j}" >&2
    done
    printf 'choice [%s]: ' "$def" >&2
    IFS= read -r REPLY || eof
    REPLY="${REPLY:-$def}"
    for ((i = 1; i <= $#; i += 2)); do [ "${!i}" = "$REPLY" ] && return 0; done
    echo "unknown choice: $REPLY" >&2
    REPLY="$def"
  else
    REPLY="$(box --default-item "$def" --menu "$prompt" 22 76 12 "$@")" || return 1
  fi
}

checklist() { # prompt tag label on|off [...] ; REPLY = space separated tags
  local prompt="$1"; shift
  if [ "$UI" = text ]; then
    local chosen=()
    printf '\n%b\n' "$prompt" >&2
    while [ $# -ge 3 ]; do
      local def=n; [ "$3" = on ] && def=y
      yesno "  $1: $2?" "$def" || return 1
      [ "$REPLY" = y ] && chosen+=("$1")
      shift 3
    done
    REPLY="${chosen[*]:-}"
  else
    REPLY="$(box --separate-output --checklist "$prompt" 20 76 8 "$@")" || return 1
    REPLY="${REPLY//$'\n'/ }"
  fi
}

# ------------------------------------------------------------------ .env model
declare -A VAL=()      # key -> value
declare -a CHANGED=()  # keys to write, in the order they were first set

unquote() { # raw right-hand side of a .env line -> value
  local v="$1"
  v="${v#"${v%%[![:space:]]*}"}"
  case "$v" in
    \'*) v="${v:1}"; v="${v%\'*}"; v="${v//\\\'/\'}" ;;
    \"*) v="${v:1}"; v="${v%\"*}"; v="${v//\\\"/\"}"; v="${v//\\\$/\$}"; v="${v//\\\\/\\}" ;;
    *) v="${v%%[[:space:]]#*}"; v="${v%"${v##*[![:space:]]}"}" ;;
  esac
  printf '%s' "$v"
}

quote() { # value -> right-hand side, safe for Compose (no interpolation of $)
  local v="$1"
  if [[ "$v" =~ ^[A-Za-z0-9_./:@,=+-]*$ ]]; then
    printf '%s' "$v"
  elif [[ "$v" != *\'* && "$v" != *\\ ]]; then
    printf "'%s'" "$v"
  else
    v="${v//\\/\\\\}"; v="${v//\"/\\\"}"; v="${v//\$/\\\$}"
    printf '"%s"' "$v"
  fi
}

load_file() {
  local line key
  while IFS= read -r line || [ -n "$line" ]; do
    [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
    key="${BASH_REMATCH[1]}"
    VAL[$key]="$(unquote "${BASH_REMATCH[2]}")"
  done < "$1"
}

get() { printf '%s' "${VAL[$1]-${2-}}"; }

set_var() { # key value
  local k
  VAL[$1]="$2"
  for k in "${CHANGED[@]:-}"; do [ "$k" = "$1" ] && return 0; done
  CHANGED+=("$1")
}

ask() { # key prompt default ; keeps the current value as default
  input "$2" "$(get "$1" "$3")" || return 1
  [[ "$REPLY" != *$'\n'* ]] || return 1
  set_var "$1" "$REPLY"
}

ask_secret() { # key prompt
  local state="not set"; [ -n "$(get "$1")" ] && state="already set"
  password "$2\nCurrently: $state" || return 1
  [ -z "$REPLY" ] || set_var "$1" "$REPLY"
}

rand_hex() { od -An -N"${1:-32}" -tx1 /dev/urandom | tr -d ' \n'; }

# list helpers for COMPOSE_PROFILES (comma) and COMPOSE_FILE (colon)
has() { case "$2$(get "$1")$2" in *"$2$3$2"*) return 0 ;; *) return 1 ;; esac; }
toggle() { # key sep item y|n
  local key="$1" sep="$2" item="$3" on="$4" out=() x
  local IFS="$sep"
  for x in $(get "$key"); do [ -n "$x" ] && [ "$x" != "$item" ] && out+=("$x"); done
  [ "$on" = y ] && out+=("$item")
  set_var "$key" "${out[*]:-}"
}
overlay() { toggle COMPOSE_FILE : "$1" "$2"; }
profile() { toggle COMPOSE_PROFILES , "$1" "$2"; }

# ------------------------------------------------------------------ load
EXISTING=n
if [ -f "$ENVFILE" ]; then
  EXISTING=y
  load_file "$ENVFILE"
fi

default_version="$(sed -n 's/.*${JANUS_VERSION:-\([^}]*\)}.*/\1/p' "$DIR/compose.yaml" | head -1)"
[ -n "${VAL[COMPOSE_FILE]-}" ] || set_var COMPOSE_FILE compose.yaml

# ------------------------------------------------------------------ sections
port_ok() { [[ "$1" =~ ^[0-9]{1,5}$ ]] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]; }

ask_port() { # key prompt default
  while :; do
    ask "$1" "$2" "$3" || return 1
    port_ok "${VAL[$1]}" && return 0
    msg "'${VAL[$1]}' is not a port number (1-65535)."
    VAL[$1]="$3"
  done
}

s_endpoint() {
  ask JANUS_DOMAIN "Host name or IP address users type in the browser." localhost || return 0
  [ -n "${VAL[JANUS_DOMAIN]}" ] || set_var JANUS_DOMAIN localhost
  local mode=internal; [ "$(get JANUS_TLS internal)" = internal ] || mode=acme
  menu "TLS certificate" "$mode" \
    internal "Caddy's own CA (air-gapped friendly)" \
    acme "Public certificate (internet + public DNS)" || return 0
  if [ "$REPLY" = internal ]; then
    set_var JANUS_TLS internal
  else
    local mail; mail="$(get JANUS_TLS)"; [ "$mail" = internal ] && mail=""
    while :; do
      input "E-mail address for the ACME account." "$mail" || return 0
      [[ "$REPLY" == ?*@?*.?* ]] && break
      msg "An e-mail address is needed."
    done
    set_var JANUS_TLS "$REPLY"
  fi
  ask_port JANUS_HTTP_PORT "Host port for HTTP." 80 || return 0
  ask_port JANUS_HTTPS_PORT "Host port for HTTPS." 443 || return 0
}

s_image() {
  local mode=image; has COMPOSE_FILE : compose.build.yaml && mode=build
  if [ -f "$DIR/compose.build.yaml" ] && [ -f "$DIR/../Dockerfile" ]; then
    menu "Where does the Janus-Ops image come from?" "$mode" \
      image "Pull the published image" \
      build "Build it from this source checkout" || return 0
    mode="$REPLY"
  else
    mode=image
  fi
  if [ "$mode" = build ]; then
    overlay compose.build.yaml y
  else
    overlay compose.build.yaml n
    ask JANUS_IMAGE "Image repository (change it for a private registry)." lordraw/janus-ops || return 0
  fi
  local current; current="$(get JANUS_VERSION "$default_version")"
  if [ -n "$default_version" ] && [ "$current" != "$default_version" ]; then
    yesno "JANUS_VERSION is $current, this compose.yaml is written for $default_version.\nUse $default_version?" y || return 0
    [ "$REPLY" = y ] && current="$default_version"
  fi
  input "Version (image tag)." "$current" || return 0
  set_var JANUS_VERSION "$REPLY"
}

s_directory() {
  local mode=sidecar; has COMPOSE_FILE : compose.external-directory.yaml && mode=external
  menu "Where do users sign in?" "$mode" \
    sidecar "lldap, included in the stack" \
    external "Your own LDAP / Active Directory" || return 0
  if [ "$REPLY" = sidecar ]; then
    overlay compose.external-directory.yaml n
    ask LDAP_BASE_DN "Base DN of the included directory.\nDo not change it after the first start." \
      "dc=janus-ops,dc=local" || return 0
    ask_port LLDAP_UI_PORT "Port of the directory admin UI (127.0.0.1 only)." 17170 || return 0
    ask JANUS_ADMIN_USERNAME "User name of the initial administrator." janus-admin || return 0
    ask JANUS_ADMIN_EMAIL "E-mail of the initial administrator (may be empty)." "" || return 0
    return 0
  fi
  [ -f "$DIR/compose.external-directory.yaml" ] || { msg "compose.external-directory.yaml is missing in $DIR."; return 0; }
  overlay compose.external-directory.yaml y
  ask EXT_LDAP_URL "LDAP URL (ldaps://host, or ldap://host with StartTLS)." "ldaps://dc.example.local" || return 0
  ask EXT_LDAP_BASE_DN "Base DN." "DC=example,DC=local" || return 0
  ask EXT_LDAP_BIND_DN "DN of a read-only service account." "" || return 0
  ask_secret EXT_LDAP_BIND_PASSWORD "Password of the service account." || return 0
  local ad=n; [ "$(get EXT_LDAP_USERNAME_ATTR)" = sAMAccountName ] && ad=y
  yesno "Is it Active Directory?" "$ad" || return 0
  if [ "$REPLY" = y ]; then
    set_var EXT_LDAP_USERNAME_ATTR sAMAccountName
    ask EXT_LDAP_USER_BASE_DN "Where the users are." "CN=Users,$(get EXT_LDAP_BASE_DN)" || return 0
    ask EXT_LDAP_USER_FILTER "User filter ({username} is replaced)." \
      '(&(objectClass=user)(|(sAMAccountName={username})(userPrincipalName={username})))' || return 0
    yesno "Follow groups of groups (nested groups)?" "$([ "$(get EXT_LDAP_NESTED_GROUPS true)" = true ] && echo y || echo n)" || return 0
    set_var EXT_LDAP_NESTED_GROUPS "$([ "$REPLY" = y ] && echo true || echo false)"
  else
    set_var EXT_LDAP_USERNAME_ATTR uid
    ask EXT_LDAP_USER_BASE_DN "Where the users are (empty = ou=people,<base DN>)." "" || return 0
    set_var EXT_LDAP_USER_FILTER '(&(objectClass=person)(uid={username}))'
    set_var EXT_LDAP_NESTED_GROUPS false
  fi
  if [[ "$(get EXT_LDAP_URL)" == ldap://* ]]; then
    yesno "Use StartTLS? Without it passwords cross the network in clear." y || return 0
    set_var EXT_LDAP_START_TLS "$([ "$REPLY" = y ] && echo true || echo false)"
  else
    set_var EXT_LDAP_START_TLS false
  fi
}

s_oidc() {
  local on=n; [ -n "$(get JANUS_OIDC_ISSUER)" ] && on=y
  yesno "Enable single sign-on with OpenID Connect (next to LDAP)?" "$on" || return 0
  if [ "$REPLY" = n ]; then
    [ "$on" = y ] && set_var JANUS_OIDC_ISSUER ""
    return 0
  fi
  local url port; url="https://$(get JANUS_DOMAIN localhost)"; port="$(get JANUS_HTTPS_PORT 443)"
  [ "$port" = 443 ] || url="$url:$port"
  while :; do
    ask JANUS_OIDC_ISSUER "Issuer URL (its /.well-known/openid-configuration is read)." "" || return 0
    [[ "${VAL[JANUS_OIDC_ISSUER]}" == https://?* || "${VAL[JANUS_OIDC_ISSUER]}" =~ ^http://(localhost|127\.0\.0\.1)([:/]|$) ]] && break
    msg "The issuer must be an https:// URL."
  done
  ask JANUS_OIDC_CLIENT_ID "Client ID registered at the provider." janus-ops || return 0
  ask_secret JANUS_OIDC_CLIENT_SECRET "Client secret (never set = public client, PKCE only)." || return 0
  ask JANUS_OIDC_REDIRECT_URL "Redirect URL: register exactly this at the provider." "$url/api/v1/auth/oidc/callback" || return 0
  ask JANUS_OIDC_SCOPES "Scopes (add 'groups' if the provider needs it)." "openid profile email" || return 0
  ask JANUS_OIDC_GROUPS_CLAIM "Claim with the user's groups." groups || return 0
  ask JANUS_OIDC_LABEL "Text of the button on the sign-in page." "Single sign-on" || return 0
}

s_services() {
  local p_snmp=off p_syslog=off p_lan=off p_bao=off p_rdp=off
  has COMPOSE_PROFILES , snmp-traps && p_snmp=on
  has COMPOSE_PROFILES , syslog && p_syslog=on
  has COMPOSE_PROFILES , lan-watch && p_lan=on
  has COMPOSE_PROFILES , openbao && p_bao=on
  has COMPOSE_PROFILES , rdp && p_rdp=on
  checklist "Optional services (space to select)." \
    snmp-traps "SNMP trap receiver (UDP 162)" "$p_snmp" \
    syslog "Syslog receiver (514 UDP and TCP)" "$p_syslog" \
    lan-watch "LAN scanner on the host network" "$p_lan" \
    rdp "Remote desktop in the browser (guacd)" "$p_rdp" \
    openbao "OpenBao secret manager in the stack" "$p_bao" || return 0
  local chosen=" $REPLY " p
  for p in snmp-traps syslog lan-watch rdp openbao; do
    if [[ "$chosen" == *" $p "* ]]; then profile "$p" y; else profile "$p" n; fi
  done

  if has COMPOSE_PROFILES , snmp-traps; then
    local def; def="$(get JANUS_SNMP_TRAP_COMMUNITIES)"
    [ -n "$def" ] || { [ -n "$(get JANUS_SNMP_TRAP_V3_USERS)" ] || def="$(rand_hex 12)"; }
    input "SNMP v2c communities, comma separated.\n(may be empty only if SNMPv3 users are set in .env)" "$def" || return 0
    set_var JANUS_SNMP_TRAP_COMMUNITIES "$REPLY"
    [ -n "$REPLY$(get JANUS_SNMP_TRAP_V3_USERS)" ] ||
      msg "Warning: with no community and no SNMPv3 user the receiver will not start."
    ask_port JANUS_SNMP_TRAP_HOST_PORT "Host UDP port for traps." 162 || return 0
  fi
  if has COMPOSE_PROFILES , syslog; then
    ask_port JANUS_SYSLOG_HOST_PORT "Host port for syslog (UDP and TCP)." 514 || return 0
  fi
  if has COMPOSE_PROFILES , lan-watch; then
    ask_port JANUS_LAN_DB_PORT "Host loopback port of the database relay used by the scanner.\nChange it if 5432 is taken." 5432 || return 0
  fi
}

s_secrets() {
  local mode; mode="$(get JANUS_SECRET_BACKEND local)"
  menu "Where does the master key of the vault live?" "$mode" \
    local "In .env (JANUS_SECRET_KEY)" \
    openbao-transit "OpenBao / Vault, Transit engine" \
    openbao-kv "OpenBao / Vault, secrets kept in KV" || return 0
  local new="$REPLY"
  if [ "$EXISTING" = y ] && [ "$new" != "$mode" ]; then
    msg "Existing secrets do not move by themselves: keep JANUS_SECRET_KEY and run\n\n  docker compose run --rm janus-ops secrets migrate --to $new"
  fi
  if [ "$new" = local ]; then
    set_var JANUS_SECRET_BACKEND local
    return 0
  fi
  if has COMPOSE_PROFILES , openbao; then
    # openbao-setup.sh writes the address, role and secret id: selecting the backend before
    # that would leave the app unable to start
    if [ -z "$(get JANUS_BAO_SECRET_ID)" ]; then
      msg "The OpenBao of the stack is not set up yet.\n\nSave, run scripts/openbao-setup.sh, then run this tool again and choose $new."
      return 0
    fi
    set_var JANUS_BAO_CA_FILE /etc/janus-ops/openbao-tls/ca.crt
  else
    ask JANUS_BAO_ADDR "Address of the secret manager." "https://bao.example:8200" || return 0
    ask JANUS_BAO_ROLE_ID "AppRole role ID." "" || return 0
    ask_secret JANUS_BAO_SECRET_ID "AppRole secret ID." || return 0
    if [ -z "$(get JANUS_BAO_ADDR)" ] || [ -z "$(get JANUS_BAO_ROLE_ID)" ] || [ -z "$(get JANUS_BAO_SECRET_ID)" ]; then
      msg "Address, role ID and secret ID are all needed: the backend is left as it was."
      return 0
    fi
  fi
  set_var JANUS_SECRET_BACKEND "$new"
}

s_agents() {
  ask JANUS_AGENT_SERVER_URL "URL the agents connect to (empty = the one used in the browser)." "" || return 0
  while :; do
    ask JANUS_AGENT_INTERVAL_S "Telemetry interval in seconds (5-15)." 10 || return 0
    [[ "${VAL[JANUS_AGENT_INTERVAL_S]}" =~ ^([5-9]|1[0-5])$ ]] && break
    msg "Choose a number from 5 to 15."
    VAL[JANUS_AGENT_INTERVAL_S]=10
  done
  ask JANUS_AGENT_RELEASE_PUBLIC_KEY "Public key of the agent release key (empty = no self-update)." "" || return 0
  if [ -f "$DIR/compose.release.yaml" ]; then
    local on=n; has COMPOSE_FILE : compose.release.yaml && on=y
    yesno "Use signed agent binaries from a directory of this host\n(only for hand-signed builds)?" "$on" || return 0
    if [ "$REPLY" = y ]; then
      ask JANUS_AGENT_RELEASE_DIR "Directory with the signed binaries and .sig files." "" || return 0
      if [ -n "$(get JANUS_AGENT_RELEASE_DIR)" ]; then overlay compose.release.yaml y; else overlay compose.release.yaml n; fi
    else
      overlay compose.release.yaml n
    fi
  fi
}

s_ai() {
  local on=n; [ -n "$(get JANUS_AI_BASE_URL)" ] && on=y
  msg "AI providers can also be added later in the console (Settings -> AI providers)."
  yesno "Set the AI Copilot endpoint here?" "$on" || return 0
  if [ "$REPLY" = y ]; then
    while :; do
      ask JANUS_AI_BASE_URL "OpenAI-compatible endpoint (http:// or https://...)." "" || return 0
      [[ "${VAL[JANUS_AI_BASE_URL]}" =~ ^https?://. ]] && break
      msg "The endpoint must start with http:// or https://"
    done
    ask JANUS_AI_MODEL "Model name." "" || return 0
    ask_secret JANUS_AI_API_KEY "API key (if the endpoint needs one)." || return 0
  elif [ "$on" = y ]; then
    set_var JANUS_AI_BASE_URL ""
  fi
  [ -f "$DIR/compose.mcp.yaml" ] || return 0
  local mcp=n; has COMPOSE_FILE : compose.mcp.yaml && mcp=y
  yesno "Let the Copilot start MCP servers?\n\nWARNING: this mounts the host's Docker socket into the app,\nwhich is root-equivalent on this host." "$mcp" || return 0
  if [ "$REPLY" = y ]; then
    overlay compose.mcp.yaml y
    local sock gid; sock="$(get JANUS_DOCKER_SOCKET /var/run/docker.sock)"
    gid="$(stat -c %g "$sock" 2>/dev/null || echo 0)"
    set_var JANUS_DOCKER_GID "$gid"
  else
    overlay compose.mcp.yaml n
  fi
}

s_other() {
  menu "Log level" "$(get JANUS_LOG_LEVEL INFO)" DEBUG "verbose" INFO "normal" WARNING "problems only" ERROR "errors only" || return 0
  set_var JANUS_LOG_LEVEL "$REPLY"
  local tz; tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  ask TZ "Time zone of the directory service." "${tz:-Etc/UTC}" || return 0
  yesno "Allow approving workflow steps with Telegram buttons?" "$([ "$(get JANUS_TELEGRAM_APPROVALS false)" = true ] && echo y || echo n)" || return 0
  set_var JANUS_TELEGRAM_APPROVALS "$([ "$REPLY" = y ] && echo true || echo false)"
}

# ------------------------------------------------------------------ review and write
is_secret() { [[ "$1" =~ (PASSWORD|SECRET_KEY|SECRET_ID|_SECRET|JWT|KEY_SEED|API_KEY|COMMUNITIES|V3_USERS|FORWARD) ]]; }

SECRETS=(POSTGRES_PASSWORD LLDAP_JWT_SECRET LLDAP_KEY_SEED LLDAP_ADMIN_PASSWORD
  LDAP_BIND_PASSWORD LDAP_MANAGER_PASSWORD JANUS_SECRET_KEY)

problems() { # one line per thing that would stop the stack
  if has COMPOSE_FILE : compose.external-directory.yaml; then
    local k
    for k in EXT_LDAP_URL EXT_LDAP_BASE_DN EXT_LDAP_BIND_DN EXT_LDAP_BIND_PASSWORD; do
      [ -n "$(get "$k")" ] || echo "external directory: $k is empty"
    done
  fi
  if [ -n "$(get JANUS_OIDC_ISSUER)" ]; then
    [ -n "$(get JANUS_OIDC_CLIENT_ID)" ] || echo "OIDC: JANUS_OIDC_CLIENT_ID is empty"
    [ -n "$(get JANUS_OIDC_REDIRECT_URL)" ] || echo "OIDC: JANUS_OIDC_REDIRECT_URL is empty"
  fi
  if has COMPOSE_PROFILES , snmp-traps && [ -z "$(get JANUS_SNMP_TRAP_COMMUNITIES)$(get JANUS_SNMP_TRAP_V3_USERS)" ]; then
    echo "SNMP traps: set a community or an SNMPv3 user"
  fi
}

summary() {
  printf 'Files    : %s\n' "$(get COMPOSE_FILE)"
  printf 'Profiles : %s\n' "$(get COMPOSE_PROFILES -)"
  printf 'Version  : %s\n' "$(get JANUS_VERSION "$default_version")"
  printf 'Address  : https://%s:%s  (TLS %s)\n' "$(get JANUS_DOMAIN localhost)" "$(get JANUS_HTTPS_PORT 443)" "$(get JANUS_TLS internal)"
  printf '\nChanged values:\n'
  local k
  for k in "${CHANGED[@]:-}"; do
    [ -n "$k" ] || continue
    if is_secret "$k"; then
      printf '  %s=%s\n' "$k" "$([ -n "${VAL[$k]}" ] && echo '********' || echo '')"
    else
      printf '  %s=%s\n' "$k" "${VAL[$k]}"
    fi
  done
}

write_env() {
  local k added=() tmp backup="" src
  # secrets: generated only when missing or empty, never replaced
  for k in "${SECRETS[@]}"; do
    [ -n "$(get "$k")" ] || { set_var "$k" "$(rand_hex 32)"; added+=("$k"); }
  done
  if ! has COMPOSE_FILE : compose.external-directory.yaml && [ -z "$(get JANUS_ADMIN_PASSWORD)" ] && [ "$EXISTING" = n ]; then
    set_var JANUS_ADMIN_PASSWORD "$(rand_hex 10)"
    added+=(JANUS_ADMIN_PASSWORD)
  fi
  [ -n "$(get JANUS_VERSION)" ] || [ -z "$default_version" ] || set_var JANUS_VERSION "$default_version"

  umask 077
  src="$ENVFILE"
  if [ "$EXISTING" = n ]; then src="$DIR/.env.example"; [ -f "$src" ] || src=/dev/null; fi
  tmp="$(mktemp "$DIR/.env.tmp.XXXXXX")"
  trap 'rm -f "${tmp:-}"' EXIT

  local -A pending=() done_keys=()
  for k in "${CHANGED[@]}"; do pending[$k]=1; done
  local line key
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)= ]] && [ -n "${pending[${BASH_REMATCH[1]}]-}" ]; then
      key="${BASH_REMATCH[1]}"
      [ -n "${done_keys[$key]-}" ] && continue
      printf '%s=%s\n' "$key" "$(quote "${VAL[$key]}")"
      done_keys[$key]=1
    else
      printf '%s\n' "$line"
    fi
  done < "$src" > "$tmp"

  local header=n
  for k in "${CHANGED[@]}"; do
    [ -z "${done_keys[$k]-}" ] || continue
    [ "$header" = y ] || { printf '\n# --- added by scripts/configure.sh\n' >> "$tmp"; header=y; }
    printf '%s=%s\n' "$k" "$(quote "${VAL[$k]}")" >> "$tmp"
  done

  if [ -f "$ENVFILE" ]; then
    backup="$ENVFILE.bak-$(date +%Y%m%d%H%M%S)"
    cp -p "$ENVFILE" "$backup"
    chmod 600 "$backup"
    chmod --reference="$ENVFILE" "$tmp"
    chown --reference="$ENVFILE" "$tmp" 2>/dev/null || true
  fi
  mv -f "$tmp" "$ENVFILE"
  trap - EXIT

  echo
  echo "written: $ENVFILE"
  [ -z "$backup" ] || echo "previous version: $backup"
  [ "${#added[@]}" -eq 0 ] || echo "generated secrets: ${added[*]}"
  if [[ " ${added[*]:-} " == *" JANUS_ADMIN_PASSWORD "* ]]; then
    echo "initial administrator: $(get JANUS_ADMIN_USERNAME janus-admin), password in .env (JANUS_ADMIN_PASSWORD)"
  fi
}

check_and_next() {
  if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
    # variables exported in this shell would win over .env: check the file alone
    if (cd "$DIR" && env -u COMPOSE_FILE -u COMPOSE_PROFILES docker compose config -q); then
      echo "docker compose config: OK"
    else
      echo "docker compose config reported the errors above: run this tool again to fix them" >&2
      return 1
    fi
  else
    echo "docker compose not found here: the configuration was not checked"
  fi
  echo
  echo "Next:"
  if has COMPOSE_PROFILES , openbao && [ -z "$(get JANUS_BAO_SECRET_ID)" ]; then
    echo "  $(dirname "$DIR")/scripts/openbao-setup.sh"
  fi
  if has COMPOSE_FILE : compose.build.yaml; then
    echo "  cd $DIR && docker compose up -d --build"
  else
    echo "  cd $DIR && docker compose up -d"
  fi
}

review() { # returns 0 when written
  local bad; bad="$(problems)"
  if [ -n "$bad" ]; then
    msg "Fix these first:\n\n$bad"
    return 1
  fi
  if [ "$UI" = text ]; then
    printf '\n%s\n' "$(summary)" >&2
  else
    local f; f="$(mktemp)"
    summary > "$f"
    if [ "$UI" = whiptail ]; then TITLE="Review (Tab, then Enter)" box --scrolltext --textbox "$f" 22 78 || true; else box --textbox "$f" 22 78 || true; fi
    rm -f "$f"
  fi
  yesno "Write $ENVFILE?" y || return 1
  [ "$REPLY" = y ] || return 1
  write_env
}

# ------------------------------------------------------------------ main
if [ "$EXISTING" = n ] && command -v docker >/dev/null &&
  docker volume inspect janus-ops_pg_data >/dev/null 2>&1; then
  msg "There is no .env here, but the database volume janus-ops_pg_data already exists.\n\nNew secrets would not open the old data: restore the previous .env before going on."
  yesno "Continue anyway?" n || exit 0
  [ "$REPLY" = y ] || exit 1
fi

if [ "$EXISTING" = y ] && ! grep -q '^COMPOSE_FILE=' "$ENVFILE"; then
  msg "This .env does not list its compose files yet.\n\nIf you start the stack with extra '-f compose.<name>.yaml' overlays, choose them again here (directory, agents, AI), or they will not be part of the configuration."
fi

last=endpoint
while :; do
  if menu "$DIR\nChoose a section, then 'save'." "$last" \
    endpoint "Address, TLS, ports" \
    image "Image and version" \
    directory "LDAP: included or external" \
    oidc "Single sign-on (OpenID Connect)" \
    services "Optional services (profiles)" \
    secrets "Master key / secret manager" \
    agents "Agents" \
    ai "AI Copilot and MCP" \
    other "Logs, time zone, Telegram" \
    save "Review and write .env" \
    quit "Leave without writing"; then
    last="$REPLY"
  else
    REPLY=quit
  fi
  case "$REPLY" in
    endpoint) s_endpoint ;;
    image) s_image ;;
    directory) s_directory ;;
    oidc) s_oidc ;;
    services) s_services ;;
    secrets) s_secrets ;;
    agents) s_agents ;;
    ai) s_ai ;;
    other) s_other ;;
    save) if review; then break; fi ;;
    quit) echo "nothing written"; exit 0 ;;
  esac
done

check_and_next
