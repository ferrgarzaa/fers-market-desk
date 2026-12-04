# Evidence log (curated, redacted)

Each entry links an intention, the instruction that produced it, the resulting change, an observation, the decision taken and any remaining uncertainty. No credentials or personal data appear here (none are needed by the project).

---

### 1. Revised approach — owning the Yahoo WebSocket loop
* **Intended change:** make the feed state (connected, live, unavailable) visible, as the assignment requires.
* **Instruction (excerpt):** "Make the data source, age, and feed status visible … including an unavailable-feed condition."
* **Observation:** reading `yfinance/live.py` (v1.8.0) showed that `AsyncWebSocket.listen()` catches exceptions, sleeps 3 s and reconnects internally, and that `YfConfig.debug.hide_exceptions` defaults to `True`. The application would never learn that the feed was down.
* **Decision / change:** `backend/app/feed.py::YahooFeed.run` connects with `websockets`, sends the same subscribe and 15-second heartbeat, and decodes with yfinance's `PricingData` protobuf:
  ```python
  except Exception as e:
      self.reconnect_attempts += 1
      await self.set_state("unavailable",
          f"{type(e).__name__}: {e} – retry #{self.reconnect_attempts} in {backoff:.0f}s")
      await asyncio.sleep(backoff)
      backoff = min(backoff * 2, self.backoff_max)
  ```
* **Test:** `test_unreachable_source_reports_unavailable_and_retries`. Screenshot of a real failure: `docs/evidence/real-unavailable-feed.png`. The sandbox proxy rejected Yahoo with HTTP 403; the UI showed `UNAVAILABLE`, the error text and `retry #5 in 8s`.
* **Uncertainty:** Yahoo's streamer is unofficial and may change its format without notice.

### 2. Failure — request body parsed as a query parameter (HTTP 422)
* **Intended change:** a `POST /api/feed/outage {"enabled": true}` endpoint for demonstrating the outage.
* **Observation:** `test_ws_snapshot_live_candles_and_outage` failed with `KeyError: 'state'`, because the response was a 422 validation error rather than the feed snapshot.
* **Cause:** the Pydantic model `OutageBody` was defined *inside* `create_app()`. With `from __future__ import annotations`, FastAPI could not resolve the string annotation, so it treated `body` as a query parameter.
* **Decision / change:** moved `OutageBody` to module level in `backend/app/main.py`. The test passed (22/22).
* **Lesson:** postponed annotations and locally defined models do not mix in FastAPI.

### 3. Revised approach — backfill blocked the live stream
* **Observation:** the first version awaited 15 history calls (5 symbols × 3 intervals) *before* starting the feed. When Yahoo was slow or unreachable, the dashboard waited 20 s or more before streaming.
* **Decision:** the feed starts first and the backfill runs as a parallel task (`Hub.backfill_then_refresh`), which re-sends snapshots when it finishes. Conflicts are resolved by a rule: a live-built candle wins (`history_conflicts_kept_live`, tested by `test_history_never_overwrites_live_built_candle`).

### 4. Design decision — the close belongs to the newest source time
* **Question:** what should happen to a candle when a tick arrives with an older source time?
* **Decision:** an out-of-order tick may widen the high or low, and becomes the open if it is earlier than the first tick, but it never replaces the close and adds no volume.
* **Test:** `test_out_of_order_tick_widens_range_but_never_replaces_close`. The low becomes 90, the close stays 102, the volume stays 10, and the revision reason is `out_of_order`.

### 5. Verification — browser test of the whole UI path
* **Command:** `npx playwright test` (backend in fake mode plus Vite).
* **Observation:** the test passed in 2.0 s and produced the screenshots `docs/evidence/e2e-live.png`, `e2e-outage.png` and `e2e-replay.png`.
* **Uncertainty:** the browser test uses the fake feed. The live Yahoo path is shown in the demo video.

