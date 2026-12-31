#!/usr/bin/env python3
"""
start-laya.sh itself, started and stopped the way Terminal and pm2 do it, on the IB stand-in: everything comes up, a crash of
the engine or of the feed heals by itself without losing or doubling a candle, a live cache cut off by a power cut does not
stop the next start, and no way of stopping leaves a program behind.

It runs in a folder of its own (links to the code, its own data/), so it never touches your candles. It needs the ports 8766
and 8770: stop Laya first (./laya-service.sh stop). About a minute.

  python3 laya/tests/test_start_stop.py
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from test_live_feed import build  # noqa: E402

fails = 0


def ok(cond, what):
    global fails
    print(("  ok   " if cond else "  FAIL ") + what, flush=True)
    fails += 0 if cond else 1
    return cond


def busy(port) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return json.loads(r.read().decode())
    except Exception:  # noqa: BLE001 - not up (yet)
        return None


def feed():
    return (get("http://localhost:8770/api/state") or {}).get("feed") or {}


def wait_for(cond, seconds):
    t0 = time.time()
    while time.time() - t0 < seconds:
        if cond():
            return time.time() - t0
        time.sleep(0.1)
    return None


def procs(root: Path):
    """The running programs of this test: pid -> command line."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if str(root) in cmd and int(pid) != os.getpid():
            res[int(pid)] = cmd
    return res


def one(root: Path, what: str) -> int:
    """The pid of the program itself (not of a shell or a parent that only names it in its arguments)."""
    for pid, cmd in procs(root).items():
        if cmd.split()[1:2] and what in cmd.split()[1]:
            return pid
    return 0


def tree(pid: int):
    out = [pid]
    for c in subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split():
        out += tree(int(c))
    return out


def stamp(d: Path):
    return sorted((str(f.relative_to(d)), f.stat().st_mtime, f.stat().st_size) for f in d.rglob("*")) if d.exists() else []


class Stack:
    def __init__(self, root: Path, env: dict):
        self.root, self.env, self.log = root, env, root / "start.log"

    def start(self) -> bool:
        self.p = subprocess.Popen(["/bin/bash", str(self.root / "start-laya.sh"), "--ib", "--no-runner", "--no-open"], cwd=self.root, env=self.env,
                                  stdout=self.log.open("a"), stderr=subprocess.STDOUT, start_new_session=True,
                                  preexec_fn=lambda: [signal.signal(s, signal.SIG_DFL) for s in (signal.SIGINT, signal.SIGTERM)])
        return wait_for(lambda: feed().get("live"), 90) is not None

    def stopped(self, how: str):
        t = wait_for(lambda: self.p.poll() is not None, 8)
        rest = procs(self.root)
        ok(t is not None and not rest and not busy(8766) and not busy(8770),
           f"{how}: everything stops" + (f" ({t:.1f} s), nothing left behind" if t is not None and not rest else f"; left over: {rest}"))
        for pid in rest:
            os.kill(pid, signal.SIGKILL)

    def candles(self):
        return (get("http://localhost:8766/candles?after=-1&limit=300") or {}).get("candles") or []


def main() -> int:
    print("start-laya.sh: start, crash, restart, stop (IB stand-in)")
    if busy(8766) or busy(8770):
        print("  ports 8766 / 8770 are in use: stop Laya first (./laya-service.sh stop)")
        return 1
    build()
    tmp = Path(tempfile.mkdtemp(prefix="laya-start-")).resolve()
    for n in ("src", "tools", "app", "out"):
        (tmp / n).symlink_to(ROOT / n)
    shutil.copytree(ROOT / "laya", tmp / "laya", ignore=shutil.ignore_patterns("tests", "__pycache__"))   # a copy, not a link: these find data/ from where they are
    for n in ("start-laya.sh", "laya-env.sh", "laya.env.example"):
        shutil.copy(ROOT / n, tmp / n)
    bin_ = tmp / "bin"
    bin_.mkdir()
    (bin_ / "claude").write_text("#!/bin/sh\nexit 0\n")                 # only its presence is checked here: no Laya in this test
    (bin_ / "claude").chmod(0o755)
    env = dict(os.environ, PYTHONPATH=str(HERE / "fake_ib"), PYTHONUNBUFFERED="1", LAYA_PRODUCT="ES", LAYA_IB_HISTORY_DAYS="4", LAYA_IB_PORT="4001",
               LAYA_VENV=str(tmp / "none"), PATH=f"{bin_}:{os.environ['PATH']}", LAYA_KEEP_AWAKE="0")
    env.pop("FLASHALPHA_API_KEY", None)
    before = stamp(ROOT / "data")
    s = Stack(tmp, env)
    try:
        ok(s.start(), "one command brings up the history, the live engine, the feed and the dashboard")
        n0 = len(s.candles())
        ok(n0 > 0, f"the last sessions' candles are there from the start ({n0})")
        ok((tmp / "data/ES.ib.bars.gz").exists() and (tmp / "data/live/ES.live.bars").exists() and stamp(ROOT / "data") == before,
           "it all stays in the test's own folder: your data/ is untouched")

        os.kill(one(tmp, "fabio-live.dll"), signal.SIGKILL)
        gone = wait_for(lambda: not feed().get("live"), 5)
        back = wait_for(lambda: feed().get("live"), 40)
        ok(gone is not None and back is not None, "the engine crashes: started again by itself" + (f", live after {back:.1f} s" if back else ""))
        c = [x["time"] for x in s.candles()]
        ok(len(c) >= n0 and len(set(c)) == len(c) and c == sorted(c), f"  no candle lost, none twice ({len(c)})")

        os.kill(one(tmp, "ib_live.py"), signal.SIGKILL)
        gone = wait_for(lambda: not feed().get("live"), 5)
        back = wait_for(lambda: feed().get("live"), 40)
        ok(gone is not None and back is not None and (feed().get("restarts") or 0) >= 1, "the feed crashes: the engine starts it again" + (f", live after {back:.1f} s" if back else ""))
        ok(sum("ib_live.py" in " ".join(x.split()[1:2]) for x in procs(tmp).values()) == 1, "  one feed runs, not two")

        for p in tree(s.p.pid):
            os.kill(p, signal.SIGINT)
        s.stopped("the service stops it (interrupt to every program)")

        cache = tmp / "data/live/ES.live.bars"
        with cache.open("a") as f:
            f.write("B,2026-01-05T10:00:00,ESH6,5000,50")                 # a power cut in the middle of a candle
        ok(s.start(), "a live cache cut off in the middle of a line does not stop the next start")
        ok(cache.read_text().endswith("\n") and "5000,50\n" not in cache.read_text() and len(list(cache.parent.glob("*.damaged-*"))) == 1,
           "  the half line is gone from the cache, the damaged file is kept aside")
        os.killpg(s.p.pid, signal.SIGINT)
        s.stopped("Ctrl+C in Terminal")

        ok(s.start(), "started again")
        os.kill(s.p.pid, signal.SIGTERM)
        s.stopped("a plain kill of the script alone")
    finally:
        if s.p.poll() is None:
            for p in tree(s.p.pid):
                try:
                    os.kill(p, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    print("ALL START / STOP CHECKS PASSED" if not fails else f"{fails} FAILED (folder: {tmp})")
    if not fails:
        shutil.rmtree(tmp, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
