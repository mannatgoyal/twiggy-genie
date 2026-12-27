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
6. **React 18 + Vite + TypeScript + Tailwind SPA** authenticating strictly via `HttpOnly; SameSite=Lax` cookie with Origin/Referer CSRF protection and calling only `/api/v1/*`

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
- Explicit second confirmation gate for orders above ₹2,000 (persisted strictly after ASGI body delivery)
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
| **G1** | Streaming & Tool Traces | **Partial** | Redacted `mcp_calls[]` & `extracted_intent` traces in API/DB/UI; **no response token streaming** |
| **G2** | Preference Memory from Past Orders | **Absent** | Not implemented |
| **G3** | SSE/WebSocket Live Order Tracking | **Absent** | Not implemented (on-demand tracking fetch only) |

## Verification Commands

```powershell
# Full backend + MCP + security + lifecycle + Phase C suite (90 tests)
.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml -v

# Migration drift check
Set-Location backend; ..\.venv\Scripts\python.exe -m alembic check

# Frontend typecheck & production build
Set-Location frontend; npm run typecheck; npm run build
```

## Deployment

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the single-container Docker (`Dockerfile`) + managed PostgreSQL 16 + hosted `LLM_PROVIDER=openai_compat` deployment guide, required production env vars, health checks, and cost estimates.

## AI Usage Log

- **Development assistant (Antigravity):** Used for architecture drafting, repository scaffolding, SQLAlchemy/Alembic migration generation, deterministic router/service/MCP implementation, React SPA scaffolding, automated test authoring, compliance audits, and documentation updates. All generated code was verified via automated pytest suites, Alembic drift checks, TypeScript typechecks, Vite production builds, Docker container probes, and live Ollama evaluations.
- **Runtime inference model (`qwen3:4b` via Ollama locally):** Used strictly for **schema-constrained JSON intent & constraint extraction** (never native tool calling, never SQL/DB access, never authorization or safety enforcement). Production deployments support swapping to a hosted structured-JSON `openai_compat` provider via environment variables.

## Known Limitations & Unimplemented Features

- **Unimplemented good-to-have items:** Response token streaming (`G1` partial), preference memory from past orders (`G2`), and SSE/WebSocket live order tracking (`G3`).
- **Automated browser walkthrough pending:** `chrome-devtools-mcp` requires Node.js ≥ `20.19.0` LTS (local machine has `v20.14.0`); live visual walkthrough should be completed before final submission.
- **Single-process auth rate limiter:** In-memory sliding window protects one worker only; multi-worker production should add gateway/CDN or Redis rate limiting.
- **No JWT revocation list:** Tokens stay valid until expiry (`JWT_ACCESS_TOKEN_EXPIRE_MINUTES`).
- **No distributed 2PC:** `/mcp` tool commits and REST message/context commits are independent; recovery relies on PostgreSQL state reconciliation.
- **Hosted `openai_compat` provider not live-tested** against a paid external API (contract-tested with mocks; local `qwen3:4b` was live-tested across all 40 intents).
- **Local `qwen3:4b` latency** (~16.5s median) reflects local hardware; hosted structured-JSON models will be faster.
- **Dataset redistribution rights unverified:** `data/` is excluded from Git and Docker images.

## Documentation
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System, security, MCP (9 tools), lifecycle & ETA architecture
- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) — Phased implementation plan
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Production deployment guide
