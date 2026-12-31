#!/usr/bin/env python3
"""
Laya's runner and the QA report when the engine restarts and the same candles come back under other numbers, and the engine
itself when the contract rolls while it runs.

  python3 laya/tests/test_restart.py        (about 20 seconds; needs dotnet; no Claude usage, no network)

The engine numbers candles from the oldest bar it was started with. A restart with more or less history moves every number:
the runner must neither go silent (waiting for a number that never comes) nor read a candle twice, and a report over several
days must never match one day's read with another day's candle.
"""
import argparse
import contextlib
import datetime as dt
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import laya_runner as lr  # noqa: E402

fails = 0


def ok(cond, what):
    global fails
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    fails += 0 if cond else 1


class Bridge:
    """Just enough of the engine's bridge: candles by number, a run id, reviews."""

    def __init__(self, first, times, run="r1"):
        self.run, self.reviews = run, {}
        self.cards = [self.card(first + i, t) for i, t in enumerate(times)]

    @staticmethod
    def card(seq, t):
        return {"seq": seq, "time": f"2026-12-08T{t}:00.000", "session": "2026-12-08", "bar": {"open": 1, "high": 2, "low": 1, "close": 2, "volume": 10, "delta": 1}, "context": {}}

    def close(self, t):
        self.cards.append(self.card(self.cards[-1]["seq"] + 1, t))

    def call(self, method, path, body=None, timeout=0):
        name, _, q = path.partition("?")
        q = dict(x.split("=") for x in q.split("&") if x)
        if method == "POST":
            self.reviews[int(name.split("/")[2])] = body
            return {"ok": True}
        if name in ("/candles", "/candles/wait"):
            got = [c for c in self.cards if c["seq"] > int(q.get("after", -1))][-int(q.get("limit", 300)):]
            r = {"candles": got, "last_seq": self.cards[-1]["seq"] if self.cards else -1}
            return dict(r, run=self.run) if self.run else r
        if name == "/state":
            return {"last_bar_exchange_time": self.cards[-1]["time"], "bias": {}}
        return {"/plan": {"plan": None}, "/setups": {"setups": []}}[name]

    def read(self):
        """The times of the candles Laya has read, in order."""
        t = {c["seq"]: c["time"][11:16] for c in self.cards}
        return [t.get(s, f"?{s}") for s in sorted(self.reviews)]


def fake_laya(cmd, prompt, *a, **k):
    return {"reviews": [{"seq": s, "read": "ok", "phase": "waiting", "action": "wait"} for s in fake_laya.now]}


def turn(bridge, box, n=1):
    """n loops of the runner; the fake Laya answers for whatever is new."""
    a = argparse.Namespace(bridge="", model="", effort="", no_plan=True, max_batch=3, context=8, skill_command="", max_seconds=5, premarket_at="09:00", rth_start="09:30")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        for _ in range(n):
            fake_laya.now = [c["seq"] for c in bridge.cards if box["after"] is None or c["seq"] > box["after"]]
            if box["after"] is None:
                fake_laya.now = [bridge.cards[-1]["seq"]]
            lr.step(a, bridge, "", "", box)
    return out.getvalue()


