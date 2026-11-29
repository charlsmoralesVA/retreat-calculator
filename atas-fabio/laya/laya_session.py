"""
Laya's warm session: ONE Claude Code process kept open across many candles.

Starting Claude Code and loading the skill costs 4-60 s on every call (the CLI starts, the skill and its chapters are
read again). A warm session pays that once, before the open; afterwards a candle read is one message and costs only
the model's answer. Measured on the practice feed at low effort: verdict (the first words of her reply) 0.8-1.4 s and
full read 3.5-4.9 s with Sonnet; 1.5-1.7 s and 4.3-5.7 s with Opus.

  WarmSession(cmd, model, effort).start(warm_up_text)   -> spawns `claude -p --input-format stream-json ...`
  session.turn(text, timeout, on_text)                  -> one candle; on_text(reply_so_far) while she writes

Standard library only. Everything that can go wrong raises SessionError (never OSError: the runner treats OSError as
"bridge down"), or LimitError when Claude says the usage limit is reached.
"""
import collections
import json
import os
import queue
import re
import subprocess
import threading
import time

LIMIT_WORDS = ("usage limit", "limit reached", "rate limit", "hit your limit", "limit will reset", "resets at",
               "credit balance", "out of extra usage")


class SessionError(RuntimeError):
    pass


class SessionTimeout(SessionError):
    """Laya did not answer in time (the candle is too late for a second try)."""


class LimitError(RuntimeError):
    """Claude's usage limit is reached: retrying another way would fail too."""


def reply_error(text, what: str = "no JSON object in Laya's reply") -> RuntimeError:
    """An error that carries what Claude actually answered, so the log shows why a read failed."""
    flat = " ".join(str(text or "").split())
    snippet = flat[:300] or "(empty reply)"
    if any(w in flat.lower() for w in LIMIT_WORDS):
        return LimitError(f"Claude usage limit reached; Laya's reads resume when it resets. Claude said: {snippet}")
    return RuntimeError(f"{what}. Reply text: {snippet}")


def extract_json(text: str):
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    if "```" in text:
        for block in text.split("```")[1::2]:
            block = block[4:] if block.startswith("json") else block
            try:
                return json.loads(block.strip())
            except Exception:
                pass
    a, b = text.find("{"), text.rfind("}")
    if a >= 0 and b > a:
        try:
            return json.loads(text[a:b + 1])
        except Exception:
            pass
    # prose around the object, or a second object after it: take the largest object that parses
    dec, best, i = json.JSONDecoder(), None, text.find("{")
    while i >= 0:
        try:
            obj, end = dec.raw_decode(text, i)
            if isinstance(obj, dict) and (best is None or end - i > best[0]):
                best = (end - i, obj)
        except Exception:
            pass
        i = text.find("{", i + 1)
    if best:
        return best[1]
    raise ValueError("no JSON object in Laya's reply")


_FLAGS = {}


def cli_flags(cmd) -> set:
    """The options this Claude Code understands (from --help), so older versions still work."""
    key = tuple(cmd)
    if key not in _FLAGS:
        try:
            p = subprocess.run(list(cmd) + ["--help"], capture_output=True, text=True, timeout=30)
            text = (p.stdout or "") + (p.stderr or "")
        except Exception:
            text = ""
        _FLAGS[key] = set(re.findall(r"--[a-z][a-z0-9-]+", text))
    return _FLAGS[key]


def base_args(cmd, model: str, effort: str) -> list:
    """Claude Code options shared by every Laya call: read-only tools, no prompts, no MCP servers (faster start)."""
    f = cli_flags(cmd)
    args = ["-p", "--allowedTools", "Skill", "Read", "Glob", "Grep", "--permission-mode", "dontAsk"]
    if model:
        args += ["--model", model]
    if effort and "--effort" in f:
        args += ["--effort", effort]
    if "--strict-mcp-config" in f:
        args.append("--strict-mcp-config")
    if "--no-session-persistence" in f:
        args.append("--no-session-persistence")
    return args


