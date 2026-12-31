# Fabio orderflow monitor for ATAS

> **Going live on Interactive Brokers: [`GO_LIVE.md`](GO_LIVE.md)** - the checklist, the Laya app (`./make-app.sh`), the readiness check (`./laya-doctor.sh`) and the QA page.
> **Starting the ATAS trial? Follow [`SETUP_GUIDE.md`](SETUP_GUIDE.md)** - everything in order, from the Mac tools to the daily routine.
> **Ready check (everything except ATAS): [`READY.md`](READY.md).**
> **No ATAS: live CME data from Interactive Brokers (about $12–22 a month): [`IB_GUIDE.md`](IB_GUIDE.md), or from Databento (about $199): [`DATABENTO_GUIDE.md`](DATABENTO_GUIDE.md). Gamma from FlashAlpha.**
> **Dashboard:** `./start-laya.sh` -> http://localhost:8770 (Laya on every candle, plan, market map, set-ups, Ask Laya, backtests).
>
> **The screen** is laid out like an order-flow platform: the chart fills it, the tools are a rail at the left, the order-book
> ladder with the big trades stands at the right, and Laya, the market map, Fabio's models and the footprint table are tabs
> beside it. The views at the bottom switch the whole chart: **Flow** (everything), **Footprint**, **Profile**, **Heatmap**
> and **Clean**; **Split** puts the heatmap under the candles. **3D** draws solid, lit candles and bubbles (the front face is
> always at the exact prices) and **Motion** lets the forming candle breathe with the tape; both switch off, and neither ever
> delays a price. While prices are not flowing, "Live data stopped" stands over the chart.
>
> **The chart**: the forming candle moves 10 times a second, drag to
> scroll, wheel or + / − to zoom, drag the price scale to stretch it, double-click to come back to now. Scrolled back, the view
> stays on the candles you are reading while new ones close. Each tool switches on
> and off from its button (all on by default, remembered):
> - **Heatmap**: resting bids and offers behind the candles, one column per second, from dark blue for thin through white, yellow
>   and orange to red for the heaviest.
> - **Bubbles**: big trades (green bought at the offer, red sold at the bid), sized by the order. Each bubble is one whole
>   aggressor order: CME prints an order that sweeps several prices once per price, so prints with the same time stamp and
>   side moving that side's way are added together, as ATAS's cumulative trades do. The filter (60 contracts for NQ,
>   raised after a candle with more than 3, Fabio's rule) is written at the bottom left. They are kept through a restart;
>   where only the candle's card is known, its bubbles sit at the middle of the candle.
> - **Footprint**: bid × ask at every price row inside each candle when zoomed in (3 ticks a row on NQ, 1 on ES), with 3:1
>   diagonal imbalances in bold (a row's ask against the bid one row lower, its bid against the ask one row higher; an
>   untraded row inside the candle counts as 0; the engine's exact rule) and the POC boxed; stacked imbalances (3+ in a row)
>   as a bar beside the candle. A candle rebuilt from IB's 1-minute history has no buyer / seller split: it shows its volume
>   by price, never an invented footprint.
> - **Absorption**: an "A" ring where the engine found absorption at a trade zone (heavy effort, no result), the same test its
>   set-up checklists use. Laya gets it on every candle card (`absorption`).
> - **Volume profile**: today's profile against the right edge, live from the engine (tick by tick), with its value area and POC.
>   Overnight it shows the last cash session's profile.
> - **Value areas**: prior session VAH / POC / VAL (shaded), today's developing value (dVAH / dPOC / dVAL), today's HVN / LVN, the 3-month value.
> - **VWAP ±σ**: session VWAP with its 1 and 2 standard-deviation bands.
> - **IB · ON · London**: initial balance high / low (dIBH / dIBL while the first hour is still forming), overnight and London
>   high / low (they move with the forming candle; the overnight profile takes a candle when it closes).
> - **Delta levels**: today's delta (sniper) levels and the last swing's delta level.
> - **Gamma**: call wall, put wall, zero gamma from FlashAlpha, on the index of the traded future (NDX for NQ, SPX for ES); another day's levels are not drawn. The feed converts them with the futures / index ratio at the time of the options data and posts nothing when that ratio looks stale (outside −0.6 % to +3 %) or no futures price matches that time. Context only, not part of Fabio's method.
> - **EMA 9 / 21**: on the cash-session candles, drawn once warmed up (27 / 63 candles). Context only: Fabio uses VWAP, not EMAs, and no engine or Laya rule reads them.
> - **Volume · Δ**: each candle's volume (grey) and delta (colour); **CVD**: the session's cumulative delta, labelled
>   "CVD (partial)" when some of today's candles were rebuilt from 1-minute history (no delta) after a restart. **Stats**:
>   delta, delta %, volume and big trades as numbers under every candle.
> - **Signals**: the engine's set-ups as filled triangles (▲ long under the candle, ▼ short over it) with Laya's decision on
>   the ticket (✓ approved, ✗ rejected, ⌛ expired, ? waiting); Laya's own alerts as outlined triangles; models on watch as
>   dashed circles. The latest set-up and the latest alert draw their entry, stop and target; hover or click any candle
>   for its own.
>
> The heatmap, bubbles and the forming candle need the live feed (IB or Databento). In practice and example mode, the chart shows the closed candles with their footprints and every level.
> Every level of the forming candle (VWAP, bands, developing value, CVD, delta levels) comes from the engine 10 times a second.
>
> **Accuracy check**: `python3 laya/verify_chart.py` (or **Chart accuracy** on the QA page) recomputes every tool from the raw
> data, separately from the engine's code, and compares: candles = their footprint, imbalances, VWAP and σ, developing
> POC / VAH / VAL, CVD, IB, the live profile, today's HVN / LVN, the forming candle, absorption, every heatmap column and bubble, and that the
> data is live CME data (not practice, example or test data) on a real (not synthetic) history. It also recomputes every level Laya trades
> from (`laya/verify_levels.py`): the prior session's POC / VAH / VAL, the value ladder, the 3-month composition, the bias, the overnight
> and London ranges, the location, today's delta levels, the swing sniper level, the prior session's volume nodes and the zones, straight
> from the bar files (history and live cache, rolls included).
>
> **Tests** (none uses Claude or a real account): `python3 laya/tests/test_nq_live.py` counts every candle, footprint cell, big
> trade, profile, VWAP and delta of a live NQ-sized session again from the raw trades; `node app/tests/desk_nq_test.cjs` checks
> every number of the screen on that feed, moving around while candles close, and what happens when data stops;
> `python3 laya/tests/test_restart.py` (restart, contract roll, history of the wrong market), `python3 laya/tests/test_start_stop.py`
> (crashes, stopping, damaged files), `python3 laya/tests/test_one_laya.py` (never two Layas on the same candles),
> `python3 laya/tests/test_cards.py` (what Laya is sent), `node app/tests/chart_live_test.cjs`,
> `node app/tests/latency_test.cjs`, `node app/tests/desk_values_test.cjs` (every number on the dashboard = the API = the
> recomputation), `python3 laya/tests/test_verify_chart.py`, `python3 laya/tests/test_verify_levels.py`.
>
> **Laya's exam**: `python3 laya/laya_exam.py --skill-command /favio-orderflow-scalp` (or **Laya's exam** on the QA page)
> runs 16 of Fabio's situations, in NQ-sized candles (`--product ES` for ES), through the real engine (textbook long at VAL, textbook short at VAH, absorption not yet
> won, the prior POC as a rejector after acceptance above value, a delta (sniper) level the engine only watches (`model_watch`),
> and the traps: explosive approach, long against the auction, weak effort, buyers never winning, sellers getting a
> result, the middle of value, a book wall and options levels alone, candles without order flow). It sends each one to Laya with her live prompt and grades
> her decision, action, pillars, tools, stop and target against Fabio's rules, and that she names the model she acts on.
> Test: `python3 laya/tests/test_laya_exam.py`.
> **Mac in one paste:** `/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/charlsmoralesVA/retreat-calculator/main/atas-fabio/bootstrap-mac.sh)"`
> **Which of Fabio's tools ATAS provides, and what Laya watches: [`FABIO_TOOLS.md`](FABIO_TOOLS.md).**
> **Backtest on years of data before trading: [`BACKTEST_GUIDE.md`](BACKTEST_GUIDE.md).**

