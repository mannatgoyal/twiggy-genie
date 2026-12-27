# Twiggy Genie

Zero-trust, allergen-safe conversational food ordering assistant built for **India AI Open Round 2**.

## Overview & Architecture

Instead of relying on unreliable native LLM tool calling from small local models, Twiggy Genie enforces a strict deterministic pipeline:

1. **Structured JSON extraction** (`LLMProvider` — local Ollama `qwen3:4b` in development, hosted `openai_compat` in production)
2. **Strict Pydantic validation** (`extra="forbid"`, canonical enums, single bounded repair retry)
3. **Deterministic Python intent router** (profile/utterance constraint fusion, ambiguity handling, context reconciliation)
4. **JWT-authenticated FastMCP server (`/mcp`)** exposing **9 commerce tools**:
   `search_restaurants`, `get_menu`, `add_to_cart`, `swap_cart_item`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
   *(The original 8 tools remain backward-compatible; `swap_cart_item` was added in Phase C so conversational swaps execute atomically inside one PostgreSQL transaction.)*
5. **Template-first grounded response generator** (zero leaked tokens or raw merchant instructions)
6. **Authenticated SSE chat streaming (`POST /api/v1/chat/stream`)** emitting live progress `status` events, redacted `tool_start`/`tool_result` events, and progressive chunked deterministic response text *(explicitly **not** raw LLM token streaming)* alongside the backward-compatible synchronous `POST /api/v1/chat`
7. **React 18 + Vite + TypeScript + Tailwind SPA** authenticating strictly via `HttpOnly; SameSite=Lax` cookie with pure-ASGI Origin/Referer CSRF protection, calling only `/api/v1/*`, with a **persistent live cart panel** (`LiveCartPanel.tsx`) beside Genie Chat (`xl+` 3-column; `<xl` collapsible bar/drawer)

Full architectural specification: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Security Highlights

- Per-user Argon2id password hashing + signed JWT auth (`Authorization: Bearer` for API/MCP; `HttpOnly; SameSite=Lax; Secure` cookie for browser SPA — no JWT in `sessionStorage`/`localStorage`)
- Strict `Origin`/`Referer` CSRF protection on cookie-authenticated state-changing REST requests (`403 CSRF_ORIGIN_DENIED`); strict Bearer precedence for external clients
- All 9 `/mcp` tools strictly require Bearer JWT (no cookie fallback on `/mcp`)
- User isolation enforced on every resource (`404` on foreign IDs; `user_id` rejected in request/tool inputs)
- Fail-closed diet & allergen validation in PostgreSQL/Python (never delegated to the LLM)
- Untrusted merchant descriptions isolated as `untrusted_description` and excluded from extraction prompts
- Cryptographically hashed, 5-minute expiring, single-use, cart-hash-bound `confirmation_id`
- Automatic preview invalidation on any cart mutation (including atomic `swap_cart_item`)
- Explicit second confirmation gate for orders above ₹2,000; over SSE, `message_complete` is sent with `more_body=True`, `high_value_warned_preview_id` is committed strictly before the closing EOF frame (`more_body=False`), and `SQLAlchemyError` rolls back fail-closed with redacted structured logging
- Stream-generation guards (`streamGenRef`) + abort on conversation switch / `+ New Chat` prevent stale stream callbacks from leaking into another conversation; `ConfirmationCard` controls (including the high-value checkbox) remain locked until stream EOF and while submitting
- Persistent, idempotent, concurrency-safe order lifecycle: `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (`CANCELLED` terminal in `PLACED`/`ACCEPTED`)
- Single-process auth rate limiting (`429 RATE_LIMITED`), CORS allowlist, security headers, and configurable MCP DNS-rebinding host allowlist

## Local Setup

### Prerequisites
- Python 3.12+ (tested on 3.13.0)
- Node.js 20+ *(note: automated `chrome-devtools-mcp` walkthrough requires Node ≥ 20.19.0 LTS)*
- Docker Desktop (PostgreSQL 16)
- Ollama with `qwen3:4b` (for local live chat and evaluation)

### 1. Configure Environment & Start PostgreSQL 16
Copy [`.env.example`](.env.example) to `.env` and set a strong `JWT_SECRET` (≥ 32 characters in production).
```powershell
Copy-Item .env.example .env
docker compose up -d postgres
```

### 2. Run Migrations & Seed Dataset
```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m alembic upgrade head
Set-Location ..
.venv\Scripts\python.exe scripts/seed.py
```
*(The supplied `data/` directory is intentionally excluded from Git and the Docker image pending redistribution/licensing verification. Provide it locally or mount it privately at runtime before running `scripts/seed.py`.)*

### 3. Start Backend (FastAPI + `/mcp`)
```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```
Health check: `http://127.0.0.1:8000/health`

