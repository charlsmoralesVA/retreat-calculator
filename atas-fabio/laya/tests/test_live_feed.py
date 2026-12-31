#!/usr/bin/env python3
"""
The live path end to end, without Databento or Claude: fabio-live + a fake Databento feed + laya_runner.py with the
fake Claude. Uses 1-minute candles so it finishes in about 1-2 minutes.

Checks: the replayed trades become candles; once live, the candle closes on the clock within 1 s of its end; every
candle carries the footprint, delta, big trades and the order book walls; a late trade does not create a second
candle; the forming candle is published; Laya reads every live candle; the cache and resume work after a restart.

  python3 laya/tests/test_live_feed.py          (needs the .NET SDK; builds tools/LiveFeed)
"""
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
FEED = [sys.executable, str(HERE / "fake_databento_feed.py")]
RUNNER = HERE.parent / "laya_runner.py"
FAKE_CLAUDE = f"{sys.executable} {HERE / 'fake_claude.py'}"
PORT = 18931
fails = 0


def ok(cond, what):
    global fails
    print(("  ok   " if cond else "  FAIL ") + what, flush=True)
    if not cond:
        fails += 1


def get(path):
    with urllib.request.urlopen(f"http://localhost:{PORT}{path}", timeout=5) as r:
        return json.loads(r.read().decode())


