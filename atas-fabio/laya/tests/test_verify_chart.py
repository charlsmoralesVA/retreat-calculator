#!/usr/bin/env python3
"""Tests of laya/verify_chart.py: python3 laya/tests/test_verify_chart.py
1. its own recomputations (value area, imbalances) on hand-made data
2. it catches wrong data: a candle whose volume, delta or ladder disagree, a crossed book, a bubble outside its candle,
   S&P gamma levels on an NQ bridge, a test feed presented as live
3. on the practice bridge (fabio-bridge-demo, engine on synthetic sessions) every recomputation matches the engine
4. on fabio-live with the fake feed: the live profile, value area, VWAP, heatmap and bubbles match, and the source is
   flagged as a test feed (not a market)
Needs dotnet (builds the demo and fabio-live if missing). No Claude usage."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
import verify_chart as V  # noqa: E402

fails = 0


def ok(cond, what):
    global fails
    print(("  ok   " if cond else "  FAIL ") + what, flush=True)
    if not cond:
        fails += 1


def states(fn, *args):
    V.results.clear()
    fn(*args)
    return [r[0] for r in V.results], list(V.results)


def get(port, path):
    with urllib.request.urlopen(f"http://localhost:{port}{path}", timeout=5) as r:
        return json.loads(r.read().decode())


def wait(port, secs=60):
    for _ in range(secs * 4):
        try:
            get(port, "/health"); return True
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    return False


def main() -> int:
    print("Chart accuracy check (verify_chart.py)")
    # 1. recomputations
    va = V.value_area({100.0: 10, 100.25: 50, 100.5: 20, 100.75: 5, 101.0: 15}, 0.25)
    # POC 100.25 (50); the two rows above (25) beat the one below (10): 75 of 100 >= 70% -> VAL 100.25, VAH 100.75
    ok(va == {"poc": 100.25, "val": 100.25, "vah": 100.75}, f"value area: POC, then two rows at a time on the heavier side {va}")
    bi, si, sbi, ssi = V.imbalances([[101.0, 0, 9, 9], [100.75, 2, 30, 28], [100.5, 5, 40, 35], [100.25, 10, 31, 21], [100.0, 1, 1, 0]], 0.25)
    ok(bi == [100.25, 100.5, 100.75, 101.0] and sbi == [[100.25, 101.0]], f"imbalances: 3:1 diagonal and a stacked run {bi} {sbi}")
    ok(101.0 in bi, "imbalances: the high can be a buy imbalance (against the bid one tick lower)")
    # 100.75 is inside the candle but untraded (0): 101.0 buys 4 >= 3 x max(0, 1); 100.5 sells 5 >= 3 x max(0, 1).
    # The high (9 sold) is never a sell imbalance and the low (2 bought) never a buy one: nothing trades beyond them.
    bi2, si2, _, _ = V.imbalances([[101.0, 9, 4, -5], [100.5, 5, 7, 2], [100.25, 1, 12, 11], [100.0, 8, 2, -6]], 0.25)
    ok(bi2 == [100.5, 101.0] and si2 == [100.5], f"imbalances: the high is never a sell one, the low never a buy one; an untraded price inside counts as 0 {bi2} {si2}")
    # two humps (100 and 105) with a thin price between them: HVN at each hump, LVN in the gap
    prof = {round(95 + i * 0.25, 2): (200 if abs(95 + i * 0.25 - 100) <= 1 or abs(95 + i * 0.25 - 105) <= 1 else
                                      5 if abs(95 + i * 0.25 - 102.5) <= 0.75 else 40) for i in range(41)}
    nodes = V.find_nodes(prof, 0.25)
    kinds = {k for _, k, _ in nodes}
    hvn = [px for px, k, _ in nodes if k == "HVN"]
    lvn = [px for px, k, _ in nodes if k == "LVN"]
    ok(kinds == {"HVN", "LVN"} and any(99 <= x <= 101 for x in hvn) and any(104 <= x <= 106 for x in hvn)
       and any(101.5 <= x <= 103.5 for x in lvn), f"HVN / LVN: a node on each hump and in the thin gap {nodes and [(p, k) for p, k, _ in nodes]}")
    ok(V.find_nodes({100.0: 10, 100.25: 10}, 0.25) == [], "HVN / LVN: too few prices, no nodes")

    # 2. it catches wrong data
    card = {"seq": 1, "time": "2026-03-09T09:35:00.000", "session": "2026-03-09",
            "bar": {"open": 100.25, "high": 100.75, "low": 100.0, "close": 100.5, "volume": 100, "delta": 20},
            "context": {}, "footprint_ladder": {"rows_high_to_low": [[100.75, 10, 20, 10], [100.5, 10, 20, 10], [100.25, 10, 10, 0], [100.0, 10, 10, 0]],
                                                  "ticks_per_row": 1, "buy_imbalances": [], "sell_imbalances": [], "stacked_buy_imbalances": [], "stacked_sell_imbalances": []}}
    st, _ = states(V.check_candles, [card], 0.25)
    ok(st[0] == "ok", "a consistent candle passes")
    for what, mut in [("volume", lambda c: c["bar"].update(volume=120)), ("delta", lambda c: c["bar"].update(delta=-5)),
                      ("high above the ladder", lambda c: c["bar"].update(high=101.0)),
                      ("row delta", lambda c: c["footprint_ladder"]["rows_high_to_low"][0].__setitem__(3, 99))]:
        bad = copy.deepcopy(card); mut(bad)
        st, r = states(V.check_candles, [bad], 0.25)
        ok(st[0] == "FAIL", f"catches a wrong {what}: {r[0][2][:90]}")
    st, _ = states(V.check_heat, {"heat": [{"t": 1, "px": 100, "b": [[100.25, 5]], "a": [[100.0, 5]]}]})
    ok(st == ["FAIL"], "catches a crossed book in the heatmap")
    base = V.ex_ms("2026-03-09T09:35:00")
    live = {"t": base + 120000, "candle_minutes": 5, "forming": {"time": "2026-03-09T09:35:00.000", "closes_in_s": 180, "low": 100, "high": 100.75},
            "big_trades": [[base + 60000, 105.0, 80, "B"], [base + 61000, 100.5, 80, "A"]]}
    st, _ = states(V.check_bubbles, live, [])
    ok(st == ["FAIL"], "catches a big trade outside the candle it printed in")
    st, _ = states(V.check_source, {"instrument": "NQ", "feed": {"source": "Interactive Brokers", "live": True},
                                    "options_levels": {"source": "FlashAlpha SPX x 3.6", "session": "2026-03-09", "levels": [{"name": "Call wall", "price": 21000}]}},
                   {"source": "Interactive Brokers", "live": True}, "NQ")
    ok("FAIL" in st, "catches S&P options levels on an NQ bridge")
    st, _ = states(V.check_source, {"instrument": "NQ", "feed": {"source": "Interactive Brokers", "live": True, "info": "fake feed (test data, not a market)"}}, None, "NQ")
    ok(st[0] == "FAIL", "catches a test feed presented as live")

    # gamma feed: the options index follows the traded future
    import gamma_feed as G
    G.futures_root = lambda bridge: "NQ"
    ok(G.pick_symbol("auto", "") == "NDX", "gamma feed: NQ -> NDX options by default")
    try:
        G.pick_symbol("SPX", ""); ok(False, "gamma feed: refuses SPX levels for NQ")
    except RuntimeError as e:
        ok("wrong index" in str(e), f"gamma feed: refuses SPX levels for NQ ({e})")
    G.futures_root = lambda bridge: "ES"
    ok(G.pick_symbol("auto", "") == "SPX" and G.pick_symbol("SPY", "") == "SPY", "gamma feed: ES -> SPX (SPY allowed)")
    # gamma feed: index and futures prices are paired in time, and a stale index price is refused
    conv, src = G.to_es({"Call wall": 21500.0}, 21000.0, 21189.0, "NDX")
    ok(conv["Call wall"] == round(21500 * 21189 / 21000 * 4) / 4 and "x 1.0090" in src, f"gamma feed: NDX -> NQ with the futures premium ({conv}, {src})")
    for es_, why in ((21420.0, "+2.0 % up since FlashAlpha's price: inside carry"), ):
        ok(G.to_es({"Call wall": 21500.0}, 21000.0, es_, "NDX")[0]["Call wall"] > 21500, f"gamma feed: {why}")
    try:
        G.to_es({"Call wall": 21500.0}, 21000.0, 21800.0, "NDX"); ok(False, "gamma feed: a 3.8 % premium (stale index price) is refused")
    except RuntimeError as e:
        ok("stale" in str(e), f"gamma feed: a 3.8 % premium (stale index price) is refused ({str(e)[:70]})")
    try:
        G.to_es({"Call wall": 21500.0}, 21000.0, 20800.0, "NDX"); ok(False, "gamma feed: a -1 % discount is refused")
    except RuntimeError as e:
        ok("stale" in str(e), "gamma feed: a -1 % discount (futures below the index) is refused")
    ok(G.to_es({"Call wall": 520.0}, 512.0, 21189.0, "QQQ")[0]["Call wall"] == round(520 * 21189 / 512 * 4) / 4, "gamma feed: QQQ (an ETF) converts without the index bound")
    _, _, ts = G.extract({"data": {"as_of": "2026-12-10T15:04:05Z", "underlying_price": 21000, "call_wall": 21500}})
    ok(ts is not None and ts.hour == 15 and ts.minute == 4, f"gamma feed: FlashAlpha's time stamp is read ({ts})")
    ok(G.parse_time(1765379045) is not None and G.parse_time("2026-12-19") is None, "gamma feed: unix time read, a bare date (expiry) ignored")
    import datetime as _dt
    G.es_price = lambda bridge: 21189.0
    G.es_price_at = lambda bridge, t: 21100.0
    ok(G.pair_futures("", _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=60))[0] == 21189.0, "gamma feed: a fresh index price pairs with the live futures price")
    ok(G.pair_futures("", _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(minutes=40))[0] == 21100.0, "gamma feed: an older one pairs with the futures candle of its time")
    G.es_price_at = lambda bridge, t: None
    try:
        G.pair_futures("", _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(minutes=40)); ok(False, "gamma feed: unpaired old price refused")
    except RuntimeError as e:
        ok("cannot pair" in str(e), "gamma feed: an old index price with no futures candle of its time is refused")

    # 3. practice bridge: the engine's numbers against the recomputation
    subprocess.run(["dotnet", "build", str(ROOT / "tools" / "BridgeDemo"), "-v", "q", "--nologo"], check=True, capture_output=True)
    demo = subprocess.Popen(["dotnet", str(ROOT / "tools/BridgeDemo/bin/Debug/net8.0/fabio-bridge-demo.dll"), "--port", "18811", "--speed", "600",
                             "--review-timeout", "1", "--hold"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(ROOT))
    try:
        ok(wait(18811), "practice bridge up")
        time.sleep(25)
        r = subprocess.run([sys.executable, str(HERE.parent / "verify_chart.py"), "--bridge", "http://localhost:18811", "--no-report"], capture_output=True, text=True)
        lines = {}
        for l in r.stdout.splitlines():
            p = l.split()
            if l.startswith("  ") and len(p) > 2:
                lines[p[1] + (" " + p[2] if p[1] in ("value", "VWAP") else "")] = p[0]
        print("\n".join("     " + l for l in r.stdout.splitlines()[1:]))
        for k in ("candles", "imbalances", "VWAP (closed)", "value (closed)", "CVD", "IB", "absorption"):
            ok(lines.get(k) == "ok", f"practice: {k} recomputed and equal")
        ok(lines.get("data") == "FAIL", "practice: not reported as live market data")
    finally:
        demo.terminate()

    # 4. fabio-live on the fake feed
    dll = ROOT / "out" / "live" / "fabio-live.dll"
    subprocess.run(["dotnet", "build", str(ROOT / "tools/LiveFeed/LiveFeed.csproj"), "-c", "Release", "-o", str(dll.parent), "--nologo", "-v", "q"],
                   check=True, capture_output=True)
    cache = tempfile.mkdtemp(prefix="verify-chart-")
    live = subprocess.Popen(["dotnet", str(dll), "--port", "18812", "--minutes", "1", "--rth", "00:00-23:59", "--tz", "UTC", "--instrument", "ES",
                             "--cache-dir", cache, "--", sys.executable, str(HERE / "fake_databento_feed.py")],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(ROOT))
    try:
        ok(wait(18812), "fabio-live up")
        lines = {}
        for _ in range(20):
            time.sleep(2)
            r = subprocess.run([sys.executable, str(HERE.parent / "verify_chart.py"), "--bridge", "http://localhost:18812", "--no-report"], capture_output=True, text=True)
            lines = {}
            for l in r.stdout.splitlines():
                p = l.split()
                if l.startswith("  ") and len(p) > 2:
                    lines[p[1] + (" " + p[2] if p[1] in ("value", "VWAP") else "")] = p[0]
            if lines.get("heatmap") == "ok" and lines.get("bubbles") == "ok" and lines.get("forming") == "ok":
                break
        print("\n".join("     " + l for l in r.stdout.splitlines()[1:]))
        for k in ("candles", "forming", "profile", "value area", "VWAP ±σ", "HVN", "heatmap", "bubbles"):
            ok(lines.get(k) == "ok", f"live: {k} recomputed and equal")
        ok(lines.get("data") == "FAIL", "live: the fake feed is flagged as test data, not a market")
        ok(not any(v == "FAIL" for k, v in lines.items() if k != "data"), "live: nothing else fails")
    finally:
        live.terminate()
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
