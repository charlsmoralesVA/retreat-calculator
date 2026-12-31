#!/usr/bin/env python3
"""
The Interactive Brokers path end to end, without IB or Claude: ib_history.py and ib_live.py against the IB stand-in
(laya/tests/fake_ib), fabio-live building the candles, and laya_runner.py with the fake Claude. 1-minute candles, about
2 minutes.

Checks: the IB history loads as prior sessions; the feed goes live; a candle closes on the clock within 1 s of its end;
every candle has its footprint, delta and book walls; GET /live serves the forming candle with its footprint ladder,
the heatmap columns (bids and asks) and the big trades, refreshed several times a second; Laya reads the candles.

  python3 laya/tests/test_ib_live.py
"""
import datetime as dt
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
NY = ZoneInfo("America/New_York")
sys.path.insert(0, str(HERE))
from test_live_feed import build  # noqa: E402

RUNNER = HERE.parent / "laya_runner.py"
FAKE_CLAUDE = f"{sys.executable} {HERE / 'fake_claude.py'}"
PORT = 18933
fails = 0


def ok(cond, what):
    global fails
    print(("  ok   " if cond else "  FAIL ") + what, flush=True)
    fails += 0 if cond else 1


def get(path):
    with urllib.request.urlopen(f"http://localhost:{PORT}{path}", timeout=5) as r:
        return json.loads(r.read().decode())


