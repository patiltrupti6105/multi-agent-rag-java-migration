"""Mocked tests for structured Gemini client behavior and secret handling."""

import json
from types import SimpleNamespace

import pytest

from src.llm.client import AskResult, GeminiClient, LLMClientError
from src.schemas import A2EditSet, EditSet
from src.utils.settings import Settings


def _reply(*, schema=EditSet, usage=None) -> dict[str, object]:
    editset = schema(changes=[], summary="Mocked response")
    raw = SimpleNamespace(
        content='{"changes": [], "summary": "Mocked response"}',
        usage_metadata=usage or {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
    )
    return {"raw": raw, "parsed": editset, "parsing_error": None}


class FakeStructuredModel:
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.prompts: list[str] = []
        self.schemas: list[type] = []

    def with_structured_output(self, schema, *, include_raw: bool):
        assert include_raw is True
        self.schemas.append(schema)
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
    assert result.tokens_total == 18
    assert result.attempt_usage == ({"attempt": 1, "tokens_in": 11, "tokens_out": 7, "tokens_total": 18},)
    assert model.schemas == [EditSet]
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
    assert result.call_count == 2
    assert result.tokens_in is None
    assert result.tokens_out is None
    assert result.attempt_usage[0]["tokens_in"] is None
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


def test_client_aggregates_usage_across_failed_parse_and_success(tmp_path) -> None:
    invalid = {
        "raw": SimpleNamespace(
            content="not-json",
            usage_metadata={"input_tokens": 13, "output_tokens": 5, "total_tokens": 18},
        ),
        "parsed": {"changes": "wrong", "summary": "invalid"},
        "parsing_error": None,
    }
    model = FakeStructuredModel([
        invalid,
        _reply(usage={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}),
    ])
    client = GeminiClient(settings=_settings(tmp_path), model=model, sleeper=lambda _: None)

    result = client.ask_with_usage("Retry with usage")

    assert result.call_count == 2
    assert result.tokens_in == 24
    assert result.tokens_out == 12
    assert result.tokens_total == 36
    assert [attempt["tokens_total"] for attempt in result.attempt_usage] == [18, 18]


def test_a2_uses_extended_schema_while_a1_keeps_original_schema(tmp_path) -> None:
    a1_model = FakeStructuredModel([_reply()])
    a2_model = FakeStructuredModel([_reply(schema=A2EditSet)])
    a1_client = GeminiClient(settings=_settings(tmp_path / "a1"), model=a1_model, sleeper=lambda _: None)
    a2_client = GeminiClient(
        settings=_settings(tmp_path / "a2"), model=a2_model, schema=A2EditSet, sleeper=lambda _: None
    )

    assert isinstance(a1_client.ask("A1 proposal"), EditSet)
    assert isinstance(a2_client.ask_with_usage("A2 proposal").editset, A2EditSet)
    assert a1_model.schemas == [EditSet]
    assert a2_model.schemas == [A2EditSet]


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