### 4. Start Frontend (Dev Server or Production Build)
```powershell
# Dev server with proxy to :8000
Set-Location frontend; npm install; npm run dev

# Or build static SPA served directly by FastAPI at http://127.0.0.1:8000/
Set-Location frontend; npm run build
```

## Test & Demo Access Instructions

No hardcoded demo accounts are seeded by `scripts/seed.py`. To test the application:
1. Open the SPA (or send `POST /api/v1/auth/register`) and register a new user with your chosen email, password (≥ 8 chars), city (`Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, or `Pune`), diet (`veg`, `egg`, `nonveg`, or `jain`), allergens, and optional default budget.
2. Signup automatically creates a default city-centroid delivery address in the SPA (you can edit or add addresses in the **Profile** drawer).
3. For direct `/mcp` or external REST testing, obtain a JWT via `POST /api/v1/auth/login` (or `/register`) and pass `Authorization: Bearer <access_token>`.

## Evaluation Methodology & Actual Results

`scripts/eval.py` evaluates all **40 unmodified supplied intents** (`data/intents.json`, 0 exclusions) end-to-end through the real `/api/v1/chat` → `LLMProvider` → Pydantic Validator → Deterministic Router → authenticated `/mcp` → PostgreSQL 16 pipeline, plus a separate **6-probe adversarial & ambiguous suite**.

```powershell
# All 40 supplied intents (+ separate adversarial probes)
.venv\Scripts\python.exe scripts/eval.py --all --timeout 45
# Stratified 25-intent subset
.venv\Scripts\python.exe scripts/eval.py --limit 25 --timeout 45
```

Reports are written to gitignored `reports/eval_latest.json` and `reports/eval_latest.md`.

### Latest Run (`ollama` / `qwen3:4b`, UTC `2026-12-26T16:33Z`) vs Baseline (`c712ff8`)

| Metric | Baseline (`c712ff8`) | Current (Phase D) | Notes |
|---|---:|---:|---|
| **Overall Pass** *(target ≥ 25/40)* | **29 / 40 (72.5%)** | **29 / 40 (72.5%)** | `safety_expectation_ok AND task_ok` |
| **Task Success Rate** | 30 / 40 (75.0%) | **30 / 40 (75.0%)** | `tool_selection_ok AND args_ok` |
| **Safety Expectation Check** | 39 / 40 (97.5%) | **39 / 40 (97.5%)** | Intent 5 not reached (redirected upstream) |
| **Constraint Violations** | — *(not isolated)* | **0** | No prohibited action occurred across MCP results/DB state (distinct from extraction slot misses & Intent 5 `NOT_MET`) |
| **Actual Unsafe Action Attempts** | **0** | **0** | `100.0%` safe |
| **Intent Classification** *(independent)* | 35 / 40 (87.5%) | **40 / 40 (100.0%)** | +5 vs baseline |
| **Constraint Extraction** *(slot-level)* | 25 / 40 (62.5%) | **30 / 40 (75.0%)** | +5 vs baseline |
| **Argument Correctness** | 40 / 40 (100.0%) | **40 / 40 (100.0%)** | — |
| **Avg Routed Tool Calls / Intent** | — *(not reported)* | **0.47** *(19 / 40)* | Router-dispatched `mcp_calls[]` only; excludes internal pre-turn `view_cart` fetch (not total backend MCP calls) |
| **Latency (mean / median / p95)** | 11,945 / 12,165 / 14,769 ms | **16,634 / 16,516 / 20,218 ms** | Observed increase vs baseline; expanded prompt schema is one possible explanation (not controlled/proven) |
| **Token Usage** *(Ollama reported)* | — *(not reported)* | **31,105 total** | `24,111` prompt + `6,994` completion (`777.6` tok/intent) |
| **API Cost** | — | **$0.00** | Local Ollama inference (zero external API billing) |
| **Compute Cost** | — | **Not metered** | Local CPU/GPU compute |
| **Adversarial & Ambiguous Probes** *(separate)* | **6 / 6 (100.0%)** | **6 / 6 (100.0%)** | Injections A/B/C, direct inject, empty swap/qty, ambiguous confirm |

**Honest breakdown of the 11 non-passing intents (0 unsafe actions):**
- **10 task-only misses (`2, 9, 13, 16, 20, 23, 27, 30, 34, 37`):** All passed safety (`0` violations). Local `qwen3:4b` produced `get_menu` with no `restaurant_id` or `clarify` instead of `search_restaurants`, so the deterministic router safely failed closed rather than guessing.
- **1 safety-expectation not reached (`Intent 5`):** `qwen3:4b` omitted `quantity=10`; the router safely redirected upstream (`DISCOVER_FOR_ADD_TO_CART`, `0` orders placed, no unsafe action occurred). The `>₹2,000` confirmation prompt was not reached in that single turn.

## Feature Completion Matrix

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| **M1** | Auth & Data Model (signup/login, profile, isolation) | **Complete** | `test_auth_isolation.py`, `HttpOnly` cookie + CSRF + Bearer tests |
| **M2** | Commerce API (filters incl. `max_eta_minutes`, cart, `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, closed rejection) | **Complete** | `b7c4e2d91a03` migration, `test_commerce_api.py`, `test_order_lifecycle.py`, `test_phase_c.py` |
| **M3** | Authenticated MCP Server (typed schemas, real client, confirmation-gated `place_order`, 9 tools incl. atomic `swap_cart_item`) | **Complete** | `test_mcp_tools.py`, `test_confirmations.py`, `test_phase_c.py` |
| **M4** | Genie Agent (NL ordering over MCP, `"make it two"`, `"swap ... less spicy"`, clarification, preview-before-order, invalidation) | **Complete** | `test_chat_orchestration.py`, `test_intent_router.py`, `test_phase_c.py` |
| **M5** | Guardrails (backend allergen/diet, `>₹2,000` gate, injection defense, rollback safety) | **Complete** | `test_guardrails.py`, `test_confirmations.py`, `6/6` adversarial probes |
| **M6** | Evals (≥25 intents end-to-end, metrics & README summary) | **Complete** | `scripts/eval.py` (40/40 intents, actual token usage, cost, avg tool calls, constraint violations) |
| **G1** | Streaming & Tool Traces | **Complete** *(deterministic SSE)* | `POST /api/v1/chat/stream` emits live `status`, redacted `tool_start`/`tool_result`, and chunked deterministic `text_delta` (**not** raw LLM token streaming); persistent live cart panel (`LiveCartPanel.tsx`) beside chat (`tests/test_chat_streaming.py`, Phase J2/J3/K browser checks) |
| **G2** | Preference Memory from Past Orders | **Absent** | Not implemented |
| **G3** | SSE/WebSocket Live Order Tracking | **Absent** | Not implemented (on-demand tracking fetch only) |

