# PelliJodi FastAPI Backend

FastAPI replacement for the legacy Django backend. It serves the PelliJodi mobile app with the
same `/api/v1` contracts, response envelopes, JWT/password flows, profile and discovery APIs, interest
and messaging flows, notifications, payments, media, moderation and AI tooling.

## Stack

- Python 3.13, FastAPI/Uvicorn, Pydantic v2 + pydantic-settings
- PostgreSQL 18 with pgvector, SQLAlchemy 2 async (`asyncpg`) and Alembic
- Redis 8 async cache/rate limits/pub-sub, with a process-local emergency fallback
- Celery worker queues (`notifications`, `media`, `ai`, `maintenance`) and Celery Beat
- JWT access/refresh rotation, session revocation, Argon2id password hashing, email/phone login with
  reset codes delivered over SMTP or SMS
- LiteLLM for LLM/embeddings, S3-compatible storage/CDN with local-disk mode for development
- Sentry, OpenTelemetry OTLP traces, Prometheus metrics, structured JSON logs
- Docker Compose (API, PostgreSQL 18 + pgvector, Redis 8, worker, Beat, Nginx), GitHub Actions CI,
  Locust load tests

## Quick start (local development)

Prerequisites: Python 3.13, PostgreSQL 18 with the `vector` extension, Redis 8 (or compatible).

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements/development.txt

# Point at your local services (defaults target a local pgserver and Redis on 6379)
export DATABASE_URL="postgresql+asyncpg://postgres@/pellijodi?host=$HOME/tools/pellijodi-pgdata"
export REDIS_URL="redis://127.0.0.1:6379/0"
# Local development defaults: password reset code 654321, SMS noop, eager Celery.

.venv/bin/alembic upgrade head
.venv/bin/python -m scripts.seed_plans     # idempotent default plans
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

- API base: `http://127.0.0.1:8000/api/v1`
- Health: `/health/`, `/health/live/`, `/health/ready/`
- OpenAPI docs: `/docs`, `/redoc`, `/openapi.json`

Useful commands:

```bash
make lint            # Ruff (including security rules) + mypy
make test            # pytest suite
make migrate         # alembic upgrade head
make seed-plans      # scripts.seed_plans
make worker          # Celery worker for all queues
make beat            # Celery Beat scheduler
```

## Configuration

All settings are environment variables (or `.env`) read by `app/core/config.py`. Key variables:

| Variable | Purpose | Production requirement |
| --- | --- | --- |
| `ENVIRONMENT` | `development`, `test` or `production` | `production` |
| `DATABASE_URL` | Async SQLAlchemy URL (`postgresql+asyncpg://...`) | PostgreSQL 18 + pgvector |
| `DB_SSL_ROOT_CERT` | CA bundle path when the database requires verified TLS | Set for managed PostgreSQL |
| `REDIS_URL` | Async Redis URL for cache, rate limits and pub/sub | Redis 8 |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | Celery broker/result | Redis / broker |
| `CELERY_TASK_ALWAYS_EAGER` | Run tasks inline (development/test) | `false` |
| `JWT_SECRET_KEY` | JWT signing secret | ≥ 40 chars, strong secret |
| `PASSWORD_RESET_STATIC_CODE` | Fixed dev password-reset code | Must be unset |
| `SMS_PROVIDER` / `SMS_WEBHOOK_URL` / `SMS_WEBHOOK_TOKEN` | Password-reset SMS delivery | `webhook` + URL |
| `BREVO_API_KEY` / `EMAIL_FROM` / `EMAIL_FROM_NAME` (or `SMTP_*`) | Password-reset email delivery | Configure for email resets |
| `TRUSTED_HOSTS` | Comma-separated Host allow-list | Explicit hostnames, no `*` |
| `TRUST_PROXY_HEADERS` | Trust `X-Forwarded-For` (only behind Nginx overwrite) | `true` behind proxy |
| `CORS_ORIGINS` | Comma-separated allowed origins | Set to app/web origins if needed |
| `PAYMENT_KEY_ID` / `PAYMENT_KEY_SECRET` / `PAYMENT_WEBHOOK_SECRET` | Razorpay integration | Set for payments |
| `LLM_API_KEY` / `LLM_MODEL` / `LLM_FALLBACK_MODELS` / `EMBEDDING_MODEL` | LiteLLM AI providers | Set for AI endpoints |
| `S3_BUCKET` / `S3_REGION` / `S3_ENDPOINT_URL` / keys / `CDN_BASE_URL` | Media storage | S3 for multi-instance deployments |
| `SENTRY_DSN`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `METRICS_TOKEN` | Observability | Per environment |
| `PHOTO_AUTO_APPROVE` | Skip photo moderation | `false` |

Unconfigured optional providers fail honestly (`503 ai_not_configured`, `payment_not_configured`,
etc.) — they never simulate success. See [docs/deployment.md](docs/deployment.md) and
[.env.example](.env.example).

## Verification

```bash
.venv/bin/ruff check app migrations tests scripts loadtests
.venv/bin/mypy app
.venv/bin/pytest -q --cov=app --cov-report=term-missing
```

Current local results (2026-12-23): 76 tests pass, 93% line coverage, Ruff and mypy clean. Load
baseline: 858 requests / 0 failures / 28.6 req/s at 50 simulated users (aggregate p95 160 ms, p99
280 ms) on a local laptop against an isolated database. See [docs/performance.md](docs/performance.md).

## Legacy data migration (one-time)

The legacy Django tables are additive and untouched. FastAPI owns a normalized schema with UUIDs
preserved:

```bash
.venv/bin/alembic upgrade head
.venv/bin/python -m scripts.migrate_django_data   # idempotent copy from legacy tables
.venv/bin/python -m scripts.seed_plans
```

Verified on the local development database: 7 users and 6 profiles copied with original UUIDs;
the FastAPI server authenticated a copied user and served their profile, discovery, shortlists,
interests, conversations, notifications and photo upload. Legacy Django tables remain as backup
and are not used by FastAPI. See [docs/migration-plan.md](docs/migration-plan.md).

## Project layout

```
app/
  api/v1/router.py          # API composition
  core/                     # settings, security, middleware, exceptions, logging
  domains/                  # authentication, profiles, matching, interests, favorites,
                            # messaging, notifications, payments, subscriptions, media,
                            # moderation, analytics, ai
  infrastructure/           # database models/session, Redis cache, storage, AI providers
  websocket/                # connection manager, handlers, presence
  workers/                  # Celery app, queues, schedules and tasks
migrations/                 # Alembic environment and versions
scripts/                    # legacy data copy, plan seeding
tests/                      # API, WebSocket, worker and infrastructure tests
loadtests/                  # Locust scenarios
docs/                       # API, deployment, security, performance, migration plan
```

## Documentation

- [API contract](docs/api.md)
- [Database & ER diagram](docs/database.md)
- [Deployment](docs/deployment.md)
- [Security](docs/security.md)
- [Performance & load tests](docs/performance.md)
- [Migration plan](docs/migration-plan.md)
