"""Optional live Gemini API check; makes one billable provider request."""

from __future__ import annotations

from src.llm.client import ask_with_usage


def main() -> int:
    """Call the configured model and print only its structured summary and usage."""
    result = ask_with_usage(
        "Return an empty EditSet with changes=[] and summary='smoke test'."
    )
    print(f"Validated EditSet: {result.editset.summary}")
    print(f"Input tokens: {result.tokens_in}; output tokens: {result.tokens_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
