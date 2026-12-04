# AI services (Part 4.3)

> All trading remains **simulated**. No model output ever reaches a real broker.

## Provider and models
* **Google Gemini** handles all four roles. A single key covers text, vision and the Live API, and the free tier needs no billing account.
* The **key lives only in `backend/.env`** (`GEMINI_API_KEY=…`), which git ignores. The backend sends it in the `x-goog-api-key` header for REST calls and in the Live WebSocket URL. It is never sent to the browser, never logged, and never committed.
* **Models are picked automatically.** On startup the backend calls `GET /v1beta/models` and picks:
  * text and vision: the first available of `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-3.6-flash`, `gemini-3.8-flash`, … Flash-Lite comes first because the free tier allows roughly 500 requests a day for it, against about 20 for 3.8 Flash.
  * live audio: the first available of `gemini-3.8-live`, `gemini-3.1-flash-live-preview`, … If a model is rejected during session setup, the relay tries the next one.
  * `GEMINI_TEXT_MODEL` and `GEMINI_LIVE_MODEL` override the choice. The models actually used appear in the AI panel and in `feed_events` (`ai_setup`).
* `AI_PROVIDER` can be `auto` (Gemini when a key exists, otherwise **none**), `gemini`, `mock` (deterministic answers for tests, labelled **MOCK** everywhere) or `none`.

## 1. Decision API + automated bot — `app/ai/decision.py`, `app/ai/service.py`

**How the SMA crossover and the AI work together: "the SMA proposes, the AI confirms, the app checks."**

```
completed 1m candle ─► CrossoverDetector ─► cross? ─► PROPOSAL (BUY or SELL)
                                                        │
                       pre-checks (no API call needed) ◄┘  fresh live data (≤120 s)? position rule?
                                                        │ fail → SKIPPED, HOLD
                         Gemini (JSON mode) ◄───────────┘  context below
                                                        │ error/timeout/429/no key → AI_ERROR, HOLD (fail-safe)
                         validate() ◄───────────────────┘  7 checks below
                                                        │ invalid → REJECTED, HOLD
                                                        │ HOLD or low confidence → HELD, HOLD
                                                        ▼ all pass → ACCEPTED
                     SimBroker.submit(side) → pending → filled at the OPEN of the next candle AFTER the decision
```
* The model can **veto** a crossover (HOLD), but it can **never invent or invert** a trade. A SELL answer to a BUY proposal is rejected.
* The decision exists only once the model has answered, so the order is filled at the **open of the next candle after the decision time**. The fill never uses a price from before the decision.
* **Every decision** is stored in `ai_decisions`, whatever happened: the full context sent, the raw answer, every check, the AI action and confidence, the explanation, the final action, the status, the reason, the order and its status, the model, the latency and the mocked flag.
* `POST /api/ai/decision {symbol, execute}` asks about the **current** state of a symbol. The proposal is BUY if the symbol is bullish and the account is flat, SELL if it is bearish and the account is long, and HOLD otherwise. The UI buttons *Ask AI (dry run)* and *Ask AI & act* use it.

**Context sent to the model** (JSON; the exact copy is stored and viewable in the UI under *context sent / raw answer*):
* symbol, interval, trigger, `proposed_action`, the signal candle (time and close);
* SMA 9 and 21: the last values, their % separation, and the last 8 pairs;
* the last 30 **completed** candles (OHLCV);
* the last price; the data source, feed state and **data age**;
* the account: cash, equity, and the position (quantity, average cost, unrealized P/L);
* the execution rules (long-only, 10% sizing, fill at the next open, fees and slippage, simulated).

**Expected answer:** `{"action": "BUY|SELL|HOLD", "confidence": 0..1, "explanation": "1-3 sentences citing numbers"}`. The request asks for JSON with `responseMimeType: application/json`.

**Checks applied before a model answer can cause a simulated action:**

| # | Check | On failure |
|---|---|---|
| pre | `fresh_data`: feed LIVE and data age ≤ `AI_MAX_DATA_AGE_S` (120 s) | SKIPPED (the model is not called) |
| pre | `position_rule`: BUY only when flat with no pending order; SELL only with a position | SKIPPED |
| 1 | `json`: the answer is a JSON object (code fences are tolerated and noted) | REJECTED |
| 2 | `schema`: action is a string, confidence a number (not a bool), explanation a string | REJECTED |
| 3 | `action_enum`: BUY, SELL or HOLD | REJECTED |
| 4 | `no_inversion`: the proposed action or HOLD | REJECTED |
| 5 | `confidence`: within 0..1 | REJECTED |
| 6 | `explanation`: 10–800 characters | REJECTED |
| 7 | `threshold`: confidence ≥ `AI_MIN_CONFIDENCE` (0.6) | HELD |
| – | `ai_call`: no_key, timeout, rate_limited, auth, unavailable, blocked or budget | AI_ERROR → HOLD (or the SMA side if `AI_FALLBACK=sma`) |

