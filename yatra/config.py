"""Settings, read once from the environment (and yatra/.env if present)."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent
load_dotenv(APP_DIR / ".env")
# During the move from the old version, a key kept in backend/.env still works.
# Values already set (by yatra/.env or the environment) are never overridden.
load_dotenv(APP_DIR.parent / "backend" / ".env")


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class Settings:
    groq_api_key: str | None
    llm_model: str
    llm_timeout_seconds: float
    database_path: str
    legacy_database_path: str | None
    http_timeout_seconds: float
    user_agent: str
    secret_key: str
    debug: bool

    @property
    def llm_enabled(self) -> bool:
        return bool(self.groq_api_key)

    @classmethod
    def from_env(cls) -> "Settings":
        legacy = os.environ.get("LEGACY_DATABASE_PATH", str(APP_DIR.parent / "backend" / "data" / "yatra.db"))
        return cls(
            groq_api_key=None if _flag("DISABLE_LLM") else (os.environ.get("GROQ_API_KEY") or None),
            llm_model=os.environ.get("GROQ_MODEL") or os.environ.get("LLM_MODEL") or "openai/gpt-oss-120b",
            llm_timeout_seconds=float(os.environ.get("LLM_TIMEOUT_SECONDS", "25")),
            database_path=os.environ.get("DATABASE_PATH") or str(APP_DIR / "instance" / "yatra.db"),
            legacy_database_path=legacy or None,
            http_timeout_seconds=float(os.environ.get("HTTP_TIMEOUT_SECONDS", "10")),
            user_agent=os.environ.get(
                "HTTP_USER_AGENT",
                # Wikipedia and OpenStreetMap refuse (HTTP 403) clients without a contact URL here.
                "YatraTravelPlanner/2.0 (student project; https://github.com/) python-httpx",
            ),
            # A random key per start is fine: Yatra keeps no login sessions.
            secret_key=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
            debug=_flag("FLASK_DEBUG"),
        )


settings = Settings.from_env()
