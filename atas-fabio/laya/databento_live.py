#!/usr/bin/env python3
"""
Databento live feed for fabio-live: CME Globex (GLBX.MDP3) trades with the aggressor side, plus the order book
(MBP-10: top 10 price levels each side), as JSON lines on stdout. fabio-live builds the candles, footprint, delta,
absorption, profile and book walls from these; Laya reads every closed candle.

  python3 laya/databento_live.py --check            test the API key and the live licence, then exit
  python3 laya/databento_live.py                    the feed (normally started by fabio-live / start-laya.sh --databento)
  options: --product ES (ES, NQ, MES, MNQ ...) --start <UTC ns or ISO time> (intraday replay, up to 24 h back)
           --book-ms 100 (book snapshots at most every 100 ms) --no-book

The API key: the DATABENTO_API_KEY environment variable, else the macOS Keychain item "laya-databento"
(setup-databento.sh puts it there). It is never written to a file or printed.

Output (one JSON object per line):
  {"e":"trade","ts":<UTC ns>,"px":5012.25,"sz":3,"side":"B","sym":"ESZ6"}   side B = buyer lifted the offer, A = seller hit the bid
  {"e":"book","ts":<ns>,"sym":"ESZ6","b":[[px,size],...],"a":[[px,size],...]}
  {"e":"live"}  replay over: real time from here      {"e":"info"|"error","msg":...}
Exit codes: 0 stopped, 1 connection lost (fabio-live restarts it), 3 key or licence refused (no quick retry).
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time

from with_engine import leave_with_engine

UNDEF = 2 ** 63 - 1
OUT_LOCK = threading.Lock()


def emit(obj: dict) -> None:
    line = json.dumps(obj, separators=(",", ":"))
    with OUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def api_key() -> str:
    key = os.environ.get("DATABENTO_API_KEY", "").strip()
    if key:
        return key
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", "laya-databento", "-w"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
    return ""


def char(v) -> str:
    """Side / action fields are a str in some client versions and an enum in others."""
    v = getattr(v, "value", v)
    if isinstance(v, int):
        return chr(v)
    return str(v)[:1] if v is not None else "N"


def px(v: int):
    if v is None or v == UNDEF or v <= 0:
        return None
    return round(v / 1e9, 6)


def is_auth_problem(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in ("auth", "api key", "licen", "entitle", "permission", "not subscribed", "subscription"))


def parse_start(s: str):
    if not s:
        return None
    return int(s) if s.isdigit() else s


def run(a) -> int:
    key = api_key()
    if not key:
        emit({"e": "error", "fatal": True, "msg": "no Databento API key: run ./setup-databento.sh (or set DATABENTO_API_KEY)"})
        return 3
    try:
        import databento as db
    except ImportError:
        emit({"e": "error", "fatal": True, "msg": "the databento client is missing: pip3 install -U databento"})
        return 3

    parent = a.product.upper() + ".FUT"
    start = parse_start(a.start)
    try:
        client = db.Live(key=key)
        # trades: every ES contract (the parent symbol) so fabio-live picks the front month and rolls exactly like the
        # backtest; replayed from --start so no candle is lost after a restart
        client.subscribe(dataset="GLBX.MDP3", schema="trades", stype_in="parent", symbols=[parent], start=start)
        if not a.no_book:
            # the book needs no replay: only its live state matters
            client.subscribe(dataset="GLBX.MDP3", schema="mbp-10", stype_in="parent", symbols=[parent])
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        emit({"e": "error", "fatal": True, "msg": "Databento refused the subscription: " + msg[:300]})
        return 3 if is_auth_problem(msg) else 1

    names = {}                  # instrument_id -> raw symbol (ESZ6, ESZ6-ESH7 ...)
    books = {}                  # instrument_id -> latest MBP-10 record not yet sent
    state = {"live": start is None, "last_rec": time.time(), "stop": False}
    if state["live"]:
        emit({"e": "live"})
    emit({"e": "info", "msg": f"connected to Databento GLBX.MDP3: trades{'' if a.no_book else ' + mbp-10'} for {parent}"
                              + (f", replaying from {a.start}" if start is not None else "")})

    def pump():
        """Sends the latest book of each contract every --book-ms, and declares the feed live when the replay is over."""
        while not state["stop"]:
            time.sleep(a.book_ms / 1000.0)
            for iid in list(books.keys()):
                rec = books.pop(iid, None)
                sym = names.get(iid, "")
                if rec is None or not sym or "-" in sym:
                    continue
                bids, asks = [], []
                for lv in rec.levels:
                    b, k = px(lv.bid_px), px(lv.ask_px)
                    if b is not None and lv.bid_sz > 0:
                        bids.append([b, lv.bid_sz])
                    if k is not None and lv.ask_sz > 0:
                        asks.append([k, lv.ask_sz])
                emit({"e": "book", "ts": rec.ts_event, "sym": sym, "b": bids, "a": asks})
            # caught up: the replay has nothing more to send (quiet market, or the end-of-replay message was missed)
            if not state["live"] and time.time() - state["last_rec"] > 5:
                state["live"] = True
                emit({"e": "live"})

    threading.Thread(target=pump, daemon=True).start()

    try:
        for rec in client:
            state["last_rec"] = time.time()
            if isinstance(rec, db.TradeMsg):
                sym = names.get(rec.instrument_id, "")
                if not sym or "-" in sym:
                    continue
                p = px(rec.price)
                if p is None:
                    continue
                emit({"e": "trade", "ts": rec.ts_event, "px": p, "sz": rec.size, "side": char(rec.side), "sym": sym})
                if not state["live"] and abs(time.time() - rec.ts_event / 1e9) < 2:
                    state["live"] = True
                    emit({"e": "live"})
            elif isinstance(rec, db.MBP10Msg):
                books[rec.instrument_id] = rec
            elif isinstance(rec, db.SymbolMappingMsg):
                names[rec.instrument_id] = getattr(rec, "stype_out_symbol", "") or ""
            elif isinstance(rec, db.ErrorMsg):
                msg = getattr(rec, "err", "") or str(rec)
                code = str(getattr(getattr(rec, "code", None), "name", "") or "")
                emit({"e": "error", "msg": "Databento: " + str(msg)[:300] + (f" ({code})" if code else "")})
                if code in ("AUTH_FAILED", "API_KEY_DEACTIVATED", "INVALID_SUBSCRIPTION") or is_auth_problem(str(msg)):
                    state["stop"] = True
                    return 3
            elif isinstance(rec, db.SystemMsg):
                msg = str(getattr(rec, "msg", "") or "")
                low = msg.lower()
                code = str(getattr(getattr(rec, "code", None), "name", "") or "")
                if "heartbeat" in low or code == "HEARTBEAT":
                    continue
                if code == "SLOW_READER_WARNING":
                    emit({"e": "error", "msg": "Databento says this computer reads too slowly (busy CPU or network): " + msg[:150]})
                    continue
                emit({"e": "info", "msg": "Databento: " + msg[:200]})
                if (code == "REPLAY_COMPLETED" or ("replay" in low and ("finish" in low or "complet" in low))) and not state["live"]:
                    state["live"] = True
                    emit({"e": "live"})
    except KeyboardInterrupt:
        state["stop"] = True
        return 0
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        state["stop"] = True
        emit({"e": "error", "fatal": is_auth_problem(msg), "msg": "Databento connection: " + msg[:300]})
        return 3 if is_auth_problem(msg) else 1
    state["stop"] = True
    emit({"e": "info", "msg": "Databento closed the session"})
    return 1


def check(a) -> int:
    """Logs in, subscribes to trades, waits for data. Prints a plain-English result."""
    key = api_key()
    if not key:
        print("No Databento API key found. Run ./setup-databento.sh (it stores the key in your Keychain).")
        return 3
    try:
        import databento as db
    except ImportError:
        print("The databento client is missing: pip3 install -U databento")
        return 3
    got = {"n": 0, "sym": "", "err": ""}

    def go():
        try:
            c = db.Live(key=key)
            c.subscribe(dataset="GLBX.MDP3", schema="trades", stype_in="parent", symbols=[a.product.upper() + ".FUT"])
            names = {}
            for rec in c:
                if isinstance(rec, db.SymbolMappingMsg):
                    names[rec.instrument_id] = getattr(rec, "stype_out_symbol", "")
                elif isinstance(rec, db.TradeMsg):
                    got["n"] += 1
                    got["sym"] = names.get(rec.instrument_id, got["sym"])
                    got["side"] = char(rec.side)
                    if got["n"] >= 5:
                        return
                elif isinstance(rec, db.ErrorMsg):
                    got["err"] = str(getattr(rec, "err", rec))
                    return
        except Exception as e:  # noqa: BLE001
            got["err"] = str(e)

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(25)
    if got["err"]:
        print("Databento refused: " + got["err"][:300])
        if is_auth_problem(got["err"]):
            print("Check the key (databento.com -> API keys) and that your plan includes live CME Globex data.")
            return 3
        return 1
    if got["n"] == 0:
        print("Connected and logged in to Databento's live gateway. No trades in 25 s: the market is probably closed "
              "(CME Globex: Sunday 18:00 to Friday 17:00 New York, daily break 17:00-18:00).")
        return 0
    print(f"Live CME data works: {got['n']} trades received ({got['sym']}), aggressor side present: {got.get('side', '?') in 'AB'}.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Databento live feed for fabio-live (JSON lines on stdout).")
    ap.add_argument("--product", default="ES", help="CME product root (default ES)")
    ap.add_argument("--start", default="", help="replay from this UTC time (ns since 1970, or ISO 8601), up to 24 h back")
    ap.add_argument("--book-ms", type=int, default=100, help="send the order book at most this often (ms)")
    ap.add_argument("--no-book", action="store_true", help="trades only (no order book walls)")
    ap.add_argument("--check", action="store_true", help="test the key and the live licence, then exit")
    a = ap.parse_args()
    if a.check:
        return check(a)
    leave_with_engine()
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
