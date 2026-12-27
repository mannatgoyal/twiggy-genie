# Twiggy Genie — Deployment Guide

This guide describes the simplest reliable single-container cloud deployment architecture matching the approved backend, MCP server, and React/Vite frontend.

## 1. Recommended Architecture

Deploy **one Dockerized FastAPI web service** (Render, Railway, or Fly.io) backed by **managed PostgreSQL 16** and a **hosted OpenAI-compatible structured-JSON LLM API**:

- The multi-stage `Dockerfile` builds `frontend/dist` and serves:
  - `/` — React/Vite SPA (streaming Genie Chat + persistent live cart panel)
  - `/api/v1/*` — Authenticated REST API (including SSE `POST /api/v1/chat/stream` and backward-compatible `POST /api/v1/chat`)
  - `/mcp` — JWT-authenticated FastMCP Streamable HTTP server (all 9 tools)
  - `/health` — Liveness + PostgreSQL ping (`200` healthy / `503` degraded)
- **Status note:** Hosted cloud deployment and live hosted `openai_compat` inference have **not** been executed or verified yet. Local verification covers PostgreSQL 16, Uvicorn, Ollama `qwen3:4b`, and Docker image builds.
- **Reverse-proxy buffering note (SSE):** `POST /api/v1/chat/stream` sets `Cache-Control: no-cache` and `X-Accel-Buffering: no`. Ensure any managed ingress/CDN/nginx layer disables response buffering for `/api/v1/chat/stream` so live events and the commit-before-EOF frame arrive progressively.
- **Do not assume local Ollama is available in cloud production.** Startup validation (`validate_production_safety()`) intentionally **refuses to boot** when `APP_ENV=production` with loopback Ollama (`127.0.0.1` / `localhost`).

## 2. Database Provisioning & Migrations

1. Provision a managed PostgreSQL 16 instance (e.g., Render Postgres, Railway Postgres, Neon, or Supabase Postgres).
2. Set `DATABASE_URL` using the SQLAlchemy psycopg3 scheme:
   `postgresql+psycopg://<user>:<password>@<host>:5432/<dbname>?sslmode=require`
3. Container startup runs `alembic upgrade head` automatically before Uvicorn binds.
4. Load the dataset once from a private mount or one-off shell (do **not** commit/publish `data/` without verifying dataset redistribution permissions):
   ```bash
   python /app/scripts/seed.py
   ```
   The seeder is idempotent and safe to re-run.

## 3. Required Production Environment Variables

| Variable | Example / Requirement |
|---|---|
| `APP_ENV` | `production` |
| `APP_HOST` / `APP_PORT` | `0.0.0.0` / `8000` (or platform `$PORT`) |
| `DATABASE_URL` | `postgresql+psycopg://...` |
| `JWT_SECRET` | Random secret, **>= 32 characters** (startup fails if weaker) |
| `AUTH_COOKIE_SECURE` | `true` (**required** over HTTPS in production) |
| `AUTH_RATE_LIMIT_ENABLED` | `true` |
| `AUTH_RATE_LIMIT_MAX_ATTEMPTS` | `20` (per window per IP; use proxy/Redis for multi-worker) |
| `AUTH_RATE_LIMIT_WINDOW_SECONDS` | `60` |
| `CORS_ALLOWED_ORIGINS` | Exact HTTPS origin(s), e.g. `https://genie.example.com` (no `*`) |
| `MCP_ALLOWED_HOSTS` | `genie.example.com,127.0.0.1:*` (DNS-rebinding protection) |
| `MCP_ALLOWED_ORIGINS` | `https://genie.example.com` |
| `MCP_INTERNAL_URL` | `http://127.0.0.1:8000/mcp` |
| `LLM_PROVIDER` | `openai_compat` (hosted endpoint) |
| `LLM_BASE_URL` | e.g. `https://api.openai.com/v1` (or compatible hosted provider) |
| `LLM_API_KEY` | Provider secret API key |
| `LLM_MODEL` | Structured-JSON capable model (e.g. `gpt-4o-mini`) |
| `LLM_TIMEOUT_SECONDS` | `15`–`30` |
| `LLM_MAX_TOKENS` | `256` |
| `LLM_TEMPERATURE` | `0` |
| `LLM_TRUST_ENV` | `false` locally; `true` only if outbound HTTPS requires proxy env vars |
| `ENABLE_LLM_RESPONSE_REPHRASE` | `false` (deterministic template-first fast path) |
| `CONFIRMATION_TTL_SECONDS` | `300` |
| `HIGH_VALUE_THRESHOLD_INR` | `2000` |

## 4. Startup, Health Check & Smoke Verification

- **Health probe path:** `GET /health`
  - Returns `200 {"status": "ok", "database": "ok", "environment": "production"}` when PostgreSQL responds to `SELECT 1`.
  - Returns `503` if PostgreSQL is unreachable (without leaking credentials).
- **Post-deploy verification:**
  1. Confirm `GET /health` returns `200`.
  2. Confirm `POST /mcp` without Bearer JWT returns `401`.
  3. Register a user in the UI, browse restaurants, add a dish, preview, and verify explicit confirmation card appears.
  4. Verify `CORS_ALLOWED_ORIGINS` and `MCP_ALLOWED_HOSTS` reject untrusted hosts/origins.

## 5. Limitations & Cost Assumptions

- **In-memory auth rate limiter:** Protects a single worker process only. Multi-worker/replica production deployments should add ingress/CDN rate limiting or Redis-backed counters.
- **No distributed 2PC:** `/mcp` tool mutations and REST-side message/context persistence commit independently. `reconcile_conversation_context()` recovers stale references from authoritative PostgreSQL state.
- **No JWT revocation list:** Issued tokens remain valid until expiry (`JWT_ACCESS_TOKEN_EXPIRE_MINUTES`). Use shorter TTLs in high-security production deployments.
- **Browser token storage:** The browser SPA authenticates exclusively via the `HttpOnly; SameSite=Lax; Secure` cookie (no JWT is stored in `sessionStorage`/`localStorage` or accessible to JavaScript). Pure-ASGI `_CSRFAndSecurityHeadersMiddleware` enforces strict `Origin`/`Referer` CSRF validation (`403 CSRF_ORIGIN_DENIED`) on state-changing cookie-authenticated REST requests (including `/api/v1/chat/stream`) without buffering SSE responses. External API and `/mcp` clients continue to use strict `Authorization: Bearer <jwt>` precedence.
- **Deterministic SSE streaming:** `POST /api/v1/chat/stream` streams live progress, redacted tool events, and chunked deterministic response text (**not** raw LLM token streaming). Client aborts (`Stop` / switching conversations) do not roll back already-dispatched MCP mutations.
- **Hosted inference unverified:** `LLM_PROVIDER=openai_compat` is contract-tested with mocks only; live testing against a paid hosted API should be completed during deployment smoke verification.
- **Dataset licensing:** `data/` is excluded from Git and the Docker image pending redistribution permission verification.
- **Estimated monthly cost (starter single-instance):**
  - Web container (512 MB–1 GB RAM): ~\$5–\$10/mo (Render Starter / Railway / Fly.io)
  - Managed PostgreSQL 16 (free tier / starter): ~\$0–\$7/mo
  - Hosted LLM API (`gpt-4o-mini`-class, ~400 input / ~120 output tokens per turn): fractions of a cent per 100 turns (typically <\$1–\$5/mo at demo/evaluation traffic).
