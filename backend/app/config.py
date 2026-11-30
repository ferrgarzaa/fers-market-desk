"""Runtime configuration. Everything is read from environment variables so
that tests and the live demo can run the same code with different settings.
No credentials are needed: Yahoo Finance streaming is unauthenticated."""
import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path):
    """Minimal .env reader (KEY=VALUE lines). Real environment variables win.
    backend/.env is git-ignored: the Gemini API key lives only on the student's machine."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


if os.getenv("SKIP_DOTENV") != "1":
    _load_dotenv(BACKEND_DIR / ".env")

# Instruments shown in the watchlist. Crypto trades 24/7, so the live stream
# can be demonstrated even when the US stock market is closed.
SYMBOLS = [s.strip() for s in os.getenv(
    "SYMBOLS", "BTC-USD,ETH-USD,AAPL,TSLA,NVDA").split(",") if s.strip()]

# Candle intervals the aggregator maintains, in seconds.
INTERVALS = {"1m": 60, "5m": 300, "15m": 900}

DB_PATH = Path(os.getenv("DB_PATH", str(BACKEND_DIR / "data" / "market.db")))

# "yahoo" = live Yahoo Finance WebSocket (the graded live path)
# "fake"  = deterministic synthetic ticks, ONLY for automated tests / offline UI work.
FEED_MODE = os.getenv("FEED_MODE", "yahoo").lower()

YAHOO_WS_URL = os.getenv("YAHOO_WS_URL", "wss://streamer.finance.yahoo.com/?version=2")

# Seconds without any message before a connected feed is reported as STALE.
STALE_AFTER_S = float(os.getenv("STALE_AFTER_S", "30"))
# Seconds after an interval ends before the candle is finalized by the clock.
FINALIZE_GRACE_S = float(os.getenv("FINALIZE_GRACE_S", "3"))
# Seconds to wait between reconnect attempts (doubles up to the max).
RECONNECT_MIN_S = float(os.getenv("RECONNECT_MIN_S", "2"))
RECONNECT_MAX_S = float(os.getenv("RECONNECT_MAX_S", "30"))
# Whether to load recent historical bars on startup (yahoo mode).
BACKFILL = os.getenv("BACKFILL", "1") == "1"

# ---- Part 4.2: strategy and simulated account -------------------------------------------
SMA_FAST = int(os.getenv("SMA_FAST", "9"))
SMA_SLOW = int(os.getenv("SMA_SLOW", "21"))
# The live bot trades this interval, on COMPLETED candles only.
STRATEGY_INTERVAL = os.getenv("STRATEGY_INTERVAL", "1m")
STARTING_CASH = float(os.getenv("STARTING_CASH", "100000"))
FEE_RATE = float(os.getenv("FEE_RATE", "0.001"))      # 0.10 % commission per fill
SLIPPAGE = float(os.getenv("SLIPPAGE", "0.0005"))     # 0.05 % against us on every fill
ALLOC = float(os.getenv("ALLOC", "0.10"))             # 10 % of cash per BUY

# ---- Part 4.3: AI services (Google Gemini) -------------------------------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# auto = gemini when a key is present, otherwise "none" (AI unavailable, bot holds)
# mock = deterministic fake answers for tests/offline, labelled MOCK everywhere
AI_PROVIDER = os.getenv("AI_PROVIDER", "auto").lower()
GEMINI_BASE_URL = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
GEMINI_LIVE_URL = os.getenv(
    "GEMINI_LIVE_URL",
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
# Empty = pick automatically from the models the key can use (free tier friendly first).
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "")
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "")
TEXT_MODEL_PREFERENCE = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash",
                         "gemini-3.8-flash", "gemini-2.5-flash-lite", "gemini-2.5-flash"]
LIVE_MODEL_PREFERENCE = ["gemini-3.8-live", "gemini-3.1-flash-live-preview",
                         "gemini-2.5-flash-native-audio-preview-12-2025", "gemini-live-2.5-flash-native-audio"]
VOICE_NAME = os.getenv("VOICE_NAME", "Kore")

AI_GATE = os.getenv("AI_GATE", "1") == "1"                 # bot asks the AI before acting on a cross
AI_MIN_CONFIDENCE = float(os.getenv("AI_MIN_CONFIDENCE", "0.6"))
AI_TIMEOUT_S = float(os.getenv("AI_TIMEOUT_S", "20"))
AI_MAX_DATA_AGE_S = float(os.getenv("AI_MAX_DATA_AGE_S", "120"))
AI_FALLBACK = os.getenv("AI_FALLBACK", "hold").lower()     # hold | sma  (what to do if the AI is unavailable)
AI_MAX_CALLS_PER_DAY = int(os.getenv("AI_MAX_CALLS_PER_DAY", "400"))  # free tier guard (Flash-Lite ~500 RPD)
MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_BYTES", str(3 * 1024 * 1024)))