### 6. Live observation — real disconnect and automatic recovery (student's laptop)
* **Question:** does the live path behave as designed outside the test sandbox?
* **Observation (SQLite `feed_events` on my machine, Nov 12 2026, ET):** LIVE from 14:38:13; simulated outage 14:40:37 → LIVE 14:40:38; **real Yahoo disconnect** 14:58:29 `ConnectionClosedError: no close frame received or sent – retry #1 in 2s` → connecting → connected → LIVE at 14:58:36. 4,236 `yahoo_ws` ticks stored by 15:16.
* **Decision:** no change needed. This confirms design decision #1 (owning the socket loop): the failure was visible, logged with its cause, and recovered without user action.
* **Uncertainty:** two history requests for BTC-USD timed out (20 s), so those intervals started without backfilled bars; the stream itself was unaffected.

---
## Part 4.2

### 7. Failure — a hand-computed expected value was wrong, the code was right
* **Intended change:** check the simulated accounting against a known example that includes fees and slippage.
* **Instruction (excerpt):** "Check simulated accounting against known examples."
* **Observation:** `test_round_trip_with_fee_and_slippage_hand_example` failed: `assert 967.0494423118125 == 967.0727 ± 0.001`.
* **Evidence used:** the same test also asserts the result against the formula written out independently (`proceeds = 109.945 × qty × 0.999`, `qty = 10,000 / (100.05 × 1.001)`), and that assertion **passed**. Recomputing by hand: qty = 99.85017, px × qty = 10,978.03, × 0.999 = 10,967.05, − 10,000 basis = **967.05**. The estimate 967.07 had been rounded too early.
* **Decision:** keep the code and correct the constant to 967.0494. Expected numbers in tests are now computed step by step and written down (docs/STRATEGY.md §2), never estimated.
* **Relevant generated code** (`backend/app/broker.py`):
  ```python
  px = bar_open * (1 - c.slippage)
  qty = pos["qty"]
  fee = px * qty * c.fee_rate
  realized = px * qty - fee - pos["avg_cost"] * qty
  ```

### 8. Revised approach — browser tests failed in a cascade
* **Observation:** after the observations table moved into a tabbed panel, the 4.1 browser test failed at `getByTestId('event')`, because the *Observations* tab was still open and the event log was hidden. The new 4.2 test then failed with `FEED UNAVAILABLE`. The first test had stopped halfway with the simulated outage still on, and both tests share one backend.
* **Decision:** add `tab-events` and `tab-obs` test ids and switch tabs explicitly. Also, a screenshot showed a backtest period of "Nov 12 → Nov 17" in a fake-feed run, which proved the test database was being **reused across runs**. `playwright.config.js` now creates a fresh database for each run (`os.tmpdir()/fers-e2e-<timestamp>.db`).
* **Result:** 2/2 browser tests pass, and the results no longer depend on earlier runs.

### 9. Design decision — signal at the close, fill at the next open
* **Question:** at what price should a crossover trade?
* **Decision:** the close that produces the signal is already in the past when the signal is known, so filling at that close is a hidden look-ahead. Orders are filled at the **open of the next candle** ± slippage.
* **Tests:** `test_hand_example_trades_at_next_open` (BUY signal at the bar-6 close of 12 → filled at the bar-7 open of 12; SELL → bar-10 open of 9; −$2,500), plus the truncation and future-perturbation look-ahead tests.

### 10. Verification — the live bot and the backtest make identical trades
* **Question:** could the live (incremental, event-driven) path and the backtest disagree?
* **Test:** `test_live_bot_makes_exactly_the_backtest_trades` feeds 500 candles to `LiveTrader`, each as an "open" event and then a "complete" event, and compares the fills with `run_backtest` on the same candles. They match on bar, side, price and quantity (to 1e-8).
* **Live observation (fake feed, local run):** TSLA crossed up on the 17:16 UTC 1m candle. The order stayed *pending* and was filled at the **17:17 open**: 330.5389 × 1.0005 = 330.7042, fee $9.99, cash exactly $90,000.00. The account then showed equity − 100,000 = realized + unrealized = −0.6638. The same run recorded an AAPL SELL as *skipped — no position to sell*.
* **Uncertainty:** that run used the fake feed. The Yahoo run is shown in the video and in the report.

