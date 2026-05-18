"""Tests for the v1.9 memory.summarise worker (ADR-0034)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.audit import AuditLogger
from caesar.db.schema import audit_log, episode_summaries, memory_summarise_cursor
from caesar.llm.gateway import ChatMessage, ChatResponse, ToolDefinition
from caesar.memory.episodes import EpisodesStore
from caesar.memory.summarise import (
    MEMORY_SUMMARISE_TASK,
    MemorySummariser,
    _format_chat_for_summary,
)


class _ScriptedGateway:
    """LLMGateway stand-in: returns canned responses, records every call."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.fail: Exception | None = None

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        system: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        tools: list[ToolDefinition] | None = None,
        task: str | None = None,
    ) -> ChatResponse:
        self.calls.append(
            {
                "messages": messages,
                "system": system,
                "model": model,
                "max_tokens": max_tokens,
                "tools": tools,
                "task": task,
            }
        )
        if self.fail is not None:
            raise self.fail
        content = self._replies.pop(0) if self._replies else ""
        return ChatResponse(
            content=content,
            model="fake-summariser",
            input_tokens=10,
            output_tokens=5,
            tool_uses=[],
        )


class _FakeEmbedder:
    """Embedder stand-in: returns canned vectors, records every call."""

    dimension = 4
    model = "fake-embed-4"

    def __init__(self, vectors: list[list[float]] | None = None) -> None:
        self._vectors = list(vectors) if vectors else [[0.1, 0.2, 0.3, 0.4]]
        self.calls: list[list[str]] = []
        self.fail: Exception | None = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail is not None:
            raise self.fail
        if not self._vectors:
            return [[0.0] * self.dimension for _ in texts]
        # Use the next vector; reuse the last one if we run out.
        out: list[list[float]] = []
        for _ in texts:
            out.append(self._vectors.pop(0) if self._vectors else [0.0] * self.dimension)
        return out


@pytest.fixture
async def audit(engine: AsyncEngine) -> AsyncIterator[AuditLogger]:
    yield AuditLogger(engine, max_string_chars=4096)


@pytest.fixture
async def episodes(engine: AsyncEngine, audit: AuditLogger) -> AsyncIterator[EpisodesStore]:
    yield EpisodesStore(engine, audit)


async def _insert_chat_completed(
    engine: AsyncEngine,
    *,
    messages: list[dict[str, str]] | None = None,
    reply: str = "ack",
) -> int:
    """Insert a synthetic chat.completed audit row; returns its id."""

    async with engine.begin() as conn:
        result = await conn.execute(
            insert(audit_log).values(
                ts=datetime.now(UTC),
                event_type="chat.completed",
                payload={
                    "decision_id": "test",
                    "model": "fake-model",
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "messages": messages or [{"role": "user", "content": "hi"}],
                    "reply": reply,
                    "iterations": 1,
                },
            )
        )
        return int(result.inserted_primary_key[0])  # type: ignore[index]


