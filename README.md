# Human Persona Chatbot

A FastAPI application that takes structured information about a real person and chats **as** that person — matching their personality, texting style, opinions, and conversation habits, including naturally asking follow-up questions like a real human would.

Stack: **Python 3.12 · FastAPI · Pydantic v2 · async SQLAlchemy 2.0 (SQLite/aiosqlite → Postgres/asyncpg) · JWT auth (PyJWT + bcrypt) · Anthropic Claude API · SSE streaming · Docker · pytest**

> Rebuilding this from scratch, or handing it to a coding agent? See **[BUILD_GUIDE.md](BUILD_GUIDE.md)** — an ordered, phase-by-phase specification with the non-obvious constraints stated up front and a verification step per phase.

---

## Quick start

```bash
# 1. Install
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Configure
cp .env.example .env       # then put your Anthropic API key in LLM_API_KEY
# no key? set LLM_PROVIDER=mock to run fully offline with canned replies

# 3. Set a token signing secret (optional in dev, required in production)
python -c "import secrets; print('JWT_SECRET_KEY=' + secrets.token_urlsafe(64))" >> .env

# 4. Seed the example personas (safe to re-run — skips ones that exist)
python -m scripts.seed

# 5. Run
uvicorn app.main:app --reload
```

Open **http://localhost:8000** — **create an account**, then pick a persona from the dropdown and start chatting. Create personas with **+ Create persona**, and remove them with **Delete** (which also removes every conversation with them, so the dialog says how many). API docs at `/docs`, where the **Authorize** button takes the same credentials.

> **Upgrading a database created before authentication existed?** `create_all` adds new tables but never alters existing ones, so `conversations.user_id` will be missing and every chat query will fail. Run `python -m scripts.migrate_add_auth --email you@example.com --username you` once: it adds the columns, creates the account, and hands your existing conversations to it. A throwaway dev database can just be deleted instead.

### The seeded cast

Six personas chosen to sit far apart on every axis the voice fingerprint measures, so the difference between them survives into the prompt as numbers rather than adjectives:

| Persona | Age, where | Median msg | Writes like |
|---|---|---:|---|
| **Maya** | 27, Lisbon — barista / illustration student | 7 words | lowercase, no full stops, occasional emoji, *lol / ngl / fixe* |
| **Priya** | 31, Bangalore — backend engineer | 9 words | full capitalisation and punctuation, zero emoji, deadpan, *ayyo* |
| **Nour** | 24, Cairo → Berlin — medical student | 15 words | long run-ons split across texts, CAPS for emphasis, *ya3ni / habibi / wallahi* |
| **Tabby** | 19, Manchester — design student | 3 words | tiny bursts, heavy emoji, *bestie / obsessed / no bc* |
| **Ingrid** | 58, Bergen — retired teacher, potter | 10 words | complete sentences, dashes, no slang or emoji, *koselig / uff da* |
| **Yuki** | 29, Osaka → Vancouver — sound designer | 10 words | lowercase, ellipses, almost no exclamation marks, *hm / maji / eeh* |

`tests/test_seed_personas.py` asserts all six stay valid and measurably distinct, so a future edit can't quietly collapse two of them into the same voice.

### Docker

```bash
cp .env.example .env   # set LLM_API_KEY
docker compose up --build
```

### Tests

```bash
pytest
```

All tests run against an in-memory SQLite database with a mocked LLM — no API key or network needed.

---

## Authentication

Every endpoint except the login page itself requires a **JWT access token**. Register, log in, use the token as a bearer credential, and log out to revoke it:

```bash
# 1. Register. The FIRST account on a fresh database becomes the administrator.
curl -s -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "you@example.com", "username": "you", "password": "a-long-enough-passphrase"}'

# 2. Log in with either the email or the username
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"identifier": "you", "password": "a-long-enough-passphrase"}' | jq -r .access_token)

# 3. Use it on every other call
curl -s http://localhost:8000/personas -H "Authorization: Bearer $TOKEN"

# 4. Log out — the token stops working immediately, before its own expiry
curl -s -X POST http://localhost:8000/auth/logout -H "Authorization: Bearer $TOKEN"
```

**How it is built**

