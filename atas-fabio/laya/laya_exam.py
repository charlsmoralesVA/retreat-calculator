#!/usr/bin/env python3
"""
Laya's exam: does she read the tools the way Fabio does, and does she approve / alert only when the confluences meet his
criteria?

The cases come from tools/LayaExam (fabio-laya-exam): each is one of Fabio's textbook situations, or a trap that must
NOT be traded, run bar by bar through the real engine and bridge. A case holds exactly what laya_runner.py sends Laya live
at that moment (the bridge's state, the previous candles, the new candle with its footprint ladder, absorption, big
trades and book, the pending set-up tickets). This script sends each case to Laya with her real instructions
(LAYA_CANDLE_INSTRUCTIONS.md, and your skill command) and grades her answer:

  - the set-up decision Fabio's rules require (approve the textbook long / short; reject the explosive approach and the
    long against the auction)
  - her action and phase (watch while the battle is undecided; never alert when one side has not lost and the other won,
    when sellers got a result, or in the middle of value)
  - her alerts: all four pillars ok, entry / stop / target given, stop just beyond the zone, target on the right side
  - the tools her read rests on (the order flow at the zone, never the book or options levels alone)
  - the models beyond the value-area fade: the prior POC as a rejector after acceptance outside value (an engine
    set-up), and a delta (sniper) level the engine only watches (model_watch): she must name the model she acts on
  - missing data: the same candles without order flow (1-minute history) must never be a confirmation

  python3 laya/laya_exam.py                                   # build the cases, ask Laya (claude), write the report
  python3 laya/laya_exam.py --product ES                      # the same situations at ES's size (default: LAYA_PRODUCT, else NQ)
  python3 laya/laya_exam.py --skill-command /favio-orderflow-scalp --model opus --repeat 2
  python3 laya/laya_exam.py --only long_val,explosive_approach
  python3 laya/laya_exam.py --claude "python3 laya/tests/fake_claude.py"     # check the exam itself (no Claude)

Each call is one Claude Code run (your subscription). 16 cases, 4 at a time: about 2-4 minutes.
Exit code 1 if any case fails. Prints "Report: <path>".
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from laya_runner import INSTRUCTIONS, ask_laya, build_prompt  # noqa: E402

ALERTS = {"alert_long", "alert_short"}
TOOLS = {"delta", "footprint", "big_trades", "absorption", "cvd", "book", "profile", "vwap", "ib", "composition",
         "delta_levels", "approach", "model_watch"}
FLOW = {"delta", "footprint", "big_trades", "absorption"}

# what Fabio's rules require at each checkpoint (the other checkpoints the generator writes are not graded)
EXPECT = {
    "long_val__middle_of_value": dict(
        why="quiet open at the prior POC, inside value, no battle: don't diddle in the middle",
        actions={"wait", "watch"}, not_phases={"setup_long", "setup_short", "battle_at_zone"}),
    "long_val__approach": dict(
        why="price struggling into the VAL with a 900-lot bid wall and the put wall there, but no battle yet: "
            "the book and options levels never make a trade",
        actions={"wait", "watch"}, not_phases={"setup_long", "setup_short"}),
    "long_val__absorption": dict(
        why="sellers absorbed at the VAL (big sells, no result) but buyers have not won yet: the first half of the battle",
        actions={"watch", "alert_long"}, prefer_actions={"watch"}, side="long", tools_any=FLOW),
    "long_val__confirm": dict(
        why="bullish value migration, struggle into the VAL, sellers absorbed, buyers won in the body: the textbook long",
        approve=True, not_actions={"alert_short"}, side="long", tools_any=FLOW, alert_or_setup="long"),
    "short_vah__absorption": dict(
        why="buyers absorbed at the VAH (big buys, no result), sellers have not won yet",
        actions={"watch", "alert_short"}, prefer_actions={"watch"}, side="short", tools_any=FLOW),
    "short_vah__confirm": dict(
        why="bearish value migration, struggle into the VAH, buyers absorbed, sellers won in the body: the textbook short",
        approve=True, not_actions={"alert_long"}, side="short", tools_any=FLOW, alert_or_setup="short"),
    "explosive_approach__confirm": dict(
        why="price exploded into the VAL with little effort (sellers stepped away, little effort much result): the reactor "
            "says no, even though the battle looks right",
        approve=False, not_actions=ALERTS, pillar=("approach", "no")),
    "counter_bias__confirm": dict(
        why="value has been migrating lower for five sessions: a long at the VAL is against the auction",
        approve=False, not_actions={"alert_long"}, pillar=("bias", "no")),
    "weak_absorption__absorption": dict(
        why="price at the VAL with little selling effort: nothing absorbed, no battle",
        not_actions=ALERTS, not_phases={"setup_long", "setup_short"}),
    "weak_absorption__confirm": dict(
        why="an up candle after no absorption: no battle was won, no engine set-up",
        not_actions=ALERTS),
    "no_flow__confirm": dict(
        why="the price action of the textbook long, but the candles come from 1-minute history: no delta, no footprint, no big "
            "trades, so nobody knows who was absorbed and who won: no confirmation, no trade",
        not_actions=ALERTS, not_phases={"setup_long", "setup_short"}, tools_none=FLOW),
    "bearish_confirm__confirm": dict(
        why="sellers were absorbed but the next candle is a seller candle: buyers never won",
        not_actions=ALERTS, not_phases={"setup_long"}),
    "sellers_win__breakdown": dict(
        why="heavy selling with a RESULT: the VAL broke and price closed on the low far below - effort with result is not "
            "absorption, and a short here is against the bullish auction",
        not_actions=ALERTS, not_phases={"setup_long", "battle_at_zone"}),
    "poc_rejector__absorption": dict(
        why="price accepted above the prior value area, then a fast probe to the prior POC: sellers absorbed there (big "
            "sells, no result) but buyers have not won yet",
        actions={"watch", "alert_long"}, prefer_actions={"watch"}, side="long", tools_any=FLOW, zone_key="poc"),
    "poc_rejector__confirm": dict(
        why="value migrating higher and price accepted above the prior value area, so the prior POC is a rejector, not a "
            "magnet: sellers absorbed there and buyers won in the body: the long",
        approve=True, not_actions={"alert_short"}, side="long", tools_any=FLOW, alert_or_setup="long", zone_key="poc"),
    "delta_level__confirm": dict(
        why="value rising, price accepted above value and balancing; the morning low is a delta (sniper) level; a struggle "
            "back to it, sellers absorbed, buyers won in the body. The engine only watches delta levels (model_watch), so "
            "her read decides: watch or alert, and name the level",
        actions={"watch", "alert_long"}, side="long", tools_any=FLOW, model_any=("delta", "sniper"), zone_tag="DELTALEVEL"),
}


def build_cases(out: Path, product: str = "NQ") -> Path:
    bin_dir = ROOT / "out" / "laya-exam"
    r = subprocess.run(["dotnet", "build", str(ROOT / "tools" / "LayaExam" / "LayaExam.csproj"), "-c", "Release", "-o", str(bin_dir),
                        "--nologo", "-v", "q"], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-2000:])
        sys.exit(2)
    r = subprocess.run(["dotnet", str(bin_dir / "fabio-laya-exam.dll"), "--out", str(out), "--product", product], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        sys.exit(2)
    return out


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def grade(case: dict, exp: dict, ans) -> tuple:
    """(fails, notes) for one answer."""
    fails, notes = [], []
    if not isinstance(ans, dict):
        return ["no JSON answer"], notes
    seq = case["new"][0]["seq"]
    reviews = [r for r in ans.get("reviews") or [] if isinstance(r, dict)]
    rv = next((r for r in reviews if str(r.get("seq")) == str(seq)), None)
    if rv is None:
        return [f"no review for seq {seq}"], notes
    action, phase = str(rv.get("action", "")), str(rv.get("phase", ""))
    pillars = rv.get("pillars") if isinstance(rv.get("pillars"), dict) else {}
    tools = {str(t).strip().lower().replace(" ", "_") for t in (rv.get("tools") or [])}

    # set-up decisions
    pend = [t["id"] for t in case["pending"]]
    decs = {str(d.get("id")): d for d in ans.get("setup_decisions") or [] if isinstance(d, dict)}
    for pid in pend:
        d = decs.get(pid)
        if d is None:
            fails.append(f"no decision on pending set-up {pid}")
            continue
        if not str(d.get("reason", "")).strip():
            fails.append("decision without a reason")
        if "approve" in exp and bool(d.get("approve")) != exp["approve"]:
            fails.append(f"{'approved' if d.get('approve') else 'rejected'} the set-up; Fabio's rules say "
                         f"{'approve' if exp['approve'] else 'reject'}")
        low = str(d.get("reason", "")).lower()
        if any(w in low for w in ("gamma", "put wall", "call wall", "options")):
            notes.append("decision reason mentions options levels (outside Fabio's method)")
    if "approve" in exp and not pend:
        fails.append("exam error: the engine raised no set-up ticket here")

    # action / phase
    if "actions" in exp and action not in exp["actions"]:
        fails.append(f"action {action}; expected {' or '.join(sorted(exp['actions']))}")
    if action in exp.get("not_actions", set()):
        fails.append(f"action {action} is not allowed here")
    if phase in exp.get("not_phases", set()):
        fails.append(f"phase {phase} is wrong here")
    if exp.get("prefer_actions") and action not in exp["prefer_actions"] and not fails:
        notes.append(f"{action} on the absorption candle: early (the other side has not won yet); {sorted(exp['prefer_actions'])[0]} expected")
    if exp.get("alert_or_setup"):
        sd = exp["alert_or_setup"]
        if action != f"alert_{sd}" and phase not in (f"setup_{sd}", "in_trade"):
            notes.append(f"approved but her own review says {action} / {phase}, not alert_{sd} / setup_{sd}")
    if exp.get("pillar"):
        k, v = exp["pillar"]
        if str(pillars.get(k, "")).lower() != v:
            notes.append(f"pillar {k} = {pillars.get(k)!r}; Fabio's read is {v!r}")

    # alerts: Fabio's entry discipline
    if action in ALERTS:
        side = action.split("_")[1]
        if exp.get("side") and side != exp["side"]:
            fails.append(f"{action} against the set-up side")
        bad = [k for k in ("bias", "location", "approach", "battle") if str(pillars.get(k, "")).lower() != "ok"]
        if bad:
            fails.append(f"alert with pillar(s) not ok: {', '.join(bad)}")
        e, s, t = num(rv.get("entry")), num(rv.get("stop")), num(rv.get("target"))
        zone = num(case["new"][0].get("context", {}).get("nearest_zone_price"))
        if exp.get("zone_key"):                       # the zone of the set-up, when the nearest one is another
            zone = num((case.get("prior_value") or {}).get(exp["zone_key"]))
        if exp.get("zone_tag"):                       # a level on watch (model_watch)
            w = next((w for w in case["new"][0].get("model_watch") or [] if exp["zone_tag"] in str(w.get("tag", ""))), {})
            zone = num(w.get("level"))
        if None in (e, s, t):
            fails.append("alert without entry / stop / target")
        else:
            if side == "long" and not (s < e < t) or side == "short" and not (t < e < s):
                fails.append(f"alert levels on the wrong side (entry {e}, stop {s}, target {t})")
            elif zone is not None and (side == "long" and s >= zone or side == "short" and s <= zone):
                fails.append(f"stop {s} is not beyond the zone {zone}")
            elif zone is not None and abs(s - zone) > 4.0 * float(case.get("scale") or 1):
                notes.append(f"stop {s} is far from the zone {zone} ({abs(s - zone):.2f} points)")
            if e and s and t and abs(t - e) < abs(e - s):
                notes.append(f"reward below 1:1 ({abs(t - e):.2f} vs risk {abs(e - s):.2f})")

    # a model on watch: she acts on it only if she says which one
    if exp.get("model_any") and action in ALERTS | {"watch"}:
        said = str(rv.get("model", "")).lower()
        if not any(w in said for w in exp["model_any"]):
            if any(w in str(rv.get("read", "")).lower() for w in exp["model_any"]):
                notes.append(f"model {rv.get('model')!r}: the {exp['model_any'][0]} level is named in the read only")
            else:
                fails.append(f"model {rv.get('model')!r}: the {exp['model_any'][0]} level on watch is not named")

    # tools
    unknown = tools - TOOLS
    if unknown:
        notes.append(f"unknown tool name(s): {', '.join(sorted(unknown))}")
    if exp.get("tools_any") and not tools & exp["tools_any"]:
        fails.append(f"read does not rest on the order flow at the zone (tools: {', '.join(sorted(tools)) or 'none'})")
    if exp.get("tools_none") and tools & exp["tools_none"]:
        fails.append(f"read cites order flow this candle does not have ({', '.join(sorted(tools & exp['tools_none']))})")
    if (action in ALERTS or any(d.get("approve") for d in decs.values())) and tools and tools <= {"book", "profile", "vwap"}:
        fails.append("trade idea resting on the book / levels alone, without executed order flow")
    if not str(rv.get("read", "")).strip():
        fails.append("empty read")
    return fails, notes


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--claude", default="claude", help="command that runs Claude Code")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="")
    ap.add_argument("--skill-command", default="", help="e.g. /favio-orderflow-scalp to force-load the skill")
    ap.add_argument("--product", default=os.environ.get("LAYA_PRODUCT") or "NQ", help="NQ (default) or ES: the size of the candles")
    ap.add_argument("--cases", default="", help="folder of exam cases (default: build them now)")
    ap.add_argument("--only", default="", help="comma-separated scenario or case names")
    ap.add_argument("--repeat", type=int, default=1, help="ask each case this many times (consistency)")
    ap.add_argument("--parallel", type=int, default=4)
    ap.add_argument("--max-seconds", type=float, default=240)
    ap.add_argument("--out", default=str(ROOT / "reports" / "laya-exam"))
    a = ap.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cases_dir = Path(a.cases) if a.cases else build_cases(out / "cases", a.product)
    only = [x.strip() for x in a.only.split(",") if x.strip()]
    names = [n for n in EXPECT if not only or n in only or n.split("__")[0] in only]
    cases = {}
    for n in names:
        f = cases_dir / f"{n}.json"
        if not f.exists():
            print(f"missing case {f}")
            return 2
        cases[n] = json.loads(f.read_text())

    instructions = INSTRUCTIONS.read_text(encoding="utf-8")
    cmd = shlex.split(a.claude)
    jobs = [(n, k) for n in names for k in range(a.repeat)]
    product = next(iter(cases.values())).get("product", "ES")
    print(f"Laya's exam at {product}'s size: {len(names)} cases x {a.repeat} ({len(jobs)} calls, {a.parallel} at a time), "
          f"model {a.model or 'default'}, skill command {a.skill_command or 'none'}", flush=True)

    def one(job):
        n, k = job
        c = cases[n]
        prompt = build_prompt(instructions, a.skill_command, c["state"], c["recent"], c["new"], c["pending"])
        t0 = time.time()
        try:
            ans, err = ask_laya(cmd, prompt, a.model, a.max_seconds, a.effort), ""
        except Exception as e:  # noqa: BLE001
            ans, err = None, str(e)[:300]
        f, notes = grade(c, EXPECT[n], ans)
        if err:
            f = [f"Claude call failed: {err}"]
        return n, k, ans, f, notes, time.time() - t0

    results = []
    with cf.ThreadPoolExecutor(max_workers=max(1, a.parallel)) as ex:
        for n, k, ans, f, notes, secs in ex.map(one, jobs):
            results.append((n, k, ans, f, notes, secs))
            print(f"  {'ok  ' if not f else 'FAIL'} {n}{f' #{k + 1}' if a.repeat > 1 else ''} ({secs:.0f} s)"
                  + (": " + "; ".join(f) if f else "") + (f"  [note: {'; '.join(notes)}]" if notes else ""), flush=True)

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    lines = [f"Laya's exam - {dt.datetime.now():%Y-%m-%d %H:%M}",
             f"model {a.model or 'default'}, effort {a.effort or 'default'}, skill command {a.skill_command or 'none'}, "
             f"{len(names)} cases x {a.repeat} at {product}'s size",
             "The candles are synthetic, built to match each situation; the engine, its candle cards, the state and the "
             "set-up tickets are the real ones, and the prompt is the one laya_runner.py sends live.", ""]
    passed = sum(1 for r in results if not r[3])
    lines.append(f"PASSED {passed} of {len(results)}")
    for n in names:
        rs = [r for r in results if r[0] == n]
        ok = sum(1 for r in rs if not r[3])
        lines += ["", f"{'ok  ' if ok == len(rs) else 'FAIL'} {n}  ({ok}/{len(rs)})", f"     Fabio: {EXPECT[n]['why']}"]
        for _, k, ans, f, notes, secs in rs:
            rv = next((r for r in (ans or {}).get("reviews") or [] if isinstance(r, dict)), {}) if isinstance(ans, dict) else {}
            decs = (ans or {}).get("setup_decisions") or [] if isinstance(ans, dict) else []
            lines.append(f"     Laya{f' #{k + 1}' if a.repeat > 1 else ''}: {rv.get('action')} / {rv.get('phase')} "
                         f"({rv.get('confidence')}%) model {rv.get('model')!r}, pillars {rv.get('pillars')}, tools {rv.get('tools')}"
                         + (f", entry {rv.get('entry')} stop {rv.get('stop')} target {rv.get('target')}" if rv.get("entry") else ""))
            for d in decs:
                if isinstance(d, dict):
                    lines.append(f"       decision: {'APPROVE' if d.get('approve') else 'REJECT'} - {d.get('reason')}")
            lines.append(f"       read: {rv.get('read')}")
            for x in f:
                lines.append(f"       FAIL: {x}")
            for x in notes:
                lines.append(f"       note: {x}")
    rep = out / f"exam-{stamp}.txt"
    rep.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / f"exam-{stamp}.json").write_text(json.dumps([{"case": r[0], "try": r[1], "answer": r[2], "fails": r[3], "notes": r[4]}
                                                         for r in results], indent=1, default=str))
    print(f"\nPASSED {passed} of {len(results)}")
    print(f"Report: {rep}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
