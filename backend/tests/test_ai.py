"""Part 4.3: model-response checks, provider error handling, decision path, chat, vision.

Everything here is MOCKED (fake providers / httpx MockTransport). Live-provider observations are
recorded separately in EVIDENCE-LOG.md and the report."""
import asyncio
import base64
import functools
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.ai.decision import precheck, validate
from app.ai.providers import AIError, GeminiProvider, MockProvider, NoProvider, Part, Provider
from app.main import create_app

GOOD = '{"action":"BUY","confidence":0.8,"explanation":"SMA9 63,700 crossed above SMA21 63,650 on rising volume."}'


# ------------------------------------------------------------------ 1. validation of model answers
def test_valid_answer_is_accepted():
    v = validate(GOOD, "BUY", 0.6)
    assert v["status"] == "accepted" and v["final_action"] == "BUY" and all(c["ok"] for c in v["checks"])


def test_code_fences_are_tolerated_and_noted():
    v = validate("```json\n" + GOOD + "\n```", "BUY", 0.6)
    assert v["status"] == "accepted" and "fences" in v["checks"][0]["detail"]


@pytest.mark.parametrize("raw,failed_check", [
    ("Sure! I think you should buy.", "json"),
    ("", "json"),
    ("[1,2,3]", "json"),
    ('{"action":"BUY","explanation":"no confidence field here at all"}', "schema"),
    ('{"action":"BUY","confidence":"high","explanation":"confidence is a string here"}', "schema"),
    ('{"action":"BUY","confidence":true,"explanation":"boolean is not a number here"}', "schema"),
    ('{"action":"STRONG BUY","confidence":0.9,"explanation":"not one of the allowed actions"}', "action_enum"),
    ('{"action":"SELL","confidence":0.9,"explanation":"model tries to invert the proposal"}', "no_inversion"),
    ('{"action":"BUY","confidence":1.4,"explanation":"confidence out of the allowed range"}', "confidence"),
    ('{"action":"BUY","confidence":0.9,"explanation":"ok"}', "explanation"),
])
def test_invalid_answers_are_rejected_and_never_trade(raw, failed_check):
    v = validate(raw, "BUY", 0.6)
    assert v["status"] == "rejected" and v["final_action"] == "HOLD"
    assert [c["name"] for c in v["checks"] if not c["ok"]] == [failed_check]


def test_low_confidence_and_hold_do_not_trade():
    low = validate('{"action":"BUY","confidence":0.4,"explanation":"weak cross, SMA gap only 0.01%"}', "BUY", 0.6)
    assert low["status"] == "held" and low["final_action"] == "HOLD" and "below" in low["reason"]
    hold = validate('{"action":"HOLD","confidence":0.9,"explanation":"choppy: 3 crosses in 10 minutes"}', "BUY", 0.6)
    assert hold["status"] == "held" and hold["final_action"] == "HOLD"


def test_prechecks():
    assert [c["ok"] for c in precheck("BUY", False, False, "live", 5, 120)] == [True, True]
    assert precheck("BUY", False, False, "unavailable", 5, 120)[0]["ok"] is False      # feed down
    assert precheck("BUY", False, False, "live", 600, 120)[0]["ok"] is False           # stale data
    assert precheck("SELL", False, False, "live", 5, 120)[1]["ok"] is False            # nothing to sell
    assert precheck("BUY", True, False, "live", 5, 120)[1]["ok"] is False              # already long