| Concern | Choice | Why |
|---|---|---|
| Password storage | `bcrypt`, work factor 12, per-password salt | Deliberately slow to verify; the salt kills rainbow tables. Used directly rather than via Passlib, which is unmaintained and breaks against bcrypt ≥ 4.1 |
| Password policy | ≥ 10 chars, ≤ 72 **bytes**, not a top-breach password, not your own username | Length-first, per NIST SP 800-63B. The byte ceiling is bcrypt's — over it, bcrypt silently ignores the tail |
| Token | HS256 JWT, 60 min, claims `sub / jti / typ / adm / iss / iat / nbf / exp` | Short-lived, so a leaked token has a small window |
| Decode | Algorithm pinned to one value, `iss` verified, `typ` must be `access`, all claims required | Closes `alg: none` and algorithm-confusion attacks; a non-access token can't be replayed as a credential |
| Logout | Server-side `jti` denylist **plus** client-side token removal | Dropping the token client-side is all an honest client needs; the denylist is what stops a token that was already copied elsewhere |
| Login errors | One message and status for wrong password, unknown account and disabled account — plus a dummy hash on the miss path | Neither the message nor the response time reveals which emails are registered |
| Brute force | Sliding-window throttle per client + identifier, 10 failures / 5 min → `429` with `Retry-After` | bcrypt makes each guess expensive; this makes many guesses impossible. **In-process only** — see `app/auth/rate_limit.py` |
| Revocation lag | The `User` row is re-read on every request | Deleting or deactivating an account takes effect on the next request, not at token expiry |
| Signing secret | Required in production; a random per-process key in dev, with a warning | The app refuses to boot on a default secret. Rotating it logs everyone out — the lever to pull if a token leaks |

**Data ownership.** Conversations belong to the user who started them: a request for someone else's conversation gets `404`, not `403`, so guessing IDs can't be used to discover that they exist. Personas are a **shared library** — any signed-in user can read one and chat with it, which is what makes the seeded cast usable by everyone — but only the author (or an admin) can edit or delete one, because deleting a persona cascades to every conversation with them, including other users'. Seeded personas have no author, so they are admin-only.

**Two things to know before this faces the internet.** The browser stores its token in `localStorage`, so an XSS on the page can read it — the mitigations here are the short lifetime, server-side revocation, and never rendering untrusted text as HTML; an httpOnly cookie plus CSRF protection is the stricter alternative. And the throttle counts in one process's memory, so behind *N* workers the real limit is *N* × the configured one; move it to Redis for a real cluster.

## curl walkthrough

Every call below needs `-H "Authorization: Bearer $TOKEN"` from the section above.

```bash
# 1. Create a persona (>=3 sample_messages required)
curl -s -X POST http://localhost:8000/personas \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Maya",
    "age": 27,
    "background": "Barista in Lisbon finishing an illustration degree.",
    "personality_traits": ["sarcastic", "warm"],
    "speaking_style": "lowercase, lots of lol, drops punctuation",
    "typical_length": "short, 1-2 sentences",
    "interests": ["indie games", "cats"],
    "opinions": {"early mornings": "crimes against humanity"},
    "sample_messages": [
      "ngl that movie broke me a little lol",
      "waaait you did WHAT",
      "coffee first, decisions later"
    ],
    "conversation_habits": "asks lots of questions, remembers small details",
    "languages": "English, Portuguese"
  }'
# -> {"id": "<PERSONA_ID>", ...}

# 2. Start a conversation
curl -s -X POST http://localhost:8000/conversations \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"persona_id": "<PERSONA_ID>"}'
# -> {"id": "<CONVERSATION_ID>", ...}

# 3. Chat (SSE stream)
curl -N -X POST http://localhost:8000/chat/<CONVERSATION_ID> \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "hey maya, long week?"}'
# data: {"type": "token", "text": "omg "}
# data: {"type": "token", "text": "the longest"}
# ...
# data: {"type": "done"}

# 4. History
curl -s http://localhost:8000/conversations/<CONVERSATION_ID>/messages \
  -H "Authorization: Bearer $TOKEN"
```

## API

**Auth** — the only endpoints reachable without a token:

| Method | Path | Description |
|---|---|---|
| `POST` | `/auth/register` | Create an account. `409` if the email or username is taken |
| `POST` | `/auth/login` | JSON `{identifier, password}` → access token. `identifier` is an email **or** username |
| `POST` | `/auth/token` | Same, as an OAuth2 password form — for `/docs` and generated clients |

