# Memory

CAESAR's memory comes in three layers, each answering a different
question:

- **Audit log** — *"What happened?"* Every brain decision, every
  tool call, every dashboard edit lands in the `audit_log` table.
  The append-only timeline. Always on (ADR-0012).
- **Semantic recall** — *"What did we talk about that was like
  this?"* The `memory.semantic_recall` Legion worker embeds past
  `chat.completed` rows and ranks them by cosine similarity.
  Opt-in via `CAESAR_SEMANTIC__ENABLED=true` (ADR-0010 amendment).
- **Personal facts** — *"What did the operator tell me?"* New in
  v1.8. A background extractor reads `chat.completed` rows,
  pulls out durable facts, and auto-injects them into every
  subsequent chat's system prompt. The reason CAESAR can finally
  remember your dog's name (ADR-0033).

This page is about the third one. The first two are well-trodden
and documented in their ADRs.

## What v1.8 adds

The gap v1.8 closes:

```
Mon: "Hey CAESAR — by the way my dog's name is Beans."
Thu: "What should I get Beans for his birthday?"
```

Before v1.8, Thursday's brain run sees the user message, calls no
tools, and either guesses or asks who Beans is. After v1.8:

1. Monday's chat lands in `audit_log` as a `chat.completed` row.
2. The `memory.extract` worker polls within
   `CAESAR_MEMORY__FACTS_EXTRACT__INTERVAL_SECONDS` (default 60s).
3. It calls an LLM with a fact-extraction system prompt and the
   conversation transcript. The LLM returns
   `[{"key": "dog.name", "value": "Beans", "confidence": 0.95}]`.
4. The result lands in `personal_facts` (one row per fact, keyed
   by `dog.name`).
5. Thursday's `/v1/chat` request loads all current facts,
   renders them as natural-language sentences, and folds them
   into the system prompt as a "What you've told me:" block.
6. Thursday's brain answers as if it remembered the whole time.

Each step audits a row so the loop is operator-visible:

| Event | When |
|---|---|
| `memory.fact.added` | Extractor finds a new key |
| `memory.fact.confirmed` | Extractor re-sees the same `{key, value}` (confidence ratchets up) |
| `memory.fact.updated` | Extractor sees the same key with a new value (overwrites) |
| `memory.fact.deleted` | Some non-operator path removed a fact (rare in v1.8) |
| `memory.fact.user_edited` | You edited via `/dashboard/facts` |
| `memory.fact.user_deleted` | You deleted via `/dashboard/facts` |

## Setup

### 1. Pick an extraction model

The extractor calls the LLM gateway with `task="memory_extract"`.
By default that hits whichever provider you configured for `chat` —
fine, but it means every chat in your history triggers one extra
call to that model. For homelab budgets that adds up.

**Recommended**: route `memory_extract` to a local Ollama model so
extraction is free. In your `.env`:

```sh
# Existing chat config — Anthropic for the foreground brain
CAESAR_LLM__PROVIDER=anthropic
CAESAR_LLM__MODEL=claude-haiku-4-5-20251001
CAESAR_LLM__ANTHROPIC__API_KEY=sk-ant-...

# Route memory extraction to a local 8B-class model
CAESAR_LLM__OLLAMA__BASE_URL=http://localhost:11434
CAESAR_LLM__TASK_ROUTING={"memory_extract":{"provider":"ollama","model":"llama3.1:8b"}}
```

Ollama 8B-class models are perfectly capable of "did the operator
share a durable fact in this transcript" — it's a structured-output
task, not a reasoning marathon. See
[Picking a model](PICKING-A-MODEL.md) for the broader task-routing
story.

### 2. Turn on extraction

```sh
# .env
CAESAR_MEMORY__FACTS_EXTRACT__ENABLED=true
CAESAR_MEMORY__FACTS_EXTRACT__INTERVAL_SECONDS=60   # how often to poll
CAESAR_MEMORY__FACTS_EXTRACT__BATCH_SIZE=8          # rows per poll
```

Restart Praetor. The background extractor starts immediately;
incoming chats are processed within ~`INTERVAL_SECONDS` of
completion.

### 3. Injection is on by default

When extraction is on, injection is on too. You can decouple them
if you want (e.g. collect facts for the dashboard but don't change
brain behaviour yet):

```sh
CAESAR_MEMORY__FACTS_INJECT__ENABLED=true            # default
CAESAR_MEMORY__FACTS_INJECT__MAX_FACTS=30            # ≥0; older drop first
CAESAR_MEMORY__FACTS_INJECT__MAX_CHARS=2048          # block size cap
```

The cap is "first 30 facts (most recently confirmed) that fit in
2048 chars including the header." A pathological 1000-fact operator
won't blow the context window — older / lower-confidence facts
drop quietly.

## What gets extracted (and what doesn't)

