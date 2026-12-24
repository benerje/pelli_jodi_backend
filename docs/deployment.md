# Deployment

## Environments

| Environment | How it runs | Notes |
| --- | --- | --- |
| Development | Local Uvicorn + local PostgreSQL/Redis | `ENVIRONMENT=development`, static reset code allowed, Celery eager by default |
| Test | Pytest with an isolated database and Redis logical DBs | `ENVIRONMENT=test`; CI uses PostgreSQL 18 + Redis 8 service containers |
| Staging | Same Docker Compose shape as production with staging secrets and hostnames | Use a copy of production data with personal data removed |
| Production | Docker Compose (below) or managed PostgreSQL/Redis behind a TLS load balancer | `ENVIRONMENT=production` enables strict settings validation |

Configuration is entirely environment-driven (`app/core/config.py`, Pydantic Settings). The app
refuses to boot in production when: debug is on, the JWT secret is weak or the development default,
a static password-reset code is configured, the SMS provider is `noop` (or `webhook` without a URL), Celery is eager,
or `TRUSTED_HOSTS` is empty/contains `*`.

## Production Docker Compose

`docker-compose.yml` defines: `postgres` (pgvector/pgvector:pg18), `redis` (redis:8-alpine with AOF),
`api` (Uvicorn behind Nginx), `worker` (Celery queues `notifications,media,ai,maintenance`), `beat`
(Celery Beat) and `nginx` (HTTP entrypoint on `${NGINX_PORT:-8000}`).

- PostgreSQL and Redis have no published ports; only Nginx is exposed.
- Named volumes persist `postgres_data`, `redis_data`, `media_data`.
- Every service has a healthcheck and `restart: unless-stopped`; `api` waits for healthy
  PostgreSQL/Redis, and worker/beat/nginx wait for a healthy API.
- The API container runs `alembic upgrade head` on start (`RUN_MIGRATIONS=true`); workers and beat
  do not, to avoid concurrent migrations.
- The API runs as a non-root user (`appuser`, uid 10001).

```bash
cd pellijodi-backend
cp .env.example .env          # fill every placeholder, never commit .env
docker compose up -d --build
docker compose ps
curl -s http://localhost:8000/health/ready/
```

Nginx terminates plain HTTP inside the compose network. Put a TLS-terminating load balancer or
managed ingress in front for HTTPS, and keep `TRUST_PROXY_HEADERS=true` only when a trusted proxy
overwrites `X-Forwarded-For` (as `docker/nginx.conf` does).

## Render deployment

The repo includes a Render Blueprint (`render.yaml`) that provisions a Docker web service and a
free Render Key Value (Redis-compatible) instance in the Singapore region:

1. In the Render Dashboard, choose **New + → Blueprint** and connect `benerje/pelli_jodi_backend`.
2. Render prompts for the secret variables marked `sync: false`:
   `DATABASE_URL` (TiDB Cloud URL), `BREVO_API_KEY`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`.
   `JWT_SECRET_KEY` is generated automatically; `TRUSTED_HOSTS` is wired to Render's external
   hostname (`RENDER_EXTERNAL_HOSTNAME`).
3. Deploy. The Docker entrypoint runs `alembic upgrade head` (`RUN_MIGRATIONS=true`) and Uvicorn
   listens on the injected `$PORT`. Check `https://<service>.onrender.com/health/ready/`.

The Blueprint starts with `ENVIRONMENT=development` so Celery runs eagerly inside the API process
(no worker dynos on the free plan) and the static password-reset code is allowed. That is for
testing only — for real users switch to `ENVIRONMENT=production`, unset
`PASSWORD_RESET_STATIC_CODE`, set `CELERY_TASK_ALWAYS_EAGER=false`, add Celery worker and beat
services on a paid instance, and configure a real SMS provider.

On Linux containers the managed-PostgreSQL CA bundle is `/etc/ssl/certs/ca-certificates.crt`
(installed in the Docker image), not the macOS `/etc/ssl/cert.pem`.

## Environment variables

`.env.example` documents the production set. Summary:

| Group | Variables |
| --- | --- |
| Runtime | `ENVIRONMENT`, `DEBUG`, `LOG_LEVEL`, `API_V1_PREFIX` |
| Database | `DATABASE_URL`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_STATEMENT_TIMEOUT_MS`, `DB_SSL_ROOT_CERT` |
| Redis/Celery | `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `CELERY_TASK_ALWAYS_EAGER` |
| Auth | `JWT_SECRET_KEY` (≥40 chars), `ACCESS_TOKEN_MINUTES`, `REFRESH_TOKEN_DAYS` |
| Password reset / SMS / email | `PASSWORD_RESET_STATIC_CODE`, `PASSWORD_RESET_TTL_SECONDS`, `PASSWORD_RESET_RESEND_SECONDS`, `PASSWORD_RESET_MAX_ATTEMPTS`, send limits, `SMS_PROVIDER`, `SMS_WEBHOOK_URL`, `SMS_WEBHOOK_TOKEN`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `BREVO_API_KEY`, `EMAIL_FROM`, `EMAIL_FROM_NAME` |
| HTTP | `TRUSTED_HOSTS`, `TRUST_PROXY_HEADERS`, `CORS_ORIGINS`, `REQUEST_TIMEOUT_SECONDS` |
| Media | `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, keys, `CDN_BASE_URL`, `MEDIA_ROOT`, `MAX_PHOTO_UPLOAD_BYTES`, `PHOTO_AUTO_APPROVE` |
| Payments | `PAYMENT_PROVIDER`, `PAYMENT_KEY_ID`, `PAYMENT_KEY_SECRET`, `PAYMENT_WEBHOOK_SECRET` |
| AI | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_FALLBACK_MODELS`, `LLM_API_KEY`, `LLM_API_BASE`, timeout/retries, `LLM_DAILY_BUDGET_USD`, `EMBEDDING_MODEL` |
| Notifications | `EXPO_PUSH_URL`, SMTP settings |
| Observability | `SENTRY_DSN`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `METRICS_TOKEN` |

