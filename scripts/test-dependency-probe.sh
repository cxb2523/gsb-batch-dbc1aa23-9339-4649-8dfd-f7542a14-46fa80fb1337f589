#!/usr/bin/env bash
# =============================================================
# Acceptance test for deployments/dependency-probe.sh
# =============================================================
# Verifies the probe-based external/embedded decision used by
# docker-entrypoint.sh, with both reachable and unreachable
# addresses, and checks exit codes:
#
#   - no URLs provided            -> embedded, exit 0
#   - reachable DATABASE_URL      -> external, exit 0
#   - unreachable DATABASE_URL    -> [FATAL], non-zero exit
#   - reachable REDIS_URL         -> external, exit 0
#   - unreachable REDIS_URL       -> [FATAL], non-zero exit
#   - localhost REDIS_URL         -> embedded (backward compatible)
#   - forced-external overrides   -> probed even on localhost
#   - probe timeout watchdog      -> bounded runtime, no stray processes
#
# Runs locally with only sh + bash. A reachable address is provided
# by a throwaway TCP listener on 127.0.0.1 (perl or python3, whichever
# is available); reachable-address tests are skipped if neither exists.
#
# Usage:  bash scripts/test-dependency-probe.sh
# =============================================================

set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROBE="$REPO_ROOT/deployments/dependency-probe.sh"
ENTRYPOINT="$REPO_ROOT/deployments/docker-entrypoint.sh"
DOCKERFILE="$REPO_ROOT/Dockerfile"

PASS=0
FAIL=0
SKIP=0

ok()   { PASS=$((PASS+1)); echo "ok   - $1"; }
bad()  { FAIL=$((FAIL+1)); echo "FAIL - $1"; }
skip() { SKIP=$((SKIP+1)); echo "skip - $1"; }

# Run the probe standalone in a clean environment.
# Override probe timing per call with: T_TIMEOUT=.. T_RETRIES=.. T_DELAY=.. run_probe VAR=val ...
OUT=""
RC=0
run_probe() {
    OUT=$(env -i PATH="$PATH" \
        PROBE_TIMEOUT="${T_TIMEOUT:-2}" \
        PROBE_RETRIES="${T_RETRIES:-2}" \
        PROBE_RETRY_DELAY="${T_DELAY:-1}" \
        "$@" sh "$PROBE" 2>&1)
    RC=$?
}

# -------------------------------------------------------------
# 0. Static checks: syntax + wiring
# -------------------------------------------------------------
echo "--- static checks ---"

if sh -n "$PROBE" 2>/dev/null && sh -n "$ENTRYPOINT" 2>/dev/null; then
    ok "dependency-probe.sh and docker-entrypoint.sh pass 'sh -n' syntax check"
else
    bad "syntax error in dependency-probe.sh or docker-entrypoint.sh"
fi

if grep -q 'dependency-probe.sh' "$ENTRYPOINT"; then
    ok "docker-entrypoint.sh sources dependency-probe.sh"
else
    bad "docker-entrypoint.sh does not reference dependency-probe.sh"
fi

if grep -q 'COPY deployments/dependency-probe.sh' "$DOCKERFILE"; then
    ok "Dockerfile copies dependency-probe.sh into the image"
else
    bad "Dockerfile does not copy dependency-probe.sh"
fi

if grep -q 'DB_PROBE_SUMMARY' "$ENTRYPOINT" && grep -q 'REDIS_PROBE_SUMMARY' "$ENTRYPOINT"; then
    ok "entrypoint startup summary includes probe results"
else
    bad "entrypoint startup summary is missing probe results"
fi

# -------------------------------------------------------------
# 1. No external addresses -> embedded, exit 0
# -------------------------------------------------------------
echo "--- embedded defaults ---"

run_probe
if [ "$RC" -eq 0 ] \
    && echo "$OUT" | grep -q '^EMBEDDED_DB=true$' \
    && echo "$OUT" | grep -q '^EMBEDDED_REDIS=true$' \
    && echo "$OUT" | grep -q '^DATABASE_URL=postgres://.*@localhost:5432/' \
    && echo "$OUT" | grep -q '^REDIS_URL=redis://.*@localhost:6379$'; then
    ok "no URLs -> embedded PostgreSQL + Redis, exit 0, default URLs set"
