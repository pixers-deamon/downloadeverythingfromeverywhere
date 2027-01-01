#!/bin/bash
set -uo pipefail

PORT="${PORT:-7860}"
export PORT
export SITE_URL="${SITE_URL:-${RENDER_EXTERNAL_URL:-http://localhost:${PORT}}}"

cd /app

API_PID=""
WEB_PID=""
CADDY_PID=""
STOPPED=0
DELAY_API=2
DELAY_WEB=2
DELAY_CADDY=2
API_STARTED=0
WEB_STARTED=0
CADDY_STARTED=0

start_api() {
	cd /app
	python -m uvicorn api.main:app --host 127.0.0.1 --port 8080 --workers 1 --no-access-log &
	API_PID=$!
	API_STARTED=$(date +%s)
}

start_web() {
	cd /app/web
	node node_modules/vinext/dist/cli.js start --hostname 127.0.0.1 --port 3000 &
	WEB_PID=$!
	WEB_STARTED=$(date +%s)
}

start_caddy() {
	caddy run --config /app/Caddyfile --adapter caddyfile &
	CADDY_PID=$!
	CADDY_STARTED=$(date +%s)
}

alive() {
	[ -n "$1" ] && kill -0 "$1" 2>/dev/null
}

cleanup() {
	[ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null
	[ -n "$WEB_PID" ] && kill "$WEB_PID" 2>/dev/null
	[ -n "$CADDY_PID" ] && kill "$CADDY_PID" 2>/dev/null
	wait 2>/dev/null || true
}

trap 'STOPPED=1; cleanup; exit 0' TERM INT

wait_for() {
	local port="$1" pid="$2"
	for _ in $(seq 1 120); do
		kill -0 "$pid" 2>/dev/null || return 1
		if (exec 3<>"/dev/tcp/127.0.0.1/${port}") 2>/dev/null; then
			exec 3>&- 3<&-
			return 0
		fi
		sleep 0.5
	done
	return 1
}

start_api
start_web

if ! wait_for 8080 "$API_PID" || ! wait_for 3000 "$WEB_PID"; then
	echo "backend failed to start" >&2
	cleanup
	exit 1
fi

start_caddy

# Supervisor loop: restart any child that dies instead of taking the
# whole site down with it. Backoff doubles per crash (2s -> 30s cap).
while [ "$STOPPED" -eq 0 ]; do
	sleep 2

	if ! alive "$API_PID"; then
		now=$(date +%s)
		if [ $((now - API_STARTED)) -gt 60 ]; then DELAY_API=2; fi
		echo "api exited; restarting in ${DELAY_API}s" >&2
		sleep "$DELAY_API"
		[ "$STOPPED" -eq 1 ] && break
		start_api
		wait_for 8080 "$API_PID" || true
		DELAY_API=$((DELAY_API * 2)); [ "$DELAY_API" -gt 30 ] && DELAY_API=30
	fi

	if ! alive "$WEB_PID"; then
		now=$(date +%s)
		if [ $((now - WEB_STARTED)) -gt 60 ]; then DELAY_WEB=2; fi
		echo "web exited; restarting in ${DELAY_WEB}s" >&2
		sleep "$DELAY_WEB"
		[ "$STOPPED" -eq 1 ] && break
		start_web
		wait_for 3000 "$WEB_PID" || true
		DELAY_WEB=$((DELAY_WEB * 2)); [ "$DELAY_WEB" -gt 30 ] && DELAY_WEB=30
	fi

	if ! alive "$CADDY_PID"; then
		now=$(date +%s)
		if [ $((now - CADDY_STARTED)) -gt 60 ]; then DELAY_CADDY=2; fi
		echo "caddy exited; restarting in ${DELAY_CADDY}s" >&2
		sleep "$DELAY_CADDY"
		[ "$STOPPED" -eq 1 ] && break
		start_caddy
		DELAY_CADDY=$((DELAY_CADDY * 2)); [ "$DELAY_CADDY" -gt 30 ] && DELAY_CADDY=30
	fi
done

cleanup
exit 0