An ATAS indicator (and an optional strategy) that watches for the three pillars of the method in the
`fabio-orderflow-strategy` skill: **bias -> location -> confirmation (battle of orders)**.
`SPEC.md` lists every rule, where it comes from, and what is still missing.

> **There is no Pine Script.** Pine Script is TradingView's language. ATAS indicators are C# programs compiled into a
> `.dll` that ATAS loads. This folder contains that C# source plus an installer that builds the `.dll` on your PC.

## Install it in ATAS
One build runs in the classic ATAS and in ATAS X (docs.atas.net). Install the **.NET 10 SDK** first
(https://dotnet.microsoft.com/download; on a Mac also `brew install --cask dotnet-sdk`).

| You use | Run | DLLs go to |
|---|---|---|
| Classic ATAS or ATAS X on **Windows** | double-click **`install.cmd`** (or `install.cmd "D:\your\ATAS folder"`) | `%APPDATA%\ATAS\Indicators` + `\Strategies` (ATAS X: `%APPDATA%\ATAS X\...`) |
| ATAS X on **macOS** | `./install-mac.sh` in Terminal | `~/Library/Application Support/ATAS/Indicators` + `/Strategies` |

The installers find ATAS, pick the .NET version from ATAS's own runtime file, build against **your** ATAS files and copy
the two DLLs. ATAS X loads them by itself; classic ATAS shows a reload button.
Then open a **5-minute ES or NQ chart**, load **at least 20 days** (60+ for the 3-month value area) and add the
indicator **"Fabio Orderflow Monitor"**.

If the build stops with an error, send the red lines: the code was written against ATAS's open-source API and checked
against stand-ins, but it has not been compiled against the real ATAS files yet.

## What you see on the chart
| On the chart | Meaning |
|---|---|
| Gold / red / green lines | Previous session POC / VAH / VAL (cash session, New York time) |
| Grey dashes | 3-month composition value area (VAH / VAL) |
| Blue line | Session VWAP (context only) |
| Purple dashes | Initial balance |
| Green up-arrow / red down-arrow | A set-up: every required rule was met on that **closed** bar |
| White / red / green dashes | Entry / stop / target of the trade from that set-up |
| Green square / red cross / grey dot | Result: target / stop / flat at the end of the session |
| Panel (top left) | Bias and why, location, VWAP, IB, **history statistics**, and the live checklist of the nearest zone |

**Past days and weeks:** yes. The indicator calculates every loaded bar, so all set-ups, entries, stops, targets and
results are drawn for the whole history on the chart, and the panel shows the totals (trades, win rate, total R,
average R, max drawdown). Load more days to see more.

**Alerts:** a new live set-up raises an ATAS alert with entry, stop and target (setting "Alert on new set-up").

## Which data it uses, and how
| Data | Used for | Role |
|---|---|---|
| Volume profile of the previous cash session (POC, VAH, VAL) | Zones: VAL/VAH are faded inside value; POC becomes a rejector after acceptance outside | **Required** (location) |
| Day-over-day value-area shifts, 5-session narrative, 3-month composition profile | Bias; a long against the long-term auction is blocked | **Required** (bias) |
| Delta of each bar vs recent bars | Absorption (heavy delta, no result) then the other side winning in the body | **Required** (confirmation) |
| Effort vs result on the approach (delta vs distance travelled) | The reactor filter: an effortless explosion into the level is skipped | **Required** |
| Footprint rows (bid/ask volume per price) | Where the losing side's heavy prints sat inside the absorption bar | Confluence (shown, not required) |
| Big trades / prints (ATAS cumulative trades, filter 60 contracts, auto-scaled above 3 per bar) | Big prints with the winning side | Confluence, live only |
| Delta / sniper level (strongest delta price of the session profile) | Agrees with the zone? | Confluence |
| Swing sniper level (profile over the last swing leg, strongest delta price) | Reload level for Laya; counts inside value | Shown to Laya |
| Session VWAP | Context in the panel | Shown only |

**Not in the skill, so not added as Fabio's rules:** "delta EMA" and "POH". If you have a source where Fabio defines them,
send it and they can be added. The skill's detailed models (stacked profiles, momentum / reload / locked-value models,
IVB rules, gap model, pre-market mapping) live in reference files that were not available; see `SPEC.md`.

