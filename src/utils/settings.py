"""Load non-hardcoded project settings for provider integrations."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Runtime settings; the API key is excluded from repr output."""

    google_api_key: str = field(repr=False)
    llm_model: str
    llm_log_dir: Path


def get_settings() -> Settings:
    """Load ``.env`` and require the API key and model selected by the team."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not api_key:
        raise ValueError("GOOGLE_API_KEY is not set; configure it in .env or the shell.")
    if not model:
        raise ValueError("LLM_MODEL is not set; choose a model in .env or the shell.")
    log_dir_value = os.getenv("LLM_LOG_DIR", "results/llm_logs").strip() or "results/llm_logs"
    log_dir = Path(log_dir_value)
    if not log_dir.is_absolute():
        log_dir = PROJECT_ROOT / log_dir
    return Settings(google_api_key=api_key, llm_model=model, llm_log_dir=log_dir)
