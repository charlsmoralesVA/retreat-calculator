#!/usr/bin/env python3
"""
The levels Laya trades from, recomputed from the same bar files fabio-live loaded (its history file and live cache,
named in GET /state -> feed), with a reader and session logic written separately from the engine's C#, and compared
with what the bridge serves. Part of laya/verify_chart.py (the "Chart accuracy" button); runnable on its own:

  python3 laya/verify_levels.py [--bridge http://localhost:8766]

Checked (exact, with decimals):
  history       the files give the engine's candles (same count; rolls put both files on one contract's prices,
                the live cache wins, history fills the rest)
  prior session POC / VAH / VAL (70 % value area) and high / low / close of the last finished cash session
  value ladder  the last 6 sessions' value and each one's shift vs the one before (higher / lower / overlapping)
  composition   the 3-month (60-session) composition POC / VAH / VAL
  bias          last value shift, the 5-session narrative, the position vs the 3-month value (acceptance: 2 closes),
                and the final bias (outside the 3-month value the long-term auction wins, inside the narrative)
  overnight     the overnight profile (POC / VAH / VAL, high / low) and London's high / low: frozen at the open during
                the cash session, developing before it (what the 09:00 plan uses)
  location      today's closes vs the prior value (accepted above / below / inside)
  delta levels  today's largest |delta| outside today's value, above and below price (Fabio's sniper levels)
  swing level   the largest |delta| price of today's swing leg (low to high or high to low)
  prior nodes   HVN / LVN of the prior session's profile
  zones         prior-value and 3-month zones on the recomputed levels, with the trade side the location gives
"""
import argparse
import datetime as dt
import gzip
import json
import os
import sys
import urllib.request
from decimal import Decimal as D, ROUND_HALF_EVEN
from pathlib import Path

# FabioParams defaults; engine_settings (fabio-live --settings) overrides them, names case-insensitive like the engine
DEFAULTS = {"valueareapct": "0.70", "narrativesessions": "5", "compositionsessions": "60", "acceptancebars": "2",
            "strictvalueshift": "false", "londonstart": "03:00:00", "deltamode": "Balanced", "rthonly": "true",
            "usedeltalevels": "false", "usecompositionzones": "false"}


def params(line: str) -> dict:
    p = dict(DEFAULTS)
    for part in (line or "").replace("\n", ";").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            p[k.strip().lower()] = v.strip()
    return p


def tod(s: str) -> dt.time:
    return dt.time(*[int(x) for x in s.strip().split(":")])


def trading_date(t: dt.datetime) -> dt.date:
    return (t + dt.timedelta(hours=6)).date()     # CME: the session from 18:00 New York belongs to the next day


def rnd_tick(x: D, tick: D) -> D:
    return (x / tick).quantize(D(1), rounding=ROUND_HALF_EVEN) * tick


# ------------------------------------------------------------------ bar files
def read_bars(path: str, cutoff: dt.date):
    """A Fabio bar file -> (minutes, rolls, bars, last symbol). Bar: dict(t, o, h, l, c, lv={price: (bid, ask)}),
    back-adjusted to the file's last contract (a bar traded before a roll gets the sum of the later roll offsets)."""
    raw = Path(path).read_bytes()
    text = gzip.decompress(raw).decode("utf-8") if raw[:2] == b"\x1f\x8b" else raw.decode("utf-8")
    tick, minutes, rolls, bars, last = D("0.25"), 5, [], [], None
    for line in text.splitlines():
        if not line:
            continue
        if line[0] == "#":
            for kv in line[1:].split(" "):
                k, _, v = kv.partition("=")
                if k == "tick" and v:
                    tick = D(v)
                elif k == "minutes" and v:
                    minutes = int(v)
            continue
        if line[0] == "R":          # R,trading date,old,new,offset,method[,from]: from = exact switch time, if any
            f = line.split(",")
            frm = dt.datetime.strptime(f[6], "%Y-%m-%dT%H:%M:%S") if len(f) > 6 and f[6] else None
            rolls.append((dt.date.fromisoformat(f[1]), f[2], f[3], D(f[4]), frm))
            last = f[3]
            continue
        main, _, rest = line.partition("|")
        f = main.split(",")
        if f[2]:
            last = f[2]
        t = dt.datetime.strptime(f[1], "%Y-%m-%dT%H:%M:%S")
        if t.date() < cutoff:
            continue
        lv = {}
        if rest:
            first, _, cells = rest.partition("|")
            first = D(first)
            for i, c in enumerate(cells.split(",")):
                if c:
                    b, _, a = c.partition(":")
                    lv[first + i * tick] = (D(b), D(a))
        bars.append({"t": t, "o": D(f[3]), "h": D(f[4]), "l": D(f[5]), "c": D(f[6]), "lv": lv})
    rolls.sort(key=lambda r: (r[0], r[4] or dt.datetime.min))
    for b in bars:
        pending = sum((r[3] for r in rolls if (b["t"] < r[4] if r[4] else r[0] > trading_date(b["t"]))), D(0))
        if pending:
            shift(b, rnd_tick(pending, tick))
    return minutes, rolls, bars, last


