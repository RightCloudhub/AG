"""Bounded evidence text and request-local aliases for reasoning prompts."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from agentic_graphrag.core.evidence import Candidate

SOURCE_TEXT_CHARS = 300
SOURCE_SPAN_LIMIT = 3


def evidence_text(candidate: Candidate, *, content_chars: int) -> str:
    """Keep graph labels and attributed source qualifiers without mutating the hit."""
    content = candidate.content[: max(0, content_chars)]
    spans: list[str] = []
    seen: set[str] = set()
    for citation in candidate.citations:
        if not (citation.doc_id or citation.chunk_id) or not citation.span:
            continue
        span = " ".join(citation.span[:SOURCE_TEXT_CHARS].split())
        if not span or span in seen or span in content:
            continue
        seen.add(span)
        spans.append(f"\nSource: {span}")
        if len(spans) >= SOURCE_SPAN_LIMIT:
            break
    return content + "".join(spans)[:SOURCE_TEXT_CHARS]


@dataclass(frozen=True)
class EvidencePrompt:
    """A prompt catalog whose short labels cannot shadow original candidate IDs."""

    candidates: tuple[Candidate, ...]
    aliases: tuple[str, ...]

    @classmethod
    def from_candidates(
        cls, candidates: Iterable[Candidate], *, limit: int | None = None
    ) -> EvidencePrompt:
        rows = tuple(candidates)
        known = {candidate.id for candidate in rows}
        if limit is not None:
            rows = rows[: max(0, limit)]
        prefix = "E"
        while any(f"{prefix}{index}" in known for index in range(1, len(rows) + 1)):
            prefix = f"_{prefix}"
        return cls(rows, tuple(f"{prefix}{index}" for index in range(1, len(rows) + 1)))

    def render(self, *, content_chars: int, identifiers: Iterable[str] | None = None) -> str:
        selected = set(identifiers) if identifiers is not None else None
        return (
            "\n".join(
                f"[{alias}] {evidence_text(candidate, content_chars=content_chars)}"
                for alias, candidate in zip(self.aliases, self.candidates, strict=True)
                if selected is None or candidate.id in selected
            )
            or "(no evidence)"
        )

    def resolve_ids(self, identifiers: Iterable[str]) -> list[str]:
        """Restore known aliases; leave unknown IDs for the existing citation gate."""
        mapping = {
            alias: candidate.id
            for alias, candidate in zip(self.aliases, self.candidates, strict=True)
        }
        return [mapping.get(identifier, identifier) for identifier in identifiers]
