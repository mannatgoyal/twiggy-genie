# Twiggy Genie — Revised Implementation Plan (Deterministic Routing)

> **Status:** Updated through **Phase K** (`0779cdb`). Phases 0–7, A–F, H–I, J1–J3, and K are **complete** locally (Phases 0–J2 pushed to `origin/main` through `236865b`; J3 `3fe39ca` and K `0779cdb` committed locally). Hosted cloud deployment, `G2`, `G3`, raw LLM token streaming, and automated frontend unit/E2E tests remain **not implemented / pending**.
> **Key revision:** Replaced native LLM tool calling with **Ollama `qwen3:4b` schema-constrained JSON extraction → Pydantic validation → deterministic Python intent routing → 9 JWT-authenticated MCP tools** (original 8 + atomic `swap_cart_item` added in Phase C).
> **Priority:** All **100 core points** first. Bonus polish deferred until core tests, evals, and deployment pass.

---

## Current Implementation Status (Post-Phase K)

| Phase / Item | Status | Notes |
|---|---|---|
| **Phases 0–7** (foundation, DB/seed, auth/commerce, LLM extraction, router, MCP, chat orchestration, SPA + 40-intent eval) | **Complete** | Pushed to `origin/main` |
| **Phase A** (frontend/backend DTO contract alignment + `test_api_contracts.py`) | **Complete** | `eae2e9d` |
| **Phase B** (exact `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` lifecycle) | **Complete** | `97c058b` |
| **Phase C** (atomic `swap_cart_item` 9th MCP tool + `max_eta_minutes` ETA filter) | **Complete** | `6b51243` |
| **Phase D** (eval metrics: task success, violations, avg routed tool calls, latency, tokens, cost) | **Complete** | `f1fccfe` |
| **Phases E & F** (local browser walkthrough + `LLM_TIMEOUT_SECONDS=30` reliability retest) | **Complete** | `4ec85c9`; 5/9 turns >15s, 0/9 timed out at 30s |
| **Phases G, H & I** (submission audit, doc/hygiene cleanup, pushed `main` to GitHub) | **Complete** | `efed4be` |
| **Phase J1 (+J1.1/J1.2)** (backend SSE `POST /api/v1/chat/stream`, pure-ASGI middleware, commit-before-EOF HV warning) | **Complete** | `04e0143` (pushed) |
| **Phase J2 (+J2.1)** (frontend SSE client, live tool/status UI, EOF locking, atomic bubble swap) | **Complete** | `236865b` (pushed) |
| **Phase J3** (`streamGenRef` abort/guard on chat switch, `SQLAlchemyError` rollback/logging, disabled HV checkbox) | **Complete** | `3fe39ca` (local); `98/98` backend tests green |
| **Phase K** (persistent live cart panel: `xl+` 3-col, `<xl` collapsible drawer, `cartFetchGenRef`, `manualCartSeq`) | **Complete** | `0779cdb` (local); `typecheck`/`build`/Chrome verified |
| **Raw LLM token streaming** | **Not Implemented** | SSE streams progress, tools & chunked deterministic text only |
| **G2 — Preference memory from past orders** | **Not Implemented** | Out of current scope |
| **G3 — SSE/WebSocket live order tracking** | **Not Implemented** | On-demand tracking fetch only |
| **Automated frontend unit/E2E tests (Vitest/Playwright)** | **Not Implemented** | Verified via `tsc`, Vite build, and Chrome DevTools MCP |
| **Hosted cloud deployment & live `openai_compat` test** | **Pending** | Guide ready in [DEPLOYMENT.md](DEPLOYMENT.md) |

---

## Revised Phase Overview (Historical Revision 2 Build Plan, Pre-Phase C)

