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
from typing import Any, Callable, Mapping

from src.schemas import EditSet
from src.utils.settings import Settings, get_settings


class LLMClientError(RuntimeError):
    """Raised when Gemini fails to return a valid EditSet after retries."""


@dataclass(frozen=True)
class AskResult:
    """Validated edit proposal and usage reported by the provider."""

    editset: EditSet
    tokens_in: int | None
    tokens_out: int | None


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
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds cannot be negative")
        self.settings = settings or get_settings()
        self.model = model if model is not None else _create_chat_model(self.settings)
        self.structured_model = self.model.with_structured_output(EditSet, include_raw=True)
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
        for attempt in range(1, self.max_attempts + 1):
            response_text = ""
            raw_response: Any | None = None
            try:
                result = self.structured_model.invoke(prompt)
                if not isinstance(result, Mapping):
                    raise TypeError("Structured Gemini response was not a mapping")
                raw_response = result.get("raw")
                response_text = _response_text(raw_response) if raw_response is not None else ""
                parsed = result.get("parsed")
                if parsed is None:
                    detail = result.get("parsing_error") or "Gemini returned no parsed EditSet"
                    raise ValueError(str(detail))
                editset = parsed if isinstance(parsed, EditSet) else EditSet.model_validate(parsed)
            except Exception as exc:
                last_error = exc
                self._write_attempt(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "model": self.settings.llm_model,
                        "attempt": attempt,
                        "prompt": self._safe_value(prompt),
                        "response": self._safe_value(response_text),
                        "status": "error",
                        "error": self._safe_error(exc),
                    }
                )
                if attempt < self.max_attempts:
                    self.sleeper(self.retry_delay_seconds * attempt)
                continue

            tokens_in = _token_count(raw_response, "input_tokens")
            tokens_out = _token_count(raw_response, "output_tokens")
            self._write_attempt(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "model": self.settings.llm_model,
                    "attempt": attempt,
                    "prompt": self._safe_value(prompt),
                    "response": self._safe_value(response_text),
                    "editset": self._safe_value(editset.model_dump(mode="json")),
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "status": "success",
                }
            )
            return AskResult(editset=editset, tokens_in=tokens_in, tokens_out=tokens_out)

        message = self._safe_error(last_error) if last_error else "unknown error"
        raise LLMClientError(
            f"Gemini did not return a valid EditSet after {self.max_attempts} attempts: {message}"
        ) from None

    def ask(self, prompt: str) -> EditSet:
        """Ask Gemini while preserving the shared ``ask(prompt) -> EditSet`` contract."""
        return self.ask_with_usage(prompt).editset


def ask_with_usage(prompt: str) -> AskResult:
    """Use the configured Gemini client and return edits plus token counts."""
    return GeminiClient().ask_with_usage(prompt)


def ask(prompt: str) -> EditSet:
    """Contract-compatible convenience wrapper returning only the EditSet."""
    return GeminiClient().ask(prompt)
