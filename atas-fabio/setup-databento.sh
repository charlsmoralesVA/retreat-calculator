#!/bin/bash
# One-time setup for LIVE CME data from Databento (instead of ATAS), and optional FlashAlpha gamma levels.
#   ./setup-databento.sh
# Asks for your API keys (typing is hidden) and keeps them in the macOS Keychain, never in a file or this folder.
# Then installs Databento's Python client, builds fabio-live, and tests the live connection.
# Afterwards:  ./start-laya.sh --databento        (or ./laya-service.sh start --databento)
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/local/share/dotnet:$HOME/.local/bin:$PATH"
# Python for the live feeds: ~/laya-venv (made by bootstrap-mac.sh, or here). Homebrew's own Python refuses pip installs.
VENV="${LAYA_VENV:-$HOME/laya-venv}"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV" >/dev/null 2>&1
PY="$VENV/bin/python"; [ -x "$PY" ] || PY=python3
ok() { echo "  ok    $*"; }
todo() { echo "  TODO  $*"; }
[ "$(uname)" = "Darwin" ] || echo "(not a Mac: keys are read from DATABENTO_API_KEY / FLASHALPHA_API_KEY instead of the Keychain)"

echo "1. Databento's Python client"
if "$PY" -m pip install -q -U databento >/tmp/fabio-databento-pip.log 2>&1; then
  ok "databento $("$PY" -c 'import databento; print(databento.__version__)' 2>/dev/null) (in $VENV)"
else todo "pip install failed: see /tmp/fabio-databento-pip.log"; fi

store() {   # store <keychain item> <label>
  local key
  read -r -s -p "   Paste your $2 (hidden; Enter to keep the current one): " key; echo
  [ -z "$key" ] && return 1
  security add-generic-password -U -s "$1" -a "$USER" -w "$key" >/dev/null 2>&1 && ok "$2 saved in the Keychain (item \"$1\")" || todo "could not save to the Keychain"
}

echo "2. Databento API key (databento.com -> sign in -> API keys)"
if command -v security >/dev/null 2>&1; then
  security find-generic-password -s laya-databento >/dev/null 2>&1 && echo "   A Databento key is already saved."
  store laya-databento "Databento API key" || true
fi

echo "3. Building fabio-live (the engine on the live feed)"
if dotnet build tools/LiveFeed/LiveFeed.csproj -c Release -o out/live --nologo -v q >/tmp/fabio-live-build.log 2>&1; then ok "out/live/fabio-live.dll"
else todo "build failed: see /tmp/fabio-live-build.log (run ./setup-mac.sh first for the .NET SDK)"; fi

echo "4. Testing the live connection (CME Globex trades)"
"$PY" laya/databento_live.py --check && ok "Databento live works" || todo "fix the message above, then run ./setup-databento.sh again"

echo "5. Gamma levels from FlashAlpha (optional; SPX / SPY levels need a paid plan; Enter to skip)"
if command -v security >/dev/null 2>&1; then
  security find-generic-password -s laya-flashalpha >/dev/null 2>&1 && echo "   A FlashAlpha key is already saved."
  if store laya-flashalpha "FlashAlpha API key"; then "$PY" laya/gamma_feed.py --check || true; fi
fi

echo "6. History for the bias (prior sessions and the 3-month value area)"
if ls data/*.bars.gz >/dev/null 2>&1; then ok "history found: $(ls data/*.bars.gz | tr '\n' ' ')"
else
  echo "   Without history, Laya has no prior-day value area until one full session has been recorded live."
  echo "   To buy and import 3-4 months of ES trades (shows the price first, buys only with --buy):"
  echo "     DATABENTO_API_KEY=\$(security find-generic-password -s laya-databento -w) python3 tools/databento_fetch.py --symbol ES --start $(date -v-100d +%Y-%m-%d 2>/dev/null || date -d '-100 days' +%Y-%m-%d) --end $(date +%Y-%m-%d)"
  echo "     ./backtest.sh import --databento data/databento/ES --instrument ES      (writes data/ES.bars.gz)"
fi
echo
echo "Start Laya on live data:  ./start-laya.sh --databento     (always on: ./laya-service.sh start --databento)"
