#!/bin/bash
# Is Laya ready to go live? Checks everything on this Mac and says exactly what is left.
#
#   ./laya-doctor.sh            everything: engine tests (about a minute), Laya's skill (1 Claude call), the IB data check
#   ./laya-doctor.sh --quick    no tests and no Claude call (seconds; the QA page and the Laya app use this)
#
# Reads only. It never changes a setting, never sends an order, and never stores a password.
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/local/share/dotnet:$HOME/.dotnet:$HOME/.local/bin:$PATH"
. "$ROOT/laya-env.sh"
QUICK=0; [ "${1:-}" = "--quick" ] && QUICK=1
PRODUCT="${LAYA_PRODUCT:-NQ}"; PORT="${LAYA_IB_PORT:-4001}"
PY="${LAYA_VENV:-$HOME/laya-venv}/bin/python"; [ -x "$PY" ] || PY=python3
LEFT=(); BROKER=()
ok()     { echo "  ok    $*"; }
todo()   { echo "  TODO  $*"; LEFT+=("$*"); }
broker() { echo "  WAIT  $*"; BROKER+=("$*"); }   # needs the approved IB account: nothing to fix on this Mac
listens() { (exec 3<>/dev/tcp/127.0.0.1/"$1") 2>/dev/null; }

echo "Laya readiness check  $(date '+%Y-%m-%d %H:%M')  ($PRODUCT, IB port $PORT)"

echo "1. Project and settings"
ok "project: $ROOT ($(git rev-parse --abbrev-ref HEAD 2>/dev/null) $(git rev-parse --short HEAD 2>/dev/null))"
if [ -f laya.env ]; then ok "settings: laya.env (product $PRODUCT, IB port $PORT, feed ${LAYA_FEED:-ib}, model ${LAYA_MODEL:-sonnet})"
else todo "settings file laya.env missing: cp laya.env.example laya.env"; fi
case "$PRODUCT" in MNQ|MES|M2K|MYM) todo "LAYA_PRODUCT=$PRODUCT in laya.env: read the full-size contract (${PRODUCT#M}), trade $PRODUCT" ;; esac

echo "2. Engine (.NET)"
if command -v dotnet >/dev/null 2>&1; then
  ok ".NET: $(dotnet --version 2>/dev/null) (programs built for .NET 8 run on it: roll-forward)"
  LIVE="out/live/fabio-live.dll"
  if [ ! -f "$LIVE" ] || [ -n "$(find src/Core tools/LiveFeed -name '*.cs' -newer "$LIVE" 2>/dev/null | head -1)" ]; then
    dotnet build tools/LiveFeed/LiveFeed.csproj -c Release -o out/live --nologo -v q >/tmp/fabio-live-build.log 2>&1 \
      || todo "fabio-live does not build: see /tmp/fabio-live-build.log"
  fi
  if [ -f "$LIVE" ] && dotnet "$LIVE" --help >/dev/null 2>&1; then ok "fabio-live builds and starts"
  elif [ -f "$LIVE" ]; then todo "fabio-live does not start: run  dotnet $LIVE --help  and send the output to Claude"; fi
  if [ $QUICK = 0 ]; then
    RES=$(dotnet run --project tests/FabioOrderflow.Tests -c Release 2>&1 | tail -1)
    case "$RES" in *" 0 failed"*) ok "engine tests: $RES" ;; *) todo "engine tests: $RES (run: dotnet run --project tests/FabioOrderflow.Tests)" ;; esac
  fi
else todo ".NET SDK missing: run ./setup-mac.sh"; fi

