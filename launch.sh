#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
HOST="${GSE_HOST:-127.0.0.1}"
PORT="${GSE_PORT:-8765}"
OPEN_BROWSER=1
ACTION="start"
BG_MODE=0

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Launch the GSE-DAC Hardware DSP Console (GS3 8888:1234).

Options:
  --host <addr>   Bind host (default: ${HOST}, or \$GSE_HOST)
  --port <num>    Bind port (default: ${PORT}, or \$GSE_PORT)
  --no-open       Do not automatically open the browser
  -b, --bg        Run in the background (logs & PID in /tmp)
  --status        Check whether the console is running
  --stop          Stop a running console instance
  -h, --help      Show this help message and exit
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --host)
            [[ $# -ge 2 ]] || { echo "Error: --host requires a value." >&2; exit 1; }
            HOST="$2"
            shift 2
            ;;
        --port)
            [[ $# -ge 2 ]] || { echo "Error: --port requires a value." >&2; exit 1; }
            PORT="$2"
            shift 2
            ;;
        --no-open)
            OPEN_BROWSER=0
            shift
            ;;
        -b|--bg)
            BG_MODE=1
            shift
            ;;
        --status)
            ACTION="status"
            shift
            ;;
        --stop)
            ACTION="stop"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Error: Unknown option '$1'. Use --help for usage." >&2
            exit 1
            ;;
    esac
done

PID_FILE="/tmp/gse-dac-console-${PORT}.pid"
LOG_FILE="/tmp/gse-dac-console-${PORT}.log"
URL="http://${HOST}:${PORT}"

is_ready() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 1 "${URL}/" >/dev/null 2>&1
    else
        python3 - "$URL" <<'PY' >/dev/null 2>&1
import sys, urllib.request
with urllib.request.urlopen(sys.argv[1] + "/", timeout=1) as resp:
    sys.exit(0 if 200 <= resp.status < 400 else 1)
PY
    fi
}

open_browser() {
    if [[ "$OPEN_BROWSER" -eq 1 ]] && command -v xdg-open >/dev/null 2>&1; then
        if [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]]; then
            nohup xdg-open "$URL" >/dev/null 2>&1 &
        fi
    fi
}

find_pid() {
    if [[ -f "$PID_FILE" ]]; then
        local pid
        pid="$(<"$PID_FILE")"
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
        rm -f "$PID_FILE"
    fi

    local matched
    matched="$(pgrep -f "python3.*${SCRIPT_DIR}/app\\.py.*--port ${PORT}(\$|[[:space:]])" 2>/dev/null | head -n 1 || true)"
    if [[ -n "$matched" ]]; then
        echo "$matched"
        return 0
    fi
    return 1
}

wait_until_ready() {
    local pid="$1"
    local attempts=100
    for ((i = 0; i < attempts; i++)); do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 1
        fi
        if is_ready; then
            return 0
        fi
        sleep 0.1
    done
    return 2
}

do_status() {
    local pid=""
    if pid="$(find_pid)"; then
        if is_ready; then
            echo "GSE-DAC Console is running at ${URL} (PID ${pid})."
        else
            echo "GSE-DAC Console process is running (PID ${pid}), not yet responding at ${URL}."
        fi
        return 0
    fi
    if is_ready; then
        echo "GSE-DAC Console is responding at ${URL} (untracked PID)."
        return 0
    fi
    echo "GSE-DAC Console is not running on ${URL}."
    return 1
}

do_stop() {
    local pid=""
    if ! pid="$(find_pid)"; then
        if is_ready; then
            echo "Something is responding on ${URL}, but no matching app.py PID was found." >&2
            return 1
        fi
        echo "GSE-DAC Console is not running on ${URL}."
        return 0
    fi

    echo "Stopping GSE-DAC Console (PID ${pid})..."
    kill -TERM "$pid" 2>/dev/null || true

    for ((i = 0; i < 50; i++)); do
        if ! kill -0 "$pid" 2>/dev/null; then
            rm -f "$PID_FILE"
            echo "GSE-DAC Console stopped."
            return 0
        fi
        sleep 0.1
    done

    echo "Process did not exit gracefully; sending SIGKILL..." >&2
    kill -KILL "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
    echo "GSE-DAC Console stopped."
}

case "$ACTION" in
    status)
        do_status
        exit $?
        ;;
    stop)
        do_stop
        exit $?
        ;;
esac

if is_ready; then
    echo "GSE-DAC Console is already running at ${URL}"
    open_browser
    exit 0
fi

if [[ "$BG_MODE" -eq 1 ]]; then
    nohup python3 "${SCRIPT_DIR}/app.py" --host "$HOST" --port "$PORT" >"$LOG_FILE" 2>&1 &
    SERVER_PID=$!
    echo "$SERVER_PID" >"$PID_FILE"

    if wait_until_ready "$SERVER_PID"; then
        echo "GSE-DAC Console started in background at ${URL} (PID ${SERVER_PID})"
        echo "  Log:  ${LOG_FILE}"
        echo "  Stop: $(basename "$0") --port ${PORT} --stop"
        open_browser
        exit 0
    else
        status=$?
        rm -f "$PID_FILE"
        if [[ $status -eq 1 ]]; then
            echo "Error: GSE-DAC Console exited unexpectedly. Recent log output:" >&2
        else
            echo "Error: GSE-DAC Console did not become ready within 10s. Recent log output:" >&2
        fi
        tail -n 20 "$LOG_FILE" >&2 || true
        kill -TERM "$SERVER_PID" 2>/dev/null || true
        exit 1
    fi
fi

python3 "${SCRIPT_DIR}/app.py" --host "$HOST" --port "$PORT" &
SERVER_PID=$!
echo "$SERVER_PID" >"$PID_FILE"

cleanup() {
    if kill -0 "$SERVER_PID" 2>/dev/null; then
        kill -TERM "$SERVER_PID" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
}
trap cleanup INT TERM

if wait_until_ready "$SERVER_PID"; then
    open_browser
else
    status=$?
    if [[ $status -eq 1 ]]; then
        wait "$SERVER_PID" || true
        rm -f "$PID_FILE"
        exit 1
    fi
    echo "Warning: Console did not respond at ${URL} within 10s; still waiting on process ${SERVER_PID}." >&2
fi

set +e
wait "$SERVER_PID"
EXIT_CODE=$?
set -e
rm -f "$PID_FILE"
exit "$EXIT_CODE"
