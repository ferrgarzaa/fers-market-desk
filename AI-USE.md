# Tool and model disclosure

| Tool / model | Used for | Notes |
|---|---|---|
| **Claude (Anthropic), model Claude Opus 5.5**, in the Claude app's agent workspace | Generating the backend, frontend, tests, CI workflow and first drafts of the docs; running the tests and the browser checks in its sandbox; pushing to GitHub | The student directed the work. Before any code was written, the agent asked a series of design questions and the student chose every UI decision: the dark purple/pink theme, the instruments (crypto + stocks), the Bloomberg-terminal layout, the 1m/5m/15m selector, the app name "Fer's Market Desk", JetBrains Mono, and the extras (ticker tape, price flash, dashed provisional candle, ET clock and market status). The student also chose to keep every candle revision and to write the report in English |
| Claude (same session), using the Claude desktop app's browser pane on my laptop | Capturing the demo-video screenshots from my running app (live Yahoo data) and assembling them with captions using ffmpeg | I started the app myself; the agent clicked through the demo (outage, replay) and added the captions |
| Playwright + Google Chrome | Browser tests and screenshots | — |
| GitHub Actions | Runs pytest, the frontend build and the Playwright test on every push | — |

## Where the choice of tool or approach changed, and why
* The original plan was to use `yfinance.AsyncWebSocket.listen()` directly. Reading its source showed that it retries internally and hides exceptions by default (`YfConfig.debug.hide_exceptions=True`), so the app could not report UNAVAILABLE or explain why. It was **revised** to use our own `websockets` loop with yfinance's protobuf schema (see EVIDENCE-LOG entry 1).
* Yahoo is blocked inside the agent's sandbox, so live verification was moved to the student's machine (the video). The sandbox failure was kept as evidence of a real unavailable feed.

## Ownership
The student reviewed the generated code, ran it locally against live Yahoo data, and can explain the data path and the duplicate, revision and out-of-order rules (docs/DATA_FLOW.md).

## Part 4.2
| Tool / model | Used for |
|---|---|
| **Claude Opus 5.5** (same agent workspace) | Generated `indicators.py`, `broker.py`, `trader.py` and `backtest.py`, the new Vue panels, 30 new tests and the docs (STRATEGY.md). It also ran the tests and browser checks in its sandbox and pushed to GitHub |

**Choices I made before any code was written** (the agent asked; I chose): SMA **9/21**; **$100,000** starting cash with **10% of cash per trade**; **commission + slippage** (0.10% / 0.05%, fill at the next candle's open); and **everything on one screen** rather than tabs.

**Where the approach changed and why:**
* A hand-calculated expected value in an accounting test was wrong. The test exposed it, and the formula check confirmed the code (EVIDENCE-LOG #7).
* The browser tests were made independent of tab state and of earlier runs (EVIDENCE-LOG #8).
* The trusted reference for the SMA is pandas `rolling().mean()`, which was already installed as a yfinance dependency, so no new library was added.
* The 4.2 demo video was captured by the agent from my running app (live Yahoo data) through the Claude desktop app's browser pane. The agent ran the six backtests and assembled the frames with captions (ffmpeg). I started the app myself.

## Part 4.3
| Tool / model | Used for |
|---|---|
| **Claude Opus 5.5** (same agent workspace) | Researched the current Gemini models, free-tier limits and the Live API message format (web search, Nov 30 2026). Generated `app/ai/*` (provider client, decision checks, service, voice relay), `voice.js`, the AI and Assistant panels, 47 new tests (41 AI + 6 voice) and docs/AI.md. Ran all tests and browser checks, and updated the launcher so that it asks for the key locally |
| **Google Gemini** (inside the app, not used to write code) | Text and vision: a Flash-Lite model picked automatically. Live speech: a Gemini Live model. The exact models used are recorded in the AI panel and `ai_log` |

**Choices:** I asked the agent to decide the provider and how the SMA and the AI work together. It chose Gemini (free tier, one key for all four roles) and "the SMA proposes, the AI confirms, the app checks". I chose English for the chat and the voice.

**Where the approach changed and why:** Flash-Lite instead of 3.8 Flash because of the free-tier quota (EVIDENCE-LOG #11); a personal Google account because Penn State blocks AI Studio (#12); and the voice-relay fallback fix found by a test (#13).

**Keys and privacy:** I typed the Gemini key into the launcher on my laptop, which writes only `backend/.env` (git-ignored). The agent never saw the key, and it is not in the repository, the chat, the logs or the browser.
* The live run (Dec 3) used Gemini inside the app: `gemini-3.5-flash-lite` and `gemini-3.8-live`. The agent drove the browser pane (I had started the app and created the key), recorded the frames and assembled the 4.3 video. I accepted Google's AI Studio terms and the age statement myself; the agent was not allowed to do that for me.
* The final 4.3 video combines the captured frames with my own screen recording (Snipping Tool, with my microphone) of a live voice conversation in Chrome. I chose to keep my whole conversation (market overview, stock-tip question, how the app works). The silences were cut and it plays at 1.7× speed, labelled on screen, to fit the 1-minute limit; the unedited recording is linked as extra evidence. The agent started the recording and cut and assembled the clip with ffmpeg.