---
## Part 4.3

### 11. Revised approach — model choice forced by the free-tier quota
* **Question:** which Gemini model should serve the decisions, the chat and vision?
* **Evidence:** a web search on Nov 30 2026 showed that the free tier allows Gemini 3.8 Flash only **20 requests per day**, against about 500 for Flash-Lite. Model names also differ across Google's pages (3.6, 3.7, 3.8, …).
* **Decision:** no single hard-coded model. At startup the backend calls `GET /v1beta/models` and picks from a preference list that puts Flash-Lite first. `GEMINI_TEXT_MODEL` and `GEMINI_LIVE_MODEL` override the choice, and the chosen models are shown in the AI panel and logged as `ai_setup`. A daily budget guard (`AI_MAX_CALLS_PER_DAY=400`) and pre-checks that resolve stale data or position rules without calling the model protect the quota.
* **Relevant code** (`backend/app/ai/providers.py`):
  ```python
  if not self.text_model:
      self.text_model = next((m for m in self.text_pref if m in names), None) or next(
          (n for n in names if "generateContent" in methods.get(n, []) and "flash" in n), None)
  ```
* **Tests:** `test_gemini_setup_picks_models_and_sends_key_in_header_only`, `test_budget_guard`, `test_stale_feed_skips_the_ai_call`.

### 12. Failure — the university account cannot use AI Studio
* **Observation:** signing in to AI Studio with my Penn State Google account showed *"you do not have access to AI Studio … your account is managed by an organization that has this service turned off"*.
* **Decision:** I created the key with a personal Google account. The README now says to use a personal account when a school account is blocked. The key is typed into the launcher on my laptop, which writes only `backend/.env` (git-ignored). It was never pasted into the chat, committed or sent to the browser.

### 13. Failure caught by a test — the voice relay ignored the provider's model list
* **Intended behaviour:** when Gemini Live rejects the session setup for one model, try the next live model.
* **Observation:** `test_setup_rejected_tries_next_model_then_reports` failed with `'models/gemini-3.8-live' != 'models/live-b'`. The relay was building its fallback list from the global `config.LIVE_MODEL_PREFERENCE` instead of the provider's own preference list, so a provider configured with other models would retry the wrong ones.
* **Decision / fix** (`backend/app/ai/live.py`):
  ```python
  prefs = getattr(prov, "live_pref", None) or config.LIVE_MODEL_PREFERENCE
  candidates = [prov.live_model] + [m for m in prefs if m != prov.live_model and ...]
  ```
  Result: 99/99 tests pass.

### 14. Design decision — the AI may confirm or hold, never invert
* **Question:** how should the SMA crossover and the model work together?
* **Decision:** the crossover (tested and backtested) is the only source of trade ideas. The model acts as a checked filter. A SELL answer to a BUY proposal is **rejected** (`no_inversion`), and every failure path ends in HOLD. The order fills at the open of the next candle **after the model answered**, never at a price from before the decision.
* **Tests:** `test_invalid_answers_are_rejected_and_never_trade[…no_inversion]`, `test_accepted_decision_creates_order_that_fills_after_the_decision`, `test_unavailable_ai_fails_safe_to_hold[timeout|rate_limited|unavailable|auth]`.

### 15. Design decision — relay live audio through the backend
* **Question:** should the browser connect to Gemini Live directly, or through our backend?
* **Decision:** through the backend (`/ws/voice`). The key stays server-side, the model is grounded with a `get_workstation_state` tool that the backend answers with fresh data, and failures (no key, unreachable, setup rejected, dropped session, microphone denied) become clear UI messages and rows in `ai_log`.
* **Tests:** `test_voice.py` (6 tests with a fake upstream), plus the Playwright test with Chrome's fake microphone.
* **Uncertainty:** the fake upstream follows the documented message format. The real Gemini Live behaviour is shown in the live run and the video.