**Everything else requires `Authorization: Bearer <token>`:**

| Method | Path | Description |
|---|---|---|
| `GET` | `/auth/me` | The current account; also the client's "is my token still good?" check |
| `POST` | `/auth/logout` | Revoke the current token server-side |
| `POST` | `/personas` | Create persona (validates ≥3 sample messages); you become its author |
| `GET` | `/personas` | List personas — the shared library, readable by any signed-in user |
| `GET` | `/personas/{id}` | Persona detail |
| `PUT` | `/personas/{id}` | Partial update — **author or admin only** (`403` otherwise) |
| `DELETE` | `/personas/{id}` | Delete — **author or admin only**; cascades to every conversation and message |
| `POST` | `/conversations` | Start a conversation `{persona_id}`, owned by you |
| `GET` | `/conversations/{id}/messages` | Full message history — **your conversations only** (`404` otherwise) |
| `POST` | `/chat/{conversation_id}` | `{message}` → SSE stream of the persona's reply |
| `GET` | `/voice/config` | Which speech engines the browser should use, and its timings |
| `GET` | `/` | Chat UI — public, because it is the page that renders the login form |

SSE events: `{"type": "token", "text": "..."}` per chunk, then `{"type": "done"}`.

Auth failures: `401` with `WWW-Authenticate: Bearer` for a missing, malformed, expired or revoked token; `403` for a token that is valid but not allowed to do this (deactivated account, someone else's persona); `429` with `Retry-After` when throttled.

## How it works

**Prompt building** (`app/services/prompt_builder.py`) — the system prompt is two blocks:

1. A **stable persona core**, byte-identical on every turn: identity lock ("you are NOT an AI, never break character"), who you are (background/traits/interests/opinions), how you text, the measured voice fingerprint, few-shot examples from `sample_messages` ("match this voice exactly"), conversation habits, and hard rules (including a list of banned support-bot phrases). It carries a `cache_control` breakpoint, so on Anthropic it's a prompt-cache read after the first turn.
2. A **volatile tail**, rebuilt every turn: known facts, the running summary, "reading the room" (live conversation signals), a short reasoning brief, and the nudge if it applies.

Nothing turn-specific may leak into the core — one changed byte there and the whole prompt is re-billed. `tests/test_prompt_adaptation.py` asserts that.

**Voice fingerprint** (`app/services/persona_voice.py`) — `speaking_style` is prose a human wrote *about* the persona; the fingerprint is the same information measured *from the samples themselves* ("median 7 words", "almost always starts lowercase", "words that are yours: ngl, omg, wait"). Concrete targets are much harder to drift away from than adjectives. It's derived from immutable persona data, so it's cached and lives in the stable core. `GET /personas/{id}` returns it as `voice_profile`, so whoever authors a persona can see what their samples actually taught it.

> **Authoring tip — list verbal tics in quotes or parentheses.** Signature-word detection reads terms the author called out in `speaking_style` (`uses 'lol', 'ngl'`, `drops in Arabic (ya3ni, habibi, wallahi)`) and keeps the ones a sample message actually demonstrates. Without that, only English chat markers and short repeats are detectable — a persona whose voice runs on `wallahi`, `koselig`, or `bestie` gets nothing. A tic you declare but never demonstrate is silently dropped rather than asserted to the model, so check `voice_profile` after creating a persona and fix the *samples* if a word you expected is missing.

**Reading the room** (`app/services/conversation_state.py`) — recomputed every turn from the sliding window plus the incoming message:

- **Intent** — venting / news / planning / question / greeting / continuing, checked most-specific first (someone venting in the form of a question is venting, and answering the literal question misses the point). Each maps to an obligation: *"They're venting. Sit with it before you fix anything."*
- **Register and energy** — mean word count over the last 5 user messages picks clipped / casual / expansive, so the persona mirrors how much the user is typing instead of always writing the same length. Shouting, elongation, and emoji set the energy.
- **Live threads** — content words appearing in 2+ recent messages. One rambling message can't invent a topic.
- **Contextual selection** — which of the persona's own interests and opinions actually touch what's being discussed. When nothing matches, nothing is surfaced rather than something forced.
- **Anti-repetition** — the openers of the persona's last 3 replies are banned for the turn, and any verbal tic used 3+ times in the last 8 replies is rationed. A catchphrase is characterful the first time and grating the fourth.
- **Question pressure** — if the persona asked something in each of its last two replies, it's told to let the user lead (and the nudge is suppressed).

All of it is heuristic and deliberately conservative: a signal that isn't confidently detected is left out, because a wrong hint is worse than no hint.

**Memory** (`app/services/memory.py`):

- **Sliding window** — the last 20 messages are sent verbatim as chat history.
- **Summarization** — once a conversation exceeds 30 messages, everything that fell out of the window is merged into `Conversation.summary` by an LLM call ("update this running summary").
- **Fact extraction** — after every 6 user messages, the LLM extracts lasting facts about the user ("has an exam on Friday") as a JSON list; new ones are stored as `UserFact` rows and injected into future prompts.
- **Question nudge** — if the persona has gone 3+ replies without asking a question, a one-turn-only nudge is appended to the system prompt.

**Chat turn** (`app/services/chat_service.py`) — load persona/history/facts/summary → read the live conversation → build prompt → stream via SSE while accumulating → persist both messages → fire-and-forget (`asyncio.create_task`) the summarization/fact-extraction checks in a fresh DB session.

**LLM abstraction** (`app/services/llm_client.py`) — everything goes through the `LLMClient` interface (`stream()` + `complete()`). `system` is either a plain string or a list of text blocks with a `cache_control` breakpoint; Anthropic gets the blocks verbatim, everything else flattens them back to text via `flatten_system()`. `AnthropicLLMClient` is the default; `BedrockAnthropicLLMClient` runs Claude via Amazon Bedrock; `MockLLMClient` runs offline. Adding OpenAI/Ollama = implement two methods and register in `build_llm_client`. Transient errors are retried once; if streaming still fails, the bot replies in character: *"ugh my phone is acting up, say that again?"*.

**Voice** (`app/static/voice/`) — talk to the persona and hear it reply, in the browser, with no keys and no audio leaving the machine (Web Speech API). Three controls in the header (voice on/off, replay, hands-free) plus a mic beside the input; `Ctrl+M` toggles the mic, `Ctrl+Shift+M` toggles spoken replies, `Esc` interrupts.

Two design points carry the feature:

- **The chat and the voice layer don't know each other.** `initVoice()` takes four callbacks (read the draft, write the draft, send, show a note) and the nodes to render into. `index.html` calls five lifecycle methods — `setChatReady`, `handleUserMessageSent`, `handleReplyToken`, `handleReplyComplete`, `handleReplyError` — at points where it was already doing that work. Nothing in the original chat flow moved, and deleting the folder plus those calls restores the previous UI exactly.
- **Engines are adapters behind one contract** (`engines/contract.js`). Policy — silence thresholds, retry/backoff, barge-in, auto-send — lives in `controller.js` and is expressed only in terms of that contract, so Deepgram, ElevenLabs, Whisper, Azure or an OpenAI Realtime session is a new file in `engines/` plus `VOICE_STT_ENGINE=...`. No UI change, no policy change. Unregistered or browser-unsupported engines fall back to whatever does work, and a browser with neither gets its voice controls hidden and a plain typing experience.

Speech output starts on the **first finished sentence** rather than the last token, so time-to-first-audio is a sentence rather than a whole generation. Recognition state is a guarded machine (`state.js`) in which `listening → speaking` is not a legal move — which is what keeps the synthesiser from talking into an open microphone during a hands-free conversation.

### Using Amazon Bedrock

```env
LLM_PROVIDER=bedrock
AWS_BEARER_TOKEN_BEDROCK=<your Bedrock API key>
AWS_REGION=us-east-1
MODEL_NAME=claude-opus-4-8    # the "anthropic." Bedrock prefix is added automatically
```

The Bedrock API key is sent as a bearer token via the SDK's `AsyncAnthropicBedrockMantle` client (Messages-API Bedrock endpoint). Note that **model access must be enabled per region in the AWS Bedrock console** (Bedrock → Model access) — until it is, requests return 403 "not available for this account" and the bot answers with its in-character fallback.

## Decisions & notes

- **The persona core is cached, the turn is not.** Anthropic's prompt cache is a prefix match, so the split is load-bearing rather than cosmetic: anything turn-specific in the first block invalidates the entire prompt every turn. Note the cache only engages once the core clears the model's minimum cacheable prefix (512–4096 tokens depending on the model) — a thin persona simply won't cache, at no extra cost.
- **Model default is `claude-opus-4-8`.** Current Claude models (Opus 5, Opus 4.7/4.8, Sonnet 5, Fable 5) **reject sampling parameters** (`temperature` returns a 400), so the Anthropic client automatically omits `LLM_TEMPERATURE` for those models — "humanness" comes from the prompt instead. The temperature setting still applies if you point `MODEL_NAME` at an older model.
- **Postgres swap is one line**: `DB_URL=postgresql+asyncpg://user:pass@host:5432/chatbot` (plus `pip install asyncpg`). Everything uses async SQLAlchemy 2.0 with no SQLite-specific features.
- **`Conversation.summarized_upto`** (not in the original field list) tracks how many messages are already folded into the summary, so the summarizer only processes *new* messages that fell out of the window instead of re-summarizing the whole backlog on every turn past 30.
- **Messages/facts use integer autoincrement PKs** (personas/conversations use UUIDs) so ordering is stable even when many messages land in the same second.
- Tables are created with `create_all` on startup — fine for dev; introduce Alembic migrations before real production use. `create_all` **never alters an existing table**, which is why adding auth needed `scripts/migrate_add_auth.py` for databases that predate it.
- **Registration returns no token.** The client logs in immediately afterwards, so exactly one code path issues credentials — worth the extra round trip to keep the audit surface at one function.
- **`is_admin` is read from the database, not from the token's `adm` claim.** The claim is a hint that saves a query on the common path; anything that authorizes a destructive action re-reads the row, so demoting an admin is effective on their next request instead of at token expiry.
- **The first account registered on an empty `users` table becomes the administrator.** A single-tenant deployment then needs no bootstrap script, and because the rule is "the table was empty", every later signup is an ordinary user.
- Fire-and-forget maintenance tasks are tracked in `chat_service.BACKGROUND_TASKS` so tests (and shutdown hooks, if you add them) can await them deterministically.
- The sliding window is trimmed so the first message sent to the LLM is always a user message (an API requirement when the window starts mid-conversation on a persona reply).
- `LLM_PROVIDER=mock` gives a fully offline mode for demos/dev; tests always use it.

## Project layout

```
app/
  main.py            # app factory, lifespan (DB init + LLM client)
  config.py          # pydantic-settings (LLM_API_KEY, JWT_SECRET_KEY, DB_URL, ...)
  database.py        # async engine, session dependency
  models/            # Persona, Conversation, Message, UserFact, User, RevokedToken
  schemas/           # Pydantic v2 request/response models (auth.py = the password policy)
  auth/              # authentication utilities
    security.py           # password hashing + JWT encode/decode (no DB, no request)
    dependencies.py       # get_current_user / CurrentUser / AdminUser — the one gate
    rate_limit.py         # sliding-window throttle for the credential endpoints
  routers/           # auth.py (register/login/me/logout), personas.py, chat.py, voice.py
  services/
    auth_service.py       # all User / RevokedToken database operations
    llm_client.py         # LLMClient interface + Anthropic/Groq/Mock implementations
    prompt_builder.py     # system prompt: cacheable persona core + per-turn tail
    persona_voice.py      # voice fingerprint measured from sample_messages
    conversation_state.py # per-turn signals: intent, register, threads, repetition
    text_analysis.py      # shared text primitives (tokens, emoji, intensity)
    memory.py             # sliding window, summarization, facts, nudge
    chat_service.py       # orchestrates a chat turn
  static/index.html  # WhatsApp-style chat UI + login/register gate (no framework)
  static/auth.js     # token storage, authFetch, login/register/logout
  static/voice/      # voice interaction (talk to the persona, hear it reply)
    index.js              # initVoice() — the only thing index.html imports
    controller.js         # all policy: silence, retry, barge-in, hands-free
    state.js              # idle/listening/processing/speaking/error machine
    ui.js                 # buttons + status bar, ARIA, keyboard shortcuts
    text.js               # speech sanitising + streamed sentence splitting
    errors.js             # one error vocabulary for every engine
    engines/              # swappable adapters (contract.js documents the seam)
scripts/seed.py       # six example personas (idempotent by name)
scripts/migrate_add_auth.py  # one-shot upgrade for a pre-auth database
tests/               # pytest + httpx AsyncClient, in-memory DB, mocked LLM
```
