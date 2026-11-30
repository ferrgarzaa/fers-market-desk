"""AI providers behind one small interface.

GeminiProvider  – live Google Gemini over REST (generateContent) with the key sent in the
                  `x-goog-api-key` header from the backend only (never to the browser, never logged).
MockProvider    – deterministic answers for tests / offline demos. Every answer starts with "MOCK"
                  and `mocked=True` is stored with each call, so mocked and live evidence never mix.
NoProvider      – no key configured: every call raises AIError("no_key"). The app keeps working
                  and the bot falls back to HOLD.

Errors are normalised to AIError(kind) so callers can react the same way for every provider:
no_key | auth | rate_limited | timeout | unavailable | bad_request | blocked | budget | bad_response
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Optional

import httpx


class AIError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass
class Part:
    text: Optional[str] = None
    image: Optional[bytes] = None
    mime: str = "image/png"

    def to_gemini(self) -> dict:
        if self.image is not None:
            return {"inlineData": {"mimeType": self.mime, "data": base64.b64encode(self.image).decode()}}
        return {"text": self.text or ""}


class Provider:
    name = "base"
    mocked = False
    text_model: Optional[str] = None
    live_model: Optional[str] = None

    async def setup(self):
        pass

    async def generate(self, system: str, parts: list[Part], json_mode: bool = False,
                       timeout: float = 20.0) -> str:
        raise NotImplementedError

    def status(self) -> dict:
        return {"provider": self.name, "mocked": self.mocked, "text_model": self.text_model,
                "live_model": self.live_model, "available": True}


class NoProvider(Provider):
    name = "none"

    async def generate(self, system, parts, json_mode=False, timeout=20.0):
        raise AIError("no_key", "GEMINI_API_KEY is not set – AI services are unavailable")

    def status(self):
        return {**super().status(), "available": False,
                "detail": "No GEMINI_API_KEY in backend/.env – AI is unavailable (the bot holds)."}


class MockProvider(Provider):
    """Deterministic stand-in. Decision prompts are answered by confirming the proposed action."""
    name = "mock"
    mocked = True
    text_model = "mock-text"
    live_model = "mock-live"

    async def generate(self, system, parts, json_mode=False, timeout=20.0):
        text = "\n".join(p.text or "" for p in parts)
        if json_mode:
            m = re.search(r'"proposed_action":\s*"(BUY|SELL|HOLD)"', text)
            action = m.group(1) if m else "HOLD"
            return json.dumps({"action": action, "confidence": 0.72,
                               "explanation": f"MOCK: confirming the proposed {action} from the SMA rule "
                                              f"(deterministic test answer, not a model)."})
        imgs = [p for p in parts if p.image is not None]
        if imgs:
            return (f"MOCK vision: received a {len(imgs[0].image)}-byte {imgs[0].mime} chart image. "
                    "A real model would describe the trend, the SMA lines and volume here.")
        return "MOCK reply: I can see the workstation context (prices, SMAs, account) but I am not a real model."


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, api_key: str, base_url: str, text_pref: list[str], live_pref: list[str],
                 text_model: str = "", live_model: str = "", client: Optional[httpx.AsyncClient] = None):
        if not api_key:
            raise ValueError("api_key required")
        self._key = api_key
        self.base = base_url.rstrip("/")
        self.text_pref, self.live_pref = text_pref, live_pref
        self.text_model = text_model or None
        self.live_model = live_model or None
        self.client = client or httpx.AsyncClient(timeout=30)
        self.available_models: list[str] = []
        self.setup_error: Optional[str] = None

    def _headers(self):
        return {"x-goog-api-key": self._key, "Content-Type": "application/json"}

    async def setup(self):
        """Ask the API which models this key can use and pick text + live models from the preference
        lists (explicit GEMINI_TEXT_MODEL / GEMINI_LIVE_MODEL always win)."""
        try:
            names, token = [], None
            methods: dict[str, list[str]] = {}
            for _ in range(10):
                params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
                r = await self.client.get(f"{self.base}/models", headers=self._headers(), params=params)
                self._raise_for(r)
                body = r.json()
                for m in body.get("models", []):
                    n = m.get("name", "").removeprefix("models/")
                    names.append(n)
                    methods[n] = m.get("supportedGenerationMethods", [])
                token = body.get("nextPageToken")
                if not token:
                    break
            self.available_models = names
            if not self.text_model:
                self.text_model = next((m for m in self.text_pref if m in names), None) or next(
                    (n for n in names if "generateContent" in methods.get(n, []) and "flash" in n), None)
            if not self.live_model:
                self.live_model = next((m for m in self.live_pref if m in names), None) or next(
                    (n for n in names if "bidiGenerateContent" in methods.get(n, [])), None)
        except AIError as e:
            self.setup_error = f"{e.kind}: {e.message}"
            self.text_model = self.text_model or self.text_pref[0]
            self.live_model = self.live_model or self.live_pref[0]
        except Exception as e:  # network down at startup: keep defaults, report it
            self.setup_error = f"unavailable: {type(e).__name__}: {e}"
            self.text_model = self.text_model or self.text_pref[0]
            self.live_model = self.live_model or self.live_pref[0]

    @staticmethod
    def _raise_for(r: httpx.Response):
        if r.status_code < 400:
            return
        try:
            msg = r.json().get("error", {}).get("message", r.text[:300])
        except Exception:
            msg = r.text[:300]
        kind = {400: "bad_request", 401: "auth", 403: "auth", 404: "bad_request", 429: "rate_limited"}.get(
            r.status_code, "unavailable" if r.status_code >= 500 else "bad_request")
        raise AIError(kind, f"HTTP {r.status_code}: {msg}")

    async def generate(self, system, parts, json_mode=False, timeout=20.0):
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [p.to_gemini() for p in parts]}],
            "generationConfig": {"temperature": 0.2,
                                 **({"responseMimeType": "application/json"} if json_mode else {})},
        }
        try:
            r = await self.client.post(f"{self.base}/models/{self.text_model}:generateContent",
                                       headers=self._headers(), json=body, timeout=timeout)
        except httpx.TimeoutException:
            raise AIError("timeout", f"no answer from Gemini within {timeout:.0f}s")
        except httpx.HTTPError as e:
            raise AIError("unavailable", f"{type(e).__name__}: {e}")
        self._raise_for(r)
        data = r.json()
        cands = data.get("candidates") or []
        if not cands:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise AIError("blocked", f"Gemini returned no answer ({reason})")
        texts = [p.get("text", "") for p in (cands[0].get("content") or {}).get("parts", []) if "text" in p]
        out = "".join(texts).strip()
        if not out:
            raise AIError("bad_response", f"empty answer (finishReason={cands[0].get('finishReason')})")
        return out

    def status(self):
        return {**super().status(), "available": True, "setup_error": self.setup_error,
                "models_visible": len(self.available_models)}


def make_provider(kind: str, api_key: str, cfg) -> Provider:
    if kind == "mock":
        return MockProvider()
    if kind == "none":
        return NoProvider()
    if kind in ("gemini", "auto"):
        if api_key:
            return GeminiProvider(api_key, cfg.GEMINI_BASE_URL, cfg.TEXT_MODEL_PREFERENCE,
                                  cfg.LIVE_MODEL_PREFERENCE, cfg.GEMINI_TEXT_MODEL, cfg.GEMINI_LIVE_MODEL)
        return NoProvider()
    raise ValueError(f"unknown AI_PROVIDER {kind!r}")
