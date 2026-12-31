"""
Candle cards as Laya reads them (shared by laya_runner.py and fabio_atas_mcp.py). The bridge's cards carry every footprint
row, which the chart and the accuracy check need; a very wide candle has more rows than is worth sending to her.
"""
import datetime as dt

MAX_ROWS = 48


def fold(ladder: dict, max_rows: int = MAX_ROWS) -> dict:
    """A ladder (footprint_ladder or volume_by_price) with at most `max_rows` rows: neighbouring rows added together on the
    same fixed price grid as the engine's rows. The imbalances stay as the engine measured them, on its own rows
    (`imbalance_row_ticks`)."""
    rows = (ladder or {}).get("rows_high_to_low") or []
    g, tick = int(ladder.get("ticks_per_row") or 1) if ladder else 1, float((ladder or {}).get("tick") or 0)
    if len(rows) <= max_rows or tick <= 0:
        return ladder
    m = 1
    while True:
        m += 1
        w = g * m
        out = {}
        for r in rows:
            k = int(round(r[0] / tick)) // w
            cell = out.setdefault(k, [round((k * w + w - 1) * tick, 6)] + [0] * (len(r) - 1))
            for i in range(1, len(r)):
                cell[i] = round(cell[i] + r[i], 4)
        if len(out) <= max_rows:
            break
    res = dict(ladder, rows_high_to_low=[out[k] for k in sorted(out, reverse=True)], ticks_per_row=w)
    if "buy_imbalances" in ladder:
        res["imbalance_row_ticks"] = g
    return res


def state_for_laya(state: dict) -> dict:
    """The engine's state as Laya reads it. Of Fabio's models (`models`, the engine's monitor on the last closed candle) she
    gets those with a pattern on that candle or all rules met earlier today, without the descriptions she knows from her
    skill, and the names of the quiet ones. Before today's first closed candle the monitor still holds the last session's:
    left out, yesterday's reading must not look like today's."""
    m = (state or {}).get("models")
    if not isinstance(m, dict):
        return state
    out = {k: v for k, v in state.items() if k != "models"}
    try:                                                                       # 18:00 New York starts the next trading date
        today = (dt.datetime.fromisoformat(str(state.get("last_bar_exchange_time"))[:19]) + dt.timedelta(hours=6)).date().isoformat()
    except ValueError:
        today = ""
    if today and str(m.get("session") or m.get("as_of") or today)[:10] < today:
        return out
    seen, quiet = [], []
    for x in m.get("list") or []:
        if not (x.get("rules") or x.get("met_today")):
            quiet.append(x.get("model"))
            continue
        y = {k: v for k, v in x.items() if k != "about"}
        miss = y.get("missing") or []
        if len(miss) > 3:
            y["missing"] = miss[:3] + [f"and {len(miss) - 3} more"]
        seen.append(y)
    out["models"] = {"as_of": m.get("as_of"), "list": seen, "no_pattern": quiet}
    return out


def for_laya(card: dict) -> dict:
    """The new candle's card for Laya: everything, with the ladder of a very wide candle folded."""
    c = dict(card)
    for k in ("footprint_ladder", "volume_by_price"):
        if c.get(k):
            c[k] = fold(c[k])
    return c


def compact(card: dict) -> dict:
    """A recent candle without the ladder and the checklist, plus Laya's earlier read of it. What the engine saw on it stays
    (absorption, its set-ups, the biggest trades), and so does a missing order flow: unknown must not read as balanced."""
    c = {k: card[k] for k in ("seq", "time", "bar", "footprint", "engine_signal", "engine_setups", "absorption",
                              "order_flow", "from_history") if card.get(k) not in (None, [])}
    if card.get("big_trades"):
        c["big_trades"] = card["big_trades"][:5]
    ctx = card.get("context", {})
    c["zone"] = {k: ctx.get(k) for k in ("nearest_zone", "nearest_zone_price", "distance_to_zone_ticks", "approach")}
    r = card.get("laya_review")
    if r:
        c["your_read"] = {k: r.get(k) for k in ("phase", "action", "read")}
    return c
