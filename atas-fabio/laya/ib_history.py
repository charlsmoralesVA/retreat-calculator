#!/usr/bin/env python3
"""
History for the bias, from Interactive Brokers: 1-minute bars of the front-month future for the last N trading days,
turned into 5-minute bars in Fabio's bar-file format (data/ES.ib.bars.gz). fabio-live loads it at start, so Laya has
the prior sessions' value areas and the 3-month composition from day one.

  python3 laya/ib_history.py                 update (first run: 1 request per day, 10 s apart: ~12 min for 66 days = 3 months)
  python3 laya/ib_history.py --days 30       a shorter history (faster first run)
  options: --product ES --port 4001 --client-id 32 --out data/ES.ib.bars.gz --pace 10.5

What this history is: IB gives 1-minute bars (open, high, low, close, volume), not every trade, so each minute's volume
is spread evenly over its range, delta is not known (0) and big trades are not known (-1): the engine leaves these
bars out of its "normal delta" baseline. The profiles (POC, VAH, VAL, composition) come out close
to the real ones; the footprint and delta of past candles do not exist. Candles recorded live by fabio-live
(data/live/ES.live.bars) have the real footprint and delta and take precedence.
Rolls: the front month is the nearest contract until 8 days before its expiry; the roll spread is measured from both
contracts' closes on the last day of the old one and written into the file (older bars are back-adjusted on load).
Downloaded days are kept in data/ib/<product>/ so later runs only fetch what is new.
"""
import argparse
import csv
import datetime as dt
import gzip
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

NY = ZoneInfo("America/New_York") if ZoneInfo else None
UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parent.parent
EXCHANGE = {"ES": "CME", "MES": "CME", "NQ": "CME", "MNQ": "CME", "RTY": "CME", "M2K": "CME",
            "YM": "CBOT", "MYM": "CBOT", "CL": "NYMEX", "MCL": "NYMEX", "GC": "COMEX", "MGC": "COMEX"}
TICK = {"CL": "0.01", "MCL": "0.01", "GC": "0.1", "MGC": "0.1", "YM": "1", "MYM": "1"}
ROLL_DAYS = 8


def trading_days(n: int, today: dt.date):
    days, d = [], today
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= dt.timedelta(days=1)
    return sorted(days)


def expiry(c) -> dt.date:
    s = c.lastTradeDateOrContractMonth
    return dt.date(int(s[:4]), int(s[4:6]), int(s[6:8]) if len(s) >= 8 else 15)


def front_for(day: dt.date, contracts):
    for c in contracts:
        if day <= expiry(c) - dt.timedelta(days=ROLL_DAYS):
            return c
    return contracts[-1]


def session_end_utc(day: dt.date) -> dt.datetime:
    """CME trading date D = 18:00 New York on D-1 to 17:00 on D."""
    return dt.datetime(day.year, day.month, day.day, 17, 0, tzinfo=NY).astimezone(UTC)


def fetch_day(ib, c, day: dt.date, cache: Path, refresh: bool):
    """1-minute bars of contract c for trading date `day`, from the cache or IB: list of (utc_ts, o, h, l, c, v)."""
    f = cache / f"{day:%Y-%m-%d}_{c.localSymbol}.csv"
    if f.exists() and not refresh:
        with f.open() as fh:
            return [tuple(float(x) for x in row) for row in csv.reader(fh)], False
    end = min(session_end_utc(day), dt.datetime.now(UTC))
    bars = ib.reqHistoricalData(c, end, "1 D", "1 min", "TRADES", useRTH=False, formatDate=2, timeout=120)
    start = session_end_utc(day) - dt.timedelta(hours=23)
    rows = []
    for b in bars or []:
        t = b.date if isinstance(b.date, dt.datetime) else dt.datetime.combine(b.date, dt.time(), UTC)
        if t.tzinfo is None:
            t = t.replace(tzinfo=UTC)
        if start <= t < session_end_utc(day) and b.volume and b.volume > 0:
            rows.append((t.timestamp(), b.open, b.high, b.low, b.close, float(b.volume)))
    complete = session_end_utc(day) <= dt.datetime.now(UTC) - dt.timedelta(minutes=5)
    if complete:
        cache.mkdir(parents=True, exist_ok=True)
        part = f.with_suffix(".part")                       # written whole, then named: stopping half-way never leaves half a day
        with part.open("w", newline="") as fh:
            csv.writer(fh).writerows(rows)
        os.replace(part, f)
    return rows, True


