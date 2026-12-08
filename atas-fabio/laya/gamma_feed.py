#!/usr/bin/env python3
"""
Options (gamma) levels for Laya, fetched automatically from FlashAlpha and posted to the bridge (POST /options), so the
dashboard and Laya see the call wall, put wall, gamma flip and max pain at ES prices without typing them in.
Context only: Fabio's method (SKILL.md) does not use options data; Laya treats these as possible reaction areas.

  python3 laya/gamma_feed.py --check              one request, print the levels, post nothing
  python3 laya/gamma_feed.py                      poll every 30 min, 08:30-16:15 New York, Monday-Friday
  options: --symbol auto (default: NDX for NQ / MNQ, SPX for ES / MES; or SPY, QQQ ...) --minutes 30 --max-per-day 20 --bridge http://localhost:8766 --once

The key: FLASHALPHA_API_KEY, else the macOS Keychain item "laya-flashalpha" (setup-databento.sh stores it).
Index levels (SPX, SPY) are converted to ES with the ratio ES / index at fetch time (ES = SPX + carry, SPY ~ SPX / 10).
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


def extract(resp: dict):
    """Returns ({name: price}, spot) from a FlashAlpha levels / gex response, whatever nesting it uses."""
    found, spot = {}, None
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
    return found, spot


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
        levels, spot = extract(resp)
        if levels:
            return levels, spot
    raise RuntimeError(f"FlashAlpha returned no levels for {symbol}")


def es_price(bridge: str):
    try:
        st = http_json(bridge.rstrip("/") + "/state", timeout=5)
        return num(st.get("last_price"))
    except Exception:  # noqa: BLE001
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


def to_es(levels: dict, spot, es, symbol: str):
    if symbol.upper().startswith(("ES", "NQ")):
        return {k: round(v * 4) / 4 for k, v in levels.items()}, "FlashAlpha " + symbol
    if not (spot and es):
        raise RuntimeError("cannot convert index levels to ES yet (no ES price from the bridge, or no index price from FlashAlpha)")
    ratio = es / spot
    return ({k: round(v * ratio * 4) / 4 for k, v in levels.items()},
            f"FlashAlpha {symbol} x {ratio:.4f} (futures {es:g} / {symbol} {spot:g})")


def once(a, key: str, post: bool) -> bool:
    a.symbol = pick_symbol(a.symbol, a.bridge)
    levels, spot = fetch(a.symbol, key)
    es = es_price(a.bridge)
    try:
        conv, source = to_es(levels, spot, es, a.symbol)
    except RuntimeError:
        if post:
            raise
        print(f"FlashAlpha {a.symbol} levels (index prices; converted to ES once the live feed runs): "
              + ", ".join(f"{n} {p:g}" for n, p in levels.items()))
        return True
    today = (dt.datetime.now(NY) if NY else dt.datetime.now()).strftime("%Y-%m-%d")
    stamp = (dt.datetime.now(NY) if NY else dt.datetime.now()).strftime("%H:%M")
    body = {"session": today, "source": f"{source}, fetched {stamp} New York",
            "levels": [{"name": n, "price": p} for n, p in sorted(conv.items(), key=lambda kv: -kv[1])]}
    print(time.strftime("%H:%M:%S"), source + ": " + ", ".join(f"{n} {p:g}" for n, p in conv.items()), flush=True)
    if post:
        http_json(a.bridge.rstrip("/") + "/options", body=body, timeout=5)
    return True


def in_window(now) -> bool:
    return now.weekday() < 5 and dt.time(8, 30) <= now.time() <= dt.time(16, 15)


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
    count, day, last = 0, None, 0.0
    while True:
        now = dt.datetime.now(NY) if NY else dt.datetime.now()
        if now.date() != day:
            day, count, last = now.date(), 0, 0.0
        if in_window(now) and count < a.max_per_day and time.time() - last >= a.minutes * 60:
            last = time.time()
            count += 1
            try:
                once(a, key, post=True)
            except Exception as e:  # noqa: BLE001
                print(time.strftime("%H:%M:%S"), "gamma: " + str(e), flush=True)
                if "cannot convert" in str(e):
                    count -= 1
                    last = time.time() - a.minutes * 60 + 120      # no ES price yet: try again in 2 minutes
                if "limit" in str(e) or "refused" in str(e):
                    count = a.max_per_day
        time.sleep(20)


if __name__ == "__main__":
    sys.exit(main())
