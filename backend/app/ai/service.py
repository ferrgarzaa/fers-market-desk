"""AIService: everything the workstation asks a model, with context building, checks and logging.

Each model call is written to `ai_log` (kind, provider, model, mocked, latency, ok/error,
truncated request and response). Each trading decision is written to `ai_decisions` with the full
context that was sent, the raw answer, every check and the action finally taken or skipped.
"""
from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional
from zoneinfo import ZoneInfo

from .. import config
from ..indicators import indicator_series
from .decision import SYSTEM_PROMPT, build_prompt, precheck, validate
from .providers import AIError, Part, Provider

if TYPE_CHECKING:  # pragma: no cover
    from ..main import Hub

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time_ms INTEGER NOT NULL,
    kind TEXT NOT NULL,                 -- decision | chat | vision | voice
    provider TEXT NOT NULL, model TEXT, mocked INTEGER NOT NULL,
    latency_ms INTEGER,
    ok INTEGER NOT NULL,
    error_kind TEXT, error TEXT,
    request TEXT, response TEXT         -- truncated; never contains the API key
);
CREATE INDEX IF NOT EXISTS ix_ai_log_time ON ai_log(time_ms);
CREATE TABLE IF NOT EXISTS ai_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL, interval TEXT NOT NULL,
    trigger TEXT NOT NULL,              -- sma_cross | manual
    proposed TEXT NOT NULL,             -- what the SMA rule proposed
    signal_bar INTEGER, signal_close REAL,
    context_json TEXT NOT NULL,         -- exactly what was sent to the model
    raw_response TEXT,
    checks_json TEXT NOT NULL,
    ai_action TEXT, confidence REAL, explanation TEXT,
    final_action TEXT NOT NULL,         -- BUY | SELL | HOLD
    status TEXT NOT NULL,               -- accepted | held | rejected | skipped | ai_error | fallback_sma
    reason TEXT,
    executed INTEGER NOT NULL DEFAULT 0,
    order_id INTEGER, order_status TEXT,
    provider TEXT, model TEXT, mocked INTEGER, latency_ms INTEGER, ai_log_id INTEGER
);
"""

ET = ZoneInfo("America/New_York")

CHAT_SYSTEM = """You are the assistant inside "Fer's Market Desk", a SIMULATED market workstation built for a
university course. Answer the user's questions using ONLY the workstation state given below (live
prices with their data age, feed status, SMA 9/21 strategy state, the simulated account, recent orders,
recent AI trading decisions and the last backtest). If something is not in the state, say you do not
have it. Always make clear that trading here is simulated and that nothing is financial advice. Keep
answers short (2-6 sentences), cite concrete numbers, and mention when data is stale or provisional."""

VISION_SYSTEM = """You interpret a screenshot of a candlestick chart from a SIMULATED market workstation.
The chart shows candles (green up, pink down), volume bars, SMA 9 (cyan line) and SMA 21 (amber line),
and may show BUY/SELL arrows (confirmed crossovers) or purple circles (provisional crossovers).
Describe what is VISIBLE: overall trend, where price sits relative to the two SMAs, whether the SMAs
crossed recently, notable candles or volume spikes. Then compare with the numeric context provided and
point out any disagreement. Say what cannot be read reliably from an image. 4-7 sentences, no advice."""

VOICE_SYSTEM = """You are the voice assistant of "Fer's Market Desk", a SIMULATED market workstation for a
university course. Speak English, briefly and clearly (1-4 sentences). Ground every answer in the
workstation state: call the get_workstation_state tool whenever the user asks about prices, the
strategy, the account, orders, AI decisions or the backtest, because the state changes every second.
Never present anything as financial advice; trading here is simulated. Snapshot at session start:
"""


def _trunc(s: Optional[str], n: int = 4000) -> Optional[str]:
    return None if s is None else (s if len(s) <= n else s[:n] + "…[truncated]")


def now_ms() -> int:
    return int(time.time() * 1000)


class AIService:
    def __init__(self, hub: "Hub", provider: Provider):
        self.hub = hub
        self.provider = provider
        self.conn = hub.conn
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------------ bookkeeping
    def calls_today(self) -> int:
        start = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        return self.conn.execute("SELECT COUNT(*) FROM ai_log WHERE time_ms>=? AND mocked=0 AND kind!='voice'",
                                 (start,)).fetchone()[0]

    def _log(self, kind, model, ok, latency, request=None, response=None, error: Optional[AIError] = None,
             mocked: Optional[bool] = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO ai_log(time_ms, kind, provider, model, mocked, latency_ms, ok, error_kind, error, request, response)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now_ms(), kind, self.provider.name, model, int(self.provider.mocked if mocked is None else mocked),
             latency, int(ok), error.kind if error else None, _trunc(error.message if error else None, 500),
             _trunc(request), _trunc(response)))
        self.conn.commit()
        return cur.lastrowid

    async def _call(self, kind: str, system: str, parts: list[Part], json_mode: bool, request_summary: str):
        if not self.provider.mocked and self.calls_today() >= config.AI_MAX_CALLS_PER_DAY:
            err = AIError("budget", f"daily AI call budget reached ({config.AI_MAX_CALLS_PER_DAY})")
            self._log(kind, self.provider.text_model, False, 0, request_summary, error=err)
            raise err
        t0 = time.perf_counter()
        try:
            text = await self.provider.generate(system, parts, json_mode=json_mode, timeout=config.AI_TIMEOUT_S)
        except AIError as e:
            self._log(kind, self.provider.text_model, False, int((time.perf_counter() - t0) * 1000), request_summary, error=e)
            raise
        except Exception as e:  # anything unexpected is treated as the service being unavailable
            err = AIError("unavailable", f"{type(e).__name__}: {e}")
            self._log(kind, self.provider.text_model, False, int((time.perf_counter() - t0) * 1000), request_summary, error=err)
            raise err
        latency = int((time.perf_counter() - t0) * 1000)
        log_id = self._log(kind, self.provider.text_model, True, latency, request_summary, text)
        return text, latency, log_id

    def status(self) -> dict:
        return {**self.provider.status(), "calls_today": self.calls_today(),
                "max_calls_per_day": config.AI_MAX_CALLS_PER_DAY, "gate": config.AI_GATE,
                "min_confidence": config.AI_MIN_CONFIDENCE, "fallback": config.AI_FALLBACK,
                "recent_errors": [dict(r) for r in self.conn.execute(
                    "SELECT time_ms, kind, error_kind, error FROM ai_log WHERE ok=0 ORDER BY id DESC LIMIT 3")]}

    # ------------------------------------------------------------------ context
    def _data_age_s(self, symbol: str) -> Optional[float]:
        t = self.hub.last_tick.get(symbol)
        return None if not t else round((now_ms() - t["source_time_ms"]) / 1000, 1)

    def decision_context(self, symbol: str, proposed: str, trigger: str, signal_bar: Optional[int],
                         signal_close: Optional[float]) -> dict:
        h, iv = self.hub, config.STRATEGY_INTERVAL
        candles = h.store.get_candles(symbol, iv, limit=config.SMA_SLOW + 80)
        complete = [c for c in candles if c["is_complete"]]
        ind = indicator_series(candles, config.SMA_FAST, config.SMA_SLOW)
        pts = [p for p in ind["points"] if not p["provisional"] and p["fast"] is not None and p["slow"] is not None]
        last = pts[-1] if pts else None
        snap = h.trader.broker.snapshot(h.marks())
        pos = next((p for p in snap["positions"] if p["symbol"] == symbol), None)
        tick = h.last_tick.get(symbol)
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")
        return {
            "symbol": symbol, "interval": iv, "trigger": trigger, "proposed_action": proposed,
            "signal_candle": {"time_utc": iso(signal_bar), "close": signal_close} if signal_bar else None,
            "sma": {"fast_window": config.SMA_FAST, "slow_window": config.SMA_SLOW,
                    "fast": round(last["fast"], 6) if last else None, "slow": round(last["slow"], 6) if last else None,
                    "separation_pct": round((last["fast"] - last["slow"]) / last["slow"] * 100, 5) if last else None,
                    "recent": [{"t": iso(p["time"]), "fast": round(p["fast"], 4), "slow": round(p["slow"], 4)}
                               for p in pts[-8:]]},
            "recent_completed_candles": {"columns": ["time_utc", "open", "high", "low", "close", "volume"],
                                         "rows": [[iso(c["time"]), c["open"], c["high"], c["low"], c["close"],
                                                   round(c["volume"], 2)] for c in complete[-30:]]},
            "last_price": tick["price"] if tick else None,
            "data": {"source": h.feed.source_label, "feed_state": h.feed.state, "data_age_s": self._data_age_s(symbol)},
            "account": {"cash": round(snap["cash"], 2), "equity": round(snap["equity"], 2),
                        "position": {"qty": pos["qty"], "avg_cost": round(pos["avg_cost"], 4),
                                     "unrealized_pnl": round(pos["unrealized_pnl"], 2)} if pos else None},
            "execution_rules": (f"long-only account: BUY opens a long position (spends {config.ALLOC:.0%} of cash) only "
                                f"when flat; SELL CLOSES the existing long position (it is NOT a short sale) and is "
                                f"only proposed when a position exists; fills at the NEXT candle open; fee "
                                f"{config.FEE_RATE:.2%}, slippage {config.SLIPPAGE:.2%}; all simulated"),
            "what_the_proposal_does": ("open a new long position" if proposed == "BUY" else
                                       "close (sell) the existing long position" if proposed == "SELL" else "nothing"),
        }

    def workstation_snapshot(self) -> dict:
        h = self.hub
        snap = h.trader.broker.snapshot(h.marks(), limit=8)
        symbols = {}
        for s in config.SYMBOLS:
            st = h.trader.strategy_status(s)
            t = h.last_tick.get(s)
            symbols[s] = {"price": t["price"] if t else None, "change_pct": t.get("change_percent") if t else None,
                          "data_age_s": self._data_age_s(s), "strategy_state": st.get("state"),
                          "sma9": round(st["sma_fast"], 4) if st.get("sma_fast") else None,
                          "sma21": round(st["sma_slow"], 4) if st.get("sma_slow") else None,
                          "provisional_cross_on_forming_candle": (st.get("provisional") or {}).get("signal")}
        bt = self.conn.execute("SELECT symbol, interval, fast, slow, bars, metrics_json FROM backtest_runs "
                               "ORDER BY id DESC LIMIT 1").fetchone()
        last_bt = None
        if bt:
            m = json.loads(bt["metrics_json"])
            last_bt = {"symbol": bt["symbol"], "interval": bt["interval"], "sma": f"{bt['fast']}/{bt['slow']}",
                       "bars": bt["bars"], "return_pct": round(m["total_return_pct"], 3),
                       "buy_hold_same_size_pct": round(m["benchmark_return_pct"], 3),
                       "round_trips": m["round_trips"], "wins": m["wins"], "fees": round(m["fees"], 2),
                       "max_drawdown_pct": round(m["max_drawdown_pct"], 3)}
        return {
            "time_et": datetime.now(ET).strftime("%a %b %d %H:%M:%S ET"),
            "feed": {"state": h.feed.state, "source": h.feed.source_label, "detail": h.feed.detail},
            "symbols": symbols,
            "account": {k: round(snap[k], 2) for k in ("starting_cash", "cash", "equity", "realized_pnl",
                                                         "unrealized_pnl", "fees", "return_pct")}
                       | {"positions": [{"symbol": p["symbol"], "qty": p["qty"], "avg_cost": round(p["avg_cost"], 4),
                                         "unrealized_pnl": round(p["unrealized_pnl"], 2)} for p in snap["positions"]]},
            "recent_orders": [{"symbol": o["symbol"], "side": o["side"], "status": o["status"], "note": o["note"],
                               "fill_price": o["fill_price"], "realized_pnl": o["realized_pnl"]} for o in snap["orders"]],
            "recent_ai_decisions": [{"symbol": d["symbol"], "proposed": d["proposed"], "final": d["final_action"],
                                     "status": d["status"], "confidence": d["confidence"],
                                     "explanation": d["explanation"], "reason": d["reason"]}
                                    for d in self.recent_decisions(5)],
            "last_backtest": last_bt,
            "strategy": f"SMA {config.SMA_FAST}/{config.SMA_SLOW} crossover proposes on completed {config.STRATEGY_INTERVAL} "
                        f"candles; the AI may confirm or HOLD; fills at the next candle open; simulated only",
        }

    # ------------------------------------------------------------------ decisions
    def recent_decisions(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM ai_decisions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["checks"] = json.loads(d.pop("checks_json"))
            d["context"] = json.loads(d.pop("context_json"))
            out.append(d)
        return out

    def proposal_from_state(self, symbol: str) -> str:
        st = self.hub.trader.strategy_status(symbol)
        has_pos = self.hub.trader.broker.position(symbol) is not None
        if st.get("state") == "bullish" and not has_pos:
            return "BUY"
        if st.get("state") == "bearish" and has_pos:
            return "SELL"
        return "HOLD"

    async def decide(self, symbol: str, proposed: str, trigger: str, signal_bar: Optional[int] = None,
                     signal_close: Optional[float] = None, sma_fast: Optional[float] = None,
                     sma_slow: Optional[float] = None, execute: bool = True) -> dict:
        h = self.hub
        broker = h.trader.broker
        ctx = self.decision_context(symbol, proposed, trigger, signal_bar, signal_close)
        has_pending = h.conn.execute("SELECT 1 FROM sim_orders WHERE account_id=? AND symbol=? AND status='pending'",
                                     (broker.account_id, symbol)).fetchone() is not None
        checks = precheck(proposed, broker.position(symbol) is not None, has_pending, h.feed.state,
                          ctx["data"]["data_age_s"], config.AI_MAX_DATA_AGE_S)
        rec = {"proposed": proposed, "raw_response": None, "ai_action": None, "confidence": None,
               "explanation": None, "final_action": "HOLD", "latency_ms": None, "ai_log_id": None,
               "model": self.provider.text_model}
        failed = [c for c in checks if not c["ok"]]
        if failed:
            rec.update(status="skipped", reason=f"pre-check failed: {failed[0]['name']} ({failed[0]['detail']}) – AI not called")
        else:
            try:
                raw, latency, log_id = await self._call("decision", SYSTEM_PROMPT, [Part(text=build_prompt(ctx))],
                                                        True, build_prompt(ctx))
                v = validate(raw, proposed, config.AI_MIN_CONFIDENCE)
                checks += v["checks"]
                rec.update(raw_response=raw, ai_action=v["ai_action"], confidence=v["confidence"],
                           explanation=v["explanation"], final_action=v["final_action"], status=v["status"],
                           reason=v["reason"], latency_ms=latency, ai_log_id=log_id)
            except AIError as e:
                checks.append({"name": "ai_call", "ok": False, "detail": f"{e.kind}: {e.message}"})
                if config.AI_FALLBACK == "sma" and proposed in ("BUY", "SELL"):
                    rec.update(status="fallback_sma", final_action=proposed,
                               reason=f"AI unavailable ({e.kind}); AI_FALLBACK=sma so the SMA proposal is used")
                else:
                    rec.update(status="ai_error", reason=f"AI unavailable ({e.kind}): HOLD (fail-safe)")
        order = None
        if execute and rec["final_action"] in ("BUY", "SELL"):
            # the decision exists only now: fill at the open of the NEXT candle after this moment
            secs = config.INTERVALS[config.STRATEGY_INTERVAL]
            decision_bar = (now_ms() // 1000) // secs * secs
            order = broker.submit(symbol, rec["final_action"], max(signal_bar or 0, decision_bar),
                                  signal_close if signal_close is not None else (ctx["last_price"] or 0),
                                  f"SMA {config.SMA_FAST}/{config.SMA_SLOW} {trigger} → AI {rec['status']}",
                                  now_ms(), sma_fast, sma_slow)
        cur = self.conn.execute(
            "INSERT INTO ai_decisions(time_ms, symbol, interval, trigger, proposed, signal_bar, signal_close, context_json,"
            " raw_response, checks_json, ai_action, confidence, explanation, final_action, status, reason, executed,"
            " order_id, order_status, provider, model, mocked, latency_ms, ai_log_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (now_ms(), symbol, config.STRATEGY_INTERVAL, trigger, proposed, signal_bar, signal_close,
             json.dumps(ctx, default=str), rec["raw_response"], json.dumps(checks), rec["ai_action"],
             rec["confidence"], rec["explanation"], rec["final_action"], rec["status"], rec["reason"],
             int(order is not None), order["id"] if order else None, order["status"] if order else None,
             self.provider.name, rec["model"], int(self.provider.mocked), rec["latency_ms"], rec["ai_log_id"]))
        self.conn.commit()
        return self.recent_decisions(1)[0] | {"order": order}

    # ------------------------------------------------------------------ chat & vision
    async def chat(self, messages: list[dict]) -> dict:
        snap = self.workstation_snapshot()
        system = CHAT_SYSTEM + "\n\nWORKSTATION STATE (JSON):\n" + json.dumps(snap, default=str)
        convo = "\n".join(f"{'User' if m.get('role') == 'user' else 'Assistant'}: {str(m.get('text', ''))[:2000]}"
                          for m in messages[-12:])
        text, latency, _ = await self._call("chat", system, [Part(text=convo)], False, convo)
        return {"reply": text, "latency_ms": latency, "model": self.provider.text_model,
                "mocked": self.provider.mocked, "context_chars": len(system)}

    async def vision(self, image_b64: str, question: str, symbol: str, interval: str) -> dict:
        if "," in image_b64[:64] and image_b64.startswith("data:"):
            image_b64 = image_b64.split(",", 1)[1]
        try:
            img = base64.b64decode(image_b64, validate=True)
        except Exception:
            raise ValueError("image is not valid base64")
        if len(img) > config.MAX_IMAGE_BYTES:
            raise OverflowError(f"image is {len(img)} bytes; limit {config.MAX_IMAGE_BYTES}")
        if img[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif img[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        else:
            raise ValueError("image must be PNG or JPEG")
        st = self.hub.trader.strategy_status(symbol)
        t = self.hub.last_tick.get(symbol)
        numeric = {"symbol": symbol, "interval": interval, "last_price": t["price"] if t else None,
                   "data_age_s": self._data_age_s(symbol), "sma9_1m": st.get("sma_fast"),
                   "sma21_1m": st.get("sma_slow"), "strategy_state_1m": st.get("state")}
        prompt = (f"{question or 'What does this chart show?'}\n\nNUMERIC CONTEXT from the workstation "
                  f"(for cross-checking the image): {json.dumps(numeric, default=str)}")
        text, latency, _ = await self._call("vision", VISION_SYSTEM, [Part(text=prompt), Part(image=img, mime=mime)],
                                            False, f"[{mime} {len(img)} bytes] {prompt}")
        return {"analysis": text, "latency_ms": latency, "model": self.provider.text_model,
                "mocked": self.provider.mocked, "image_bytes": len(img), "numeric_context": numeric}
