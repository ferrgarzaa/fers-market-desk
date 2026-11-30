"""Two-way real-time speech: browser <-> our backend (/ws/voice) <-> Gemini Live API.

Why relay through the backend instead of letting the browser talk to Gemini directly?
* the API key stays on the server (never sent to the browser),
* the session is grounded: the backend writes the system instruction with a workstation snapshot
  and answers the model's `get_workstation_state` tool calls with fresh data,
* every failure (no key, connection refused, setup rejected, session dropped) is turned into a
  clear message for the UI and a row in ai_log.

Browser -> backend   {"type":"audio","data":<b64 PCM16 16 kHz mono>} | {"type":"text","text":...}
                     {"type":"audio_end"} | {"type":"stop"}
Backend -> browser   {"type":"status","state":"connecting|ready|closed", ...}
                     {"type":"audio","data":<b64 PCM16>,"mime":"audio/pcm;rate=24000"}
                     {"type":"transcript","who":"user|ai","text":...}
                     {"type":"tool","name":...} {"type":"interrupted"} {"type":"turn_complete"}
                     {"type":"error","kind":...,"detail":...}
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import struct
import time
from typing import TYPE_CHECKING

from fastapi import WebSocket, WebSocketDisconnect

from .. import config
from .providers import AIError
from .service import VOICE_SYSTEM

if TYPE_CHECKING:  # pragma: no cover
    from ..main import Hub

TOOLS = [{"functionDeclarations": [{
    "name": "get_workstation_state",
    "description": "Current state of the simulated market workstation: prices with data age, feed status, "
                   "SMA 9/21 strategy state per symbol, simulated account and positions, recent orders, "
                   "recent AI trading decisions and the last backtest.",
}]}]


def setup_message(model: str, snapshot: dict) -> dict:
    return {"setup": {
        "model": f"models/{model}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": config.VOICE_NAME}}},
        },
        "systemInstruction": {"parts": [{"text": VOICE_SYSTEM + json.dumps(snapshot, default=str)}]},
        "tools": TOOLS,
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
    }}


def _beep(seconds=0.25, rate=24000, freq=660) -> str:
    n = int(seconds * rate)
    pcm = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * freq * i / rate))) for i in range(n))
    return base64.b64encode(pcm).decode()


async def _mock_session(ws: WebSocket, hub: "Hub"):
    """MOCK voice: proves the browser audio path and UI without a provider. Labelled MOCK."""
    await ws.send_json({"type": "status", "state": "ready", "model": "mock-live", "mocked": True})
    chunks = 0
    while True:
        msg = await ws.receive_json()
        t = msg.get("type")
        if t == "audio":
            chunks += 1
        if (t == "audio" and chunks >= 25) or t in ("audio_end", "text"):   # ~1 s of speech -> reply
            said = msg.get("text") or f"({chunks} audio chunks)"
            await ws.send_json({"type": "transcript", "who": "user", "text": said})
            st = hub.ai.workstation_snapshot()
            await ws.send_json({"type": "tool", "name": "get_workstation_state"})
            eq = st["account"]["equity"]
            await ws.send_json({"type": "transcript", "who": "ai",
                                "text": f"MOCK voice: the simulated account equity is ${eq:,.2f}."})
            await ws.send_json({"type": "audio", "data": _beep(), "mime": "audio/pcm;rate=24000"})
            await ws.send_json({"type": "turn_complete"})
            chunks = 0
        elif t == "stop":
            return


async def voice_session(ws: WebSocket, hub: "Hub", connect=None):
    """Run one voice session. `connect` is injectable for tests (defaults to websockets.connect)."""
    import websockets

    connect = connect or websockets.connect
    await ws.accept()
    svc = hub.ai
    prov = svc.provider
    t0 = time.perf_counter()
    err: AIError | None = None
    try:
        if prov.name == "none":
            raise AIError("no_key", "GEMINI_API_KEY is not set – live audio is unavailable")
        if prov.mocked:
            await _mock_session(ws, hub)
            return
        await ws.send_json({"type": "status", "state": "connecting", "model": prov.live_model})
        prefs = getattr(prov, "live_pref", None) or config.LIVE_MODEL_PREFERENCE
        candidates = [prov.live_model] + [m for m in prefs
                                          if m != prov.live_model and (not getattr(prov, "available_models", None)
                                                                       or m in prov.available_models)]
        sep = "&" if "?" in config.GEMINI_LIVE_URL else "?"
        url = f"{config.GEMINI_LIVE_URL}{sep}key={prov._key}"  # never logged or sent to the browser
        upstream, model, last_reason = None, None, ""
        for m in [c for c in candidates if c]:
            try:
                up = await connect(url, open_timeout=10, max_size=None)
            except Exception as e:
                raise AIError("unavailable", f"cannot reach Gemini Live: {type(e).__name__}: {str(e)[:200]}")
            await up.send(json.dumps(setup_message(m, svc.workstation_snapshot())))
            try:
                first = await asyncio.wait_for(up.recv(), timeout=15)
                data = json.loads(first if isinstance(first, str) else first.decode())
                if "setupComplete" in data:
                    upstream, model = up, m
                    break
                last_reason = f"unexpected first message: {str(data)[:200]}"
            except asyncio.TimeoutError:
                last_reason = "no setupComplete within 15s"
            except Exception as e:  # closed during setup, e.g. model not available for this key
                code = getattr(e, "code", None) or getattr(getattr(e, "rcvd", None), "code", None)
                reason = getattr(e, "reason", None) or getattr(getattr(e, "rcvd", None), "reason", "") or str(e)
                last_reason = f"setup rejected for {m} (code {code}): {str(reason)[:200]}"
            try:
                await up.close()
            except Exception:
                pass
        if upstream is None:
            raise AIError("unavailable", f"Gemini Live session could not start – {last_reason}")
        await ws.send_json({"type": "status", "state": "ready", "model": model, "mocked": False})

        async def browser_to_gemini():
            while True:
                msg = await ws.receive_json()
                t = msg.get("type")
                if t == "audio":
                    await upstream.send(json.dumps({"realtimeInput": {"audio": {
                        "data": msg["data"], "mimeType": "audio/pcm;rate=16000"}}}))
                elif t == "text":
                    await upstream.send(json.dumps({"realtimeInput": {"text": str(msg.get("text", ""))[:2000]}}))
                elif t == "audio_end":
                    await upstream.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
                elif t == "stop":
                    return "stopped by user"

        async def gemini_to_browser():
            async for raw in upstream:
                data = json.loads(raw if isinstance(raw, str) else raw.decode())
                sc = data.get("serverContent")
                if sc:
                    for part in (sc.get("modelTurn") or {}).get("parts", []):
                        inline = part.get("inlineData")
                        if inline and inline.get("data"):
                            await ws.send_json({"type": "audio", "data": inline["data"],
                                                "mime": inline.get("mimeType", "audio/pcm;rate=24000")})
                    if (sc.get("inputTranscription") or {}).get("text"):
                        await ws.send_json({"type": "transcript", "who": "user", "text": sc["inputTranscription"]["text"]})
                    if (sc.get("outputTranscription") or {}).get("text"):
                        await ws.send_json({"type": "transcript", "who": "ai", "text": sc["outputTranscription"]["text"]})
                    if sc.get("interrupted"):
                        await ws.send_json({"type": "interrupted"})
                    if sc.get("turnComplete"):
                        await ws.send_json({"type": "turn_complete"})
                if data.get("toolCall"):
                    responses = []
                    for fc in data["toolCall"].get("functionCalls", []):
                        await ws.send_json({"type": "tool", "name": fc.get("name")})
                        if fc.get("name") == "get_workstation_state":
                            result = {"result": svc.workstation_snapshot()}
                        else:
                            result = {"error": f"unknown tool {fc.get('name')}"}
                        responses.append({"id": fc.get("id"), "name": fc.get("name"), "response": result})
                    await upstream.send(json.dumps({"toolResponse": {"functionResponses": responses}}, default=str))
                if data.get("goAway"):
                    await ws.send_json({"type": "warning", "text": f"Gemini will end the session soon ({data['goAway'].get('timeLeft')})"})
            code = getattr(upstream, "close_code", None)
            reason = getattr(upstream, "close_reason", "") or ""
            raise AIError("closed", f"Gemini closed the session (code {code}{': ' + reason if reason else ''})")

        tasks = [asyncio.create_task(browser_to_gemini()), asyncio.create_task(gemini_to_browser())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        try:
            await upstream.close()
        except Exception:
            pass
        for t in done:
            exc = t.exception()
            if isinstance(exc, AIError):
                raise exc
            if isinstance(exc, WebSocketDisconnect):
                return
            if exc is not None:
                raise AIError("closed", f"{type(exc).__name__}: {str(exc)[:200]}")
    except WebSocketDisconnect:
        return
    except AIError as e:
        err = e
        try:
            await ws.send_json({"type": "error", "kind": e.kind, "detail": e.message})
        except Exception:
            pass
    finally:
        svc._log("voice", getattr(prov, "live_model", None), err is None, int((time.perf_counter() - t0) * 1000),
                 "voice session", None, error=err)
        try:
            await ws.send_json({"type": "status", "state": "closed"})
            await ws.close()
        except Exception:
            pass
