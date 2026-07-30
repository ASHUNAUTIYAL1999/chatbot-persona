# Build Guide — Human Persona Chatbot

A step-by-step specification for rebuilding this project from an empty directory.
Written for an LLM agent: every phase states what to create, the contracts it must
satisfy, and a command that proves it works before moving on.

Read **§2 Non-negotiable constraints** before writing any code. Most of them are
non-obvious, and each one exists because the naive version is broken in a way that
does not show up until production.

---

## 1. What you are building

A FastAPI service where a **persona** — a fictional person defined by a database row
— texts with a user over Server-Sent Events. The persona must read as a specific human
being, not an assistant: it holds opinions, remembers the user, adapts to how they are
writing this minute, and never repeats itself.

**Done looks like:** `POST /chat/{id}` with `{"message": "..."}` streams back tokens of
an in-character reply; the persona's voice is measurably consistent across turns; the
prompt adapts to the conversation without the cached persona core changing.

**Stack:** Python 3.11+, FastAPI, SQLAlchemy 2.0 (async), Pydantic v2, pytest.
LLM providers: Anthropic (default), Amazon Bedrock, Groq, and an offline mock.

**Scale:** ~2,100 lines of application Python plus a 330-line single-file frontend, and
~100 tests. Buildable in one sitting if
you follow the order below; the phases have real dependencies and reordering them
means rewriting.

---

## 2. Non-negotiable constraints

Deviating from these produces code that looks correct and fails subtly. If a later
instruction seems to conflict with one of these, the constraint wins.

### Prompt construction

| # | Constraint | Why |
|---|---|---|
| C1 | The system prompt splits into a **stable core** and a **volatile tail**, in that order. Nothing derived from the current turn may appear in the core. | Prompt caching is a *prefix match*. One changed byte in the core re-bills the entire prompt on every turn. |
| C2 | Never reorder or filter the core by relevance to the current conversation. | Same reason as C1 — relevance changes per turn. Highlight relevant items in the volatile tail instead. |
| C3 | The cache breakpoint goes on the **last** block of the core. | Everything before a breakpoint is cached together. |
| C4 | A persona core shorter than the model's minimum cacheable prefix (512–4096 tokens, model-dependent) simply will not cache. | This is expected, not a bug. Do not add padding to force it. |

### LLM API

| # | Constraint | Why |
|---|---|---|
| C5 | Current Claude models (Opus 5, Opus 4.7/4.8, Sonnet 5, Fable) **reject** `temperature`, `top_p`, `top_k` with a 400. Detect by model-ID prefix and omit them. | Humanness comes from the prompt, not sampling. Keep the parameter working for older models. |
| C6 | The first message sent to the Messages API must have `role: "user"`. | A sliding window can start mid-conversation on an assistant reply. Trim leading assistant messages. |
| C7 | Anthropic's `system` accepts `str \| Iterable[TextBlockParam]`. Other providers do not. | Pass blocks through to Anthropic; flatten to text for everyone else via one shared helper. |
| C8 | On a stream failure, retry **only if nothing has been yielded yet**. | Retrying after partial output duplicates text in the user's chat window. |
| C9 | Parse any JSON the LLM returns tolerantly — try the raw string, then a regex-extracted `[...]` span, then give up and return empty. | Models wrap JSON in prose. A hard `json.loads` turns a cosmetic failure into a crash. |

### Persistence and async

| # | Constraint | Why |
|---|---|---|
| C10 | `Message` and `UserFact` use **integer autoincrement** primary keys. Personas and conversations use UUID strings. | Messages are ordered by PK. Many messages land in the same second, so timestamps and UUIDs both order wrongly. |
| C11 | Background tasks need a strong reference held in a module-level `set`, removed via `add_done_callback`. | `asyncio.create_task` does not keep a reference; the task can be garbage-collected mid-flight. |
| C12 | Background maintenance opens a **fresh** session from a session factory, never the request's session. | The request session closes when the SSE response ends. |
| C13 | `async_sessionmaker(..., expire_on_commit=False)`. | Otherwise attribute access after `commit()` triggers lazy IO on a closed context. |
| C14 | Track `Conversation.summarized_upto` (an integer message count). | Otherwise every turn past the threshold re-summarizes the whole backlog. |

### Behaviour

| # | Constraint | Why |
|---|---|---|
| C15 | On LLM failure the user sees an **in-character** message ("ugh my phone is acting up, say that again?"), never an error. | Breaking character is the one unrecoverable failure for this product. |
| C16 | Conversation signals are conservative: if a signal is not confidently detected, omit it. | A wrong hint is worse than no hint — it actively misdirects the reply. |
| C17 | The persona reply role is stored as `"persona"` in the DB and mapped to `"assistant"` only at the API boundary. | Keeps the domain language honest; the DB is not an LLM transcript. |

---

## 3. Architecture

