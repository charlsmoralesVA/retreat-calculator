#!/usr/bin/env python3
"""
Laya runner: Laya reviews EVERY closed candle in ATAS with the Fabio skill.

  ATAS strategy (bridge, localhost:8766) --new candle--> this runner --claude -p--> Laya (Claude Code + Fabio skill)
                                         <--review / set-up decision--

Waiting for candles costs nothing (it is a local long-poll). Claude is called once per closed candle (once for a batch
if Laya fell behind, so no candle is ever skipped). Each call uses your Claude subscription through Claude Code.

Fast reads: Laya keeps ONE Claude Code session open (laya_session.py), with her skill and its chapters loaded before
the open, so a candle read costs only her answer. Measured on the practice feed (low effort): her verdict and any
set-up decision 0.8-1.4 s after the close, the full read 3.5-4.9 s with Sonnet; 1.5-1.7 s and 4.3-5.7 s with Opus. A fresh session is warmed in the background every --session-candles
candles; if the session fails, that candle is read with a fresh call (10-60 s) and a new session is warmed.

  python3 laya_runner.py                       # watch the strategy's bridge on localhost:8766
  python3 laya_runner.py --model sonnet --skill-command /favio-orderflow-scalp
  python3 laya_runner.py --model opus --effort medium      # deeper, slower (more thinking per candle)
  python3 laya_runner.py --one-shot                        # the old way: a fresh Claude Code call per candle
  python3 laya_runner.py --bridge http://localhost:8766 --token SECRET --max-seconds 150

Needs: Python 3.9+, Claude Code installed and logged in (`claude` on PATH), no ANTHROPIC_API_KEY set if you want the
subscription to be used. Standard library only.
"""
import argparse
import datetime as dt
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import one_laya  # noqa: E402
from cards import compact, for_laya, state_for_laya  # noqa: E402
from laya_session import (EarlyVerdict, LimitError, SessionTimeout, WarmSession, base_args,  # noqa: E402
                          claude_env, extract_json, reply_error)

HERE = Path(__file__).resolve().parent
INSTRUCTIONS = HERE / "LAYA_CANDLE_INSTRUCTIONS.md"
PREMARKET = HERE / "LAYA_PREMARKET_INSTRUCTIONS.md"
PHASES = {"away_from_zones", "approaching_zone", "battle_at_zone", "setup_long", "setup_short", "invalidated", "in_trade", "error", "skipped"}
ACTIONS = {"wait", "watch", "alert_long", "alert_short"}


class Bridge:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.token = token

    def call(self, method: str, path: str, body=None, timeout: float = 15.0) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("X-Bridge-Token", self.token)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                d = json.loads(e.read().decode("utf-8"))
            except Exception:
                d = {"error": str(e)}
            d["ok"] = False
            d["http_status"] = e.code
            return d


def pending_payload(pending: list) -> list:
    return [{"id": t["id"], "status": t["status"], "setup": {k: t["setup"].get(k) for k in
                                                           ("side", "tag", "entry", "stop", "target", "rr", "checklist_text")}}
            for t in pending if t.get("setup")]


def candle_message(payload: dict, new: list) -> str:
    seqs = [c["seq"] for c in new]
    return (f"NEW_CANDLE_SEQS: {json.dumps(seqs)}\n"
            + f"PENDING_SETUP_IDS: {json.dumps([p['id'] for p in payload['pending_setups']])}\n"
            + "DATA:\n" + json.dumps(payload, separators=(",", ":"), default=str)
            + "\n\nReply with only the JSON object described above (setup_decisions first, then reviews).")


def build_prompt(instructions: str, skill_command: str, state: dict, recent: list, new: list, pending: list, plan=None) -> str:
    payload = {
        "plan": plan or "no plan for today yet",
        "state": state,
        "recent": [compact(c) for c in recent],
        "new": [for_laya(c) for c in new],
        "pending_setups": pending_payload(pending),
    }
    head = (skill_command.strip() + "\n\n") if skill_command else ""
    return head + instructions + "\n\n---\n" + candle_message(payload, new)


