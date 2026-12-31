# Laya on live Interactive Brokers data (about $12–22 a month)

Live CME futures data from your Interactive Brokers account feeds Fabio's engine on your Mac. It is the same engine as the
ATAS and Databento versions. It builds every candle with its footprint, delta, absorption read, profile and order-book
walls, and serves the same bridge on localhost:8766. Laya reads every closed candle. The dashboard shows the forming
candle, its live footprint and a heatmap of the order book, refreshed 10 times a second.

```
IB Gateway (on your Mac, logged in) -- tick-by-tick trades + quotes + 10-level book --> laya/ib_live.py
        --> fabio-live (engine, bridge :8766) --> dashboard http://localhost:8770  (heatmap, live candle, live footprint)
                                              --> Laya reads every closed candle
IB 1-minute bars (history, 3 months) --> laya/ib_history.py --> data/ES.ib.bars.gz (prior sessions, value areas)
```

## Setup (once)

1. **IBKR account** (a cash or margin account with futures permission).
2. **Market data.** Go to Client Portal > Settings > Market Data Subscriptions and register as a **non-professional**
   subscriber. Then subscribe to:
   - **CME Real-Time (NP, L2)**: about **$12.10 a month**. You need it for live trades and the 10-level book.
   - **US Securities Snapshot and Futures Value Bundle**: about **$10 a month**. IB waives it in any month you pay
     $30 or more in commissions.
   - Also go to Settings > Account Settings > *Market Data API Acknowledgement* and accept it. Without it, the API gets
     no live data.