def D(x) -> str:
    s = format(Decimal(str(x)).normalize(), "f")
    return "0" if s in ("-0", "") else s


def five_minute(rows, sym: str, tick: Decimal, now_utc: float):
    """1-minute rows -> complete 5-minute bars (exchange time) with an even-spread footprint and no delta."""
    out, win = [], {}
    q = lambda x: float((Decimal(str(x)) / tick).quantize(Decimal(1)) * tick)   # noqa: E731  on the tick grid
    for ts, o, h, l, c, v in rows:
        o, h, l, c = q(o), q(h), q(l), q(c)
        if ts + 60 > now_utc:
            continue                                            # the minute still forming
        t = dt.datetime.fromtimestamp(ts, UTC).astimezone(NY).replace(tzinfo=None)
        ws = t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)
        w = win.setdefault(ws, {"o": o, "h": h, "l": l, "c": c, "v": 0.0, "lv": {}, "last": ts})
        w["h"], w["l"], w["c"], w["v"], w["last"] = max(w["h"], h), min(w["l"], l), c, w["v"] + v, ts
        lo, hi = Decimal(str(l)), Decimal(str(h))
        n = int((hi - lo) / tick) + 1
        for i in range(n):
            px = lo + tick * i
            w["lv"][px] = w["lv"].get(px, 0.0) + v / n
    for ws in sorted(win):
        w = win[ws]
        end = ws + dt.timedelta(minutes=5)
        end_utc = end.replace(tzinfo=NY).astimezone(UTC).timestamp()
        if end_utc > now_utc:
            continue                                            # the 5-minute window is not complete yet
        prices = sorted(w["lv"])
        first, last = prices[0], prices[-1]
        cells = []
        for i in range(int((last - first) / tick) + 1):
            vol = w["lv"].get(first + tick * i, 0.0)
            cells.append(f"{D(round(vol / 2, 2))}:{D(round(vol / 2, 2))}" if vol > 0 else "")
        out.append(f"B,{ws:%Y-%m-%dT%H:%M:%S},{sym},{D(w['o'])},{D(w['h'])},{D(w['l'])},{D(w['c'])},{D(round(w['v'], 2))},0,-1,-1"
                   f"|{D(first)}|{','.join(cells)}")
    return out


def last_close(rows):
    return rows[-1][4] if rows else None


