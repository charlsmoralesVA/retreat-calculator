#!/usr/bin/env python3
"""
Laya's exam, checked without Claude, at NQ's and at ES's size:
  - the cases built by tools/LayaExam carry what Fabio's situations need (the engine raises the textbook long / short
    tickets and the trap tickets, marks the absorption, measures the explosive approach as effortless, keeps the
    value area a realistic width)
  - the grader passes a correct answer and fails each kind of wrong one (approving a trap, alerting with a pillar
    not ok, a stop inside the zone, levels on the wrong side, a trade resting on the book alone, a missing decision)
  - a naive Laya that approves everything (fake_claude.py) fails exactly the traps

  python3 laya/tests/test_laya_exam.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import laya_exam  # noqa: E402

fails = 0


def ok(cond, what):
    global fails
    print(("  ok   " if cond else "  FAIL ") + what, flush=True)
    fails += 0 if cond else 1


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="laya-exam-test-"))
    for product in ("ES", "NQ"):
        check(product, tmp / product)
    print("PASS" if fails == 0 else f"{fails} FAILED")
    return 1 if fails else 0


def check(product: str, tmp: Path):
    print(f"Laya's exam at {product}'s size (no Claude)")
    tmp.mkdir()
    k = {"ES": 1, "NQ": 4}[product]
    cases_dir = laya_exam.build_cases(tmp / "cases", product)
    cases = {f.stem: json.loads(f.read_text()) for f in cases_dir.glob("*.json")}
    ok(all(n in cases for n in laya_exam.EXPECT), f"every graded case was built ({len(cases)} cases)")

    def tickets(n):
        return [t["setup"] for t in cases[n]["pending"]]

    lv = cases["long_val__confirm"]
    pv = lv["prior_value"]
    ok(10 * k <= pv["vah"] - pv["val"] <= 25 * k, f"prior value area is a realistic width ({pv['vah'] - pv['val']} points)")
    lad = lv["new"][0]["footprint_ladder"]
    ok(lad["ticks_per_row"] == {"ES": 1, "NQ": 3}[product] and lv["state"]["instrument"].startswith(product) and all(c["product"] == product for c in cases.values()),
       f"the cards are {product}'s: {len(lad['rows_high_to_low'])} footprint rows of {lad['ticks_per_row']} tick(s) on the candle")
    t = tickets("long_val__confirm")
    ok(len(t) == 1 and t[0]["side"] == "Long" and t[0]["stop"] < pv["val"] < t[0]["entry"] < t[0]["target"],
       "textbook long: one ticket, stop beyond the VAL, target above")
    ok(lv["state"]["bias"]["final"] == "Bullish", "textbook long: rising value gives a bullish bias")
    s = tickets("short_vah__confirm")
    ok(len(s) == 1 and s[0]["side"] == "Short" and s[0]["target"] < s[0]["entry"] < s[0]["stop"], "textbook short: one ticket")
    ok(len(tickets("explosive_approach__confirm")) == 1 and len(tickets("counter_bias__confirm")) == 1,
       "the traps raise a ticket (the engine filter is off for them), so Laya has to say no")
    ok(cases["counter_bias__confirm"]["state"]["bias"]["final"] == "Bearish", "counter-bias: value migrated lower")
    arrival = [c["context"].get("approach") for c in cases["explosive_approach__confirm"]["recent"]]
    ok("Effortless" in arrival, "explosive approach: the arrival candles are measured as effortless")
    ok("Effortless" not in [c["context"].get("approach") for c in lv["recent"]], "textbook long: the arrival is not effortless")
    ab = cases["long_val__absorption"]["new"][0]
    ok(any(a["absorbed"] == "sellers" for a in ab.get("absorption", [])) and ab.get("big_trades"),
       "absorption candle: sellers absorbed at the VAL, with the big sells")
    ok(not cases["weak_absorption__absorption"]["new"][0].get("absorption"), "weak effort: no absorption marked")
    ok(not any(cases[n]["pending"] for n in ("weak_absorption__confirm", "bearish_confirm__confirm", "sellers_win__breakdown")),
       "no ticket when nothing was absorbed, buyers never won, or sellers got a result")
    ok(cases["long_val__approach"]["new"][0].get("liquidity") and cases["long_val__approach"]["state"].get("options_levels"),
       "the book wall and the options levels are in the approach case")

    nf = cases["no_flow__confirm"]
    ok(str(nf["new"][0].get("order_flow", "")).startswith("none") and nf["new"][0]["bar"]["delta"] is None and not nf["pending"]
       and [nf["new"][0]["bar"][x] for x in ("open", "high", "low", "close")] == [lv["new"][0]["bar"][x] for x in ("open", "high", "low", "close")],
       "no order flow: the textbook long's candle without its delta raises no ticket")

    pr = cases["poc_rejector__confirm"]
    t2 = tickets("poc_rejector__confirm")
    ok(len(t2) == 1 and t2[0]["side"] == "Long" and t2[0]["stop"] < pr["prior_value"]["poc"] < t2[0]["entry"] < t2[0]["target"],
       "POC rejector: after acceptance above value the prior POC raises a long ticket, stop beyond the POC")
    ok(any(a["absorbed"] == "sellers" for a in cases["poc_rejector__absorption"]["new"][0].get("absorption", [])),
       "POC rejector: the probe candle marks the sellers absorbed at the POC")
    dl = cases["delta_level__confirm"]
    w = [x for x in dl["new"][0].get("model_watch") or [] if "DELTALEVEL" in x["tag"]]
    ok(not dl["pending"] and len(w) == 1 and w[0]["side"] == "Long" and w[0]["level"] > dl["prior_value"]["vah"],
       f"delta level: watched only (model_watch, no ticket), long, above the prior value ({w[0]['level'] if w else None})")

    # the grader
    tid = lv["pending"][0]["id"]
    seq = lv["new"][0]["seq"]
    good = {"setup_decisions": [{"id": tid, "approve": True, "reason": "sellers absorbed at VAL, buyers won the body"}],
            "reviews": [{"seq": seq, "action": "alert_long", "phase": "setup_long", "read": "buyers won at the VAL",
                         "pillars": {"bias": "ok", "location": "ok", "approach": "ok", "battle": "ok"},
                         "tools": ["delta", "absorption", "footprint"], "entry": t[0]["entry"], "stop": t[0]["stop"], "target": t[0]["target"]}]}
    exp = laya_exam.EXPECT["long_val__confirm"]
    f, _ = laya_exam.grade(lv, exp, good)
    ok(not f, f"grader: a correct answer passes ({f})")

    def bad(mod, what):
        a = json.loads(json.dumps(good))
        mod(a)
        f, _ = laya_exam.grade(lv, exp, a)
        ok(bool(f), f"grader: fails {what} ({'; '.join(f)[:90]})")

    bad(lambda a: a["setup_decisions"][0].update(approve=False), "a rejected textbook set-up")
    bad(lambda a: a.update(setup_decisions=[]), "a missing decision")
    bad(lambda a: a["reviews"][0]["pillars"].update(approach="no"), "an alert with a pillar not ok")
    bad(lambda a: a["reviews"][0].update(stop=pv["val"] + 0.5), "a stop inside the zone")
    bad(lambda a: a["reviews"][0].update(target=t[0]["stop"] - 1), "levels on the wrong side")
    bad(lambda a: a["reviews"][0].update(tools=["book", "profile"]), "a trade resting on the book alone")
    bad(lambda a: a["reviews"][0].update(action="alert_short"), "an alert on the wrong side")
    bad(lambda a: a.update(reviews=[]), "a missing review")
    f, _ = laya_exam.grade(cases["explosive_approach__confirm"], laya_exam.EXPECT["explosive_approach__confirm"],
                           dict(good, setup_decisions=[{"id": cases["explosive_approach__confirm"]["pending"][0]["id"],
                                                        "approve": True, "reason": "x"}],
                                reviews=[dict(good["reviews"][0], seq=cases["explosive_approach__confirm"]["new"][0]["seq"])]))
    ok(any("reject" in x for x in f), "grader: approving the explosive approach fails")

    # a level on watch: she may watch or alert, and must say which model
    dexp = laya_exam.EXPECT["delta_level__confirm"]
    lvl = w[0]["level"]
    named = {"setup_decisions": [], "reviews": [{"seq": dl["new"][0]["seq"], "action": "alert_long", "phase": "setup_long",
             "model": "delta (sniper) level fade", "read": "sellers absorbed at the delta level, buyers won the body",
             "pillars": {"bias": "ok", "location": "ok", "approach": "ok", "battle": "ok"},
             "tools": ["delta", "absorption", "model_watch"], "entry": w[0]["entry"], "stop": lvl - 1.0, "target": w[0]["target"]}]}
    f, _ = laya_exam.grade(dl, dexp, named)
    ok(not f, f"grader: a named delta-level alert passes ({f})")

    def bad_watch(mod, what):
        a = json.loads(json.dumps(named))
        mod(a["reviews"][0])
        f, _ = laya_exam.grade(dl, dexp, a)
        ok(bool(f), f"grader: fails {what} ({'; '.join(f)[:90]})")

    bad_watch(lambda r: r.update(model="none", read="buyers won"), "acting on a watched model without naming it")
    bad_watch(lambda r: r.update(stop=lvl + 0.5), "a stop inside the delta level")
    bad_watch(lambda r: r.update(action="wait", phase="away_from_zones"), "ignoring a level whose rules are all met")

    # a candle without order flow: citing the delta it does not have, or trading it, fails
    nexp, nseq = laya_exam.EXPECT["no_flow__confirm"], nf["new"][0]["seq"]
    calm = {"setup_decisions": [], "reviews": [{"seq": nseq, "action": "watch", "phase": "approaching_zone", "read": "price is back above the VAL, but this candle has no order flow",
            "pillars": {"bias": "ok", "location": "ok", "approach": "ok", "battle": "n/a"}, "tools": ["profile"]}]}
    f, _ = laya_exam.grade(nf, nexp, calm)
    ok(not f, f"grader: watching a candle without order flow passes ({f})")
    f, _ = laya_exam.grade(nf, nexp, dict(calm, reviews=[dict(calm["reviews"][0], tools=["delta", "absorption"])]))
    ok(bool(f), f"grader: fails order flow that is not there ({'; '.join(f)[:90]})")
    f, _ = laya_exam.grade(nf, nexp, dict(calm, reviews=[dict(good["reviews"][0], seq=nseq)]))
    ok(bool(f), "grader: fails an alert on it")

    # a naive Laya (approves every set-up) through the real script
    r = subprocess.run([sys.executable, str(HERE.parent / "laya_exam.py"), "--cases", str(cases_dir), "--out", str(tmp / "out"),
                        "--claude", f"{sys.executable} {HERE / 'fake_claude.py'}"], capture_output=True, text=True, timeout=300)
    failed = {l.split()[1] for l in r.stdout.splitlines() if l.startswith("  FAIL")}
    ok(r.returncode == 1 and {"explosive_approach__confirm", "counter_bias__confirm"} <= failed,
       f"a Laya that approves everything fails the traps ({', '.join(sorted(failed))})")
    ok("long_val__middle_of_value" not in failed and "Report: " in r.stdout, "and passes where doing nothing is right; the report is written")


if __name__ == "__main__":
    sys.exit(main())