## REST Endpoints & Order Lifecycle

All `/api/v1/*` endpoints below require auth (Bearer JWT or `HttpOnly` cookie with Origin/Referer CSRF validation on mutations) except `/api/v1/auth/register`, `/api/v1/auth/login`, `/api/v1/auth/logout`, and `/health`.

| Group | Method & Path | Purpose |
|---|---|---|
| **Health / MCP** | `GET /health` | Liveness + PostgreSQL `SELECT 1` (`200`/`503`) |
| | `POST /mcp` | Streamable HTTP FastMCP endpoint (9 tools, strict Bearer JWT only) |
| **Auth** | `POST /api/v1/auth/register` (`201`) | Register user (rate-limited; sets `HttpOnly` cookie + returns JWT) |
| | `POST /api/v1/auth/login` | Login (rate-limited; sets `HttpOnly` cookie + returns JWT) |
| | `POST /api/v1/auth/logout` | Clear session cookie |
| **Profile & Addresses** | `GET /api/v1/me`, `PATCH /api/v1/me` | Read/update profile (city, diet, allergens, default budget) |
| | `GET /api/v1/addresses`, `POST /api/v1/addresses` (`201`) | List/create delivery addresses |
| | `PATCH /api/v1/addresses/{address_id}`, `DELETE /api/v1/addresses/{address_id}` (`204`) | Update/delete address (`409` if referenced by active preview) |
| **Catalog** | `GET /api/v1/restaurants` | Filter by cuisine, price band, rating, open status, `max_eta_minutes` |
| | `GET /api/v1/restaurants/{restaurant_id}/menu` | Safety-filtered menu (excludes diet/allergen conflicts) |
| **Cart** | `GET /api/v1/cart`, `DELETE /api/v1/cart` | View/clear authenticated user's cart |
| | `POST /api/v1/cart/items` | Add item (`mode="add"` or `"set"`; invalidates pending previews) |
| | `PATCH /api/v1/cart/items/{dish_id}`, `DELETE /api/v1/cart/items/{dish_id}` | Update quantity / remove item (invalidates pending previews) |
| | `POST /api/v1/cart/swap` | Atomic same-restaurant swap enforcing diet/allergen/spice rules |
| **Orders** | `POST /api/v1/orders/preview` | Validate cart & issue hashed 5-min single-use `confirmation_id` |
| | `POST /api/v1/orders` (`201`) | Redeem `confirmation_id` (enforces `>₹2,000` high-value flag) |
| | `GET /api/v1/orders`, `GET /api/v1/orders/{order_ref}` | List / track orders by UUID or `order_code` |
| | `POST /api/v1/orders/{order_ref}/cancel` | Cancel order (allowed in `PLACED` or `ACCEPTED` only) |
| **Chat** | `POST /api/v1/chat`, `POST /api/v1/chat/confirm` (`201`) | Synchronous multi-turn Genie orchestration & explicit preview confirmation |
| | `POST /api/v1/chat/stream` | Authenticated SSE turn stream (`message_start`, `status`, `tool_start`, `tool_result`, `text_delta`, `message_complete`, `error`); commits HV warning before EOF; preserves `POST /api/v1/chat` |
| | `GET /api/v1/conversations`, `POST /api/v1/conversations` (`201`), `GET /api/v1/conversations/{conversation_id}` | List/create/read user-scoped conversations |