def claude_env() -> dict:
    env = dict(os.environ)
    env.setdefault("CLAUDE_CODE_SYNC_SKILLS", "1")      # make sure the claude.ai-synced Fabio skill is loaded
    return env


class WarmSession:
    def __init__(self, cmd, model: str = "", effort: str = ""):
        self.cmd, self.model, self.effort = list(cmd), model, effort
        self.proc = None
        self.q = queue.Queue()
        self.err = collections.deque(maxlen=30)
        self.ready = False
        self.skills = []
        self.created = time.time()
        self.last_used = time.time()
        self.candles = 0
        self.context_tokens = 0
        self.day = None                 # trading session date of the candles it has read
        self.sent_state = None          # the state she has seen (the next message sends only what changed)
        self.sent_plan = None
        self.full_next = True           # the next candle message carries the full state and the recent candles
        self.retire = False             # a fresh session should take over as soon as one is warm (new trading day)
        self.warmup_seconds = None
        self.lock = threading.Lock()

    @staticmethod
    def supported(cmd) -> bool:
        return {"--input-format", "--output-format", "--verbose"} <= cli_flags(cmd)

    # ------------------------------------------------------------------ process
    def _spawn(self):
        f = cli_flags(self.cmd)
        args = self.cmd + base_args(self.cmd, self.model, self.effort) + [
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
        if "--include-partial-messages" in f:
            args.append("--include-partial-messages")       # her reply as she writes it: the verdict comes first
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         text=True, bufsize=1, env=claude_env())
        except OSError as e:
            raise SessionError(f"could not start Claude Code: {e}")
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump_out(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self.q.put(json.loads(line))
                except Exception:
                    self.q.put({"type": "_text", "text": line})
        except Exception:
            pass
        self.q.put({"type": "_eof"})

    def _pump_err(self):
        try:
            for line in self.proc.stderr:
                self.err.append(line.rstrip())
        except Exception:
            pass

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stderr_tail(self) -> str:
        return " | ".join(list(self.err)[-4:])[:400]

    def close(self):
        p, self.proc = self.proc, None
        self.ready = False
        if p is None:
            return
        try:
            p.stdin.close()
        except Exception:
            pass
        try:
            p.wait(timeout=3)
        except Exception:
            try:
                p.terminate()
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    # ------------------------------------------------------------------ conversation
    def _send(self, text: str):
        msg = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]},
               "parent_tool_use_id": None, "session_id": ""}
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError, AttributeError) as e:
            raise SessionError(f"Laya's session is closed ({e}); {self.stderr_tail()}")

    def turn(self, text: str, timeout: float, on_text=None) -> str:
        """One message to Laya; returns her final reply text. on_text(text_so_far) is called while she writes."""
        with self.lock:
            if not self.alive():
                raise SessionError("Laya's session is not running; " + self.stderr_tail())
            while not self.q.empty():                     # nothing left over from an earlier turn (keep what matters)
                m = self.q.get_nowait()
                if m.get("type") == "_eof":
                    raise SessionError("Claude Code closed the session; " + self.stderr_tail())
                if m.get("type") == "system" and m.get("subtype") == "init":
                    self.skills = [str(x) for x in (m.get("skills") or m.get("slash_commands") or [])]
            self._send(text)
            deadline = time.time() + timeout
            buf = []
            while True:
                left = deadline - time.time()
                if left <= 0:
                    raise SessionTimeout(f"Laya's session gave no answer within {timeout:.0f} s")
                try:
                    m = self.q.get(timeout=min(left, 0.5))
                except queue.Empty:
                    if not self.alive() and self.q.empty():
                        raise SessionError("Claude Code stopped; " + self.stderr_tail())
                    continue
                t = m.get("type")
                if t == "_eof":
                    raise SessionError("Claude Code closed the session; " + self.stderr_tail())
                if t == "_text":
                    self.err.append(m.get("text", ""))
                elif t == "system" and m.get("subtype") == "init":
                    self.skills = [str(x) for x in (m.get("skills") or m.get("slash_commands") or [])]
                elif t == "stream_event":
                    ev = m.get("event") or {}
                    if ev.get("type") == "message_start":
                        buf = []
                    d = ev.get("delta") or {}
                    if d.get("type") == "text_delta":
                        buf.append(d.get("text", ""))
                        if on_text:
                            try:
                                on_text("".join(buf))
                            except Exception as e:          # a failed early post must not lose the read
                                self.err.append(f"early post failed: {e}")
                elif t == "result":
                    self.last_used = time.time()
                    u = m.get("usage") or {}
                    its = u.get("iterations") if isinstance(u.get("iterations"), list) else None
                    last = its[-1] if its else u
                    try:
                        self.context_tokens = sum(int(last.get(k) or 0) for k in (
                            "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
                    except Exception:
                        pass
                    res = m.get("result")
                    res = res if isinstance(res, str) else json.dumps(res)
                    sub = m.get("subtype")
                    if sub not in (None, "success"):
                        raise reply_error(res, f"claude turn ended with {sub}")
                    if m.get("is_error"):
                        raise reply_error(res, "Claude returned an error")
                    return res

    def start(self, warm_up_text: str, timeout: float) -> dict:
        """Start Claude Code and have Laya load her skill. Returns her JSON answer to the warm-up message."""
        t0 = time.time()
        self._spawn()
        try:
            text = self.turn(warm_up_text, timeout)
        except Exception:
            self.close()
            raise
        try:
            info = extract_json(text)
        except ValueError:
            info = {"ready": True, "note": text[:200]}
        self.ready = True
        self.warmup_seconds = time.time() - t0
        self.last_used = time.time()
        return info if isinstance(info, dict) else {"ready": True}

    def needs_rotation(self, max_candles: int, max_tokens: int, soon: bool = False) -> bool:
        k = 0.8 if soon else 1.0
        return self.retire or self.candles >= max_candles * k or self.context_tokens >= max_tokens * k


class EarlyVerdict:
    """Watches Laya's reply while she writes it and posts what is already decided:
    the set-up decisions (the strategy can enter at once) and, for a single candle, her phase / action."""

    def __init__(self, post_decision, post_provisional, pending_ids, seqs):
        self.post_decision, self.post_provisional = post_decision, post_provisional
        self.pending = set(pending_ids)
        self.seqs = list(seqs)
        self.decided = set()
        self.decisions_done = not self.pending
        self.provisional_done = len(self.seqs) != 1
        self.verdict_at = None

    def feed(self, text: str):
        if not self.decisions_done:
            m = re.search(r'"setup_decisions"\s*:\s*\[', text)
            if m:
                try:
                    arr, _ = json.JSONDecoder().raw_decode(text, m.end() - 1)
                except ValueError:
                    arr = None                      # not finished yet
                if isinstance(arr, list):
                    self.decisions_done = True
                    for d in arr:
                        if isinstance(d, dict) and d.get("id") in self.pending and d.get("id") not in self.decided:
                            self.decided.add(d.get("id"))
                            self.post_decision(d)
        if not self.provisional_done:
            i = text.find('"reviews"')
            if i >= 0:
                tail = text[i:]
                act = re.search(r'"action"\s*:\s*"([a-z_]+)"', tail)
                ph = re.search(r'"phase"\s*:\s*"([a-z_]+)"', tail)
                more = re.search(r'"(confidence|model|read)"\s*:', tail)
                if act and ph and more:
                    conf = re.search(r'"confidence"\s*:\s*(\d+)', tail)
                    self.provisional_done = True
                    self.verdict_at = time.time()
                    self.post_provisional(self.seqs[0], {"phase": ph.group(1), "action": act.group(1),
                                                         "confidence": int(conf.group(1)) if conf else 0})
