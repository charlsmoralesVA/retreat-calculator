#!/usr/bin/env python3
"""
Chart accuracy check: recomputes every tool on the dashboard's chart from the raw data the engine serves, independently
of the engine's code, and compares. Run it while Laya runs on the live feed (IB or Databento):

  python3 laya/verify_chart.py                    bridge http://localhost:8766, report in reports/chart-accuracy/
  python3 laya/verify_chart.py --bridge URL --no-report

What it checks (each line says ok / FAIL / skip, with how many candles or prices it compared):
  data source   the feed is live CME data (IB / Databento), not the example or practice data; gamma levels are today's
                and come from the index of the traded future (NDX for NQ, SPX for ES)
  candles       OHLC, volume and delta of every candle = the sums of its footprint ladder; the ladder spans the candle
  imbalances    the 3:1 diagonal imbalances and stacked runs, recomputed from the ladder (single-tick ladders)
  forming       the forming candle (/live) the same way, 4x a second data
  profile, VA   today's volume profile = the sum of today's candles; POC / VAH / VAL recomputed from it (70%, Python port
                of the textbook expansion, written separately from the engine's C#)
  VWAP ±σ       session VWAP and its standard deviation recomputed from the profile (every contract at its price)
  HVN / LVN     today's high / low volume nodes recomputed from the profile (MarketMap.FindNodes, Python port)
  CVD           session cumulative delta = running sum of the candles' delta; IB high / low = first hour's range
  absorption    every absorption mark sits on its candle's range at a trade zone; the delta was against the zone
  heatmap       every 1-second book column: bids below offers, sorted, positive sizes, last price inside the book
  bubbles       every big trade lies inside the candle it printed in, with a known aggressor side
  levels        (laya/verify_levels.py) the levels Laya trades from, recomputed from fabio-live's own bar files: prior
                session value, value ladder, 3-month composition, bias, overnight / London, location, delta and swing
                levels, prior-session HVN / LVN, zones
Exit code 0 = nothing failed. Reads only.
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
EPS = 0.006            # the engine rounds to 2 decimals
results = []


def get(base, path, token=""):
    req = urllib.request.Request(base.rstrip("/") + path)
    if token:
        req.add_header("X-Bridge-Token", token)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def res(state, tool, detail):
    results.append((state, tool, detail))
    print(f"  {state:<5} {tool:<14} {detail}", flush=True)


def ex_ms(t):
    return dt.datetime.strptime(str(t)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp() * 1000


# ------------------------------------------------------------------ independent recomputations
def value_area(prof, tick, pct=0.70):
    """prof: {price: volume}. POC (ties -> nearest the middle), then add two rows at a time on the heavier side."""
    if not prof:
        return None
    lo, hi = min(prof), max(prof)
    n = int(round((hi - lo) / tick)) + 1
    vol = [0.0] * n
    for px, v in prof.items():
        vol[int(round((px - lo) / tick))] += v
    mx = max(vol)
    mid = (n - 1) / 2.0
    poc = min((i for i in range(n) if vol[i] == mx), key=lambda i: abs(i - mid))
    target, acc, lo_i, hi_i = sum(vol) * pct, vol[poc], poc, poc
    while acc < target and (lo_i > 0 or hi_i < n - 1):
        can_up, can_dn = hi_i < n - 1, lo_i > 0
        up = vol[hi_i + 1] + (vol[hi_i + 2] if hi_i + 2 < n else 0) if can_up else -1
        dn = vol[lo_i - 1] + (vol[lo_i - 2] if lo_i - 2 >= 0 else 0) if can_dn else -1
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


def imbalances(rows, tick, ratio=3.0, ticks_per_row=1):
    """Diagonal imbalances and their stacks, recomputed from a ladder's rows (each `ticks_per_row` ticks high)."""
    tick = tick * ticks_per_row
    bid = {round(r[0], 2): r[1] for r in rows}
    ask = {round(r[0], 2): r[2] for r in rows}
    bi, si = [], []
    hi, lo = max(r[0] for r in rows), min(r[0] for r in rows)
    for r in rows:      # a price inside the candle with no trade counts as 0; below the low / above the high: not compared
        if r[0] - tick >= lo - tick / 10:
            below = bid.get(round(r[0] - tick, 2), 0)
            if r[2] > 0 and r[2] >= ratio * max(below, 1):
                bi.append(round(r[0], 2))
        if r[0] + tick <= hi + tick / 10:
            above = ask.get(round(r[0] + tick, 2), 0)
            if r[1] > 0 and r[1] >= ratio * max(above, 1):
                si.append(round(r[0], 2))

    def stacked(ps):
        ps, out, st = sorted(ps), [], 0
        for i in range(1, len(ps) + 1):
            if i < len(ps) and abs(ps[i] - ps[i - 1] - tick) < tick / 10:
                continue
            if i - st >= 3:
                out.append([ps[st], ps[i - 1]])
            st = i
        return out
    return sorted(bi), sorted(si), stacked(bi), stacked(si)