def session_message(s: WarmSession, state: dict, recent: list, new: list, pending: list, plan=None) -> str:
    """A candle for the warm session: the new candle(s) and pending set-ups, and only the state that changed."""
    payload = {"new": [for_laya(c) for c in new], "pending_setups": pending_payload(pending)}
    if s.full_next or s.sent_state is None:
        payload["plan"] = plan or "no plan for today yet"
        payload["state"] = state
        payload["recent"] = [compact(c) for c in recent]
    else:
        payload["state_changes"] = {k: v for k, v in state.items() if s.sent_state.get(k) != v}
        if plan != s.sent_plan:
            payload["plan"] = plan or "no plan for today yet"
    return candle_message(payload, new)


def ask_laya(cmd: list, prompt: str, model: str, max_seconds: float, effort: str = "") -> dict:
    # read-only tools so Laya can open her skill and its reference files; everything else is denied (dontAsk)
    args = list(cmd) + base_args(cmd, model, effort) + ["--output-format", "json", "--max-turns", "10"]
    p = subprocess.run(args, input=prompt, capture_output=True, text=True, timeout=max_seconds, env=claude_env())
    if p.returncode != 0 and not p.stdout.strip():
        raise reply_error(p.stderr, f"claude exited {p.returncode}")
    out = p.stdout.strip()
    try:
        envelope = json.loads(out)
    except json.JSONDecodeError:
        envelope = {"result": out}
    if isinstance(envelope, dict) and envelope.get("subtype") not in (None, "success"):
        raise reply_error(envelope.get("result"), f"claude run ended with {envelope.get('subtype')}")
    result = envelope.get("result", out) if isinstance(envelope, dict) else out
    text = result if isinstance(result, str) else json.dumps(result)
    if isinstance(envelope, dict) and envelope.get("is_error"):
        raise reply_error(text, "Claude returned an error")
    try:
        return extract_json(text)
    except ValueError:
        raise reply_error(text) from None


def clean_review(r: dict, model: str) -> dict:
    phase = str(r.get("phase", "")).strip()
    action = str(r.get("action", "wait")).strip()
    out = {
        "read": str(r.get("read", "")).strip() or "(no read given)",
        "phase": phase if phase in PHASES else "approaching_zone" if phase else "away_from_zones",
        "action": action if action in ACTIONS else "watch",
        "next": str(r.get("next", "")).strip(),
        "model": str(r.get("model", "")).strip()[:60],
        "by": "laya",
        "llm": model or "default",
    }
    try:
        out["confidence"] = max(0, min(100, int(r.get("confidence", 0))))
    except (TypeError, ValueError):
        out["confidence"] = 0
    # for the QA history: her four-pillar account, the tools her read rests on, and her plan when she alerts / watches
    p = r.get("pillars")
    if isinstance(p, dict):
        out["pillars"] = {k: str(p.get(k, "")).strip().lower()[:24] for k in ("bias", "location", "approach", "battle")}
    t = r.get("tools")
    if isinstance(t, list):
        out["tools"] = [str(x).strip().lower().replace(" ", "_")[:24] for x in t if str(x).strip()][:12]
    for k in ("entry", "stop", "target"):
        try:
            v = float(r.get(k))
            if v > 0:
                out[k] = v
        except (TypeError, ValueError):
            pass
    inv = str(r.get("invalid_if", "") or "").strip()
    if inv:
        out["invalid_if"] = inv[:120]
    return out


def make_plan(cmd, a, bridge, session: str, state: dict) -> bool:
    """Laya's pre-market map for `session` (bias, key levels, scenarios, no-trade conditions), saved on the bridge."""
    head = (a.skill_command.strip() + "\n\n") if a.skill_command else ""
    prompt = (head + PREMARKET.read_text(encoding="utf-8") + "\n\n---\nPREMARKET_SESSION: " + session + "\nDATA:\n"
              + json.dumps({"state": state}, separators=(",", ":"), default=str)
              + "\n\nReply with only the JSON object described above.")
    log(f"pre-market: Laya is building the plan for {session}")
    try:
        plan = ask_laya(cmd, prompt, a.model, a.max_seconds * 2)
    except Exception as e:
        log(f"  pre-market plan failed: {str(e)[:200]}")
        return False
    if not isinstance(plan, dict):
        log("  pre-market plan was not a JSON object")
        return False
    plan["session"] = session
    plan["by"] = "laya"
    res = bridge.call("POST", "/plan", plan)
    log(f"  plan: {plan.get('bias', '?')} - {str(plan.get('summary', plan.get('bias_reason', '')))[:300]}"
        + ("" if res.get("ok") else f"  [not stored: {res.get('error')}]"))
    return bool(res.get("ok"))