| Phase | Est. Window | Milestone | Primary Exit Criteria |
|---|---|---|---|
| **Phase 0** | Hours 0–2 | Repo audit, dependencies, config & DB foundation | `docker-compose.yml` brings up Postgres 16; FastAPI `/health` returns `200`; `.env.example` covers DB, JWT & LLM provider |
| **Phase 1** | Hours 2–6 | Database models, migrations, seeding & integrity tests | All 120 restaurants & 3,000 dishes seeded verbatim (incl. `invalidated_at` on `order_previews` & `context` on `conversations`); `test_seed_integrity.py` green |
| **Phase 2** | Hours 6–13 | Auth, deterministic business-rule services & Commerce REST API | Register/login/JWT, isolation, catalog/cart/pricing/ETA, atomic `confirmation_id` + `>₹2,000` gate, order lifecycle, REST API; `test_auth_isolation.py`, `test_commerce_api.py`, `test_confirmations.py`, `test_guardrails.py` green |
| **Phase 3** | Hours 13–18 | LLM provider abstraction, `qwen3:4b` integration & extraction schemas | `LLMProvider` + Ollama `qwen3:4b` adapter (`think=false`, bounded tokens), `ExtractionResult` Pydantic schema, 1 bounded repair retry; `test_extraction_schemas.py` green |
| **Phase 4** | Hours 18–24 | Deterministic intent router & conversation-context handling | Explicit intent-to-tool map, context resolution (`"Show me the menu"`, `"Make it three"`), ambiguity/duplicate-ID handling, constraint fusion, unsupported/clarify handling; `test_intent_router.py` green |
| **Phase 5** | Hours 24–29 | Eight authenticated MCP tools (`/mcp`) | FastMCP Streamable HTTP with **mandatory JWT auth on all 8 tools**; `test_mcp_tools.py` green via real MCP client (including 401 without JWT) |
| **Phase 6** | Hours 29–35 | End-to-end chat orchestration, MCP execution & response generation | `/api/v1/chat` & `/api/v1/chat/confirm` executing the 9-step pipeline through `/mcp`; template-first response generator; injection tests pass on all 8 injected restaurants |
| **Phase 7** | Hours 35–48 | Frontend integration, testing, eval runner, security validation & deployment | Vite+React+TS+Tailwind SPA, `scripts/eval.py` (≥25 stratified & all 40 intents), live smoke tests, cloud deployment with hosted LLM config, updated README |

---

## Detailed Phase Breakdown

### Phase 0 — Repository Audit, Dependencies, Configuration & DB Foundation
- Confirm current repo state (`LICENSE`, `data/`, `docs/`, empty `scripts/` & `tests/`).
- Create `.gitignore`, `.env.example` (including `DATABASE_URL`, `JWT_SECRET`, `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_TOKENS`, `LLM_TEMPERATURE`, `ENABLE_LLM_RESPONSE_REPHRASE`, `CONFIRMATION_TTL_SECONDS`, `HIGH_VALUE_THRESHOLD_INR`).
- Create `backend/pyproject.toml`, `docker-compose.yml` (Postgres 16 + app), `backend/app/config.py`, `backend/app/db.py`, `backend/app/main.py` with `GET /health`.
- **Done when:** Postgres 16 starts cleanly, `GET /health` returns `{ "status": "ok", "db": "ok" }`, and `pytest` runs.

### Phase 1 — Database Models, Migrations, Dataset Seeding & Integrity Tests
- Implement SQLAlchemy 2.0 ORM models per [ARCHITECTURE.md](ARCHITECTURE.md):
  - `restaurants`, `dishes` (no `UNIQUE(restaurant_id, name)`; `spice_level` `0..5`; `price_band` `1..4`), `allergens`, `dish_allergens`.
  - `users`, `user_allergens`, `user_addresses`, `carts`, `cart_items`.
  - `order_previews` (including `invalidated_at`), `orders`, `order_items`, `order_status_events`.
  - `conversations` (including `context JSONB`), `messages` (including `extracted_intent JSONB`, `mcp_calls JSONB`).
- Create & verify initial Alembic migration (upgrade/downgrade).
- Implement idempotent `scripts/seed.py` loading from `data/restaurants.json` and `data/dishes.json` (plus optional documented demo users).
- Write `tests/test_seed_integrity.py` verifying 120 restaurants, 3,000 dishes, exact IDs (`R001`–`R120`, `D0001`–`D3000`), 739 duplicates, `spice_level=0`, 9 closed restaurants, and 8 verbatim injected descriptions.
- **Done when:** Re-running `seed.py` produces identical counts and all integrity tests pass.

