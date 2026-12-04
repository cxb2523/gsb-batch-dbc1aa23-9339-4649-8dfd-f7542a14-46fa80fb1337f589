#!/bin/sh
# =============================================================
# InfraPilot - External Dependency Probe
# =============================================================
# Decides whether DATABASE_URL / REDIS_URL describe reachable
# external services, or whether the embedded PostgreSQL / Redis
# should be initialized instead.
#
# This file is SOURCED by docker-entrypoint.sh (it exports
# EMBEDDED_DB / EMBEDDED_REDIS, the effective DATABASE_URL /
# REDIS_URL, and the DB_PROBE_SUMMARY / REDIS_PROBE_SUMMARY
# result strings into the entrypoint's environment). It can also
# be EXECUTED standalone, in which case it prints the resulting
# configuration and exits 0, or exits non-zero when an explicitly
# configured external dependency is unreachable.
#
# Behavior:
#   - No DATABASE_URL / REDIS_URL        -> embedded (unchanged default path)
#   - Explicit external address provided -> probed with timeout + retries;
#                                           reachable  => external
#                                           unreachable => [FATAL] + exit 1
#                                           (never silently falls back)
#   - REDIS_URL pointing at localhost    -> embedded (the embedded Redis
#                                           listens on localhost; force
#                                           external with EMBEDDED_REDIS=false)
#
# Configuration (all optional):
#   PROBE_TIMEOUT       Seconds to wait for one probe attempt (default: 5)
#   PROBE_RETRIES       Probe attempts before giving up         (default: 3)
#   PROBE_RETRY_DELAY   Seconds between attempts                (default: 2)
#   EMBEDDED_DB         "true"/"false" to force a mode, unset = auto-detect
#   EMBEDDED_REDIS      "true"/"false" to force a mode, unset = auto-detect
#
# Set PROBE_LIB_ONLY=1 to source only the functions without running
# the detection (used by scripts/test-dependency-probe.sh).
# =============================================================

# -------------------------------------------------------------
# Helpers
# -------------------------------------------------------------

# Run a command with a watchdog timeout. Returns the command's exit
# status (143 if the watchdog had to kill it). The watchdog is always
# reaped, so no stray processes are left behind either way.
run_with_timeout() {
    _rwt_secs=$1; shift
    "$@" &
    _rwt_pid=$!
    ( sleep "$_rwt_secs"; kill "$_rwt_pid" 2>/dev/null ) &
    _rwt_watchdog=$!
    wait "$_rwt_pid" 2>/dev/null
    _rwt_rc=$?
    kill "$_rwt_watchdog" 2>/dev/null
    wait "$_rwt_watchdog" 2>/dev/null
    return "$_rwt_rc"
}

