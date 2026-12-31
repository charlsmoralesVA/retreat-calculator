#!/usr/bin/env python3
"""
Options (gamma) levels for Laya, fetched automatically from FlashAlpha and posted to the bridge (POST /options), so the
dashboard and Laya see the call wall, put wall, gamma flip and max pain at ES prices without typing them in.
Context only: Fabio's method (SKILL.md) does not use options data; Laya treats these as possible reaction areas.

  python3 laya/gamma_feed.py --check              one request, print the levels, post nothing
  python3 laya/gamma_feed.py                      poll every 30 min, 08:30-16:15 New York, Monday-Friday
  options: --symbol auto (default: NDX for NQ / MNQ, SPX for ES / MES; or SPY, QQQ ...) --minutes 30 --max-per-day 20 --bridge http://localhost:8766 --once

The key: FLASHALPHA_API_KEY, else the macOS Keychain item "laya-flashalpha" (setup-databento.sh stores it).
Index levels (NDX, SPX, QQQ, SPY) are converted to futures prices with the ratio futures / index, both taken at the same
moment: the live futures price when FlashAlpha's index price is fresh, else the futures candle at FlashAlpha's time stamp.
Nothing is posted when the futures price is not live, when the index price is too old to pair, or when NDX / SPX against
the future gives a premium outside what carry can explain (-0.6 % .. +3 %): a stale index price would move every level.
FlashAlpha's free tier covers single stocks only; SPX / SPY need a paid plan (check flashalpha.com/pricing).
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    NY = None

BASE = os.environ.get("FLASHALPHA_BASE", "https://lab.flashalpha.com")
NAMES = [("call_wall", "Call wall"), ("put_wall", "Put wall"), ("gamma_flip", "Gamma flip (zero gamma)"),
         ("zero_gamma", "Gamma flip (zero gamma)"), ("max_pain", "Max pain"),
         ("highest_oi_strike", "Highest open interest"), ("0dte_magnet", "0DTE magnet")]
SPOT_KEYS = ("underlying_price", "spot", "spot_price", "price", "last", "underlying")
TIME_KEYS = ("as_of", "asof", "timestamp", "updated_at", "last_updated", "quote_time", "spot_time", "time")
BASIS = (-0.006, 0.03)          # futures / index - 1 for NDX, SPX: carry (rates - dividends) to expiry; outside = a stale price
FRESH_S = 300                   # an index price this old or newer is paired with the live futures price


def api_key() -> str:
    key = os.environ.get("FLASHALPHA_API_KEY", "").strip()
    if key:
        return key
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", "laya-flashalpha", "-w"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:  # noqa: BLE001
            pass
    return ""


def http_json(url: str, headers=None, body=None, timeout=20):
    data = None if body is None else json.dumps(body).encode()
    h = {"Accept": "application/json", "User-Agent": "laya-gamma-feed"}
    h.update(headers or {})
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def num(v):
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def parse_time(v):
    """FlashAlpha's time stamp (ISO text or unix seconds / ms) as an aware UTC datetime, or None."""
    try:
        if isinstance(v, (int, float)) and v > 1e9:
            return dt.datetime.fromtimestamp(v / 1000 if v > 1e12 else v, dt.timezone.utc)
        if isinstance(v, str) and len(v) >= 16 and v[4] == "-":
            t = dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00").replace(" ", "T"))
            return t if t.tzinfo else t.replace(tzinfo=NY or dt.timezone.utc).astimezone(dt.timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def extract(resp: dict):
    """Returns ({name: price}, spot, spot time or None) from a FlashAlpha levels / gex response, whatever nesting it uses."""
    found, spot, ts = {}, None, None
    stack = [resp]
    while stack:
        d = stack.pop()
        if not isinstance(d, dict):
            continue
        for k, v in d.items():
            if isinstance(v, dict):
                stack.append(v)
                continue
            lk = k.lower()
            for key, label in NAMES:
                if lk == key and num(v) and label not in found:
                    found[label] = num(v)
            if lk in SPOT_KEYS and num(v) and spot is None:
                spot = num(v)
            if lk in TIME_KEYS and ts is None:
                ts = parse_time(v)
    return found, spot, ts


def fetch(symbol: str, key: str):
    path = urllib.request.quote(symbol, safe="")
    for ep in (f"/v1/exposure/levels/{path}", f"/v1/exposure/gex/{path}"):
        try:
            resp = http_json(BASE + ep, {"X-Api-Key": key})
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError(f"FlashAlpha refused the key or the plan ({e.code}) for {symbol}: index levels need a paid plan")
            if e.code == 429:
                raise RuntimeError("FlashAlpha daily request limit reached; levels stay as they are")
            continue
        levels, spot, ts = extract(resp)
        if levels:
            return levels, spot, ts
    raise RuntimeError(f"FlashAlpha returned no levels for {symbol}")


def es_price(bridge: str):
    """The futures price now, or None when it is not live (no feed trade for 2 minutes, feed off)."""
    try:
        st = http_json(bridge.rstrip("/") + "/state", timeout=5)
    except Exception:  # noqa: BLE001
        return None
    f = st.get("feed")
    if isinstance(f, dict) and (not f.get("live") or (f.get("seconds_since_trade") is not None and float(f["seconds_since_trade"]) > 120)):
        return None
    return num(st.get("last_price"))


def es_price_at(bridge: str, t_utc):
    """The futures price at a past moment: the close of the bridge's candle that contains it (None if not on the bridge)."""
    if t_utc is None or NY is None:
        return None
    ex = t_utc.astimezone(NY).replace(tzinfo=None)
    try:
        cards = http_json(bridge.rstrip("/") + "/candles?after=-1&limit=300", timeout=5).get("candles") or []
    except Exception:  # noqa: BLE001
        return None
    times = [dt.datetime.fromisoformat(str(c["time"])[:19]) for c in cards]
    for k, c in enumerate(cards):
        nxt = times[k + 1] if k + 1 < len(times) else times[k] + (times[k] - times[k - 1] if k else dt.timedelta(minutes=5))
        if times[k] <= ex < nxt:
            return num((c.get("bar") or {}).get("close"))
    return None


# options underlyings per futures family: levels are only ever converted within the same index
FAMILY = {"NQ": ("NDX", "QQQ", "NQ"), "ES": ("SPX", "SPY", "ES")}


def futures_root(bridge: str) -> str:
    try:
        ins = str(http_json(bridge.rstrip("/") + "/state", timeout=5).get("instrument") or "").upper()
    except Exception:  # noqa: BLE001
        return ""
    ins = ins.split()[0] if ins else ""
    for root in ("MNQ", "NQ", "MES", "ES"):
        if ins.startswith(root):
            return root[1:] if root.startswith("M") else root
    return ""


def pick_symbol(symbol: str, bridge: str) -> str:
    """auto -> the index of the traded future; any symbol of another index family is refused (no SPX levels on NQ)."""
    root = futures_root(bridge)
    if symbol.lower() == "auto":
        if not root:
            raise RuntimeError("cannot tell the traded future yet (bridge not running?): pass --symbol NDX or SPX")
        return FAMILY[root][0]
    fam = next((r for r, syms in FAMILY.items() if any(symbol.upper().startswith(x) for x in syms)), "")
    if root and fam and fam != root:
        raise RuntimeError(f"{symbol} options are the wrong index for {root} futures: use {FAMILY[root][0]} (or leave --symbol auto)")
    return symbol


def to_es(levels: dict, spot, es, symbol: str, when: str = ""):
    if symbol.upper().startswith(("ES", "NQ")):
        return {k: round(v * 4) / 4 for k, v in levels.items()}, "FlashAlpha " + symbol
    if not (spot and es):
        raise RuntimeError("cannot convert index levels to futures prices yet (no live futures price from the bridge, or no index price from FlashAlpha)")
    ratio = es / spot
    if symbol.upper().startswith(("NDX", "SPX")) and not (BASIS[0] <= ratio - 1 <= BASIS[1]):
        raise RuntimeError(f"{symbol} {spot:.10g} against futures {es:.10g} is a {100 * (ratio - 1):+.2f} % premium, outside what carry explains "
                           f"({100 * BASIS[0]:+.1f} % .. {100 * BASIS[1]:+.1f} %): FlashAlpha's index price looks stale, levels not posted")
    return ({k: round(v * ratio * 4) / 4 for k, v in levels.items()},
            f"FlashAlpha {symbol} x {ratio:.4f} (futures {es:.10g} / {symbol} {spot:.10g}{' at ' + when if when else ''})")


def pair_futures(bridge: str, ts):
    """The futures price taken at the same moment as FlashAlpha's index price: (price or None, note)."""
    if ts is None:
        return es_price(bridge), ""
    age = (dt.datetime.now(dt.timezone.utc) - ts).total_seconds()
    when = ts.astimezone(NY).strftime("%H:%M") + " NY" if NY else ts.strftime("%H:%M UTC")
    if age <= FRESH_S:
        return es_price(bridge), when
    at = es_price_at(bridge, ts)
    if at is None:
        raise RuntimeError(f"FlashAlpha's index price is from {when} ({age / 60:.0f} min ago) and the futures candle of that time is not "
                           "on the bridge: cannot pair them, levels not posted")
    return at, when + " (futures candle then)"


def once(a, key: str, post: bool) -> bool:
    a.symbol = pick_symbol(a.symbol, a.bridge)
    levels, spot, ts = fetch(a.symbol, key)
    try:
        es, when = pair_futures(a.bridge, ts)
        conv, source = to_es(levels, spot, es, a.symbol, when)
    except RuntimeError:
        if post:
            raise
        print(f"FlashAlpha {a.symbol} levels (index prices; converted to ES once the live feed runs): "
              + ", ".join(f"{n} {p:.10g}" for n, p in levels.items()))
        return True
    today = (dt.datetime.now(NY) if NY else dt.datetime.now()).strftime("%Y-%m-%d")
    stamp = (dt.datetime.now(NY) if NY else dt.datetime.now()).strftime("%H:%M")
    body = {"session": today, "source": f"{source}, fetched {stamp} New York",
            "levels": [{"name": n, "price": p} for n, p in sorted(conv.items(), key=lambda kv: -kv[1])]}
    print(time.strftime("%H:%M:%S"), source + ": " + ", ".join(f"{n} {p:.10g}" for n, p in conv.items()), flush=True)
    if post:
        http_json(a.bridge.rstrip("/") + "/options", body=body, timeout=5)
    return True


def in_window(now) -> bool:
    return now.weekday() < 5 and dt.time(8, 30) <= now.time() <= dt.time(16, 15)


def tick(a, key: str, st: dict, now) -> None:
    """One look at the clock: asks FlashAlpha when levels are due. Not before the feed is live: without a futures price there is
    nothing to convert them with, and the request would be spent for nothing."""
    if now.date() != st["day"]:
        st.update(day=now.date(), count=0, last=0.0, early=0)
    if not in_window(now) or st["count"] >= a.max_per_day or time.time() - st["last"] < a.minutes * 60 or es_price(a.bridge) is None:
        return
    st["last"] = time.time()
    st["count"] += 1
    try:
        once(a, key, post=True)
    except Exception as e:  # noqa: BLE001
        print(time.strftime("%H:%M:%S"), "gamma: " + str(e), flush=True)
        if "cannot convert" in str(e) and st["early"] < 3:
            st["early"] += 1
            st["last"] = time.time() - a.minutes * 60 + 120        # no index price: again in 2 minutes, three times a day at most
        if "limit" in str(e) or "refused" in str(e):
            st["count"] = a.max_per_day


def main() -> int:
    ap = argparse.ArgumentParser(description="FlashAlpha gamma levels -> Laya's bridge")
    ap.add_argument("--symbol", default="auto")
    ap.add_argument("--minutes", type=int, default=30)
    ap.add_argument("--max-per-day", type=int, default=20)
    ap.add_argument("--bridge", default="http://localhost:8766")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    key = api_key()
    if not key:
        print("No FlashAlpha key (run ./setup-databento.sh, or set FLASHALPHA_API_KEY). Gamma levels stay manual.")
        return 3
    if a.check or a.once:
        try:
            return 0 if once(a, key, post=a.once) else 1
        except Exception as e:  # noqa: BLE001
            print("gamma: " + str(e))
            return 1
    st = {"day": None, "count": 0, "last": 0.0, "early": 0}
    while True:
        tick(a, key, st, dt.datetime.now(NY) if NY else dt.datetime.now())
        time.sleep(20)


if __name__ == "__main__":
    sys.exit(main())
