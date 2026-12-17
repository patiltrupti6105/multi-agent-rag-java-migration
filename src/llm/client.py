"""LangChain Gemini client returning the shared EditSet schema.

The public ``ask(prompt)`` function keeps the existing contributor contract.
Use ``ask_with_usage(prompt)`` when a caller also needs token counts.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, cast

from pydantic import BaseModel

from src.schemas import A2EditSet, EditSet
from src.utils.settings import Settings, get_settings
from src.llm.errors import GeminiDailyQuotaExceeded


class LLMClientError(RuntimeError):
    """Raised when Gemini fails to return a valid EditSet after retries."""

    def __init__(
        self,
        message: str,
        *,
        call_count: int = 0,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        tokens_total: int | None = None,
        attempt_usage: tuple[dict[str, int | None], ...] = (),
    ) -> None:
        super().__init__(message)
        self.call_count = call_count
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.tokens_total = tokens_total
        self.attempt_usage = attempt_usage


@dataclass(frozen=True)
class AskResult:
    """Validated edit proposal and usage reported by the provider."""

    editset: BaseModel
    tokens_in: int | None
    tokens_out: int | None
    call_count: int = 1
    tokens_total: int | None = None
    attempt_usage: tuple[dict[str, int | None], ...] = ()

    @property
    def output(self) -> BaseModel:
        """Return the validated structured output for non-edit agent calls."""
        return self.editset


def _create_chat_model(settings: Settings) -> Any:
    """Build the planned LangChain Gemini integration using environment config."""
    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
    except ImportError as exc:
        raise RuntimeError(
            "Gemini integration is not installed. Run 'pip install -r requirements.txt'."
        ) from exc

    # langchain-google-genai reads GOOGLE_API_KEY from the environment. Settings
    # has already loaded the ignored .env file and validated that it is present.
    return ChatGoogleGenerativeAI(model=settings.llm_model, max_retries=0)


def _response_text(raw_response: Any) -> str:
    """Extract loggable response content without serializing SDK internals."""
    content = getattr(raw_response, "content", "")
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


def _token_count(raw_response: Any, key: str) -> int | None:
    """Read a token count from LangChain's usage metadata when available."""
    usage = getattr(raw_response, "usage_metadata", None)
    if isinstance(usage, Mapping):
        value = usage.get(key)
        if isinstance(value, int) and value >= 0:
            return value
    return None


def _attempt_usage(raw_response: Any, attempt: int) -> dict[str, int | None]:
    tokens_in = _token_count(raw_response, "input_tokens")
    tokens_out = _token_count(raw_response, "output_tokens")
    tokens_total = _token_count(raw_response, "total_tokens")
    if tokens_total is None and tokens_in is not None and tokens_out is not None:
        tokens_total = tokens_in + tokens_out
    return {
        "attempt": attempt,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_total,
    }


def _aggregate_usage(
    attempts: list[dict[str, int | None]], field: str
) -> int | None:
    """Return a sum only when every invocation reported that usage field."""
    values = [attempt.get(field) for attempt in attempts]
    if not values or any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def _is_daily_quota_exhaustion(error: Exception) -> bool:
    message = str(error).casefold()
    markers = (
        "generaterequestsperdaypermodelfreetier",
        "generate_content_free_tier_requests",
        "requests per day",
        "daily request quota",
    )
    return any(marker in message for marker in markers)


def _is_transient_service_overload(error: Exception) -> bool:
    """Avoid spending the remaining request budget retrying a 503 overload."""
    message = str(error).casefold()
    return "503" in message and (
        "unavailable" in message or "high demand" in message or "no capacity" in message
    )