def fake_flashalpha():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            good = self.headers.get("X-Api-Key") == "test-key" and self.path.startswith("/v1/exposure/levels/SPX")
            body = json.dumps({"symbol": "SPX", "underlying_price": 6000.0,
                               "levels": {"call_wall": 6100, "put_wall": 5900, "gamma_flip": 5980, "max_pain": 6000}}).encode()
            self.send_response(200 if good else 401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body if good else b"{}")

    srv = ThreadingHTTPServer(("localhost", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def build() -> str:
    out = ROOT / "out" / "live"
    r = subprocess.run(["dotnet", "build", str(ROOT / "tools" / "LiveFeed" / "LiveFeed.csproj"), "-c", "Release", "-o", str(out),
                        "--nologo", "-v", "q"], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-2000:])
        sys.exit(1)
    return str(out / "fabio-live.dll")


def live_args(dll, cache):
    return ["dotnet", dll, "--port", str(PORT), "--minutes", "1", "--rth", "00:00-23:59", "--tz", "UTC",
            "--instrument", "ES", "--cache-dir", cache, "--exit-when-feed-ends", "--"] + FEED


def iso(s):
    s = s.rstrip("Z")
    if "." in s:
        head, frac = s.split(".", 1)
        s = head + "." + (frac + "000000")[:6]
    return time.mktime(time.strptime(s.split(".")[0], "%Y-%m-%dT%H:%M:%S")) - time.timezone + (float("0." + s.split(".")[1]) if "." in s else 0)


def gamma_waits() -> None:
    """The gamma feed's clock: FlashAlpha's requests are counted per day, so none is spent before the feed is live."""
    import argparse
    import datetime as dt
    sys.path.insert(0, str(HERE.parent))
    import gamma_feed as g
    asked, price = [], {"now": None}
    g.es_price, g.once = lambda bridge: price["now"], lambda a, key, post: asked.append(1)
    a, st = argparse.Namespace(minutes=30, max_per_day=20, bridge=""), {"day": None, "count": 0, "last": 0.0, "early": 0}
    day = dt.datetime(2026, 12, 30, 10, 0)
    for _ in range(50):
        g.tick(a, "k", st, day)
    waited = not asked and st["count"] == 0
    price["now"] = 6000.0
    g.tick(a, "k", st, day)
    g.tick(a, "k", st, day)
    first = len(asked) == 1
    st["last"] -= 1801
    g.tick(a, "k", st, day)
    g.tick(a, "k", st, dt.datetime(2026, 12, 30, 17, 0))
    ok(waited and first and len(asked) == 2, "gamma: no request before the feed is live, then at once, then every 30 minutes in the session only")

    def no_index_price(a, key, post):
        asked.append(1)
        raise RuntimeError("cannot convert index levels to futures prices yet")
    g.once, clock, real, said = no_index_price, [1e9], g.time.time, sys.stdout
    g.time.time, asked[:], st["day"] = (lambda: clock[0]), [], None
    sys.stdout = open(os.devnull, "w")
    try:
        for _ in range(int(7.5 * 180)):            # 08:30 to 16:00, a look every 20 s, FlashAlpha never sends its index price
            g.tick(a, "k", st, dt.datetime(2026, 12, 31, 8, 30) + dt.timedelta(seconds=clock[0] - 1e9))
            clock[0] += 20
    finally:
        sys.stdout, g.time.time = said, real
    ok(len(asked) <= 18, f"gamma: a day without an index price costs {len(asked)} requests, not the whole daily limit")


def main() -> int:
    print("Live feed: fabio-live + fake Databento + Laya (fake Claude)")
    gamma_waits()
    dll = build()
    cache = tempfile.mkdtemp(prefix="fabio-live-test-")
    args_file = Path(cache) / "feed_args.jsonl"
    env = dict(os.environ, FAKE_FEED_ARGS=str(args_file), PYTHONUNBUFFERED="1")
    log = open(Path(cache) / "live.log", "w")
    live = subprocess.Popen(live_args(dll, cache), stdout=log, stderr=subprocess.STDOUT, env=env, cwd=str(ROOT))
    runner = None
    forming_seen, live_seen = False, False
    try:
        for _ in range(100):
            try:
                get("/health"); break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        rlog = open(Path(cache) / "runner.log", "w")
        runner = subprocess.Popen([sys.executable, "-u", str(RUNNER), "--bridge", f"http://localhost:{PORT}", "--claude", FAKE_CLAUDE,
                                   "--no-plan", "--max-seconds", "20"], stdout=rlog, stderr=subprocess.STDOUT,
                                  env=dict(env, FAKE_CLAUDE_DELAY="0.05", FAKE_CLAUDE_LOG=str(Path(cache) / "claude.jsonl")))
        reviews = {}
        last_candles = []
        gamma_ok = False
        gamma_tried = False
        while live.poll() is None:
            try:
                st = get("/state")
                if not gamma_tried and st.get("last_price") and (st.get("feed") or {}).get("live"):
                    gamma_tried = True
                    srv = fake_flashalpha()
                    g = subprocess.run([sys.executable, str(HERE.parent / "gamma_feed.py"), "--once", "--bridge", f"http://localhost:{PORT}"],
                                       capture_output=True, text=True, timeout=30,
                                       env=dict(os.environ, FLASHALPHA_API_KEY="test-key", FLASHALPHA_BASE=f"http://localhost:{srv.server_port}"))
                    srv.shutdown()
                    st2 = get("/state")
                    lv = (st2.get("options_levels") or {}).get("levels") or []
                    names = {l.get("name") for l in lv}
                    cw = next((l["price"] for l in lv if l.get("name") == "Call wall"), 0)
                    # the futures price the feed converted with is in its source line ("futures 5998 / SPX 6000")
                    import re
                    m = re.search(r"futures ([\d.]+) / SPX ([\d.]+)", str((st2.get("options_levels") or {}).get("source") or ""))
                    exp = round(6100 * float(m.group(1)) / float(m.group(2)) * 4) / 4 if m else None
                    gamma_ok = {"Call wall", "Put wall"} <= names and exp is not None and abs(cw - exp) < 0.01
                    if not gamma_ok:
                        print(g.stdout, g.stderr, lv)
                f = st.get("feed", {})
                live_seen |= bool(f.get("live"))
                forming_seen |= bool(f.get("live") and f.get("forming_candle"))
                got = get("/candles?limit=50").get("candles", [])
                if got:
                    last_candles = got
                for c in got:
                    if c.get("laya_review"):
                        reviews[c["seq"]] = c["laya_review"]
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        candles = []
        ok(gamma_ok, "FlashAlpha gamma levels (fake server) reach the bridge, converted from SPX to ES")
        # the bridge is gone with fabio-live; read the result from the run's own log and the last poll
    finally:
        pass
    text = (Path(cache) / "live.log").read_text()
    if os.environ.get("LIVE_SHOW"):
        print(text)
    ok("feed is LIVE" in text, "the feed switched from replay to real time")
    ok(live_seen, "the bridge state shows the feed as live")
    ok(forming_seen, "the forming candle is published while it builds (state.feed.forming_candle)")
    clock = [l for l in text.splitlines() if "closed" in l and "(clock)" in l]
    ok(len(clock) >= 1, f"a live candle closed on the clock ({len(clock)})")
    delays = []
    for l in clock:
        try:
            delays.append(float(l.split(" closed ")[1].split(" s ")[0]))
        except (IndexError, ValueError):
            pass
    ok(delays and max(delays) < 1.0, f"it closed within 1 s of its end ({', '.join(f'{d:.2f}' for d in delays)} s)")
    if runner:
        runner.terminate()
        try:
            runner.wait(timeout=10)
        except subprocess.TimeoutExpired:
            runner.kill()

    # restart with the same cache, keep the bridge up, check the candles and Laya's reads of them
    live2 = subprocess.Popen(live_args(dll, cache)[:-len(FEED) - 2] + ["--"] + FEED, stdout=open(Path(cache) / "live2.log", "w"),
                             stderr=subprocess.STDOUT, env=env, cwd=str(ROOT))
    try:
        for _ in range(100):
            try:
                get("/health"); break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        time.sleep(3)
        text2 = (Path(cache) / "live2.log").read_text()
        ok("engine warmed with" in text2, "a restart loads the candles the first run cached")
        args = [json.loads(x) for x in args_file.read_text().splitlines()]
        ok(len(args) >= 2 and "--start" in args[-1], "the restarted feed resumes from the last cached candle (--start)")
        candles = last_candles
        times = [c["time"] for c in candles]
        ok(len(times) == len(set(times)), "no candle appears twice (late trades go into the next candle)")
        ok(len(candles) >= 2, f"the replayed trades became candles ({len(candles)})")
        full = [c for c in candles if c.get("footprint") and c["bar"].get("volume", 0) > 0]
        ok(len(full) == len(candles) and candles, "every candle has its footprint (bid x ask per price)")
        ok(any(c["bar"].get("delta") not in (0, None) for c in candles), "delta is computed from the aggressor side")
        ok(any((c["bar"].get("big_buys") or 0) > 0 for c in candles), "big trades are counted")
        liq = [c["liquidity"] for c in candles if c.get("liquidity")]
        ok(liq and all(l.get("bid_walls") or l.get("ask_walls") for l in liq), f"live candles carry the order book walls ({len(liq)})")
        ok(any(any(w["size"] >= 900 for w in l.get("bid_walls", [])) for l in liq), "the resting 900-lot bid wall is seen")
    finally:
        live2.terminate()
        try:
            live2.wait(timeout=10)
        except subprocess.TimeoutExpired:
            live2.kill()

    # Laya read the live candles of the first run (the runner logs each read)
    rtext = (Path(cache) / "runner.log").read_text()
    if os.environ.get("LIVE_SHOW"):
        print(rtext)
    ok("read " in rtext and "after the close" in rtext, "Laya read the candles as they closed")
    ok(len(reviews) >= 1, f"her reads reached the bridge ({len(reviews)} candles reviewed)")
    print("PASS" if fails == 0 else f"{fails} FAILED", f"(logs in {cache})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