def shift(b, adj: D):
    b["o"] += adj; b["h"] += adj; b["l"] += adj; b["c"] += adj
    b["lv"] = {px + adj: v for px, v in b["lv"].items()}


def chain(frm, to, rolls):
    """The sum of the roll offsets from contract frm to contract to (None if the file has no such roll path)."""
    if not frm or not to:
        return None
    total, cur, seen = D(0), frm, set()
    while cur != to:
        if cur in seen:
            return None
        seen.add(cur)
        r = next((x for x in rolls if x[1] == cur), None)
        if r is None:
            return None
        total += r[3]
        cur = r[2]
    return total


def merge(hist, cache, tick):
    """History file + live cache as fabio-live merges them at start: on one contract's prices, every cache candle,
    and history candles wherever the cache has none (minute by minute)."""
    note = ""
    hmin, hrolls, hbars, hlast = hist or (5, [], [], None)
    cmin, crolls, cbars, clast = cache or (5, [], [], None)
    if hbars and cbars and hlast and clast and hlast != clast:
        to_h = chain(clast, hlast, hrolls)
        to_c = None if to_h is not None else chain(hlast, clast, crolls)
        if to_h is not None:
            for b in cbars:
                shift(b, rnd_tick(to_h, tick))
            note = f"live cache moved to {hlast}'s prices by {rnd_tick(to_h, tick)}"
        elif to_c is not None:
            for b in hbars:
                shift(b, rnd_tick(to_c, tick))
            note = f"history moved to {clast}'s prices by {rnd_tick(to_c, tick)}"
        else:
            note = f"history on {hlast} and live cache on {clast} with no roll between them"
    covered = set()
    for b in cbars:
        for k in range(max(1, cmin)):
            covered.add(b["t"] + dt.timedelta(minutes=k))
    out = list(cbars) + [b for b in hbars if not any(b["t"] + dt.timedelta(minutes=k) in covered for k in range(max(1, hmin)))]
    out.sort(key=lambda b: b["t"])
    return out, note


# ------------------------------------------------------------------ profiles and Fabio's pillar 1 (bias) / 2 (location)
def value_area(prof: dict, tick: D, pct: D):
    """{price: volume} -> POC (ties: nearest the middle, then the lower), VAH, VAL: from the POC add the heavier pair
    of ticks (above on a tie) until pct of the volume."""
    if not prof:
        return None
    lo, hi = min(prof), max(prof)
    n = int(((hi - lo) / tick).to_integral_value()) + 1
    vol = [D(0)] * n
    for px, v in prof.items():
        vol[int(((px - lo) / tick).to_integral_value())] += v
    mx, mid = max(vol), (n - 1) / 2.0
    poc = min((i for i in range(n) if vol[i] == mx), key=lambda i: (abs(i - mid), i))
    target, acc, lo_i, hi_i = sum(vol) * pct, vol[poc], poc, poc
    while acc < target and (lo_i > 0 or hi_i < n - 1):
        can_up, can_dn = hi_i < n - 1, lo_i > 0
        up = (vol[hi_i + 1] + (vol[hi_i + 2] if hi_i + 2 < n else 0)) if can_up else D(-1)
        dn = (vol[lo_i - 1] + (vol[lo_i - 2] if lo_i - 2 >= 0 else 0)) if can_dn else D(-1)
        if can_up and (not can_dn or up >= dn):
            for _ in range(2):
                if hi_i < n - 1:
                    hi_i += 1
                    acc += vol[hi_i]
        else:
            for _ in range(2):
                if lo_i > 0:
                    lo_i -= 1
                    acc += vol[lo_i]
    return {"poc": lo + poc * tick, "vah": lo + hi_i * tick, "val": lo + lo_i * tick}


