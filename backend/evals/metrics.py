"""
Pure scoring functions for the retrieval eval.

Kept free of app/ imports on purpose: these functions take plain data and
return plain data, so they can be unit-tested without Qdrant, the embedding
API, or a .env file.

Vocabulary:
    target    One thing a question should retrieve: a source filename plus a
              short verbatim "anchor" phrase that must appear in the chunk.
    hit       A retrieved chunk that satisfies at least one target.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    """
    Lower-case and collapse all whitespace to single spaces.

    Why: pypdf breaks lines wherever the PDF layout does, so a phrase that
    reads as one line in the PDF can come out with newlines or double spaces
    in the middle. Matching on normalized text keeps labels stable across
    extraction quirks without resorting to fuzzy matching, which would hide
    real labelling mistakes.
    """
    return _WS.sub(" ", text).strip().lower()


@dataclass(frozen=True)
class Target:
    """
    One passage a question should retrieve.

    anchors holds one or more verbatim phrases; a chunk satisfies the target
    if it contains ANY of them. Use more than one only when the same answer
    is stated in two places in the document (e.g. a rule in the body and
    again in an appendix), so retrieving either one is correct.
    """
    source: str
    anchors: tuple[str, ...]

    def __init__(self, source: str, anchors: str | list[str] | tuple[str, ...]):
        object.__setattr__(self, "source", source)
        if isinstance(anchors, str):
            anchors = (anchors,)
        object.__setattr__(self, "anchors", tuple(anchors))

    def matches(self, chunk_source: str, chunk_text: str) -> bool:
        if chunk_source != self.source:
            return False
        text = normalize(chunk_text)
        return any(normalize(a) in text for a in self.anchors)


@dataclass
class QuestionResult:
    qid: str
    question: str
    difficulty: str
    n_targets: int
    # 1-based rank of the first chunk that satisfies ANY target, or None.
    first_hit_rank: int | None
    # For each target, the 1-based rank of the first chunk that satisfies it.
    target_ranks: list[int | None] = field(default_factory=list)
    top_score: float | None = None

    def recall_at(self, k: int) -> float:
        """Share of this question's targets found in the top k results."""
        if self.n_targets == 0:
            return 0.0
        found = sum(1 for r in self.target_ranks if r is not None and r <= k)
        return found / self.n_targets

    def reciprocal_rank(self, k: int) -> float:
        """1 / rank of the first relevant chunk, counted only within the top k."""
        if self.first_hit_rank is None or self.first_hit_rank > k:
            return 0.0
        return 1.0 / self.first_hit_rank


def score_question(
    qid: str,
    question: str,
    difficulty: str,
    targets: list[Target],
    retrieved: list[dict],
) -> QuestionResult:
    """
    Score one question's retrieved chunks against its targets.

    Args:
        retrieved: chunks in rank order, each a dict with "source", "text"
            and optionally "score" (the shape app.services.retriever returns).
    """
    target_ranks: list[int | None] = [None] * len(targets)
    first_hit: int | None = None

    for rank, chunk in enumerate(retrieved, start=1):
        src = chunk.get("source", "")
        txt = chunk.get("text", "")
        for i, t in enumerate(targets):
            if target_ranks[i] is None and t.matches(src, txt):
                target_ranks[i] = rank
                if first_hit is None:
                    first_hit = rank

    top = retrieved[0].get("score") if retrieved else None
    return QuestionResult(
        qid=qid,
        question=question,
        difficulty=difficulty,
        n_targets=len(targets),
        first_hit_rank=first_hit,
        target_ranks=target_ranks,
        top_score=top,
    )


def aggregate(results: list[QuestionResult], ks: tuple[int, ...], mrr_k: int) -> dict:
    """Macro-average recall@k and MRR@k over questions (each question weighs 1)."""
    n = len(results)
    if n == 0:
        return {"n": 0, **{f"recall@{k}": 0.0 for k in ks}, f"mrr@{mrr_k}": 0.0}
    out: dict = {"n": n}
    for k in ks:
        out[f"recall@{k}"] = sum(r.recall_at(k) for r in results) / n
    out[f"mrr@{mrr_k}"] = sum(r.reciprocal_rank(mrr_k) for r in results) / n
    return out