def session_and_time(stamp: str):
    """'2026-03-09T09:05:00.000' -> ('2026-03-09', 545 minutes) in exchange time."""
    try:
        d = dt.datetime.fromisoformat(str(stamp)[:19])
        return d.strftime("%Y-%m-%d"), d.hour * 60 + d.minute
    except Exception:
        return None, None


def hhmm_minutes(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def check_skill(cmd, a) -> int:
    prompt = ("Do you have the favio-orderflow-scalp skill (Fabio Valentini's order-flow scalping brain)? If yes, load it "
              "and list every file it contains (SKILL.md, PLAYBOOK.md, brain/*.md) using your read-only tools. Reply with "
              "only JSON: {\"skill_found\": true|false, \"skill_name\": \"...\", \"files\": [\"...\"], \"note\": \"...\"}")
    if a.skill_command:
        prompt = a.skill_command.strip() + "\n\n" + prompt
    try:
        r = ask_laya(cmd, prompt, a.model, a.max_seconds)
    except Exception as e:
        print("Could not run Claude Code:", e)
        return 1
    print(json.dumps(r, indent=2))
    files = " ".join(r.get("files", []) if isinstance(r.get("files"), list) else [])
    if not r.get("skill_found"):
        print("\nLaya does NOT see the Fabio skill. Check that Claude Code is logged in with the account that has it.")
        return 1
    print("\nFabio skill found." + (" PLAYBOOK.md and brain chapters present." if "brain/" in files and "PLAYBOOK" in files else
                                     " Only SKILL.md is visible: the playbook and brain chapters are not available to Laya."))
    return 0


def closed_at(card: dict):
    """When the candle closed on the bridge (UTC), or None for an older bridge."""
    v = card.get("published_utc")
    if not v:
        return None
    try:
        t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def log(msg: str):
    print(dt.datetime.now().strftime("%H:%M:%S"), msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Laya reviews every closed ATAS candle with the Fabio skill.")
    ap.add_argument("--bridge", default=os.environ.get("FABIO_BRIDGE_URL", "http://localhost:8766"))
    ap.add_argument("--token", default=os.environ.get("FABIO_BRIDGE_TOKEN", ""))
    ap.add_argument("--claude", default="claude", help="command that runs Claude Code (default: claude)")
    ap.add_argument("--model", default=os.environ.get("LAYA_MODEL", "sonnet"),
                    help="sonnet (default: fast, about 3.5-5 s a read), opus (deeper, about 5-8 s), or default "
                         "(your Claude Code default)")
    ap.add_argument("--effort", default=os.environ.get("LAYA_EFFORT", "low"),
                    help="thinking effort for candle reads: low (default, fastest), medium, high")
    ap.add_argument("--one-shot", action="store_true", help="no warm session: a fresh Claude Code call per candle (slow)")
    ap.add_argument("--session-candles", type=int, default=24, help="candles per warm session before a fresh one takes over")
    ap.add_argument("--session-tokens", type=int, default=150000, help="context size at which a fresh warm session takes over")
    ap.add_argument("--warmup-seconds", type=float, default=300, help="give up on starting a warm session after this long")
    ap.add_argument("--skill-command", default="", help="e.g. /favio-orderflow-scalp to force-load the skill")
    ap.add_argument("--max-seconds", type=float, default=150, help="give up on one review after this many seconds")
    ap.add_argument("--context", type=int, default=8, help="earlier candles sent as context")
    ap.add_argument("--max-batch", type=int, default=3, help="most candles reviewed in one call when catching up")
    ap.add_argument("--from-seq", type=int, default=None, help="review from this candle seq (default: only new candles)")
    ap.add_argument("--exit-when-bridge-down", action="store_true", help="stop instead of waiting when the bridge disappears")
    ap.add_argument("--once", action="store_true", help="review one batch and stop")
    ap.add_argument("--premarket-at", default="09:00", help="exchange time to build the pre-market plan (default 09:00)")
    ap.add_argument("--rth-start", default="09:30", help="cash session open in exchange time (default 09:30)")
    ap.add_argument("--no-plan", action="store_true", help="do not build a pre-market plan")
    ap.add_argument("--check-skill", action="store_true", help="ask Claude Code whether it sees the Fabio skill, then stop")
    a = ap.parse_args()
    a.model = "" if a.model.strip().lower() in ("", "default") else a.model.strip()
    a.effort = "" if a.effort.strip().lower() in ("", "default") else a.effort.strip().lower()

    bridge = Bridge(a.bridge, a.token)
    cmd = shlex.split(a.claude)
    instructions = INSTRUCTIONS.read_text(encoding="utf-8")
    if a.check_skill:
        return check_skill(cmd, a)
    stop = {"now": False}

    def _terminate(*_):
        STOPPING.set()
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _terminate)          # Stop from the desk app or Ctrl+C: leave at once, even mid-wait

    mine = one_laya.take(a.bridge)                     # held until this process ends
    if mine is None:
        log(f"another Laya (process {one_laya.reader(a.bridge) or '?'}) already reads the candles of {a.bridge}: only one at a time. "
            "Stop her first (Stop Laya on the dashboard, ./laya-service.sh stop, or Ctrl+C in her Terminal).")
        return one_laya.ALREADY_READING
    try:
        return run(a, bridge, cmd, instructions, stop)
    except KeyboardInterrupt:
        log("Laya runner stopped")
        return 0


BRIDGE_DOWN = (urllib.error.URLError, ConnectionError, TimeoutError, OSError)
STOPPING = threading.Event()      # set by Stop / Ctrl+C: whatever error the interrupted call raises, Laya stops


def stop_requested(e: BaseException) -> bool:
    return STOPPING.is_set() or isinstance(e, KeyboardInterrupt)


LIVE_SESSION = """
---
LIVE SESSION. This conversation stays open for the trading session: from now on each message is one closed candle
(NEW_CANDLE_SEQS, PENDING_SETUP_IDS, DATA). DATA carries the new candle(s), the pending set-ups and, to keep messages
short, only the `state` fields that changed since my previous message (`state_changes`); every other field is as I sent
it before. The first candle message carries the full `state`, the `recent` candles and your `plan`.
Speed matters: the trader needs your verdict within seconds of the close.
1. Now, before the first candle: open the skill chapters the instructions above point to (Grep / Read the sections on
   the models and entries, the battle of orders and order-flow tools, market context and state, execution), so you do
   not need to open files during the session. Open a file later only if a set-up needs a chapter you have not read.
2. On every candle reply at once with only the JSON object, keys in this order: setup_decisions first, then reviews
   with seq, action, phase, confidence, model, read, next. `read`: at most 30 words, the evidence that decides it
   (who is in control, where, and why). `next`: at most 12 words, with prices. Every extra word delays the trader.
Reply to this message with only: {"ready": true, "skill": "<the skill you loaded>", "chapters_read": ["<file>", "..."]}
"""


class Reader:
    """Laya's candle reads: a warm Claude Code session (seconds), with a fresh call per candle as the fallback."""

    def __init__(self, a, cmd, instructions):
        self.a, self.cmd = a, cmd
        self.warm_text = ((a.skill_command.strip() + "\n\n") if a.skill_command else "") + instructions + LIVE_SESSION
        self.enabled = not a.one_shot and WarmSession.supported(cmd)
        self.active = self.standby = None
        self.warming = False
        self.retry_at, self.backoff = 0.0, 60.0
        self.lk = threading.Lock()
        if not a.one_shot and not self.enabled:
            log("this Claude Code cannot keep a session open, so every candle is read with a fresh call (10-60 s). "
                "Update it for fast reads:  claude update")

    def _warm(self):
        s = WarmSession(self.cmd, self.a.model, self.a.effort)
        try:
            info = s.start(self.warm_text, self.a.warmup_seconds)
        except Exception as e:
            s.close()
            with self.lk:
                self.warming = False
                wait, self.retry_at = self.backoff, time.time() + self.backoff
                self.backoff = min(self.backoff * 2, 900)
            log(f"Laya's warm session did not start ({str(e)[:300]}); fresh calls until it does (retry in {wait:.0f} s)")
            return
        chapters = info.get("chapters_read") if isinstance(info.get("chapters_read"), list) else []
        want = self.a.skill_command.strip().lstrip("/")
        seen = (not want) or any(x == want or x.endswith(":" + want) or x.endswith("/" + want) for x in s.skills) or not s.skills
        log(f"Laya's warm session is ready ({s.warmup_seconds:.0f} s to load; skill: {info.get('skill') or '?'}"
            + (f"; chapters: {', '.join(str(c) for c in chapters[:6])}" if chapters else "") + ")"
            + ("" if seen else f"  WARNING: Claude Code does not list the skill {want}"))
        with self.lk:
            self.standby, self.warming, self.backoff = s, False, 60.0

    def maintain(self):
        """Promote a warmed standby when the active session is done, start warming one when needed."""
        if not self.enabled:
            return
        with self.lk:
            if self.active is not None and not self.active.alive():
                log("Laya's warm session ended; a new one is warming up")
                self.active.close()
                self.active = None
            if self.active is not None and time.time() - self.active.last_used > 1800:
                self.active.full_next = True             # quiet for 30 min: resend the whole picture
            due = self.active is None or self.active.needs_rotation(self.a.session_candles, self.a.session_tokens)
            if self.standby is not None and due:
                old, self.active, self.standby = self.active, self.standby, None
                if old is not None:
                    log(f"a fresh warm session takes over (the last one read {old.candles} candles, "
                        f"{old.context_tokens // 1000}k tokens of context)")
                    threading.Thread(target=old.close, daemon=True).start()
            soon = self.active is None or self.active.needs_rotation(self.a.session_candles, self.a.session_tokens, soon=True)
            if soon and self.standby is None and not self.warming and time.time() >= self.retry_at:
                self.warming = True
                threading.Thread(target=self._warm, daemon=True).start()

    def session(self):
        with self.lk:
            return self.active if self.active is not None and self.active.ready else None

    def new_day(self, day: str):
        """A new trading day: the open conversation is yesterday's market, so a fresh session takes over."""
        with self.lk:
            s = self.active
            if s is not None and s.day and day and s.day != day:
                s.full_next = True
                s.retire = True

    def drop(self, s):
        with self.lk:
            if self.active is s:
                self.active = None
        s.close()

    def close(self):
        with self.lk:
            sessions = [x for x in (self.active, self.standby) if x is not None]
            self.active = self.standby = None
        for x in sessions:
            x.close()


def run(a, bridge, cmd, instructions, stop) -> int:
    state_box = {"after": a.from_seq - 1 if a.from_seq is not None else None}
    reader = Reader(a, cmd, instructions)
    state_box["reader"] = reader
    log(f"Laya runner -> bridge {a.bridge} (model: {a.model or 'default'}, effort: {a.effort or 'default'}, "
        + ("warm session: fast reads" if reader.enabled else "a fresh call per candle") + ")")
    try:
        return _run(a, bridge, cmd, instructions, stop, state_box)
    finally:
        reader.close()


def _run(a, bridge, cmd, instructions, stop, state_box) -> int:
    reader = state_box["reader"]
    while not stop["now"] and not STOPPING.is_set():
        try:
            reader.maintain()
            step(a, bridge, cmd, instructions, state_box)
        except BRIDGE_DOWN as e:
            if STOPPING.is_set():
                break
            if a.exit_when_bridge_down:
                log(f"bridge not reachable ({e}); stopping")
                return 0
            log(f"bridge not reachable ({e}); is ATAS running with the Fabio strategy and the bridge on? retrying in 10 s")
            time.sleep(10)
            continue
        if a.once and state_box.get("reviewed"):
            break
    log("Laya runner stopped")
    return 0


def engine_restarted(reply: dict, box: dict) -> bool:
    """The engine (or its feed's contract) started over since the last candle Laya read: another run id, or, from a bridge
    without one, candle numbers that went back. The same candles can have other numbers now."""
    if reply.get("run") and box.get("run"):
        return reply["run"] != box["run"]
    return int(reply.get("last_seq", -1)) < int(box["after"])


def find_place(bridge, box) -> None:
    """After a restart of the engine: carry on after the last candle she read, found by its time (never silent because the new
    numbers are lower, never the same candle twice because they are higher)."""
    info = bridge.call("GET", "/candles?after=-1&limit=300")
    box["run"] = info.get("run")
    t = box.get("read_time")
    done = [c["seq"] for c in info.get("candles") or [] if t and str(c.get("time")) <= t]
    box["after"] = max(done) if done else None                 # None: as on first contact
    s = box["reader"].session() if box.get("reader") is not None else None
    if s is not None:
        s.full_next = True                                     # the whole picture again: nothing she was sent before counts
    log("the engine restarted; " + (f"carrying on after the candle of {t[11:16]} (seq {box['after']})" if done else "starting with its latest candle"))


def step(a, bridge, cmd, instructions, box):
    """One loop: wait for candles, keep the pre-market plan current, have Laya read the new candles."""
    if box["after"] is None:
        info = bridge.call("GET", "/candles?limit=1")
        if info.get("ok") is False:
            raise urllib.error.URLError(info.get("error", "bridge error"))
        box["run"] = info.get("run")
        last = (info.get("candles") or [{}])[-1]
        today = session_and_time(bridge.call("GET", "/state").get("last_bar_exchange_time"))[0]
        old = bool(last.get("session") and today and str(last["session"]) < today)
        box["after"] = int(info.get("last_seq", -1)) - (0 if old else 1)      # start with a read of the latest closed candle of this session
        log(f"connected; reviewing from seq {box['after'] + 1}" + (f" (the candles on the chart are from {last['session']}: waiting for today's first)" if old else ""))
    after = box["after"]
    w = bridge.call("GET", f"/candles/wait?after={after}&timeout=20", timeout=40)
    if w.get("last_seq") is not None and engine_restarted(w, box):
        find_place(bridge, box)
        return
    new = w.get("candles", [])

    plan = None
    if not a.no_plan:
        st0 = state_for_laya(bridge.call("GET", "/state"))
        cur = (bridge.call("GET", "/plan").get("plan") or {})
        session, minute = session_and_time(st0.get("last_bar_exchange_time"))
        latest = str(new[-1].get("session")) if new else None
        target = max([x for x in (session if minute is not None and minute >= hhmm_minutes(a.premarket_at) else None, latest) if x] or [""])
        planned = str(cur.get("session") or "")
        # plan once per session, never for a session older than the plan already made
        if target and target > planned and (latest == target or hhmm_minutes(a.premarket_at) <= (minute or 0) < hhmm_minutes(a.rth_start)):
            make_plan(cmd, a, bridge, target, st0)
            cur = (bridge.call("GET", "/plan").get("plan") or {})
        if new and cur.get("session") == latest:
            plan = cur
    if not new:
        return

    if len(new) > a.max_batch:                          # behind (started late, Mac slept): read the latest ones only
        for c in new[:-a.max_batch]:
            bridge.call("POST", f"/candles/{c['seq']}/review", {"read": "skipped: Laya was catching up", "phase": "skipped",
                                                                "action": "wait", "by": "laya", "confidence": 0})
        log(f"caught up: {len(new) - a.max_batch} older candle(s) marked skipped")
        new = new[-a.max_batch:]

    recent = bridge.call("GET", f"/candles?after={max(-1, new[0]['seq'] - a.context - 1)}&limit={a.context + len(new)}").get("candles", [])
    # the approach into a level is this session's: yesterday's last candles are on the chart, not in her recent candles
    recent = [c for c in recent if c["seq"] < new[0]["seq"] and c.get("session") == new[0].get("session")][-a.context:]
    state = state_for_laya(bridge.call("GET", "/state"))
    pending = bridge.call("GET", "/setups?status=pending&limit=5").get("setups", [])
    span = f"seq {new[0]['seq']}" + (f"-{new[-1]['seq']}" if len(new) > 1 else "")
    log(f"candle {span} closed ({new[-1].get('time', '')}); Laya is reading it" + (f" + {len(pending)} pending set-up(s)" if pending else ""))

    t0 = time.time()
    closed = closed_at(new[-1])
    reader = box.get("reader")
    day = str(new[-1].get("session") or "")

    def after_close() -> str:
        return f"{(dt.datetime.now(dt.timezone.utc) - closed).total_seconds():.1f} s after the close" if closed else \
            f"{time.time() - t0:.1f} s"

    def post_decision(d: dict):
        res = bridge.call("POST", f"/setups/{urllib.parse.quote(str(d['id']), safe='')}/decision",
                          {"approve": bool(d.get("approve")), "reason": str(d.get("reason", "")).strip() or "no reason given"})
        log(f"  set-up {d['id']}: {'APPROVED' if d.get('approve') else 'REJECTED'} ({after_close()}) - {d.get('reason', '')}"
            + ("" if res.get("ok") else f"  [not accepted: {res.get('error')}]"))

    def post_verdict(seq: int, v: dict):
        body = clean_review(dict(v, read="Laya is writing her read..."), a.model)
        body["provisional"] = True
        bridge.call("POST", f"/candles/{seq}/review", body)
        log(f"  seq {seq}: verdict {body['phase']} / {body['action']} ({after_close()})")

    early = EarlyVerdict(post_decision, post_verdict, [p["id"] for p in pending_payload(pending)], [c["seq"] for c in new])
    try:
        answer, how = None, "fresh call"
        if reader is not None:
            reader.new_day(day)
            reader.maintain()
            s = reader.session()
            if s is not None:
                try:
                    text = s.turn(session_message(s, state, recent, new, pending, plan), a.max_seconds, early.feed)
                    try:
                        answer = extract_json(text)
                    except ValueError:
                        raise reply_error(text) from None
                    s.candles += len(new)
                    s.sent_state, s.sent_plan, s.full_next, s.day = state, plan, False, day
                    how = "warm session"
                except (LimitError, SessionTimeout):
                    if isinstance(sys.exc_info()[1], SessionTimeout):
                        reader.drop(s)                   # too late for a second try on this candle
                        reader.maintain()
                    raise
                except Exception as e:
                    if stop_requested(e):
                        raise KeyboardInterrupt
                    log(f"  warm session failed ({str(e)[:240]}); reading this candle with a fresh call")
                    reader.drop(s)
                    reader.maintain()
        if answer is None:
            answer = ask_laya(cmd, build_prompt(instructions, a.skill_command, state, recent, new, pending, plan),
                              a.model, a.max_seconds, a.effort)
        if not isinstance(answer, dict):
            raise RuntimeError(f"Laya's reply was not a JSON object: {str(answer)[:200]}")
        reviews = {}
        for r in answer.get("reviews", []) or []:
            if isinstance(r, dict):
                try:
                    reviews[int(r.get("seq", -1))] = r
                except (TypeError, ValueError):
                    reviews[-1] = r
        for c in new:
            r = reviews.get(c["seq"]) or (reviews.get(-1) if len(new) == 1 else None)
            body = clean_review(r, a.model) if r else {"read": "Laya returned no read for this candle.", "phase": "error",
                                                       "action": "wait", "by": "laya", "confidence": 0}
            res = bridge.call("POST", f"/candles/{c['seq']}/review", body)
            log(f"  seq {c['seq']}: {body['phase']} / {body['action']} ({body.get('confidence', 0)}%)"
                + (f" [{body['model']}]" if body.get('model') else "") + f" - {body['read']}"
                + ("" if res.get("ok") else f"  [not stored: {res.get('error')}]"))
        pending_ids = {p["id"] for p in pending}
        for d in answer.get("setup_decisions", []) or []:
            if not isinstance(d, dict) or d.get("id") not in pending_ids or d.get("id") in early.decided:
                continue
            post_decision(d)
        log(f"  read {after_close()} ({how}, {time.time() - t0:.1f} s)")
    except BRIDGE_DOWN:
        raise
    except subprocess.TimeoutExpired:
        note = f"Laya took longer than {a.max_seconds:.0f} s; candle not reviewed."
        bridge.call("POST", f"/candles/{new[-1]['seq']}/review", {"read": note, "phase": "error", "action": "wait", "by": "laya"})
        log("  " + note)
    except Exception as e:  # keep running whatever one review does
        if stop_requested(e):
            raise KeyboardInterrupt
        note = f"Laya could not review this candle: {str(e)[:400]}"
        bridge.call("POST", f"/candles/{new[-1]['seq']}/review", {"read": note, "phase": "error", "action": "wait", "by": "laya"})
        log("  " + note)
    box["after"], box["read_time"] = new[-1]["seq"], str(new[-1].get("time") or "") or box.get("read_time")
    box["reviewed"] = True


if __name__ == "__main__":
    sys.exit(main())