else
    bad "no URLs -> expected embedded/exit 0 (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
fi

# -------------------------------------------------------------
# 2. Reachable external addresses -> external, exit 0
# -------------------------------------------------------------
echo "--- reachable external addresses ---"

LISTENER_PID=""
LISTEN_PORT=""
if command -v perl >/dev/null 2>&1 && perl -MIO::Socket::INET -e1 2>/dev/null; then
    LISTEN_PORT=$(perl -MIO::Socket::INET -e \
        'my $s=IO::Socket::INET->new(LocalAddr=>"127.0.0.1",Listen=>1,Proto=>"tcp") or die; print $s->sockport')
    perl -MIO::Socket::INET -e \
        'my $s=IO::Socket::INET->new(LocalAddr=>"127.0.0.1:".$ARGV[0],Listen=>5,ReuseAddr=>1,Proto=>"tcp") or die $!;
         while (my $c=$s->accept) { close $c }' "$LISTEN_PORT" &
    LISTENER_PID=$!
elif command -v python3 >/dev/null 2>&1; then
    LISTEN_PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
    python3 -m http.server "$LISTEN_PORT" --bind 127.0.0.1 >/dev/null 2>&1 &
    LISTENER_PID=$!
fi

sleep 1
if [ -n "$LISTENER_PID" ] && kill -0 "$LISTENER_PID" 2>/dev/null; then
    run_probe DATABASE_URL="postgres://u:p@127.0.0.1:${LISTEN_PORT}/db?sslmode=disable"
    if [ "$RC" -eq 0 ] \
        && echo "$OUT" | grep -q '^EMBEDDED_DB=false$' \
        && echo "$OUT" | grep -q '^DB_PROBE_SUMMARY=external (reachable'; then
        ok "reachable DATABASE_URL -> external, exit 0, summary reports probe result"
    else
        bad "reachable DATABASE_URL -> expected external/exit 0 (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
    fi

    # Repeat: the decision must be stable across runs (idempotent).
    run_probe DATABASE_URL="postgres://u:p@127.0.0.1:${LISTEN_PORT}/db?sslmode=disable"
    if [ "$RC" -eq 0 ] && echo "$OUT" | grep -q '^EMBEDDED_DB=false$'; then
        ok "repeated probe of reachable DATABASE_URL -> same decision (idempotent)"
    else
        bad "repeated probe of reachable DATABASE_URL gave different result (rc=$RC)"
    fi

    # A localhost URL is treated as embedded in auto mode (covered below),
    # so exercise the reachable-external path via the forced-external mode.
    run_probe EMBEDDED_REDIS=false REDIS_URL="redis://:secret@127.0.0.1:${LISTEN_PORT}"
    if [ "$RC" -eq 0 ] \
        && echo "$OUT" | grep -q '^EMBEDDED_REDIS=false$' \
        && echo "$OUT" | grep -q '^REDIS_PROBE_SUMMARY=external (reachable'; then
        ok "reachable REDIS_URL -> external, exit 0, summary reports probe result"
    else
        bad "reachable REDIS_URL -> expected external/exit 0 (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
    fi
else
    skip "reachable-address tests (no perl/python3 available to run a local TCP listener)"
fi

# -------------------------------------------------------------
# 3. Unreachable external addresses -> [FATAL], non-zero exit
# -------------------------------------------------------------
echo "--- unreachable external addresses ---"

# 127.0.0.1:1 is guaranteed refused (nothing listens on port 1).
run_probe DATABASE_URL="postgres://u:p@127.0.0.1:1/db?sslmode=disable"
if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q 'FATAL.*DATABASE_URL\|DATABASE_URL.*unreachable'; then
    ok "unreachable DATABASE_URL -> clear error, non-zero exit ($RC)"
else
    bad "unreachable DATABASE_URL -> expected [FATAL] + non-zero exit (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
fi

run_probe REDIS_URL="redis://:secret@10.255.255.1:6379"
if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q 'FATAL.*REDIS_URL\|REDIS_URL.*unreachable'; then
    ok "unreachable REDIS_URL -> clear error, non-zero exit ($RC)"
