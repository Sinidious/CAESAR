"""End-to-end smoke test for the v1.9 memory layer (ADR-0034).

Wires summariser -> episodes table -> auto-recall -> chat together
in one test. Unit-level coverage of each seam already exists; this
test exists to catch wiring regressions (lifespan ordering, app.state
plumbing, embedder sharing) that the unit tests can't.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.config import (
    CaesarSettings,
    DatabaseSettings,
    EpisodesRecallSettings,
    EpisodesSummariseSettings,
    LLMSettings,
    LogSettings,
    MemorySettings,
)
from caesar.db.schema import audit_log, episode_summaries
from tests.conftest import FakeGateway


@pytest.fixture
def v1_9_settings(db_url: str) -> CaesarSettings:
    """Settings with the v1.9 summariser + recall both enabled."""

    return CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=SecretStr("sk-test"), model="fake-model"),
        log=LogSettings(format="console", level="DEBUG"),
        memory=MemorySettings(
            episodes_summarise=EpisodesSummariseSettings(
                enabled=True,
                interval_seconds=300.0,  # we drive it manually
                batch_size=8,
            ),
            episodes_recall=EpisodesRecallSettings(
                enabled=True,
                top_k=3,
                # StubEmbedder produces deterministic vectors; sibling
                # summaries score very high cosine to a related query
                # because the stub is content-addressed. A loose
                # threshold lets the test focus on wiring, not on
                # picking a magic number.
                similarity_threshold=0.0,
                max_age_days=365,
            ),
        ),
    )


@pytest.fixture
async def v1_9_client(
    v1_9_settings: CaesarSettings,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
) -> AsyncIterator[AsyncClient]:
    from caesar.praetor.app import create_app

    app = create_app(settings=v1_9_settings, gateway=fake_gateway, engine=engine)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        app.router.lifespan_context(app),
    ):
        # Yield the live app so the test can reach app.state for the
        # summariser handle.
        ac.app = app  # type: ignore[attr-defined]
        yield ac


async def _episode_count(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        rows = (await conn.execute(select(episode_summaries))).all()
    return len(rows)


async def _recalled_count(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(audit_log).where(
                    audit_log.c.event_type == "memory.episode.recalled"
                )
            )
        ).all()
    return len(rows)


async def test_chat_to_summariser_to_recall_to_chat_wires_together(
    v1_9_client: AsyncClient,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
) -> None:
    """The wiring test: chat A summarised becomes recallable context for chat B."""

    # Step 1: chat A talks about a distinctive topic.
    r = await v1_9_client.post(
        "/v1/chat",
        json={
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "I'm switching to a heat pump. The install date is the "
                        "14th and the rebate paperwork is in the cabinet by the door."
                    ),
                }
            ]
        },
    )
    assert r.status_code == 200, r.text

    assert await _episode_count(engine) == 0  # summariser hasn't run yet

    # Step 2: drive the summariser one batch manually. The lifespan
    # runs one with a long interval in the background; rather than
    # poke through app.state, build a fresh one with the same wiring
    # so the test can call summarise_once() deterministically.
    app = v1_9_client.app  # type: ignore[attr-defined]
    from caesar.llm.embeddings import StubEmbedder
    from caesar.memory.episodes import EpisodesStore
    from caesar.memory.summarise import MemorySummariser

    summariser = MemorySummariser(
        engine,
        fake_gateway,  # type: ignore[arg-type]
        StubEmbedder(),
        EpisodesStore(engine, app.state.audit),
        app.state.audit,
    )
    result = await summariser.summarise_once()
    # FakeGateway's reply text isn't empty, so the summariser writes
    # exactly one episode row.
    assert result.rows_processed == 1
    assert result.episodes_written == 1

    assert await _episode_count(engine) == 1

    # Step 3: chat B asks an obliquely related question.
    initial_recalled = await _recalled_count(engine)
    r = await v1_9_client.post(
        "/v1/chat",
        json={
            "messages": [
                {"role": "user", "content": "What were we doing about heating again?"}
            ]
        },
    )
    assert r.status_code == 200

    # Step 4: the recaller should have surfaced the episode into
    # chat B's system prompt — the FakeGateway captured it. The
    # block header is owned by templates.py and stays consistent.
    last_call = fake_gateway.calls[-1]
    system_prompt = last_call["system"]
    assert system_prompt is not None
    assert "Possibly relevant past conversations" in system_prompt

    # Step 5: the recall side-effect audit row landed.
    assert await _recalled_count(engine) == initial_recalled + 1


async def test_v1_9_disabled_recall_does_not_inject_block(
    db_url: str,
    engine: AsyncEngine,
    fake_gateway: FakeGateway,
) -> None:
    """Negative wiring test: with recall disabled, chat B sees no episode block
    even though episodes_summaries still has rows. Catches regressions where the
    middleware unconditionally injects."""

    settings = CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=SecretStr("sk-test"), model="fake-model"),
        log=LogSettings(format="console", level="DEBUG"),
        memory=MemorySettings(
            episodes_summarise=EpisodesSummariseSettings(enabled=True),
            episodes_recall=EpisodesRecallSettings(enabled=False),
        ),
    )

    from caesar.praetor.app import create_app

    app = create_app(settings=settings, gateway=fake_gateway, engine=engine)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        app.router.lifespan_context(app),
    ):
        # Seed an episode row directly so we know recall *could* match.
        from caesar.db.audit import AuditLogger
        from caesar.memory.episodes import EpisodesStore

        episodes = EpisodesStore(engine, AuditLogger(engine))
        # Seed an audit row for the FK + an episode summary.
        from datetime import UTC, datetime

        from sqlalchemy import insert

        async with engine.begin() as conn:
            res = await conn.execute(
                insert(audit_log).values(
                    ts=datetime.now(UTC),
                    event_type="chat.completed",
                    payload={"reply": "ok"},
                )
            )
            audit_id = int(res.inserted_primary_key[0])  # type: ignore[index]
        await episodes.upsert(
            audit_log_id=audit_id,
            summary="A real summary about heat pumps.",
            embedding=[0.1, 0.2, 0.3, 0.4],
            model="stub-embedder",
        )

        r = await ac.post(
            "/v1/chat",
            json={
                "messages": [
                    {"role": "user", "content": "What were we doing about heating?"}
                ]
            },
        )
        assert r.status_code == 200
        last_call = fake_gateway.calls[-1]
        system_prompt = last_call["system"]
        assert system_prompt is not None
        assert "Possibly relevant past conversations" not in system_prompt
