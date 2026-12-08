#!/bin/bash
# One-time setup for LIVE CME data from Interactive Brokers (instead of ATAS or Databento), plus optional FlashAlpha gamma.
#   ./setup-ib.sh                 (LAYA_IB_PORT=4002 for a paper login, 7496 for TWS)
# Installs the IB client (ib_async), builds fabio-live, checks IB Gateway and your market data, downloads the history.
# No IB password is stored anywhere by Laya: you log in to IB Gateway yourself; Laya only connects to it on this Mac.
# Afterwards:  ./start-laya.sh --ib        (or ./laya-service.sh start --ib)
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/local/share/dotnet:$HOME/.local/bin:$PATH"
. "$ROOT/laya-env.sh"
PORT="${LAYA_IB_PORT:-4001}"
PRODUCT="${LAYA_PRODUCT:-ES}"
# Python for the live feeds: ~/laya-venv (made by bootstrap-mac.sh, or here). Homebrew's own Python refuses pip installs.
VENV="${LAYA_VENV:-$HOME/laya-venv}"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV" >/dev/null 2>&1
PY="$VENV/bin/python"; [ -x "$PY" ] || PY=python3
ok() { echo "  ok    $*"; }
todo() { echo "  TODO  $*"; }

echo "1. The IB client for Python (ib_async)"
if "$PY" -m pip install -q -U ib_async >/tmp/fabio-ib-pip.log 2>&1; then
  ok "ib_async $("$PY" -c 'import ib_async; print(ib_async.__version__)' 2>/dev/null) (in $VENV)"
else todo "pip install failed: see /tmp/fabio-ib-pip.log"; fi

echo "2. Building fabio-live (the engine on the live feed)"
if dotnet build tools/LiveFeed/LiveFeed.csproj -c Release -o out/live --nologo -v q >/tmp/fabio-live-build.log 2>&1; then ok "out/live/fabio-live.dll"
else todo "build failed: see /tmp/fabio-live-build.log (run ./setup-mac.sh first for the .NET SDK)"; fi

echo "3. IB Gateway on this Mac (port $PORT)"
if [ -d "/Applications/IB Gateway" ] || ls -d "$HOME"/Applications/IB\ Gateway* /Applications/IB\ Gateway* >/dev/null 2>&1 || ls -d "$HOME"/Jts >/dev/null 2>&1; then
  ok "IB Gateway or TWS is installed"
else
  todo "install IB Gateway (stable, macOS): https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"
fi
cat <<EOF
   In IB Gateway (once):  log in with your IBKR username, choose "IB API", then Configure > Settings > API > Settings:
     - Socket port: $PORT (live 4001, paper 4002)      - "Allow connections from localhost only": on
     - "Read-Only API": on (Laya never sends orders)    - "Master API client ID": leave empty
   In Client Portal (once): Settings > Market Data Subscriptions, as a NON-PROFESSIONAL subscriber:
     - "CME Real-Time (NP, L2)"  (about \$12/month; needed for live futures trades and the 10-level book)
     - "US Securities Snapshot and Futures Value Bundle" (about \$10/month, waived with \$30+ commissions that month)
     Also: Settings > Account Settings > Market Data API Acknowledgement: accept, or the API gets no live data.
   Only one session can stream your market data: close TWS / the mobile app's live data on other devices while Laya runs.
EOF

echo "4. Testing the connection and the live data ($PRODUCT, 15 s)"
if (exec 3<>/dev/tcp/127.0.0.1/"$PORT") 2>/dev/null; then
  "$PY" laya/ib_live.py --check --port "$PORT" --product "$PRODUCT" && ok "IB live data works" || todo "fix the message above, then run ./setup-ib.sh again"
else
  todo "nothing listens on 127.0.0.1:$PORT: start IB Gateway, log in, then run ./setup-ib.sh again"
fi

echo "5. History for the bias (prior sessions and the 3-month value area, from IB 1-minute bars)"
if (exec 3<>/dev/tcp/127.0.0.1/"$PORT") 2>/dev/null; then
  echo "   The first download takes about 12 minutes (IB limits history requests); later runs take seconds."
  "$PY" -u laya/ib_history.py --product "$PRODUCT" --port "$PORT" && ok "data/$PRODUCT.ib.bars.gz" || todo "history download failed (start-laya.sh --ib retries it)"
else todo "skipped: IB Gateway is not running (start-laya.sh --ib downloads it)"; fi

echo "6. Gamma levels from FlashAlpha (optional; SPX / SPY levels need a paid plan; Enter to skip)"
if command -v security >/dev/null 2>&1; then
  security find-generic-password -s laya-flashalpha >/dev/null 2>&1 && echo "   A FlashAlpha key is already saved."
  read -r -s -p "   Paste your FlashAlpha API key (hidden; Enter to skip or keep the current one): " key; echo
  if [ -n "$key" ]; then
    security add-generic-password -U -s laya-flashalpha -a "$USER" -w "$key" >/dev/null 2>&1 && ok "saved in the Keychain (item \"laya-flashalpha\")" || todo "could not save to the Keychain"
    "$PY" laya/gamma_feed.py --check || true
  fi
  unset key
else echo "   (not a Mac: set FLASHALPHA_API_KEY instead)"; fi
echo
echo "Start Laya on live IB data:  ./start-laya.sh --ib     (always on: ./laya-service.sh start --ib)"
echo "Keep IB Gateway running and logged in. It restarts itself daily and asks you to log in again once a week."