async def _audit_events(engine: AsyncEngine, event_type: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        result = await conn.execute(
            select(audit_log.c.payload).where(audit_log.c.event_type == event_type)
        )
        return [{"payload": r.payload} for r in result]


# --- _format_chat_for_summary --------------------------------------------


def test_format_chat_includes_operator_and_reply() -> None:
    payload = {
        "messages": [{"role": "user", "content": "Tell me about Portugal"}],
        "reply": "Portugal is great in May.",
    }
    out = _format_chat_for_summary(payload)
    assert out is not None
    assert "Operator: Tell me about Portugal" in out
    assert "CAESAR: Portugal is great in May." in out


def test_format_chat_skips_without_messages() -> None:
    assert _format_chat_for_summary({"reply": "ack"}) is None


def test_format_chat_skips_without_reply() -> None:
    assert _format_chat_for_summary({"messages": [{"role": "user", "content": "hi"}]}) is None


def test_format_chat_skips_when_no_operator_lines() -> None:
    payload = {
        "messages": [{"role": "assistant", "content": "hi"}],
        "reply": "ack",
    }
    assert _format_chat_for_summary(payload) is None


def test_format_chat_skips_non_dict_messages() -> None:
    payload = {
        "messages": ["not-a-dict", {"role": "user", "content": "real"}],
        "reply": "ok",
    }
    out = _format_chat_for_summary(payload)
    assert out is not None
    assert "Operator: real" in out


# --- cursor mechanics ----------------------------------------------------


async def test_cursor_starts_at_zero(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    summariser = MemorySummariser(engine, _ScriptedGateway([]), _FakeEmbedder(), episodes, audit)
    assert await summariser._read_cursor() == 0


async def test_cursor_writes_and_persists_singleton(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    summariser = MemorySummariser(engine, _ScriptedGateway([]), _FakeEmbedder(), episodes, audit)
    await summariser._write_cursor(7)
    assert await summariser._read_cursor() == 7
    await summariser._write_cursor(99)
    assert await summariser._read_cursor() == 99
    async with engine.connect() as conn:
        rows = list(await conn.execute(select(memory_summarise_cursor)))
    assert len(rows) == 1


async def test_summarise_once_empty_when_no_pending_rows(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    summariser = MemorySummariser(engine, _ScriptedGateway([]), _FakeEmbedder(), episodes, audit)
    result = await summariser.summarise_once()
    assert result.rows_processed == 0
    assert result.episodes_written == 0


# --- end-to-end ---------------------------------------------------------


async def test_summarise_once_writes_episode_from_llm_and_embedder(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    audit_id = await _insert_chat_completed(
        engine,
        messages=[{"role": "user", "content": "I'm packing for Portugal"}],
        reply="Bring layered clothing.",
    )
    gateway = _ScriptedGateway(
        ["The operator asked about Portugal packing; CAESAR suggested layers."]
    )
    embedder = _FakeEmbedder([[0.5, 0.6, 0.7, 0.8]])
    summariser = MemorySummariser(engine, gateway, embedder, episodes, audit)

    result = await summariser.summarise_once()
    assert result.rows_processed == 1
    assert result.episodes_written == 1
    assert result.rows_skipped == 0

    # Episode landed in the store.
    episode = await episodes.get_by_audit_id(audit_id)
    assert episode is not None
    assert episode.summary.startswith("The operator asked about Portugal")
    assert episode.embedding == [0.5, 0.6, 0.7, 0.8]
    assert episode.model == "fake-embed-4"

    # Gateway was invoked with the right task name (operator can route).
    assert gateway.calls[0]["task"] == MEMORY_SUMMARISE_TASK
    # Embedder received the summary text.
    assert embedder.calls[0][0].startswith("The operator asked about Portugal")

    # Cursor advanced.
    assert await summariser._read_cursor() == audit_id

    # Audit row from the store.
    rows = await _audit_events(engine, "memory.episode.summarised")
    assert len(rows) == 1


async def test_summarise_once_advances_cursor_past_processed_rows(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    id1 = await _insert_chat_completed(engine, reply="r1")
    id2 = await _insert_chat_completed(engine, reply="r2")
    gateway = _ScriptedGateway(["summary one", "summary two"])
    embedder = _FakeEmbedder([[0.1, 0.0, 0.0, 0.0], [0.0, 0.1, 0.0, 0.0]])
    summariser = MemorySummariser(engine, gateway, embedder, episodes, audit)

    await summariser.summarise_once()
    assert await summariser._read_cursor() == id2

    # Second call: nothing pending.
    result = await summariser.summarise_once()
    assert result.rows_processed == 0
    del id1  # silence unused


async def test_empty_summary_skips_episode_but_advances_cursor(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """LLM returns an empty string → no episode, but cursor still moves."""

    audit_id = await _insert_chat_completed(engine)
    gateway = _ScriptedGateway([""])
    summariser = MemorySummariser(engine, gateway, _FakeEmbedder(), episodes, audit)

    result = await summariser.summarise_once()
    assert result.rows_processed == 1
    assert result.episodes_written == 0
    assert result.rows_skipped == 1

    assert await episodes.get_by_audit_id(audit_id) is None
    assert await summariser._read_cursor() == audit_id

    skipped = await _audit_events(engine, "memory.episode.summarise_skipped")
    assert len(skipped) == 1
    assert skipped[0]["payload"]["reason"] == "empty_summary"


async def test_unusable_payload_skips_without_calling_llm(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """A chat.completed without messages → skip before the LLM call."""

    async with engine.begin() as conn:
        result = await conn.execute(
            insert(audit_log).values(
                ts=datetime.now(UTC),
                event_type="chat.completed",
                payload={"reply": "no messages key"},  # malformed
            )
        )
        audit_id = int(result.inserted_primary_key[0])  # type: ignore[index]

    gateway = _ScriptedGateway([])
    embedder = _FakeEmbedder()
    summariser = MemorySummariser(engine, gateway, embedder, episodes, audit)
    out = await summariser.summarise_once()
    assert out.rows_processed == 1
    assert out.episodes_written == 0
    assert out.rows_skipped == 1
    # Neither the gateway nor the embedder was invoked.
    assert gateway.calls == []
    assert embedder.calls == []
    assert await summariser._read_cursor() == audit_id

    skipped = await _audit_events(engine, "memory.episode.summarise_skipped")
    assert len(skipped) == 1
    assert skipped[0]["payload"]["reason"] == "unusable_payload"


async def test_llm_failure_skips_but_advances_cursor(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """Provider hiccup → empty summary → skipped, but cursor still moves."""

    audit_id = await _insert_chat_completed(engine)
    gateway = _ScriptedGateway([])
    gateway.fail = RuntimeError("provider down")
    summariser = MemorySummariser(engine, gateway, _FakeEmbedder(), episodes, audit)

    result = await summariser.summarise_once()
    assert result.rows_processed == 1
    assert result.episodes_written == 0
    assert result.rows_skipped == 1
    assert await summariser._read_cursor() == audit_id

    skipped = await _audit_events(engine, "memory.episode.summarise_skipped")
    assert len(skipped) == 1
    assert skipped[0]["payload"]["reason"] == "empty_summary"


async def test_embedder_failure_emits_failed_audit_and_advances_cursor(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """Embedder hiccup → no episode, ``summarise_failed`` audit, cursor advances."""

    audit_id = await _insert_chat_completed(engine)
    gateway = _ScriptedGateway(["A real summary."])
    embedder = _FakeEmbedder()
    embedder.fail = RuntimeError("voyage down")
    summariser = MemorySummariser(engine, gateway, embedder, episodes, audit)

    result = await summariser.summarise_once()
    assert result.rows_processed == 1
    assert result.episodes_written == 0
    assert result.rows_skipped == 1
    assert await episodes.get_by_audit_id(audit_id) is None
    assert await summariser._read_cursor() == audit_id

    failed = await _audit_events(engine, "memory.episode.summarise_failed")
    assert len(failed) == 1
    assert failed[0]["payload"]["reason"] == "embed_failed"


async def test_summarise_is_idempotent_on_replay(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """Same row processed twice → one episode row, cursor stable on the
    second run (no work to do; nothing new past the cursor)."""

    audit_id = await _insert_chat_completed(engine)
    gateway = _ScriptedGateway(["First summary."])
    embedder = _FakeEmbedder([[0.1, 0.1, 0.1, 0.1]])
    summariser = MemorySummariser(engine, gateway, embedder, episodes, audit)

    await summariser.summarise_once()
    await summariser.summarise_once()  # nothing new past the cursor

    async with engine.connect() as conn:
        rows = list(await conn.execute(select(episode_summaries.c.id)))
    assert len(rows) == 1
    assert await summariser._read_cursor() == audit_id


# --- background lifecycle -----------------------------------------------


async def test_start_and_stop_background_lifecycle(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    summariser = MemorySummariser(
        engine,
        _ScriptedGateway([]),
        _FakeEmbedder(),
        episodes,
        audit,
        interval_seconds=0.01,
    )
    assert bool(summariser.is_running) is False
    summariser.start_background()
    await asyncio.sleep(0.05)
    assert bool(summariser.is_running) is True
    await summariser.stop_background()
    assert bool(summariser.is_running) is False
    # Idempotent stop.
    await summariser.stop_background()


async def test_start_background_is_idempotent(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    summariser = MemorySummariser(
        engine,
        _ScriptedGateway([]),
        _FakeEmbedder(),
        episodes,
        audit,
        interval_seconds=0.01,
    )
    summariser.start_background()
    first_task = summariser._task
    summariser.start_background()
    second_task = summariser._task
    assert first_task is second_task
    await summariser.stop_background()


async def test_background_loop_swallows_errors(
    engine: AsyncEngine, episodes: EpisodesStore, audit: AuditLogger
) -> None:
    """A row that throws inside summarise_once shouldn't kill the loop."""

    class _Boomer(MemorySummariser):
        async def summarise_once(self):
            raise RuntimeError("inner boom")

    summariser = _Boomer(
        engine,
        _ScriptedGateway([]),
        _FakeEmbedder(),
        episodes,
        audit,
        interval_seconds=0.01,
    )
    summariser.start_background()
    await asyncio.sleep(0.05)
    assert summariser.is_running
    await summariser.stop_background()
