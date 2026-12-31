# Going live with Interactive Brokers: the checklist

Everything on the Mac side is ready before the IBKR account is approved. IB has no API key: Laya connects to **IB Gateway**,
which you log in to yourself (read-only). So once the account is approved, only the broker steps are left.

## Now (before approval), once

```bash
cd ~/retreat-calculator && git pull origin ccr-fc3e3057-0ka152
cd atas-fabio
./setup-mac.sh          # builds and tests the engine (every line should be [x])
./setup-ib.sh           # installs the IB client; the IB steps say TODO until the Gateway runs (that is expected)
./make-app.sh           # the Laya app: ~/Applications/Laya.app with its icon, and Laya on the Desktop
./laya-doctor.sh        # what is left: should say "READY on this Mac. Only the broker steps are left"
```

Settings live in `laya.env` (your copy, never overwritten by updates): `LAYA_PRODUCT=NQ`, `LAYA_IB_PORT=4001`, and
`LAYA_FEED=ib` (the app starts live) or `practice`. Double-click **Laya** on the Desktop: until IB is ready, choose
**Practice**.

## After approval

1. **Client Portal** (ibkr.com) > Settings > Market Data Subscriptions, as a **Non-Professional** subscriber:
   - **CME Real-Time (NP, L2)** (North American Futures)
   - **US Securities Snapshot and Futures Value Bundle**
   - Settings > Account Settings > **Market Data API Acknowledgement**: accept.
2. **IB Gateway** (stable, macOS) from interactivebrokers.com. Log in with **IB API** and **Live**, then Configure >
   Settings > API > Settings: socket port **4001**, **Allow connections from localhost only** on, **Read-Only API** on.
   Under Lock and Exit, choose **Auto restart** so the Gateway stays logged in through its daily restart (IB still asks
   you to log in again about once a week).
3. In Terminal: `./setup-ib.sh` once more. It checks the live data and downloads the NQ history (about 12 minutes).
4. `./laya-doctor.sh` should end with **READY**.
5. Double-click **Laya**. The dashboard opens at http://localhost:8770 on live NQ.
6. In the cash session: QA page > **Chart accuracy**. Every line must be `ok` (or `skip` with its reason, for checks
   that need a full session loaded first: run it again after the first hour). A `FAIL` names the tool and the candle.
7. QA page > **Laya's exam** (about 2 minutes; it uses your Claude plan). It should end `PASSED 16 of 16`. A `FAIL`
   shows what Fabio's rule required and what Laya answered.
8. Look at the feed badge at the top of the dashboard. **Green** `IB NQH7 live · <1 s` is the market. **Amber** means
   not yet: `catching up`, `no trades for N s` (normal in the daily CME break, 17:00-18:00 ET), `TEST FEED, not a
   market` (a stand-in, never trade it) or `SYNTHETIC HISTORY` (the levels come from made-up candles: delete
   `data/NQ.ib.bars.gz` and run `./setup-ib.sh`). **Red** shows IB's error message.

**A paper account** (IB Gateway port 4002) gets CME data only when your live account shares its subscriptions with it
(Client Portal: Settings > Account Settings > Paper Trading Account > share real-time market data). Set
`LAYA_IB_PORT=4002` in `laya.env` to use it. The readiness check reminds you.

**The Mac during the session:** plugged in, lid open (macOS sleeps on battery or with the lid closed, and the feed stops
with it), and the clock set automatically (candles close on the Mac's clock). The readiness check checks the clock.

**What restarts by itself**

- IB Gateway restarts or the connection drops: the feed reconnects and fills the gap from IB's trade history.
- The engine, the feed or the gamma feed crashes: `start-laya.sh` starts it again (live after about 3-4 s in the tests).
- Laya's reader stops: the dashboard restarts it. The whole service stops: pm2 restarts it.
- While prices are not flowing, **"Live data stopped"** stands over the chart after 3 s, with the time of the last one.

**What a restart keeps:** the last sessions' candles with their footprints, the day's big trades, Laya's reads, her plan,
your options levels and the decisions on set-ups. Candles that closed before the restart are marked `history`: Laya reads
them as context, not as new signals. Two things are not kept: the heatmap starts again from that moment, and with IB the
big trades printed while the engine was down stay missing (IB's trade history has no buyer / seller; Databento's has).

## The quarterly roll (now: NQZ6 to NQH7)

NQ expires on the third Friday of March, June, September and December. The history follows the **8-day rule** (the
nearest contract until 8 days before its expiry), so **NQH7 is the front month from the 11 December 2026 session**
(starting 18:00 ET on 10 December; NQZ6 expires 18 December). The live feed streams both contracts and switches at a
session start once the new one trades more. Nothing to do:

- `./laya-doctor.sh` says which contract is the front and when the next one takes over.
- The older candles are moved onto the new contract's prices (back-adjusted), so the levels and the value ladder stay
  comparable. The live cache keeps the prices that traded; the switch is recorded in it with its exact time.
- The feed badge shows the contract Laya reads. When it switches, the chart, footprints, bubbles and levels of the days
  before move onto the new contract's prices by themselves. No restart needed.
- Laya trades the front month only: set up your orders on the contract the badge shows.

## Every day

1. Log in to IB Gateway (it may not need you if Auto restart kept it in).
2. Double-click Laya (or leave it running).

## Auditing, QA and updates

- **QA page:** the **QA** button on the dashboard (http://localhost:8770/qa) runs the readiness check, the signal
  history report (every candle's tools, every set-up and why it ended, every signal, Laya's reads and the rule audits
  against Fabio's model), the scorecard, and the practice history. Reports are saved in `reports/history/`.
- **Raw records:** `data/live/history/history-NQ-<date>.jsonl` (one line per event), `data/live/journal-NQ.jsonl` (Laya's
  reads and decisions), `data/live/NQ.live.bars` (every live candle with its footprint).
- **Logs:** `./laya-service.sh logs`, `/tmp/fabio-live.log` (feed), `logs/` (Laya's runner), `~/Library/Logs/Laya/launcher.log` (the app).
- **Updates:** `git pull origin ccr-fc3e3057-0ka152`, then `./laya-service.sh restart`. The app runs the project's own
  scripts, so it updates with the pull; nothing to rebuild. Run `./make-app.sh` again only if you move the folder.
  After the December 2026 update, run `./laya-service.sh start --ib` once instead of `restart`: it gives the engine more
  time to stop cleanly.
- **Stop:** `./laya-service.sh stop`.

## The live QA round (first week)

1. Run one full session, then press **Chart accuracy** and **Signal history: last session** on the QA page.
2. Check the order flow against exchange-flagged trades once (IB infers buyer / seller; see IB_GUIDE.md, "Before you trust it").
3. On the chart, zoom into a few candles and compare the footprint (bid × ask per price), the bubbles and the heatmap
   with what IB's own window (or ATAS) shows for the same minutes.
4. Read the timelines of a few signals and Laya's alerts against the chart and Fabio's rules. Each failed rule is filed
   under Fabio's pillar (bias, location, approach, battle, risk), so a wrong call can be traced to the exact check.
