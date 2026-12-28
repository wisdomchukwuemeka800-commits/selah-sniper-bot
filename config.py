import os


def require_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing required env var: {name}")
    return val


def env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


SYSTEM_NAME = "Selah Sniper Bot"

TG_API_ID = int(require_env("TG_API_ID"))
TG_API_HASH = require_env("TG_API_HASH")
TG_SESSION_STRING = require_env("TG_SESSION_STRING")
TRENDING_CHAT = require_env("TRENDING_CHAT")

FREEAI_BASE_URL = os.getenv("FREEAI_BASE_URL", "https://www.freeai.com/api/v1").rstrip("/")
FREEAI_API_KEY = os.getenv("FREEAI_API_KEY", "").strip()

ENGINE_B_URL = os.getenv("ENGINE_B_URL", "").rstrip("/")
PORT = int(os.getenv("PORT", "8000"))

# Live-only Engine B thresholds (tune after real runs)
MIN_LIQUIDITY_USD = env_float("MIN_LIQUIDITY_USD", 15000.0)
MIN_VOL_H1_USD = env_float("MIN_VOL_H1_USD", 25000.0)
