#!/usr/bin/env python3
"""Stand-in for `claude -p` in tests: reads the runner's prompt from stdin and answers like Laya would (JSON).

Also speaks the warm-session protocol (--input-format stream-json): one JSON line per message in, Claude Code's
stream-json events out (init, text deltas, assistant, result).
  FAKE_CLAUDE_DELAY   seconds between streamed chunks (default 0.02)
  FAKE_CLAUDE_DIE_AFTER   exit after this many candle messages in a warm session (tests the fallback)
  FAKE_CLAUDE_NO_SESSION=1   --help without the stream-json options (an old Claude Code)
"""
import json, re, sys, os, time

HELP = """Usage: claude [options]
  -p, --print  --output-format <format>  --model <model>  --allowedTools <tools...>  --permission-mode <mode>
  --max-turns <n>  --effort <level>  --strict-mcp-config  --no-session-persistence"""
if "--help" in sys.argv:
    print(HELP + ("" if os.environ.get("FAKE_CLAUDE_NO_SESSION") else
                  "\n  --input-format <format>  --verbose  --include-partial-messages"))
    sys.exit(0)


def candle_answer(prompt: str) -> dict:
    seqs = json.loads(re.search(r"NEW_CANDLE_SEQS: (\[.*?\])", prompt).group(1))
    ids = json.loads(re.search(r"PENDING_SETUP_IDS: (\[.*?\])", prompt).group(1))
    data = json.loads(prompt.split("DATA:\n", 1)[1].split("\n\nReply with only", 1)[0])
    reviews = []
    for c in data["new"]:
        ctx = c.get("context", {})
        if c.get("engine_signal"):
            reviews.append({"seq": c["seq"], "action": "alert_long", "phase": "setup_long", "confidence": 75, "model": "value-area fade",
                            "read": f"Buyers won the body at {ctx.get('nearest_zone')} after sellers were absorbed.", "next": "hold above the zone",
                            "pillars": {"bias": "ok", "location": "ok", "approach": "ok", "battle": "ok"},
                            "tools": ["delta", "footprint", "big_trades", "profile"]})
            close = float(c.get("bar", {}).get("close") or 0)
            zone = float(ctx.get("nearest_zone_price") or close)
            if close:
                stop = min(zone, close) - 1.0
                reviews[-1].update({"entry": close, "stop": stop, "target": close + 2 * (close - stop),
                                    "invalid_if": f"close below {stop}"})
        elif (ctx.get("distance_to_zone_ticks") or 99) < 8:
            reviews.append({"seq": c["seq"], "action": "watch", "phase": "approaching_zone", "confidence": 40,
                            "read": f"Price near {ctx.get('nearest_zone')}; watching who wins.", "next": "absorption at the zone",
                            "pillars": {"bias": "ok", "location": "ok", "approach": "ok", "battle": "forming"},
                            "tools": ["profile", "approach", "delta"], "invalid_if": "close through the zone"})
        else:
            reviews.append({"seq": c["seq"], "action": "wait", "phase": "away_from_zones", "confidence": 10,
                            "read": "In the middle, no zone: nothing to do.", "next": "",
                            "pillars": {"bias": "ok", "location": "no", "approach": "n/a", "battle": "n/a"}, "tools": ["profile"]})
    decisions = [{"id": i, "approve": True, "reason": "Fake Laya: three pillars line up."} for i in ids]
    return {"setup_decisions": decisions, "reviews": reviews}


def note(entry: dict):
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(entry) + "\n")


def out(m: dict):
    sys.stdout.write(json.dumps(m) + "\n")
    sys.stdout.flush()