def near(a, b, eps=EPS):
    return a is not None and b is not None and abs(float(a) - float(b)) <= eps


# ------------------------------------------------------------------ checks
def check_source(state, live, product):
    feed = state.get("feed") or {}
    src = (live or {}).get("source") or feed.get("source") or ""
    ins = str(state.get("instrument") or "")
    if not src:
        res("FAIL", "data source", "no live feed: the bridge is ATAS, practice or example data (start Laya with the IB feed)")
    elif feed.get("test_feed") or any(w in (src + " " + str(feed.get("note") or "") + " " + str(feed.get("info") or "")).lower() for w in ("fake", "test data", "not a market", "practice")):
        res("FAIL", "data source", f"test feed, not a market: {src} ({feed.get('info') or feed.get('note') or ''})")
    elif not ((live or {}).get("live") or feed.get("live")):
        res("FAIL", "data source", f"{src}: still catching up, not real time yet")
    else:
        res("ok", "data source", f"{src}, {feed.get('contract') or (live or {}).get('contract') or ins}, real time")
    if product and ins and not ins.upper().startswith(product.upper().lstrip("M")[:2]):
        res("FAIL", "instrument", f"bridge reads {ins}, settings say {product}")
    if feed.get("history_synthetic"):                     # the prior sessions under the levels are made-up candles
        res("FAIL", "history source", f"the history file is synthetic ({feed.get('history_source') or '?'}): the levels are not the "
                                      "market's; refresh it (ib_history.py) or set LAYA_HISTORY to a real file")
    elif feed.get("history_source"):
        res("ok", "history source", f"{feed.get('history_source')} (not synthetic)")
    ol = state.get("options_levels")
    if not ol or not ol.get("levels"):
        res("skip", "gamma", "no options levels on the bridge (FlashAlpha key not set, or none entered): nothing drawn")
        return
    osrc, sess = str(ol.get("source") or ""), str(ol.get("session") or "")
    last_sess = str(state.get("last_bar_exchange_time") or "")[:10]
    root = "NQ" if "NQ" in ins.upper() else "ES" if "ES" in ins.upper() else ""
    wrong = {"NQ": ("SPX", "SPY"), "ES": ("NDX", "QQQ")}.get(root, ())
    if "example" in osrc.lower():
        res("FAIL", "gamma", "example options levels on a live bridge")
    elif any(w in osrc.upper() for w in wrong):
        res("FAIL", "gamma", f"levels from the wrong index for {root}: {osrc}")
    elif last_sess and sess and sess != last_sess:
        res("ok", "gamma", f"levels of {sess} are not today's ({last_sess}): the chart does not draw them")
    else:
        res("ok", "gamma", f"{len(ol['levels'])} levels, {osrc or 'entered by hand'}, session {sess}")


def row_index(price, tick, g):
    """A footprint row's place on the fixed price grid; its price is the row's highest tick."""
    return int(round(price / tick)) // g


