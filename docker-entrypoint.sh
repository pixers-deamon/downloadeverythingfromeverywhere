#!/bin/bash
set -euo pipefail

PORT="${PORT:-7860}"
export PORT
export SITE_URL="${SITE_URL:-${RENDER_EXTERNAL_URL:-http://localhost:${PORT}}}"

cd /app
python -m uvicorn api.main:app --host 127.0.0.1 --port 8080 --workers 1 --no-access-log &
API_PID=$!

cd /app/web
node node_modules/vinext/dist/cli.js start --hostname 127.0.0.1 --port 3000 &
WEB_PID=$!

cleanup() {
	kill "$API_PID" "$WEB_PID" "${CADDY_PID:-}" 2>/dev/null || true
}

trap cleanup TERM INT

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

if ! wait_for 8080 "$API_PID" || ! wait_for 3000 "$WEB_PID"; then
	echo "backend failed to start" >&2
	cleanup
	exit 1
fi

caddy run --config /app/Caddyfile --adapter caddyfile &
CADDY_PID=$!

set +e
wait -n
STATUS=$?
set -e
cleanup
wait 2>/dev/null || true
exit "$STATUS"