The extraction system prompt asks for **durable personal facts**:
things about the operator, their household, their preferences,
their environment. Not transient stuff (today's weather), not the
operator's questions to CAESAR, not anything CAESAR said.

Concretely, the LLM tends to extract:

- **Names**: `dog.name`, `spouse.name`, `child.name`
- **Locations**: `address.city`, `address.country`
- **Preferences**: `preference.coffee`, `preference.communication_style`
- **Routine**: `schedule.work_hours`, `routine.morning`
- **Work**: `work.role`, `work.employer`
- **Devices**: `device.thermostat`, `home.heating_system`

And it tends to skip:

- Questions ("when's my next dentist appointment?" — that's a
  question, not a fact about you).
- One-shot events ("we're going to the lake this weekend" — not
  durable).
- CAESAR's own outputs.
- Anything the LLM rates below ~0.3 confidence.

That said, the extraction LLM **will be wrong sometimes**. A
generous model reads "imagine if my dog was named Beans" as a fact
statement. That's what the dashboard is for — see below.

## Inspect & correct: `/dashboard/facts`

Every fact CAESAR has remembered shows up at
`http://127.0.0.1:8000/dashboard/facts` (login with
`CAESAR_DASHBOARD__TOKEN`). The page lists key, current value,
confidence, when it was last confirmed, and a link back to the
audit row that produced it.

Two operator actions per row:

- **Edit** — change `value` or `confidence`. Submits a 303 redirect
  back to the list. Emits a `memory.fact.user_edited` audit row
  so the dashboard timeline records the correction.
- **Delete** — removes the fact. Emits `memory.fact.user_deleted`
  (deliberately distinct from the generic `memory.fact.deleted`
  so the timeline distinguishes operator deletes from system
  deletes).

Operator edits always win. If the extractor re-sees the original
value later (because you didn't delete the underlying chat), it'll
restore the fact — at which point you can either delete it again
(it'll keep coming back as long as the source chat exists) or
prune the source `chat.completed` row.

## Templates: how `{key, value}` becomes a sentence

The injected system-prompt block reads in natural language, not
key-value syntax:

```
What you've told me:
  - Your dog's name is Beans.
  - You prefer coffee black with no sugar.
  - You live in Portland.
```

Sentences come from a template registry in
`caesar/memory/templates.py`. Two shapes:

- **Exact match**: `dog.name` → `Your dog's name is {value}.`
- **Wildcard**: `preference.*` → `You prefer {value}.`

For keys with no template, the fallback renders
`{key}: {value}`. The brain still gets the data; the operator's
dashboard view shows it the same way regardless.

If a key you care about reads awkwardly, add a template. It's a
~3-line patch in `templates.py`; no tests required beyond the
matcher already covering wildcard vs exact precedence.

## Privacy and bounds

Facts are durable data **about the operator**. v1.8 makes a few
deliberate choices to keep the surface tight:

- Facts live in their own table (`personal_facts`), not
  re-indexed into the semantic store. The brain reads them via
  the system prompt only — there's no `recall_fact` tool to
  dispatch.
- The audit log records every read-/write-path event, including
  operator edits and deletes. Nothing CAESAR believes about you
  is unilateral.
- v1.8 is single-user. When multi-user lands (a future
  milestone), facts become per-identity and don't cross between
  household members.
- The 30-fact / 2048-char cap means the system-prompt growth from
  facts is bounded. The default budget is ~1-2% of a Claude Haiku
  context window.

## How to turn it off

Three flavours:

- **Stop extracting**: `CAESAR_MEMORY__FACTS_EXTRACT__ENABLED=false`.
  Existing facts in the table stay; injection keeps reading them.
  This is the "freeze the model of me" posture.
- **Stop injecting**: `CAESAR_MEMORY__FACTS_INJECT__ENABLED=false`.
  Facts still accumulate (if extraction is on); the brain just
  doesn't see them. Useful for collecting a dashboard view without
  changing brain behaviour.
- **Wipe the model of me**:
  - via the dashboard: delete every row at `/dashboard/facts`.
  - via SQL: `DELETE FROM personal_facts;` against your
    `caesar.sqlite3`. Both extraction and injection start clean.

## Failure modes

| Symptom | Likely cause |
|---|---|
| `/dashboard/facts` is empty after several chats | Extractor not enabled, or chats too short. Check `CAESAR_MEMORY__FACTS_EXTRACT__ENABLED` and look for `memory.fact.added` audit rows. |
| `/dashboard/facts` is empty AND `memory.fact.added` rows exist | The extractor wrote facts then something deleted them. Look for `memory.fact.deleted` / `memory.fact.user_deleted` rows. |
| Facts get added but the brain still doesn't know them | Injection disabled, or facts cap exhausted. Check `CAESAR_MEMORY__FACTS_INJECT__ENABLED` and the per-chat system prompt (logged at DEBUG). |
| `memory.extract.llm_failed` audit rows | Provider for the `memory_extract` task is down or unreachable. The cursor still advances so a persistent failure doesn't lock the queue — fix the provider and the next batch picks up. |
| Wrong fact extracted (e.g. role-play turned into a real fact) | Edit or delete via `/dashboard/facts`. Tighten the operator system prompt to discourage the LLM from speculating during chat. |
| Untemplated key renders as `key: value` | Add an entry to `caesar/memory/templates.py`. The fallback is a feature, not a bug — the data still reaches the brain. |
| `personal_facts` table missing on restart | Migration didn't run. `caesar praetor migrate` to fix. |

## Coming in v1.9

v1.8 closes the "facts" half of the memory gate question.
[v1.9](ROADMAP.md) handles the "episodes" half:

- **Episode summarisation**: per-conversation summaries that
  semantic recall can return as compact context.
- **Decay / importance ranking**: a confidence-and-freshness signal
  that ages out routine facts while preserving important ones.
  Applies to both facts and episodes.

The current facts layer is forward-compatible: decay will fold in
without schema changes.

## See also

- [ADR-0033](adr/0033-personal-facts.md) — the design decisions
  behind v1.8: schema shape, extractor pattern, retrieval cap,
  privacy bounds, rejected alternatives (synchronous extraction,
  audit-log-only storage, JSON-path key taxonomy).
- [ADR-0010](adr/0010-memory-hybrid.md) — the broader memory
  story (episodic + semantic) that v1.8 sits alongside.
- [Picking a model](PICKING-A-MODEL.md) — task routing, including
  the recommendation to route `memory_extract` to a cheap local
  model.
- [Architecture](ARCHITECTURE.md) — where memory sits in the
  Praetor / Legion picture.
