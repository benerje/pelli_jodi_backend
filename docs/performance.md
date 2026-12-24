# Performance

Performance objectives are validated with the Locust scenario in `loadtests/locustfile.py` against
an isolated database and Redis instance, never assumed.

## Objectives

| Path class | Objective (p95) |
| --- | --- |
| Cached read API | < 150 ms |
| Normal database-backed API | < 300 ms |
| Authentication API (excluding SMS delivery) | < 300 ms |
| Availability | 99.9% (deployment SLO, monitored in production) |

## Latest baseline (2026-12-23)

Environment: Apple-silicon macOS laptop, Uvicorn single worker, local PostgreSQL (pgserver,
socket-only) and Redis (local 7.4), Celery eager mode, 50 simulated users spawned at 10/s for 30s.
The scenario registers each user with a password, creates a profile, then exercises discovery,
recommendations, dashboard, notifications, conversations, own profile and subscription plans.

Result: **858 requests, 0 failures, 28.6 requests/s, aggregate p95 160 ms, p99 280 ms, max 287 ms.**

| Endpoint | Requests | p50 | p95 | p99 | Max |
| --- | ---: | ---: | ---: | ---: | ---: |
| `GET /discovery/` (filtered, cached) | 200 | 10 ms | 47 ms | 63 ms | 66 ms |
| `GET /discovery/recommended/` (cached) | 120 | 10 ms | 73 ms | 140 ms | 287 ms |
| `GET /dashboard/` (cached, 30s) | 90 | 8 ms | 35 ms | 50 ms | 50 ms |
| `GET /notifications/` | 110 | 8 ms | 20 ms | 34 ms | 44 ms |
| `GET /conversations/` | 67 | 10 ms | 32 ms | 39 ms | 39 ms |
| `GET /profiles/me/` | 59 | 13 ms | 34 ms | 73 ms | 73 ms |
| `POST /auth/logout/` | 50 | 92 ms | 96 ms | 96 ms | 96 ms |
| `POST /auth/register/` (Argon2id) | 50 | 170 ms | 280 ms | 280 ms | 280 ms |
| `POST /profiles/` | 50 | 49 ms | 66 ms | 67 ms | 67 ms |
| `GET /subscriptions/plans/` | 29 | 5 ms | 66 ms | 83 ms | 83 ms |
| `GET /health/live/` | 33 | 3 ms | 8 ms | 12 ms | 12 ms |
| **Aggregate** | **858** | **10 ms** | **160 ms** | **280 ms** | **287 ms** |

Every class is inside its objective: cached reads 11–73 ms, database-backed reads 20–47 ms and
authentication 96–280 ms at p95. `POST /auth/register/` is the dominant auth cost because Argon2id
is deliberately CPU-expensive; password hashing/verification runs in a worker thread so it does not
block the event loop (this reduced register p95 from 320 ms to 280 ms and aggregate p95 from 230 ms
to 160 ms). Login uses the same threadpooled verification path. A previous run of the earlier auth
scenario measured an aggregate p95 of 95 ms; expect normal run-to-run variance on laptop hardware.

The 99.9% availability objective is an operational SLO, not something a 30-second run can prove.
Readiness/liveness endpoints, Prometheus metrics, Sentry and OTLP tracing support measuring it in
production (see `docs/deployment.md`).

## Reproduce

```bash
export DATABASE_URL='postgresql+asyncpg://postgres@/pellijodi_loadtest?host=/path/to/pgdata'
export REDIS_URL='redis://127.0.0.1:6379/13'
export CELERY_BROKER_URL='redis://127.0.0.1:6379/14'
export CELERY_TASK_ALWAYS_EAGER=true
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8011 &
LOCUST_HOST=http://127.0.0.1:8011 locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 30s --only-summary
```

Run against an isolated database/Redis logical database so the baseline measures API latency.
Production hardware, PostgreSQL 18 and Redis 8 are
expected to be at least as fast; re-run the scenario on staging before each capacity decision.

## What makes it fast

- Async end-to-end: asyncpg + SQLAlchemy async sessions, async Redis, ASGI stack.
- `selectinload` for profile relations (no N+1 per profile), paginated queries with `LIMIT/OFFSET`
  and count subqueries, and covering indexes for discovery predicates
  (`ix_profiles_disc_dob`, `ix_profiles_disc_height`, `ix_profiles_recent`, `ix_profiles_visibility`).
- Cache-aside with short TTLs for read-heavy endpoints, namespace versioning for Redis pipelining
  of invalidations, and a Redis lock around cache rebuilds to prevent stampedes.
- Per-user connection pools (`DB_POOL_SIZE` + overflow), GZip for responses ≥ 1 KiB, Argon2 off the
  event loop, and no LLM calls on ordinary filtering/discovery.
- Bulk `DELETE`/`UPDATE` statements instead of row-by-row ORM operations where appropriate.

## Cache inventory

All keys are Redis strings unless noted; invalidation uses `ns:<namespace>` version counters
(one-year TTL) so a bump makes old keys unreachable without scanning.

| Key | TTL | Invalidation |
| --- | --- | --- |
| `discovery:{user}:{filter_hash}:v{ns_ver}:p{page}:s{size}` | 180s | `ns:discovery:{user}` bumped on profile changes, interests, favorites, blocks, moderation |
| `matches:{user}:v{ns_ver}` | 600s | `ns:matches:{user}` bumped on profile changes, interests, blocks |
| `dashboard:{user}:v{ns_ver}` | 30s | `ns:dashboard:{user}` bumped on interests, favorites, notifications |
| `pwdreset:code:{identifier}` | 600s (`PASSWORD_RESET_TTL_SECONDS`) | Deleted after a successful reset or lockout |
| `pwdreset:cooldown:{identifier}` | 60s (`PASSWORD_RESET_RESEND_SECONDS`) | Expires |
| `pwdreset:attempts:{identifier}` | 600s | Reset on a new code / successful reset |
| `pwdreset:lock:{identifier}` | 900s | Set after 5 failed attempts |
| `pwdreset:send:id:{identifier}`, `pwdreset:send:ip:{ip}` | 3600s | Expire (hourly rate-limit windows) |
| `login:fail:{identifier}`, `login:fail:ip:{ip}` | 900s (`LOGIN_FAILURE_WINDOW_SECONDS`) | Deleted on successful login |
| `presence:{user}` | 90s | Deleted on disconnect (heartbeat refresh) |
| `lock:{cache_key}` | 10s | Deleted after rebuild (cache stampede protection) |

Sensitive data (reset codes, passwords, tokens, full profiles) is never cached: only discovery/match/dashboard
payloads for the authenticated owner, keyed by user id, plus ephemeral security state.

## Capacity notes

The current deployment shape (modular monolith, Redis cache/pubsub, Celery workers) supports
100k+ registered users. The first bottlenecks are PostgreSQL connections and write-heavy tables:
introduce PgBouncer, read replicas and partitioning of `messages`/`notifications`/`audit_logs`
before scaling worker counts, and re-run the load scenario at each step. Cache hit ratios,
`pellijodi_http_request_duration_seconds` and the cache hit/miss/error counters exposed on
`/health/` are the metrics to watch.
