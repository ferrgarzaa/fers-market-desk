import os

# Tests never read the student's backend/.env and never call a real AI provider by accident.
os.environ["SKIP_DOTENV"] = "1"
os.environ.setdefault("AI_PROVIDER", "none")
os.environ.pop("GEMINI_API_KEY", None)
