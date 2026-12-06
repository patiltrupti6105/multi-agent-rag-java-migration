"""Small adapter contract for real Java migration knowledge retrieval."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol, runtime_checkable


@dataclass(frozen=True)
class KnowledgeItem:
    """One retrieved source item. Scores use higher-is-better similarity."""

    id: str
    source: str
    content: str
    score: float | None = None


@runtime_checkable
class Retriever(Protocol):
    """Implement this interface around ChromaDB or another real knowledge base."""

    def retrieve(self, query: str, *, k: int = 5) -> Iterable[KnowledgeItem]:
        """Return up to ``k`` real knowledge items relevant to ``query``."""