## Laya on every candle (recommended)
Laya (Claude with the Fabio skill) reads **every closed candle** and decides every set-up: the strategy publishes a
candle card per bar on its local bridge, `laya/laya_runner.py` hands each one to Claude Code (`claude -p`, your plan),
and the **Laya Tape Desk** app (https://claude.ai/artifact/HcjbAHrF2AEQcpW2o7Jfad, install it from the Claude desktop
app) shows the live tape with her reads, set-ups, Mac notifications and a menu-bar status. Setup: **`laya/README.md`**.

## The strategy and Laya (optional)
"Fabio Orderflow Strategy" starts with **trading OFF**: it only reports set-ups. It also runs a **bridge for Laya**
(Claude with the Fabio skill) on `localhost:8766`: with "Require Laya approval" on, each set-up waits for Laya to
approve or reject it. Switched on, it trades one position: market entry, then a stop order and a limit target; when one
fills the other is cancelled; flat at the end of the cash session; stops for the session after 2 losing trades;
an approved entry is skipped if price has run more than 8 ticks. Laya can veto, never lift these limits.
Setup on the Mac, costs and the staged go-live: **`laya/README.md`**. **Use a simulation account first.**

## Settings to check first
- **Exchange time zone** (default `America/New_York`) and **cash session** 09:30-16:00. Your own chart time zone does
  not matter: candles are converted from UTC to New York time, daylight saving included.