```
POST /chat/{conversation_id}
        │
        ▼
  ChatService.stream_turn ──────────────────────────────────┐
        │                                                    │
        ├─ memory.load_recent_messages  (sliding window)      │
        ├─ load UserFacts + Conversation.summary              │
        ├─ conversation_state.read_conversation ─► signals    │
        ├─ prompt_builder.build_system_blocks                 │
        │       ├─ [0] stable persona core   ← cache_control  │
        │       │      └─ persona_voice.profile_voice         │
        │       └─ [1] volatile turn tail    ← signals        │
        ├─ llm.stream(...) ──► yield SSE token events         │
        ├─ persist user + persona messages                    │
        └─ create_task(maintenance) ─► summarize + extract facts
                                        (fresh DB session)
```

**Dependency direction:** `routers → services → models`. `text_analysis` depends on
nothing; `persona_voice` depends only on `text_analysis`; `conversation_state` depends
on both plus `memory`. Never import a router or schema from a service.

---

## 4. Build order

| Phase | Delivers | Depends on |
|---|---|---|
| 0 | Project scaffold, config, database | — |
| 1 | ORM models | 0 |
| 2 | Persona schemas + CRUD router | 1 |
| 3 | LLM client abstraction + mock | 0 |
| 4 | Static prompt builder | 1 |
| 5 | Chat turn + SSE streaming | 2, 3, 4 |
| 6 | Memory: window, summary, facts, nudge | 5 |
| 7 | Voice fingerprint | 4 |
| 8 | Conversation signals + adaptive prompt | 6, 7 |
| 9 | Prompt-cache split | 8 |
| 10 | Frontend + seed cast | 9 |
| 11 | JWT authentication + per-user ownership | 2, 5, 10 |

Phases 0–6 give a working chatbot. Phases 7–9 are what make it feel like a person
rather than a roleplaying assistant — do not skip them, but do not start them early
either, because they need real conversation history to be testable.

Phase 11 is last because it touches every layer at once, and doing it before the chat
flow exists means debugging two things at the same time. It is not optional for
anything with more than one user.

---

## Phase 0 — Scaffold, config, database

**Create:**

```
app/{__init__,main,config,database}.py
app/{models,schemas,routers,services}/__init__.py
tests/__init__.py
requirements.txt  pytest.ini  .env.example  .gitignore
```

`requirements.txt`: `fastapi`, `uvicorn[standard]`, `pydantic>=2.8`, `pydantic-settings`,
`sqlalchemy[asyncio]>=2.0.30`, `aiosqlite`, `anthropic[bedrock]`, `groq`, plus dev deps
`httpx`, `pytest`, `pytest-asyncio`.

`pytest.ini` — **required**, tests are async:

```ini
[pytest]
asyncio_mode = auto
asyncio_default_fixture_loop_scope = function
testpaths = tests
```

`app/config.py` — a `pydantic_settings.BaseSettings` subclass read from `.env`, cached
with `@lru_cache`. Fields: `app_name`, `db_url` (default
`sqlite+aiosqlite:///./chatbot.db`), `llm_provider` (`anthropic|bedrock|groq|mock`),
`llm_api_key`, `model_name`, `groq_api_key`, `aws_bearer_token_bedrock`, `aws_region`,
`llm_temperature: float | None`, `llm_max_tokens: int`.

> Set `protected_namespaces=()` in `model_config`, or Pydantic warns about `model_name`.

`app/database.py` — `Base(DeclarativeBase)`, `create_async_engine`, `SessionLocal =
async_sessionmaker(engine, expire_on_commit=False)` **(C13)**, a `get_db()` dependency
yielding a session, and `init_db()` running `Base.metadata.create_all`.

`app/main.py` — `create_app()` factory plus an `asynccontextmanager` lifespan that calls
`init_db()` and stores `app.state.llm_client` and `app.state.session_factory`.

> Use a factory, not a module-level app with side effects. Tests build their own app
> and never run the lifespan.

**Verify:** `python -c "from app.main import create_app; create_app()"` exits cleanly.

---

## Phase 1 — ORM models

Four tables. All timestamps are timezone-aware UTC via a shared `_utcnow()` helper.

**`Persona`** (`personas`) — the character definition. Everything here is authored by a
human and immutable during a conversation.

| Column | Type | Notes |
|---|---|---|
| `id` | `String(36)` PK | `uuid4()` default |
| `name` | `String(120)` | |
| `age` | `Integer` nullable | |
| `background` | `Text` | free prose |
| `personality_traits` | `JSON` list | |
| `speaking_style` | `Text` | **see Phase 7** — list verbal tics in quotes or parentheses |
| `typical_length` | `String(80)` | e.g. `"short, 1-2 sentences"` |
| `interests` | `JSON` list | |
| `opinions` | `JSON` dict | `{topic: stance}` |
| `sample_messages` | `JSON` list | **the most important field** — drives few-shot *and* the voice fingerprint |
| `conversation_habits` | `Text` | |
| `languages` | `String(120)` | |
| `created_at` | `DateTime(tz)` | |

