#!/usr/bin/env python3
"""
Fast reads end to end: laya_runner.py + its warm session against a small fake bridge and the fake Claude.

  python3 laya/tests/test_fast_reads.py

Checks: the warm session starts and is used; the set-up decision and the verdict are posted while Laya is still
writing, before the full read; later candles send only the changed state; a fresh session takes over after
--session-candles; a session that dies falls back to a fresh call for that candle; an old Claude Code without the
session options still gets every candle read.
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parent / "laya_runner.py"
FAKE = f"{sys.executable} {HERE / 'fake_claude.py'}"
FAILS = []


def ok(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


class FakeBridge:
    def __init__(self):
        self.lock = threading.Condition()
        self.cards, self.reviews, self.decisions, self.setups = [], {}, [], []
        self.events = []                 # (time, kind, detail) in the order the runner posted them
        self.state = {"bias": {"bias": "Bullish"}, "zones": [], "updated_utc": "", "market_map": {"vwap": {"vwap": 100.0}}}

    def close_candle(self, seq, signal=False, setup_id=None):
        with self.lock:
            now = time.time()
            self.state["updated_utc"] = f"t{seq}"
            self.state["last_bar_exchange_time"] = "2026-03-09T10:%02d:00.000" % (seq % 60)
            if setup_id:
                self.setups.append({"id": setup_id, "status": "pending", "setup": {"side": "Long", "tag": "VAL fade", "entry": 100,
                                                                                   "stop": 98, "target": 104, "rr": 2.0, "checklist_text": "x"}})
            self.cards.append({"seq": seq, "time": "2026-03-09T10:00:00.000", "session": "2026-03-09", "engine_signal": signal,
                               "published_utc": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + ".%03dZ" % int((now % 1) * 1000),
                               "_t": now, "context": {"nearest_zone": "VAL", "distance_to_zone_ticks": 2 if signal else 40},
                               "bar": {"open": 100, "close": 101}})
            self.lock.notify_all()

    def public(self, c):
        d = {k: v for k, v in c.items() if k != "_t"}
        r = self.reviews.get(c["seq"])
        if r:
            d["laya_review"] = r
        return d


def make_handler(b: FakeBridge):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass                      # the runner was stopped mid long-poll

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            after = int(q.get("after", -1))
            if u.path == "/candles":
                with b.lock:
                    lst = [c for c in b.cards if c["seq"] > after][-int(q.get("limit", 20)):]
                    return self._json({"candles": [b.public(c) for c in lst], "last_seq": b.cards[-1]["seq"] if b.cards else -1})
            if u.path == "/candles/wait":
                until = time.time() + float(q.get("timeout", 20))
                with b.lock:
                    while True:
                        lst = [c for c in b.cards if c["seq"] > after]
                        if lst or time.time() >= until:
                            return self._json({"candles": [b.public(c) for c in lst], "timed_out": not lst})
                        b.lock.wait(min(0.5, max(0.01, until - time.time())))
            if u.path == "/state":
                with b.lock:
                    return self._json(dict(b.state))
            if u.path == "/plan":
                return self._json({"plan": None})
            if u.path == "/setups":
                with b.lock:
                    return self._json({"setups": [s for s in b.setups if s["status"] == "pending"]})
            return self._json({"error": "not found"}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            parts = self.path.strip("/").split("/")
            now = time.time()
            with b.lock:
                if parts[0] == "candles" and parts[-1] == "review":
                    seq = int(parts[1])
                    card = next(c for c in b.cards if c["seq"] == seq)
                    prev = b.reviews.get(seq)
                    if body.get("provisional") and prev and not prev.get("provisional"):
                        return self._json({"ok": True})
                    body["latency_s"] = round(now - card["_t"], 3)
                    b.reviews[seq] = body
                    b.events.append((now, "provisional" if body.get("provisional") else "review", seq))
                    return self._json({"ok": True})
                if parts[0] == "setups" and parts[-1] == "decision":
                    sid = urllib.parse.unquote(parts[1])
                    for s in b.setups:
                        if s["id"] == sid:
                            s["status"] = "approved" if body.get("approve") else "rejected"
                    b.decisions.append((sid, body))
                    b.events.append((now, "decision", sid))
                    return self._json({"ok": True})
            return self._json({"ok": True})
    return H


def start(port, extra_env=None, args=()):
    b = FakeBridge()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(b))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log = HERE / f".fast_reads_{port}.log"
    flog = HERE / f".fake_claude_{port}.jsonl"
    for p in (log, flog):
        if p.exists():
            p.unlink()
    env = dict(os.environ, FAKE_CLAUDE_LOG=str(flog), PYTHONUNBUFFERED="1", **(extra_env or {}))
    b.close_candle(0)
    proc = subprocess.Popen([sys.executable, "-u", str(RUNNER), "--bridge", f"http://127.0.0.1:{port}", "--claude", FAKE,
                             "--no-plan", "--max-seconds", "20", *args], stdout=open(log, "w"), stderr=subprocess.STDOUT, env=env)
    return b, srv, proc, log, flog


def wait_for(fn, seconds=20.0):
    until = time.time() + seconds
    while time.time() < until:
        if fn():
            return True
        time.sleep(0.05)
    return False


def calls(flog):
    return [json.loads(x) for x in flog.read_text().splitlines()] if flog.exists() else []


def stop(srv, proc, log, flog):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    srv.shutdown()
    text = log.read_text()
    if os.environ.get("FAST_READS_SHOW"):
        print(text)
    for p in (log, flog):
        if p.exists():
            p.unlink()
    return text


def main():
    print("Fast reads: warm session, early verdict, fallback")
    # ---------------------------------------------------------------- warm session, early verdict, rotation
    b, srv, proc, log, flog = start(18911, {"FAKE_CLAUDE_DELAY": "0.03"}, ("--session-candles", "4"))
    ok(wait_for(lambda: 0 in b.reviews), "the latest candle at start is read")
    ok(wait_for(lambda: "warm session is ready" in log.read_text()), "the warm session starts in the background")
    ok("chapters: PLAYBOOK.md" in log.read_text(), "the log says which chapters Laya loaded")
    warm_up = [c for c in calls(flog) if c["mode"] == "warm-up"]
    ok(warm_up and warm_up[0]["has_instructions"], "the warm-up message carries Laya's instructions")
    ok(warm_up and "--effort" in warm_up[0]["argv"] and "low" in warm_up[0]["argv"], "candle reads run at low effort by default")
    ok(warm_up and "sonnet" in warm_up[0]["argv"], "candle reads use Sonnet by default")
    ok(warm_up and "--strict-mcp-config" in warm_up[0]["argv"], "no MCP servers are started for Laya's reads")

    b.close_candle(1, signal=True, setup_id="S1")
    ok(wait_for(lambda: 1 in b.reviews and not b.reviews[1].get("provisional")), "a candle with a set-up is read")
    kinds = [k for _, k, x in b.events if x in (1, "S1")]
    ok(kinds[:3] == ["decision", "provisional", "review"], f"the decision and the verdict go out before the full read ({kinds})")
    ok(b.decisions and b.decisions[0][0] == "S1" and b.decisions[0][1]["approve"] is True, "the set-up decision reaches the bridge")
    ok(len([d for d in b.decisions if d[0] == "S1"]) == 1, "the decision is posted once, not again with the full read")
    lat = b.reviews[1]["latency_s"]
    ok(lat < 3.0, f"the full read lands {lat:.2f} s after the close (fake Claude; real Sonnet about 3.5-5 s)")
    first_warm = [c for c in calls(flog) if c["mode"] == "warm"]
    ok(first_warm and first_warm[0]["full"], "the first candle in a session carries the full state")

    b.close_candle(2)
    ok(wait_for(lambda: 2 in b.reviews and not b.reviews[2].get("provisional")), "the next candle is read")
    warm = [c for c in calls(flog) if c["mode"] == "warm"]
    ok(len(warm) >= 2 and warm[1]["changes"] and not warm[1]["full"], "later candles send only what changed")
    ok(len(warm) >= 2 and warm[1]["chars"] < warm[0]["chars"], f"so their messages are shorter ({warm[1]['chars'] if len(warm) > 1 else '?'} vs {warm[0]['chars'] if warm else '?'} chars)")
    ok(b.reviews[2]["action"] == "wait" and b.reviews[2]["read"].startswith("In the middle"), "the read is stored as Laya wrote it")

    for seq in range(3, 8):
        b.close_candle(seq)
        wait_for(lambda: seq in b.reviews and not b.reviews[seq].get("provisional"))
    ok(all(s in b.reviews for s in range(3, 8)), "every candle is read")
    text = stop(srv, proc, log, flog)
    ok("a fresh warm session takes over" in text, "a fresh warm session takes over after --session-candles")
    ok("fresh call" not in text.split("warm session is ready", 1)[1].split("a fresh warm session takes over")[0]
       if "a fresh warm session takes over" in text else False, "no candle waits for the switch")

    # ---------------------------------------------------------------- a session that dies
    b, srv, proc, log, flog = start(18912, {"FAKE_CLAUDE_DIE_AFTER": "1"})
    ok(wait_for(lambda: "warm session is ready" in log.read_text()), "second run: warm session ready")
    b.close_candle(1)
    ok(wait_for(lambda: 1 in b.reviews and not b.reviews[1].get("provisional")), "first warm read")
    b.close_candle(2)
    ok(wait_for(lambda: 2 in b.reviews and not b.reviews[2].get("provisional")), "when the session dies, the candle is still read")
    ok(wait_for(lambda: "reading this candle with a fresh call" in log.read_text() or "warm session ended" in log.read_text()),
       "the log says the warm session failed and a fresh call read the candle")
    ok(wait_for(lambda: log.read_text().count("warm session is ready") >= 2), "and a new warm session is started")
    stop(srv, proc, log, flog)

    # ---------------------------------------------------------------- an old Claude Code
    b, srv, proc, log, flog = start(18913, {"FAKE_CLAUDE_NO_SESSION": "1"})
    b.close_candle(1)
    ok(wait_for(lambda: 1 in b.reviews), "old Claude Code: the candle is still read")
    old = calls(flog)
    text = stop(srv, proc, log, flog)
    ok("cannot keep a session open" in text, "old Claude Code: the log says how to get fast reads")
    ok(old and all(c["mode"] == "one-shot" and "--input-format" not in c["argv"] for c in old),
       "old Claude Code: a fresh call per candle, without the session options")

    # ---------------------------------------------------------------- Stop while Laya is writing
    b, srv, proc, log, flog = start(18914, {"FAKE_CLAUDE_DELAY": "0.4"})
    ok(wait_for(lambda: "warm session is ready" in log.read_text()), "stop test: warm session ready")
    b.close_candle(1)
    ok(wait_for(lambda: "verdict" in log.read_text(), 10), "stop test: Laya is writing")
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=8)
        exited = True
    except subprocess.TimeoutExpired:
        exited = False
    ok(exited, "Stop while Laya is writing ends the runner at once")
    ok(wait_for(lambda: not subprocess.run(["pgrep", "-f", "fake_claude.py"], capture_output=True).stdout.strip(), 8),
       "and her Claude Code session with it")
    text = stop(srv, proc, log, flog)
    ok("fresh call" not in text.split("verdict", 1)[-1], "no slow retry after Stop")

    print("\n" + ("ALL FAST-READ CHECKS PASSED" if not FAILS else f"{len(FAILS)} FAILED: " + "; ".join(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
