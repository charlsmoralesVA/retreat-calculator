#!/usr/bin/env python3
"""
Laya's scorecard: how her calls did, from what was recorded live (no Claude call, nothing sent anywhere).

  python3 laya/scorecard.py                          # NQ, from data/live/journal-NQ.jsonl + data/live/NQ.live.bars
  python3 laya/scorecard.py --product ES --days 10   # the last 10 sessions only
  python3 laya/scorecard.py --bracket 15:30          # stop:target in points for grading her alerts (NQ default 15:30)

It grades:
  1. Coverage and speed: candles closed vs candles Laya read, errors, verdict and full-read latency.
  2. Her alerts (alert_long / alert_short): entry at the alerted candle's close; for each, the best move for and
     against her over the next --horizon candles, and whether a fixed stop:target bracket hit the target first. The
     same bracket on every other candle is the baseline, so you can see whether her alerts beat a random entry.
  3. Engine set-ups she approved or rejected: each one's own entry, stop and target played out on the candles that
     followed (stop first when both are touched in one candle). Approved = what she let through; rejected = what her
     veto avoided or missed.
Live bars only (data/live): candles from IB 1-minute history have no Laya reads. This is a record, not a promise;
a few weeks of sessions are needed before the numbers mean much.
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

ROOT = Path(__file__).resolve().parent.parent
BRACKET = {"NQ": (15.0, 30.0), "MNQ": (15.0, 30.0), "ES": (4.0, 8.0), "MES": (4.0, 8.0), "RTY": (3.0, 6.0), "M2K": (3.0, 6.0)}


def read_bars(path: Path):
    head, bars = {}, []
    with open(path, "rt") as f:
        for line in f:
            if line.startswith("#instrument"):
                head = dict(kv.split("=", 1) for kv in line[1:].strip().split(" ") if "=" in kv)
            elif line.startswith("B,"):
                x = line.split("|", 1)[0].split(",")
                bars.append({"time": x[1], "o": float(x[3]), "h": float(x[4]), "l": float(x[5]), "c": float(x[6])})
    bars.sort(key=lambda b: b["time"])
    dedup = {}
    for b in bars:
        dedup[b["time"]] = b
    return head, [dedup[k] for k in sorted(dedup)]


def read_journal(path: Path):
    reviews, setups, decisions = {}, {}, {}
    if not path.exists():
        return reviews, setups, decisions
    for line in open(path, "rt"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        kind, d = e.get("event"), e.get("data") or {}
        if kind == "candle_review" and d.get("bar_time"):
            prev = reviews.get(d["bar_time"])
            if prev is None or prev.get("provisional") or not d.get("provisional"):
                reviews[d["bar_time"]] = d
        elif kind == "setup" and d.get("id"):
            setups[d["id"]] = d
        elif kind in ("decision", "expired") and d.get("id"):
            decisions[d["id"]] = d
    return reviews, setups, decisions


def play(bars, i0, side, entry, stop, target, horizon):
    """From bar i0 on: 'target', 'stop' (first touched; stop if both in one bar) or 'open' with the result in points."""
    sgn = 1 if side == "long" else -1
    for b in bars[i0:i0 + horizon]:
        hit_stop = b["l"] <= stop if sgn > 0 else b["h"] >= stop
        hit_tgt = b["h"] >= target if sgn > 0 else b["l"] <= target
        if hit_stop:
            return "stop", (stop - entry) * sgn
        if hit_tgt:
            return "target", (target - entry) * sgn
    last = bars[min(len(bars), i0 + horizon) - 1]["c"] if i0 < len(bars) else entry
    return "open", (last - entry) * sgn


def excursion(bars, i0, side, entry, horizon):
    seg = bars[i0:i0 + horizon]
    if not seg:
        return 0.0, 0.0
    hi, lo = max(b["h"] for b in seg), min(b["l"] for b in seg)
    return ((hi - entry), (entry - lo)) if side == "long" else ((entry - lo), (hi - entry))


def pct(n, d):
    return f"{100.0 * n / d:.0f} %" if d else "-"


def main() -> int:
    ap = argparse.ArgumentParser(description="Score Laya's live calls from the journal and the recorded candles.")
    ap.add_argument("--product", default="NQ")
    ap.add_argument("--dir", default=str(ROOT / "data" / "live"))
    ap.add_argument("--days", type=int, default=0, help="only the last N sessions (0 = all)")
    ap.add_argument("--horizon", type=int, default=12, help="candles to follow each call (12 x 5 min = 1 hour)")
    ap.add_argument("--bracket", default="", help="stop:target in points for grading alerts (NQ 15:30, ES 4:8)")
    a = ap.parse_args()

    prod = a.product.upper()
    d = Path(a.dir).expanduser()
    bars_path, journal_path = d / f"{prod}.live.bars", d / f"journal-{prod}.jsonl"
    if not bars_path.exists():
        print(f"No live candles yet ({bars_path}). Run Laya on the live feed first (./start-laya.sh --ib).")
        return 1
    head, bars = read_bars(bars_path)
    reviews, setups, decisions = read_journal(journal_path)
    if a.days:
        days = sorted({b["time"][:10] for b in bars})[-a.days:]
        bars = [b for b in bars if b["time"][:10] in days]
    index = {b["time"]: i for i, b in enumerate(bars)}
    stop_pts, tgt_pts = BRACKET.get(prod, (4.0, 8.0))
    if a.bracket:
        stop_pts, tgt_pts = (float(x) for x in a.bracket.split(":"))

    print(f"Laya scorecard - {prod}, {len(bars)} live candles, {bars[0]['time'][:10] if bars else '-'} to "
          f"{bars[-1]['time'][:10] if bars else '-'} ({head.get('minutes', '?')}-minute, {head.get('source', '').replace('_', ' ')})")

    # 1. coverage and speed
    read = [r for t, r in reviews.items() if t in index]
    errors = [r for r in read if r.get("phase") == "error"]
    lat = sorted(float(r["latency_s"]) for r in read if isinstance(r.get("latency_s"), (int, float)))
    vlat = sorted(float(r["verdict_latency_s"]) for r in read if isinstance(r.get("verdict_latency_s"), (int, float)))
    q = lambda xs, p: f"{xs[min(len(xs) - 1, int(p * len(xs)))]:.1f} s" if xs else "-"
    print("\n1. Coverage and speed")
    print(f"   candles read {len(read)} of {len(bars)} ({pct(len(read), len(bars))}), errors / timeouts {len(errors)}")
    print(f"   verdict after the close: median {q(vlat, .5)}, 90th percentile {q(vlat, .9)}")
    print(f"   full read after the close: median {q(lat, .5)}, 90th percentile {q(lat, .9)}")
    acts = {}
    for r in read:
        acts[r.get("action", "?")] = acts.get(r.get("action", "?"), 0) + 1
    print("   actions: " + ", ".join(f"{k} {v}" for k, v in sorted(acts.items(), key=lambda kv: -kv[1])))

    # 2. alerts vs the baseline
    print(f"\n2. Her alerts (entry at the alert candle's close, next {a.horizon} candles, bracket {stop_pts:g} / {tgt_pts:g} points)")
    rows, res = [], {"target": 0, "stop": 0, "open": 0}
    pts = 0.0
    for t, r in sorted(reviews.items()):
        act = r.get("action")
        if act not in ("alert_long", "alert_short") or t not in index:
            continue
        side = "long" if act == "alert_long" else "short"
        i = index[t]
        entry = float(r.get("close", bars[i]["c"]))
        sgn = 1 if side == "long" else -1
        out, p = play(bars, i + 1, side, entry, entry - sgn * stop_pts, entry + sgn * tgt_pts, a.horizon)
        mfe, mae = excursion(bars, i + 1, side, entry, a.horizon)
        res[out] += 1
        pts += p
        rows.append((t, side, entry, out, p, mfe, mae, r.get("model", ""), r.get("confidence", "")))
    base = {"target": 0, "stop": 0, "open": 0}
    for i in range(len(bars) - 1):
        for side in ("long", "short"):
            e = bars[i]["c"]
            sgn = 1 if side == "long" else -1
            base[play(bars, i + 1, side, e, e - sgn * stop_pts, e + sgn * tgt_pts, a.horizon)[0]] += 1
    n = len(rows)
    if n == 0:
        print("   no alerts yet")
    else:
        for t, side, e, out, p, mfe, mae, model, conf in rows[-15:]:
            print(f"   {t}  {side:5s} @ {e:<10g} {out:6s} {p:+7.2f} pts   best {mfe:6.2f} / worst {mae:6.2f}   {model} ({conf}%)")
        decided = res["target"] + res["stop"]
        print(f"   {n} alerts: target first {res['target']}, stop first {res['stop']}, neither {res['open']}; "
              f"hit rate {pct(res['target'], decided)}, total {pts:+.2f} points")
    bd = base["target"] + base["stop"]
    print(f"   baseline (same bracket, every candle, both sides): target first {pct(base['target'], bd)}  "
          f"(break-even for {stop_pts:g}:{tgt_pts:g} is {100 * stop_pts / (stop_pts + tgt_pts):.0f} %)")

    # 3. engine set-ups she decided
    print("\n3. Engine set-ups and her decisions (each set-up's own stop and target)")
    tz = ZoneInfo(head.get("tz", "America/New_York")) if ZoneInfo else None
    groups = {"approved": [], "rejected": [], "expired": []}
    for sid, s in setups.items():
        st = s.get("setup") or {}
        dec = decisions.get(sid, {})
        status = dec.get("status", s.get("status", ""))
        key = "approved" if status == "approved" else "rejected" if status == "rejected" else "expired"
        try:
            created = dt.datetime.fromisoformat(str(s.get("created_utc", "")).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=dt.timezone.utc)
            local = created.astimezone(tz).replace(tzinfo=None) if tz else created.replace(tzinfo=None)
        except ValueError:
            continue
        stamp = local.strftime("%Y-%m-%dT%H:%M:00")
        i0 = next((i for i, b in enumerate(bars) if b["time"] >= stamp), None)
        if i0 is None:
            continue
        side = "long" if str(st.get("side", "")).lower() == "long" else "short"
        entry, stop, target = float(st.get("entry", 0)), float(st.get("stop", 0)), float(st.get("target", 0))
        risk = abs(entry - stop) or 1.0
        out, p = play(bars, i0, side, entry, stop, target, a.horizon * 3)
        groups[key].append((stamp, st.get("model", ""), side, out, p / risk, dec.get("reason", "")))
    for key, label in (("approved", "approved (let through)"), ("rejected", "rejected (her veto)"), ("expired", "not decided in time")):
        g = groups[key]
        if not g:
            print(f"   {label}: none")
            continue
        w = sum(1 for x in g if x[3] == "target")
        l_ = sum(1 for x in g if x[3] == "stop")
        r = sum(x[4] for x in g)
        print(f"   {label}: {len(g)}  targets {w}, stops {l_}, open {len(g) - w - l_}, total {r:+.1f} R")
    if groups["rejected"]:
        saved = -sum(x[4] for x in groups["rejected"])
        print(f"   her vetoes {'saved' if saved >= 0 else 'cost'} {abs(saved):.1f} R against taking every rejected set-up")
    print("\nDecision support, not financial advice. Few calls = no conclusion: judge after several weeks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
