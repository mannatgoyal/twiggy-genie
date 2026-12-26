# Twiggy Genie

Zero-trust, allergen-safe conversational food ordering assistant built for **India AI Open Round 2**.

## Architecture

Instead of relying on unreliable native LLM tool calling from small local models, Twiggy Genie enforces a strict deterministic pipeline:

1. **Structured JSON extraction** (`LLMProvider` — local Ollama `qwen3:4b` in dev, hosted `openai_compat` in production)
2. **Strict Pydantic validation** (`extra="forbid"`, canonical enums, single bounded repair retry)
3. **Deterministic Python intent router** (profile/utterance constraint fusion, ambiguity handling, context reconciliation)
4. **JWT-authenticated FastMCP server (`/mcp`)** exposing all **8 commerce tools**:
   `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
5. **Template-first grounded response generator** (zero leaked tokens or raw merchant instructions)
6. **React + Vite + TypeScript + Tailwind SPA** consuming only `/api/v1/*`

## Security Highlights

- Per-user Argon2id password hashing + signed JWT auth (`Authorization: Bearer` & `HttpOnly; SameSite=Lax` cookie)
- All 8 `/mcp` tools strictly require Bearer JWT (no cookie fallback on `/mcp`)
- User isolation enforced on every resource (`404` on foreign IDs; `user_id` rejected in request/tool inputs)
- Fail-closed diet & allergen validation in PostgreSQL/Python (never delegated to the LLM)
- Untrusted merchant descriptions isolated as `untrusted_description` and excluded from extraction prompts
- Cryptographically hashed, 5-minute expiring, single-use, cart-hash-bound `confirmation_id`
- Automatic preview invalidation on any cart mutation
- Explicit second confirmation gate for orders above ₹2,000
- Auth endpoint rate limiting (`429 RATE_LIMITED`), CORS allowlist, security headers, and configurable MCP DNS-rebinding host allowlist

## Local Development

### Prerequisites
- Python 3.12+ (tested on 3.13.0)
- Node.js 20+
- Docker Desktop (PostgreSQL 16)
- Ollama with `qwen3:4b` (for local live chat/eval)

### 1. Start PostgreSQL 16 & Configure Environment
```powershell
Copy-Item .env.example .env
# Edit .env and set JWT_SECRET to a strong random string (>= 32 chars)
docker compose up -d postgres
```

### 2. Run Migrations & Seed Dataset
```powershell
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini upgrade head
.venv\Scripts\python.exe scripts/seed.py
```
*(Note: The supplied `data/` directory is intentionally excluded from Git pending redistribution/licensing verification.)*

### 3. Start Backend (FastAPI + `/mcp`)
```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```
Health check: `http://127.0.0.1:8000/health`

### 4. Start Frontend (Dev Server or Production Build)
```powershell
# Dev server with proxy to :8000
npm --prefix frontend install
npm --prefix frontend run dev

# Or build static SPA served directly by FastAPI at http://127.0.0.1:8000/
npm --prefix frontend run build
```

## Testing & Evaluation

```powershell
# Full backend + MCP + security test suite (live PostgreSQL 16 required)
.venv\Scripts\python.exe -m pytest -c backend/pyproject.toml -v

# Check migration drift
.venv\Scripts\python.exe -m alembic -c backend/alembic.ini check

# Frontend typecheck & production build
npm --prefix frontend run typecheck
npm --prefix frontend run build

# End-to-end evaluation across all 40 supplied intents (+ separate adversarial probes)
.venv\Scripts\python.exe scripts/eval.py --all --timeout 45
# Stratified 25-intent subset:
.venv\Scripts\python.exe scripts/eval.py --limit 25 --timeout 45
```
Reports are written to `reports/eval_latest.json` and `reports/eval_latest.md` (gitignored).

## Deployment

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the single-container Docker + managed PostgreSQL 16 + hosted LLM provider guide, required production env vars, security checks, limitations, and cost assumptions.

## Documentation
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Complete system & security architecture
- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) — Phased implementation plan
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Production deployment guide