def main() -> int:
    ap = argparse.ArgumentParser(description="IB 1-minute history -> Fabio bar file")
    ap.add_argument("--product", default="ES")
    ap.add_argument("--days", type=int, default=66, help="trading days (66 = about 3 months)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4001)
    ap.add_argument("--client-id", type=int, default=32)
    ap.add_argument("--out", default="")
    ap.add_argument("--cache", default="", help="where the downloaded days are kept (default data/ib/<product>)")
    ap.add_argument("--pace", type=float, default=10.5, help="seconds between IB requests (IB allows about 60 per 10 minutes)")
    a = ap.parse_args()
    try:
        import ib_async
        from ib_async import IB, Future, StartupFetchNONE
    except ImportError:
        print("The IB client is missing: pip3 install -U ib_async")
        return 3
    fake = bool(getattr(ib_async, "__fake__", False))          # the test stand-in: its made-up days never go where the real ones are kept
    product = a.product.upper()
    out = Path(a.out or ROOT / "data" / f"{product}.ib.bars.gz")
    cache = Path(a.cache) if a.cache else out.parent / "ib-test" / product if fake else ROOT / "data" / "ib" / product
    tick = Decimal(TICK.get(product, "0.25"))

    ib = IB()
    try:
        ib.connect(a.host, a.port, clientId=a.client_id, readonly=True, timeout=20, fetchFields=StartupFetchNONE)
    except Exception as e:  # noqa: BLE001
        print(f"Cannot reach IB Gateway/TWS on {a.host}:{a.port}: {e}")
        return 1
    fut = Future(symbol=product, exchange=EXCHANGE.get(product, "CME"), currency="USD")
    fut.includeExpired = True
    contracts = sorted({d.contract.localSymbol: d.contract for d in ib.reqContractDetails(fut)
                        if not d.contract.tradingClass or d.contract.tradingClass == product}.values(), key=expiry)
    if not contracts:
        print(f"IB found no {product} futures.")
        return 3
    now = dt.datetime.now(NY)
    today = (now + dt.timedelta(hours=6)).date()               # after 18:00 New York it is the next trading date
    days = trading_days(a.days, today)
    plan = [(d, front_for(d, contracts)) for d in days]
    todo = [(d, c) for d, c in plan if not (cache / f"{d:%Y-%m-%d}_{c.localSymbol}.csv").exists() or d >= today - dt.timedelta(days=1)]
    if len(todo) > 3:
        print(f"Downloading {len(todo)} days of 1-minute bars from IB (about {len(todo) * a.pace / 60:.0f} min; IB limits the request rate) ...")
    lines, rolls, requests = [], [], 0
    prev_c, prev_rows = None, None
    for i, (d, c) in enumerate(plan):
        refresh = d >= today - dt.timedelta(days=1)
        try:
            rows, asked = fetch_day(ib, c, d, cache, refresh)
        except Exception as e:  # noqa: BLE001
            print(f"  {d} {c.localSymbol}: {e}")
            rows, asked = [], True
        if asked:
            requests += 1
            if len(todo) > 3:
                print(f"  {d} {c.localSymbol}: {len(rows)} minutes", flush=True)
            ib.sleep(a.pace)
        if prev_c is not None and c.localSymbol != prev_c.localSymbol and prev_rows:
            # roll: both contracts' closes on the old contract's last day
            prev_day = plan[i - 1][0]
            try:
                new_rows, asked = fetch_day(ib, c, prev_day, cache, False)
                if asked:
                    ib.sleep(a.pace)
            except Exception:  # noqa: BLE001
                new_rows = []
            if new_rows and prev_rows:
                offset = Decimal(str(last_close(new_rows))) - Decimal(str(last_close(prev_rows)))
                method = "same-day-last-prices"
            else:
                offset = Decimal(str(rows[0][1])) - Decimal(str(last_close(prev_rows))) if rows else Decimal(0)
                method = "price-gap"
            offset = (offset / tick).quantize(Decimal(1)) * tick
            rolls.append(f"R,{d:%Y-%m-%d},{prev_c.localSymbol},{c.localSymbol},{D(offset)},{method}")
        lines += five_minute(rows, c.localSymbol, tick, time.time())
        prev_c, prev_rows = c, rows
    ib.disconnect()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")                # written whole, then named: the live engine never reads half a file
    with gzip.open(part, "wt", encoding="utf-8") as fh:
        fh.write("#FABIO-BARS 1\n")
        fh.write(f"#instrument={product} tick={D(tick)} minutes=5 tz=America/New_York source=ib-1min-even-spread synthetic={'true' if fake else 'false'}\n")
        for r in rolls:
            fh.write(r + "\n")
        for line in lines:
            fh.write(line + "\n")
    os.replace(part, out)
    print(f"History: {len(lines)} five-minute bars over {len(days)} trading days -> {out} ({requests} IB requests; rolls: {len(rolls)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