def main() -> int:
    print("IB live path: ib_history + ib_live (stand-in for IB Gateway) + fabio-live + Laya (fake Claude)")
    dll = build()
    tmp = Path(tempfile.mkdtemp(prefix="fabio-ib-test-"))
    env = dict(os.environ, PYTHONPATH=str(HERE / "fake_ib"), PYTHONUNBUFFERED="1")

    hist = tmp / "ES.ib.bars.gz"
    t0 = dt.datetime.now(NY).replace(tzinfo=None)
    h = subprocess.run([sys.executable, str(HERE.parent / "ib_history.py"), "--days", "4", "--pace", "0", "--out", str(hist)],
                       capture_output=True, text=True, env=env, timeout=120)
    lines = gzip.open(hist, "rt").read().splitlines() if hist.exists() else []
    bars = [l for l in lines if l.startswith("B,")]
    ok(h.returncode == 0 and len(bars) > 500, f"IB 1-minute history -> five-minute bar file ({len(bars)} bars)")
    if h.returncode:
        print(h.stdout, h.stderr)
    # the feed below builds 1-minute candles, so the history must be 1-minute candles too (live, both are 5-minute): each
    # five-minute candle is stamped as the last minute it covers. It ends 25 minutes before the start: IB's replay fills the rest
    stamp = lambda l: dt.datetime.fromisoformat(l.split(",")[1])                                               # noqa: E731
    keep, bars = [], []
    for l in lines:
        if not l.startswith("B,"):
            keep.append(l.replace("minutes=5", "minutes=1"))
        elif stamp(l) + dt.timedelta(minutes=5) <= t0 - dt.timedelta(minutes=25):
            f = l.split(",", 2)
            keep.append(f"B,{(stamp(l) + dt.timedelta(minutes=4)).isoformat()},{f[2]}")
            bars.append(keep[-1])
    with gzip.open(hist, "wt") as fh:
        fh.write("\n".join(keep) + "\n")

    cmd = ["dotnet", dll, "--port", str(PORT), "--minutes", "1", "--rth", "00:00-23:59", "--tz", "America/New_York",
           "--instrument", "ES", "--cache-dir", str(tmp), "--history", str(hist), "--exit-when-feed-ends",
           "--source", "Interactive Brokers (tick-by-tick + 10-level book)",
           "--", sys.executable, str(HERE.parent / "ib_live.py"), "--product", "ES"]
    live = subprocess.Popen(cmd, stdout=open(tmp / "live.log", "w"), stderr=subprocess.STDOUT,
                            env=dict(env, FAKE_IB_RUN_SECONDS="80"), cwd=str(ROOT))
    runner = None
    seen = {"verify": "", "live": False, "rows": 0, "heat_b": 0, "heat_a": 0, "bigs": 0, "src": "", "polls": 0, "changes": 0,
            "heat_px": 0, "incr": False}
    candles, reviews, last_t = [], {}, None
    try:
        for _ in range(150):
            try:
                get("/health"); break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        runner = subprocess.Popen([sys.executable, "-u", str(RUNNER), "--bridge", f"http://localhost:{PORT}", "--claude", FAKE_CLAUDE,
                                   "--no-plan", "--max-seconds", "20"], stdout=open(tmp / "runner.log", "w"), stderr=subprocess.STDOUT,
                                  env=dict(env, FAKE_CLAUDE_DELAY="0.05"))
        after = 0
        while live.poll() is None:
            try:
                st = get("/state")
                seen["src"] = (st.get("feed") or {}).get("source", "") or seen["src"]
                d = get("/live")
                seen["polls"] += 1
                seen["live"] |= bool(d.get("live"))
                fc = d.get("forming") or d.get("candle") or {}
                seen["rows"] = max(seen["rows"], len(fc.get("rows") or d.get("rows") or []))
                if d.get("t") != last_t:
                    seen["changes"] += 1
                    last_t = d.get("t")
                heat = d.get("heat") or []
                for col in heat:
                    seen["heat_b"] = max(seen["heat_b"], len(col.get("b") or []))
                    seen["heat_a"] = max(seen["heat_a"], len(col.get("a") or []))
                    seen["heat_px"] += 1 if col.get("px") else 0
                if heat:
                    after = heat[-1]["t"]
                seen["bigs"] = max(seen["bigs"], len(d.get("big_trades") or []))
                got = get("/candles?limit=300").get("candles", [])
                if got:
                    candles = got
                for c in got:
                    if c.get("laya_review"):
                        reviews[c["seq"]] = c["laya_review"]
                if not seen.get("verified") and seen["live"] and seen["bigs"] >= 1 and seen["rows"] >= 3 and seen["heat_b"] >= 5 and len(got) >= 3:
                    seen["verified"] = True                     # every chart tool recomputed from what IB delivered
                    vr = subprocess.run([sys.executable, str(HERE.parent / "verify_chart.py"), "--bridge", f"http://localhost:{PORT}", "--no-report"],
                                        capture_output=True, text=True, timeout=60)
                    seen["verify"] = vr.stdout
                if after:
                    inc = get(f"/live?after={after - 3000}").get("heat") or []
                    seen["incr"] |= 0 < len(inc) < len(heat) and all(col["t"] > after - 3000 for col in inc)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.2)
    finally:
        if live.poll() is None:
            live.kill()
        if runner:
            runner.terminate()
            try:
                runner.wait(timeout=10)
            except subprocess.TimeoutExpired:
                runner.kill()

    text = (tmp / "live.log").read_text()
    if os.environ.get("LIVE_SHOW"):
        print(text)
    ok("warmed with" in text or "history" in text.lower(), "fabio-live loaded the IB history")
    ok("feed is LIVE" in text and seen["live"], "the IB feed switched from replay to real time")
    ok("Interactive Brokers" in seen["src"], f"the bridge names the source ({seen['src']!r})")
    clock = [l for l in text.splitlines() if "closed" in l and "(clock)" in l]
    delays = []
    for l in clock:
        try:
            delays.append(float(l.split(" closed ")[1].split(" s ")[0]))
        except (IndexError, ValueError):
            pass
    ok(delays and max(delays) < 1.0, f"live candles closed on the clock within 1 s ({', '.join(f'{x:.2f}' for x in delays)} s)")
    ok(seen["rows"] >= 3, f"/live: the forming candle's footprint ladder ({seen['rows']} price rows)")
    ok(seen["heat_b"] >= 5 and seen["heat_a"] >= 5 and seen["heat_px"] > 0,
       f"/live: heatmap columns with the resting bids and asks ({seen['heat_b']} bid / {seen['heat_a']} ask levels)")
    ok(seen["incr"], "/live?after= returns only the new heat columns")
    vlines = {}
    for l in (seen.get("verify") or "").splitlines():
        p = l.split()
        if l.startswith("  ") and len(p) > 2:
            vlines[p[1] + (" " + p[2] if p[1] in ("value", "VWAP", "data", "card", "prior", "delta", "swing") or p[1:3] == ["history", "source"] else "")] = p[0]
    print("\n".join("     " + l for l in (seen.get("verify") or "").splitlines()[1:]))
    for k in ("candles", "forming", "profile", "value area", "VWAP ±σ", "HVN", "heatmap", "bubbles"):
        ok(vlines.get(k) == "ok", f"accuracy check on the IB path: {k} recomputed and equal")
    for k in ("history", "prior session", "value ladder", "bias", "overnight", "location"):
        ok(vlines.get(k) == "ok", f"levels on the IB path, from fabio-live's own bar files: {k} recomputed and equal")
    ok(not any(v == "FAIL" for k, v in vlines.items() if k not in ("data source", "history source")), "accuracy check on the IB path: nothing else fails")
    ok(vlines.get("data source") == "FAIL", "the IB stand-in is flagged as test data, never as a live market")
    ok(vlines.get("history source") == "FAIL", "and its made-up history is flagged too: levels from it can never pass as real ones")
    ok(seen["bigs"] >= 1, f"/live: big trades for the heatmap ({seen['bigs']})")
    ok(seen["changes"] >= seen["polls"] * 0.6, f"/live changes on nearly every 200 ms poll ({seen['changes']}/{seen['polls']})")
    # live candles: built from IB's trades in this run (today's candles rebuilt from the delta-less IB history at the start
    # are marked from_history and carry the "no order flow" note, rightly)
    live_c = [c for c in candles if c.get("footprint") and c["bar"].get("volume", 0) > 0 and not c.get("from_history")]
    hist_c = [c for c in candles if c.get("from_history")]
    first_live = min((c["time"] for c in live_c), default="")
    # how many there must be: the history's candles of the trading date the test started in (it rolls at 18:00 New York,
    # so right after that there may rightly be none)
    tdate = lambda t: (t + dt.timedelta(hours=6)).date()                                                       # noqa: E731
    in_rth = [l for l in bars if stamp(l).time() < dt.time(23, 59)]                                            # session: --rth above
    due = sum(1 for l in in_rth if tdate(stamp(l)) >= tdate(t0))
    kept = min(due, 300 - len(live_c) - 1)                      # the bridge keeps the last 300 candles
    ctime = lambda c: dt.datetime.fromisoformat(c["time"][:19])                                                # noqa: E731
    today_c = [c for c in hist_c if tdate(ctime(c)) >= tdate(t0)]
    ok(first_live and kept <= len(today_c) <= due and all(c["time"] < first_live for c in hist_c),
       f"today's candles from before the start are on the tape, marked from_history, all before the live ones ({len(today_c)} of {due})")
    # the sessions before today are there too (at most three), as far as the 300 candles reach, without a hole
    before = sorted({tdate(stamp(l)) for l in in_rth if tdate(stamp(l)) < tdate(t0)})[-3:]
    old_c = [c for c in hist_c if tdate(ctime(c)) < tdate(t0)]
    want = [stamp(l) for l in in_rth if tdate(stamp(l)) in before]
    ok(not old_c or [ctime(c) for c in old_c] == want[len(want) - len(old_c):],
       f"the sessions before today give the chart its context, no candle missing between them ({len(old_c)} candles)")
    ok(len(old_c) + len(today_c) == len(hist_c) and (len(old_c) == len(want) or len(candles) >= 299), "every one of them, up to the bridge's 300 candles")
    ok(candles and len({c["time"] for c in candles}) == len(candles), f"candles, none twice ({len(candles)})")
    ok(live_c and any(c["bar"].get("delta") not in (0, None) for c in live_c[-3:]), "the live candles have footprint and delta")
    ok(any(any(w["size"] >= 900 for w in (c.get("liquidity") or {}).get("bid_walls", [])) for c in candles),
       "the resting 900-lot bid wall is in the candle's book walls")
    # delta vs average must be measured against the live candles only (the IB history has no delta): recompute it
    # from the recorded live candles (previous 20 bars, the stats window) and compare with the cards
    lb = [l.split("|")[0].split(",") for l in (tmp / "ES.live.bars").read_text().splitlines() if l.startswith("B,")]
    lt = [x[1] for x in lb]
    ld = [float(x[8]) for x in lb]
    worst, checked = 0.0, 0
    for c in live_c:
        v = c["bar"].get("delta_vs_avg")
        t = str(c.get("time", ""))[:19]
        if v is None or t not in lt:
            continue
        i = lt.index(t)
        prev = [abs(x) for x in ld[max(0, i - 20):i]]
        if len(prev) < 5 or not sum(prev):
            continue
        exp = ld[i] / (sum(prev) / len(prev))
        worst = max(worst, abs(v - exp) / max(1.0, abs(exp)))
        checked += 1
    ok(checked >= 5 and worst < 0.15, f"delta vs average is measured on live candles only, not diluted by the delta-less history "
                                      f"({checked} candles checked, worst difference {worst * 100:.0f} %)")
    ok(all("order_flow" not in c for c in live_c), "live candles are not marked as missing order flow")
    rtext = (tmp / "runner.log").read_text()
    sc = subprocess.run([sys.executable, str(HERE.parent / "scorecard.py"), "--product", "ES", "--dir", str(tmp)],
                        capture_output=True, text=True, timeout=60)
    ok(sc.returncode == 0 and "candles read" in sc.stdout and " 0 of " not in sc.stdout,
       "the scorecard grades Laya's reads from the journal and the live candles")
    hist = []
    for f in sorted((tmp / "history").glob("history-ES-*.jsonl")):
        hist += [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
    kinds = {}
    for e in hist:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    ok(kinds.get("candle", 0) >= 10 and kinds.get("laya_review", 0) >= 10,
       f"the QA history records every candle and every read of Laya ({kinds.get('candle', 0)} candles, {kinds.get('laya_review', 0)} reads)")
    ok(any(isinstance(e.get("pillars"), dict) and e.get("tools") for e in hist if e["kind"] == "laya_review"),
       "her reads carry her pillars and the tools they rest on")
    ok(all("tools" in e and "tools_missing" in e for e in hist if e["kind"] == "candle"), "each candle records the tools that had data")
    hr = subprocess.run([sys.executable, str(HERE.parent / "history_report.py"), "--product", "ES", "--dir", str(tmp / "history"),
                         "--out", str(tmp / "history-report.md")], capture_output=True, text=True, timeout=60)
    ok(hr.returncode == 0 and (tmp / "history-report.md").exists() and "Checks at a glance" in (tmp / "history-report.md").read_text(),
       "the history report is built from the recorded history")
    if hr.returncode:
        print(hr.stdout, hr.stderr)
    ok("after the close" in rtext and reviews, f"Laya read the candles as they closed ({len(reviews)} reviewed)")
    print("PASS" if fails == 0 else f"{fails} FAILED", f"(logs in {tmp})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