def add_profile(prof: dict, b, split=False):
    for px, (bid, ask) in b["lv"].items():
        if split:
            x = prof.setdefault(px, [D(0), D(0)])
            x[0] += bid
            x[1] += ask
        else:
            prof[px] = prof.get(px, D(0)) + bid + ask


def shift_of(prev, cur, strict):
    if strict:
        return "Bullish" if cur["val"] > prev["vah"] else "Bearish" if cur["vah"] < prev["val"] else "Neutral"
    if cur["val"] > prev["val"] and cur["vah"] > prev["vah"]:
        return "Bullish"
    if cur["val"] < prev["val"] and cur["vah"] < prev["vah"]:
        return "Bearish"
    return "Neutral"


def classify(closes, comp, n, previous):
    """Long-term auction vs the 3-month value: n closes inside = inside; else the last close's side; else unchanged."""
    if comp is None or not closes:
        return "Inside"
    n = max(1, n)
    if len(closes) >= n and all(comp["val"] <= c <= comp["vah"] for c in closes[-n:]):
        return "Inside"
    last = closes[-1]
    return "Above" if last > comp["vah"] else "Below" if last < comp["val"] else previous


def overnight_of(night, tick, pct, london, s0):
    """Profile levels of the overnight candles (None without volume) and London's (high, low) (None without London)."""
    prof, hi, lo, lhi, llo = {}, None, None, None, None
    for b in night:
        add_profile(prof, b)
        hi = b["h"] if hi is None else max(hi, b["h"])
        lo = b["l"] if lo is None else min(lo, b["l"])
        if london <= b["t"].time() < s0:
            lhi = b["h"] if lhi is None else max(lhi, b["h"])
            llo = b["l"] if llo is None else min(llo, b["l"])
    va = value_area(prof, tick, pct)
    return (None if va is None else dict(va, high=hi, low=lo)), (None if lhi is None else (lhi, llo))


def replay(bars, tick, rth, p, in_cash, forming_time):
    """Walk the closed candles as the engine does; return what it knows at the state's moment."""
    pct, n_narr, n_comp = D(p["valueareapct"]), int(p["narrativesessions"]), int(p["compositionsessions"])
    accept, strict = int(p["acceptancebars"]), p["strictvalueshift"].lower() == "true"
    london, (s0, s1) = tod(p["londonstart"]), rth
    cross = s1 <= s0

    def key_of(t):
        x = t.time()
        if not ((x >= s0 or x < s1) if cross else (s0 <= x < s1)):
            return None
        return t.date() - dt.timedelta(days=1) if cross and x < s1 else t.date()

    sessions, cur, closes, auction, comp = [], None, [], "Inside", None
    night, night_open, frozen = [], True, (None, None)

    def finalize():
        nonlocal comp
        va = value_area(cur["prof"], tick, pct)
        if va is None:
            return
        sessions.append(dict(date=cur["key"], prof=cur["prof"], h=cur["h"], l=cur["l"], c=cur["c"], **va))
        if len(sessions) >= n_narr:
            merged = {}
            for s in sessions[-n_comp:]:
                for px, v in s["prof"].items():
                    merged[px] = merged.get(px, D(0)) + v
            comp = value_area(merged, tick, pct)
        else:
            comp = None

    for b in bars:
        k = key_of(b["t"])
        if k is None:                                   # overnight candle: the cash session (if any) is over
            if cur is not None:
                finalize()
                cur = None
            if not night_open:
                night, night_open = [], True
            night.append(b)
            continue
        if night_open:                                  # the cash session starts: the overnight freezes
            frozen, night_open = overnight_of(night, tick, pct, london, s0), False
        if cur is None or cur["key"] != k:
            if cur is not None:
                finalize()
            cur = {"key": k, "prof": {}, "h": b["h"], "l": b["l"], "c": b["c"], "closes": [], "bars": []}
        add_profile(cur["prof"], b)
        cur["h"], cur["l"], cur["c"] = max(cur["h"], b["h"]), min(cur["l"], b["l"]), b["c"]
        cur["closes"].append(b["c"])
        cur["bars"].append(b)
        closes.append(b["c"])
        auction = classify(closes, comp, accept, auction)

    # what the state's latest candle (forming, or just closed) has already done in the engine
    fk = key_of(forming_time) if forming_time else None
    if cur is not None and (not in_cash or (fk is not None and fk != cur["key"])):
        finalize()                                      # an overnight candle, or a new day's first candle, ended it
        cur = None
    if in_cash and night_open:
        frozen, night_open = overnight_of(night, tick, pct, london, s0), False
    if not in_cash and not night_open:
        night, night_open = [], True                    # the overnight candle that ended the session restarted it
    shifts = [shift_of(sessions[i - 1], sessions[i], strict) for i in range(1, len(sessions))]
    window = shifts[-(n_narr - 1):] if n_narr > 1 else []
    up, dn = window.count("Bullish"), window.count("Bearish")
    narrative = "Bullish" if up > dn else "Bearish" if dn > up else "Neutral"
    final = narrative if comp is None else "Bullish" if auction == "Above" else "Bearish" if auction == "Below" else narrative
    if in_cash:
        overnight = [frozen]
    else:                                               # developing overnight: the newest overnight candle may still be uncounted
        overnight = [overnight_of(night, tick, pct, london, s0)]
        if night:
            settled = overnight_of(night[:-1], tick, pct, london, s0)
            overnight.append(settled)
            # the engine adds the newest candle to the overnight profile when the next one starts, but its high / low
            # (and London's) count at once: a new overnight high is a fact as soon as it trades
            full, part = overnight[0], settled[0]
            if part is not None and full[0] is not None:
                overnight.append((dict(part, high=full[0]["high"], low=full[0]["low"]), full[1]))
    return {"sessions": sessions, "shifts": shifts, "last_shift": shifts[-1] if shifts else "Neutral", "narrative": narrative,
            "comp": comp, "auction": auction, "final": final, "current": cur, "overnight": overnight}