- The absorption / confirmation multipliers and zone tolerance are my starting values, not Fabio's numbers. Watch the
  history statistics on your own instruments and adjust.

## For developers
| Path | What it is |
|---|---|
| `src/Core/` | ATAS-independent engine (profiles, bias, zones, battle of orders, confluence, exits, tick aggregation, backtester) |
| `src/Atas/` | ATAS adapter (`FabioFeed`, indicator, strategy) and the two project files (`Indicator/`, `Strategy/`) |
| `tests/FabioOrderflow.Tests/` | 649 checks: `dotnet run --project tests/FabioOrderflow.Tests` |
| `laya/` | `laya_runner.py` (Laya reads every candle), MCP server, her instructions, `check_connection.py`, sample real reads |
| `app/` | Laya Tape Desk: sources in `src/` and `fonts/`, joined into `laya-desk.html` by `build_desk.py`; browser tests in `tests/` |
| `tools/BridgeDemo/` | Practice feed for Laya without ATAS (same engine, same bridge) |
| `tools/Backtest/`, `backtest.sh` | `fabio-backtest`: import Databento / CSV trades or an ATAS export, run, walk-forward sweep, HTML report (`BACKTEST_GUIDE.md`) |
| `laya/ib_live.py`, `laya/ib_history.py`, `setup-ib.sh` | Interactive Brokers live feed (tick-by-tick trades, quotes, 10-level book) and 1-minute history for fabio-live (`IB_GUIDE.md`) |
| `tools/databento_fetch.py` | Prices, buys and downloads CME trades from Databento for the backtest |
| `laya/desk_server.py`, `start-laya.sh` | Local dashboard at http://localhost:8770: the desk, Laya's runner, Ask Laya, backtests (`app/tests/local_desk_test.cjs`) |
| `src/Core/Models.cs`, `MODELS_GUIDE.md` | Fabio's models as switchable units (ZoneReaction, IVB); how to add the rest from the skill; `./backtest.sh models` compares them |
| `src/Core/Liquidity.cs` | Order book (heatmap) context on every live candle card: walls, imbalance, pulled / eaten walls |
| `laya-service.sh` | Laya and the dashboard as a pm2 background service (start / status / logs / restart / stop) |
| `backtest-atas.sh` | Backtest the newest ATAS export: defaults, sweep, Laya's review, report |
| `laya/review_backtest.py` | Laya reads a backtest report and proposes changes within Fabio's method |
| `tools/Replay/` | `fabio-replay`: run trade CSVs through the engine outside ATAS |
| `tools/AtasCompileCheck/`, `tools/AtasStubs/` | Stand-ins for the ATAS API (built from ATAS's open-source code) for compiling and exercising the adapter on Linux |

Manual build: `dotnet build src/Atas/Indicator/FabioOrderflow.Indicator.csproj -c Release -p:ATAS_BASE="C:\Program Files (x86)\ATAS Platform"`
(add `-p:AtasTarget=net8.0-windows` for ATAS 7.x).

## Honest status
- Engine, confluence, backtester, bridge and replay tools: 649 checks pass, including the real indicator and strategy
  classes driven the way ATAS calls them (history load, live ticks, alerts, orders with simulated fills and rejections,
  Laya approve / reject / timeout, the bridge over real HTTP).
- Laya's MCP server tested end to end with a real MCP client against the practice bridge.
- The ATAS calls follow ATAS's developer docs and open-source indicators; builds cleanly for Windows (.NET 8 / 10) and
  macOS (.NET 10) against stand-ins of the ATAS API. **Not yet compiled against your real ATAS files or run inside ATAS**:
  the installer does that compile on your machine.
- The thresholds are placeholders and nothing has been run on real market data. Not financial advice.