# Extract "host:port" from a URL (scheme://[user[:pass]@]host[:port][/path][?query])
url_hostport() {
    _uhp=${1#*://}
    _uhp=${_uhp%%[/?#]*}
    _uhp=${_uhp##*@}
    printf '%s' "$_uhp"
}

url_host() {
    _uh=$(url_hostport "$1")
    case "$_uh" in
        \[*\]*) _uh=${_uh#\[}; _uh=${_uh%%\]*} ;;  # [IPv6]:port
        *)      _uh=${_uh%%:*} ;;
    esac
    printf '%s' "$_uh"
}

url_port() {
    _up=$(url_hostport "$1")
    case "$_up" in
        \[*\]*) _up=${_up##*\]}; _up=${_up#:} ;;   # [IPv6]:port -> port
        *:*)    _up=${_up##*:} ;;
        *)      _up="" ;;
    esac
    printf '%s' "$_up"
}

# Generic TCP connect probe with timeout. Uses whatever the image
# provides (bash /dev/tcp, else netcat).
tcp_probe() {
    if command -v bash >/dev/null 2>&1; then
        run_with_timeout "$PROBE_TIMEOUT" \
            bash -c 'exec 3<>/dev/tcp/"$1"/"$2"' _ "$1" "$2" 2>/dev/null
    elif command -v nc >/dev/null 2>&1; then
        run_with_timeout "$PROBE_TIMEOUT" nc -z "$1" "$2" >/dev/null 2>&1
    else
        echo "[probe] no TCP probe tool available (need bash, nc, pg_isready or redis-cli)" >&2
        return 127
    fi
}

# Protocol-level PostgreSQL probe (pg_isready understands a full
# connection URI); falls back to a TCP connect check.
probe_postgres() {
    if command -v pg_isready >/dev/null 2>&1; then
        run_with_timeout "$PROBE_TIMEOUT" \
            pg_isready -d "$1" -t "$PROBE_TIMEOUT" >/dev/null 2>&1
    else
        _pp_host=$(url_host "$1")
        _pp_port=$(url_port "$1")
        [ -n "$_pp_host" ] || return 1
        tcp_probe "$_pp_host" "${_pp_port:-5432}"
    fi
}

# Protocol-level Redis probe (PING via redis-cli, credentials come
# from the URL); falls back to a TCP connect check.
probe_redis() {
    if command -v redis-cli >/dev/null 2>&1; then
        _pr_out=$(run_with_timeout "$PROBE_TIMEOUT" \
            redis-cli -u "$1" --no-auth-warning ping 2>/dev/null)
        [ "$_pr_out" = "PONG" ]
    else
        _pr_host=$(url_host "$1")
        _pr_port=$(url_port "$1")
        [ -n "$_pr_host" ] || return 1
        tcp_probe "$_pr_host" "${_pr_port:-6379}"
    fi
}

# Probe with retries. Sets PROBE_LAST_ELAPSED / PROBE_LAST_ATTEMPTS /
# PROBE_LAST_ERROR for the summary and error messages.
probe_with_retry() {
    _pwr_kind=$1; _pwr_url=$2
    _pwr_start=$(date +%s)
    _pwr_attempt=1
    while [ "$_pwr_attempt" -le "$PROBE_RETRIES" ]; do
        if "probe_${_pwr_kind}" "$_pwr_url"; then
            PROBE_LAST_ELAPSED=$(( $(date +%s) - _pwr_start ))
            PROBE_LAST_ATTEMPTS=$_pwr_attempt
            PROBE_LAST_ERROR=""
            return 0
        fi
        if [ "$_pwr_attempt" -lt "$PROBE_RETRIES" ]; then
            echo "[probe] ${_pwr_kind} attempt ${_pwr_attempt}/${PROBE_RETRIES} failed; retrying in ${PROBE_RETRY_DELAY}s..."
            sleep "$PROBE_RETRY_DELAY"
        fi
        _pwr_attempt=$(( _pwr_attempt + 1 ))
    done
    PROBE_LAST_ELAPSED=$(( $(date +%s) - _pwr_start ))
    PROBE_LAST_ATTEMPTS=$PROBE_RETRIES
    PROBE_LAST_ERROR="connection failed after ${PROBE_RETRIES} attempt(s)"
    return 1
}

probe_fail() {
    echo "[FATAL] $1" >&2
    exit 1
}

# -------------------------------------------------------------
# Detection
# -------------------------------------------------------------

_probe_external_db() {
    echo "[*] DATABASE_URL provided - probing external PostgreSQL (timeout=${PROBE_TIMEOUT}s, retries=${PROBE_RETRIES})..."
    if probe_with_retry postgres "$DATABASE_URL"; then
        EMBEDDED_DB=false
        DB_PROBE_SUMMARY="external (reachable, probe took ${PROBE_LAST_ELAPSED}s, attempt ${PROBE_LAST_ATTEMPTS}/${PROBE_RETRIES})"
        echo "[*] External PostgreSQL is reachable (probe took ${PROBE_LAST_ELAPSED}s)"
    else
        probe_fail "DATABASE_URL is set but the PostgreSQL server is unreachable.
       ${PROBE_LAST_ERROR} (timeout ${PROBE_TIMEOUT}s per attempt).
       Fix DATABASE_URL, or unset it to use the embedded PostgreSQL.
       Refusing to start instead of silently falling back to the embedded
       database, which would split your data across two clusters."
    fi
}

_probe_external_redis() {
    echo "[*] REDIS_URL provided - probing external Redis (timeout=${PROBE_TIMEOUT}s, retries=${PROBE_RETRIES})..."
    if probe_with_retry redis "$REDIS_URL"; then
        EMBEDDED_REDIS=false
        REDIS_PROBE_SUMMARY="external (reachable, probe took ${PROBE_LAST_ELAPSED}s, attempt ${PROBE_LAST_ATTEMPTS}/${PROBE_RETRIES})"
        echo "[*] External Redis is reachable (probe took ${PROBE_LAST_ELAPSED}s)"
    else
        probe_fail "REDIS_URL is set but the Redis server is unreachable.
       ${PROBE_LAST_ERROR} (timeout ${PROBE_TIMEOUT}s per attempt).
       Fix REDIS_URL, or unset it to use the embedded Redis.
       Refusing to start instead of silently falling back to the embedded
       Redis, which would hide the misconfiguration."
    fi
}

dependency_probe_main() {
    PROBE_TIMEOUT="${PROBE_TIMEOUT:-5}"
    PROBE_RETRIES="${PROBE_RETRIES:-3}"
    PROBE_RETRY_DELAY="${PROBE_RETRY_DELAY:-2}"
    POSTGRES_USER="${POSTGRES_USER:-infrapilot}"
    POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-infrapilot}"
    POSTGRES_DB="${POSTGRES_DB:-infrapilot}"
    REDIS_PASSWORD="${REDIS_PASSWORD:-infrapilot}"
    export PROBE_TIMEOUT PROBE_RETRIES PROBE_RETRY_DELAY

    # ---------------- PostgreSQL ----------------
    case "${EMBEDDED_DB:-auto}" in
        true)
            EMBEDDED_DB=true
            DB_PROBE_SUMMARY="embedded (forced with EMBEDDED_DB=true)"
            echo "[*] Using embedded PostgreSQL (forced with EMBEDDED_DB=true)"
            ;;
        false)
            [ -n "$DATABASE_URL" ] || probe_fail "EMBEDDED_DB=false requires DATABASE_URL to be set."
            _probe_external_db
            ;;
        *)
            if [ -n "$DATABASE_URL" ]; then
                _probe_external_db
            else
                EMBEDDED_DB=true
                DB_PROBE_SUMMARY="embedded (no DATABASE_URL provided)"
                echo "[*] No DATABASE_URL provided - using embedded PostgreSQL"
            fi
            ;;
    esac
    if [ "$EMBEDDED_DB" = "true" ]; then
        DATABASE_URL="postgres://${POSTGRES_USER}:${POSTGRES_PASSWORD}@localhost:5432/${POSTGRES_DB}?sslmode=disable"
    fi
    export EMBEDDED_DB DATABASE_URL DB_PROBE_SUMMARY

    # ---------------- Redis ----------------
    case "${EMBEDDED_REDIS:-auto}" in
        true)
            EMBEDDED_REDIS=true
            REDIS_PROBE_SUMMARY="embedded (forced with EMBEDDED_REDIS=true)"
            echo "[*] Using embedded Redis (forced with EMBEDDED_REDIS=true)"
            ;;
        false)
            [ -n "$REDIS_URL" ] || probe_fail "EMBEDDED_REDIS=false requires REDIS_URL to be set."
            _probe_external_redis
            ;;
        *)
            if [ -z "$REDIS_URL" ]; then
                EMBEDDED_REDIS=true
                REDIS_PROBE_SUMMARY="embedded (no REDIS_URL provided)"
                echo "[*] No REDIS_URL provided - using embedded Redis"
            else
                _redis_host=$(url_host "$REDIS_URL")
                case "$_redis_host" in
                    localhost|127.0.0.1|::1|"")
                        # The embedded Redis listens on localhost; a
                        # localhost URL cannot refer to anything else.
                        EMBEDDED_REDIS=true
                        REDIS_PROBE_SUMMARY="embedded (REDIS_URL points at localhost; using embedded Redis)"
                        echo "[*] REDIS_URL points at localhost - using embedded Redis (set EMBEDDED_REDIS=false to force external)"
                        ;;
                    *)
                        _probe_external_redis
                        ;;
                esac
            fi
            ;;
    esac
    if [ "$EMBEDDED_REDIS" = "true" ]; then
        REDIS_URL="redis://:${REDIS_PASSWORD}@localhost:6379"
    fi
    export EMBEDDED_REDIS REDIS_URL REDIS_PROBE_SUMMARY
}

# Run the detection unless only the function library was requested.
if [ "${PROBE_LIB_ONLY:-0}" != "1" ]; then
    dependency_probe_main
    if ! (return 0 2>/dev/null); then
        # Executed standalone (not sourced): print the resulting
        # configuration so the decision can be inspected and tested.
        echo ""
        echo "EMBEDDED_DB=$EMBEDDED_DB"
        echo "EMBEDDED_REDIS=$EMBEDDED_REDIS"
        echo "DATABASE_URL=$DATABASE_URL"
        echo "REDIS_URL=$REDIS_URL"
        echo "DB_PROBE_SUMMARY=$DB_PROBE_SUMMARY"
        echo "REDIS_PROBE_SUMMARY=$REDIS_PROBE_SUMMARY"
    fi
fi
