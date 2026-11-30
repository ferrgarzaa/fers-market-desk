"""Live-audio relay tests with a fake Gemini Live upstream (MOCKED – no network, no key).

Covers: happy path (setup, audio out, transcripts, tool call answered with workstation state),
setup rejected for every model, upstream unreachable, session dropped mid-way, no key, mock mode."""
import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.providers import GeminiProvider, MockProvider, NoProvider
from app.main import create_app


class Closed(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code, self.reason = code, reason


class FakeUpstream:
    """Mimics the subset of a websockets client connection that the relay uses."""

    def __init__(self, script, setup_ok=True, reject=None, close_code=1000):
        self.sent = []
        self.script = list(script)
        self.setup_ok, self.reject = setup_ok, reject
        self.close_code, self.close_reason = close_code, "fake end"
        self.closed = False
        self._got_tool_response = asyncio.Event()

    async def send(self, msg):
        self.sent.append(json.loads(msg))
        if "toolResponse" in self.sent[-1]:
            self._got_tool_response.set()

    async def recv(self):
        if self.reject:
            raise Closed(*self.reject)
        return json.dumps({"setupComplete": {}}).encode()

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for item in self.script:
            if item == "WAIT_TOOL_RESPONSE":
                await asyncio.wait_for(self._got_tool_response.wait(), 5)
                continue
            yield json.dumps(item).encode()
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)

    async def close(self):
        self.closed = True


def gemini_provider():
    p = GeminiProvider("SECRET-KEY-XYZ", "https://example.test/v1beta", ["t"], ["live-a", "live-b"],
                       text_model="t", live_model="live-a",
                       client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    return p


def client_with(tmp_path, provider, connect=None):
    app = create_app(db_path=tmp_path / f"v{time.time_ns()}.db", feed_mode="fake", ai_provider=provider)
    if connect:
        app.state.live_connect = connect
    return TestClient(app)


def collect(ws, until, limit=30):
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if until(m):
            break
    return msgs


HAPPY = [
    {"serverContent": {"inputTranscription": {"text": "What is my equity?"}}},
    {"toolCall": {"functionCalls": [{"id": "call-1", "name": "get_workstation_state", "args": {}}]}},
    "WAIT_TOOL_RESPONSE",
    {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "AAAA"}}]}}},
    {"serverContent": {"outputTranscription": {"text": "Your simulated equity is $100,000."}}},
    {"serverContent": {"turnComplete": True}},
]


def test_happy_path_relays_audio_transcripts_and_answers_tool_calls(tmp_path):
    ups = []

    async def connect(url, **kw):
        assert "SECRET-KEY-XYZ" in url          # key goes to Google from the backend only
        u = FakeUpstream(HAPPY)
        ups.append(u)
        return u

    with client_with(tmp_path, gemini_provider(), connect) as c:
        with c.websocket_connect("/ws/voice") as ws:
            msgs = collect(ws, lambda m: m.get("state") == "ready")
            assert msgs[0] == {"type": "status", "state": "connecting", "model": "live-a"}
            assert all("SECRET" not in json.dumps(m) for m in msgs)     # never sent to the browser
            ws.send_json({"type": "audio", "data": "AQID"})
            msgs = collect(ws, lambda m: m.get("type") == "turn_complete")
            types = [m["type"] for m in msgs]
            assert {"transcript", "tool", "audio", "turn_complete"} <= set(types)
            assert any(m.get("who") == "ai" and "100,000" in m["text"] for m in msgs)
            ws.send_json({"type": "stop"})
        up = ups[0]
        setup = up.sent[0]["setup"]
        assert setup["model"] == "models/live-a" and setup["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert "SIMULATED" in setup["systemInstruction"]["parts"][0]["text"]
        assert setup["tools"][0]["functionDeclarations"][0]["name"] == "get_workstation_state"
        audio = [m for m in up.sent if "realtimeInput" in m][0]["realtimeInput"]["audio"]
        assert audio == {"data": "AQID", "mimeType": "audio/pcm;rate=16000"}
        tool = [m for m in up.sent if "toolResponse" in m][0]["toolResponse"]["functionResponses"][0]
        assert tool["id"] == "call-1" and tool["response"]["result"]["account"]["cash"] == 100_000
        log = c.get("/api/ai/status").json()
        assert log["recent_errors"] == []


def test_setup_rejected_tries_next_model_then_reports(tmp_path):
    tried = []

    async def connect(url, **kw):
        u = FakeUpstream([], reject=(1008, "models/x is not found for API version v1beta"))
        tried.append(u)
        return u

    with client_with(tmp_path, gemini_provider(), connect) as c:
        with c.websocket_connect("/ws/voice") as ws:
            msgs = collect(ws, lambda m: m.get("type") == "error")
            err = msgs[-1]
            assert err["kind"] == "unavailable" and "1008" in err["detail"] and "not found" in err["detail"]
        assert len(tried) >= 2                                   # fell back to another live model
        assert [u.sent[0]["setup"]["model"] for u in tried][:2] == ["models/live-a", "models/live-b"]
        assert c.get("/api/ai/status").json()["recent_errors"][0]["kind"] == "voice"


def test_upstream_unreachable(tmp_path):
    async def connect(url, **kw):
        raise OSError("Network is unreachable")

    with client_with(tmp_path, gemini_provider(), connect) as c:
        with c.websocket_connect("/ws/voice") as ws:
            err = collect(ws, lambda m: m.get("type") == "error")[-1]
            assert err["kind"] == "unavailable" and "unreachable" in err["detail"]


def test_session_dropped_mid_way(tmp_path):
    async def connect(url, **kw):
        return FakeUpstream([{"serverContent": {"outputTranscription": {"text": "Hello"}}}], close_code=1011)

    with client_with(tmp_path, gemini_provider(), connect) as c:
        with c.websocket_connect("/ws/voice") as ws:
            msgs = collect(ws, lambda m: m.get("type") == "error")
            assert msgs[-1]["kind"] == "closed" and "1011" in msgs[-1]["detail"]
            assert collect(ws, lambda m: m.get("state") == "closed")[-1]["state"] == "closed"


def test_no_key_reports_unavailable_audio(tmp_path):
    with client_with(tmp_path, NoProvider()) as c:
        with c.websocket_connect("/ws/voice") as ws:
            err = ws.receive_json()
            assert err["type"] == "error" and err["kind"] == "no_key"


def test_mock_voice_is_labelled(tmp_path):
    with client_with(tmp_path, MockProvider()) as c:
        with c.websocket_connect("/ws/voice") as ws:
            ready = ws.receive_json()
            assert ready["state"] == "ready" and ready["mocked"] is True
            ws.send_json({"type": "audio", "data": "AAAA"})
            ws.send_json({"type": "audio_end"})
            msgs = collect(ws, lambda m: m.get("type") == "turn_complete")
            assert any(m.get("who") == "ai" and m["text"].startswith("MOCK") for m in msgs)
            assert any(m["type"] == "audio" for m in msgs)
            ws.send_json({"type": "stop"})
