#!/usr/bin/env python3
"""
Only one Laya reads an engine's candles (laya/one_laya.py): python3 laya/tests/test_one_laya.py   (about 40 s, no Claude usage)

Checks, with a small fake bridge and the fake Claude: a second runner on the same engine stops at once and says who is
reading; each candle is read once; a runner on another engine is not held up; a killed runner leaves nothing behind; the
dashboard shows a Laya started elsewhere, does not start a second one, and steps in when that one stops.
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import one_laya  # noqa: E402
from test_fast_reads import FAKE, FakeBridge, make_handler  # noqa: E402

RUNNER, DESK, PORT, OTHER, DESK_PORT = HERE.parent / "laya_runner.py", HERE.parent / "desk_server.py", 18941, 18942, 18943
FAILS, PROCS = [], []


def ok(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


def bridge(port):
    b = FakeBridge()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(b))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    b.close_candle(0)
    return b


def runner(url):
    p = subprocess.Popen([sys.executable, "-u", str(RUNNER), "--bridge", url, "--claude", FAKE, "--no-plan"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, env=dict(os.environ, FAKE_LAYA_DELAY="0"))
    PROCS.append(p)
    return p


def until(f, seconds, step=0.2):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if f():
                return True
        except Exception:  # noqa: BLE001 - not up yet
            pass
        time.sleep(step)
    return False


def desk(path="/local/runner?after=0"):
    with urllib.request.urlopen(f"http://127.0.0.1:{DESK_PORT}{path}", timeout=5) as r:
        return json.loads(r.read())


def main() -> int:
    print("One Laya per engine")
    url, b, b2 = f"http://localhost:{PORT}", bridge(PORT), bridge(OTHER)
    try:
        ok(one_laya.reader(url) == "", "nobody reads yet")
        first = runner(url)
        ok(until(lambda: one_laya.reader(url) == str(first.pid), 10), f"the first Laya is the one on record (process {first.pid})")
        time.sleep(1.5)
        t0 = time.time()
        second = runner(f"http://127.0.0.1:{PORT}")                       # the same engine, written another way
        out = second.communicate(timeout=20)[0]
        ok(second.returncode == one_laya.ALREADY_READING and str(first.pid) in out and "only one at a time" in out and time.time() - t0 < 6,
           f"a second one stops after {time.time() - t0:.1f} s and says who is reading: {out.strip().splitlines()[-1][9:100]}...")
        third = runner(f"http://localhost:{OTHER}")
        ok(until(lambda: one_laya.reader(f"http://localhost:{OTHER}") == str(third.pid), 10) and third.poll() is None, "another engine has its own Laya")
        for s in (1, 2, 3):
            b.close_candle(s)
            time.sleep(0.8)
        ok(until(lambda: len([e for e in b.events if e[1] == "review" and e[2] >= 1]) >= 3, 25), "the first one reads on")
        time.sleep(1.5)
        seqs = [e[2] for e in b.events if e[1] == "review"]
        ok(len(seqs) == len(set(seqs)), f"every candle was read once ({seqs})")

        # the dashboard, told to start Laya while another one reads
        d = subprocess.Popen([sys.executable, str(DESK), "--port", str(DESK_PORT), "--bridge", url, "--claude", FAKE, "--start-runner"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        PROCS.append(d)
        ok(until(lambda: desk()["exit_code"] == one_laya.ALREADY_READING, 20), "the dashboard's own Laya steps back")
        v = desk()
        ok(v["running"] is False and v["elsewhere"] == str(first.pid), f"the dashboard knows she is on duty elsewhere (process {v['elsewhere']})")
        time.sleep(12)
        lines = desk()["lines"]
        ok(sum("Laya stopped, exit" in x for x in lines) == 1 and not any("unexpectedly" in x for x in lines), "it does not try again and again")
        os.kill(first.pid, signal.SIGKILL)
        first.wait()
        ok(one_laya.reader(url) in ("",) or until(lambda: desk()["running"], 15), "a killed Laya leaves nothing behind")
        ok(until(lambda: desk()["running"], 15), "the dashboard's Laya steps in by itself")
        ok(any("the other Laya stopped; starting" in x for x in desk()["lines"]), "  and says so")
        ok(until(lambda: "" != one_laya.reader(url) != str(first.pid), 10), "  and is the one on record now")
        b.close_candle(4)
        ok(until(lambda: 4 in b.reviews and not b.reviews[4].get("provisional"), 25), "  and reads the next candle")
        d.send_signal(signal.SIGTERM)
        d.wait(15)
        ok(until(lambda: one_laya.reader(url) == "", 5), "the dashboard stops: nobody is on record")
    finally:
        for p in PROCS:
            if p.poll() is None:
                p.terminate()
        for p in PROCS:
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
        for port in (PORT, OTHER):
            one_laya.lock_path(f"http://localhost:{port}").unlink(missing_ok=True)
    print("ONE LAYA: " + (f"{len(FAILS)} FAILED" if FAILS else "all checks passed"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