class GeminiClient:
    """Small retrying client that validates structured output and logs attempts."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model: Any | None = None,
        max_attempts: int = 5,
        retry_delay_seconds: float = 1.0,
        sleeper: Callable[[float], None] = time.sleep,
        schema: type[BaseModel] = EditSet,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds cannot be negative")
        self.settings = settings or get_settings()
        self.model = model if model is not None else _create_chat_model(self.settings)
        if not isinstance(schema, type) or not issubclass(schema, BaseModel):
            raise TypeError("schema must be a Pydantic BaseModel class")
        self.schema = schema
        self.structured_model = self.model.with_structured_output(schema, include_raw=True)
        self.max_attempts = max_attempts
        self.retry_delay_seconds = retry_delay_seconds
        self.sleeper = sleeper

    def _safe_error(self, error: Exception) -> str:
        """Avoid writing the configured secret if an SDK error echoes it."""
        return str(error).replace(self.settings.google_api_key, "[REDACTED]")

    def _safe_value(self, value: Any) -> Any:
        """Recursively redact the configured API key from loggable values."""
        if isinstance(value, str):
            return value.replace(self.settings.google_api_key, "[REDACTED]")
        if isinstance(value, list):
            return [self._safe_value(item) for item in value]
        if isinstance(value, dict):
            return {key: self._safe_value(item) for key, item in value.items()}
        return value

    def _write_attempt(self, entry: dict[str, object]) -> None:
        """Append one JSONL record containing the prompt and response or error."""
        self.settings.llm_log_dir.mkdir(parents=True, exist_ok=True)
        filename = datetime.now(timezone.utc).strftime("gemini-%Y%m%d.jsonl")
        log_path = self.settings.llm_log_dir / filename
        with log_path.open("a", encoding="utf-8", newline="\n") as log_file:
            log_file.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")

    def ask_with_usage(self, prompt: str) -> AskResult:
        """Ask Gemini for an EditSet, retry failures, and return reported usage."""
        if not prompt.strip():
            raise ValueError("prompt must not be empty")

        last_error: Exception | None = None
        call_count = 0
        attempt_usage: list[dict[str, int | None]] = []
        for attempt in range(1, self.max_attempts + 1):
            response_text = ""
            raw_response: Any | None = None
            try:
                call_count += 1
                result = self.structured_model.invoke(prompt)
                if not isinstance(result, Mapping):
                    raise TypeError("Structured Gemini response was not a mapping")
                raw_response = result.get("raw")
                response_text = _response_text(raw_response) if raw_response is not None else ""
                parsed = result.get("parsed")
                if parsed is None:
                    detail = result.get("parsing_error") or "Gemini returned no parsed EditSet"
                    raise ValueError(str(detail))
                editset = parsed if isinstance(parsed, self.schema) else self.schema.model_validate(parsed)
            except Exception as exc:
                last_error = exc
                usage = _attempt_usage(raw_response, attempt)
                attempt_usage.append(usage)
                self._write_attempt(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "model": self.settings.llm_model,
                        "attempt": attempt,
                        "prompt": self._safe_value(prompt),
                        "response": self._safe_value(response_text),
                        "status": "error",
                        "error": self._safe_error(exc),
                        **{key: value for key, value in usage.items() if key != "attempt"},
                    }
                )
                if _is_daily_quota_exhaustion(exc):
                    raise GeminiDailyQuotaExceeded(
                        self._safe_error(exc),
                        call_count=call_count,
                        tokens_in=_aggregate_usage(attempt_usage, "tokens_in"),
                        tokens_out=_aggregate_usage(attempt_usage, "tokens_out"),
                        tokens_total=_aggregate_usage(attempt_usage, "tokens_total"),
                        attempt_usage=tuple(attempt_usage),
                    ) from None
                if _is_transient_service_overload(exc):
                    # The experiment runner records this run as pending and
                    # resumes it later. Immediate retries were repeatedly
                    # consuming free-tier requests while Gemini returned 503.
                    break
                if attempt < self.max_attempts:
                    self.sleeper(self.retry_delay_seconds * attempt)
                continue

            usage = _attempt_usage(raw_response, attempt)
            attempt_usage.append(usage)
            tokens_in = _aggregate_usage(attempt_usage, "tokens_in")
            tokens_out = _aggregate_usage(attempt_usage, "tokens_out")
            tokens_total = _aggregate_usage(attempt_usage, "tokens_total")
            self._write_attempt(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "model": self.settings.llm_model,
                    "attempt": attempt,
                    "prompt": self._safe_value(prompt),
                    "response": self._safe_value(response_text),
                    "editset": self._safe_value(editset.model_dump(mode="json")),
                    **{key: value for key, value in usage.items() if key != "attempt"},
                    "status": "success",
                }
            )
            return AskResult(
                editset=editset,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                call_count=call_count,
                tokens_total=tokens_total,
                attempt_usage=tuple(attempt_usage),
            )

        message = self._safe_error(last_error) if last_error else "unknown error"
        schema_name = "EditSet" if self.schema in (EditSet, A2EditSet) else self.schema.__name__
        raise LLMClientError(
            f"Gemini did not return a valid {schema_name} after {call_count} attempt(s): {message}",
            call_count=call_count,
            tokens_in=_aggregate_usage(attempt_usage, "tokens_in"),
            tokens_out=_aggregate_usage(attempt_usage, "tokens_out"),
            tokens_total=_aggregate_usage(attempt_usage, "tokens_total"),
            attempt_usage=tuple(attempt_usage),
        ) from None

    def ask(self, prompt: str) -> EditSet:
        """Ask Gemini while preserving the shared ``ask(prompt) -> EditSet`` contract."""
        return cast(EditSet, self.ask_with_usage(prompt).editset)


def ask_with_usage(prompt: str, *, schema: type[BaseModel] = EditSet) -> AskResult:
    """Use the configured Gemini client and return edits plus token counts."""
    return GeminiClient(schema=schema).ask_with_usage(prompt)


def ask(prompt: str) -> EditSet:
    """Contract-compatible convenience wrapper returning only the EditSet."""
    return GeminiClient().ask(prompt)
