#!/usr/bin/env python3
"""
The level check (laya/verify_levels.py) against the real engine. Synthetic 5-minute history and live-cache bar files
(two contracts and a roll), fabio-live loads them, and every level it serves must match the independent recomputation,
at three moments:

  A  mid-session (10:55)   history rolled to the new contract, the live cache still on the old one; 3-month zones on
  B  pre-market (08:30)    the live cache rolled, the history still on the old contract; London is forming
  C  just after the close  the 16:00 candle ended the session; settings in lower case (the engine ignores case)

Then the check must catch a wrong level: each level the bridge serves in A is altered by one tick (or one word) and the
matching line must fail. About 30 s.

  python3 laya/tests/test_verify_levels.py
"""
import copy
import datetime as dt
import json
import random
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from test_live_feed import build  # noqa: E402
from verify_chart import find_nodes  # noqa: E402
from verify_levels import check_levels  # noqa: E402

PORT = 18951
HEADER = "#FABIO-BARS 1\n#instrument=ES tick=0.25 minutes=5 tz=America/New_York source=test synthetic=false\n"
ROLL = 50                     # ticks: the new contract trades 12.5 points above the old one
fails = 0


def ok(cond, what):
    global fails
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    if not cond:
        fails += 1


def weekdays(n, before):
    out, d = [], before
    while len(out) < n:
        d -= dt.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return sorted(out)


def candles(days, end, seed):
    """Overnight 18:00 (previous evening) -> 09:25, cash 09:30 -> 15:55, after hours 16:00 -> 16:55, until end.
    Prices in ticks on the new contract; each day drifts its own way so value moves higher, lower or overlaps."""
    rnd = random.Random(seed)
    px, out = 20000, []
    for d in days:
        trend = rnd.choice([-3, -2, 0, 2, 3])
        t = dt.datetime.combine(d - dt.timedelta(days=1), dt.time(18, 0))
        stop = dt.datetime.combine(d, dt.time(17, 0))
        while t < min(stop, end):
            cash = dt.time(9, 30) <= t.time() < dt.time(16, 0)
            scale = 40 if cash else 8
            lad = {}
            for k in range(px - rnd.randint(0, 5), px + rnd.randint(0, 5) + 1):
                b, a = rnd.randint(0, scale), rnd.randint(0, scale)
                if b or a:
                    lad[k] = (b, a)
            lad = lad or {px: (1, 1)}
            lo, hi = min(lad), max(lad)
            c = rnd.randint(lo, hi)
            out.append((t, min(max(px, lo), hi), hi, lo, c, lad))
            px = c + (trend if rnd.random() < 0.35 else 0)
            t += dt.timedelta(minutes=5)
    return out


def line(b, sym, adj=0, vol=1):
    t, o, h, l, c, lad = b
    lad = {k: (x * vol, y * vol) for k, (x, y) in lad.items()}
    P = lambda i: f"{(i + adj) / 4:.2f}"  # noqa: E731
    cells = ",".join(f"{lad[k][0]}:{lad[k][1]}" if k in lad else "" for k in range(min(lad), max(lad) + 1))
    v, d = sum(x + y for x, y in lad.values()), sum(y - x for x, y in lad.values())
    return f"B,{t:%Y-%m-%dT%H:%M:%S},{sym},{P(o)},{P(h)},{P(l)},{P(c)},{v},{d},0,0|{P(min(lad))}|{cells}"


def td(t):
    return (t + dt.timedelta(hours=6)).date()


def write(path, bars, sym_of, roll=None):
    """bars on one file; sym_of(bar) -> (symbol, price adjustment in ticks); roll: (trading date, old, new) R line."""
    rows, done = [HEADER.rstrip("\n")], roll is None
    for b in bars:
        if not done and td(b[0]) >= roll[0]:
            rows.append(f"R,{roll[0]:%Y-%m-%d},{roll[1]},{roll[2]},{ROLL / 4},test")
            done = True
        s, adj = sym_of(b)
        rows.append(line(b, s, adj, 2 if "live" in path.name else 1))
    if not done:
        rows.append(f"R,{roll[0]:%Y-%m-%d},{roll[1]},{roll[2]},{ROLL / 4},test")
    path.write_text("\n".join(rows) + "\n")


def get(path):
    with urllib.request.urlopen(f"http://localhost:{PORT}{path}", timeout=5) as r:
        return json.loads(r.read().decode())


def serve(dll, tmp, hist, settings=""):
    cmd = ["dotnet", dll, "--port", str(PORT), "--minutes", "5", "--instrument", "ES", "--cache-dir", str(tmp), "--history", str(hist)]
    if settings:
        cmd += ["--settings", settings]
    cmd += ["--", sys.executable, "-c", "import time; time.sleep(120)"]
    proc = subprocess.Popen(cmd, stdout=open(tmp / "live.log", "w"), stderr=subprocess.STDOUT, cwd=str(ROOT))
    state = {}
    for _ in range(300):
        try:
            state = get("/state")
            if (state.get("feed") or {}).get("history_bars"):
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.1)
    return proc, state


def run_check(state):
    out = []
    check_levels(state, lambda s, t, d: out.append((s, t, d)), find_nodes)
    return out