3. **IB Gateway** ([download, stable, macOS](https://www.interactivebrokers.com/en/trading/ibgateway-stable.php)). Log
   in and choose *IB API*. Then go to Configure > Settings > API > Settings:
   - socket port **4001** (4002 for a paper login)
   - *Allow connections from localhost only*: **on**
   - *Read-Only API*: **on**. Laya never sends orders.
4. In Terminal:
   ```bash
   cd ~/retreat-calculator/atas-fabio
   ./setup-ib.sh            # installs ib_async (into ~/laya-venv), builds fabio-live, tests the data, downloads 3 months of history
   ./start-laya.sh --ib     # Laya + dashboard on live IB data   (always on: ./laya-service.sh start --ib)
   ```

Your settings are saved in `laya.env` (made from `laya.env.example` the first time): `LAYA_PRODUCT=NQ` and
`LAYA_IB_PORT=4001` there, so the commands above need no prefix. `./laya-doctor.sh` says what is left, and
`./make-app.sh` builds the Laya app for the Desktop. The full checklist is in [`GO_LIVE.md`](GO_LIVE.md).

Laya never sees or stores your IB password. You log in to IB Gateway yourself, and Laya only connects to it on this
Mac, read-only. Optional gamma levels come from FlashAlpha, set up the same way as in the Databento guide. TWS works
too: set `LAYA_IB_PORT=7496`. For a paper login, use `LAYA_IB_PORT=4002`. For other products, set `LAYA_PRODUCT=NQ`
(MES, MNQ, CL, GC also work).

## Nasdaq: NQ and MNQ

- Run Laya on **NQ** even when you trade **MNQ**: `LAYA_PRODUCT=NQ ./start-laya.sh --ib`. The prices are the same.
  Fabio's big-trade size (about 60–75 contracts) refers to the full-size contract, and the micro's tape is thin and
  mostly small orders. The same CME Real-Time (NP, L2) subscription covers both.
- For NQ and MNQ the engine scales its tick distances by 4, because NQ moves about 4 times as many ticks as ES. That
  sets zone tolerance to 24 ticks (6 points), stop buffer to 8 ticks (2 points), the footprint edge to 8 ticks and the
  ledge width to 16 ticks. These are Assumed values, and any value you set with `LAYA_ENGINE_SETTINGS` wins.
- One footprint row on NQ is 3 ticks (0.75 points), DeepCharts' standard for NQ. NQ trades only a few contracts at each
  tick, so on single ticks an ordinary candle shows dozens of 3:1 "imbalances" by chance. ES stays at 1 tick a row.
- IB's book is 10 levels a side. On NQ that is only 2.5 points each way, so the heatmap shows the walls close to price.

## Before you trust it: check the order flow (once, in your first week)

IB does not send the exchange's buyer / seller flag, so `ib_live.py` infers it from the bid and offer at each trade.
In a simulation this is right on 95–99 % of the volume when quotes and trades arrive in order. If IB's quote and trade
streams drift a few milliseconds apart in a fast NQ market, the simulated accuracy falls to 70–85 %. Only your own
connection can show which case you are in, so check it once against exchange-flagged trades for the same day:

```bash
# 1. run Laya on IB for one full session (it records data/live/NQ.live.bars)
# 2. buy that day of NQ trades from Databento (pay as you go; the price is shown first, a few dollars for one day)
DATABENTO_API_KEY=... python3 tools/databento_fetch.py --symbol NQ --start 2026-12-07 --end 2026-12-08 --buy
./backtest.sh import --databento data/databento/NQ --instrument NQ --out data/NQ.check.bars.gz
# 3. compare, candle by candle
python3 tools/compare_flow.py data/live/NQ.live.bars data/NQ.check.bars.gz --day 2026-12-07 --rth
```

The comparison reports delta correlation, delta sign agreement, footprint agreement and big trades, then gives a
verdict:

- **good**: correlation of 0.90 or more and the sign right on 90 % or more of candles. Use IB as is.
- **usable with care**: Laya already weighs small imbalances lightly on IB data.
- **not reliable**: use a feed with the exchange's flag for live reads (Databento, or ATAS with Rithmic / CQG).

## Laya's scorecard

```bash
python3 laya/scorecard.py --product NQ              # all recorded sessions;  --days 10 for the last 10
```

The scorecard covers three things. It shows how many candles Laya read and how fast. It grades each alert at the alert
candle's close against a fixed 15 / 30-point bracket and the next hour, and compares that with the same bracket on
every other candle as the baseline. It also plays out each engine set-up Laya approved or rejected with its own stop
and target, which shows what her vetoes saved or missed. It reads only what was recorded live. Judge it after several
weeks, not days.

## The QA history: every signal, every check, every read

While Laya runs, the bridge writes a history of everything that happens on the chart to
`data/live/history/history-NQ-<date>.jsonl`, one file per session. It works the same with IB, Databento and ATAS
(next to the ATAS journal). The history holds:

- **Every candle**, with the tools that had data and what was missing: footprint, delta, big trades, imbalances, the
  order book walls, the profile, VWAP, IB and composition. Each candle is also marked live or replayed.
- **Every set-up the engine had in play**, from the candle it first appeared with all of its checks. Each change
  ("Losing side absorbed" becomes met) is recorded, and so is how it ended. The possible endings are:
  - `became_signal`
  - `blocked`: a discipline rule held it back, such as 3 set-ups already this session
  - `not_chosen`: another set-up ranked higher
  - `zone_broke`: the zone failed (invalidated)
  - `left_zone`: price left without a set-up
  - `absorption_expired`: absorption, but no winner in time
  - `conditions_not_met`: the rules that failed are named
  - `session_end`

  Each failed rule is filed under Fabio's pillar: bias, location, approach, battle or risk.
- **Every signal** from its creation, with the full checklist, entry, stop, target and R:R. Laya's decision is
  recorded with its reason and timing. Warnings are recorded on the way: `winner_failed` when the confirmation candle's
  extreme is taken out, and `zone_retested`. So is how it ended: target, stop (the zone broke) or the session end, in
  points and R.
- **Every read by Laya.** Each read records her action, phase, model and confidence. It also records her account of the
  pillars, the tools her read rests on, and her invalidation level. Watches are followed until she promotes them to an
  alert, drops them or invalidates them. Alerts carry her entry, stop and target and are played out like the engine's
  signals.
- **Every switched-off model's set-up** (watch signals). When a model that is off meets every rule, it is
  followed like a live signal under the same discipline rules (one at a time per model and side, the session cap,
  the spacing). It is never traded. This builds each model's live track record before you switch it on.
- **Rule audits of her calls**:
  - alerts away from a zone, against the bias, on a candle without order flow, inside a compression, or after an
    effortless approach
  - alerts without all four pillars, without a stop and target, with the stop not beyond the zone, or with R:R below 1
  - a battle or set-up read without order-flow evidence
  - citing a tool that had no data
  - approving a set-up her own read disagrees with

```bash
python3 laya/history_report.py --product NQ              # all sessions;  --days 5;  --day 2026-12-08
```

The report starts with pass / check lines and is written to `reports/history/`. It covers:

- tool coverage, and which tools her reads rest on in each phase
- the engine's funnel: in play, then why each set-up ended, then signals, decisions and outcomes
- whether each of Fabio's confluences changed the results
- the switched-off models' track record (targets, stops and R per model)
- her watches, alerts and audits, and where she and the engine disagree
- a timeline of every signal

`GET /history?kind=signal_closed,shadow_closed&limit=50` on the bridge shows the newest events live.

On the dashboard, the **Signal history** panel lists the same thing as it happens. Each entry shows the engine's
signals, Laya's alerts, the switched-off models' signals, the set-ups not taken and the audits, with the entry,
stop, target and outcome in R. The buttons filter by type, and "Timeline and checks" opens each one's full record.

## Every Fabio tool, and where it comes from

| Fabio's tool | From IB | How |
|---|---|---|
| Candles (5-minute) | tick-by-tick trades (`AllLast`) | built from every trade, **closed on the clock** 0.25 s after the boundary |
| Footprint (bid × ask per price) | trades + the bid/ask at that instant (`BidAsk` tick-by-tick) | IB does not label the aggressor, so each trade is compared with the quote: at or above the offer means a buyer, at or below the bid means a seller, in between uses the tick rule. In a simulated market this was right on **99.2 %** of trades. Databento/Rithmic give the exchange's own flag (100 %) |
| Delta, cumulative delta, delta at the high/low, imbalances, stacked imbalances | from the footprint | |
| Absorption vs aggression (battle of orders) | from the footprint + candle | same engine as ATAS |
| Big trades | trades | whole aggressor orders at or above the filter (60 for NQ, raised after a candle with more than 3): CME prints an order that sweeps several prices once per price, so prints with the same time stamp and side, moving that side's way, are added up, as ATAS's cumulative trades do. IB's times are to the second, so a print's stamp is IB's second plus its network batch's arrival: one batch = one stamp, separate batches never share one. Two separate same-side orders in one batch can still be added up (no feed through IB can tell them apart); Databento's exchange time stamps separate orders exactly. Also drawn as rings on the heatmap |
| Volume profile, POC, VAH/VAL, value-area shift, 3-month composition | trades + IB history | prior sessions come from IB 1-minute bars (see below) |
| VWAP and bands, initial balance, overnight high/low, sniper (delta) levels | trades | |
| **Heatmap** and order-book walls (pulled vs traded through) | market depth, 10 levels each side | refreshed every 100 ms and recorded once a second for the dashboard heatmap (45 minutes kept). ATAS shows deeper levels |
| Gamma (call/put wall, flip, max pain) | FlashAlpha (optional) | context only. Fabio does not use gamma |
| Orders | none | read-only. Approvals stay alerts that you execute |

## The dashboard in real time

- **Views** (bottom left): *Flow* (everything), *Footprint* (zoomed in, bid × ask at every price), *Profile* (the auction),
  *Heatmap* (the order book second by second, 5, 15 or 45 minutes) and *Clean*. *Split* shows the heatmap under the candles.
- **Order book** at the right (it appears by itself with `--ib` or `--databento`): 10 offers over 10 bids with the size at
  each price, walls marked (at least twice the average size), and the list of big trades under it.
- **Battle of orders** on the Laya tab: sold against bought in the forming candle, its delta, pace and where it would
  close in its range, with one plain sentence on effort and result: its delta and its move are measured against the last
  20 candles, so two contracts either way reads "even", and a big push that moves price one tick reads "little result".
- **Models** tab: every model of Fabio's with the rules it has met on the last closed candle and what is missing.
- **Footprint:** the *Live* button on the Candle tab shows the forming candle's footprint as it builds, with 3:1 diagonal
  imbalances. Click a candle on the chart or in the tape to look at a closed one.
- **Refresh:** the engine rebuilds the live view every 100 ms and the dashboard receives each one as soon as it is
  built (it waits on the request instead of asking on a timer). A trade is on screen within about 0.1 s of reaching
  your Mac (measured: 9.8 views a second, each drawn 8 ms after it was built; `node app/tests/latency_test.cjs`), and a
  closed candle's card replaces the forming candle in the same frame.

## How fast, honestly

| Step | Time |
|---|---|
| Trade at CME to your Mac through IB | usually well under a second. IB's feed is fast, but it is **not** a raw exchange feed like Databento or Rithmic: it groups quotes, and its trade times are only to the second, so Laya stamps the sub-second part when the trade arrives. The badge shows "under 1 s" |
| Candle close | 0.25 s after the boundary (measured 0.26–0.27 s in the tests) |
| Laya's verdict / full read | about 1 s / 3.5–5 s after the close (Sonnet, warm session) |
| Dashboard | 10 updates a second, each drawn a few milliseconds after it is built |

Laya reads each **closed** candle. One Claude call per tick is not possible. The engine and the dashboard see every
trade.

## History

- `laya/ib_history.py` downloads 1-minute bars for the last 66 trading days (about 3 months). The first run takes
  about 12 minutes, because IB limits history requests. After that it only fetches the new days, in seconds, every
  time `start-laya.sh --ib` starts.
- What this history is: IB gives open, high, low, close and volume per minute, not every trade. So each minute's volume
  is spread evenly over its range. The prior-day POC, VAH, VAL and the composition come out close to the real ones.
  The past candles have **no footprint or delta** (0).
- Candles recorded live by fabio-live (`data/live/ES.live.bars`) have the real footprint and delta and take
  precedence. After a few weeks of running, your recent history is fully real.
- If you own `data/ES.bars.gz` (a Databento trade history import), it is used instead.
- Rolls: the front month is the nearest contract until 8 days before expiry (NQZ6 to NQH7 from the 11 December 2026
  session). Older bars are shifted by the measured spread. A roll only ever moves forward, to the later contract: a
  quiet session on the new one never sends the history back to the old one. The live cache records each switch with
  its exact time (`R` line: from, to, spread), so a restart puts every candle on the same contract's prices.
- After a restart, the feed replays up to the last 30 minutes of trades from IB, so the forming candle is not lost.
- After a restart in the middle of the session, the candles so far, Laya's reads, her plan and the day's big trades come
  back on the tape and the chart. Those candles are marked `history`; Laya reads them as context: they closed before the
  restart. A candle that had to be rebuilt from IB's 1-minute history has no buyer / seller split: the chart shows its
  volume by price instead of a footprint, and Laya is told there is no order flow in it.
- The feed badge turns amber with `SYNTHETIC HISTORY` if the history file is made-up practice data (the levels would not
  be the market's). Delete `data/NQ.ib.bars.gz` and run `./setup-ib.sh` to download the real one.

## IB's rules to know

- **One market-data session at a time.** If you open live data in TWS or the IBKR mobile app on another device with
  the same username, IB cuts this one off. The feed retries by itself. A second username for the phone avoids this.
- **IB Gateway restarts once a day** (you choose the time in its settings) and asks for a **new login once a week**.
  Laya waits and reconnects. Log in again when it asks.
- IB allows tick-by-tick streams for 5 % of your market data lines: **5** with the base 100 lines, and one request per
  contract every 15 seconds. Laya uses 4: trades and bid/offer for the front month and the next contract (its trades
  decide the roll). Another program asking for tick-by-tick data on the same username can take the fifth; beyond that IB
  refuses, and the feed asks again later (16 s, 32 s .. 256 s).
- The non-professional price applies only if you trade for yourself. A professional pays about $145 a month for CME L2.

## Costs (check IB's pages before subscribing; prices change)

| Item | Monthly |
|---|---|
| CME Real-Time (NP, L2) | about $12.10 |
| US Securities Snapshot and Futures Value Bundle | about $10, waived with $30+ commissions that month |
| IB Gateway, the API, history | free |
| FlashAlpha gamma (optional) | about $63–79 (SPX needs a paid plan) |
| **Total without gamma** | **about $12–22 a month** (vs about $199 for Databento) |

## Checks

```bash
./laya-doctor.sh                          # everything, including IB: while Laya runs it reads her feed's status
                                          # (no second IB connection); otherwise it runs the check below
~/laya-venv/bin/python laya/ib_live.py --check --product NQ --client-id 33   # IB Gateway, the contract, trades,
                                          # quotes and depth for 15 s (33: never the running feed's own id, 31)
python3 laya/verify_chart.py              # during the session: the chart and every level against IB's own data
python3 laya/verify_levels.py             # every level Laya trades from, recomputed from the bar files
python3 laya/tests/test_ib_feeder.py      # the feeder against a simulated IB (classifier, replay, book, failures)
python3 laya/tests/test_ib_live.py        # end to end: history, live candles, /live heatmap, Laya reads (~2 min)
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Cannot reach IB Gateway` / exit code 1 in `/tmp/fabio-live.log` | start IB Gateway and log in. Check that the port matches (4001 live, 4002 paper) |
| `exit code 3`, "not subscribed" (354 / 10089) | subscribe to CME Real-Time (NP, L2) and accept the Market Data API Acknowledgement |
| "no depth" warning (10092 / 2152) | the L2 part is missing. Trades, footprint and delta keep working, but there is no heatmap |
| Data stops when you open the IBKR app | one market-data session per username (see above) |
| Badge says "catching up" | the replay since the last candle is running |
| "no trades for N s" | the market is closed (CME: Sunday 18:00 to Friday 17:00 New York, break 17:00–18:00) |
| `client id is already in use` (326) | something else uses id 31 (a second copy of Laya, or a check run with the default id). Stop it, or give the check `--client-id 33` |
| Paper account (4002): no data | share the live account's market data with the paper account (Client Portal: Settings > Account Settings > Paper Trading Account) |
| Badge says `TEST FEED, not a market` | a stand-in feed is running (tests or practice). Restart with `./start-laya.sh --ib` |
| Badge says `SYNTHETIC HISTORY` | delete `data/NQ.ib.bars.gz` and run `./setup-ib.sh` |
| "Live data stopped" over the chart | no new price for 3 s: the feed or the engine is restarting (it clears by itself) or IB Gateway is logged out |
| "these are not the same market's prices" over the chart | the history file belongs to another product, or is made-up data: delete the files the message names and run `./setup-ib.sh` |

## Switching engine models on (after a backtest)

The trend models (MomentumTrend, ReloadTrend, Trapped), the structure models (LockedValue, Stair, GapFill), the deep-charts models (BandSqueeze, Explosion, DeltaPrint, DeepEffort), IVB-1 / IVB-2, the volume ledge, the 3-month composition zones and the delta-level zones are
off by default. Laya still sees them on every candle (`model_watch`), and the history follows their set-ups as watch
signals (see the QA history above). Check their live record there along with the backtest. Once a backtest on real trade data supports them:

```bash
./backtest.sh models --bars data/ES.bars.gz                      # each model alone, in- and out-of-sample
LAYA_ENGINE_SETTINGS="EnableMomentumTrend=true;UseDeltaLevels=true" ./start-laya.sh --ib
```
