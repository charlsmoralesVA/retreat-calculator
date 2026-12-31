#!/usr/bin/env python3
"""
laya/ib_live.py against a stand-in for IB (laya/tests/fake_ib: a small simulated market in real time that keeps IB's
tick-by-tick limits: one request per contract every 15 s, 5 streams at once).
Checks the aggressor classifier (including a quote that moves in the same instant as the trade), the order in which
the streams are asked for (trades first, bid/offer 16 s later, never two requests on a contract within 15 s), the
book's best bid/offer classifying trades until the bid/offer stream arrives, a refused stream asked for again (with
ib_async 3's stream errors and with older versions), the replay after a restart (ordered, no duplicates), the order
book, and the failure modes (Gateway down, data not subscribed, no depth). About 50 s (the runs are in parallel).
  python3 laya/tests/test_ib_feeder.py
"""
import json
import math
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
TMP = Path(tempfile.mkdtemp(prefix="ib-feeder-"))
fails = 0


def ok(c, what):
    global fails
    print(("  ok   " if c else "  FAIL ") + what, flush=True)
    fails += 0 if c else 1


def start_feed(name, extra_env=None, args=(), seconds="6"):
    env = dict(os.environ, PYTHONPATH=str(HERE / "fake_ib"), FAKE_IB_RUN_SECONDS=seconds, FAKE_IB_LOG=str(TMP / f"{name}.log"),
               **(extra_env or {}))
    out = open(TMP / f"{name}.out", "w")
    return subprocess.Popen(FEED + list(args), stdout=out, stderr=subprocess.STDOUT, text=True, env=env)


def leaves_with_its_engine(cmd, env) -> bool:
    """Starts a feed from a stand-in engine, kills that engine (kill -9): is the feed gone within 3 s? Its output goes nowhere,
    so nothing but the missing engine can stop it."""
    engine = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time\nN = subprocess.DEVNULL\n"
                               "print(subprocess.Popen(sys.argv[1:], stdout=N, stderr=N).pid, flush=True)\ntime.sleep(120)"] + cmd,
                              stdout=subprocess.PIPE, text=True, env=env)
    pid = int(engine.stdout.readline())

    def running():
        s = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(s) and not s.startswith("Z")
    time.sleep(2.5)
    was = running()
    engine.kill()
    engine.wait()
    end = time.time() + 3
    while running() and time.time() < end:
        time.sleep(0.1)
    gone = not running()
    if not gone:
        os.kill(pid, 9)
    return was and gone


def finish(name, p):
    p.wait(timeout=120)
    lines = (TMP / f"{name}.out").read_text().splitlines()
    ev = []
    for l in lines:
        try:
            ev.append(json.loads(l))
        except ValueError:
            ev.append({"e": "text", "msg": l})
    log = [json.loads(l) for l in (TMP / f"{name}.log").read_text().splitlines()] if (TMP / f"{name}.log").exists() else []
    return p.returncode, ev, log


def keeps_rule(log):
    """No two tick-by-tick requests on one contract within 15 s, and IB never had to refuse one for it."""
    by = {}
    for r in log:
        if r["ev"] == "request":
            by.setdefault(r["sym"], []).append(r["t"])
    gaps = [b - a for ts in by.values() for a, b in zip(ts, ts[1:])]
    return all(g >= 15.0 for g in gaps) and not any(r["ev"] == "refused" and r["code"] == 10189 for r in log), gaps


def accuracy(live, truth):
    pairs = list(zip(live, truth[-len(live):])) if live and len(truth) >= len(live) else []
    known = [(e, tr) for e, tr in pairs if e["side"] in "AB"]
    right = sum(1 for e, tr in known if e["side"] == tr[3] and e["px"] == tr[1])
    return (right / len(known) if known else 0.0), len(known), len(pairs)