def runner():
    lr.ask_laya = fake_laya
    T = ["09:30", "09:35", "09:40", "09:45"]

    def started(**k):
        b, box = Bridge(2400, T, **k), {"after": None, "reader": None}
        turn(b, box)
        return b, box

    b, box = started()
    ok(b.read() == ["09:45"], "she starts with the newest closed candle")
    b.close("09:50")
    turn(b, box)
    ok(b.read() == ["09:45", "09:50"], "and reads each new one")

    # restart with less history: every number is far lower
    b2 = Bridge(100, T + ["09:50"], run="r2")
    said = turn(b2, box)
    ok(b2.read() == [] and box["after"] == 104 and "carrying on after the candle of 09:50" in said, f"the engine restarts with lower numbers: she finds her place by time ({said.strip()[-70:]})")
    b2.close("09:55")
    turn(b2, box)
    ok(b2.read() == ["09:55"], "  the next candle is read (she does not wait for a number that never comes)")

    # restart with more history: every number is higher
    b3 = Bridge(5000, T + ["09:50", "09:55"], run="r3")
    turn(b3, box, 2)
    ok(b3.read() == [], "restarts with higher numbers: no candle is read twice")
    b3.close("10:00")
    turn(b3, box)
    ok(b3.read() == ["10:00"], "  the next one is read once")

    # candles that closed while the engine was down
    b4 = Bridge(700, T + ["09:50", "09:55", "10:00", "10:05", "10:10"], run="r4")
    turn(b4, box, 2)
    ok(b4.read() == ["10:05", "10:10"], "candles that closed meanwhile are read as soon as it is back")

    # an engine without run ids (ATAS, an older version): numbers that went back
    b, box = started(run=None)
    b2 = Bridge(3, T + ["09:50"], run=None)
    turn(b2, box, 2)
    ok(b2.read() == ["09:50"], "a bridge without run ids: noticed by its numbers going back")

    # nothing she read is on the chart any more (the next day)
    b, box = started()
    b2 = Bridge(10, ["09:30"], run="r9")
    b2.cards[0]["time"], b2.cards[0]["session"] = "2026-12-07T09:30:00.000", "2026-12-07"
    b2.cards.append(dict(Bridge.card(11, "09:30"), time="2026-12-09T09:30:00.000", session="2026-12-09"))
    box["read_time"] = "2026-12-01T09:45:00.000"
    turn(b2, box, 2)
    ok([c for c in b2.reviews] == [11], "none of her candles is there any more: she starts with the newest one, as on a first start")


def report():
    d = Path(tempfile.mkdtemp(prefix="laya-report-"))
    # two days with the same numbers; Laya read every candle on the first day and none on the second
    for day, reads in (("2026-12-07", True), ("2026-12-08", False)):
        ev = []
        for i in range(10):
            t = f"{day}T10:{i:02d}:00"
            ev.append({"t": t, "kind": "candle", "seq": 100 + i, "bar_time": t, "live": True, "tools": {}, "tools_missing": []})
            if reads:
                ev.append({"t": t, "kind": "laya_review", "seq": 100 + i, "bar_time": t, "action": "alert_long", "phase": "setup_long", "tools": ["delta"]})
        ev.append({"t": f"{day}T10:05:05", "kind": "signal_created", "id": f"{day}-1", "seq": 105, "bar_time": f"{day}T10:05:00", "side": "Long", "model": "m", "entry": 1, "stop": 0, "target": 2})
        (d / f"history-NQ-{day}.jsonl").write_text("\n".join(json.dumps(e) for e in ev) + "\n")
    r = subprocess.run([sys.executable, str(HERE.parent / "history_report.py"), "--product", "NQ", "--dir", str(d), "--out", str(d / "report.md")], capture_output=True, text=True)
    text = (d / "report.md").read_text() if (d / "report.md").exists() else r.stdout + r.stderr
    ok("| Laya read every candle | CHECK | 10/20 |" in text, "the report over two days: 10 of 20 candles read, not 20 (numbers repeat from day to day)")
    ok("alerted the same side 1" in text and "no read 1" in text, "  the engine's set-up of the second day is not matched with the first day's read")
    shutil.rmtree(d)