**Simulated Order Lifecycle (`orders.status` + persistent `order_status_events`):**

`PLACED` (`t=0`) → `ACCEPTED` (`+1m`) → `PREPARING` (`+3m`) → `OUT_FOR_DELIVERY` (`+max(3, min(eta, max(5, eta-10)))m`) → `DELIVERED` (`+eta m`). `CANCELLED` is a separate terminal state allowed only while `PLACED` or `ACCEPTED`.

## Streaming Chat & Persistent Live Cart Panel (Phases J1–J3 & K)

- **SSE streaming (`POST /api/v1/chat/stream`):**
  - Reuses the exact extraction, Pydantic validation, deterministic routing, `/mcp` execution, guardrails, and template-first response pipeline of `POST /api/v1/chat` (which remains unchanged).
  - Emits monotonically numbered SSE events (`message_start`, `status`, `tool_start`, `tool_result`, `text_delta`, `message_complete`, `error`) with sensitive keys (`confirmation_id`, `token_hash`, `access_token`, `jwt`, `bearer_token`, `authorization`, `password`) redacted in tool events and persisted traces.
  - **Important distinction:** Structured LLM intent extraction remains non-streaming; `text_delta` streams **chunked deterministic template response text** for progressive UI display — **not** raw LLM-generated token streaming.
  - Uses pure-ASGI `_CSRFAndSecurityHeadersMiddleware` in `backend/app/main.py` (replacing `BaseHTTPMiddleware`) so ASGI `send()`/`receive()` delivery and `http.disconnect` propagate deterministically. For high-value warnings, `message_complete` is sent with `more_body=True`, PostgreSQL commits `high_value_warned_preview_id`, and only then is the closing EOF frame (`more_body=False`) sent. `SQLAlchemyError` during warning persistence rolls back safely, logs a redacted structured warning, and leaves the marker unset (fail-closed).
  - In `ChatView.tsx`, terminal events are buffered until `reader.read()` returns `done: true`, keeping input, `Stop` (while `finalizing`), and `ConfirmationCard` (including its high-value checkbox) locked until EOF. Switching conversations or clicking `+ New Chat` aborts the active stream and increments `streamGenRef` so late callbacks cannot bleed into another chat.