else
    bad "unreachable REDIS_URL -> expected [FATAL] + non-zero exit (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
fi

# Unroutable host: the timeout must bound the wait (no indefinite hang).
T_TIMEOUT=2 T_RETRIES=1 START=$(date +%s)
run_probe DATABASE_URL="postgres://u:p@10.255.255.1:5432/db"
ELAPSED=$(( $(date +%s) - START ))
if [ "$RC" -ne 0 ] && [ "$ELAPSED" -lt 20 ]; then
    ok "unroutable DATABASE_URL -> non-zero exit within timeout bound (${ELAPSED}s)"
else
    bad "unroutable DATABASE_URL -> rc=$RC after ${ELAPSED}s (expected fast non-zero exit)"
fi

# -------------------------------------------------------------
# 4. localhost REDIS_URL -> embedded (backward compatible)
# -------------------------------------------------------------
echo "--- localhost / forced-mode handling ---"

run_probe REDIS_URL="redis://:infrapilot@localhost:6379"
if [ "$RC" -eq 0 ] && echo "$OUT" | grep -q '^EMBEDDED_REDIS=true$'; then
    ok "REDIS_URL pointing at localhost -> embedded, exit 0 (no probe of not-yet-started embedded Redis)"
else
    bad "localhost REDIS_URL -> expected embedded/exit 0 (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
fi

# Forced external mode must probe even localhost, and fail when refused.
run_probe EMBEDDED_REDIS=false REDIS_URL="redis://:secret@127.0.0.1:1"
if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q 'FATAL'; then
    ok "EMBEDDED_REDIS=false + unreachable localhost REDIS_URL -> [FATAL], non-zero exit"
else
    bad "EMBEDDED_REDIS=false + unreachable REDIS_URL -> expected non-zero exit (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
fi

# Forced external without a URL is a configuration error.
run_probe EMBEDDED_DB=false
if [ "$RC" -ne 0 ] && echo "$OUT" | grep -q 'FATAL'; then
    ok "EMBEDDED_DB=false without DATABASE_URL -> [FATAL], non-zero exit"
else
    bad "EMBEDDED_DB=false without DATABASE_URL -> expected non-zero exit (rc=$RC)"; echo "$OUT" | sed 's/^/     /'
fi

# -------------------------------------------------------------
# 5. Timeout watchdog leaves no stray processes
# -------------------------------------------------------------
echo "--- watchdog cleanup ---"

WATCHDOG_RAN=0
if ( PROBE_LIB_ONLY=1; . "$PROBE"; type run_with_timeout >/dev/null 2>&1 ) 2>/dev/null; then
    WATCHDOG_RAN=1
    START=$(date +%s)
    ( PROBE_LIB_ONLY=1; . "$PROBE"; run_with_timeout 2 sleep 31337 ) >/dev/null 2>&1
    WRC=$?
    ELAPSED=$(( $(date +%s) - START ))
    STRAY=""
    if command -v ps >/dev/null 2>&1; then
        sleep 3  # give a leaked watchdog time to become visible
        STRAY=$(ps 2>/dev/null | grep '31337' | grep -v grep || true)
    fi
    if [ "$WRC" -ne 0 ] && [ "$ELAPSED" -lt 10 ] && [ -z "$STRAY" ]; then
        ok "run_with_timeout kills the probe at the deadline and leaves no stray processes (${ELAPSED}s)"
    else
        bad "run_with_timeout: rc=$WRC elapsed=${ELAPSED}s stray='$STRAY'"
    fi
fi
[ "$WATCHDOG_RAN" -eq 0 ] && skip "watchdog cleanup test (could not source probe library)"

# -------------------------------------------------------------
# Cleanup + summary
# -------------------------------------------------------------
if [ -n "$LISTENER_PID" ]; then
    kill "$LISTENER_PID" 2>/dev/null
    wait "$LISTENER_PID" 2>/dev/null
fi

echo ""
echo "================================================"
echo "  passed: $PASS   failed: $FAIL   skipped: $SKIP"
echo "================================================"
[ "$FAIL" -eq 0 ]