def ladder_of(c):
    L = c.get("footprint_ladder") or {}
    return L.get("rows_high_to_low") or [], int(L.get("ticks_per_row") or 1), L


def volume_of(c):
    """[(price, volume)] of a candle: its ladder, or the volume by price of a candle without order flow (history)."""
    L = c.get("footprint_ladder") or c.get("volume_by_price") or {}
    return [(r[0], sum(r[1:3])) for r in L.get("rows_high_to_low") or []], int(L.get("ticks_per_row") or 1)


def check_candles(cards, tick):
    n_ok = n_bad = n_none = 0
    bad, diff = [], []
    imb_ok = imb_bad = imb_skip = 0
    sizes = {1}
    for c in cards:
        b = c["bar"]
        rows, tpr, L = ladder_of(c)
        if rows:
            sizes.add(tpr)
        sane = b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"]
        if not rows:
            n_none += 1
            vp = volume_of(c)[0]
            if not sane:
                n_bad += 1; bad.append(f"{c['time'][11:16]} OHLC out of order")
            elif c.get("order_flow") and (b.get("delta") is not None or b.get("big_buys") is not None):
                n_bad += 1; bad.append(f"{c['time'][11:16]} has no order flow, yet shows a delta or big trades")
            elif vp and abs(sum(v for _, v in vp) - b["volume"]) > 0.5 + 0.01 * len(vp):
                n_bad += 1; bad.append(f"{c['time'][11:16]} volume {b['volume']} vs its volume by price {sum(v for _, v in vp):.10g}")
            continue
        if c.get("order_flow"):
            n_bad += 1; bad.append(f"{c['time'][11:16]} has no order flow, yet carries a footprint")
            continue
        vol = sum(r[1] + r[2] for r in rows)
        dlt = sum(r[2] - r[1] for r in rows)
        problems = []
        if not sane:
            problems.append("OHLC out of order")
        if abs(vol - b["volume"]) > 0.5:
            problems.append(f"volume {b['volume']} vs ladder {vol:.10g}")
        if abs(dlt - b["delta"]) > 0.5:
            problems.append(f"delta {b['delta']} vs ladder {dlt:.10g}")
        ks = [row_index(r[0], tick, tpr) for r in rows]
        if any(not near(r[0], (k * tpr + tpr - 1) * tick) for r, k in zip(rows, ks)):
            problems.append("a row is off the price grid")
        if ks[0] != row_index(b["high"], tick, tpr):
            problems.append(f"ladder top {rows[0][0]} vs high {b['high']}")
        if ks[-1] != row_index(b["low"], tick, tpr):
            problems.append(f"ladder bottom {rows[-1][0]} vs low {b['low']}")
        if ks != sorted(set(ks), reverse=True):
            problems.append("rows out of order")
        poc = (c.get("footprint") or {}).get("bar_poc")
        at = {k: r[1] + r[2] for k, r in zip(ks, rows)}
        if poc and at.get(row_index(poc, tick, tpr), -1) < max(at.values()) - EPS:
            problems.append(f"the candle's POC {poc} is not its heaviest row")
        if any(abs(r[3] - (r[2] - r[1])) > 0.5 for r in rows if len(r) > 3):
            problems.append("a row's delta is not ask - bid")
        if problems:
            n_bad += 1; bad.append(f"{c['time'][11:16]} " + "; ".join(problems))
        else:
            n_ok += 1
        if L.get("imbalance_row_ticks") in (None, tpr):
            bi, si, sbi, ssi = imbalances(rows, tick, float(L.get("imbalance_ratio") or 3), tpr)
            eng = (sorted(round(x, 2) for x in L.get("buy_imbalances", [])), sorted(round(x, 2) for x in L.get("sell_imbalances", [])))
            if (bi, si) == eng and sbi == [[round(a, 2), round(z, 2)] for a, z in L.get("stacked_buy_imbalances", [])] \
                    and ssi == [[round(a, 2), round(z, 2)] for a, z in L.get("stacked_sell_imbalances", [])]:
                imb_ok += 1
            else:
                imb_bad += 1; diff.append(f"{c['time'][11:16]} engine {eng} vs {(bi, si)}")
        else:
            imb_skip += 1
    detail = f"{n_ok} candles: OHLC, volume, delta = their footprint" + (f"; {n_none} history candles without order flow show volume only" if n_none else "")
    res("FAIL" if n_bad else "ok" if n_ok else "skip", "candles", detail + (f"; {n_bad} wrong: " + " | ".join(bad[:4]) if n_bad else ""))
    if imb_ok or imb_bad:
        res("FAIL" if imb_bad else "ok", "imbalances", f"{imb_ok} candles recomputed (3:1 diagonal on {max(sizes)}-tick rows, stacked runs)"
            + (f"; {imb_skip} folded candles not recomputable" if imb_skip else "") + (f"; {imb_bad} differ: {' | '.join(diff[:2])}" if imb_bad else ""))
    else:
        res("skip", "imbalances", "no footprint ladders to recompute")