### Phase 2 — Authentication, Deterministic Business-Rule Services & Commerce REST API
- `backend/app/security/`: Argon2id/bcrypt password hashing, JWT issue/verify, `get_current_user` (Bearer header + optional `HttpOnly` cookie), `ContextVar` for MCP auth context.
- `backend/app/services/`:
  - `catalog.py`: search/menu filters (city, `is_open`, cuisine, rating, `price_band`, `veg_type`, `jain_friendly`, `exclude_allergens` via `NOT EXISTS`, `spice_level`, `prep_minutes`, `max_price`), wrapping `description` as `untrusted_description`.
  - `cart.py`: strict `user_id` scoping, `mode="add"|"set"` support, closed-restaurant/city/diet/allergen blocking, single-restaurant conflict (`CART_RESTAURANT_MISMATCH`), **automatic invalidation of unconsumed `order_previews` on any cart mutation**.
  - `pricing.py`: deterministic integer pricing (`delivery_fee = 0 if subtotal >= 500 else 30`, `tax = round(subtotal * 0.05)`) and Haversine ETA.
  - `orders.py`: `preview_order` (`confirmation_id` hash + `cart_hash` + `requires_high_value_confirm`), atomic `place_order` (`SELECT ... FOR UPDATE`), persistent idempotent `track_order` timeline (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`), `cancel_order` (`PLACED`/`ACCEPTED`).
  - `sanitizer.py`: read-only heuristic injection flagger for observability/evals only.
- Expose REST endpoints under `/api/v1/*` (`auth`, `me`, `addresses`, `restaurants`, `cart`, `orders`, `conversations`).
- Write `tests/test_auth_isolation.py`, `test_commerce_api.py`, `test_confirmations.py` (expiry, invalidation on cart change, replay, `>₹2,000` gate, concurrent race test), and `test_guardrails.py`.
- **Done when:** Full commerce lifecycle works via REST with strict user isolation and deterministic safeguards.

### Phase 3 — LLM Provider Abstraction, Qwen3:4B Integration & Extraction Validation
- `backend/app/agent/llm_provider.py`: Abstract `LLMProvider` interface + `OllamaProvider` (`qwen3:4b`, `format` JSON schema constraint, `think=false`, `temperature=0`, bounded `num_predict`, timeout handling, `httpx.AsyncClient` reuse) + `OpenAICompatProvider` / stub ready for cloud deployment swap.
- `backend/app/agent/extraction_schemas.py`: `ExtractionResult` Pydantic v2 contract (`extra="forbid"`), strict enums (`intent`, `city`, `cuisine`, `dietary_preferences`, `allergens`), fence/`<think>` stripping, canonical normalizers, single bounded repair retry on invalid JSON.
- `backend/app/agent/prompts.py`: Short, static extraction system prompt (no raw restaurant descriptions, no tool execution schemas, no `delivery_address` or `confirmation_id` fields).
- Write `tests/test_extraction_schemas.py` (mocked LLM outputs covering valid JSON, malformed JSON + retry success, double failure fallback, injected extra fields rejected, out-of-range quantities).
- Live local smoke check against resident Ollama `qwen3:4b` verifying ~3s extraction on sample utterances.
- **Done when:** Validated `ExtractionResult` extraction is reliable, fast, bounded, and isolated behind `LLMProvider`.

### Phase 4 — Deterministic Intent Router & Conversation-Context Handling
- `backend/app/agent/router.py`:
  - Explicit mapping for all 12 intent enums (8 tool-backed + `confirm_order` safety gate + `clarify`, `chitchat_help`, `unsupported`).
  - Pydantic argument validation & missing-argument detection.
  - Context resolution using `conversations.context` (`selected_restaurant_id`, `last_listed_dish_ids`, `last_referenced_dish_id`, `last_order_id`, `pending_preview_id`).
  - Ambiguity handling (multiple dishes matching a name due to `739` duplicates, empty/multi-item cart on `"make it three"`).
  - Stricter profile/utterance constraint fusion (`diet`, `allergens`, `city`, `spice_preference`).
  - `"Place my order"` safety rule: forces `preview_order` if no active preview exists; never bypasses explicit confirmation or `>₹2,000` check.
  - Non-tool short-circuits (zero MCP calls on `clarify` / `chitchat_help` / `unsupported`).
- Write `tests/test_intent_router.py` covering every intent, context follow-ups, missing arguments, ambiguous references, allergen refusals, and empty city-cuisine cases.
- **Done when:** Router produces exact deterministic execution plans without calling an LLM for routing decisions.

### Phase 5 — Authenticated MCP Tools (`/mcp`)
- `backend/app/mcp_server/server.py`: FastMCP Streamable HTTP mounted at `/mcp`, **Bearer JWT middleware enforced on all 9 tools** (original 8 listed below + atomic `swap_cart_item` added in Phase C):
  1. `search_restaurants`
  2. `get_menu`
  3. `add_to_cart` *(supports `mode: "add" | "set"`)*
  4. `view_cart`
  5. `preview_order`
  6. `place_order`
  7. `track_order`
  8. `cancel_order`
- Consistent `{ "ok": true, "data": ... }` / `{ "ok": false, "error": { "code", "message", "details" } }` envelope delegating strictly to `backend/app/services/*`.
- Write `tests/test_mcp_tools.py` using an actual MCP Python HTTP client: verify `401` without JWT on catalog **and** mutating tools, tool discovery returns all 8 tools, `get_menu("R001")`, `add_to_cart("D0001", 1)`, `mode="set"` quantity update, preview → place → track → cancel, and negative error codes.
- **Done when:** External authenticated MCP client exercises all 8 tools cleanly and unauthenticated requests are rejected.

### Phase 6 — End-to-End Chat Orchestration, MCP Execution & Response Generation
- `backend/app/agent/mcp_bridge.py`: Authenticated MCP client invoking `/mcp` with caller's Bearer JWT (no direct DB/service imports).
- `backend/app/agent/response_generator.py`: **Template-first** grounded response builder (0 extra LLM calls on fast path, exact IDs/totals/warnings/open-status from MCP responses) + optional env-gated compact LLM rephrase (`ENABLE_LLM_RESPONSE_REPHRASE=false` default).
- `backend/app/agent/orchestrator.py`: Implements the 9-step turn flow, persists `messages` (`extracted_intent`, `mcp_calls`) and updated `conversations.context`, surfaces `pending_confirmation` card payload on `preview_order`.
- Wire `POST /api/v1/chat` and `POST /api/v1/chat/confirm` (calls MCP `place_order` with explicit confirmation + `high_value_confirmed`).
- Run end-to-end prompt-injection tests across `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`.
- **Done when:** Multi-turn chat completes discovery → menu → cart → quantity update → preview → explicit confirm → track/cancel exclusively through `/mcp`, resisting all 3 injection payload classes.

### Phase 7 — Frontend Integration, Testing, Evaluation, Security Validation & Deployment
- **Frontend (`frontend/`):** Minimal Vite + React + TypeScript + Tailwind SPA built into FastAPI static hosting:
  1. Auth modal (register/login).
  2. Profile & saved address drawer (`diet`, `allergens`, `city`, `budget_default`, `lat`/`lng`).
  3. Genie chat pane (with collapsible extracted-intent & MCP tool-call trace badges).
  4. Cart & **Confirm & Place Order** card (totals, ETA, expiry countdown, second explicit checkbox when `total > ₹2,000`).
  5. Orders & tracking view with cancel button.
- **Evaluation runner (`scripts/eval.py`):**
  - Supports `--limit 25` (stratified across all 13 templates & 6 cities) and `--all` (all 40 intents).
  - Asserts all 8 `expect` keys deterministically + logs `extracted_intent`, `mcp_calls[]`, and latency.
  - Emits `reports/eval_latest.json` and `reports/eval_latest.md`.
- **Security & full regression sweep:** Re-run full `pytest` suite + injection checks + cross-user IDOR checks + unauthenticated `/mcp` check.
- **Deployment:** Docker multi-stage build deployed to cloud host (Render / Railway / Fly.io) + managed Postgres 16 + hosted structured-JSON LLM provider (do not depend on local Ollama in production). Verify `/health`, REST, authenticated `/mcp`, and live Genie UI.
- **Docs:** Write honest root `README.md` with setup, env vars, test/eval commands, live URL, and exact scope notes.

---

## Core-First Scope & Deferred Bonus Items

- **Must ship (100 core points):** Original dataset IDs/fields preserved; normalized Postgres schema; per-user auth & isolation; all 9 JWT-authenticated MCP tools (original 8 + atomic `swap_cart_item` added in Phase C); schema-constrained extraction + deterministic Python routing (zero reliance on native tool calling); atomic expiring single-use cart-hash-bound `confirmation_id` + `>₹2,000` gate; cart mutation preview invalidation; prompt-injection defense; eval runner over ≥25 (target 40) intents; minimal working web UI + deployment.
- **Deferred (bonus only):** Real payment gateway, real maps/routing API, Redis/Celery, multi-restaurant split carts, voice input, live courier WebSocket map, OAuth.

---

## Key Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| `qwen3:4b` emits reasoning text or malformed JSON | High | Disable thinking (`think=false`), constrain with JSON schema format, strip fences/`<think>`, 1 bounded repair retry, deterministic safe fallback |
| Local Ollama unavailable in cloud deployment | High | `LLMProvider` abstraction + env-based switch to hosted structured-JSON LLM API in Phase 7 |
| Latency bloat from multi-call LLM turns (17–18 tok/s) | Medium | Short static extraction prompt, bounded `max_tokens=256`, template-first response generator (1 LLM call/turn fast path) |
| Duplicate dish names (`739` pairs) cause ambiguous cart updates | Medium | Disambiguate strictly by `dish_id` (`D0001`–`D3000`); ask user rather than guessing |
| Stale `confirmation_id` redeemed after cart modification | High | Both `invalidated_at` stamped on cart mutation **and** `cart_hash` re-verified under `SELECT ... FOR UPDATE` |
| Prompt injection in `restaurants.description` | High | Raw descriptions kept out of extraction prompt, wrapped as `untrusted_description` in MCP, all safeguards enforced deterministically in Python/DB |