def unit_checks():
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
    # time stamps: IB's second + the arrival's sub-second; one batch = one stamp, separate batches never share one
    sec, st = 1_765_000_000, ib_live.stamp_ns
    ok(st(sec, sec + 0.25, 7) == sec * 10**9 + 250_000_000, "stamp: IB's second + the arrival's sub-second (to the microsecond)")
    ok(st(sec, sec + 0.25, 7) == st(sec, sec + 0.25, 7), "stamp: the prints of one batch share it")
    late = [st(sec, sec + x, b) for b, x in ((1, 1.2), (2, 1.4), (3, 1.9))]
    ok(len(set(late)) == 3 and late == sorted(late) and all(sec * 10**9 <= v < (sec + 1) * 10**9 for v in late),
       "stamp: batches arriving over a second late stay apart, in order, inside IB's second")
    early = [st(sec, sec - x, b) for b, x in ((4, 0.3), (5, 0.2))]
    ok(len(set(early)) == 2 and early == sorted(early) and all(sec * 10**9 <= v < sec * 10**9 + 10**6 for v in early),
       "stamp: with this clock behind IB's, batches stay apart at the start of IB's second")
    ok([ib_live.num(x) for x in (5.25, "3", -1, 0, None, float("nan"), float("inf"), "x")] == [5.25, 3.0] + [None] * 6,
       "IB's empty values (-1, 0, None, NaN) never become a price or size")

    # the stream schedule, on a made-up clock
    S = ib_live.Streams
    s = S(["Z", "H"], 0.0)
    ok(s.due(0.0) == [("Z", "AllLast", False), ("H", "AllLast", False)] and s.due(0.0) == [],
       "streams: the trades of both contracts first (different instruments)")
    ok(s.due(15.9) == [] and s.due(16.0) == [("Z", "BidAsk", False), ("H", "BidAsk", False)],
       "streams: the bid/offer 16 s later, never within IB's 15 s per contract")
    for _ in range(30):
        s.delivered("Z", "AllLast"); s.delivered("Z", "BidAsk"); s.delivered("H", "BidAsk")
    ok(s.live("Z", "AllLast") and s.live("Z", "BidAsk") and not s.live("H", "AllLast"), "streams: live once they deliver")
    s.refused("Z", "BidAsk", 16.2, 10190)
    ok(not s.live("Z", "BidAsk") and s.due(31.0) == [] and s.due(32.2) == [("Z", "BidAsk", True)],
       "streams: a refused stream is cancelled and asked again 16 s later")
    ok(s.due(59.9) == [] and s.due(60.0) == [("H", "AllLast", True)],
       "streams: one silent 60 s after its request while its contract's bid/offer delivers is asked again")
    t, n = 100.0, 0
    for _ in range(10):
        s.refused("Z", "BidAsk", t, 10190)
        while not s.due(t):
            t += 1.0
            if t > 5000:
                break
        n += 1
        if s.st[("Z", "BidAsk")]["tries"] >= ib_live.MAX_TRIES:
            break
    s.refused("Z", "BidAsk", t, 10190)
    ok(s.given_up() == [("Z", "BidAsk")] and all(not s.due(t + k * 100) for k in range(10)),
       f"streams: gives up after {ib_live.MAX_TRIES} requests and says so (retries 16, 32, 64 .. 256 s apart)")
    s2 = S(["Z"], 0.0); s2.due(0.0); s2.due(16.0)
    s2.delivered("Z", "AllLast")
    s2.refused_contract("Z", 16.1)
    ok(s2.live("Z", "AllLast") and s2.st[("Z", "BidAsk")]["bad"], "streams: an error naming only the contract retries what has not delivered")

    # the stand-in refuses what IB refuses (so the end-to-end runs below would catch a feed that breaks the rule)
    sys.path.insert(0, str(HERE / "fake_ib"))
    import ib_async as fake  # noqa: E402
    f = fake.IB()
    errs = []
    f.errorEvent += lambda rid, code, msg, c=None: errs.append(code)
    f.reqTickByTickData(fake.CONTRACTS[0], "AllLast")
    f.reqTickByTickData(fake.CONTRACTS[0], "BidAsk")
    ok(errs == [10189] and ("ESZ6" if fake.CONTRACTS[0].localSymbol == "ESZ6" else fake.CONTRACTS[0].localSymbol, "BidAsk") not in f.streaming,
       "stand-in: a second tick-by-tick request on a contract within 15 s is refused (10189), as IB documents")
    return fake