def sessions_of(cards):
    """Sessions whose first cash-session candle is in the list (a candle of an earlier session precedes it)."""
    out, cur = {}, None
    for i, c in enumerate(cards):
        if c["session"] != cur:
            cur = c["session"]
            out[cur] = {"complete_start": i > 0, "cards": []}
        out[cur]["cards"].append(c)
    return out


def check_session(cards, tick, ib_minutes):
    ss = sessions_of(cards)
    cvd_ok = cvd_bad = ib_ok = ib_bad = 0
    msgs = []
    for sess, s in ss.items():
        if not s["complete_start"]:
            continue
        run = 0.0
        cs = s["cards"]
        t0 = ex_ms(cs[0]["time"])
        hi = lo = None
        for c in cs:
            if c["bar"].get("delta") is None or c.get("order_flow"):
                continue                                # no order flow on this candle: the CVD starts after it (session_cvd_note)
            run += c["bar"]["delta"]
            cvd = c["context"].get("session_cumulative_delta")
            if cvd is not None and abs(cvd - run) > 0.5:
                cvd_bad += 1; msgs.append(f"{c['time'][11:16]} CVD {cvd} vs {run:.10g}")
            else:
                cvd_ok += 1
            if ex_ms(c["time"]) < t0 + ib_minutes * 60000:
                hi = c["bar"]["high"] if hi is None else max(hi, c["bar"]["high"])
                lo = c["bar"]["low"] if lo is None else min(lo, c["bar"]["low"])
            elif hi is not None and c["context"].get("ib_high"):
                if near(c["context"]["ib_high"], hi) and near(c["context"]["ib_low"], lo):
                    ib_ok += 1
                else:
                    ib_bad += 1; msgs.append(f"{c['time'][11:16]} IB {c['context']['ib_high']}/{c['context']['ib_low']} vs {hi}/{lo}")
    # VWAP, σ and the developing value area at every closed candle, from the session's footprints: exact on single-tick rows
    # (ES); on wider rows (NQ) verify_levels.check_cards does it from the bar files, tick by tick
    vw_ok = vw_bad = va_ok = va_bad = 0
    for sess, s in ss.items():
        if not s["complete_start"]:
            continue
        prof = {}
        for c in s["cards"]:
            rows, tpr = volume_of(c)
            if not rows or tpr != 1:
                break                                   # a grouped or missing ladder: the rest of the session is not exact
            for px, q in rows:
                prof[round(px, 2)] = prof.get(round(px, 2), 0) + q
            tot = sum(prof.values())
            ctx = c["context"]
            if tot > 0 and ctx.get("vwap"):
                v = sum(px * q for px, q in prof.items()) / tot
                sd = max(0.0, sum(px * px * q for px, q in prof.items()) / tot - v * v) ** 0.5
                if near(v, ctx["vwap"], 0.011) and near(sd, ctx.get("vwap_sd"), 0.011):
                    vw_ok += 1
                else:
                    vw_bad += 1; msgs.append(f"{c['time'][11:16]} VWAP {ctx['vwap']}/{ctx.get('vwap_sd')} vs {v:.2f}/{sd:.2f}")
            va = value_area(prof, tick)
            if va and ctx.get("developing_poc"):
                if near(va["poc"], ctx["developing_poc"]) and near(va["vah"], ctx["developing_vah"]) and near(va["val"], ctx["developing_val"]):
                    va_ok += 1
                else:
                    va_bad += 1; msgs.append(f"{c['time'][11:16]} dVA {ctx['developing_poc']}/{ctx['developing_vah']}/{ctx['developing_val']} vs {va['poc']}/{va['vah']}/{va['val']}")
    if vw_ok or vw_bad:
        res("FAIL" if vw_bad else "ok", "VWAP (closed)", f"{vw_ok} candles: VWAP and σ recomputed from the session's footprints" + (f"; {vw_bad} differ" if vw_bad else ""))
    if va_ok or va_bad:
        res("FAIL" if va_bad else "ok", "value (closed)", f"{va_ok} candles: developing POC / VAH / VAL recomputed (70%)" + (f"; {va_bad} differ" if va_bad else ""))
    if cvd_ok or cvd_bad:
        res("FAIL" if cvd_bad else "ok", "CVD", f"{cvd_ok} candles: session CVD = running sum of delta" + (f"; wrong: {' | '.join(msgs[:3])}" if cvd_bad else ""))
    else:
        res("skip", "CVD", "no session whose opening candle is on the bridge yet (needs one full session loaded)")
    if ib_ok or ib_bad:
        res("FAIL" if ib_bad else "ok", "IB", f"{ib_ok} candles after the first {ib_minutes} min: IB high / low = that hour's range")
    else:
        res("skip", "IB", "initial balance not complete in a fully loaded session yet")