# ------------------------------------------------------------------ 2. Gemini REST client error handling
def gemini(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GeminiProvider("TEST-KEY-123", "https://example.test/v1beta", ["lite-a", "lite-b"], ["live-a"],
                          client=client, **kw)


def run(coro):
    return asyncio.run(coro)


def test_gemini_setup_picks_models_and_sends_key_in_header_only():
    seen = []

    def h(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"models": [
            {"name": "models/lite-b", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/live-a", "supportedGenerationMethods": ["bidiGenerateContent"]}]})
    p = gemini(h)
    run(p.setup())
    assert p.text_model == "lite-b" and p.live_model == "live-a"
    assert seen[0].headers["x-goog-api-key"] == "TEST-KEY-123" and "TEST-KEY" not in str(seen[0].url)


def test_gemini_generate_parses_text_and_requests_json():
    body = {}

    def h(req):
        body.update(json.loads(req.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": GOOD}]}}]})
    p = gemini(h, text_model="lite-a")
    out = run(p.generate("sys", [Part(text="hi"), Part(image=b"\x89PNG....", mime="image/png")], json_mode=True))
    assert out == GOOD
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "image/png"


@pytest.mark.parametrize("status,kind", [(401, "auth"), (403, "auth"), (429, "rate_limited"), (400, "bad_request"),
                                          (500, "unavailable"), (503, "unavailable")])
def test_gemini_http_errors_are_classified(status, kind):
    p = gemini(lambda req: httpx.Response(status, json={"error": {"message": "nope"}}), text_model="lite-a")
    with pytest.raises(AIError) as e:
        run(p.generate("s", [Part(text="x")]))
    assert e.value.kind == kind and "TEST-KEY" not in e.value.message


def test_gemini_timeout_blocked_and_empty():
    def to(req):
        raise httpx.ReadTimeout("slow", request=req)
    with pytest.raises(AIError) as e:
        run(gemini(to, text_model="m").generate("s", [Part(text="x")], timeout=1))
    assert e.value.kind == "timeout"
    blocked = gemini(lambda r: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}), text_model="m")
    with pytest.raises(AIError) as e:
        run(blocked.generate("s", [Part(text="x")]))
    assert e.value.kind == "blocked"
    empty = gemini(lambda r: httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]}), text_model="m")
    with pytest.raises(AIError) as e:
        run(empty.generate("s", [Part(text="x")]))
    assert e.value.kind == "bad_response"


def test_gemini_unreachable_at_setup_keeps_defaults_and_reports():
    def down(req):
        raise httpx.ConnectError("no route", request=req)
    p = gemini(down)
    run(p.setup())
    assert p.text_model == "lite-a" and "unavailable" in p.setup_error


# ------------------------------------------------------------------ 3. decision path through the app
class Scripted(Provider):
    """Fake provider returning scripted answers (or raising) and recording what it was sent."""
    name = "scripted"
    mocked = True
    text_model = "scripted-model"
    live_model = "scripted-live"

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def generate(self, system, parts, json_mode=False, timeout=20.0):
        self.calls.append({"system": system, "parts": parts, "json": json_mode})
        a = self.answers.pop(0) if self.answers else GOOD
        if isinstance(a, Exception):
            raise a
        return a


@pytest.fixture
def app_with(tmp_path):
    def make(provider):
        return TestClient(create_app(db_path=tmp_path / f"t{time.time_ns()}.db", feed_mode="fake", ai_provider=provider))
    return make


def wait_for_ticks(client, symbol="BTC-USD"):
    for _ in range(50):
        if symbol in client.app.state.hub.last_tick:
            return
        time.sleep(0.1)
    raise AssertionError("no ticks")


def decide(client, proposed="BUY", symbol="BTC-USD", **kw):
    hub = client.app.state.hub
    return client.portal.call(functools.partial(hub.ai.decide, symbol, proposed, "sma_cross",
                                                1_000_000_000, 100.0, **kw))


def test_accepted_decision_creates_order_that_fills_after_the_decision(app_with):
    prov = Scripted([GOOD])
    with app_with(prov) as c:
        wait_for_ticks(c)
        d = decide(c)
        assert d["status"] == "accepted" and d["final_action"] == "BUY" and d["executed"] == 1
        assert d["order"]["status"] == "pending"
        decision_bucket = (int(time.time()) // 60) * 60
        assert d["order"]["signal_bar"] >= decision_bucket - 60     # fills at an open AFTER the decision
        ctx = json.loads(prov.calls[0]["parts"][0].text.split("\n", 1)[1])
        assert ctx["proposed_action"] == "BUY" and ctx["sma"]["fast_window"] == 9
        assert ctx["account"]["cash"] == 100_000 and ctx["data"]["data_age_s"] is not None
        assert len(ctx["recent_completed_candles"]["rows"]) > 5
        assert prov.calls[0]["json"] is True
        assert c.get("/api/ai/decisions").json()[0]["id"] == d["id"]


@pytest.mark.parametrize("answer,status", [
    ('{"action":"SELL","confidence":0.99,"explanation":"I would rather go short here"}', "rejected"),
    ("I'm not sure, maybe buy?", "rejected"),
    ('{"action":"BUY","confidence":0.3,"explanation":"barely crossed, 0.004% apart"}', "held"),
])
def test_invalid_or_weak_answers_never_create_orders(app_with, answer, status):
    with app_with(Scripted([answer])) as c:
        wait_for_ticks(c)
        d = decide(c)
        assert d["status"] == status and d["final_action"] == "HOLD" and d["order"] is None
        assert c.get("/api/account").json()["orders"] == []


@pytest.mark.parametrize("kind", ["timeout", "rate_limited", "unavailable", "auth"])
def test_unavailable_ai_fails_safe_to_hold(app_with, kind):
    with app_with(Scripted([AIError(kind, "simulated failure")])) as c:
        wait_for_ticks(c)
        d = decide(c)
        assert d["status"] == "ai_error" and d["final_action"] == "HOLD" and d["order"] is None
        assert any(ch["name"] == "ai_call" and kind in ch["detail"] for ch in d["checks"])
        assert c.get("/api/ai/status").json()["recent_errors"][0]["error_kind"] == kind


def test_fallback_sma_mode_uses_the_proposal(app_with, monkeypatch):
    monkeypatch.setattr(config, "AI_FALLBACK", "sma")
    with app_with(Scripted([AIError("timeout", "slow")])) as c:
        wait_for_ticks(c)
        d = decide(c)
        assert d["status"] == "fallback_sma" and d["order"]["side"] == "BUY"


def test_stale_feed_skips_the_ai_call(app_with):
    prov = Scripted([GOOD])
    with app_with(prov) as c:
        wait_for_ticks(c)
        c.post("/api/feed/outage", json={"enabled": True})
        d = decide(c)
        assert d["status"] == "skipped" and "fresh_data" in d["reason"] and prov.calls == []


def test_no_key_means_hold_not_crash(app_with):
    with app_with(NoProvider()) as c:
        wait_for_ticks(c)
        d = decide(c)
        assert d["status"] == "ai_error" and "no_key" in d["reason"]
        assert c.get("/api/ai/status").json()["available"] is False


def test_budget_guard(app_with, monkeypatch):
    class Live(Scripted):
        mocked = False
    monkeypatch.setattr(config, "AI_MAX_CALLS_PER_DAY", 1)
    with app_with(Live([GOOD, GOOD])) as c:
        wait_for_ticks(c)
        decide(c, execute=False)
        d = decide(c, execute=False)
        assert d["status"] == "ai_error" and "budget" in d["reason"]


def test_decision_endpoint_and_bot_gate(app_with):
    """POST /api/ai/decision works for the current state; with the gate on, a cross becomes a proposal."""
    with app_with(MockProvider()) as c:
        wait_for_ticks(c)
        r = c.post("/api/ai/decision", json={"symbol": "ETH-USD", "execute": False}).json()
        assert r["trigger"] == "manual" and r["proposed"] in ("BUY", "SELL", "HOLD")
        assert r["mocked"] == 1 and r["status"] in ("accepted", "held", "skipped")
        hub = c.app.state.hub
        assert hub.trader.gate is True
        ev = hub.trader.on_candles([], 0)
        assert ev["proposals"] == []


# ------------------------------------------------------------------ 4. chat and vision
def test_chat_is_grounded_in_workstation_state(app_with):
    prov = Scripted(["Your simulated equity is $100,000.00 and BTC-USD is bearish."])
    with app_with(prov) as c:
        wait_for_ticks(c)
        r = c.post("/api/ai/chat", json={"messages": [{"role": "user", "text": "How is my account?"}]}).json()
        assert "100,000" in r["reply"]
        system = prov.calls[0]["system"]
        state = json.loads(system.split("WORKSTATION STATE (JSON):\n", 1)[1])
        assert state["account"]["cash"] == 100_000 and set(state["symbols"]) >= {"BTC-USD", "AAPL"}
        assert state["symbols"]["BTC-USD"]["data_age_s"] is not None and "feed" in state
        assert "User: How is my account?" in prov.calls[0]["parts"][0].text


def test_chat_errors_map_to_http(app_with):
    with app_with(NoProvider()) as c:
        r = c.post("/api/ai/chat", json={"messages": [{"role": "user", "text": "hi"}]})
        assert r.status_code == 503 and r.json()["detail"]["kind"] == "no_key"
    with app_with(Scripted([AIError("rate_limited", "429")])) as c:
        assert c.post("/api/ai/chat", json={"messages": [{"role": "user", "text": "hi"}]}).status_code == 429
    with app_with(MockProvider()) as c:
        assert c.post("/api/ai/chat", json={"messages": [{"role": "user", "text": "  "}]}).status_code == 400


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


def test_vision_sends_the_image_and_numeric_context(app_with):
    prov = Scripted(["Price is below both SMAs; the cyan SMA9 is under the amber SMA21."])
    with app_with(prov) as c:
        wait_for_ticks(c)
        img = "data:image/png;base64," + base64.b64encode(PNG).decode()
        r = c.post("/api/ai/vision", json={"image": img, "question": "Trend?", "symbol": "BTC-USD"}).json()
        assert r["image_bytes"] == len(PNG) and "SMA" in r["analysis"]
        parts = prov.calls[0]["parts"]
        assert parts[1].image == PNG and parts[1].mime == "image/png"
        assert "NUMERIC CONTEXT" in parts[0].text and "BTC-USD" in parts[0].text


def test_vision_rejects_bad_images(app_with, monkeypatch):
    with app_with(MockProvider()) as c:
        assert c.post("/api/ai/vision", json={"image": "%%%not-base64%%%"}).status_code == 400
        gif = base64.b64encode(b"GIF89a" + b"\x00" * 50).decode()
        assert c.post("/api/ai/vision", json={"image": gif}).status_code == 400
        monkeypatch.setattr(config, "MAX_IMAGE_BYTES", 100)
        assert c.post("/api/ai/vision", json={"image": base64.b64encode(PNG).decode()}).status_code == 413
