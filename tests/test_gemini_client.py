"""Mocked tests for structured Gemini client behavior and secret handling."""

import json
from types import SimpleNamespace

import pytest

from src.llm.client import AskResult, GeminiClient, LLMClientError
from src.schemas import EditSet
from src.utils.settings import Settings


def _reply() -> dict[str, object]:
    editset = EditSet(changes=[], summary="Mocked response")
    raw = SimpleNamespace(
        content='{"changes": [], "summary": "Mocked response"}',
        usage_metadata={"input_tokens": 11, "output_tokens": 7},
    )
    return {"raw": raw, "parsed": editset, "parsing_error": None}


class FakeStructuredModel:
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.prompts: list[str] = []

    def with_structured_output(self, schema, *, include_raw: bool):
        assert schema is EditSet
        assert include_raw is True
        return self

    def invoke(self, prompt: str):
        self.prompts.append(prompt)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _settings(tmp_path, key: str = "test-secret") -> Settings:
    return Settings(google_api_key=key, llm_model="team-selected-model", llm_log_dir=tmp_path)


def test_client_returns_validated_editset_and_usage_and_logs_prompt(tmp_path) -> None:
    model = FakeStructuredModel([_reply()])
    client = GeminiClient(settings=_settings(tmp_path), model=model, sleeper=lambda _: None)

    result = client.ask_with_usage("Please propose a change")

    assert isinstance(result, AskResult)
    assert result.editset.summary == "Mocked response"
    assert result.tokens_in == 11
    assert result.tokens_out == 7
    log_file = next(tmp_path.glob("gemini-*.jsonl"))
    record = json.loads(log_file.read_text(encoding="utf-8"))
    assert record["prompt"] == "Please propose a change"
    assert record["response"] == '{"changes": [], "summary": "Mocked response"}'
    assert record["model"] == "team-selected-model"
    assert record["status"] == "success"
    assert "test-secret" not in log_file.read_text(encoding="utf-8")


def test_client_retries_transient_error_and_logs_each_attempt(tmp_path) -> None:
    waits: list[float] = []
    model = FakeStructuredModel([RuntimeError("temporary failure"), _reply()])
    client = GeminiClient(
        settings=_settings(tmp_path),
        model=model,
        max_attempts=3,
        retry_delay_seconds=0.5,
        sleeper=waits.append,
    )

    result = client.ask_with_usage("Retry this request")

    assert result.editset.summary == "Mocked response"
    assert model.prompts == ["Retry this request", "Retry this request"]
    assert waits == [0.5]
    records = [
        json.loads(line)
        for line in next(tmp_path.glob("gemini-*.jsonl")).read_text(encoding="utf-8").splitlines()
    ]
    assert [record["status"] for record in records] == ["error", "success"]


def test_client_retries_schema_parse_failures(tmp_path) -> None:
    invalid = {
        "raw": SimpleNamespace(content="not-json", usage_metadata={}),
        "parsed": {"changes": "wrong", "summary": "invalid"},
        "parsing_error": None,
    }
    model = FakeStructuredModel([invalid, _reply()])
    client = GeminiClient(settings=_settings(tmp_path), model=model, sleeper=lambda _: None)

    assert client.ask_with_usage("Validate the schema").editset.summary == "Mocked response"


def test_client_fails_after_configured_attempts(tmp_path) -> None:
    model = FakeStructuredModel([RuntimeError("offline"), RuntimeError("still offline")])
    client = GeminiClient(
        settings=_settings(tmp_path), model=model, max_attempts=2, sleeper=lambda _: None
    )

    with pytest.raises(LLMClientError, match="after 2 attempts"):
        client.ask_with_usage("Will fail")


def test_contract_compatible_ask_returns_editset(tmp_path) -> None:
    model = FakeStructuredModel([_reply()])
    client = GeminiClient(settings=_settings(tmp_path), model=model, sleeper=lambda _: None)

    assert isinstance(client.ask("Return an edit set"), EditSet)


def test_empty_prompt_is_rejected_without_provider_call(tmp_path) -> None:
    model = FakeStructuredModel([])
    client = GeminiClient(settings=_settings(tmp_path), model=model)

    with pytest.raises(ValueError, match="prompt must not be empty"):
        client.ask_with_usage("  ")
    assert model.prompts == []


def test_configured_key_is_redacted_from_prompt_and_response_logs(tmp_path) -> None:
    reply = _reply()
    reply["raw"] = SimpleNamespace(
        content="response echoed test-secret",
        usage_metadata={"input_tokens": 1, "output_tokens": 1},
    )
    model = FakeStructuredModel([reply])
    client = GeminiClient(settings=_settings(tmp_path), model=model, sleeper=lambda _: None)

    client.ask_with_usage("prompt contains test-secret")

    log_text = next(tmp_path.glob("gemini-*.jsonl")).read_text(encoding="utf-8")
    assert "[REDACTED]" in log_text
    assert "test-secret" not in log_text