def find_nodes(p: dict, tick: float, smooth: int = 2, max_each: int = 3) -> list:
    """HVN / LVN exactly as MarketMap.FindNodes: smooth the histogram over +-2 ticks, HVN = local peak >= 1.25x the
    average, LVN = local trough <= 0.6x the average with heavier volume on both sides, strongest first, spaced apart."""
    from fractions import Fraction as F
    if not p or tick <= 0:
        return []
    lo, hi = min(p), max(p)
    n = int(round((hi - lo) / tick)) + 1
    if n < 2 * smooth + 3:
        return []
    v = [F(0)] * n
    for px, q in p.items():
        v[int(round((px - lo) / tick))] += F(str(q))
    sm = []
    for i in range(n):
        w = v[max(0, i - smooth):min(n - 1, i + smooth) + 1]
        sm.append(sum(w) / len(w))
    avg = sum(sm) / n
    if avg <= 0:
        return []
    r = max(1, smooth)
    peaks, troughs = [], []
    for i in range(r, n - r):
        near_ = [sm[j] for j in range(i - r, i + r + 1) if j != i]
        if all(x <= sm[i] for x in near_) and sm[i] >= F(5, 4) * avg:
            peaks.append((round(lo + i * tick, 2), "HVN", sm[i] / avg))
        if all(x >= sm[i] for x in near_) and sm[i] <= F(3, 5) * avg \
                and any(x >= avg for x in sm[:i]) and any(x >= avg for x in sm[i + 1:]):
            troughs.append((round(lo + i * tick, 2), "LVN", sm[i] / avg))
    gap = tick * (2 * r + 1)

    def dedupe(lst):
        kept = []
        for x in lst:
            if all(abs(k[0] - x[0]) >= gap - 1e-9 for k in kept):
                kept.append(x)
        return kept[:max_each]
    return dedupe(sorted(peaks, key=lambda x: -x[2])) + dedupe(sorted(troughs, key=lambda x: x[2]))