**`Conversation`** (`conversations`) — `id` (UUID str), `persona_id` FK cascade, `title`,
`summary` (nullable Text), `summarized_upto` (Integer, default 0) **(C14)**, `created_at`.

**`Message`** (`messages`) — `id` **Integer autoincrement** **(C10)**, `conversation_id`
FK cascade, `role` (`"user" | "persona"`) **(C17)**, `content` Text, `created_at`.

**`UserFact`** (`user_facts`) — `id` Integer autoincrement, `conversation_id` FK cascade,
`fact` Text, `created_at`.

Relationships use `lazy="selectin"` and `cascade="all, delete-orphan"`; order `messages`
and `user_facts` by `id`. Import models under `if TYPE_CHECKING:` with
`from __future__ import annotations` to avoid circular imports.

**Verify:** `init_db()` against a scratch SQLite file creates all four tables.

---

## Phase 2 — Persona schemas and CRUD

`app/schemas/persona.py` — `PersonaBase` / `PersonaCreate` / `PersonaUpdate` (all fields
optional) / `PersonaOut` (`from_attributes=True`, adds `id`, `created_at`).

Validation that matters:

- `sample_messages` requires **at least 3 non-empty, distinct** entries. Duplicates skew
  the voice measurements in Phase 7 and waste a few-shot slot.
- Dedupe and strip `personality_traits` and `interests` case-insensitively, preserving
  order; strip keys and values of `opinions` and drop empty pairs.

Put the order-preserving dedupe in `text_analysis.py` (Phase 7) and import it — both the
schema and the signal code need it.

`app/routers/personas.py` — standard CRUD at `/personas`, with a `_get_persona_or_404`
helper. `PUT` uses `payload.model_dump(exclude_unset=True)` so partial updates don't
blank unspecified fields.

**Deletion cascades.** `DELETE /personas/{id}` destroys every conversation with that
persona and every message in them. Note this is carried by SQLAlchemy's ORM-level
`cascade="all, delete-orphan"`, **not** by the `ondelete="CASCADE"` on the foreign key —
SQLite does not enforce foreign keys unless you turn on `PRAGMA foreign_keys`. Test the
cascade explicitly rather than assuming the FK clause is doing it.

Expose a `conversation_count` on `PersonaOut` (a plain property on the model —
`conversations` is already selectin-loaded, so it costs nothing) so a delete confirmation
can state what is actually at stake instead of a generic "are you sure?".

**Verify:** `POST /personas` with 2 sample messages → 422; with 3 distinct → 201; deleting
a persona with a conversation makes `GET /conversations/{id}/messages` return 404.

---

## Phase 3 — LLM client abstraction

`app/services/llm_client.py`. One `ABC` with exactly two methods, so a provider is two
methods and a registry entry:

```python
SystemPrompt = str | list[dict]          # C7

def flatten_system(system: SystemPrompt) -> str:
    if isinstance(system, str):
        return system
    return "\n\n".join(str(b.get("text", "")) for b in system)

class LLMClient(ABC):
    @abstractmethod
    def stream(self, *, system: SystemPrompt, messages: list[ChatMessage],
               max_tokens: int = 300) -> AsyncIterator[str]: ...
    @abstractmethod
    async def complete(self, *, system: SystemPrompt, messages: list[ChatMessage],
                       max_tokens: int = 1024) -> str: ...
```

`stream` powers chat; `complete` powers maintenance (summaries, fact extraction).

**`AnthropicLLMClient`** — `anthropic.AsyncAnthropic`, `messages.stream()` /
`messages.create()`. Passes `system` through untouched so blocks reach the API **(C7)**.
Holds a `_NO_SAMPLING_PREFIXES` tuple and omits `temperature` when the model ID matches
**(C5)**; strip an `"anthropic."` prefix before the check so Bedrock IDs work. Retry once
on `APIConnectionError`, `RateLimitError`, or `APIStatusError >= 500`, guarded by a
`yielded` flag **(C8)**.

**`BedrockAnthropicLLMClient`** — subclasses the above, swaps in
`AsyncAnthropicBedrockMantle(api_key=..., aws_region=...)` and prefixes the model ID with
`anthropic.` if absent.

**`GroqLLMClient`** — OpenAI-dialect: the system prompt becomes a leading
`{"role": "system"}` message, so call `flatten_system()` first.

**`MockLLMClient`** — canned chunks, no key, records every call. Record `system`
*flattened* (so tests can substring-search it) and `system_blocks` raw (so tests can
assert the cache breakpoint).

`build_llm_client(settings)` dispatches on `settings.llm_provider`;
`get_llm_client(request)` returns `request.app.state.llm_client` as a FastAPI dependency.

**Verify:** `MockLLMClient` streams its chunks; `flatten_system([{...},{...}])` joins with
a blank line.

---

## Phase 4 — Static prompt builder

`app/services/prompt_builder.py`, first version: `build_system_prompt(persona,
user_facts, summary, nudge=False) -> str`. Sections, in order, joined by blank lines:

