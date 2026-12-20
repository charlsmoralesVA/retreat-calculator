# Laya on live Databento data (no ATAS)

Live CME Globex data from Databento feeds Fabio's engine on your Mac. The engine builds every candle with its footprint,
delta, absorption read, profile and order-book walls, and serves the same bridge as the ATAS strategy (localhost:8766).
Laya and the dashboard work exactly as with ATAS. FlashAlpha gamma levels are added automatically when you have a key.

```
Databento live gateway (Chicago) -- trades + MBP-10 --> laya/databento_live.py --> fabio-live (engine, bridge :8766)
                                                                                     |-> dashboard  http://localhost:8770
FlashAlpha (gamma levels, every 30 min) --> laya/gamma_feed.py --------------------->|-> Laya reads every closed candle
```

## Setup (once, in Terminal)

```bash
cd ~/retreat-calculator/atas-fabio      # wherever the project is
./setup-databento.sh                 # asks for your Databento key (and optionally FlashAlpha), tests the connection
./start-laya.sh --databento          # Laya + dashboard on live data   (always on: ./laya-service.sh start --databento)
```

- Your keys go into the macOS **Keychain** (items `laya-databento`, `laya-flashalpha`): never into a file, this folder or git.
- `python3 laya/databento_live.py --check` tests the key and the live licence at any time.
- Logs: `/tmp/fabio-live.log` (feed and candles), `/tmp/fabio-gamma.log` (gamma).
- Other products: `LAYA_PRODUCT=NQ ./start-laya.sh --databento` (MES, MNQ also work).

## Every Fabio tool, and where it comes from

| Fabio's tool | Source in Databento | How |
|---|---|---|
| Candles (5-minute) | `trades` | built from every trade; **close on the clock** at the boundary |
| Footprint (bid x ask per price) | `trades` with the aggressor side | CME marks which side was the aggressor on every trade: `B` = buyer lifted the offer, `A` = seller hit the bid. This is exact, not estimated |
| Delta, cumulative delta, delta at the high and low, imbalances, stacked imbalances | `trades` | from the footprint |
| Absorption vs aggression (battle of orders) | `trades` | heavy selling at the low with price holding (and the reverse), from the footprint and the candle; the same engine as ATAS |
| Big trades | `trades` | whole aggressor orders at or above the filter (60 for NQ, raised after a candle with more than 3): the prints of one order sweeping several prices share its exchange time stamp and are added up, as ATAS's cumulative trades do |
| Volume profile, POC, VAH and VAL, value-area shift, 3-month composition | `trades` | prior sessions come from history (see below) |
| VWAP and its bands, initial balance, overnight high and low, delta (sniper) levels | `trades` | |
| Heatmap and order book walls (pulled vs traded through) | `mbp-10` | the top **10 price levels** each side (2.5 points on ES), refreshed every 100 ms. This covers walls near price. ATAS's heatmap shows deeper levels. Full depth would need `mbo`, which is not built yet |
| Gamma (call wall, put wall, gamma flip, max pain) | FlashAlpha (not Databento) | the index of the traded future (NDX for NQ / MNQ, SPX for ES / MES) converted to futures prices at the current ratio, every 30 min in the session. Context only: Fabio does not use gamma |
| Placing orders | none | Databento is data only. Approvals stay alerts for you to execute; automatic orders would need a broker API (for example Rithmic) |

## How fast

| Step | Time |
|---|---|
| Trade at CME to your Mac | usually tens of milliseconds on home internet (the dashboard badge shows the lag) |
| Candle close | 0.25 s after the boundary (a short wait for trades still in flight; `--close-grace-ms`), or at the first trade of the next candle if that comes sooner. Measured in the test: 0.26-0.27 s |
| Laya's verdict and set-up decision | about 1 s after the close (Sonnet, warm session) |
| Laya's full read | about 3.5-5 s after the close |
| Forming candle on the dashboard | 10 times a second, on screen within about 10 ms of each update |

Laya reads each **closed** candle. A Claude call per tick is not possible, so she does not read inside a forming candle.
The engine and the dashboard see every trade.

## History (the bias needs prior sessions)

- fabio-live keeps every candle it builds in `data/live/ES.live.bars`. After one full session, Laya has the prior day's
  value area. After about 3 months, she has the full composition.
- To start with history on day one, buy 3-4 months of ES trades once. The tool prints the price before buying:
  ```bash
  DATABENTO_API_KEY=$(security find-generic-password -s laya-databento -w) \
    python3 tools/databento_fetch.py --symbol ES --start 2026-08-25 --end 2026-12-04          # price only
  # add --buy to buy it, then:
  ./backtest.sh import --databento data/databento/ES --instrument ES                         # -> data/ES.bars.gz
  ```
  `start-laya.sh --databento` uses `data/ES.bars.gz` automatically.
- After a restart, the feed replays the missed trades (Databento keeps the last 24 hours for live clients), so no
  candle is lost. If the computer was off longer, the dashboard notes the gap.
- **Contract rolls:** the front month is the contract with the most volume the day before, the same rule as the
  backtest. On a roll, all history moves by the measured spread.

## Costs (check the live pages before you subscribe; prices change)

| Item | Cost | Notes |
|---|---|---|
| **Databento CME Standard plan** | **about $199 / month** (it was $179 before Databento's June 2026 price update) | live CME Globex data, **no separate CME exchange licence fee** on this plan, for personal use. Check on databento.com/pricing that live `trades` and `mbp-10` are included |
| Databento Plus / Unlimited | $1,750 / $4,500 a month (annual), plus exchange fees | for firms and redistribution. Not needed |
| Historical trades for the 3-month history | pay per use, once | `tools/databento_fetch.py` prints the exact price before buying |
| **FlashAlpha** (gamma, optional) | free tier: single stocks only. Paid plans from about **$63-79 / month** (sources differ) | SPX/SPY levels need a paid plan. Check flashalpha.com/pricing |
| Claude | your current plan | Laya is Claude Code with the Fabio skill |

A realistic monthly budget is about **$199** for Databento, plus about **$63-79** if you want gamma automatically. Without
gamma, you can type the levels into the dashboard as before.

Not verified here: the exact plan contents, whether MBP-10 is included on Standard, and the FlashAlpha tier for SPX.
Databento's and FlashAlpha's sites could not be opened from this build environment. The figures come from their
announcements and third-party reviews (late 2026). If the book is not licensed on your plan, run trades-only with
`LAYA_NO_BOOK=1 ./start-laya.sh --databento`. That keeps the footprint, delta, absorption and profile, without the walls.

## Checks

```bash
python3 laya/tests/test_databento_feeder.py   # the feeder with Databento's real record classes (no network)
python3 laya/tests/test_live_feed.py          # fabio-live + a fake feed + Laya: clock close < 1 s, footprint, walls, gamma (~1-2 min)
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| Badge says "catching up" for long | the replay since the last candle is running; up to a minute after a long break |
| "no trades for N s" | the market is closed or quiet (CME: Sunday 18:00 to Friday 17:00 New York, break 17:00-18:00 daily). The feed reconnects by itself |
| `exit code 3` in the log | the key or the licence was refused: `python3 laya/databento_live.py --check` |
| "trades are stamped ahead of this computer's clock" | turn on *Set time automatically* (System Settings > General > Date & Time): candles close by the clock |
| Slow-reader warning | the Mac is too busy: close heavy apps, keep it on power |