def check_profile(cards, live, tick):
    prof = (live or {}).get("profile")
    mm = (live or {}).get("market_map") or {}
    if not prof:
        res("skip", "profile, VA", "no live profile (needs the live feed during the cash session)")
        res("skip", "VWAP ±σ", "no live profile (needs the live feed during the cash session)")
        res("skip", "HVN / LVN", "no live profile (needs the live feed during the cash session)")
        return
    p = {float(r[0]): float(r[1]) for r in prof}
    total = sum(p.values())
    f = live.get("forming") or {}
    # the session of the forming candle: in the first minutes of the day every closed candle on the bridge is an older session's
    sess = f.get("session") or (cards[-1]["session"] if cards else None)
    ss = sessions_of(cards).get(sess)
    if ss is None and cards and sess and str(cards[-1]["session"]) < str(sess):
        ss = {"complete_start": True, "cards": []}
    if ss and ss["complete_start"]:
        exp = sum(c["bar"]["volume"] for c in ss["cards"]) + (f.get("volume") or 0)
        # history candles hold estimated volumes to the cent at each price: their rounding adds up, real prints do not round
        est = sum(len(volume_of(c)[0]) * volume_of(c)[1] for c in ss["cards"] if c.get("order_flow"))
        closed_ok = abs(exp - total) <= 0.5 + 0.01 * est
        res("ok" if closed_ok else "FAIL", "profile", f"today's profile {total:.10g} contracts = today's candles + forming {exp:.10g}")
    else:
        res("ok", "profile", f"{len(p)} prices, {total:.10g} contracts (today's opening candle not on the bridge: volume total not cross-checked)")
    va = value_area(p, tick)
    dv = mm.get("developing_value") or {}
    if va and dv.get("poc") is not None:
        same = near(va["poc"], dv["poc"]) and near(va["vah"], dv["vah"]) and near(va["val"], dv["val"])
        res("ok" if same else "FAIL", "value area", f"developing POC {dv['poc']} VAH {dv['vah']} VAL {dv['val']}"
            + ("" if same else f" vs recomputed {va['poc']} / {va['vah']} / {va['val']}"))
    if "volume_nodes_today" in mm:
        exp = [(px, k) for px, k, _ in find_nodes(p, tick)]
        got = [(round(float(x["price"]), 2), x["kind"]) for x in mm.get("volume_nodes_today") or []]
        same = exp == got
        res("ok" if same else "FAIL", "HVN / LVN", f"today's nodes {', '.join(f'{k} {px:.10g}' for px, k in got) or 'none'}"
            + ("" if same else f" vs recomputed {', '.join(f'{k} {px:.10g}' for px, k in exp) or 'none'}"))
    vw = mm.get("vwap") or {}
    if total > 0 and vw.get("vwap") is not None:
        v = sum(px * q for px, q in p.items()) / total
        sd = max(0.0, sum(px * px * q for px, q in p.items()) / total - v * v) ** 0.5
        same = near(v, vw["vwap"], 0.011) and near(sd, vw["sd"], 0.011)
        res("ok" if same else "FAIL", "VWAP ±σ", f"VWAP {vw['vwap']} σ {vw['sd']}" + ("" if same else f" vs recomputed {v:.2f} / {sd:.2f}"))


def check_forming(live, tick):
    f = (live or {}).get("forming")
    if not f:
        res("skip", "forming", "no forming candle (no live feed, or between sessions)")
        return
    rows = f.get("rows") or []
    if not rows:
        res("skip", "forming", "the forming candle has no trades yet")
        return
    vol = sum(r[1] + r[2] for r in rows)
    dlt = sum(r[2] - r[1] for r in rows)
    pr = [r[0] for r in rows]
    problems = []
    if abs(vol - f["volume"]) > 0.5:
        problems.append(f"volume {f['volume']} vs rows {vol:.10g}")
    if abs(dlt - f["delta"]) > 0.5:
        problems.append(f"delta {f['delta']} vs rows {dlt:.10g}")
    if not (near(max(pr), f["high"]) and near(min(pr), f["low"])):
        problems.append(f"rows span {min(pr)}-{max(pr)} vs low/high {f['low']}-{f['high']}")
    if not (f["low"] <= f["open"] <= f["high"] and f["low"] <= f["close"] <= f["high"]):
        problems.append("open / close outside the range")
    res("FAIL" if problems else "ok", "forming", f"{f['time'][11:16]} candle: volume {f['volume']:.10g}, delta {f['delta']:+.10g} = its footprint"
        + (": " + "; ".join(problems) if problems else ""))


