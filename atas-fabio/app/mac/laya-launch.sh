#!/bin/bash
# What the Laya app does when you open it (the app itself only calls this file, so a git pull updates it).
#   1. Laya already running  -> opens the dashboard.
#   2. Otherwise starts Laya in the background (pm2 service, restarts if it crashes) on the feed in laya.env
#      (LAYA_FEED=ib or practice). If IB Gateway is not logged in yet, it asks: practice, or live (waits for IB).
#   3. Opens http://localhost:8770 in its own window (Chrome / Edge / Brave app window, else your default browser).
# Log: ~/Library/Logs/Laya/launcher.log
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/local/share/dotnet:$HOME/.dotnet:$HOME/.local/bin:$HOME/.npm-global/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LOGIN_PATH="$(/bin/zsh -lc 'printf %s "$PATH"' 2>/dev/null || /bin/bash -lc 'printf %s "$PATH"' 2>/dev/null)"   # your Terminal's PATH (nvm, pm2, claude)
[ -n "$LOGIN_PATH" ] && PATH="$PATH:$LOGIN_PATH"
cd "$ROOT" || exit 1
. "$ROOT/laya-env.sh"
LOGDIR="$HOME/Library/Logs/Laya"; mkdir -p "$LOGDIR"; LOG="$LOGDIR/launcher.log"
exec >>"$LOG" 2>&1
echo "---- $(date '+%Y-%m-%d %H:%M:%S') Laya app opened ($ROOT)"
URL="http://localhost:${LAYA_DESK_PORT:-8770}"
PORT="${LAYA_IB_PORT:-4001}"

say()   { osascript -e "display notification \"$1\" with title \"Laya\"" >/dev/null 2>&1; echo "$1"; }
alert() { osascript -e "display alert \"Laya\" message \"$1\" as warning" >/dev/null 2>&1; echo "ALERT: $1"; }
desk_up() { curl -s -m 2 "$URL/local/info" 2>/dev/null | grep -q '"local"'; }
listens() { (exec 3<>/dev/tcp/127.0.0.1/"$1") 2>/dev/null; }

open_window() {
  for b in "Google Chrome" "Microsoft Edge" "Brave Browser" "Chromium"; do
    bin="/Applications/$b.app/Contents/MacOS/$b"
    if [ -x "$bin" ]; then "$bin" --app="$URL" >/dev/null 2>&1 & return; fi
  done
  open "$URL"
}

if desk_up; then open_window; exit 0; fi

FEED="${LAYA_FEED:-ib}"
if [ "$FEED" = "ib" ] && ! listens "$PORT"; then
  CHOICE=$(osascript -e "button returned of (display dialog \"IB Gateway is not logged in (port $PORT).\n\nLive: Laya starts now and connects by herself as soon as you log in to IB Gateway.\nPractice: synthetic sessions through the same engine, no broker needed.\" buttons {\"Cancel\", \"Practice\", \"Live\"} default button \"Live\" with title \"Laya\" with icon note)" 2>/dev/null)
  case "$CHOICE" in Practice) FEED=practice ;; Live) FEED=ib ;; *) echo "cancelled"; exit 0 ;; esac
fi
MODE="--ib"; [ "$FEED" = "practice" ] && MODE="--practice"
[ "$MODE" = "--ib" ] && ! "${LAYA_VENV:-$HOME/laya-venv}/bin/python" -c "import ib_async" 2>/dev/null && {
  alert "The IB client is not installed yet. In Terminal run:  cd $ROOT && ./setup-ib.sh   (or open Laya in practice mode)"; exit 1; }

say "Starting Laya ($FEED, ${LAYA_PRODUCT:-NQ})..."
if command -v pm2 >/dev/null 2>&1; then
  "$ROOT/laya-service.sh" start "$MODE"
else
  osascript -e "tell application \"Terminal\" to do script \"cd '$ROOT' && ./start-laya.sh $MODE --no-open\"" -e 'tell application "Terminal" to activate' >/dev/null
fi
for _ in $(seq 1 120); do desk_up && break; sleep 1; done
if desk_up; then open_window
else alert "Laya's dashboard did not start within 2 minutes. Logs: ./laya-service.sh logs  (in $ROOT), and $LOG"; exit 1; fi
