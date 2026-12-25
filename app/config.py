"""All settings, read once from environment variables."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))

JWT_SECRET = os.getenv("JWT_SECRET", "")
if len(JWT_SECRET) < 32:
    raise RuntimeError("Set JWT_SECRET (32+ characters) in .env. See .env.example.")

DATABASE_URL = os.getenv("DATABASE_URL") or "sqlite:///./twiggy.db"
# Neon gives postgresql://... ; SQLAlchemy needs to be told to use the psycopg v3 driver.
for prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(prefix):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len(prefix):]

PORT = int(os.getenv("PORT", "8000"))
# Genie reaches the MCP server the same way any other client does: over HTTP.
MCP_URL = os.getenv("MCP_URL", f"http://127.0.0.1:{PORT}/mcp")

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "")
LLM_PRICE_IN = float(os.getenv("LLM_PRICE_IN", "0"))
LLM_PRICE_OUT = float(os.getenv("LLM_PRICE_OUT", "0"))

HIGH_VALUE_LIMIT = 2000          # rupees; above this we ask a second time
CONFIRMATION_TTL = int(os.getenv("CONFIRMATION_TTL", "600"))   # seconds
TRAVEL_MIN_PER_KM = 3.0          # about 20 km/h in city traffic
# Seconds an order stays in each state before the simulator moves it on.
SIM_STEPS = {"PLACED": 15, "ACCEPTED": 20, "PREPARING": 45, "OUT_FOR_DELIVERY": 60}
SIM_SPEED = float(os.getenv("SIM_SPEED", "1"))   # 2 = twice as fast
