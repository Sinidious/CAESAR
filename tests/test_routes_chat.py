from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from caesar.db.schema import audit_log


async def test_chat_returns_reply_and_audits(client: AsyncClient, engine: AsyncEngine):
    r = await client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message"]["role"] == "assistant"
    assert body["message"]["content"] == "hello back"
    assert body["model"] == "fake-model"
    assert body["usage"] == {"input_tokens": 1, "output_tokens": 2}
    assert body["audit_log_id"] >= 1
    assert len(body["decision_id"]) == 32

    async with engine.connect() as conn:
        rows = (await conn.execute(select(audit_log))).all()
    assert len(rows) == 1
    only = rows[0]
    assert only.event_type == "chat.completed"
    assert only.payload["decision_id"] == body["decision_id"]
    assert only.payload["reply"] == "hello back"
    assert only.payload["messages"][0]["content"] == "hello"


async def test_chat_rejects_empty_messages(client: AsyncClient):
    r = await client.post("/v1/chat", json={"messages": []})
    assert r.status_code == 422


async def test_chat_uses_request_model_when_supplied(client: AsyncClient):
    r = await client.post(
        "/v1/chat",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "model": "claude-other",
        },
    )
    assert r.status_code == 200
    # FakeGateway echoes the requested model in its response.
    assert r.json()["model"] == "claude-other"


async def test_chat_uses_overridden_system_prompt(client, fake_gateway, engine):
    """When the settings_store has a system prompt, chat uses it.

    The brain graph always prepends the SR-004 safety preamble before
    the operator prompt; this test confirms the operator's value ends
    up *after* the preamble, not replacing it.
    """

    from caesar.db.settings_store import SettingsStore
    from caesar.praetor.safety import BRAIN_SAFETY_PREAMBLE

    store = SettingsStore(engine)
    await store.set_system_prompt("Custom voice from the dashboard.")
    r = await client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 200
    system = fake_gateway.calls[0]["system"]
    assert system.startswith(BRAIN_SAFETY_PREAMBLE)
    assert system.endswith("Custom voice from the dashboard.")


async def test_chat_injects_personal_facts_into_system_prompt(client, fake_gateway, engine):
    """v1.8 (ADR-0033): facts the operator has told CAESAR show up in the
    LLM's system prompt before the operator persona."""

    from caesar.db.audit import AuditLogger
    from caesar.memory.facts import FactsStore
    from caesar.memory.templates import FACTS_BLOCK_HEADER

    audit = AuditLogger(engine, max_string_chars=4096)
    store = FactsStore(engine, audit)
    await store.upsert(key="dog.name", value="Beans")
    await store.upsert(key="spouse.name", value="Alice")

    r = await client.post(
        "/v1/chat",
        json={"messages": [{"role": "user", "content": "tell me about my dog"}]},
    )
    assert r.status_code == 200, r.text
    system = fake_gateway.calls[0]["system"]
    assert FACTS_BLOCK_HEADER in system
    assert "Your dog's name is Beans." in system
    assert "Your spouse's name is Alice." in system


async def test_chat_omits_facts_block_when_disabled(db_url, engine, fake_gateway, tmp_path):
    """When CAESAR_MEMORY__FACTS_INJECT__ENABLED is false, the facts
    block does not land in the system prompt even if facts exist."""

    from httpx import ASGITransport, AsyncClient
    from pydantic import SecretStr

    from caesar.config import (
        CaesarSettings,
        DatabaseSettings,
        FactsInjectSettings,
        LLMSettings,
        LogSettings,
        MemorySettings,
    )
    from caesar.db.audit import AuditLogger
    from caesar.memory.facts import FactsStore
    from caesar.memory.templates import FACTS_BLOCK_HEADER
    from caesar.praetor.app import create_app

    audit = AuditLogger(engine, max_string_chars=4096)
    store = FactsStore(engine, audit)
    await store.upsert(key="dog.name", value="Beans")

    settings = CaesarSettings(
        db=DatabaseSettings(url=db_url),
        llm=LLMSettings(api_key=SecretStr("sk-test")),
        log=LogSettings(format="console", level="DEBUG"),
        memory=MemorySettings(facts_inject=FactsInjectSettings(enabled=False)),
    )
    app = create_app(settings=settings, gateway=fake_gateway, engine=engine)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as ac,
        app.router.lifespan_context(app),
    ):
        r = await ac.post(
            "/v1/chat",
            json={"messages": [{"role": "user", "content": "hi"}]},
        )
    assert r.status_code == 200
    system = fake_gateway.calls[0]["system"]
    assert FACTS_BLOCK_HEADER not in system
    assert "Beans" not in system