def main() -> int:
    print("IB feeder (stand-in for IB Gateway, keeping IB's tick-by-tick limits)")
    fake = unit_checks()
    front = fake.CONTRACTS[0].localSymbol
    syms = {c.localSymbol for c in fake.CONTRACTS}

    # all the runs at once (each is real time)
    truth = TMP / "truth.jsonl"
    start = int((time.time() - 300) * 1e9)
    runs = {
        "main": start_feed("main", {"FAKE_IB_TRUTH": str(truth)}, ["--start", str(start)], "30"),
        "retry": start_feed("retry", {"FAKE_IB_REFUSE": "BidAsk"}, (), "42"),
        "retry_old": start_feed("retry_old", {"FAKE_IB_REFUSE": "BidAsk", "FAKE_IB_OLD_API": "1"}, (), "42"),
        "down": start_feed("down", {"FAKE_IB_DOWN": "1"}),
        "notsub": start_feed("notsub", {"FAKE_IB_NOT_SUBSCRIBED": "1"}),
        "nol2": start_feed("nol2", {"FAKE_IB_NO_L2": "1"}, (), "3"),
    }
    chk_env = dict(os.environ, PYTHONPATH=str(HERE / "fake_ib"), FAKE_IB_RUN_SECONDS="60")
    t0 = time.time()
    chk = subprocess.Popen(FEED + ["--check"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=chk_env)

    ok(leaves_with_its_engine(FEED + ["--no-book"], dict(chk_env, FAKE_IB_RUN_SECONDS="90")),
       "the engine is killed: its feed leaves too, so IB does not refuse the next one (client id still in use)")

    code, ev, log = finish("main", runs["main"])
    kinds = [e["e"] for e in ev]
    trades = [e for e in ev if e["e"] == "trade"]
    live_at = kinds.index("live") if "live" in kinds else -1
    replayed = [e for e in ev[:live_at] if e["e"] == "trade"]
    live = [e for e in ev[live_at:] if e["e"] == "trade"]
    cons = next((e for e in ev if e["e"] == "contracts"), {})
    ok(cons.get("syms") == [c.localSymbol for c in fake.CONTRACTS] and cons.get("front") == front and set(cons.get("expiry", {})) == syms,
       f"the contracts IB offers and the front month by the roll rule are sent first ({cons.get('syms')}, front {cons.get('front')})")
    ok(len(replayed) > 500 and all(e["side"] == "N" for e in replayed), f"the last 5 minutes are replayed first ({len(replayed)} trades, tick rule)")
    ok(all(replayed[i]["ts"] <= replayed[i + 1]["ts"] for i in range(len(replayed) - 1)), "replayed trades come oldest first")
    ok(replayed and live and replayed[-1]["ts"] < live[0]["ts"] + 1e9, "the replay ends where the live stream begins")
    ok(all(e["ts"] >= start for e in replayed), "nothing older than the requested start")
    fib = fake.IB()
    fib.sleep = lambda s=0: True
    s0, cut = time.time() - 1800, float(int(time.time() - 1))
    got = ib_live.replay(fib, fake.CONTRACTS[:1], s0, cut, 100)
    want = [(t.time.timestamp(), t.price, t.size) for t in fib.hist[front] if s0 <= t.time.timestamp() < cut]
    ok([g[:3] for g in got] == want and len(want) > 4000, f"replay pages (1000 trades each) join exactly: {len(got)} trades, no gap, no duplicate")
    ok(live and {e["sym"] for e in trades} <= syms, f"trades carry the contract ({' / '.join(sorted(syms))}) for the front-month choice")
    good, gaps = keeps_rule(log)
    reqs = [(r["sym"], r["kind"]) for r in log if r["ev"] == "request"]
    ok(good and not any(r["ev"] == "refused" for r in log) and sorted(reqs) == sorted((s, k) for s in syms for k in ("AllLast", "BidAsk")),
       f"4 streams, each asked for once; requests on one contract {min(gaps):.1f} s apart (IB: at least 15 s); IB refused none")
    first_q = next((i for i, e in enumerate(ev) if e["e"] == "info" and e["msg"] == f"IB {front}: bid/offer streaming"), len(ev))
    t = [json.loads(l) for l in truth.read_text().splitlines()]
    acc, known, n = accuracy(live, t)
    pre = [e for e in ev[live_at:first_q] if e["e"] == "trade"]
    post = [e for e in ev[first_q:] if e["e"] == "trade"]
    acc_pre, k_pre, _ = accuracy(pre, t[:len(t) - len(post)]) if pre else (0, 0, 0)
    acc_post, k_post, _ = accuracy(post, t)
    ok(len(pre) > 50 and k_pre >= 0.9 * len(pre) and acc_pre >= 0.97,
       f"before the bid/offer stream (first 16 s), the book's best bid/offer classifies: {acc_pre:.1%} correct, {k_pre} of {len(pre)}")
    ok(len(post) > 50 and k_post >= 0.9 * len(post) and acc_post >= 0.97,
       f"with the bid/offer stream: {acc_post:.1%} correct, {k_post} of {len(post)}")
    ok(known >= 0.9 * len(live) and acc >= 0.97, f"all live trades: {acc:.1%} correct, {known} of {len(live)} classified")
    books = [e for e in ev if e["e"] == "book"]
    ok(books and len(books[-1]["b"]) == 10 and len(books[-1]["a"]) == 10, "the 10-level book is sent each side")
    ok(any(any(s >= 900 for _, s in b["b"]) for b in books), "a resting 900-lot bid wall is in the book")
    bg = [books[i + 1]["ts"] - books[i]["ts"] for i in range(len(books) - 1)]
    ok(bg and sorted(bg)[len(bg) // 2] < 0.2e9, "the book is refreshed about every 100 ms")
    ok(code == 1 and any(e["e"] == "error" and "lost" in e["msg"] for e in ev), "a dropped connection exits 1 (fabio-live restarts the feed)")

    for name, label in (("retry", "ib_async 3: the error names the stream"), ("retry_old", "older ib_async: the error names the contract")):
        code, ev, log = finish(name, runs[name])
        good, gaps = keeps_rule(log)
        refused = [r for r in log if r["ev"] == "refused" and r["kind"] == "BidAsk"]
        again = next((i for i, e in enumerate(ev) if e["e"] == "info" and e["msg"].startswith(f"asking IB again for {front} bid/offer")), None)
        streaming = next((i for i, e in enumerate(ev) if e["e"] == "info" and e["msg"] == f"IB {front}: bid/offer streaming"), None)
        cancelled = any(r["ev"] == "cancel" and r["sym"] == front and r["kind"] == "BidAsk" for r in log)
        q_reqs = [r["t"] for r in log if r["ev"] == "request" and r["sym"] == front and r["kind"] == "BidAsk"]
        tr = [e for e in ev if e["e"] == "trade"]
        ok(len(refused) >= 1 and cancelled and again is not None and streaming is not None and again < streaming
           and len(q_reqs) == 2 and q_reqs[1] - q_reqs[0] >= 15.0 and good and not any(r["ev"] == "dedup" for r in log),
           f"refused bid/offer ({label}): cancelled, asked again {q_reqs[1] - q_reqs[0] if len(q_reqs) == 2 else 0:.0f} s later, then streams; "
           "IB's 15 s rule kept")
        ok(len(tr) > 200 and sum(1 for e in tr if e["side"] in "AB") >= 0.9 * len(tr),
           f"  meanwhile the trades keep coming and are classified from the book ({len(tr)} trades)")

    code, ev, _ = finish("down", runs["down"])
    ok(code == 1 and any("IB Gateway" in e.get("msg", "") for e in ev), "Gateway not running: a plain message, exit 1 (retried)")
    code, ev, _ = finish("notsub", runs["notsub"])
    ok(code == 3 and any("CME Real-Time" in e.get("msg", "") for e in ev), "market data not subscribed: says which subscription, exit 3")
    code, ev, _ = finish("nol2", runs["nol2"])
    ok(any(e["e"] == "error" and "depth" in e["msg"] for e in ev) and any(e["e"] == "trade" for e in ev),
       "no depth permission: trades continue, the missing book is reported")
    out, _ = chk.communicate(timeout=120)
    ok(chk.returncode == 0 and "IB live data works" in out and "book updates" in out and f"the front month for" in out and front in out,
       f"--check names the contracts and the front month, and reports trades, quotes and book ({time.time() - t0:.0f} s)")
    if chk.returncode:
        print(out)
    print("PASS" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
