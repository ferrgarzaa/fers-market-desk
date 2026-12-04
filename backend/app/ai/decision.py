"""AI decision step: the SMA crossover PROPOSES, the model CONFIRMS or HOLDS, the app CHECKS.

The model may answer only with the proposed action or HOLD – it can veto a trade but can never
invent or invert one. Nothing the model says reaches the broker unless every check passes.

Checks (in order; the first five are hard checks – failing one REJECTS the answer):
  1 json          response parses as a JSON object (```json fences are tolerated and noted)
  2 schema        has action (string), confidence (number), explanation (string)
  3 action_enum   action is BUY, SELL or HOLD
  4 no_inversion  action is the proposed action or HOLD
  5 confidence    0 <= confidence <= 1
  6 explanation   10..800 characters
  7 threshold     confidence >= AI_MIN_CONFIDENCE, otherwise the trade is HELD
Pre-checks done BEFORE calling the model (they save API calls): fresh live data, position rules.
"""
from __future__ import annotations

import json
import re

ACTIONS = ("BUY", "SELL", "HOLD")

SYSTEM_PROMPT = """You are the confirmation step of a SIMULATED trading bot in a university project.
No real money is involved. A simple rule (SMA fast/slow crossover on completed candles) PROPOSES an
action. You receive the facts as JSON and must decide whether the proposal should be executed.

Answer with ONLY a JSON object, no prose around it:
{"action": "<the proposed action or HOLD>", "confidence": <number 0..1>, "explanation": "<1-3 sentences>"}

Rules:
- action MUST be exactly the proposed_action or "HOLD". Never propose the opposite side.
- The account is long-only: SELL means CLOSING the position the account already holds (see
  account.position and what_the_proposal_does). It is never a short sale, so "long-only" is not a
  reason to hold a SELL.
- Choose HOLD when the context argues against the trade: tiny SMA separation, choppy/whipsaw price
  action, very low volume, data that looks stale, or a move that already reversed.
- confidence is how sure you are that following your action is sensible given ONLY this data.
- The explanation must cite specific numbers from the context (prices, SMA values, % moves).
- Do not invent data that is not in the context."""


def build_prompt(context: dict) -> str:
    return "CONTEXT (JSON):\n" + json.dumps(context, separators=(",", ":"), default=str)


def _strip_fences(text: str) -> tuple[str, bool]:
    m = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, flags=re.S)
    return (m.group(1), True) if m else (text.strip(), False)


def validate(raw: str, proposed: str, min_confidence: float) -> dict:
    """Return {checks, parsed, ai_action, confidence, explanation, final_action, status, reason}.
    status: accepted (final = proposed) | held (valid answer but no trade) | rejected (invalid answer)."""
    checks: list[dict] = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    out = {"checks": checks, "parsed": None, "ai_action": None, "confidence": None, "explanation": None,
           "final_action": "HOLD", "status": "rejected", "reason": ""}
    text, fenced = _strip_fences(raw or "")
    try:
        parsed = json.loads(text)
        ok = isinstance(parsed, dict)
    except (json.JSONDecodeError, TypeError):
        parsed, ok = None, False
    if not add("json", ok, ("code fences stripped" if fenced else "") if ok else f"not a JSON object: {raw[:120]!r}"):
        out["reason"] = "model answer is not valid JSON"
        return out
    out["parsed"] = parsed
    a, c, e = parsed.get("action"), parsed.get("confidence"), parsed.get("explanation")
    schema_ok = isinstance(a, str) and isinstance(c, (int, float)) and not isinstance(c, bool) and isinstance(e, str)
    if not add("schema", schema_ok, "" if schema_ok else
               f"types: action={type(a).__name__}, confidence={type(c).__name__}, explanation={type(e).__name__}"):
        out["reason"] = "model answer is missing fields or has wrong types"
        return out
    a = a.strip().upper()
    out.update(ai_action=a, confidence=float(c), explanation=e.strip())
    if not add("action_enum", a in ACTIONS, f"action={a!r}"):
        out["reason"] = f"action {a!r} is not BUY/SELL/HOLD"
        return out
    if not add("no_inversion", a in (proposed, "HOLD"), f"proposed={proposed}, answered={a}"):
        out["reason"] = f"model tried to {a} when the rule proposed {proposed} – not allowed"
        return out
    if not add("confidence", 0.0 <= c <= 1.0, f"confidence={c}"):
        out["reason"] = f"confidence {c} outside 0..1"
        return out
    n = len(e.strip())
    if not add("explanation", 10 <= n <= 800, f"{n} chars"):
        out["reason"] = "explanation missing or too long"
        return out
    if a == "HOLD":
        add("threshold", True, "not needed for HOLD")
        out.update(status="held", reason="model chose HOLD")
        return out
    if not add("threshold", c >= min_confidence, f"{c:.2f} vs minimum {min_confidence:.2f}"):
        out.update(status="held", reason=f"confidence {c:.2f} below {min_confidence:.2f}")
        return out
    out.update(status="accepted", final_action=a, reason="all checks passed")
    return out


def precheck(proposed: str, has_position: bool, has_pending: bool, feed_state: str,
             data_age_s: float | None, max_age_s: float) -> list[dict]:
    """Checks that do not need the model. Any failure means HOLD without spending an API call."""
    checks = []
    fresh = feed_state == "live" and data_age_s is not None and data_age_s <= max_age_s
    checks.append({"name": "fresh_data", "ok": fresh,
                   "detail": f"feed={feed_state}, data age={'n/a' if data_age_s is None else f'{data_age_s:.0f}s'} (max {max_age_s:.0f}s)"})
    if proposed == "BUY":
        ok = not has_position and not has_pending
        checks.append({"name": "position_rule", "ok": ok,
                       "detail": "flat, no pending order" if ok else "already long or an order is pending (long-only)"})
    elif proposed == "SELL":
        checks.append({"name": "position_rule", "ok": has_position,
                       "detail": "has a position to close" if has_position else "no position to sell (long-only)"})
    else:
        checks.append({"name": "position_rule", "ok": True, "detail": "HOLD proposed: nothing to execute"})
    return checks
