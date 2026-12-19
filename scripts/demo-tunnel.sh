#!/usr/bin/env bash
# Temporary public demo link to the control panel, through a Cloudflare quick tunnel.
#
#   ./scripts/demo-tunnel.sh                 # uses PROVIDER from .env (gemini, ollama or fake)
#   PROVIDER=fake ./scripts/demo-tunnel.sh   # offline placeholders: no key, no cost
#
# The link has NO login, so the server runs with DEMO_ONLY=true: only the example brand is
# served, knowledge is read-only, and it refuses to start on the paid Claude provider.
# Ctrl+C (or closing the terminal) stops the tunnel and the server; the link then dies.
set -euo pipefail

# Run from the repo root, wherever the script is called from.
cd "$(dirname "$0")/.."

HOST=127.0.0.1   # the server only listens on this machine; the tunnel is the only way in
PORT=8000
DEMO_DIR=.demo   # logs for this run (git-ignored)
SERVER_LOG="$DEMO_DIR/server.log"
TUNNEL_LOG="$DEMO_DIR/tunnel.log"

# --- 1. checks before starting anything -------------------------------------------------
# `command -v` prints a program's path if it is installed, and fails if it isn't.
if ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared is not installed."
  echo "Run: brew install cloudflared"
  exit 1
fi

# A named-tunnel config makes `cloudflared tunnel --url` refuse to start a quick tunnel.
if [ -f "$HOME/.cloudflared/config.yaml" ]; then
  echo "Found ~/.cloudflared/config.yaml: quick tunnels won't start while it exists."
  echo "Rename it for now, then run this again:"
  echo "  mv ~/.cloudflared/config.yaml ~/.cloudflared/config.yaml.off"
  exit 1
fi

# uv may not be on PATH (it installs to ~/.local/bin).
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
if [ ! -x "$UV" ]; then
  echo "uv is not installed. See https://docs.astral.sh/uv/ to install it."
  exit 1
fi

if curl -s -o /dev/null "http://$HOST:$PORT/health"; then
  echo "Something is already running on port $PORT. Stop it first (or close that terminal)."
  exit 1
fi

mkdir -p "$DEMO_DIR"

# The demo server gets its own brands folder holding only the public brands. In DEMO_ONLY
# mode the app refuses to start if any other brand folder is present (engine/api/demo.py),
# so the private brand isn't just hidden from the demo: the demo process can't even see it.
DEMO_BRANDS="$DEMO_DIR/brands"
rm -rf "$DEMO_BRANDS"
mkdir -p "$DEMO_BRANDS"
cp -R brands/_template brands/example-brand "$DEMO_BRANDS/"

# --- 2. clean up on exit ----------------------------------------------------------------
# `trap CMD SIGNALS` runs CMD when the script receives one of those signals.
# EXIT fires whenever the script ends, for any reason (finished, error, or `exit`).
# INT is Ctrl+C, TERM a normal kill, HUP the terminal window closing. Those three just call
# `exit`, which then fires the EXIT trap, so cleanup runs exactly once.
SERVER_PID=""
TUNNEL_PID=""
LINK=""
cleanup() {
  trap - EXIT INT TERM HUP   # don't run twice
  [ -n "$TUNNEL_PID" ] && kill "$TUNNEL_PID" 2>/dev/null || true
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null || true
  wait 2>/dev/null || true   # let both finish before we print
  echo
  if [ -n "$LINK" ]; then
    echo "Stopped. The link no longer works."
  else
    echo "Stopped."
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

# --- 3. the server, in the background ---------------------------------------------------
# We run the project's own Python directly (not `uv run ...`), so the process id we keep
# is the server itself, and killing it really stops it.
PYTHON="$("$UV" run --quiet python -c 'import sys; print(sys.executable)')"

# A command ending in `&` runs in the background: the script carries on at once.
# `$!` is the process id of the last background command; we keep it to stop it later.
# The VAR=value prefix sets those variables for this one command only.
# GEMINI_MODEL: flash-lite answers reliably on the free tier (override it if you like).
DEMO_ONLY=true \
BRANDS_DIR="$DEMO_BRANDS" \
BRAND=example-brand \
GEMINI_MODEL="${GEMINI_MODEL:-gemini-flash-lite-latest}" \
  "$PYTHON" -m uvicorn --factory engine.web.app:app_from_env \
  --host "$HOST" --port "$PORT" >"$SERVER_LOG" 2>&1 &
SERVER_PID=$!
echo "Starting the server (DEMO_ONLY)..."

# --- 4. wait until it answers -----------------------------------------------------------
# Poll /health every half second, for up to 30 s. `kill -0 PID` sends no signal: it only
# asks "is this process still alive?", so a server that crashed is noticed at once.
for _ in $(seq 1 60); do
  if curl -s -o /dev/null "http://$HOST:$PORT/health"; then
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "The server stopped while starting. Last lines of $SERVER_LOG:"
    tail -n 20 "$SERVER_LOG"
    exit 1
  fi
  sleep 0.5
done
if ! curl -s -o /dev/null "http://$HOST:$PORT/health"; then
  echo "The server did not answer within 30 s. Last lines of $SERVER_LOG:"
  tail -n 20 "$SERVER_LOG"
  exit 1
fi
grep -m1 "DEMO_ONLY on" "$SERVER_LOG" || true

# --- 5. the tunnel, in the background ---------------------------------------------------
# A quick tunnel needs no Cloudflare account: it prints a random *.trycloudflare.com URL
# that forwards to our local server until this process stops.
cloudflared tunnel --no-autoupdate --url "http://$HOST:$PORT" >"$TUNNEL_LOG" 2>&1 &
TUNNEL_PID=$!
echo "Opening the tunnel..."

# The URL appears in the tunnel's log after a few seconds: wait for it (up to 30 s).
for _ in $(seq 1 60); do
  LINK="$(grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' "$TUNNEL_LOG" | head -n 1 || true)"
  [ -n "$LINK" ] && break
  if ! kill -0 "$TUNNEL_PID" 2>/dev/null; then
    echo "cloudflared stopped. Last lines of $TUNNEL_LOG:"
    tail -n 20 "$TUNNEL_LOG"
    exit 1
  fi
  sleep 0.5
done
if [ -z "$LINK" ]; then
  echo "No trycloudflare.com link after 30 s. Last lines of $TUNNEL_LOG:"
  tail -n 20 "$TUNNEL_LOG"
  exit 1
fi

# --- 6. the link ------------------------------------------------------------------------
echo
echo "================================================================"
echo "  Public demo link:  $LINK/panel"
echo
echo "  Anyone with this link can open it."
echo "  It only shows the example brand (DEMO_ONLY)."
echo "  Press Ctrl+C to stop."
echo "================================================================"
echo "(logs: $SERVER_LOG, $TUNNEL_LOG)"

# Stay here while both processes are alive (checked every second with `kill -0`). Ctrl+C
# interrupts the sleep and runs the trap. If either one dies on its own, the loop ends,
# the script exits, and the EXIT trap stops the other. (A loop rather than `wait -n`,
# which the bash 3.2 that ships with macOS doesn't have.)
while kill -0 "$SERVER_PID" 2>/dev/null && kill -0 "$TUNNEL_PID" 2>/dev/null; do
  sleep 1
done
echo "One of the two processes stopped on its own; see the logs in $DEMO_DIR/."
