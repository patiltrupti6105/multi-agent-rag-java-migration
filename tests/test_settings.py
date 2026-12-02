"""Tests for secure environment-based provider settings."""

import sys
from pathlib import Path
from types import ModuleType

import pytest

from src.llm.client import _create_chat_model
from src.utils import settings as settings_module
from src.utils.settings import Settings, get_settings


def test_settings_load_google_api_key_and_selected_model_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "local-test-key")
    monkeypatch.setenv("LLM_MODEL", "selected-model")
    monkeypatch.setenv("LLM_LOG_DIR", "results/test-logs")

    settings = get_settings()

    assert settings.google_api_key == "local-test-key"
    assert settings.llm_model == "selected-model"
    assert settings.llm_log_dir.name == "test-logs"
    assert "local-test-key" not in repr(settings)


@pytest.mark.parametrize("missing", ["GOOGLE_API_KEY", "LLM_MODEL"])
def test_settings_require_key_and_model(monkeypatch, missing: str) -> None:
    # Keep this test independent of a developer's local .env file: it verifies
    # that the process environment alone is rejected when a required value is
    # absent.
    monkeypatch.setattr(settings_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("GOOGLE_API_KEY", "local-test-key")
    monkeypatch.setenv("LLM_MODEL", "selected-model")
    monkeypatch.delenv(missing, raising=False)

    with pytest.raises(ValueError, match=missing):
        get_settings()


def test_model_factory_uses_configured_model_and_disables_nested_retries(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeChatGoogleGenerativeAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    module = ModuleType("langchain_google_genai")
    module.ChatGoogleGenerativeAI = FakeChatGoogleGenerativeAI
    monkeypatch.setitem(sys.modules, "langchain_google_genai", module)
    settings = Settings(
        google_api_key="hidden-test-key",
        llm_model="configured-test-model",
        llm_log_dir=Path("logs"),
    )

    _create_chat_model(settings)

    assert captured == {"model": "configured-test-model", "max_retries": 0}
