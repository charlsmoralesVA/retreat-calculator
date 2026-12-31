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
note()   { echo "  note  $*"; }                     # worth knowing, nothing to fix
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
DUTY=$(curl -s -m 2 "http://localhost:8770/local/runner?after=999999999" 2>/dev/null | "$PY" -c 'import json, sys
try:
    v = json.load(sys.stdin)
    print("on" if v.get("running") else "other " + str(v["elsewhere"]) if v.get("elsewhere") else "off")
except Exception:
    pass' 2>/dev/null)
case "$DUTY" in
  on) ok "Laya is on duty" ;;
  other*) ok "Laya is on duty, started outside the dashboard (process ${DUTY#other })" ;;
  off) note "Laya is off duty: press Start Laya on the dashboard when you want her to read the candles" ;;
esac

echo "6. Interactive Brokers"
if [ -d "/Applications/IB Gateway" ] || ls -d "$HOME"/Applications/IB\ Gateway* /Applications/IB\ Gateway* "$HOME"/Jts >/dev/null 2>&1; then
  ok "IB Gateway (or TWS) installed"
else broker "IB Gateway not installed: https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"; fi
case "$PORT" in 4002|7497) note "port $PORT is a PAPER account: it gets CME data only if your live account shares its market data with it (Client Portal: Settings > Paper Trading Account)" ;; esac
if listens "$PORT"; then
  ok "IB Gateway answers on 127.0.0.1:$PORT"
  # Laya's own IB feed already running: read its status instead of opening a second connection (the same client id would
  # be refused, and IB caps the tick-by-tick streams per account)
  RUNNING=$(curl -s -m 2 http://localhost:8766/state 2>/dev/null | "$PY" -c 'import json, sys
try:
    f = (json.load(sys.stdin) or {}).get("feed") or {}
except Exception:
    f = {}
if "Interactive Brokers" in str(f.get("source", "")):
    print("|".join(str(x) for x in (f.get("contract") or "?", f.get("live"), f.get("seconds_since_trade"), f.get("lag_ms"), f.get("error") or "", f.get("test_feed"))))' 2>/dev/null)
  if [ -n "$RUNNING" ]; then
    IFS='|' read -r FC FLIVE FSST FLAG FERR FTEST <<<"$RUNNING"
    if [ "$FTEST" = "True" ]; then todo "the IB feed running on 8766 is a TEST stand-in, not IB: stop it (./laya-service.sh stop) and start Laya with --ib"
    elif [ -n "$FERR" ]; then broker "Laya's IB feed reports: $FERR"
    elif [ "$FLIVE" = "True" ]; then ok "Laya's IB feed is running: $FC real time, last trade ${FSST} s ago, ${FLAG} ms behind the exchange"
    else ok "Laya's IB feed is running: $FC, catching up"; fi
  elif [ $QUICK = 0 ]; then
    if "$PY" laya/ib_live.py --check --port "$PORT" --product "$PRODUCT" --client-id 33 >/tmp/fabio-ib-check.log 2>&1; then ok "IB live data works ($(tail -1 /tmp/fabio-ib-check.log | cut -c1-90))"
    else broker "IB connects but the data check failed: $(tail -1 /tmp/fabio-ib-check.log | cut -c1-140)"; fi
  fi
else broker "IB Gateway not logged in on port $PORT (log in: IB API, Read-Only API on, port $PORT)"; fi
HF="data/$PRODUCT.ib.bars.gz"
if [ -f "$HF" ]; then
  # the levels come from this file: real (not synthetic) and recent (start-laya.sh refreshes it at every start)
  HI=$("$PY" - "$HF" <<'EOF'
import datetime as dt, gzip, sys
syn, last = "?", ""
with gzip.open(sys.argv[1], "rt") as f:
    for line in f:
        if line.startswith("#instrument="):
            syn = "true" if "synthetic=true" in line else "false"
        elif line.startswith("B,"):
            last = line.split(",", 2)[1]
age = (dt.date.today() - dt.date.fromisoformat(last[:10])).days if last else -1
print(syn, last[:16].replace("T", " "), age)
EOF
)
  read -r HSYN HLAST HTIME HAGE <<<"$HI"
  if [ "$HSYN" = "true" ]; then todo "IB history $HF says synthetic=true: delete it and run ./setup-ib.sh (the levels must come from the market)"
  elif [ "${HAGE:--1}" -gt 4 ] 2>/dev/null; then broker "IB history ends $HLAST $HTIME ($HAGE days ago): start-laya.sh refreshes it from IB at the next start"
  else ok "IB history: $HF ($(du -h "$HF" | cut -f1), real candles, last $HLAST $HTIME)"; fi
else broker "IB history not downloaded yet: ./setup-ib.sh (about 12 minutes, once IB Gateway is logged in)"; fi
# the quarterly roll (CME equity index futures: expiry on the third Friday of Mar / Jun / Sep / Dec; Laya rolls 8 days before)
ROLL=$("$PY" - "$PRODUCT" <<'EOF'
import datetime as dt, sys
p = sys.argv[1].upper()
if p.lstrip("M") not in ("NQ", "ES", "RTY", "YM", "2K"):
    sys.exit(0)
try:
    from zoneinfo import ZoneInfo
    now = dt.datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
except Exception:  # noqa: BLE001
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=5)
day = (now + dt.timedelta(hours=6)).date()                            # the CME trading date (18:00 starts the next)
def third_friday(y, m):
    d = dt.date(y, m, 15)
    return d + dt.timedelta(days=(4 - d.weekday()) % 7)
codes = {3: "H", 6: "M", 9: "U", 12: "Z"}
exps = [(third_friday(y, m), codes[m] + str(y % 10)) for y in (day.year, day.year + 1) for m in (3, 6, 9, 12)]
exps = [e for e in exps if e[0] >= day]
i = next(k for k, (e, _) in enumerate(exps) if day <= e - dt.timedelta(days=8))
front, nxt = exps[i], exps[i + 1]
switch = front[0] - dt.timedelta(days=7)                              # first trading date on the next contract
days_left = (switch - day).days
msg = f"{p}{front[1]} is the front month (expires {front[0]}); {p}{nxt[1]} from the {switch} session"
if i > 0:
    msg = f"{p}{front[1]} is the front month since the {exps[i - 1][0] - dt.timedelta(days=7)} session (the old contract expires {exps[i - 1][0]})"
print(("ROLLWEEK " if 0 <= days_left <= 5 or i > 0 and (day - (exps[i - 1][0] - dt.timedelta(days=7))).days <= 2 else "") + msg)
EOF
)
case "$ROLL" in
  ROLLWEEK*) note "roll: ${ROLL#ROLLWEEK } - Laya follows it by herself (history back-adjusted, the live feed switches at the session start); check the contract on the dashboard's feed badge" ;;
  "") ;;
  *) ok "contract: $ROLL" ;;
