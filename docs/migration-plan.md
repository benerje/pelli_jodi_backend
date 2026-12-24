# Django → FastAPI migration plan

## Audit summary

The current backend is a Django 5.2 modular monolith with 50 URL entries and a local PostgreSQL
schema containing real seeded development data. The React Native app depends on these exact
contracts: `/api/v1/auth/*`, `/profiles/*`, `/discovery/*`, `/interests/*`, `/shortlists/*`,
`/conversations/*`, `/notifications/*`, `/subscriptions/*`, `/moderation/*`, `/dashboard/*`, wrapped
in `{data: ...}` and `{error: {code, message, details}}`.

Django components to replace: custom `accounts.User`, OTP/JWT services, Simple JWT rotation and
blacklist, profile/nested models, discovery/matchmaking queries and Redis namespaces,
interests/shortlists/conversations, notifications, subscriptions/payments schema, moderation, media
upload/tasks, analytics counters, middleware/logging/throttling and Celery tasks.

## Compatibility strategy

1. Build FastAPI in `pellijodi-backend-fastapi/` first; do not expose it as a second permanent
   production backend.
2. Keep URL paths, trailing slashes, request fields, response wrappers, pagination metadata and
   status codes stable so the existing Axios integration works without a contract change.
3. Use a new normalized schema (`users`, `profiles`, etc.) in the **same PostgreSQL database**.
   Alembic creates only missing objects; no destructive operation against Django tables.
4. Run `scripts/migrate_django_data.py` to copy users, sessions, profiles and business data with
   original UUIDs, then verify row counts and API reads. Legacy Django tables remain as a backup;
   they are not used by FastAPI and are dropped only after an explicit verified backup decision.
5. Run unit/integration/API/WebSocket tests, execute load tests, then stop Django and start FastAPI
   on port 8000. Finally remove the Django project directory/dependencies and rename the FastAPI
   project to `pellijodi-backend/`.

## Implementation phases

- P1: FastAPI settings, app factory, exceptions, middleware, async SQLAlchemy/Alembic, Redis.
- P2: OTP/JWT/session/device auth with rotation/revocation and rate limits.
- P3: Profiles/preferences/photos and privacy-preserving discovery/matching/interests/shortlists.
- P4: REST messaging, WebSockets with Redis Pub/Sub, presence, typing and notifications.
- P5: Subscriptions/payments with server-side order verification and signed webhooks.
- P6: S3/local media, LiteLLM/pgvector AI interfaces with provider fallbacks disabled when no keys
  are configured (no fabricated AI output).
- P7: Observability, Docker/Nginx/CI, security checks, load testing and mobile cutover.

## Non-goals for the migration

No microservices, no permanent Django/FastAPI parallel production deployment, no destructive schema
rewrite, no silent API contract changes, no fake payment/SMS/AI success responses.
