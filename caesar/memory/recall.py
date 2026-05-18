"""Episode auto-recall (ADR-0034 §3, v1.9).

Implicit recall of past chat summaries: embeds the new user message,
ranks every recent episode by ``cosine x freshness x recall_weight``,
returns the top-K above a similarity threshold. Used by both
``/v1/chat`` (reactive) and :class:`ProactiveRunner` (scheduled fires)
to inject "possibly relevant past conversations" into the system
prompt between facts and the operator persona.

The scoring formula is the one specified in ADR-0034 §4. Constants
live in :class:`caesar.config.EpisodesRecallSettings` so operators
can tune the freshness halflife and recall-weight scale without code
changes:

```
score = cosine_similarity * freshness * recall_weight

  freshness     = exp(-age_days / halflife_days)
  recall_weight = 1.0 + recall_weight_scale * log1p(recall_count)
```

Each surfaced episode produces a ``memory.episode.recalled`` audit
row carrying the cosine, freshness, recall_weight, and combined score
so the dashboard timeline shows exactly what got pulled in and why.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

from caesar.db.audit import AuditLogger
from caesar.llm.embeddings import Embedder
from caesar.log import get_logger
from caesar.memory.episodes import Episode, EpisodesStore

logger = get_logger("caesar.memory.recall")


@dataclass(frozen=True, slots=True)
class RecalledEpisode:
    """One surfaced episode + the scores that selected it.

    The episode itself is the renderable payload; the score breakdown
    is kept alongside so the audit row can faithfully record what got
    surfaced and why.
    """

    episode: Episode
    cosine: float
    freshness: float
    recall_weight: float
    score: float


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity. Returns 0 when either side is the zero vector
    or when dimensions don't line up (e.g. operator switched embedder
    models mid-stream)."""

    if len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    return dot / denom if denom else 0.0


def _freshness(created_at: datetime, *, now: datetime, halflife_days: float) -> float:
    """Exponential decay over age in days."""

    age_seconds = max((now - created_at).total_seconds(), 0.0)
    age_days = age_seconds / 86400.0
    return math.exp(-age_days / halflife_days)


def _recall_weight(recall_count: int, *, scale: float) -> float:
    """Past relevance compounds: more recalls → higher weight."""

    return 1.0 + scale * math.log1p(max(recall_count, 0))


class EpisodeRecaller:
    """Rank + surface stored episodes for a fresh query."""

    def __init__(
        self,
        episodes: EpisodesStore,
        embedder: Embedder,
        audit: AuditLogger,
        *,
        top_k: int = 3,
        similarity_threshold: float = 0.45,
        max_age_days: int = 90,
        halflife_days: float = 30.0,
        recall_weight_scale: float = 0.25,
    ) -> None:
        self._episodes = episodes
        self._embedder = embedder
        self._audit = audit
        self._top_k = top_k
        self._similarity_threshold = similarity_threshold
        self._max_age_days = max_age_days
        self._halflife_days = halflife_days
        self._recall_weight_scale = recall_weight_scale

    async def recall(
        self,
        query: str,
        *,
        decision_id: str | None = None,
    ) -> list[RecalledEpisode]:
        """Embed ``query``, rank candidates, surface the top-K.

        Returns the surfaced episodes in score-descending order. For
        each one, bumps the recall counter on the store and emits a
        ``memory.episode.recalled`` audit row. Empty result list when
        nothing scores above the similarity threshold — callers should
        treat the empty case as "no episode block this turn".
        """

        if not query.strip():
            return []

        candidates = await self._episodes.list_recent(max_age_days=self._max_age_days)
        if not candidates:
            return []

        try:
            vectors = await self._embedder.embed([query])
        except Exception as exc:
            logger.warning(
                "memory.recall.embed_failed",
                error=type(exc).__name__,
                message=str(exc),
            )
            return []
        if not vectors:
            return []
        query_vec = list(vectors[0])

        now = datetime.now(UTC)
        scored: list[RecalledEpisode] = []
        for episode in candidates:
            cosine = _cosine(query_vec, episode.embedding)
            if cosine < self._similarity_threshold:
                continue
            freshness = _freshness(
                episode.created_at, now=now, halflife_days=self._halflife_days
            )
            recall_weight = _recall_weight(
                episode.recall_count, scale=self._recall_weight_scale
            )
            score = cosine * freshness * recall_weight
            scored.append(
                RecalledEpisode(
                    episode=episode,
                    cosine=cosine,
                    freshness=freshness,
                    recall_weight=recall_weight,
                    score=score,
                )
            )

        scored.sort(key=lambda r: r.score, reverse=True)
        top = scored[: self._top_k]

        for hit in top:
            await self._episodes.bump_recall(hit.episode.id)
            await self._audit.record(
                "memory.episode.recalled",
                {
                    "audit_log_id": hit.episode.audit_log_id,
                    "decision_id": decision_id,
                    "cosine": round(hit.cosine, 6),
                    "freshness": round(hit.freshness, 6),
                    "recall_weight": round(hit.recall_weight, 6),
                    "score": round(hit.score, 6),
                },
            )

        if top:
            logger.info(
                "memory.recall.surfaced",
                count=len(top),
                decision_id=decision_id,
                top_score=round(top[0].score, 4),
            )
        return top