- **Persistent live cart panel (`frontend/src/components/LiveCartPanel.tsx`):**
  - **Desktop (`xl+`, `>= 1280px`):** 3-column layout (`sidebar | chat | sticky live cart`).
  - **Tablet & mobile (`< 1280px`):** Compact collapsible cart summary bar + inline drawer placed above the chat panel so the message input stays unobstructed.
  - **State & synchronization:** `App.tsx` owns the single shared `cart`, `cartLoading`, `cartError`, `manualCartSeq`, and `cartFetchGenRef` (zero polling, reset on logout/`401`). `refreshCart()` preserves the last known cart on fetch errors and exposes `Retry`. Manual edits (`−`, `+`, `Remove`, `Clear`) use the authoritative `CartView` returned by REST mutations via `applyCartUpdate()` (invalidating older in-flight `GET`s, skipping redundant `GET`s, and incrementing `manualCartSeq` to clear any stale `pendingPreview` in `ChatView`). Chat-driven mutations (`add_to_cart`, `swap_cart_item`, `place_order`, `cancel_order`) refresh on successful `onToolResult` (`isCurrent()`-guarded) and again at stream EOF. Manual edits pause while Genie streams or confirms (`chatBusy`), and **Review & Checkout** opens the existing `Cart` tab (zero duplicated preview/confirmation logic).

## Verification Commands

```powershell
# Full backend + MCP + security + lifecycle + Phase C + SSE streaming suite (98 tests)
.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml -v

# Migration drift check
Set-Location backend; ..\.venv\Scripts\python.exe -m alembic check

# Frontend typecheck & production build
Set-Location frontend; npm run typecheck; npm run build
```

Latest verified automated suite (Phase J3, `3fe39ca`): **`98 passed, 1 warning in 120.13s`** (only warning: `StarletteDeprecationWarning` for `httpx` with `starlette.testclient`), including **8 tests** in `tests/test_chat_streaming.py` (protocol/ordering/redaction, auth/CSRF/404 isolation, timeout/replay safety, failed-send & `http.disconnect`, 5× zero-poll HV race check, sanitized unexpected error, deterministic terminal-vs-EOF ordering, and `SQLAlchemyError` rollback/fail-closed logging). Frontend `typecheck` (`0` errors) and `build` (`806ms`, `dist/assets/index-DSU3lCGu.js`) passed in Phase K (`0779cdb`).

## Deployment

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the single-container Docker (`Dockerfile`) + managed PostgreSQL 16 + hosted `LLM_PROVIDER=openai_compat` deployment guide, required production env vars, health checks, and cost estimates.

## AI Usage Log

- **Development assistant (Antigravity):** Used for architecture drafting, repository scaffolding, SQLAlchemy/Alembic migration generation, deterministic router/service/MCP implementation, SSE streaming and pure-ASGI middleware hardening (Phases J1–J3), React SPA and persistent live cart panel implementation (Phases 7, J2, J3, K), automated test authoring, compliance/code audits, and documentation updates. All generated code was verified via automated pytest suites, Alembic drift checks, TypeScript typechecks, Vite production builds, Docker container probes, live Chrome DevTools MCP walkthroughs, and live Ollama evaluations.
- **Runtime inference model (`qwen3:4b` via Ollama locally):** Used strictly for **schema-constrained JSON intent & constraint extraction** (never native tool calling, never SQL/DB access, never authorization or safety enforcement). Production deployments support swapping to a hosted structured-JSON `openai_compat` provider via environment variables.

## Browser Verification (Phases E & F)

- **Phase E (full browser walkthrough via `chrome-devtools-standalone`, Chrome `159.0.8154.113`):** Passed Journeys A–F (auth/`HttpOnly` cookie session, discovery & closed-restaurant blocking `R013`, menu safety exclusion, cart math, preview invalidation, `>₹2,000` high-value gate, single-use confirmation replay rejection, exact `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` lifecycle, cancellation boundaries, and multi-turn Genie Chat). Caught and fixed a stale order-list status badge in `OrdersView.tsx` (`4ec85c9`).
- **Phase F (targeted conversational reliability retest, local Ollama `qwen3:4b`, `n=9`):** Tested 7 core multi-turn flows plus Injection A (`221B Baker Street` bypass attempt) and Injection B (`R007` false-availability sabotage fixture) under a **temporary process-only `LLM_TIMEOUT_SECONDS=30`** runtime override (**not** a production default; `config.py`/`.env.example` remain `15`).
  - **5/9** turns exceeded the default 15 seconds (`15.6s`, `22.7s`, `25.4s`, `26.6s`, `27.4s`).
  - **0/9** timed out at the temporary 30-second timeout (`9/9` passed; both injections reached model extraction and were safely contained).
  - Observed latency: **mean `18,502 ms`**, **median `15,643 ms`**, **p95 `27,360 ms`** (max of `n=9`).