There is also a **budget guard**: `AI_MAX_CALLS_PER_DAY` (400) protects the free-tier quota. Past it, calls fail as `budget` and the bot holds.

## 2. Chatbot — `POST /api/ai/chat`
* **It receives** the conversation (the last 12 turns) plus a system prompt containing a **workstation snapshot**: the time in ET; the feed state and source; for each symbol its price, change %, data age, SMA9/21, strategy state and any provisional cross; the account and positions; the last 8 orders; the last 5 AI decisions; and the last backtest.
* **Its instructions:** answer only from that state; say when something is unknown, stale or provisional; state that trading is simulated and not advice; give 2–6 sentences with numbers.
* **It helps the user** by explaining in plain language why the bot did or did not trade, how the account stands, and what the backtest means.

## 3. Vision — `POST /api/ai/vision`
* The browser captures **exactly what the user sees**: `chart.takeScreenshot()` from Lightweight Charts, as a PNG of the candles, volume, SMA lines and markers. It sends the image with an optional question.
* The backend checks that the image is valid base64, is PNG or JPEG (by its magic bytes) and is under 3 MB. It then sends the image together with a **numeric context** (last price, data age, SMA9/21 and the 1m state) and asks the model to describe what is *visible*, compare it with the numbers and point out any disagreement.
* **It helps the user** by giving a second, independent reading of the chart. When the image reading and the numbers disagree, that disagreement is itself informative: images are lossy, so the numbers are authoritative.

## 4. Two-way real-time speech — `WS /ws/voice` → Gemini Live — `app/ai/live.py`
* The browser captures the microphone with an AudioWorklet, resamples it to **16 kHz PCM16 mono** and sends 40 ms chunks to our backend. The backend **relays** them to the Gemini Live WebSocket (`BidiGenerateContent`).
* The model answers with **24 kHz PCM16** audio, which the browser plays gaplessly; an *interrupted* message stops playback. Input and output **transcriptions** appear in the assistant conversation.
* **No microphone needed for demos:** once a session is READY, *🔊 Ask sample question* plays a recorded spoken question (synthetic voice made with espeak-ng: "How is my simulated account doing, and what did the AI decide last?") through the **same** pipeline: it is decoded, resampled to 16 kHz PCM16, sent back-to-back in 100 ms chunks with 1 s of trailing silence, and followed by an explicit `audioStreamEnd`. (A first version paced the chunks with timers; the background browser pane throttled them, and Gemini Live ended the turn after hearing only "How" — see EVIDENCE-LOG #16.) The real microphone is muted while the clip plays.
* **Grounding:** the session's system instruction contains a snapshot of the workstation, and the model has one tool, **`get_workstation_state`**. When it is called, the backend answers with fresh data (shown in the UI as "🛠 voice assistant called get_workstation_state").
* **Why the audio goes through the backend:** the key stays on the server, the session is grounded with live data, and every failure becomes a clear UI message and a row in `ai_log` (kind `voice`).
* **Failure handling:**

| Failure | What happens |
|---|---|
| No key | `error no_key`; the UI shows *VOICE ERROR* with the reason |
| Upstream unreachable | `error unavailable: cannot reach Gemini Live …` |
| Setup rejected (e.g. the model is not enabled for the key) | Each live model in the preference list is tried, then `error unavailable … setup rejected (code …)` |
| Session dropped mid-way | `error closed: Gemini closed the session (code …)` |
| Microphone permission denied or no device | The UI shows *Microphone unavailable: NotAllowedError …* and closes the session |
| User stops | `stop` → both sockets are closed and the session is logged |

## Mocked vs. live evidence
* `ai_log.mocked`, `ai_decisions.mocked`, the **MOCK** pills in the UI and the `MOCK` prefix of every mock answer keep the two apart.
* The automated tests (pytest and Playwright) use **only** mocked or scripted providers and a fake Live upstream; they never call Google.
* The **live-provider observations** (real Gemini decisions, chat, vision and voice) are recorded in the report and the evidence log, with the model names that were actually used.

## Limits and costs
* Free tier: low request-per-day limits. Hitting them produces 429 → `rate_limited` → the bot holds, and the chat or vision panel shows the error.
* The AI step is **not backtested**. Replaying past crossovers through an LLM would cost quota, and the model may already "know" those dates (look-ahead through its training data). The backtest therefore evaluates the SMA rule alone, and the AI's effect is observed live.
* The quality of model answers is not guaranteed. The checks guarantee only that a bad answer cannot cause an unintended simulated action.