def delta_levels(prof: dict, tick: D, pct: D, price: D, balanced=True):
    """ZoneEngine.DeltaLevels: the largest |ask - bid| above and below price (outside today's value when balanced)."""
    va = value_area({px: b + a for px, (b, a) in prof.items()}, tick, pct)
    if va is None:
        return []
    best_a = best_b = D(0)
    pa = pb = None
    for px in sorted(prof):
        b, a = prof[px]
        d = abs(a - b)
        if balanced and va["val"] <= px <= va["vah"]:
            continue
        if px > price and d > best_a:
            best_a, pa = d, px
        if px < price and d > best_b:
            best_b, pb = d, px
    return ([(pa, "Short")] if best_a > 0 else []) + ([(pb, "Long")] if best_b > 0 else [])


def swing_level(bars, extra=0):
    """MarketMap.SwingDeltaLevel over today's candles (extra: candles the engine also holds that set no new extreme):
    the leg between the session high and low (the last candle to reach each), and its largest |delta| price."""
    if len(bars) + extra < 3:
        return None
    ih = il = 0
    for i, b in enumerate(bars):
        if b["h"] >= bars[ih]["h"]:
            ih = i
        if b["l"] <= bars[il]["l"]:
            il = i
    a, z = min(ih, il), max(ih, il)
    if z - a < 1:
        return None
    prof = {}
    for b in bars[a:z + 1]:
        add_profile(prof, b, split=True)
    best, best_px = D(0), None
    for px in sorted(prof):
        d = prof[px][1] - prof[px][0]
        if abs(d) > abs(best):
            best, best_px = d, px
    if best == 0:
        return None
    return {"swing": "up" if il < ih else "down", "to": bars[z]["t"], "swing_low": bars[il]["l"], "swing_high": bars[ih]["h"],
            "price": best_px, "delta_at_price": best}


# ------------------------------------------------------------------ the check
def same(a, b) -> bool:
    try:
        return a is not None and b is not None and abs(D(str(a)) - D(str(b))) <= D("0.005")
    except Exception:  # noqa: BLE001
        return False


