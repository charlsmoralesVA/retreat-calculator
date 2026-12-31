#!/usr/bin/env python3
"""Candle cards as Laya reads them (laya/cards.py): folding wide ladders, and what the recent candles keep."""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cards as C  # noqa: E402
from laya_runner import build_prompt, session_message  # noqa: E402

n_ok = n_bad = 0


def ok(cond, what):
    global n_ok, n_bad
    n_ok, n_bad = n_ok + bool(cond), n_bad + (not cond)
    print(f"  {'ok  ' if cond else 'FAIL'}  {what}", flush=True)


def ladder(rows, g=3, tick=0.25, start=100000, gap=0.1, seed=3):
    r = random.Random(seed)
    out = []
    for k in range(start + rows - 1, start - 1, -1):
        if 0 < k - start < rows - 1 and r.random() < gap:
            continue                                                     # rows no trade printed in
        b, a = r.randint(0, 60), r.randint(0, 60)
        out.append([(k * g + g - 1) * tick, b, a, a - b])
    return {"rows_high_to_low": out, "ticks_per_row": g, "tick": tick, "buy_imbalances": [out[3][0]], "sell_imbalances": [],
            "stacked_buy_imbalances": [], "stacked_sell_imbalances": [], "imbalance_ratio": 3}


def main() -> int:
    print("Folding very wide ladders for Laya")
    small = ladder(40)
    ok(C.fold(small) is small, "a ladder of up to 48 rows is sent as it is")
    for rows in (49, 96, 133, 400):
        L = ladder(rows, gap=0.1 if rows > 49 else 0)
        f = C.fold(L)
        R, F = L["rows_high_to_low"], f["rows_high_to_low"]
        w, t = f["ticks_per_row"], L["tick"]
        ok(len(F) <= 48 and w % 3 == 0, f"{len(R)} rows -> {len(F)} rows of {w} ticks")
        ok(all(abs(sum(r[i] for r in R) - sum(r[i] for r in F)) < 1e-6 for i in (1, 2, 3)), "  sold, bought and delta add up to the same totals")
        inside = all(any(f0[0] + 1e-9 >= r[0] and r[0] - 2 * t >= f0[0] - (w - 1) * t - 1e-9 for f0 in F) for r in R)
        ok(inside and all(abs((round(x[0] / t) + 1) % w) == 0 for x in F), "  every row falls whole inside one wider row, on the fixed grid")
        ok(f["buy_imbalances"] == L["buy_imbalances"] and f["imbalance_row_ticks"] == 3, "  the imbalances stay as measured, with their row size named")
    vol = {"rows_high_to_low": [[r[0], r[1] + r[2]] for r in ladder(133)["rows_high_to_low"]], "ticks_per_row": 3, "tick": 0.25}
    f = C.fold(vol)
    ok(len(f["rows_high_to_low"]) <= 48 and "imbalance_row_ticks" not in f and len(f["rows_high_to_low"][0]) == 2, "volume by price (no order flow) folds the same way")

    print("Recent candles")
    base = {"seq": 7, "time": "2026-03-09T10:00:00", "bar": {"close": 100, "delta": -500}, "footprint": {"bar_poc": 99}, "context": {"nearest_zone": "Prev VAL"},
            "engine_checklist": {"text": "long"}, "footprint_ladder": ladder(60), "engine_signal": True}
    c = C.compact(dict(base, absorption=[{"zone": "Prev VAL"}], engine_setups=[{"ticket": "1"}], big_trades=[[100, 90 - i, "A"] for i in range(9)],
                       laya_review={"phase": "battle_at_zone", "action": "watch", "read": "r", "next": "n"}))
    ok("footprint_ladder" not in c and "engine_checklist" not in c, "without the ladder and the checklist")
    ok(c["absorption"] and c["engine_setups"] and len(c["big_trades"]) == 5, "with the absorption, the engine's set-ups and the 5 biggest trades")
    ok(c["your_read"] == {"phase": "battle_at_zone", "action": "watch", "read": "r"}, "with Laya's earlier read")
    nf = C.compact(dict(base, bar={"close": 100, "delta": None}, order_flow="none: history", from_history="rebuilt", absorption=[], big_trades=[]))
    ok(nf["order_flow"].startswith("none") and nf["from_history"] and nf["bar"]["delta"] is None, "a candle without order flow says so (unknown, not balanced)")

    print("What is sent")
    wide = dict(base, footprint_ladder=ladder(133))
    p = build_prompt("INSTR", "", {"a": 1}, [base], [wide], [])
    d = json.loads(p.split("DATA:\n", 1)[1].split("\n\nReply with only", 1)[0])
    ok(len(d["new"][0]["footprint_ladder"]["rows_high_to_low"]) <= 48 and "footprint_ladder" not in d["recent"][0], "one-shot prompt: the new candle folded, the recent ones compact")

    class S:
        full_next, sent_state, sent_plan = False, {"a": 1}, None
    m = session_message(S(), {"a": 2}, [base], [wide], [])
    d = json.loads(m.split("DATA:\n", 1)[1].split("\n\nReply with only", 1)[0])
    ok(len(d["new"][0]["footprint_ladder"]["rows_high_to_low"]) <= 48 and d["state_changes"] == {"a": 2}, "warm session: the same, with only what changed in the state")
    print("The models monitor as Laya reads it")
    mon = {"session": "2026-03-09", "as_of": "2026-03-09T10:05:00", "list": [
        {"model": "ZoneReaction", "on": True, "met_today": 0, "side": "Long", "level": 5010.25, "rules_met": 3, "rules": 7,
         "missing": ["absorption", "confirmation", "approach", "reward"], "about": "a long description"},
        {"model": "Stair", "on": False, "met_today": 2, "last_met": "2026-03-09T09:50:00", "last_side": "Long", "about": "d"},
        {"model": "GapFill", "on": False, "met_today": 0, "about": "d"}, {"model": "IVB-1", "on": False, "met_today": 0, "about": "d"}]}
    st = {"last_price": 5010, "last_bar_exchange_time": "2026-03-09T10:10:00", "models": mon}
    v = C.state_for_laya(st)
    ok([x["model"] for x in v["models"]["list"]] == ["ZoneReaction", "Stair"] and v["models"]["no_pattern"] == ["GapFill", "IVB-1"],
       "models with a pattern or met today in full, the quiet ones by name")
    z = v["models"]["list"][0]
    ok(z["missing"] == ["absorption", "confirmation", "approach", "and 1 more"] and z["rules_met"] == 3 and z["level"] == 5010.25
       and not any("about" in x for x in v["models"]["list"]), "what is missing, shortened; no descriptions")
    ok(mon["list"][0]["about"] and len(mon["list"][0]["missing"]) == 4 and v["last_price"] == 5010, "the original is not changed, the rest of the state is kept")
    ok("models" not in C.state_for_laya(dict(st, last_bar_exchange_time="2026-03-09T18:05:00")), "after 18:00 New York it is the next trading day: yesterday's readings are left out")
    ok("models" not in C.state_for_laya(dict(st, last_bar_exchange_time="2026-03-10T08:45:00")), "and before today's first closed candle too")
    ok("models" in C.state_for_laya(dict(st, last_bar_exchange_time=None)) and C.state_for_laya({"a": 1}) == {"a": 1}, "without a clock or without models nothing breaks")

    print(f"\n{n_ok} passed, {n_bad} failed")
    return 1 if n_bad else 0


if __name__ == "__main__":
    sys.exit(main())