esac

echo "7. This Mac during the session"
if command -v sntp >/dev/null 2>&1; then
  OFF=$(sntp -t 3 time.apple.com 2>/dev/null | awk 'NR==1 && $1 ~ /^[+-]?[0-9.]+$/ {print $1}')
  if [ -z "$OFF" ]; then note "clock: time.apple.com did not answer (offline?)"
  elif awk -v o="$OFF" 'BEGIN { a = o < 0 ? -o : o; exit (a < 0.5) ? 0 : 1 }'; then ok "clock: ${OFF} s from time.apple.com (candles close on this clock)"
  else todo "the clock is ${OFF} s off: System Settings > General > Date & Time > Set time and date automatically (candles close on this clock)"; fi
fi
if [ "$(uname)" = "Darwin" ]; then
  if [ "${LAYA_KEEP_AWAKE:-1}" = "0" ]; then todo "LAYA_KEEP_AWAKE=0 in laya.env: the Mac may sleep during the session and the feed stops"
  else ok "sleep: Laya keeps the Mac awake while she runs (caffeinate)"; fi
  pmset -g batt 2>/dev/null | head -1 | grep -q "Battery Power" && note "on battery now: plug in for the session (macOS sleeps on battery or with the lid closed, whatever caffeinate says)"
fi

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