def iso(t) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def check_cards(bars, cards, tick: D, pct: D, rth, res) -> None:
    """Every candle on the bridge against the bar files at single-tick resolution: OHLC, each footprint cell on the card's
    rows, and at its close the session's VWAP and its deviation, developing value and CVD (accumulated here from the open)."""
    want = {str(c.get("time"))[:19]: c for c in cards}
    days = {}
    for b in bars:
        if rth[0] <= b["t"].time() < rth[1]:
            days.setdefault(b["t"].date(), []).append(b)
    n = cells = 0
    bad = {"footprint": [], "session": []}
    for day in sorted(days):
        if not any(iso(b["t"]) in want for b in days[day]):
            continue
        prof, pv, v, pv2, cvd = {}, D(0), D(0), D(0), D(0)
        for b in days[day]:
            for px, (bid, ask) in b["lv"].items():
                q = bid + ask
                prof[px] = prof.get(px, D(0)) + q
                pv += px * q; v += q; pv2 += px * px * q
            c = want.get(iso(b["t"]))
            flow = not (c or {}).get("order_flow")
            if flow:
                cvd += sum((a - x for x, a in b["lv"].values()), D(0))
            if c is None:
                continue
            n += 1
            hhmm, bar, ctx = f"{b['t']:%m-%d %H:%M}", c["bar"], c.get("context") or {}
            if not all(same(bar[k], b[k[0]]) for k in ("open", "high", "low", "close")):
                bad["footprint"].append(f"{hhmm} O/H/L/C {bar['open']}/{bar['high']}/{bar['low']}/{bar['close']} vs {b['o']}/{b['h']}/{b['l']}/{b['c']}")
            L = c.get("footprint_ladder") or c.get("volume_by_price")
            if L:
                g = int(L.get("ticks_per_row") or 1)
                exp = {}
                for px, (bid, ask) in b["lv"].items():
                    k = int((px / tick).to_integral_value()) // g
                    x = exp.setdefault(k, [D(0), D(0)])
                    x[0] += bid; x[1] += ask
                got = {int(round(float(r[0]) / float(tick))) // g: r for r in L.get("rows_high_to_low") or []}
                if set(exp) != set(got):
                    bad["footprint"].append(f"{hhmm} {len(got)} rows on the card, {len(exp)} in the file")
                else:
                    cells += 2 * len(exp) if flow else len(exp)
                    for k, (bid, ask) in exp.items():
                        r = got[k]
                        ok = abs(D(str(r[1])) - bid) < D("0.02") and abs(D(str(r[2])) - ask) < D("0.02") if flow and len(r) > 2 \
                            else abs(D(str(r[1])) - bid - ask) < D("0.05")
                        if not ok:
                            bad["footprint"].append(f"{hhmm} row {r[0]}: {r[1:3]} vs {bid}/{ask}")
                            break
            if v > 0 and ctx.get("vwap"):
                w = pv / v
                sd = max(D(0), pv2 / v - w * w).sqrt()
                if abs(D(str(ctx["vwap"])) - w) > D("0.011") or abs(D(str(ctx.get("vwap_sd") or 0)) - sd) > D("0.011"):
                    bad["session"].append(f"{hhmm} VWAP {ctx['vwap']} ± {ctx.get('vwap_sd')} vs {w:.2f} ± {sd:.2f}")
                va = value_area(prof, tick, pct)
                if va and ctx.get("developing_poc") and not all(same(ctx.get(f"developing_{k}"), va[k]) for k in ("poc", "vah", "val")):
                    bad["session"].append(f"{hhmm} value {ctx.get('developing_poc')}/{ctx.get('developing_vah')}/{ctx.get('developing_val')} vs {va['poc']}/{va['vah']}/{va['val']}")
            if flow and ctx.get("session_cumulative_delta") is not None and abs(D(str(ctx["session_cumulative_delta"])) - cvd) > D("0.5"):
                bad["session"].append(f"{hhmm} CVD {ctx['session_cumulative_delta']} vs {cvd}")
    if not n:
        res("skip", "footprint cells", "no candle on the bridge is in the bar files yet")
        return
    f, s = bad["footprint"], bad["session"]
    res("FAIL" if f else "ok", "footprint cells", f"{cells} bid / ask cells and the prices of {n} candles = the bar files" + (f"; {len(f)} wrong: {' | '.join(f[:3])}" if f else ""))
    res("FAIL" if s else "ok", "at each close", f"VWAP ± σ, developing value and CVD at the close of {n} candles recomputed tick by tick" + (f"; {len(s)} wrong: {' | '.join(s[:3])}" if s else ""))


def check_levels(state: dict, res, find_nodes=None, cards=None) -> None:
    feed = state.get("feed") or {}
    hf, cf = feed.get("history_file") or "", feed.get("cache_file") or ""
    if not (hf or cf):
        res("skip", "levels", "the bridge does not name its bar files (fabio-live does; ATAS does not)")
        return
    missing = [f for f in (hf, cf) if f and not os.path.exists(f)]
    if hf in missing:
        res("skip", "levels", f"bar file not on this computer: {hf} (run the check on the computer running Laya)")
        return
    p = params(feed.get("engine_settings") or "")
    if p["rthonly"].lower() != "true":
        res("skip", "levels", "RthOnly=false: the levels are checked for cash-session profiles only")
        return
    tick = D(str(feed.get("tick_size") or "0.25"))
    rth_s = (feed.get("rth") or "09:30-16:00").split("-")
    rth = (tod(rth_s[0]), tod(rth_s[1]))
    cutoff = dt.date.fromisoformat(feed.get("history_from") or "1970-01-01")
    bars, note = merge(read_bars(hf, cutoff) if hf else None, read_bars(cf, cutoff) if cf and cf not in missing else None, tick)
    ft = state.get("last_bar_exchange_time")
    forming = dt.datetime.strptime(str(ft)[:19], "%Y-%m-%dT%H:%M:%S") if ft else None
    n_engine = feed.get("history_bars")
    files = f"{Path(hf).name if hf else '-'} + {Path(cf).name if cf else '-'}"
    if isinstance(n_engine, int):
        extra = bars[n_engine:]
        if len(bars) < n_engine or (extra and not (forming and all(b["t"] >= forming for b in extra))):
            res("FAIL", "history", f"the bar files give {len(bars)} candles, the engine holds {n_engine} ({files}"
                + (f"; {note}" if note else "") + "). If the history file was refreshed while fabio-live runs, restart it")
            return
        bars = bars[:n_engine]                          # candles that closed after the state was read
    res("ok", "history", f"{len(bars)} candles from the bar files = the engine's" + (f"; {note}" if note else "") + f" ({files})"
        + (f"; last {iso(bars[-1]['t'])}" if bars else ""))

    if cards:
        check_cards(bars, cards, tick, D(p["valueareapct"]), rth, res)

    in_cash = bool(state.get("in_cash_session"))
    r = replay(bars, tick, rth, p, in_cash, forming)
    ss = r["sessions"]
    if not ss:
        ok = not state.get("prior_session") and not state.get("ready")
        res("ok" if ok else "FAIL", "prior session", "no finished cash session in the bar files yet" + ("" if ok else "; the bridge shows one"))
        return
    prior, pct = ss[-1], D(p["valueareapct"])
    ps = state.get("prior_session") or {}
    got = [ps.get(k) for k in ("poc", "vah", "val", "high", "low", "close")]
    exp = [prior["poc"], prior["vah"], prior["val"], prior["h"], prior["l"], prior["c"]]
    ok = all(same(a, b) for a, b in zip(got, exp))
    res("ok" if ok else "FAIL", "prior session", f"{prior['date']}: POC {exp[0]} VAH {exp[1]} VAL {exp[2]}, high {exp[3]} low {exp[4]} close {exp[5]}"
        + ("" if ok else "; the bridge says POC {} VAH {} VAL {} high {} low {} close {}".format(*got)))

    mm = state.get("market_map") or {}
    want = []
    for i in range(max(0, len(ss) - 6), len(ss)):
        s = ss[i]
        sh = "" if i == 0 else {"Bullish": "higher", "Bearish": "lower"}.get(r["shifts"][i - 1], "overlapping")
        want.append((s["date"].isoformat(), s["poc"], s["vah"], s["val"], s["h"], s["l"], sh))
    have = [(v.get("session"), v.get("poc"), v.get("vah"), v.get("val"), v.get("high"), v.get("low"), v.get("value_vs_previous"))
            for v in mm.get("value_history") or []]
    ok = len(want) == len(have) and all(w[0] == h[0] and w[6] == h[6] and all(same(a, b) for a, b in zip(w[1:6], h[1:6])) for w, h in zip(want, have))
    res("ok" if ok else "FAIL", "value ladder", f"{len(want)} sessions' value: " + ", ".join(f"{w[0][5:]} {w[6] or 'first'}" for w in want)
        + ("" if ok else "; the bridge: " + ", ".join(f"{h[0]} {h[6]} POC {h[1]} VAH {h[2]} VAL {h[3]}" for h in have)))

    comp, cj = r["comp"], state.get("composition_3_month")
    if comp is None:
        res("ok" if not cj else "FAIL", "composition", f"none yet ({len(ss)} sessions; it needs {p['narrativesessions']})" + ("" if not cj else "; the bridge shows one"))
    else:
        ok = bool(cj) and all(same(cj.get(k), comp[k]) for k in ("poc", "vah", "val"))
        res("ok" if ok else "FAIL", "composition", f"last {min(len(ss), int(p['compositionsessions']))} sessions: POC {comp['poc']} VAH {comp['vah']} VAL {comp['val']}"
            + ("" if ok else f"; the bridge says {cj}"))

    b = state.get("bias") or {}
    got = (b.get("last_value_shift"), b.get("narrative_5_sessions"), b.get("vs_3_month_value"), b.get("final"))
    exp = (r["last_shift"], r["narrative"], r["auction"], r["final"])
    res("ok" if got == exp else "FAIL", "bias", "last shift {}, narrative {}, vs 3-month value {} -> {}".format(*exp)
        + ("" if got == exp else "; the bridge says {}, {}, {} -> {}".format(*got)))

    oj, lj = mm.get("overnight"), mm.get("london")
    match = None
    for onl, lon in r["overnight"]:
        ok_o = (onl is None and not oj) or (onl is not None and bool(oj) and all(same(oj.get(k), onl[k]) for k in ("poc", "vah", "val", "high", "low")))
        ok_l = (lon is None and not lj) or (lon is not None and bool(lj) and same(lj.get("high"), lon[0]) and same(lj.get("low"), lon[1]))
        if ok_o and ok_l:
            match = (onl, lon)
            break
    onl, lon = match or r["overnight"][0]
    what = (f"POC {onl['poc']} VAH {onl['vah']} VAL {onl['val']}, high {onl['high']} low {onl['low']}" if onl else "no overnight volume") \
        + (f"; London high {lon[0]} low {lon[1]}" if lon else "; no London candles")
    res("ok" if match else "FAIL", "overnight", ("frozen at the open: " if in_cash else "developing: ") + what
        + ("" if match else f"; the bridge says {oj} / London {lj}"))

    cur = r["current"]
    loc = "Inside"
    if in_cash and cur is not None:
        n = max(1, int(p["acceptancebars"]))
        last = cur["closes"][-n:]
        if len(cur["closes"]) >= n and all(c > prior["vah"] for c in last):
            loc = "AcceptedAbove"
        elif len(cur["closes"]) >= n and all(c < prior["val"] for c in last):
            loc = "AcceptedBelow"
    got = state.get("location_vs_prior_value")
    res("ok" if got == loc else "FAIL", "location", (f"today's closes vs the prior value: {loc}" if in_cash and cur is not None
                                                     else f"{loc} (no closed cash candle today)") + ("" if got == loc else f"; the bridge says {got}"))

    if in_cash:
        today = cur["bars"] if cur is not None else []
        price = D(str(state.get("last_price") or 0))
        prof = {}
        for bb in today:
            add_profile(prof, bb, split=True)
        exp = delta_levels(prof, tick, pct, price, p["deltamode"].lower() != "swing")
        got = [(z.get("price"), z.get("trade_side")) for z in mm.get("delta_levels_today") or []]
        ok = len(exp) == len(got) and all(same(a[0], g[0]) and a[1] == g[1] for a, g in zip(exp, got))
        res("ok" if ok else "FAIL", "delta levels", (", ".join(f"{s} {px}" for px, s in exp) or "none")
            + f" (largest |delta| {'outside' if p['deltamode'].lower() != 'swing' else 'anywhere in'} today's value; price {price})"
            + ("" if ok else f"; the bridge says {', '.join(f'{s} {px}' for px, s in got) or 'none'}"))

        sw = mm.get("swing_delta_level")
        open_bar = forming is not None and (not today or forming > today[-1]["t"])     # the engine also holds a forming candle
        if sw and open_bar and str(sw.get("to", ""))[:19] == iso(forming):
            res("skip", "swing level", "today's high or low is in the forming candle (checked once it closes)")
        else:
            cands = [swing_level(today)] + ([swing_level(today, 1)] if open_bar else [])

            def fits(e):
                if e is None:
                    return not sw
                return bool(sw) and sw.get("swing") == e["swing"] and str(sw.get("to", ""))[:19] == iso(e["to"]) and same(sw.get("price"), e["price"]) \
                    and same(sw.get("swing_low"), e["swing_low"]) and same(sw.get("swing_high"), e["swing_high"]) \
                    and abs(D(str(sw.get("delta_at_price") or 0)) - e["delta_at_price"]) <= D("0.006")
            ok = any(fits(c) for c in cands)
            e = next((c for c in cands if fits(c)), cands[0])
            res("ok" if ok else "FAIL", "swing level", (f"{e['swing']} leg {e['swing_low']}-{e['swing_high']}: delta level {e['price']} ({e['delta_at_price']:+})"
                                                       if e else "no swing leg yet") + ("" if ok else f"; the bridge says {sw}"))
    else:
        ok = not mm.get("delta_levels_today") and not mm.get("swing_delta_level")
        res("ok" if ok else "FAIL", "delta levels", "none outside the cash session" + ("" if ok else "; the bridge shows some"))

    if find_nodes is not None:
        exp = [(px, k) for px, k, _ in find_nodes({float(px): v for px, v in prior["prof"].items()}, float(tick))]
        got = [(round(float(x["price"]), 2), x["kind"]) for x in mm.get("volume_nodes_prior_session") or []]
        res("ok" if exp == got else "FAIL", "prior nodes", f"{prior['date']}: " + (", ".join(f"{k} {px:.10g}" for px, k in exp) or "none")
            + ("" if exp == got else f"; the bridge says {', '.join(f'{k} {px:.10g}' for px, k in got) or 'none'}"))

    if in_cash:
        sides = {"Inside": {"Vah": "Short", "Val": "Long", "Poc": "None"}, "AcceptedAbove": {"Poc": "Long", "Vah": "None", "Val": "None"},
                 "AcceptedBelow": {"Poc": "Short", "Vah": "None", "Val": "None"}}[loc]
        want = {(k, prior[k.lower()], s) for k, s in sides.items()}
        if comp is not None and p["usecompositionzones"].lower() == "true":
            want |= {"Inside": {("CompVah", comp["vah"], "Short"), ("CompVal", comp["val"], "Long")},
                     "Above": {("CompVah", comp["vah"], "Long")}, "Below": {("CompVal", comp["val"], "Short")}}[r["auction"]]
        have = {(z.get("kind"), D(str(z.get("price"))), z.get("trade_side")) for z in state.get("zones") or []
                if z.get("kind") in ("Vah", "Val", "Poc", "CompVah", "CompVal")}

        def norm(s):
            return {(k, D(px).normalize(), sd) for k, px, sd in s}
        ok = norm(want) == norm(have)
        res("ok" if ok else "FAIL", "zones", f"{len(want)} prior-value{' / 3-month' if len(want) > 3 else ''} zones for {loc}"
            + ("" if p["usecompositionzones"].lower() == "true" else " (3-month zones off in the settings)")
            + ("" if ok else f"; missing {sorted(norm(want) - norm(have))}, unexpected {sorted(norm(have) - norm(want))}"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Recompute the levels Laya trades from and compare them with the bridge")
    ap.add_argument("--bridge", default=os.environ.get("FABIO_BRIDGE_URL", "http://localhost:8766"))
    ap.add_argument("--token", default=os.environ.get("FABIO_BRIDGE_TOKEN", ""))
    a = ap.parse_args()
    req = urllib.request.Request(a.bridge.rstrip("/") + "/state")
    if a.token:
        req.add_header("X-Bridge-Token", a.token)
    with urllib.request.urlopen(req, timeout=10) as r:
        state = json.loads(r.read().decode("utf-8"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_chart import find_nodes  # noqa: E402
    fails = []

    def res(s, t, d):
        print(f"  {s:<5} {t:<14} {d}", flush=True)
        if s == "FAIL":
            fails.append(t)
    check_levels(state, res, find_nodes)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
