from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = BACKEND_DIR / ".env"


def _parse_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_int(raw: str | None, default: int, minimum: int, maximum: int) -> int:
    if not raw:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _parse_float(raw: str | None, default: float, minimum: float, maximum: float) -> float:
    if not raw:
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


@dataclass(frozen=True)
class Settings:
    gemini_api_keys: list[str] = field(default_factory=list)
    groq_api_keys: list[str] = field(default_factory=list)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"
    whisper_mode: str = "auto"  # "auto" | "groq" | "local"
    local_whisper_model: str = "base.en"
    audio_chunk_seconds: float = 3.0
    screen_quality: int = 75
    supabase_url: str | None = None
    supabase_anon_key: str | None = None
    db_path: Path = BACKEND_DIR / "data" / "ivhacker.db"
    cors_origins: list[str] = field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://tauri.localhost",
            "https://tauri.localhost",
            "tauri://localhost",
        ]
    )


def load_settings(env_path: Path | None = None) -> Settings:
    target_env = env_path or DEFAULT_ENV_PATH
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    raw_db_path = os.getenv("IVHACKER_DB_PATH", "./data/ivhacker.db").strip() or "./data/ivhacker.db"
    db_path = Path(raw_db_path)
    if not db_path.is_absolute():
        db_path = (BACKEND_DIR / db_path).resolve()

    cors_raw = os.getenv(
        "IVHACKER_CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://tauri.localhost,https://tauri.localhost,tauri://localhost",
    )

    raw_whisper_mode = os.getenv("WHISPER_MODE", "auto").strip().lower()
    whisper_mode = raw_whisper_mode if raw_whisper_mode in ("auto", "groq", "local") else "auto"

    return Settings(
        gemini_api_keys=_parse_csv(os.getenv("GEMINI_API_KEYS")),
        groq_api_keys=_parse_csv(os.getenv("GROQ_API_KEYS")),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2").strip() or "llama3.2",
        whisper_mode=whisper_mode,
        local_whisper_model=os.getenv("LOCAL_WHISPER_MODEL", "base.en").strip() or "base.en",
        audio_chunk_seconds=_parse_float(os.getenv("AUDIO_CHUNK_SECONDS"), 3.0, 1.0, 15.0),
        screen_quality=_parse_int(os.getenv("SCREEN_QUALITY"), 75, 10, 100),
        supabase_url=os.getenv("SUPABASE_URL", "").strip() or None,
        supabase_anon_key=os.getenv("SUPABASE_ANON_KEY", "").strip() or None,
        db_path=db_path,
        cors_origins=_parse_csv(cors_raw),
    )