1. `# IDENTITY` — the character lock. "You are NOT an AI… never break character. If asked
   'are you a bot?', deflect the way {name} would."
2. `# WHO YOU ARE` — age, background, traits, interests, opinions. End with: *"These are
   the raw material of a person, not a menu. You don't mention an interest because it's
   listed — you mention it because the conversation walked into it."*
3. `# HOW YOU TEXT` — `speaking_style`, `typical_length`, and the anti-essay rule
   ("react before you respond", "occasional imperfections are fine, don't overdo it").
4. `# FEW-SHOT EXAMPLES` — each `sample_message` as `> "..."`, prefaced with *"Real
   messages you have written — match this voice exactly"*.
5. `# CONVERSATION HABITS` — `conversation_habits` plus the follow-up cadence and *"you're
   a friend, not customer support"*.
6. `# KNOWN FACTS ABOUT THE USER` — bullets, or `"Nothing yet — first chat."`
7. `# CONVERSATION SUMMARY` — the running summary, or `"The conversation just started."`
8. `# HARD RULES` — stay in character; no AI-speak; no markdown; match the user's
   language; chat-length replies; **never reuse an opener or joke from this
   conversation**; and an explicit list of banned support-bot phrases:
   *"That's great!"*, *"I'm so sorry to hear that"*, *"I totally get it"*, *"Thanks for
   sharing"*, *"Let me know if"*, *"How does that make you feel"*.

Banning phrases outright works far better than asking for a natural tone. The model
cannot avoid a register it has no name for; it can avoid a list.

Append a one-turn `NUDGE_TEXT` section when `nudge=True`.

**Verify:** every `#` header present; a sample renders as `> "..."`; the no-facts and
no-summary placeholders appear when inputs are empty.

---

## Phase 5 — Chat turn and SSE

`app/schemas/chat.py` — `ConversationCreate`, `ConversationOut`, `ChatRequest`
(`message` with `min_length=1`), `MessageOut`.

`app/services/chat_service.py`:

```python
def _sse(data: dict) -> str:
    return f"data: {json.dumps(data)}\n\n"

BACKGROUND_TASKS: set[asyncio.Task] = set()          # C11
IN_CHARACTER_FALLBACK = "ugh my phone is acting up, say that again?"   # C15
```

`ChatService(llm, session_factory).stream_turn(db, conversation, user_text)` is an async
generator yielding SSE strings, in this order:

1. Load the persona; if missing, yield an error event and return.
2. Load history (sliding window), facts, summary.
3. Build the system prompt.
4. Convert history to LLM messages: map `"persona"` → `"assistant"` **(C17)**, append the
   new user message, then **pop leading assistant messages** **(C6)**.
5. Persist the user message and commit *before* streaming — a dropped connection must not
   lose their input.
6. Stream, accumulating into `reply`, yielding `{"type": "token", "text": chunk}`. On
   exception: log it, and if nothing was emitted, substitute the in-character fallback.
7. Persist the persona reply.
8. Fire the maintenance task and register it in `BACKGROUND_TASKS`.
9. Yield `{"type": "done"}`.

`_run_maintenance(conversation_id)` opens a fresh session from the factory **(C12)** and
wraps everything in try/except — a maintenance failure must never surface to the user.

`app/routers/chat.py` — `POST /conversations`, `GET /conversations/{id}/messages`, and
`POST /chat/{conversation_id}` returning a `StreamingResponse` with
`media_type="text/event-stream"` and headers `Cache-Control: no-cache`,
`X-Accel-Buffering: no` (the second disables nginx buffering, which otherwise holds the
whole stream until completion).

**Test fixtures** (`tests/conftest.py`) — an in-memory SQLite engine with
`poolclass=StaticPool` and `check_same_thread=False`, so every session shares one
database; a `session_factory`; a `MockLLMClient`; an app with `get_db` and
`get_llm_client` overridden; an `httpx.AsyncClient` on `ASGITransport`.

> `StaticPool` is required. The default pool gives each connection its own empty
> in-memory database and every test fails with "no such table".

Tests must drain `BACKGROUND_TASKS` before asserting on summaries or facts.

**Verify:** streaming a message returns `text/event-stream`, the concatenated tokens equal
the mock reply, the last event is `done`, and both messages persist in order.

---

## Phase 6 — Memory

`app/services/memory.py`. Four independent pieces, tuned by module constants
(`SLIDING_WINDOW = 20`, `SUMMARIZE_THRESHOLD = 30`, `FACT_EXTRACTION_EVERY = 6`,
`NUDGE_AFTER = 3`).

**Sliding window** — `load_recent_messages(db, conversation_id, limit)`: select ordered by
`id DESC`, limit, then reverse in Python. Ordering descending in SQL and reversing in
Python is the only way to get "the last N in chronological order" in one query.

**Summarization** — `maybe_summarize(db, llm, conversation)`:

```
total = count(messages)
if total <= SUMMARIZE_THRESHOLD: return False
cutoff = total - SLIDING_WINDOW          # everything before this left the window
if cutoff <= conversation.summarized_upto: return False      # C14
fold messages[summarized_upto : cutoff] into the running summary via llm.complete
conversation.summary = ...; conversation.summarized_upto = cutoff
```

**Fact extraction** — `maybe_extract_facts(db, llm, conversation)`: runs when the user
message count is an exact multiple of `FACT_EXTRACTION_EVERY`. Send the known facts plus
the last N user messages, ask for a JSON array of short strings, parse tolerantly
**(C9)**, and insert only case-insensitively new ones.

**Question nudge** — `needs_question_nudge(messages)`: walk persona messages, reset a
counter on any `"?"`, increment otherwise; return `counter >= NUDGE_AFTER`.

Define a `HasRoleContent` `Protocol` for the message shape so this module can be tested
with plain objects and reused by Phase 8 without importing the ORM.

**Verify:** no summary below the threshold; exactly one summarization pass for a given
cutoff; facts extracted only on the Nth user message; duplicate facts ignored.

---

## Phase 7 — Voice fingerprint

**The problem:** `speaking_style` is prose a human wrote *about* the persona. "Mostly
lowercase, casual" is an adjective, and models drift away from adjectives within a few
turns. Numbers are much stickier.

**The fix:** measure the same properties *from `sample_messages`* and state them as
targets. "Median 7 words" beats "keeps it short" every time.

Create two modules.

### `app/services/text_analysis.py`

Zero-dependency primitives, shared by everything downstream. It runs on every turn, so
keep it cheap.

- `words(text)`, `word_count(text)`, `content_words(text)` (drops stopwords, chat markers,
  and anything ≤ 3 chars)
- `has_emoji`, `starts_lowercase`, `ends_with_terminal_punctuation`, `is_question`
- `intensity(text)` — exclamation marks + ALL-CAPS words + elongated runs + emoji
- `overlap(text, terms)` — relevance scoring
- `dedupe(items)` — order-preserving, case-insensitive
- `listed_terms(text)` — **see below**
- Constants: `STOPWORDS`, `CHAT_MARKERS` (lol, ngl, omg, fr, tbh, bruh, …)

`listed_terms` extracts words the author called out in quotes or parentheses:

```python
_QUOTED_RE = re.compile(r"'([^'\s]{1,20})'|\"([^\"\s]{1,20})\"|\(([^)]{1,60})\)")
```

Single-quoted runs must contain **no whitespace**, or an apostrophe in "she's joking"
opens a false quote and swallows the rest of the sentence. Parenthesised asides are capped
at 6 words so prose parentheses are ignored.

### `app/services/persona_voice.py`

```python
@dataclass(frozen=True)
class VoiceProfile:
    median_words: int
    lowercase_start_ratio: float
    terminal_punctuation_ratio: float
    emoji_ratio: float
    signature_words: tuple[str, ...]
    sample_count: int

@lru_cache(maxsize=256)
def profile_voice(samples: tuple[str, ...], speaking_style: str = "") -> VoiceProfile
```

Cache it — the inputs are immutable persona data. Pass a **tuple**, not a list.

**Signature words** are the hard part. Three sources, strongest first:

1. **Declared and demonstrated** — terms from `listed_terms(speaking_style)` that actually
   appear in a sample. This is the only source that can catch non-English markers
   (`wallahi`, `koselig`, `ayyo`) or slang longer than five characters (`bestie`).
   Requiring a sample means a tic the author claimed but never showed is *dropped*, not
   asserted to the model as fact.
2. Known `CHAT_MARKERS` present in the samples.
3. Short (≤ 5 char) non-stopword tokens repeated across ≥ 2 samples.

> Frequency alone does not work. Long repeated words are almost always subject matter
> ("illustration", "coffee"), not voice. A marker list alone only finds English. Skipping
> source 1 leaves any non-English persona with an empty or wrong fingerprint — which looks
> fine in code review and is obvious the moment you read the generated prompt.

`describe_voice(profile) -> list[str]` renders the measurements as instructions:
*"Median message length: 7 words."*, *"You almost always start a message in lowercase."*,
*"You usually leave the end of a message unpunctuated."*, *"You use emoji sparingly."*,
*"Words that are recognisably yours: … Use them because they're yours, not on a
schedule."*

Also add `rank_by_relevance(items, context)` (stable sort by overlap; identity when
context is empty) and `relevant_to(items, context, limit)` (only genuine hits, possibly
none).

Add a `# VOICE FINGERPRINT` section to the prompt after `# HOW YOU TEXT`. Expose the
rendered lines as a `voice_profile` computed field on `PersonaOut`, so a persona author
can see what their samples actually taught the model.

**Verify:** a lowercase/emoji persona and a formal/punctuated persona produce different
ratios; a declared tic absent from the samples is dropped; a long topic word never becomes
a signature word.

