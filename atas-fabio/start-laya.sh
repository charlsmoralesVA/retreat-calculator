#!/bin/bash
# Laya on every candle with her dashboard, from Terminal. Keeps the Mac awake while running; Ctrl+C stops everything.
# Start the "Fabio Orderflow Strategy" on an ATAS chart (its bridge listens on localhost:8766); Laya waits for it.
#
#   ./start-laya.sh                      dashboard at http://localhost:8770 + Laya reading every candle
#   Settings (product, IB port, model, engine settings) come from laya.env; a variable on the command line wins.
#   ./start-laya.sh --practice           the same on the practice feed instead of ATAS (about 20 Claude calls)
#   ./start-laya.sh --databento          LIVE CME data from Databento instead of ATAS (run ./setup-databento.sh once):
#                                        fabio-live builds the candles, footprint, delta and book walls, closes each candle
#                                        on the clock, and FlashAlpha gamma levels are fetched if that key is set.
#                                        LAYA_PRODUCT=NQ for another product; LAYA_HISTORY=data/ES.bars.gz for history
#   ./start-laya.sh --ib                 LIVE CME data from Interactive Brokers (IB Gateway or TWS running and logged in;
#                                        run ./setup-ib.sh once): tick-by-tick trades + 10-level book, same tools as above.
#                                        LAYA_IB_PORT=4002 for a paper login, 7496 for TWS; LAYA_IB_HISTORY_DAYS=66
#   LAYA_ENGINE_SETTINGS="EnableMomentumTrend=true;UseDeltaLevels=true" ./start-laya.sh --ib
#                                        engine settings for --ib / --databento (paste the backtest's settings line)
#   ./start-laya.sh --no-runner          dashboard only (start Laya from its button)
#   ./start-laya.sh --no-open            do not open the browser (used by laya-service.sh)
#   LAYA_KEEP_AWAKE=0 ./start-laya.sh    let the Mac sleep (Laya then misses candles while it sleeps)
#   ./start-laya.sh --model opus         any desk_server.py option (--skill-command /favio-orderflow-scalp, --port ...)
#                                        Laya uses Sonnet by default (verdict ~1 s, read ~3.5-5 s after each close)
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/local/share/dotnet:$HOME/.dotnet:$HOME/.local/bin:$PATH"
. "$ROOT/laya-env.sh"
PY="${LAYA_VENV:-$HOME/laya-venv}/bin/python"; [ -x "$PY" ] || PY=python3   # the live feeds run in ~/laya-venv (setup-ib.sh / setup-databento.sh)
command -v claude >/dev/null 2>&1 || { echo "Claude Code not found: run bootstrap-mac.sh, then 'claude' once to sign in"; exit 1; }
OPEN=(--open); RUNNER=(--start-runner); PRACTICE=0; DATABENTO=0; IB=0; PASS=()
for a in "$@"; do
  case "$a" in
    --no-runner) RUNNER=() ;;
    --no-open) OPEN=() ;;
    --practice) PRACTICE=1 ;;
    --databento) DATABENTO=1 ;;
    --ib) IB=1 ;;
    *) PASS+=("$a") ;;
  esac
done
ARGS=(${OPEN[@]+"${OPEN[@]}"} ${RUNNER[@]+"${RUNNER[@]}"})