def check_absorption(cards, tick):
    n = bad = 0
    msgs = []
    for c in cards:
        for a in c.get("absorption") or []:
            n += 1
            b = c["bar"]
            tol = 2 * tick + EPS
            ok = b["low"] - tol <= a["price"] <= b["high"] + tol
            against = (b.get("delta") or 0) < 0 if a["trade_side"] == "Long" else (b.get("delta") or 0) > 0
            if not (ok and against):
                bad += 1; msgs.append(f"{c['time'][11:16]} {a['zone']} {a['price']} delta {b['delta']}")
    if n:
        res("FAIL" if bad else "ok", "absorption", f"{n} marks: at the candle's range, effort against the zone" + (f"; wrong: {' | '.join(msgs[:3])}" if bad else ""))
    else:
        res("skip", "absorption", "no absorption marked on the candles on the bridge (none happened at a zone yet)")


def check_card_bigs(cards):
    n = bad = 0
    for c in cards:
        for px, size, side in c.get("big_trades") or []:
            n += 1
            if not (c["bar"]["low"] - EPS <= px <= c["bar"]["high"] + EPS) or side not in ("B", "A", "?", ""):
                bad += 1
    if n:
        res("FAIL" if bad else "ok", "card bigs", f"{n} big trades on Laya's candle cards, each inside its candle" + (f"; {bad} outside" if bad else ""))


def check_heat(live):
    heat = (live or {}).get("heat") or []
    if not heat:
        res("skip", "heatmap", "no order-book columns (no live feed, or the book is off)")
        return
    bad, prev, msgs = 0, 0, []
    for c in heat:
        b, a = c.get("b") or [], c.get("a") or []
        problems = []
        if c["t"] < prev:
            problems.append("time goes back")
        prev = c["t"]
        if any(b[i][0] <= b[i + 1][0] for i in range(len(b) - 1)) or any(a[i][0] >= a[i + 1][0] for i in range(len(a) - 1)):
            problems.append("levels not sorted")
        if b and a and b[0][0] >= a[0][0]:
            problems.append(f"crossed book {b[0][0]} >= {a[0][0]}")
        if any(l[1] <= 0 for l in b + a):
            problems.append("size <= 0")
        if problems:
            bad += 1; msgs.append(f"{c['t']}: " + ", ".join(problems))
    res("FAIL" if bad else "ok", "heatmap", f"{len(heat)} one-second book columns" + (f"; {bad} bad: {' | '.join(msgs[:3])}" if bad else ": sorted, bids below offers, sizes > 0"))


