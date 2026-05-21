# Glossary

The project uses two evocative names — **Praetor** and **Legion** —
because they're easier to talk about than "central orchestrator
service" and "worker agent pool". Everything else is plain English.

## A–Z

**ADR** — Architecture Decision Record. Short markdown files under
[`docs/adr/`](adr/README.md) recording *why* we made a non-trivial
technical choice. New application code in a new area requires an
accepted ADR first (see [CLAUDE.md](https://github.com/Sinidious/CAESAR/blob/main/CLAUDE.md)).

**Audit Log** — Append-only table (`audit_log` in SQLite) recording
every decision Praetor makes plus the inputs that produced it.
Replayable. See [ADR-0012](adr/0012-audit-log.md).

**CLA** — Contributor License Agreement. Every contributor signs the
[CLA](https://github.com/Sinidious/CAESAR/blob/main/CLA.md) before their first PR is merged; this is enforced by
the CLA Assistant Lite workflow.

**Dashboard** — Server-side HTMX UI embedded in Praetor. Shows the live
audit log via SSE, the facts and episodes the brain has accumulated, an
operator-editable system-prompt override, and active sessions. Opt-in
via `CAESAR_DASHBOARD__TOKEN`. See [ADR-0021](adr/0021-dashboard-htmx.md).

**Episode** — A 1–2 sentence summary of one past chat, embedded for
similarity recall. New chats automatically inject relevant past
episodes into the system prompt. See [ADR-0034](adr/0034-episodes-and-decay.md).

**Fact** — A durable key/value record (e.g. `dog_name = "Beans"`)
extracted from past chats by the `memory.extract` worker and
auto-injected into future chat system prompts. See
[ADR-0033](adr/0033-personal-facts.md).

**HA Bridge** — The module that talks to Home Assistant over REST + WS.
Single, well-defined surface so the rest of CAESAR doesn't depend on HA
internals. See [ADR-0007](adr/0007-home-assistant-bridge.md).

**Legion** — The pool of worker agents. Each worker handles a slice of
work (calculator, web search, calendar read, MQTT publish, …) and
registers with Praetor over the message bus. Workers run in-process
under Praetor or as separate processes on other hosts (see
[ADR-0027](adr/0027-nats-auth-multihost-legion.md)).

**LLM Gateway** — Provider-agnostic abstraction over **Anthropic**,
**OpenAI**, and **Ollama**. Per-task routing lets the operator send
chat to one provider and background memory work to another. See
[ADR-0011](adr/0011-llm-gateway.md) and
[ADR-0026](adr/0026-multi-provider-llm-gateway.md).

**MADR** — Markdown Architecture Decision Records. The format CAESAR
ADRs follow (Context · Decision · Consequences). See
[ADR-0001](adr/0001-record-architecture-decisions.md).

**Memory** — Two layers. *Episodic* (SQLite `audit_log` + per-chat
episode summaries) is always on; *semantic* (vector store fed by a
background indexer) opts in via `CAESAR_SEMANTIC__ENABLED`. See
[ADR-0010](adr/0010-memory-hybrid.md).

**Message Bus** — Inter-process messaging fabric. NATS, per
[ADR-0009](adr/0009-message-bus-nats.md). Subjects are
`caesar.dispatch.<worker_id>`, `caesar.registry.*`, and
`caesar.reply.<inbox>`. Disabled by default; turn it on with
`CAESAR_BUS__ENABLED=true`.

**Plugin** — A third-party Python package that ships a Legion worker
via the `caesar.plugins` entry-point group. Operators install plugins
with `pip install`; Praetor discovers them at startup, validates each
manifest, and the result joins the in-process Legion pool. See
[ADR-0035](adr/0035-legion-plugin-loader.md) and
[BUILD-A-PLUGIN.md](BUILD-A-PLUGIN.md).

**Policy Engine** — Gatekeeper between agents and the real world.
Declarative YAML allow-list — every HA service call and every Legion
tool call passes through. Plugins do not bypass it. See
[ADR-0013](adr/0013-policy-engine.md) and
[ADR-0028](adr/0028-tools-beyond-ha.md).

**Praetor** — The central brain. A Python service (FastAPI + LangGraph)
that owns conversation state, memory reads/writes, policy decisions,
and orchestration of Legion workers. The only component that holds
long-lived credentials. See [ADR-0006](adr/0006-praetor-runtime.md).

**ProactiveRunner** — The entry point used by every trigger source
(scheduler, HA-event driver, webhook dispatcher) to fire the brain
graph unattended. Same `call_llm → dispatch_tools` loop as `/v1/chat`,
plus a `proactive=true` safety preamble that biases toward
*summarise + notify* over *act on the house*. See
[PROACTIVE-CAESAR.md](PROACTIVE-CAESAR.md).

**Trigger** — A source that fires the brain graph unattended.
Discriminated union: `ScheduleSource` (cron;
[ADR-0030](adr/0030-proactivity-schedules-and-ntfy.md)), `HASource`
(HA event; [ADR-0031](adr/0031-ha-event-triggers.md)), or
`WebhookSource` (HTTP POST; [ADR-0032](adr/0032-webhook-triggers.md)).
Lives in `triggers.yaml`.

**Trunk-based development** — Short-lived branches off `main`,
squash-merged via PR. Release branches are created on demand for
hotfixes. See [ADR-0014](adr/0014-trunk-based-development.md).

**Worker** — Singular of Legion. A process that registers with Praetor
over NATS and handles a declared set of capabilities (tool ids).