FEED = """
import json, os, sys, time
flag, t0 = sys.argv[1], float(sys.argv[2])          # t0: 18:00 exchange time, when the new trading day begins
def out(**k): print(json.dumps(k), flush=True)
out(e="info", msg="roll feed (test data, not a market)")
out(e="contracts", syms=["ESZ6", "ESH7"], front="ESZ6")
while not os.path.exists(flag): time.sleep(0.05)
def trade(t, px, sz, side, sym): out(e="trade", ts=int(t * 1e9), px=px, sz=sz, side=side, sym=sym)
for i in range(120):                                  # 17:50 to 18:00: the new contract already trades more
    t = t0 - 600 + i * 5
    trade(t, 6000 + 0.25 * (i % 5), 2, "AB"[i % 2], "ESZ6"); trade(t, 6052.25 + 0.25 * (i % 5), 9, "AB"[i % 2], "ESH7")
    if i == 61: trade(t + 1, 6000.5, 100, "B", "ESZ6")
for i in range(120): trade(t0 + 1 + i * 5, 6054 + 0.25 * (i % 4), 3, "AB"[i % 2], "ESH7")       # 18:00 to 18:10
out(e="live")
while True:
    trade(time.time(), 6055, 1, "B", "ESH7"); time.sleep(0.2)
"""


def wrong_history():
    """Another product's (or a test's) prices under the levels: said on the screen, not silently used."""
    from test_live_feed import build
    port, d = 18964, Path(tempfile.mkdtemp(prefix="laya-wrong-"))
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, second=0, microsecond=0)
    for name, px in (("far", 25000), ("near", 6090)):
        rows = [f"B,{now - dt.timedelta(minutes=90 - i):%Y-%m-%dT%H:%M:%S},ESZ6,6000.25,6000.5,6000,6000.25,60,10,0,0|6000|10:15,10:15,5:5" for i in range(30)]
        (d / f"{name}.bars").write_text("\n".join(["#FABIO-BARS 1", "#instrument=ES tick=0.25 minutes=1 tz=UTC source=test"] + rows) + "\n")
        (d / f"{name}.py").write_text(f"import json,time\nprint(json.dumps(dict(e='live')),flush=True)\nwhile True:\n print(json.dumps(dict(e='trade',ts=time.time_ns(),px={px},sz=1,side='B',sym='ESZ6')),flush=True); time.sleep(.2)\n")
        p = subprocess.Popen(["dotnet", build(), "--port", str(port), "--minutes", "1", "--tz", "UTC", "--instrument", "ES", "--history", str(d / f"{name}.bars"), "--cache-dir", str(d / name),
                              "--", sys.executable, str(d / f"{name}.py")], stdout=(d / f"{name}.log").open("w"), stderr=subprocess.STDOUT)
        note = None
        try:
            for _ in range(200):
                time.sleep(0.1)
                try:
                    f = json.loads(urllib.request.urlopen(f"http://localhost:{port}/state", timeout=5).read()).get("feed") or {}
                except OSError:
                    continue
                if f.get("trades"):
                    note = f.get("note", "")
                    break
        finally:
            p.kill()
            p.wait()
        if name == "far":
            ok(note is not None and "not the same market" in note and "6000.25" in note and "25000" in note, f"a history that ends at 6000 under a market at 25000: the screen says so ({(note or '')[:70]}...)")
        else:
            ok(note == "", "  a normal gap (1.5 %) raises nothing")
    shutil.rmtree(d, ignore_errors=True)