if "--input-format" in sys.argv and sys.argv[sys.argv.index("--input-format") + 1] == "stream-json":
    delay = float(os.environ.get("FAKE_CLAUDE_DELAY", "0.02"))
    die_after = int(os.environ.get("FAKE_CLAUDE_DIE_AFTER", "0") or 0)
    candles, context = 0, 30000
    out({"type": "system", "subtype": "init", "skills": ["favio-orderflow-scalp"], "slash_commands": ["favio-orderflow-scalp"]})
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        text = "".join(b.get("text", "") for b in msg["message"]["content"] if isinstance(b, dict))
        if "LIVE SESSION" in text:
            reply = json.dumps({"ready": True, "skill": "favio-orderflow-scalp", "chapters_read": ["PLAYBOOK.md", "brain/04_models_and_entries.md"]})
            note({"argv": sys.argv[1:], "mode": "warm-up", "chars": len(text), "has_instructions": "Fabio" in text})
        else:
            candles += 1
            if die_after and candles > die_after:
                sys.stderr.write("fake claude: session died\n")
                sys.exit(3)
            reply = json.dumps(candle_answer(text), separators=(",", ":"))
            note({"argv": sys.argv[1:], "mode": "warm", "chars": len(text), "full": '"state":' in text,
                  "changes": '"state_changes":' in text})
        context += len(text) // 4 + len(reply) // 4
        out({"type": "stream_event", "event": {"type": "message_start"}})
        for i in range(0, len(reply), 16):
            out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": reply[i:i + 16]}}})
            time.sleep(delay)
        out({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}})
        out({"type": "result", "subtype": "success", "is_error": False, "result": reply,
             "usage": {"input_tokens": 5, "cache_read_input_tokens": context, "output_tokens": len(reply) // 4}})
    sys.exit(0)

prompt = sys.stdin.read()
if "DESK_QUESTION:" in prompt:
    print(json.dumps({"type": "result", "subtype": "success", "result": "Fake Laya: sellers were absorbed at the zone; buyers won the body. Watch for a hold above it."}))
    sys.exit(0)
if "PREMARKET_SESSION:" in prompt:
    session = re.search(r"PREMARKET_SESSION: (\S+)", prompt).group(1)
    plan = {"session": session, "bias": "bullish", "bias_reason": "Fake Laya: value migrating higher for five sessions.",
            "context": "Overnight held inside prior value.", "key_levels": [{"price": 4517.0, "name": "prior VAL", "why": "fade long"}],
            "scenarios": [{"name": "VAL fade", "if": "sellers absorbed at VAL", "then": "long", "model": "value-area fade", "levels": [4517.0]}],
            "no_trade": ["middle of value"], "summary": "Bullish; buy absorption at VAL; stay out around the POC."}
    print(json.dumps({"type": "result", "subtype": "success", "result": json.dumps(plan)}))
    sys.exit(0)
if "favio-orderflow-scalp skill" in prompt and "list every file" in prompt:
    print(json.dumps({"type": "result", "subtype": "success", "result": json.dumps({"skill_found": True, "skill_name": "favio-orderflow-scalp", "files": ["SKILL.md", "PLAYBOOK.md", "brain/04_models_and_entries.md"], "note": "fake"})}))
    sys.exit(0)
if "BACKTEST_SUMMARY:" in prompt:
    data = json.loads(prompt.split("BACKTEST_SUMMARY:\n", 1)[1].split("\n\nReply with only", 1)[0])
    synthetic = data.get("data", {}).get("synthetic")
    review = {"verdict": ("Synthetic data: the pipeline runs, the numbers mean nothing." if synthetic else "Fake review."),
              "data_quality": "synthetic" if synthetic else "ok", "what_works": ["pipeline end to end"], "what_fails": [],
              "focus": "not enough evidence yet",
              "suggestions": [{"change": "tighter location", "why": "fake", "fabio_basis": "Assumed: zone tolerance is not given",
                               "test_grid": "ZoneToleranceTicks=4,6"}],
              "live_filter": "reject set-ups in the middle of value", "next_step": "import real data"}
    print(json.dumps({"type": "result", "subtype": "success", "result": json.dumps(review)}))
    sys.exit(0)
note({"argv": sys.argv[1:], "mode": "one-shot", "chars": len(prompt), "has_instructions": "Fabio" in prompt})
print(json.dumps({"type": "result", "subtype": "success", "result": json.dumps(candle_answer(prompt))}))
