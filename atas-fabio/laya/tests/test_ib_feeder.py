#!/usr/bin/env python3
"""
laya/ib_live.py against a stand-in for IB (laya/tests/fake_ib: a small simulated market in real time).
Checks the aggressor classifier (including a quote that moves in the same instant as the trade), the replay after a
restart (ordered, no duplicates), the order book, and the failure modes (Gateway down, data not subscribed, no depth).
  python3 laya/tests/test_ib_feeder.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import ib_live  # noqa: E402

FEED = [sys.executable, str(HERE.parent / "ib_live.py")]
fails = 0


def ok(c, what):
    global fails
    print(("  ok   " if c else "  FAIL ") + what, flush=True)
    fails += 0 if c else 1


def run_feed(extra_env=None, args=(), seconds="6"):
    env = dict(os.environ, PYTHONPATH=str(HERE / "fake_ib"), FAKE_IB_RUN_SECONDS=seconds, **(extra_env or {}))
    p = subprocess.run(FEED + list(args), capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, [json.loads(l) for l in p.stdout.splitlines() if l.strip()], p.stderr


def main() -> int:
    print("IB feeder (stand-in for IB Gateway)")
    c = ib_live.SideClassifier()
    c.quote("x", 100.0, 100.25, 10.0)
    ok(c.side("x", 100.25, 11.0) == "B" and c.side("x", 100.0, 11.0) == "A", "trade at the offer = buyer, at the bid = seller")
    c.quote("x", 100.25, 100.5, 20.0)          # a buyer just took 100.25 and the quote moved up before the trade arrived
    ok(c.side("x", 100.25, 20.0) == "B", "a trade that took the offer is still a buy when the new quote arrives with it")
    ok(c.side("x", 100.25, 20.05) == "A", "the next trade at the new bid is a sell")
    c.quote("x", 100.0, 100.25, 30.0)          # a seller took 100.25 (the bid) and the quote moved down
    ok(c.side("x", 100.25, 30.0) == "A", "a trade that hit the bid is still a sell when the new quote arrives with it")
    ok(c.side("x", 100.25, 40.0) == "B", "long after the change, the current quote decides")
    c.quote("y", 100.0, 100.75, 1.0)
    ok(c.side("y", 100.5, 1.1) == "N", "inside a wide spread: unknown (fabio-live applies the tick rule)")
    ok(ib_live.SideClassifier().side("z", 1.0, 0) == "N", "no quote yet: unknown")

    truth = Path(tempfile.mkdtemp()) / "truth.jsonl"
    start = int((time.time() - 300) * 1e9)
    code, ev, err = run_feed({"FAKE_IB_TRUTH": str(truth)}, ["--start", str(start)], "8")
    kinds = [e["e"] for e in ev]
    trades = [e for e in ev if e["e"] == "trade"]
    live_at = kinds.index("live") if "live" in kinds else -1
    replayed = [e for e in ev[:live_at] if e["e"] == "trade"]
    live = [e for e in ev[live_at:] if e["e"] == "trade"]
    ok(len(replayed) > 500 and all(e["side"] == "N" for e in replayed), f"the last 5 minutes are replayed first ({len(replayed)} trades, tick rule)")
    ok(all(replayed[i]["ts"] <= replayed[i + 1]["ts"] for i in range(len(replayed) - 1)), "replayed trades come oldest first")
    ok(replayed and live and replayed[-1]["ts"] < live[0]["ts"] + 1e9, "the replay ends where the live stream begins")
    ok(all(e["ts"] >= start for e in replayed), "nothing older than the requested start")
    # paging: the replay function against the stand-in's own trade history, exactly
    sys.path.insert(0, str(HERE / "fake_ib"))
    import ib_async as fake  # noqa: E402
    fib = fake.IB()
    fib.sleep = lambda s=0: True
    s0, cut = time.time() - 1800, float(int(time.time() - 1))
    got = ib_live.replay(fib, fake.CONTRACTS[:1], s0, cut, 100)
    want = [(t.time.timestamp(), t.price, t.size) for t in fib.hist["ESZ6"] if s0 <= t.time.timestamp() < cut]
    ok([g[:3] for g in got] == want and len(want) > 4000, f"replay pages (1000 trades each) join exactly: {len(got)} trades, no gap, no duplicate")
    ok(live and {e["sym"] for e in trades} <= {"ESZ6", "ESH7"}, "trades carry the contract (ESZ6 / ESH7) for the front-month choice")
    t = [json.loads(l) for l in truth.read_text().splitlines()]
    pairs = list(zip(live, t[-len(live):])) if len(t) >= len(live) else []
    known = [(e, tr) for e, tr in pairs if e["side"] in "AB"]
    right = sum(1 for e, tr in known if e["side"] == tr[3] and e["px"] == tr[1])
    acc = right / len(known) if known else 0
    ok(len(known) >= 0.9 * len(live) and acc >= 0.97, f"live trades classified buyer/seller: {acc:.1%} correct, {len(known)} of {len(live)} classified")
    books = [e for e in ev if e["e"] == "book"]
    ok(books and len(books[-1]["b"]) == 10 and len(books[-1]["a"]) == 10, "the 10-level book is sent each side")
    ok(any(any(s >= 900 for _, s in b["b"]) for b in books), "a resting 900-lot bid wall is in the book")
    gaps = [books[i + 1]["ts"] - books[i]["ts"] for i in range(len(books) - 1)]
    ok(gaps and sorted(gaps)[len(gaps) // 2] < 0.2e9, "the book is refreshed about every 100 ms")
    ok(code == 1 and any(e["e"] == "error" and "lost" in e["msg"] for e in ev), "a dropped connection exits 1 (fabio-live restarts the feed)")

    code, ev, _ = run_feed({"FAKE_IB_DOWN": "1"})
    ok(code == 1 and any("IB Gateway" in e.get("msg", "") for e in ev), "Gateway not running: a plain message, exit 1 (retried)")
    code, ev, _ = run_feed({"FAKE_IB_NOT_SUBSCRIBED": "1"})
    ok(code == 3 and any("CME Real-Time" in e.get("msg", "") for e in ev), "market data not subscribed: says which subscription, exit 3")
    code, ev, _ = run_feed({"FAKE_IB_NO_L2": "1"}, seconds="3")
    ok(any(e["e"] == "error" and "depth" in e["msg"] for e in ev) and any(e["e"] == "trade" for e in ev),
       "no depth permission: trades continue, the missing book is reported")
    env = dict(os.environ, PYTHONPATH=str(HERE / "fake_ib"), FAKE_IB_RUN_SECONDS="60")
    t0 = time.time()
    chk = subprocess.run(FEED + ["--check"], capture_output=True, text=True, env=env, timeout=60)
    ok(chk.returncode == 0 and "IB live data works" in chk.stdout and "book updates" in chk.stdout, f"--check reports trades, quotes and book ({time.time() - t0:.0f} s)")
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