def roll_while_running():
    from test_live_feed import build
    port, d = 18963, Path(tempfile.mkdtemp(prefix="laya-roll-"))
    off = dt.datetime.now(dt.timezone.utc).hour - 19                       # a zone where it is 19:xx now: the trading day began at 18:00
    off += 24 if off < -14 else 0
    tz = f"Etc/GMT{'+' if off > 0 else '-'}{abs(off)}" if off else "Etc/GMT"
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=off)
    open_ = now.replace(hour=18, minute=0, second=0, microsecond=0)
    lines = ["#FABIO-BARS 1", f"#instrument=ES tick=0.25 minutes=1 tz={tz} source=test"]
    for i in range(50):                                                    # 17:00 to 17:50 on the old contract
        t, lo = open_ - dt.timedelta(minutes=60 - i), 6000 + 0.25 * (i % 7)
        lines.append(f"B,{t:%Y-%m-%dT%H:%M:%S},ESZ6,{lo + 0.25},{lo + 0.5},{lo},{lo + 0.25},60,10,0,0|{lo}|10:15,10:15,5:5")
    (d / "h.bars").write_text("\n".join(lines) + "\n")
    (d / "feed.py").write_text(FEED)
    t0 = (open_ + dt.timedelta(hours=off)).replace(tzinfo=dt.timezone.utc).timestamp()
    get = lambda path: json.loads(urllib.request.urlopen(f"http://localhost:{port}{path}", timeout=5).read())       # noqa: E731

    def until(cond, seconds):
        end = time.time() + seconds
        while time.time() < end:
            try:
                if cond():
                    return True
            except OSError:
                pass
            time.sleep(0.1)
        return False

    p = subprocess.Popen(["dotnet", build(), "--port", str(port), "--minutes", "1", "--rth", "00:00-23:59", "--tz", tz, "--instrument", "ES", "--history", str(d / "h.bars"),
                          "--cache-dir", str(d / "live"), "--", sys.executable, str(d / "feed.py"), str(d / "go"), str(t0)], stdout=(d / "log").open("w"), stderr=subprocess.STDOUT)
    try:
        ok(until(lambda: len(get("/candles?after=-1&limit=300")["candles"]) == 50, 30), "the engine starts on the old contract with yesterday's candles")
        a = get("/candles?after=-1&limit=300")
        (d / "go").write_text("")
        ok(until(lambda: get("/state")["feed"]["live"], 30) and "rolled ESZ6 -> ESH7" in get("/state")["feed"]["note"], "the new trading day begins and the new contract traded more: it rolls while running")
        time.sleep(0.5)
        b, lv = get("/candles?after=-1&limit=300"), get("/live?after=0&bafter=0")
        old, new = {c["time"]: c for c in a["candles"]}, {c["time"]: c for c in b["candles"]}
        gap = 52.25
        ok(b["run"] != a["run"] and lv["run"] == b["run"] and lv["contract"] == "ESH7", "  the dashboard and Laya's runner are told (a new run id)")
        ok(len(new) == len(b["candles"]) and all(t in new and new[t]["seq"] == c["seq"] for t, c in old.items()), "  every candle is still there, once, under its number")
        ok(all(abs(new[t]["bar"][k] - c["bar"][k] - gap) < 1e-9 for t, c in old.items() for k in ("open", "high", "low", "close")), f"  every price of yesterday's candles moved by the measured {gap} points")
        ok(all(abs(x[0] - y[0] - gap) < 1e-9 and x[1:] == y[1:] for t, c in old.items() for x, y in zip(new[t]["footprint_ladder"]["rows_high_to_low"], c["footprint_ladder"]["rows_high_to_low"])),
           "  and their footprints with them, the same contracts at each price")
        big = f"{open_ - dt.timedelta(minutes=5):%Y-%m-%dT%H:%M}"
        card = next((c for t, c in new.items() if t.startswith(big)), {})
        ok([b[1:4] for b in lv["big_trades"]] == [[6052.75, 100, "B"]] and [x[:3] for x in card.get("big_trades") or []] == [[6052.75, 100, "B"]], "  the big trade's bubble moved too")
        last = max(new)
        ok(last < f"{now:%Y-%m-%dT%H:%M}" and any(t.startswith(f"{open_:%Y-%m-%dT%H:%M}") for t in new), "  and the new day's candles follow on the new contract")
    finally:
        p.kill()
    if fails == 0:
        shutil.rmtree(d, ignore_errors=True)
    else:
        print("  log:", d / "log")


if __name__ == "__main__":
    print("Laya's runner when the engine restarts")
    runner()
    print("The QA report over several days")
    report()
    print("A contract roll while the engine runs")
    roll_while_running()
    print("A history of another market")
    wrong_history()
    print("ALL RESTART CHECKS PASSED" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)