echo "3. Laya (Claude Code and the Fabio skill)"
if command -v claude >/dev/null 2>&1; then ok "Claude Code $(claude --version 2>/dev/null | head -1)"
else todo "Claude Code missing: run bootstrap-mac.sh, then 'claude' once to sign in"; fi
SK=$(ls -d "$HOME"/.claude/skills/*orderflow* 2>/dev/null | head -1)
if [ -n "$SK" ] && [ -f "$SK/PLAYBOOK.md" -o -d "$SK/brain" ]; then ok "Fabio skill: $SK"
elif [ -n "$SK" ]; then todo "Fabio skill at $SK looks incomplete (no PLAYBOOK.md or brain/)"
else todo "Fabio skill not found in ~/.claude/skills (Laya needs favio-orderflow-scalp)"; fi
if [ $QUICK = 0 ] && command -v claude >/dev/null 2>&1; then
  if python3 laya/laya_runner.py --check-skill >/tmp/fabio-check-skill.log 2>&1; then ok "Laya sees the skill (1 Claude call): $(tail -1 /tmp/fabio-check-skill.log | cut -c1-100)"
  else todo "Laya's skill check failed: see /tmp/fabio-check-skill.log (signed in? run 'claude' once)"; fi
fi

echo "4. Live-feed client (Python)"
if "$PY" -c "import ib_async" 2>/dev/null; then ok "ib_async in $PY"
else todo "IB client missing: ./setup-ib.sh installs it (works before the account is approved)"; fi

echo "5. Background service and the Laya app"
if command -v pm2 >/dev/null 2>&1; then ok "pm2 (keeps Laya running and restarts it)"; else todo "pm2 missing: npm install -g pm2"; fi
if [ -d "$HOME/Applications/Laya.app" ]; then ok "Laya app: ~/Applications/Laya.app"
elif [ "$(uname)" = "Darwin" ]; then todo "Laya app not installed: ./make-app.sh"; fi
for p in 8766 8770; do
  if listens $p; then
    if [ $p = 8770 ] && curl -s -m 2 http://localhost:8770/local/info | grep -q '"local"'; then ok "port 8770: Laya's dashboard is running (http://localhost:8770)"
    elif [ $p = 8766 ] && curl -s -m 2 http://localhost:8766/health >/dev/null 2>&1; then ok "port 8766: the engine's bridge is running"
    else todo "port $p is used by another program: Laya needs it"; fi
  else ok "port $p free"; fi
done

echo "6. Interactive Brokers"
if [ -d "/Applications/IB Gateway" ] || ls -d "$HOME"/Applications/IB\ Gateway* /Applications/IB\ Gateway* "$HOME"/Jts >/dev/null 2>&1; then
  ok "IB Gateway (or TWS) installed"
else broker "IB Gateway not installed: https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"; fi
if listens "$PORT"; then
  ok "IB Gateway answers on 127.0.0.1:$PORT"
  if [ $QUICK = 0 ]; then
    if "$PY" laya/ib_live.py --check --port "$PORT" --product "$PRODUCT" >/tmp/fabio-ib-check.log 2>&1; then ok "IB live data works ($(tail -1 /tmp/fabio-ib-check.log | cut -c1-90))"
    else broker "IB connects but the data check failed: $(tail -1 /tmp/fabio-ib-check.log | cut -c1-140)"; fi
  fi
else broker "IB Gateway not logged in on port $PORT (log in: IB API, Read-Only API on, port $PORT)"; fi
HF="data/$PRODUCT.ib.bars.gz"
if [ -f "$HF" ]; then ok "IB history: $HF ($(du -h "$HF" | cut -f1))"
else broker "IB history not downloaded yet: ./setup-ib.sh (about 12 minutes, once IB Gateway is logged in)"; fi

echo
if [ ${#LEFT[@]} -eq 0 ] && [ ${#BROKER[@]} -eq 0 ]; then
  echo "READY: everything checks out. Start Laya from the app, or: ./start-laya.sh --ib"
elif [ ${#LEFT[@]} -eq 0 ]; then
  echo "READY on this Mac. Only the broker steps are left (${#BROKER[@]}):"
  for x in "${BROKER[@]}"; do echo "  - $x"; done
  echo "Meanwhile: the Laya app in practice mode, or ./start-laya.sh --practice"
else
  echo "To do on this Mac (${#LEFT[@]}):"
  for x in "${LEFT[@]}"; do echo "  - $x"; done
  [ ${#BROKER[@]} -gt 0 ] && { echo "Broker steps (${#BROKER[@]}):"; for x in "${BROKER[@]}"; do echo "  - $x"; done; }
fi
[ ${#LEFT[@]} -eq 0 ]