---

## Phase 8 — Conversation signals

`app/services/conversation_state.py`. The persona row says who the character *is*; these
say what is happening *right now*. Recomputed every turn.

```python
@dataclass(frozen=True)
class ConversationSignals:
    turn: int
    is_opening: bool
    register: str            # clipped | casual | expansive
    energy: str              # low | steady | high
    user_uses_emoji: bool
    user_lowercase: bool
    intent: str              # venting | news | planning | question | greeting | continuing
    depth: str               # surface | personal
    open_question: bool
    should_ask_question: bool
    question_pressure: bool
    live_topics: tuple[str, ...]
    recent_openers: tuple[str, ...]
    overused_phrases: tuple[str, ...]
    relevant_interests: tuple[str, ...]
    relevant_opinions: tuple[str, ...]
```

`read_conversation(history, user_text, persona) -> ConversationSignals`.

**Intent** — keyword sets checked **most-specific first**: venting, then news, then
planning, then question, then greeting, then continuing. Order matters: someone venting in
the form of a question is venting, and answering the literal question misses the point.
Track `open_question` separately so a real question is never dropped.

**Register** — mean word count over the last 5 user messages: ≤ 6 clipped, ≤ 22 casual,
else expansive. This is what makes the persona mirror the user instead of always writing
the same length.

**Energy** — from `intensity()`: ≥ 2 high; 0 with ≤ 3 words low; else steady.

**Live topics** — content words appearing in **≥ 2** of the last 8 messages. Count distinct
messages, not occurrences, so one rambling message cannot invent a topic.

**Relevant interests / opinions** — `relevant_to(...)` against the live topics. When
nothing matches, return nothing. Do not fall back to "pick the first two" — a forced
callback is exactly the tell you are trying to eliminate.

**Anti-repetition** — the two biggest giveaways that a reply was generated:

- `recent_openers` — first two words of the last 3 persona replies, banned for this turn.
- `overused_phrases` — signature words used ≥ 3 times in the last 8 persona replies. A
  catchphrase is characterful the first time and grating the fourth.

**Question pressure** — if the persona asked something in each of its last two replies,
set `question_pressure` and suppress `should_ask_question`. Curiosity and interrogation
are the same behaviour at different rates.

Every heuristic obeys **C16**: undetected means omitted.

Now extend the prompt builder with a `# READING THE ROOM` section rendering these signals
as obligations, and a `# THIS TURN` reasoning brief:

```
1. What did they literally say, and what's the feeling underneath it?
2. What do you already know about them that makes your reply specific to *them*?
3. What would {name} actually feel about this — agreement, pushback, a joke, worry?
4. What's the shortest message that lands that?
Then send only the message itself. No preamble, no narration.
```

Map each intent to an obligation, not a label — *"They're venting. Sit with it before you
fix anything — no advice unless they ask, no silver linings."*

Wire `read_conversation` into `ChatService.stream_turn` and drop the standalone nudge call
(it now lives in `should_ask_question`).

**Verify:** a clipped user produces "One line back"; venting produces "no advice unless
they ask"; a repeated opener appears in a "Do NOT open with" line; an unrelated
conversation surfaces no interests, opinions, or topics.

---

## Phase 9 — Prompt-cache split

Convert the builder to emit blocks:

```python
def build_system_blocks(persona, user_facts, summary, nudge=False, signals=None):
    return [
        {"type": "text",
         "text": "\n\n".join(_stable_sections(persona)),
         "cache_control": {"type": "ephemeral"}},        # C3
        {"type": "text",
         "text": "\n\n".join(_turn_sections(persona, user_facts, summary, nudge, signals))},
    ]
```

**Stable core:** identity, who you are, how you text, voice fingerprint, few-shot,
habits, hard rules.
**Volatile tail:** known facts, summary, reading the room, this turn, nudge.

Keep `build_system_prompt()` as a thin wrapper joining the block texts — useful for tests
and for callers that do not need caching.

The volatile tail sits last, which is also where it is most salient. Caching and
prompt effectiveness happen to want the same layout here.

**Write this test — it is the one that protects C1:**

```python
def test_persona_core_is_byte_identical_across_turns():
    early = build_system_blocks(persona, [], None)
    later = build_system_blocks(persona, ["works in fintech"], "They talked about the exam.",
                                signals=read_conversation(history, "WHAT!!", persona))
    assert early[0]["text"] == later[0]["text"]
    assert early[1]["text"] != later[1]["text"]
```

Without it, someone will eventually add a turn-dependent line to the core and silently
disable caching for the whole project.

**Verify:** two blocks; breakpoint only on the first; facts and summary appear only in the
second; Groq still receives one flattened system message.

---

## Phase 10 — Frontend and seed cast

**Frontend** — one self-contained `app/static/index.html`, mounted with `StaticFiles` and
served at `/`. Persona dropdown from `GET /personas`, `POST /conversations` on selection,
then `POST /chat/{id}` read incrementally:

```js
const reader = res.body.getReader();          // not EventSource — this is a POST
const decoder = new TextDecoder();
// append each decoded chunk to a buffer, split on "\n", keep the trailing partial
// line in the buffer, and JSON.parse every complete line starting with "data: "
```

`EventSource` only does GET, so an SSE-shaped POST response must be read from the body
stream manually. Keep the unterminated tail in the buffer between reads — chunk
boundaries fall mid-line often enough that dropping it corrupts roughly one token per
reply.

Give the header a **Delete** button, enabled only when a persona is selected, opening a
confirmation that names the persona and quotes its `conversation_count` ("also deletes 3
conversations and every message in them. This cannot be undone."). Focus *Cancel*, not
*Delete* — a destructive action should not be one stray Enter away. On success, clear the
chat, disable the composer, reload the list, and say what happened. Escape the persona
name before putting it in `innerHTML`; names are user input.

**Seed cast** — `scripts/seed.py`, idempotent by persona name. Spread the personas across
every axis the fingerprint measures: median length from ~3 words to ~15, some capitalising
and punctuating and some not, some using emoji and some not, and distinct signature words.
Six near-identical twenty-somethings look like variety in the source and read as one voice
in the chat window.

Guard it with a test asserting every seeded persona validates, has at least one signature
word, and that no two share a fingerprint tuple.

---

## Phase 11 — Authentication and ownership

Five files, split by what each is allowed to touch. The split is the point: it is what
keeps the two decisions that actually matter — how a password is stored, what a token
asserts — in one small auditable place instead of spread across routers.

| File | Contains | May import |
|---|---|---|
| `app/auth/security.py` | `hash_password`, `verify_password`, `create_access_token`, `decode_access_token` | config only — **no DB, no request** |
| `app/auth/dependencies.py` | `get_token_claims`, `get_current_user`, `require_admin`, the `CurrentUser` alias | security, auth_service, database |
| `app/auth/rate_limit.py` | sliding-window attempt counter | nothing |
| `app/services/auth_service.py` | every `User` / `RevokedToken` query; raises domain errors, never `HTTPException` | security, models, schemas |
| `app/routers/auth.py` | register / login / token / me / logout | all of the above |

**Models.** `User(id, email, username, hashed_password, is_active, is_admin, created_at,
last_login_at)` with unique indexes on `email` and `username`, both stored lower-cased so
those indexes are case-insensitive on SQLite and Postgres alike without a functional index.
`RevokedToken(jti, user_id, expires_at, revoked_at)`. Add `Conversation.user_id`
(**NOT NULL**, FK cascade) and `Persona.created_by` (nullable — unowned means seeded).

**The gate is a dependency, not middleware.** A route becomes protected by naming
`user: CurrentUser` in its signature. Middleware would need a path list kept in sync with
the routers by hand, and the failure mode of that list is a silently public endpoint.
Anything without the dependency is public on purpose — here, only `/` and `/static/*`.

Non-obvious constraints, each of which is a real vulnerability if skipped:

- **Pin the algorithm on decode.** `jwt.decode(..., algorithms=[ONE_ALGORITHM])`. Letting
  the token's own header choose is `alg: none` and HS256/RS256 confusion.
- **Require `typ == "access"`.** Otherwise a refresh or password-reset token you add later
  is replayable as an API credential today.
- **Enforce bcrypt's 72-byte limit in the schema.** Bcrypt hashes the first 72 bytes and
  *silently ignores the rest*, so without the check a long passphrase and any variation of
  its tail are the same password. Measure bytes, not characters — one emoji is four.
- **One answer for every bad credential.** Wrong password, no such account and disabled
  account all return the same 401 body. Also verify against a dummy hash on the
  no-such-account path, or response time answers "is this email registered?" even though
  the message does not.
- **Re-read the user row per request.** A valid signature is not enough; `is_active` and
  `is_admin` must come from the database or revoking access waits for token expiry.
- **`404`, not `403`, for another user's conversation.** A 403 confirms the ID exists,
  which turns ID guessing into conversation enumeration. Reach conversations *only* through
  one helper that filters on `user_id` — per-endpoint checks are how one gets forgotten.
- **Logout needs both halves.** Client-side removal ends the session for an honest client;
  the `jti` denylist is what stops a token already copied elsewhere. Purge rows past
  `expires_at` while you are writing to the table, or it grows one row per logout forever.
- **Refuse to boot on a default secret.** Required in production, random-per-process in dev
  with a warning. Rotating it logs everyone out — the lever to pull if a token leaks.
- **Throttle the credential endpoints.** Bcrypt makes one guess expensive; only a rate
  limit makes ten thousand impossible. Key it on client + identifier so one attacker
  spraying accounts is caught and a shared NAT does not lock out everyone behind it. Count
  failures only, so a busy legitimate user is never throttled.

**Frontend.** One `app/static/auth.js` owns the token: storage, the `authFetch` wrapper,
and a single `onUnauthorized` hook. No other file reads storage or sets a header, so
session loss is handled in one place instead of at every call site. `localStorage` is the
honest trade-off to state in a comment: an XSS can read the token, which an httpOnly cookie
would prevent at the cost of needing CSRF defences. Gate the UI on `GET /auth/me` rather
than on "a token exists" — only the server knows whether it is still accepted.

**Verify:** anonymous requests to every chat endpoint return 401; a forged, expired,
wrong-issuer or wrong-`typ` token returns 401; a token still works after another user logs
out and stops working after *its own* logout; user B gets 404 for user A's conversation and
403 for user A's persona; deactivating an account takes effect on the next request.

---

## 5. Test strategy

Roughly 160 tests across:

| File | Covers |
|---|---|
| `test_auth.py` | Registration policy, login, token validation, revocation, cross-user isolation |
| `test_personas.py` | CRUD, validation, normalization, `voice_profile` |
| `test_chat.py` | SSE shape, persistence, history threading, cache blocks, in-character fallback |
| `test_memory.py` | Window, summarization idempotence, fact dedupe, nudge |
| `test_prompt_builder.py` | Static sections present and populated |
| `test_prompt_adaptation.py` | Signals reaching the prompt, cache invariant, anti-repetition |
| `test_conversation_state.py` | Each signal in isolation |
| `test_persona_voice.py` | Measurements, signature-word sources |
| `test_seed_personas.py` | Cast stays valid and distinct |

Test the *contract*, not the wording: assert that "no advice unless they ask" appears, not
that a whole paragraph matches. Prompt copy gets tuned constantly; the obligation it
encodes should not.

Never call a real LLM in tests. `MockLLMClient` everywhere; `LLM_PROVIDER=mock` gives the
same offline mode for manual demos.

Once Phase 11 lands, make the shared `client` fixture **authenticated** and add a separate
`anon_client`. Every existing test then keeps working unchanged, and the anonymous cases
become explicit rather than accidental. Set `BCRYPT_ROUNDS=4` and a fixed `JWT_SECRET_KEY`
in `conftest.py` *before* anything imports `app.config` — `app.database` resolves settings
at import time, and the work factor is what makes real hashing slow enough to notice across
a whole suite.

---

## 6. Failure modes to check before calling it done

| Symptom | Cause |
|---|---|
| Every turn bills full input tokens | Turn-dependent content in the stable core (C1) |
| `cache_read_input_tokens` always 0 | Core below the model's minimum cacheable prefix (C4) — expected for thin personas |
| 400 on every chat request | `temperature` sent to a model that rejects it (C5) |
| 400 "first message must be user" | Sliding window started on a persona reply (C6) |
| Duplicated text mid-reply | Retried a stream after partial output (C8) |
| Messages display out of order | Ordered by timestamp or UUID instead of integer PK (C10) |
| Summaries and facts never appear | Maintenance task garbage-collected (C11) or using a closed session (C12) |
| Whole reply arrives at once | Missing `X-Accel-Buffering: no`, or a proxy buffering |
| Persona repeats its opener every turn | Phase 8 not wired into the prompt |
| Persona's signature words are wrong or empty | Only implemented sources 2–3 in Phase 7 |
| Persona sounds like a friendly assistant | The banned-phrase list in `# HARD RULES` is missing |
| `no such column: conversations.user_id` | `create_all` added the new *tables* but cannot alter an existing one — the database predates Phase 11 |
| Everyone is logged out after every restart | `JWT_SECRET_KEY` unset, so a random dev key is minted per process |
| A long passphrase works with the wrong tail | Bcrypt's 72-byte truncation, not enforced in the schema |
| An endpoint is reachable without a token | It never named the `CurrentUser` dependency — there is no global default |

---

## 7. Extending it

- **New provider** — implement `stream` + `complete`, flatten the system prompt if the
  provider has no block support, register in `build_llm_client`.
- **Postgres** — `DB_URL=postgresql+asyncpg://…` and `pip install asyncpg`. Nothing in the
  code is SQLite-specific.
- **Migrations** — `create_all` on startup is dev-only. Add Alembic before adding any
  column to `personas`; the JSON columns make schema drift easy to miss.
  `scripts/migrate_add_auth.py` exists only because Phase 11 landed without it.
- **Refresh tokens** — the access token is currently the whole session, so its lifetime
  trades security against re-login friction. Add a long-lived refresh token in an httpOnly
  cookie and cut the access token to ~15 minutes; reuse `typ` to keep the two apart, which
  `decode_access_token` already enforces.
- **Shared rate limiting** — `InMemoryRateLimiter` counts in one process. Swap in a
  Redis-backed object with the same `check` / `record_failure` / `reset` methods; nothing
  else changes.
- **New signal** — add a field to `ConversationSignals`, detect it conservatively in
  `read_conversation`, render it in `_reading_the_room`, and test the detector in
  isolation before testing the rendering.
