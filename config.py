import os
from pathlib import Path


def _load_local_env() -> None:
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv()
    except ImportError:
        pass

    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_local_env()


def require_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Missing required env var: {name}")
    return value.strip()


def _get_float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


TG_API_ID = int(require_env("TG_API_ID"))
TG_API_HASH = require_env("TG_API_HASH")
TG_SESSION_STRING = require_env("TG_SESSION_STRING")
TRENDING_CHAT = require_env("TRENDING_CHAT")
FREEAI_API_KEY = require_env("FREEAI_API_KEY")

ENGINE_B_URL = os.getenv("ENGINE_B_URL", "").strip()
PORT = _get_int_env("PORT", 33385)
SYSTEM_NAME = os.getenv("SYSTEM_NAME", "Selah Sniper Bot").strip() or "Selah Sniper Bot"
FREEAI_BASE_URL = (
    os.getenv("FREEAI_BASE_URL", "https://www.freeai.com/api/v1").strip()
    or "https://www.freeai.com/api/v1"
)

# Engine B DexScreener thresholds (override via env vars if needed)
MIN_LIQUIDITY_USD = _get_float_env("MIN_LIQUIDITY_USD", 5000.0)
MIN_VOL_H1_USD = _get_float_env("MIN_VOL_H1_USD", 0.0)

