"""Provider errors that require the experiment runner to pause safely."""

from __future__ import annotations


class GeminiDailyQuotaExceeded(RuntimeError):
    """A Gemini per-day quota was exhausted; the experiment can resume later."""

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
