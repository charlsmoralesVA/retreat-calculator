#!/usr/bin/env python3
"""
The QA report from Laya's signal history (data/live/history/history-<PRODUCT>-<date>.jsonl, written live by the bridge).

  python3 laya/history_report.py                       # NQ, every recorded session
  python3 laya/history_report.py --days 5              # the last 5 sessions
  python3 laya/history_report.py --day 2026-12-08      # one session, with every signal's timeline
  python3 laya/history_report.py --product ES --out reports/history/es.md

It answers, from what actually happened on the chart:
  * Are the tools there? Footprint, delta, big trades, the book, the profile, VWAP, IB, composition on every candle,
    and which tools Laya's reads actually rest on (by phase).
  * Is the engine applying Fabio's model? Every set-up in play, why each one ended (the zone broke, absorption without
    a winner, against the bias, effortless approach, ...), counted by Fabio's pillar; signals blocked by the discipline
    rules; every signal from creation to target / stop / session end.
  * Is Laya? Her watches (promoted, dropped, invalidated), her alerts played out, her decisions on the engine's
    set-ups and what they led to, the rule audits of her calls (alerts away from a zone, against the bias, without
    order-flow evidence, stop not beyond the zone, R:R < 1, ...), and where she and the engine disagree.
  * Do Fabio's confluences matter? For closed signals: results with and without each optional confluence.
The report is written as Markdown (reports/history/...) and summarised in the terminal. Nothing is sent anywhere.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORDER_FLOW_TOOLS = {"delta", "footprint", "big_trades", "absorption", "cvd"}
TOOL_NAMES = ["footprint", "delta", "big_trades", "book", "prior_value", "developing_value", "vwap", "composition", "initial_balance"]


def load(d: Path, product: str, days: int, day: str):
    files = sorted(d.glob(f"history-{product}-*.jsonl"))
    if day:
        files = [f for f in files if f.stem.endswith(day)]
    elif days:
        files = files[-days:]
    events = []
    for f in files:
        for line in open(f, "rt"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            e["_session"] = f.stem.rsplit("-", 3)[-3:]
            e["_session"] = "-".join(e["_session"])
            events.append(e)
    return files, events


def pct(n, d):
    return f"{100.0 * n / d:.0f} %" if d else "-"


def r_sum(rows):
    return sum((r.get("r") or 0) for r in rows)


def outcome_line(rows):
    if not rows:
        return "none"
    c = Counter(r.get("outcome", "?").split(" ")[0] for r in rows)
    wins, losses = c.get("target", 0), c.get("stop", 0)
    pts = sum(r.get("points") or 0 for r in rows)
    return (f"{len(rows)}: target {wins}, stop {losses}, other {len(rows) - wins - losses}; "
            f"win rate {pct(wins, wins + losses)}, {r_sum(rows):+.1f} R, {pts:+.2f} points")


def main() -> int:
    ap = argparse.ArgumentParser(description="QA report from Laya's signal history.")
    ap.add_argument("--product", default="NQ")
    ap.add_argument("--dir", default=str(ROOT / "data" / "live" / "history"))
    ap.add_argument("--days", type=int, default=0)
    ap.add_argument("--day", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--timelines", type=int, default=40, help="signal timelines to print in full (newest)")
    a = ap.parse_args()
    prod = a.product.upper()
    files, ev = load(Path(a.dir).expanduser(), prod, a.days, a.day)
    if not ev:
        print(f"No history yet in {a.dir} for {prod}. It is written while Laya runs on the live feed (./start-laya.sh --ib).")
        return 1
    by = defaultdict(list)
    for e in ev:
        by[e.get("kind")].append(e)
    sessions = sorted({e["_session"] for e in ev})
    L = []                     # the Markdown report
    out = L.append

    candles = [c for c in by["candle"] if c.get("live") is not False]      # replayed candles after a start are left out
    replayed = len(by["candle"]) - len(candles)
    reviews = by["laya_review"]
    # candles are matched by their time: their numbers repeat from day to day and can change when the engine restarts
    when = lambda e: (e["_session"], e.get("bar_time") or e.get("seq"))      # noqa: E731
    reviewed = {when(r) for r in reviews}
    out(f"# Laya QA history: {prod}, {sessions[0]} to {sessions[-1]} ({len(sessions)} sessions)\n")
    out(f"{len(candles)} live candles" + (f" ({replayed} candles rebuilt from replayed trades after a start are left out of the tool checks)" if replayed else "") + ".\n")

    # ---------------------------------------------------------------- 0. checks at a glance
    checks = []
    n = len(candles)
    missing = Counter(t for c in candles for t in c.get("tools_missing", []))
    flow_ok = n - missing.get("delta", 0)
    checks.append(("order flow (delta, footprint, big trades) on every live candle", flow_ok >= 0.99 * n, f"{flow_ok}/{n}"))
    fp_ok = n - missing.get("footprint", 0)
    checks.append(("footprint ladder on every candle", fp_ok >= 0.99 * n, f"{fp_ok}/{n}"))
    book_ok = n - missing.get("book", 0)
    checks.append(("order book (heatmap walls) on live candles", book_ok >= 0.9 * n, f"{book_ok}/{n}"))
    prof_ok = n - missing.get("prior_value", 0)
    checks.append(("prior value area (profile) known", prof_ok >= 0.99 * n, f"{prof_ok}/{n}"))
    cov = len([c for c in candles if when(c) in reviewed])
    checks.append(("Laya read every candle", cov >= 0.95 * n, f"{cov}/{n}"))
    audits = by["audit"]
    viol = [x for x in audits if x.get("severity") == "violation"]
    checks.append(("no rule violations in her calls", not viol, f"{len(viol)} violations, {len(audits) - len(viol)} other findings"))
    alerts = by["laya_alert_opened"]
    full = [x for x in alerts if x.get("stop") and x.get("target") and isinstance(x.get("pillars"), dict)]
    checks.append(("every alert has her pillars, a stop and a target", len(full) == len(alerts), f"{len(full)}/{len(alerts)}"))
    of_reads = [r for r in reviews if r.get("phase") in ("battle_at_zone", "setup_long", "setup_short")]
    of_cited = [r for r in of_reads if ORDER_FLOW_TOOLS & set(r.get("tools") or [])]
    checks.append(("battle / set-up reads rest on order flow", len(of_cited) == len(of_reads), f"{len(of_cited)}/{len(of_reads)}"))
    out("## Checks at a glance\n")
    out("| check | result | |\n|---|---|---|")
    for name, good, detail in checks:
        out(f"| {name} | {'PASS' if good else 'CHECK'} | {detail} |")
    out("")

    # ---------------------------------------------------------------- 1. tools
    out("## 1. Tools on the chart\n")
    out("Share of candles where each tool had data:\n")
    out("| tool | candles with data |\n|---|---|")
    for t in TOOL_NAMES:
        key = "delta" if t == "big_trades" else t
        out(f"| {t} | {pct(n - missing.get(key, 0), n)} |")
    imb = sum(1 for c in candles if (c.get("tools") or {}).get("buy_imbalances") or (c.get("tools") or {}).get("sell_imbalances"))
    stacked = sum(1 for c in candles if (c.get("tools") or {}).get("stacked_buy") or (c.get("tools") or {}).get("stacked_sell"))
    bigs = sum(1 for c in candles if ((c.get("tools") or {}).get("big_buys") or 0) + ((c.get("tools") or {}).get("big_sells") or 0) > 0)
    out(f"\nCandles with diagonal imbalances {pct(imb, n)}, stacked imbalances {pct(stacked, n)}, big trades {pct(bigs, n)}.\n")
    out("Tools Laya's reads rest on (share of her reads citing each), by phase:\n")
    phases = ["away_from_zones", "approaching_zone", "battle_at_zone", "setup_long", "setup_short", "invalidated"]
    tools_all = sorted({t for r in reviews for t in (r.get("tools") or [])})
    if tools_all:
        out("| tool | " + " | ".join(phases) + " |\n|---|" + "---|" * len(phases))
        for t in tools_all:
            cells = []
            for ph in phases:
                rs = [r for r in reviews if r.get("phase") == ph]
                cells.append(pct(sum(1 for r in rs if t in (r.get("tools") or [])), len(rs)))
            out(f"| {t} | " + " | ".join(cells) + " |")
    else:
        out("(her reads carry no `tools` list yet)")
    out("")

    # ---------------------------------------------------------------- 2. engine funnel
    out("## 2. The engine: Fabio's set-ups from first sight to the end\n")
    opened, closed = by["candidate_opened"], by["candidate_closed"]
    reasons = Counter(c.get("reason") for c in closed)
    out(f"Set-ups in play: {len(opened)} opened, {len(closed)} ended.\n")
    if reasons:
        out("| how they ended | count |\n|---|---|")
        for k, v in reasons.most_common():
            out(f"| {k} | {v} |")
    cats = Counter(x for c in closed if c.get("reason") not in ("became_signal",) for x in c.get("failed_categories", []))
    if cats:
        out("\nWhy set-ups did not happen, by Fabio's pillar (a set-up can fail more than one):\n")
        out("| pillar | count |\n|---|---|")
        for k, v in cats.most_common():
            out(f"| {k} | {v} |")
    fails = Counter(x for c in closed if c.get("reason") not in ("became_signal",) for x in c.get("failed_required", []))
    if fails:
        out("\nThe rules that failed most:\n")
    for k, v in fails.most_common(10):
        out(f"- {v} x {k}")
    blocked = by["signal_blocked"]
    out(f"\nSignals blocked by the discipline rules: {len(blocked)}")
    for k, v in Counter(b.get("reason", "").split(" (")[0] for b in blocked).most_common():
        out(f"- {v} x {k}")

    created = {s["id"]: s for s in by["signal_created"] if s.get("id")}
    decisions = {d["id"]: d for d in by["signal_decision"] if d.get("id")}
    sclosed = {s["id"]: s for s in by["signal_closed"] if s.get("id")}
    out(f"\nSignals created: {len(created)}")
    dec = Counter(decisions.get(i, {}).get("status", "undecided") for i in created)
    secs = sorted(d["seconds"] for d in decisions.values() if isinstance(d.get("seconds"), (int, float)))
    out("Laya's decisions: " + (", ".join(f"{k} {v}" for k, v in dec.items()) or "none") +
        (f"; median {secs[len(secs) // 2]:.1f} s to decide" if secs else ""))
    for status in ("approved", "rejected", "expired", "auto"):
        rows = [sclosed[i] for i in created if i in sclosed and decisions.get(i, {}).get("status", created[i].get("status")) == status]
        if rows:
            out(f"- {status}: {outcome_line(rows)}")
    rej = [sclosed[i] for i in created if i in sclosed and decisions.get(i, {}).get("status") == "rejected"]
    if rej:
        out(f"- her vetoes {'saved' if r_sum(rej) <= 0 else 'cost'} {abs(r_sum(rej)):.1f} R against taking every rejected set-up")
    wf = [s for s in sclosed.values() if s.get("winner_failed_before")]
    if wf:
        out(f"- 'winner failed' warning before the end: {outcome_line(wf)}")
    open_now = [i for i in created if i not in sclosed]
    if open_now:
        out(f"- still open at the end of the history: {len(open_now)}")
    out("")

    # ---------------------------------------------------------------- 3. confluences
    out("## 3. Do Fabio's confluences matter? (closed engine signals)\n")
    rows = []
    for i, s in created.items():
        if i not in sclosed:
            continue
        res = sclosed[i]
        for ch in s.get("checks", []):
            if not ch.get("required"):
                rows.append((ch["name"], ch.get("state") == "Met", res))
    if rows:
        out("| confluence | with it | without it |\n|---|---|---|")
        for name in sorted({r[0] for r in rows}):
            w = [r[2] for r in rows if r[0] == name and r[1]]
            wo = [r[2] for r in rows if r[0] == name and not r[1]]
            out(f"| {name} | {outcome_line(w)} | {outcome_line(wo)} |")
        out("\nBy model and zone:\n")
        groups = defaultdict(list)
        for i, s in created.items():
            if i in sclosed:
                groups[s.get("tag", s.get("model", "?"))].append(sclosed[i])
        for k, v in sorted(groups.items()):
            out(f"- {k}: {outcome_line(v)}")
    else:
        out("No closed signals yet.")
    out("")

    # ---------------------------------------------------------------- 3b. switched-off models
    out("## 3b. Switched-off models: live track record (watch signals, never traded)\n")
    shc = by["shadow_closed"]
    if by["shadow_signal_created"]:
        out("Each model that met every rule on a closed candle, under the same discipline rules as a live model, played out "
            "to its own target or stop. Compare with the engine's live signals before switching one on "
            "(LAYA_ENGINE_SETTINGS).\n")
        out("| model | watch signals | result | best / worst (avg points) |\n|---|---|---|---|")
        groups = defaultdict(list)
        for x in shc:
            groups[x.get("model", "?")].append(x)
        made = Counter(x.get("tag") or x.get("model") for x in by["shadow_signal_created"])
        for k in sorted(set(groups) | set(made)):
            v = groups.get(k, [])
            avg = (f"{sum(x.get('best_points') or 0 for x in v) / len(v):.2f} / {sum(x.get('worst_points') or 0 for x in v) / len(v):.2f}"
                   if v else "-")
            out(f"| {k} | {made.get(k, len(v))} | {outcome_line(v)} | {avg} |")
        live = [sclosed[i] for i in created if i in sclosed]
        out(f"\nFor comparison, the engine's live signals: {outcome_line(live)}")
        sk = Counter(x.get("reason", "").split(" (")[0] for x in by["shadow_skipped"])
        if sk:
            out("Held back by the discipline rules: " + ", ".join(f"{k} {v}" for k, v in sk.most_common()))
    else:
        out("No switched-off model met all its rules yet.")
    out("")

    # ---------------------------------------------------------------- 4. Laya
    out("## 4. Laya\n")
    acts = Counter(r.get("action") for r in reviews)
    out("Her actions: " + ", ".join(f"{k} {v}" for k, v in acts.most_common()) + "\n")
    wc = by["laya_watch_closed"]
    out(f"Watches: {len(by['laya_watch_opened'])} opened; ended: " +
        (", ".join(f"{k} {v}" for k, v in Counter(w.get('reason', '').split(' (')[0] for w in wc).most_common()) or "none"))
    ac = by["laya_alert_closed"]
    out(f"\nAlerts: {len(alerts)}; {outcome_line(ac)}")
    for k, v in sorted(defaultdict(list, {m: [x for x in ac if x.get('model') == m] for m in {x.get('model') for x in ac}}).items()):
        out(f"- {k or '(no model named)'}: {outcome_line(v)}")
    pill = Counter()
    for x in alerts:
        p = x.get("pillars") or {}
        for k in ("bias", "location", "approach", "battle"):
            pill[(k, str(p.get(k, "-")))] += 1
    if pill:
        out("\nHer pillars on her alerts: " + ", ".join(f"{k}={v}: {c}" for (k, v), c in sorted(pill.items())))
    out("\nRule audits of her calls:\n")
    if audits:
        out("| rule | severity | count | latest |\n|---|---|---|---|")
        for (rule, sev), cnt in Counter((x.get("rule"), x.get("severity")) for x in audits).most_common():
            last = [x for x in audits if x.get("rule") == rule][-1]
            out(f"| {rule} | {sev} | {cnt} | {last.get('bar_time', '')}: {last.get('message', '')} |")
    else:
        out("No findings.")

    # agreement with the engine on the candles where the engine fired
    rev_by_time = {when(r): r for r in reviews}
    agree = Counter()
    for s in created.values():
        r = rev_by_time.get(when(s))
        want = "alert_long" if s.get("side") == "Long" else "alert_short"
        agree["no read" if r is None else "alerted the same side" if r.get("action") == want else r.get("action", "?")] += 1
    if agree:
        out("\nHer read on the candles where the engine fired: " + ", ".join(f"{k} {v}" for k, v in agree.most_common()))
    out("")

    # ---------------------------------------------------------------- 5. timelines
    out("## 5. Signal timelines (newest last)\n")
    life = defaultdict(list)
    for e in ev:
        if e.get("kind") in ("signal_created", "signal_decision", "signal_warning", "signal_closed", "laya_alert_opened", "laya_alert_closed",
                             "shadow_signal_created", "shadow_closed") and e.get("id"):
            life[e["id"]].append(e)
    ids = sorted(life, key=lambda i: life[i][0].get("t", ""))[-a.timelines:]
    for i in ids:
        first = life[i][0]
        title = first.get("tag") or first.get("model") or ("Laya alert" if first.get("kind") == "laya_alert_opened" else "")
        if first.get("kind") == "shadow_signal_created":
            title = "watch signal (switched off, not traded): " + title
        out(f"### {i}: {first.get('side', '')} {title} at {first.get('bar_time', '')}")
        for e in life[i]:
            k = e["kind"]
            if k in ("signal_created", "shadow_signal_created"):
                met = [c["name"] for c in e.get("checks", []) if c.get("state") == "Met"]
                out(f"- {e.get('bar_time')} created: entry {e.get('entry')}, stop {e.get('stop')}, target {e.get('target')}, R:R {e.get('rr')}; "
                    f"{e.get('required_met')}/{e.get('required_total')} required, {e.get('confluence_met')}/{e.get('confluence_total')} confluences ({'; '.join(met)})")
            elif k == "laya_alert_opened":
                out(f"- {e.get('bar_time')} Laya alert ({e.get('confidence')}%): entry {e.get('entry')}, stop {e.get('stop')}, target {e.get('target')}; "
                    f"pillars {e.get('pillars')}; tools {e.get('tools')}; invalid if {e.get('invalid_if')}: {e.get('read')}")
            elif k == "signal_decision":
                out(f"- Laya {e.get('status')} in {e.get('seconds')} s: {e.get('reason')}")
            elif k == "signal_warning":
                out(f"- {e.get('bar_time')} warning {e.get('warning')}: {e.get('detail')}")
            else:
                out(f"- {e.get('bar_time')} closed: {e.get('outcome')} at {e.get('exit')} ({e.get('points'):+} points"
                    + (f", {e.get('r'):+} R" if e.get('r') is not None else "") + f"), best {e.get('best_points')}, worst {e.get('worst_points')}, {e.get('candles')} candles")
        out("")
    out("## Latest set-ups that did not happen\n")
    for c in closed[-25:]:
        if c.get("reason") == "became_signal":
            continue
        out(f"- {c.get('bar_time')} {c.get('side')} {c.get('tag')} @ {c.get('zone_price')}: **{c.get('reason')}** - {c.get('detail')}")
    out("\nDecision support, not financial advice. A few sessions prove nothing: read the trends over weeks.")

    dest = Path(a.out) if a.out else ROOT / "reports" / "history" / f"{prod}-{sessions[0]}_{sessions[-1]}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(L) + "\n")

    print(f"Laya QA history - {prod}, {len(sessions)} sessions ({sessions[0]} to {sessions[-1]}), {n} candles, {len(ev)} events")
    for name, good, detail in checks:
        print(f"  {'PASS ' if good else 'CHECK'}  {name}: {detail}")
    print(f"  set-ups in play {len(opened)}, signals {len(created)}, blocked {len(blocked)}, Laya alerts {len(alerts)}, "
          f"watch signals {len(by['shadow_signal_created'])}, audit findings {len(audits)}")
    print(f"Report: {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