Secrets belong in the orchestrator's secret store (Docker secrets, cloud secret manager, GitHub
Actions secrets), never in the repository. Unconfigured optional providers fail honestly with
`503`; they never simulate success.

For managed PostgreSQL that requires TLS (AWS RDS, TiDB Cloud, and similar), set
`DB_SSL_ROOT_CERT` to the CA bundle path (for example `/etc/ssl/cert.pem` on macOS). The async
engine then verifies the server certificate and hostname, and the synchronous Celery engine uses
`sslmode=verify-full`. The schema has been verified against TiDB Cloud's PostgreSQL-compatible
service in addition to PostgreSQL 18.

## Database lifecycle

```bash
# apply migrations manually (also runs automatically in the API container)
alembic upgrade head

# one-time legacy Django data copy (idempotent, preserves UUIDs)
python -m scripts.migrate_django_data
python -m scripts.seed_plans
```

Migration policy: never edit an applied revision; open a new one. CI applies, downgrades to base and
re-applies migrations on an empty database, then runs `alembic check` to prove models and schema
agree. The legacy Django tables are additive and untouched; they remain as backup until an explicit,
verified cutover decision.

### Backups and restore

- PostgreSQL: nightly `pg_dump -Fc` to object storage plus WAL archiving for point-in-time recovery.
  ```bash
  pg_dump -Fc "$DATABASE_URL_SYNC" -f pellijodi-$(date +%F).dump
  pg_restore --clean --if-exists -d "$DATABASE_URL_SYNC" pellijodi-$(date +%F).dump
  ```
- Redis holds reconstructible data (cache, rate limits, sessions are in PostgreSQL); AOF is enabled,
  but PostgreSQL remains the source of truth.
- Media: the `media_data` volume in single-host deployments, or the versioned S3 bucket with CDN.

## Scaling

- **API**: run multiple Uvicorn workers/containers. Uvicorn handles `SIGTERM` gracefully; the
  lifespan hooks close the Redis pool and dispose SQLAlchemy engines.
- **Connection budget**: `(API processes × (DB_POOL_SIZE + DB_MAX_OVERFLOW)) + (Celery
  concurrency × pool) < PostgreSQL max_connections`. Use a pooler (PgBouncer) before raising
  worker counts.
- **WebSockets**: cross-process events use Redis Pub/Sub, so any API instance can serve any socket;
  keep long-lived connections behind a proxy with generous read timeouts (`docker/nginx.conf`:
  3600s on `/ws/`).
- **Workers**: scale `worker` replicas or split queues (`notifications`, `media`, `ai`,
  `maintenance`) into separate deployments. `beat` must run exactly once.
- **Reads**: PostgreSQL read replicas for discovery/read-heavy traffic; Redis is a cache, not a
  source of truth.
- **Next steps at 100k+ users**: managed PostgreSQL (with pgvector), managed Redis, S3+CDN media,
  horizontal API autoscaling, and extraction of AI/notification workers into separate services.

## Health, readiness and observability

- `/health/live/` liveness (no dependencies), `/health/` and `/health/ready/` readiness (database
  ping, Redis status, cache hit/miss/error counters; 503 when the database is unavailable).
- `/metrics` Prometheus text output (`pellijodi_http_requests_total`,
  `pellijodi_http_request_duration_seconds`), protected by `METRICS_TOKEN` when set.
- Sentry for exceptions (`send_default_pii=False`) and OpenTelemetry OTLP traces when configured.
- Structured JSON request logs with `request_id`, method, path, status and duration; `X-Request-ID`
  is accepted or generated and echoed.

## CI/CD

`.github/workflows/ci.yml` runs on push/PR: Ruff (including security rules), mypy, Alembic
upgrade/check/downgrade/upgrade/base/upgrade against PostgreSQL 18, the Pytest suite with coverage
(`--cov-fail-under=75`), and `docker compose config` validation. Deployment is environment-specific:
build the image once, push to the registry, then run the compose/managed deployment with
environment secrets, applying migrations before rolling API containers.

## Mobile integration

The Expo app reads `EXPO_PUBLIC_API_URL` (default `http://127.0.0.1:8000/api/v1` on iOS and
`http://10.0.2.2:8000/api/v1` on Android emulators). Point staging/production builds at the public
HTTPS API; no contract change is required. Create `pellijodi-mobile/.env.example`-style `.env`:

```bash
EXPO_PUBLIC_API_URL=https://<service>.onrender.com/api/v1
```

Expo inlines `EXPO_PUBLIC_*` at bundle time, so restart Metro with `npx expo start -c` after
changing it. `TRUSTED_HOSTS` on the backend must include the hostname the app calls.