# Keeps a background program running: if it ever stops by itself (a crash), it is started again seconds later and the
# dashboard and Laya reconnect on their own. It stops together with this script.
keep_running() {   # name, log file, command ...
  local name="$1" log="$2" pid="" code=0 t0=0 pause=2; shift 2
  trap '[ -n "$pid" ] && kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; exit 0' TERM INT
  while :; do
    t0=$SECONDS
    "$@" >>"$log" 2>&1 &
    pid=$!; wait "$pid"; code=$?
    [ $((SECONDS - t0)) -gt 120 ] && pause=2
    [ $code = 3 ] && pause=300                                   # no key, or a key that was refused: no point in retrying fast
    echo "$(date '+%H:%M:%S')  $name stopped (exit code $code): starting it again in $pause s" | tee -a "$log"
    sleep "$pause" & pid=$!; wait "$pid"
    pause=$((pause < 30 ? pause * 2 : 30))
  done
}
# Everything started here stops with this script, whether it ends by Ctrl+C, by the service or by a plain kill
DESK=""; FEED=""; GAMMA=""
stop_all() { trap - EXIT INT TERM; kill $DESK $FEED $GAMMA 2>/dev/null; wait $DESK $FEED $GAMMA 2>/dev/null; }
trap stop_all EXIT; trap 'stop_all; exit 130' INT; trap 'stop_all; exit 143' TERM
# a log that grew past 20 MB keeps its last 5 MB
trim_log() { [ -f "$1" ] && [ "$(wc -c <"$1")" -gt 20000000 ] && tail -c 5000000 "$1" >"$1.tmp" && mv "$1.tmp" "$1"; return 0; }
# after a restart the engine that is stopping may still hold its port for a moment
bridge_answers() { curl -s -m 2 http://localhost:8766/health >/dev/null 2>&1; }
bridge_busy() { local i; for i in 1 2 3 4 5 6 7 8; do bridge_answers || return 1; sleep 1; done; return 0; }
if [ $PRACTICE = 1 ]; then
  bridge_busy && { echo "Something already answers on port 8766 (ATAS's strategy?): stop it before practising."; exit 1; }
  echo "starting the practice feed (log: /tmp/fabio-practice-feed.log) ..."
  dotnet run --project tools/BridgeDemo -c Release -- --review-timeout 120 --speed 20 --hold >/tmp/fabio-practice-feed.log 2>&1 &
  FEED=$!
  for _ in $(seq 1 90); do curl -s -m 2 http://localhost:8766/health >/dev/null 2>&1 && break; sleep 2; done
fi
if [ $DATABENTO = 1 ] || [ $IB = 1 ]; then
  [ $DATABENTO = 1 ] && [ $IB = 1 ] && { echo "Pick one live feed: --databento or --ib"; exit 1; }
  bridge_busy && { echo "Something already answers on port 8766 (ATAS's strategy?): stop it first."; exit 1; }
  trim_log /tmp/fabio-live.log; trim_log /tmp/fabio-ib-history.log; trim_log /tmp/fabio-gamma.log
  command -v dotnet >/dev/null 2>&1 || { echo ".NET SDK not found: run ./setup-mac.sh"; exit 1; }
  if [ $IB = 1 ]; then
    "$PY" -c "import ib_async" 2>/dev/null || { echo "The IB client is missing: run ./setup-ib.sh"; exit 1; }
  else
    "$PY" -c "import databento" 2>/dev/null || { echo "Databento's client is missing: run ./setup-databento.sh"; exit 1; }
  fi
  LIVE="$ROOT/out/live/fabio-live.dll"
  if [ ! -f "$LIVE" ] || [ -n "$(find "$ROOT/src/Core" "$ROOT/tools/LiveFeed" -name '*.cs' -newer "$LIVE" 2>/dev/null | head -1)" ]; then
    echo "building fabio-live ..."
    dotnet build "$ROOT/tools/LiveFeed/LiveFeed.csproj" -c Release -o "$ROOT/out/live" --nologo -v q >/tmp/fabio-live-build.log 2>&1 || { echo "build failed: see /tmp/fabio-live-build.log"; exit 1; }
  fi
  PRODUCT="${LAYA_PRODUCT:-ES}"
  case "$PRODUCT" in MNQ|MES|M2K|MYM) echo "Note: reading $PRODUCT's own order flow. Fabio's big-trade sizes and the battle of orders are read on the full-size contract, and a micro's tape is thin: run LAYA_PRODUCT=${PRODUCT#M} (same prices) and trade $PRODUCT." ;; esac
  TICK=0.25; case "$PRODUCT" in CL|MCL) TICK=0.01 ;; GC|MGC) TICK=0.10 ;; YM|MYM) TICK=1 ;; esac
  if [ $IB = 1 ]; then
    IBPORT="${LAYA_IB_PORT:-4001}"
    echo "updating the history from IB (1-minute bars; the first run takes ~12 min, later runs seconds; log: /tmp/fabio-ib-history.log) ..."
    "$PY" -u "$ROOT/laya/ib_history.py" --product "$PRODUCT" --port "$IBPORT" --days "${LAYA_IB_HISTORY_DAYS:-66}" >>/tmp/fabio-ib-history.log 2>&1 \
      && tail -1 /tmp/fabio-ib-history.log || echo "  history update failed (see /tmp/fabio-ib-history.log); starting with what is there"
    # the IB history just refreshed (up to the last 5 minutes); an older data/$PRODUCT.bars.gz would leave out the
    # sessions since it was made. LAYA_HISTORY=file uses another file.
    HF="${LAYA_HISTORY:-data/$PRODUCT.ib.bars.gz}"; [ -f "$HF" ] || HF="data/$PRODUCT.bars.gz"
    HIST=(); [ -f "$HF" ] && HIST=(--history "$HF")
    echo "starting the Interactive Brokers live feed for $PRODUCT on port $IBPORT (log: /tmp/fabio-live.log) ..."
    keep_running "the live engine" /tmp/fabio-live.log \
      dotnet "$LIVE" --instrument "$PRODUCT" --tick-size "$TICK" ${LAYA_ENGINE_SETTINGS:+--settings "$LAYA_ENGINE_SETTINGS"} ${HIST[@]+"${HIST[@]}"} --source "Interactive Brokers (tick-by-tick + 10-level book)" \
      -- "$PY" "$ROOT/laya/ib_live.py" --product "$PRODUCT" --port "$IBPORT" ${LAYA_NO_BOOK:+--no-book} &
  else
    HIST=(); HF="${LAYA_HISTORY:-data/$PRODUCT.bars.gz}"; [ -f "$HF" ] && HIST=(--history "$HF")
    echo "starting the Databento live feed for $PRODUCT (log: /tmp/fabio-live.log) ..."
    keep_running "the live engine" /tmp/fabio-live.log \
      dotnet "$LIVE" --instrument "$PRODUCT" --tick-size "$TICK" ${LAYA_ENGINE_SETTINGS:+--settings "$LAYA_ENGINE_SETTINGS"} ${HIST[@]+"${HIST[@]}"} -- "$PY" "$ROOT/laya/databento_live.py" --product "$PRODUCT" ${LAYA_NO_BOOK:+--no-book} &
  fi
  FEED=$!
  if [ -n "${FLASHALPHA_API_KEY:-}" ] || security find-generic-password -s laya-flashalpha >/dev/null 2>&1; then
    keep_running "the gamma feed" /tmp/fabio-gamma.log python3 -u "$ROOT/laya/gamma_feed.py" --symbol "${LAYA_GAMMA_SYMBOL:-auto}" &
    GAMMA=$!
    echo "gamma levels from FlashAlpha every 30 min in the session (log: /tmp/fabio-gamma.log)"
  fi
  for _ in $(seq 1 60); do curl -s -m 2 http://localhost:8766/health >/dev/null 2>&1 && break; sleep 1; done
fi
echo "Laya and her dashboard are starting; the Mac stays awake until you press Ctrl+C."
python3 "$ROOT/laya/desk_server.py" ${ARGS[@]+"${ARGS[@]}"} ${PASS[@]+"${PASS[@]}"} &
DESK=$!                                                          # in the background, so a stop is acted on at once
[ "${LAYA_KEEP_AWAKE:-1}" != "0" ] && command -v caffeinate >/dev/null 2>&1 && caffeinate -dims -w "$DESK" &   # awake until it ends
wait "$DESK"
