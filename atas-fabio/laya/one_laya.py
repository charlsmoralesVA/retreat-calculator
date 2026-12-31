"""
One Laya per engine. Two of them (the service and a Terminal, say) would read every candle twice, use the Claude plan
twice, and could decide the same set-up differently. laya_runner.py takes this lock before it starts reading; the
dashboard uses it to show that she is on duty somewhere else, and to step in when that one stops.

The system releases the lock when the process ends, however it ends: a crash leaves nothing to clean up.
"""
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:                      # Windows: no such lock, no check
    fcntl = None

LOGS = Path(__file__).resolve().parent.parent / "logs"
ALREADY_READING = 3                      # laya_runner.py's exit code when another Laya holds the lock


def lock_path(bridge: str) -> Path:
    u = urlsplit(bridge if "://" in bridge else "http://" + bridge)
    host = "localhost" if (u.hostname or "") in ("", "localhost", "127.0.0.1", "::1", "0.0.0.0") else u.hostname
    return LOGS / f"laya-reading-{host.replace(':', '_')}-{u.port or 80}.lock"


def take(bridge: str, wait: float = 2.0):
    """The lock as an open file (keep it while reading), or None when another Laya reads this engine's candles."""
    if fcntl is None:
        return open(os.devnull)
    LOGS.mkdir(exist_ok=True)
    f = open(lock_path(bridge), "a+", encoding="utf-8")
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() > end:
                f.close()
                return None
            time.sleep(0.1)
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}\n")
    f.flush()
    return f


def reader(bridge: str) -> str:
    """The process number of the Laya that is reading this engine's candles now ("?" if unknown), or "" when none is."""
    if fcntl is None:
        return ""
    try:
        with open(lock_path(bridge), "r", encoding="utf-8") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
                return ""
            except OSError:
                return f.read().strip() or "?"
    except OSError:
        return ""
