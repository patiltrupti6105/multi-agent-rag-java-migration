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


def test_env_example_model_setting_uses_one_key_value_assignment() -> None:
    env_example = Path(__file__).resolve().parents[1] / ".env.example"
    assignments = [
        line.strip()
        for line in env_example.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    model_assignments = [line for line in assignments if line.split("=", 1)[0] == "LLM_MODEL"]

    assert len(model_assignments) == 1
    key, value = model_assignments[0].split("=", 1)
    assert key == "LLM_MODEL"
    assert value.strip()
    assert not value.lstrip().startswith("LLM_MODEL=")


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