def scenario(dll, name, days, end, layout, settings="", expect=()):
    tmp = Path(tempfile.mkdtemp(prefix=f"fabio-levels-{name}-"))
    bars = candles(days, end, seed=11)
    roll_day = days[-4]
    hist, cache = tmp / "ES.hist.bars", tmp / "ES.live.bars"
    last2 = [b for b in bars if td(b[0]) >= days[-2]]
    if layout == "history-rolled":            # history ESH7 -> ESM7; live cache (last 2 days) still on ESH7
        write(hist, bars, lambda b: ("ESH7", -ROLL) if td(b[0]) < roll_day else ("ESM7", 0), (roll_day, "ESH7", "ESM7"))
        write(cache, last2, lambda b: ("ESH7", -ROLL))
    elif layout == "cache-rolled":            # history all on ESH7; the live cache rolled to ESM7 on its second day
        write(hist, bars, lambda b: ("ESH7", -ROLL))
        write(cache, last2, lambda b: ("ESH7", -ROLL) if td(b[0]) < days[-1] else ("ESM7", 0), (days[-1], "ESH7", "ESM7"))
    else:                                     # history only
        write(hist, bars, lambda b: ("ESM7", 0))
    proc, state = serve(dll, tmp, hist, settings)
    try:
        res = run_check(state) if state else []
    finally:
        proc.terminate()
        proc.wait(10)
    log = (tmp / "live.log").read_text()
    print(f"\n{name}: last candle {state.get('last_bar_exchange_time')}, cash session {state.get('in_cash_session')}, "
          f"{(state.get('feed') or {}).get('history_bars')} candles; fabio-live: "
          + "; ".join(l.split("] ", 1)[-1] for l in log.splitlines() if "moved" in l or "note:" in l)[:300])
    for s, t, d in res:
        print(f"      {s:<5} {t:<14} {d[:150]}")
    ok(bool(res) and not any(s == "FAIL" for s, _, _ in res), f"{name}: every level matches the recomputation")
    tools = {t for s, t, _ in res if s == "ok"}
    ok(set(expect) <= tools, f"{name}: checked {', '.join(sorted(expect))}" + ("" if set(expect) <= tools else f" (missing {sorted(set(expect) - tools)})"))
    return state, res


def mutations(state):
    """Each served level altered once: the line for that level must fail."""
    mm = state.get("market_map") or {}

    def bump(path, key, by=0.25):
        def f(s):
            o = s
            for p in path:
                o = o[p]
            o[key] = round(float(o[key]) + by, 2)
        return f

    def setv(path, key, v):
        def f(s):
            o = s
            for p in path:
                o = o[p]
            o[key] = v
        return f
    cases = [
        ("history", lambda s: s["feed"].__setitem__("history_bars", s["feed"]["history_bars"] + 1)),
        ("prior session", bump(["prior_session"], "vah")),
        ("prior session", bump(["prior_session"], "low", -0.25)),
        ("value ladder", bump(["market_map", "value_history", -1], "poc")),
        ("value ladder", setv(["market_map", "value_history", -1], "value_vs_previous", "sideways")),
        ("composition", bump(["composition_3_month"], "val")),
        ("bias", setv(["bias"], "narrative_5_sessions", "Bullish" if state["bias"]["narrative_5_sessions"] != "Bullish" else "Bearish")),
        ("bias", setv(["bias"], "final", "Bullish" if state["bias"]["final"] != "Bullish" else "Bearish")),
        ("overnight", bump(["market_map", "overnight"], "poc")),
        ("overnight", bump(["market_map", "london"], "high")),
        ("location", setv([], "location_vs_prior_value", "AcceptedAbove" if state["location_vs_prior_value"] != "AcceptedAbove" else "Inside")),
        ("zones", lambda s: next(z for z in s["zones"] if z["kind"] == "Val").__setitem__("trade_side", "Short")),
        ("zones", lambda s: next(z for z in s["zones"] if z["kind"] in ("CompVah", "CompVal")).__setitem__("price", 1.0)),
    ]
    if mm.get("delta_levels_today"):
        cases.append(("delta levels", bump(["market_map", "delta_levels_today", 0], "price")))
    if mm.get("swing_delta_level"):
        cases.append(("swing level", bump(["market_map", "swing_delta_level"], "price")))
    if mm.get("volume_nodes_prior_session"):
        cases.append(("prior nodes", bump(["market_map", "volume_nodes_prior_session", 0], "price", 1.0)))
    caught = []
    for tool, f in cases:
        s = copy.deepcopy(state)
        f(s)
        res = run_check(s)
        failed = {t for st, t, _ in res if st == "FAIL"}
        caught.append(tool in failed)
        if tool not in failed:
            print(f"      not caught: {tool} ({sorted(failed)})")
    ok(all(caught), f"a level off by one tick or one word is caught: {sum(caught)} of {len(cases)} alterations "
       f"({', '.join(sorted({t for t, _ in cases}))})")


def main() -> int:
    print("Level check vs the engine (fabio-live on synthetic history + live cache)")
    dll = build()
    days = weekdays(12, dt.date.today())
    last = days[-1]
    a, _ = scenario(dll, "A mid-session", days, dt.datetime.combine(last, dt.time(11, 0)), "history-rolled", "UseCompositionZones=true",
                    ["history", "prior session", "value ladder", "composition", "bias", "overnight", "location", "delta levels",
                     "swing level", "prior nodes", "zones"])
    scenario(dll, "B pre-market", days, dt.datetime.combine(last, dt.time(8, 35)), "cache-rolled", "",
             ["history", "prior session", "value ladder", "composition", "bias", "overnight", "location", "delta levels", "prior nodes"])
    scenario(dll, "C after the close", days, dt.datetime.combine(last, dt.time(16, 10)), "history-only", "valueareapct=0.68;narrativesessions=4",
             ["history", "prior session", "value ladder", "composition", "bias", "overnight", "location", "delta levels", "prior nodes"])
    if a:
        print("\nAlterations of A's levels:")
        mutations(a)
    print("\nALL PASSED" if not fails else f"\n{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