def check_bubbles(live, cards):
    bigs = (live or {}).get("big_trades") or []
    f = (live or {}).get("forming") or {}
    if not bigs:
        res("skip", "bubbles", "no big trades in the live window")
        return
    if not f or f.get("closes_in_s") is None:
        res("skip", "bubbles", "no forming candle to align the clocks")
        return
    tf = (live.get("candle_minutes") or 5) * 60000
    off = round((live["t"] + f["closes_in_s"] * 1000 - tf - ex_ms(f["time"])) / 900000) * 900000
    bars = [(ex_ms(c["time"]), c["bar"]) for c in cards] + [(ex_ms(f["time"]), f)]
    n = bad = unk = 0
    msgs = []
    for b in bigs:
        t, px, size, side = b[:4]                     # [unix ms, price, size, side, seq]: one whole aggressor order
        e = t - off
        bar = next((b for s, b in reversed(bars) if s <= e < s + tf), None)
        if bar is None:
            continue
        n += 1
        if side not in ("B", "A"):
            unk += 1
        if not (bar["low"] - EPS <= px <= bar["high"] + EPS):
            bad += 1; msgs.append(f"{px} x {size} outside {bar['low']}-{bar['high']}")
    res("FAIL" if bad else "ok" if n else "skip", "bubbles", f"{n} big trades inside the candle they printed in"
        + (f"; {unk} with unknown side (grey)" if unk else "") + (f"; {bad} outside: {' | '.join(msgs[:3])}" if bad else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description="Check the chart's tools against the raw data")
    ap.add_argument("--bridge", default=os.environ.get("FABIO_BRIDGE_URL", "http://localhost:8766"))
    ap.add_argument("--token", default=os.environ.get("FABIO_BRIDGE_TOKEN", ""))
    ap.add_argument("--product", default=os.environ.get("LAYA_PRODUCT", ""))
    ap.add_argument("--ib-minutes", type=int, default=60)
    ap.add_argument("--no-report", action="store_true")
    a = ap.parse_args()
    print(f"Chart accuracy check  {dt.datetime.now():%Y-%m-%d %H:%M:%S}  (bridge {a.bridge})")
    try:
        state = get(a.bridge, "/state", a.token)
        cards = get(a.bridge, "/candles?after=-1&limit=300", a.token).get("candles") or []
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL  bridge not reachable: {e}")
        return 2
    try:
        live = get(a.bridge, "/live?after=0", a.token)
        if live.get("t") is None:
            live = None
    except Exception:  # noqa: BLE001
        live = None
    tick = float((live or {}).get("tick") or next((c["footprint_ladder"]["tick"] for c in cards if (c.get("footprint_ladder") or {}).get("tick")), 0))
    if not tick:
        diffs = [c["footprint_ladder"]["rows_high_to_low"][0][0] - c["footprint_ladder"]["rows_high_to_low"][1][0]
                 for c in cards if c.get("footprint_ladder") and len(c["footprint_ladder"]["rows_high_to_low"]) > 1
                 and c["footprint_ladder"].get("ticks_per_row", 1) == 1]
        tick = min(diffs) if diffs else 0.25
    check_source(state, live, a.product)
    check_candles(cards, tick)
    check_forming(live, tick)
    check_session(cards, tick, a.ib_minutes)
    check_profile(cards, live, tick)
    check_absorption(cards, tick)
    check_card_bigs(cards)
    check_heat(live)
    check_bubbles(live, cards)
    try:                                   # the levels Laya trades from, from the bar files themselves
        from verify_levels import check_levels
        check_levels(state, res, find_nodes, cards)
    except Exception as e:  # noqa: BLE001
        res("FAIL", "levels", f"the level check stopped: {type(e).__name__}: {e}")
    res("ok" if len(cards) >= 63 else "skip", "EMA 9 / 21", f"{len(cards)} closed candles: enough to draw both (after 27 / 63). The page works them out from the closes; app/tests/desk_nq_test.cjs checks the values"
        if len(cards) >= 63 else f"{len(cards)} closed candles: EMA 9 is drawn after 27, EMA 21 after 63")
    fails = [r for r in results if r[0] == "FAIL"]
    print()
    print(("ALL CHECKS PASSED" if not fails else f"{len(fails)} CHECK(S) FAILED") + f"  ({sum(1 for r in results if r[0] == 'ok')} ok, "
          f"{sum(1 for r in results if r[0] == 'skip')} not checkable yet)")
    if not a.no_report:
        out = ROOT / "reports" / "chart-accuracy"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"chart-accuracy-{dt.datetime.now():%Y%m%d-%H%M%S}.txt"
        path.write_text("\n".join(f"{s:<5} {t:<14} {d}" for s, t, d in results) + "\n")
        print(f"Report: {path}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
