# Assignment 4.3 — AI-Assisted Automated Trading and Interaction

**Student:** Fernanda Garza Martínez ([ferrgarzaa](https://github.com/ferrgarzaa)) · IST 402
**Application:** *Fer's Market Desk*, continued from [4.1](docs/reports/report-4.1.md) and [4.2](docs/reports/report-4.2.md)

| | |
|---|---|
| **GitHub repository** | https://github.com/ferrgarzaa/fers-market-desk |
| **Submitted commit** | `4f300045840f39c224a843d1b02e823ad6cc06a4` — https://github.com/ferrgarzaa/fers-market-desk/commit/4f300045840f39c224a843d1b02e823ad6cc06a4 |
| **Demo + process video (58 s, with sound; the voice conversation is played at 1.7× speed, labelled on screen, to fit the 1-minute limit)** | https://github.com/ferrgarzaa/fers-market-desk/blob/main/docs/demo/fers-market-desk-4.3-demo.mp4 (click *View raw* / download to play) |
| **Extra evidence: full voice conversation (1 min 23 s, unedited)** | https://github.com/ferrgarzaa/fers-market-desk/blob/main/docs/demo/voice-conversation-full.mp4 — my whole live conversation with the voice assistant, including the question about how the app works |
| **CI (GitHub Actions)** | https://github.com/ferrgarzaa/fers-market-desk/actions |
| **AI design** | [docs/AI.md](docs/AI.md) · [EVIDENCE-LOG.md](EVIDENCE-LOG.md) (#11–#16) · [AI-USE.md](AI-USE.md) |

![Part 4.3 dashboard](docs/evidence/e2e-4.3-ai.png)

---

## 1. What was completed

**Provider:** Google Gemini, called **only from the backend**. The key lives in `backend/.env` (git-ignored) and never reaches the browser, the logs or the repository. Models are picked automatically from the ones the key can use. In the live run these were **`gemini-3.5-flash-lite`** (decisions, chat, vision) and **`gemini-3.8-live`** (voice).

**Decision API — `POST /api/ai/decision` and the bot's AI step** ([AI.md §1](docs/AI.md))
* **Information sent** (as JSON; the exact copy is stored and viewable in the UI):
  * the symbol, the proposed action and what it would do (open a long, or close the existing long);
  * SMA 9/21 values, their % separation and the last 8 pairs;
  * the last 30 **completed** 1m candles;
  * the last price, the feed state and the **data age**;
  * cash, equity and the open position;
  * the execution rules: long-only, 10% sizing, fill at the next open, fees and slippage, simulated.
* **Response received:** `{"action","confidence","explanation"}`, requested in JSON mode.
* **Checks before any simulated action:**
  * two pre-checks that need no API call: fresh live data (≤ 120 s) and the position rule;
  * seven answer checks: valid JSON, schema, action in {BUY, SELL, HOLD}, **no inversion** of the proposal, confidence in 0..1, explanation of 10–800 characters, and **confidence ≥ 0.6**.
* **Outcomes:**
  * invalid answer → **rejected**;
  * HOLD or low confidence → **held**;
  * no key, timeout, 429 or 503 → **ai_error → HOLD** (fail-safe);
  * pre-check failure → **skipped**.

**Automated bot: how the SMA crossover and the AI work together**
* The **SMA 9/21 crossover on completed 1m candles proposes** a trade.
* **Gemini confirms or holds.** It can veto a crossover but can never create or reverse a trade.
* **The app checks** the answer. An accepted decision becomes a simulated order that fills at the **open of the next candle after the decision**.
* Every decision, traded or not, is stored in `ai_decisions`.
* The **AI decisions** panel shows the proposal, the AI action and confidence, the explanation, ✓/✗ for every check, the final action (trade or NO TRADE), the order status, and the context and raw answer. A pop-up and the *Sim account* and *Orders & fills* panels show the resulting account state.

**AI-assisted interaction** ([AI.md §2–4](docs/AI.md))
* **Chatbot** (`/api/ai/chat`).
  * It receives a workstation snapshot plus the conversation. The snapshot holds prices with data age, the feed status, the SMA state per symbol, the account and positions, recent orders and AI decisions, and the last backtest.
  * It answers only from that state, says when data is stale or provisional, and states that trading is simulated.
* **Vision** (`/api/ai/vision`).
  * The browser sends `chart.takeScreenshot()`, which is exactly what the user sees: candles, volume, SMA lines and markers.
  * The backend validates the PNG or JPEG and adds a small numeric context.
  * The model describes the visible trend and SMAs, and **cross-checks the image against the numbers**.
* **Two-way real-time speech** (`/ws/voice`, relayed by the backend to Gemini Live).
  * The microphone is captured with an AudioWorklet as **16 kHz PCM16**. The answer comes back as **24 kHz PCM16** and plays gaplessly, and the transcripts appear in the same conversation.
  * The model is grounded through a **`get_workstation_state` tool** that the backend answers with fresh data.
  * *🔊 Ask sample question* sends a recorded spoken question through the same pipeline, so voice can be demonstrated where no microphone is available.

## 2. Demonstration — the complete path with the live provider (Dec 3 2026, my laptop, live Yahoo feed)
1. **Market data and indicators:** ETH-USD was bearish, with SMA9 1600.79 < SMA21 1604.36 (−0.22%). The account held 5.03 ETH, bought earlier by the 4.2 bot.
2. **Checked model decision (#11):** the rule proposed SELL, and Gemini answered **SELL 0.85**: *"The fast SMA (1600.79) remains below the slow SMA (1604.36) with a negative separation of −0.22%, confirming continued downward momentum… closing it per the SELL proposal aligns with the active crossover state."* All 9 checks passed.
3. **Simulated outcome:** order #5 was **filled at the 20:43 open, at 1603.40**. It sold 5.03 ETH with a realized P/L of **−$935.96**, leaving $89,064.04 in cash, the position closed and equity at $97,330.
4. **Hold examples:** on an AAPL crossover BUY (#7), the model answered **HOLD 0.90**: *"volume of 0.0 … SMA separation 0.00156% … this crossover unreliable"* (it was after hours), so no trade was made. Two SELL proposals without a position were **skipped** without calling the AI.
5. **Chatbot:** *"The AI sold ETH because the fast SMA (1601.77) was below the slow SMA (1604.21)… realized loss of −$935.96… cash $89,064.04 and a total equity of $97,333.22… ETH data age is 6.8 seconds."*
6. **Vision (5.4 s):** it read the sharp drop, the volume spike near 20:15 and SMA9 under SMA21, matched them to the numeric SMAs, and said that decimals cannot be read reliably from pixels.
7. **Live voice (`gemini-3.8-live`) with my real microphone** (in Chrome, 20:56 ET; my whole conversation is in the video with sound: silences cut, played at 1.7× speed and labelled on screen. The unedited normal-speed recording is linked above as extra evidence): I asked *"Can you give me an overview of the market, please?"*. The model called **`get_workstation_state`** and answered aloud that the market was showing a general downturn, citing the current Bitcoin and Ethereum prices from the workstation. Asked which stock is strong, it declined to give financial advice and pointed out that the workstation is simulated. Asked how the app works, it explained that Fer's Market Desk is a simulated workstation where the SMA crossover proposes trades and the AI confirms them. Earlier, the recorded sample question had also produced a tool call and a spoken answer: *"Your overall account return is currently negative 2.69%, with total equity at 97,307 dollars and 35 cents…"*

The table of all 13 live decisions is in [EVIDENCE-LOG #16](EVIDENCE-LOG.md).

## 3. Key design decisions
1. **The SMA proposes, the AI confirms, the app checks.** The tested and backtested rule is the only source of trade ideas. The model is a checked filter: it can veto, but it can **never invert** a trade.
2. **Fail safe.** Every AI failure ends in HOLD, with the reason recorded. `AI_FALLBACK=sma` exists but is off.
3. **Fill after the decision.** The order fills at the open of the next candle after the model answered, never at a price from before the decision existed.
4. **Pre-checks before spending a call.** Stale data and position rules are resolved locally. Together with Flash-Lite first and a daily budget guard, this protects the free-tier quota.
5. **Backend relay for live audio.** The key stays server-side, the session is grounded with a tool, and every failure becomes a UI message and an `ai_log` row.
6. **Mocked and live never mix.** Every call and decision stores a `mocked` flag, the UI shows MOCK pills, mock answers start with "MOCK", and the tests never call Google.

## 4. Verification results
* **Backend: 99/99 pytest tests pass, all with mocked providers** ([table](docs/VERIFICATION.md)).
  * **Invalid model responses:** 10 malformed answers (prose, empty, array, missing field, string or bool confidence, "STRONG BUY", inversion, confidence 1.4, a 2-character explanation) are each rejected by the expected check and never trade. Low confidence and HOLD are held.
  * **Unavailable services:** timeout, 429, 503 and auth errors → HOLD; no key → HOLD, and HTTP 503 for chat; HTTP status classification; blocked or empty answers; the budget guard; a stale feed skips the AI call entirely.
  * **Audio-session failure** (with a fake Gemini Live upstream): a rejected setup (it falls back to the next model, then reports the code), an unreachable upstream, a session dropped mid-way (code 1011), no key, and the labelled mock mode. The happy path checks the setup, audio in both directions, transcripts, the tool answer, and that the key is never sent to the browser.
  * **Decision path end to end:** the exact context sent, an order that fills after the decision, and the fallback mode.
* **Browser tests (Playwright): 3/3 pass.** The 4.3 test runs the MOCK provider with **Chrome's fake microphone** and covers a decision card with checks, a chat answer, vision with the chart thumbnail, and voice (READY → spoken mock reply → sample question → stop).
* **GitHub Actions** runs everything on every push.
* **Clean checkout verified:** a fresh `git clone`, new venv, `pip install`, `pytest` (99 passed), `npm ci` and `vite build`. There is no `.env` or key in the repository.
* **Mocked checks vs. live-provider observations:** everything in the automated suites is mocked. The live observations in §2 and [EVIDENCE-LOG #16](EVIDENCE-LOG.md) come from real Gemini calls (`mocked=0` in `ai_log`). They include **real failures** that the app handled: no key (#1–4), timeouts (#8, and a chat 504), and **HTTP 503 "model is currently experiencing high demand"** (#12).

## 5. Process: failures and revised approaches (details in [EVIDENCE-LOG](EVIDENCE-LOG.md))
* **#16 — The live model misread "long-only".** Gemini held a valid SELL, saying *"long-only, meaning a SELL action cannot be executed"*. The context never said that a SELL **closes** the long position. Commit `213b9f5` added `what_the_proposal_does` and a prompt rule, and in the same situation the model then confirmed the SELL (0.85):
  ```python
  "what_the_proposal_does": ("open a new long position" if proposed == "BUY" else
                             "close (sell) the existing long position" if proposed == "SELL" else "nothing"),
  ```
* **#16 — A voice turn was cut after "How".** The audio chunks were paced by timers, and the background pane throttled them. Commit `b65e027` sends the clip back-to-back and then sends `audioStreamEnd`. After that, Gemini Live called the tool and answered.
* **#13** — A test caught the voice relay using the wrong list of fallback models.
* **#12** — Penn State blocks AI Studio, and my personal account needed Google's age verification before a key could be created.
* **#11** — Flash-Lite was chosen over 3.8 Flash because the free tier allows about 20 requests a day for 3.8 Flash.

## 6. Remaining limitations
* **Model quality is not guaranteed.** The checks only guarantee that a bad answer cannot cause an unintended simulated action. Under high demand the free-tier model sometimes times out or returns 503, and the bot then holds.
* **The AI step is not backtested.** Backtesting it would spend quota, and the model may already know historical prices through its training data, which is a form of look-ahead. The backtest covers the SMA rule only.
* **Voice:** two-way speech was demonstrated with my **real microphone** in Chrome and recorded with sound. With the recorded sample question, Gemini's input transcription once showed only the first word, although the answer matched the whole question. Voice-activity detection in the Live API decides when a turn ends, and it may cut off long pauses.
* **Single provider:** if Gemini is down, the AI features are unavailable. Streaming and accounting keep working.
* **Key exposure:** the Gemini key was shared once in a chat message during setup. It will be revoked and replaced after grading.
* **Interval:** the decision context uses 1m candles only. The live bot trades 1m; the 5m and 15m intervals remain for analysis.
* **All trading is simulated.**