### 16. Live observations with Gemini (Dec 3 2026, my laptop, Yahoo live feed) and a prompt revision
* **Setup:** the key was created after Google's age verification (#12). The logged models were `gemini-3.5-flash-lite` (text and vision) and `gemini-3.8-live` (voice); 67 models were visible to the key.
* **Decisions recorded in `ai_decisions` (ET):**

| # | Time | Symbol | Trigger | Proposed | AI | Status → action |
|---|---|---|---|---|---|---|
| 1–4 | 20:17–20:21 | ETH/BTC | SMA cross | SELL | – | **ai_error (no_key)** → HOLD (the run before the key existed) |
| 5–6 | 20:25, 20:34 | AAPL, NVDA | SMA cross | SELL | – | **skipped** before any call: no position to sell |
| 7 | 20:38:04 | AAPL | SMA cross | BUY | HOLD 0.90 | **held**: "volume of 0.0 … SMA separation 0.00156% … unreliable" (after hours) |
| 8 | 20:38:54 | BTC | manual | SELL | – | **ai_error (timeout > 20 s)** → HOLD |
| 9 | 20:39:18 | ETH | manual | SELL | HOLD 1.00 | **held**: "the simulation is long-only, meaning a SELL action cannot be executed" ← model error |
| 10 | 20:41:41 | ETH | manual (dry run) | SELL | SELL 0.85 | **accepted** after the prompt fix |
| 11 | 20:42:47 | ETH | manual (act) | SELL | SELL 0.85 | **accepted** → order #5 → **filled 20:43 open** @ 1603.40, realized −$935.96 |
| 12 | 20:46:08 | ETH | SMA cross | BUY | – | **ai_error: HTTP 503 "model is currently experiencing high demand"** → HOLD |
| 13 | 20:47:02 | BTC | SMA cross | BUY | – | **skipped**: already long |

* **Revised approach (decision #9 → #10):** the model refused a valid SELL because it read "long-only" as "cannot sell". The context did not say that a SELL **closes** the existing position. Fix in commit `213b9f5`: `execution_rules` now says *"SELL CLOSES the existing long position (it is NOT a short sale)"*, the context has a new field `what_the_proposal_does`, and the system prompt has a new rule. In the same situation a minute later, the model answered *SELL 0.85 — "Executing the SELL closes the existing long position of 5.03 units"*.
  ```python
  "what_the_proposal_does": ("open a new long position" if proposed == "BUY" else
                             "close (sell) the existing long position" if proposed == "SELL" else "nothing"),
  ```
* **Chat:** at 20:43:31 it timed out (HTTP 504 shown in the UI). On retry it answered in 3.9 s with the account's numbers (equity, cash, the realized −$935.96, data age).
* **Vision:** a 5.4 s answer that read the drop, the volume spike near 20:15 and SMA9 below SMA21, cross-checked them against the numeric SMAs, and said that decimals cannot be read from pixels.
* **Voice (revised approach):** the browser pane blocks the microphone, and the app kept the session open (as designed). The first recorded question was cut after "How": the chunks were paced with `setTimeout`, the background pane throttled them, and Gemini Live's voice-activity detection ended the turn. Fix in commit `b65e027`: the clip is now sent back-to-back, followed by `audioStreamEnd`. On the second try `gemini-3.8-live` **called `get_workstation_state`** and answered by voice: *"Your overall account return is currently negative 2.69%, with total equity at 97,307 dollars and 35 cents… BTC at approximately 52,613 dollars."*
* **Remaining uncertainty:** the input transcription showed only the first word ("How"), although the answer matched the full question. Real-microphone speech was not tested in this run, because the pane blocks microphones. The path is the same one the Playwright test exercises with Chrome's fake microphone.
* **Real microphone (20:56 ET):** in Chrome (where microphones are allowed) I talked to the voice assistant: *"Can you give me an overview of the market, please?"* → a `get_workstation_state` tool call → a spoken answer about the downturn, with the BTC and ETH prices; *"…what is a currently strong stock you would recommend?"* → it declined to give financial advice (simulated workstation); *"Can you explain how this app works?"* → it described the SMA crossover and AI confirmation. Recorded with sound (Snipping Tool); the market answer is the voice clip in the 4.3 video.