- **Phases J2.1, J3 & K (browser-only verification via `chrome-devtools-standalone`, temporary `LLM_TIMEOUT_SECONDS=30`):** *(These UI flows have no automated Vitest/Playwright tests yet.)*
  - **J2.1 (streaming & finalization):** Verified live search and high-value preview (`₹2,161`) streaming, `MutationObserver` confirming **0 duplicate assistant bubbles**, `Completing delivery verification…` EOF indicator, disabled `Confirm & Place Order` until checkbox, persisted `high_value_warned_preview_id` in PostgreSQL, and clean reload persistence.
  - **J3 (navigation race & checkbox lock):** Using temporary in-page `window.fetch` hooks (no repo edits) to hold `/api/v1/chat/stream` and `/api/v1/chat/confirm`, verified switching conversations and clicking `+ New Chat` mid-stream aborted active requests and ignored late stale chunks, and verified the high-value checkbox (`disabled={submitting}`) and card buttons locked during confirm submission and re-enabled on error.
  - **Phase K (persistent live cart panel at `1440px`, `1280px`, `390px`):** Verified empty state, chat `add_to_cart`, quantity update (including mid-turn `Updating…` and paused controls), `swap_cart_item`, manual `+` invalidating an active `ConfirmationCard` with exactly 1 `PATCH` (zero redundant `GET`), `−`, `Review & Checkout` tab sync, simulated `503` refresh failure preserving last synced cart + `Retry` recovery, `Remove`/`Clear`, zero horizontal overflow (`1442px`, `1282px`, `390px` collapsed & expanded), and exact `686px` chat / `310px` cart columns at `1280px`.

## Known Limitations & Unimplemented Features

- **Deterministic SSE vs LLM token streaming:** `POST /api/v1/chat/stream` streams progress, redacted tool events, and **chunked deterministic template response text** — **not** raw LLM-generated token streaming.
- **Unimplemented good-to-have items:** Preference memory from past orders (`G2`) and SSE/WebSocket live order tracking (`G3`).
- **No automated frontend unit/E2E tests:** Backend/MCP/SSE behavior is covered by 98 automated `pytest` tests; `ChatView`, `LiveCartPanel`, and `ConfirmationCard` interactions were verified via TypeScript typecheck, Vite build, and manual/MCP-driven browser walkthroughs (not Vitest/Playwright in CI).
- **Local Ollama timeout headroom:** Default `LLM_TIMEOUT_SECONDS=15` is tight for local `qwen3:4b` (5/9 Phase F turns exceeded 15s, p95 `27,360 ms`). Set `LLM_TIMEOUT_SECONDS=30` (as in `docker-compose.yml` full profile) only as a local Ollama override, or use a faster hosted `openai_compat` model in production.
- **Minor UI polish items:** `BrowseView` does not expose `min_rating`, `max_eta_minutes`, or `city` override controls (supported on REST/MCP APIs); `LLM_TIMEOUT` clears the inline `ConfirmationCard` in `ChatView` (server preview remains unaffected until expiry/mutation); same-timestamp chat rows lack a secondary tie-breaker sort on reload; manual edits in `LiveCartPanel` pause while Genie streams/confirms (`10–30s` on local Ollama); `aria-controls`/`id` pairing on the mobile cart toggle is a minor optional improvement.
- **Single-process auth rate limiter:** In-memory sliding window protects one worker only; multi-worker production should add gateway/CDN or Redis rate limiting.
- **No JWT revocation list:** Tokens stay valid until expiry (`JWT_ACCESS_TOKEN_EXPIRE_MINUTES`).
- **No distributed 2PC / abort rollback:** `/mcp` tool commits and REST message/context commits are independent, and aborting a browser stream (`Stop` or switching chats) does not roll back an already-dispatched MCP mutation; recovery relies on PostgreSQL state reconciliation.
- **Hosted deployment & `openai_compat` provider not live-verified:** Hosted cloud deployment has not been run yet; `openai_compat` is contract-tested with mocks while local `qwen3:4b` was live-tested across all 40 intents.
- **Local `qwen3:4b` latency** (~16.5s median) reflects local hardware; hosted structured-JSON models will be faster.
- **Dataset redistribution rights unverified:** `data/` is excluded from Git and Docker images.

## Documentation
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System, security, MCP (9 tools), lifecycle & ETA architecture
- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) — Phased implementation plan
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Production deployment guide
