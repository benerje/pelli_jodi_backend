# Database architecture

PostgreSQL is the system of record. The schema is owned by Alembic (`migrations/`) and modelled with
SQLAlchemy 2.0 in `app/infrastructure/database/models.py`.

- PostgreSQL 18 in production/CI (`pgvector/pgvector:pg18`); local development may use an older
  PostgreSQL as long as the `vector` extension is available.
- All primary keys are application-generated UUIDs (`uuid.uuid4`) stored in `uuid` columns.
- `created_at` / `updated_at` are timezone-aware (`timestamptz`) and set by the application.
- Soft deletion is used only for `profiles` (`is_deleted`, `deleted_at`). Account deletion also
  deactivates the user and revokes sessions; rows are retained for legal/audit reasons.
- `JSON`/`JSONB` is limited to genuinely flexible payloads: recommendation reasons, notification
  data, plan features, raw provider responses and webhook payloads, and audit metadata.
- `pgvector` is used only by `profile_embeddings.embedding` (`vector(1536)`).
- Async access uses `asyncpg` through SQLAlchemy; Alembic and data-copy scripts use `psycopg 3`.

## ER diagram (core relationships)

```mermaid
erDiagram
    users ||--o| profiles : "owns (1:1)"
    users ||--o{ devices : "installs"
    users ||--o{ user_sessions : "opens"
    devices ||--o{ user_sessions : "identifies"
    users ||--o{ login_history : "logs"

    profiles ||--o| profile_locations : "has"
    profiles ||--o| profile_religions : "has"
    profiles ||--o| education_details : "has"
    profiles ||--o| career_details : "has"
    profiles ||--o| family_details : "has"
    profiles ||--o| lifestyle_details : "has"
    profiles ||--o| partner_preferences : "has"
    profiles ||--o{ profile_photos : "uploads"
    profiles ||--o{ profile_verifications : "requests"

    users ||--o{ interests : "sends"
    users ||--o{ interests : "receives"
    interests ||--o{ interest_responses : "answered by"
    users ||--o{ favorites : "shortlists"
    profiles ||--o{ favorites : "is shortlisted"
    users ||--o{ blocks : "blocks"
    users ||--o{ reports : "files"
    profiles ||--o{ reports : "is reported"
    users ||--o{ moderation_actions : "moderates"
    profiles ||--o{ moderation_actions : "is moderated"

    users ||--o{ profile_views : "views"
    profiles ||--o{ profile_views : "is viewed"
    users ||--o{ match_recommendations : "receives"
    profiles ||--o{ match_recommendations : "is recommended"
    profiles ||--o| profile_embeddings : "embedded as"

    users ||--o{ conversations : "participates"
    conversations ||--o{ messages : "contains"
    messages ||--o{ message_attachments : "carries"

    users ||--o| notification_preferences : "configures"
    users ||--o{ notifications : "receives"

    subscription_plans ||--o{ subscriptions : "sold as"
    users ||--o{ subscriptions : "holds"
    subscription_plans ||--o{ payments : "paid for"
    users ||--o{ payments : "pays"

    users ||--o{ ai_recommendations : "receives"
    profiles ||--o{ ai_recommendations : "is recommended"
    users ||--o{ ai_cost_records : "consumes"
    users ||--o{ revoked_tokens : "revokes"
    users ||--o{ audit_logs : "acts in"
```

`payment_webhook_events` and `alembic_version` are standalone.

## Tables by domain

### Identity and access

| Table | Purpose | Key constraints / indexes |
| --- | --- | --- |
| `users` | Account root; email/phone identity, Argon2id password hash, role, staff flag, activity | `mobile_number` and `email` unique (at least one required by `ck_user_identifier`); `password_hash`, `role`, `is_active`, `is_staff`, `last_seen_at` |
| `devices` | App installations and Expo push tokens | unique `(user_id, installation_id)` |
| `user_sessions` | Refresh-token sessions bound to a device | `(user_id, is_active)` index; `revoked_at`, `expires_at` |
| `login_history` | Successful/failed login audit | `(user_id, created_at)`, `(identifier, created_at)` |
| `revoked_tokens` | Revoked refresh-token `jti` (rotation/replay defence) | `jti` unique; `expires_at` index for cleanup |

### Profiles

| Table | Purpose | Key constraints / indexes |
| --- | --- | --- |
| `profiles` | Core profile, status/visibility, completion, verification state | `user_id` unique; check `0 <= completion_percentage <= 100`; `verification_status` index; indexes for discovery on `(status, gender, date_of_birth)`, `(status, gender, height_cm)`, `(status, created_at)`, `(status, visibility)` |
| `profile_locations` | Country/state/city | `profile_id` unique; `(state, city)` index |
| `profile_religions` | Voluntarily provided religion/community/star/gothram | `profile_id` unique; `(religion, community)` index |
| `education_details` | Highest education, field, institution | `profile_id` unique; `highest_education` index |
| `career_details` | Occupation, employer, income range | check `annual_income_min <= annual_income_max`; occupation and income indexes |
| `family_details` | Family type/status, parents, siblings | `profile_id` unique |
| `lifestyle_details` | Diet, smoking, drinking, exercise | `profile_id` unique |
| `partner_preferences` | Age/height/income ranges and multi-select preferences | check `min_age <= max_age`; `profile_id` unique |
| `profile_photos` | Object keys, variants, moderation, privacy | partial unique index enforces one primary photo per profile (`WHERE is_primary`); `(profile_id, sort_order)` index |
| `profile_verifications` | Identity-document requests and review state | `(profile_id, created_at)`, `(status, created_at)` indexes; partial unique pending request per profile (`WHERE status='pending'`) |

### Social graph

| Table | Purpose | Key constraints / indexes |
| --- | --- | --- |
| `interests` | One interest per sender→receiver pair | unique `(sender_id, receiver_id)`; check `sender_id <> receiver_id`; received/sent indexes with status |
| `interest_responses` | Accept/decline/withdraw history | FK to interest and actor |
| `favorites` | Shortlists | unique `(user_id, profile_id)`; `(user_id, created_at)` index |
| `blocks` | Directional blocks | unique `(blocker_id, blocked_id)`; check not self; reverse index |
| `reports` | Abuse reports | partial unique pending report per reporter/profile; `(status, created_at)` index |
| `moderation_actions` | Moderator decisions | FKs to moderator and profile |
| `profile_views` | Recently viewed / popularity | unique `(viewer_id, profile_id)`; `(viewer_id, last_viewed_at)` index |
| `match_recommendations` | Materialized rule-based matches | unique `(user_id, profile_id)`; `(user_id, score)` index |

### Messaging and notifications

| Table | Purpose | Key constraints / indexes |
| --- | --- | --- |
| `conversations` | One-to-one thread | unique unordered pair `(user_one_id, user_two_id)` (service sorts ids); check not self; per-participant `(user_id, last_message_at)` indexes |
| `messages` | Persistent message history, read receipts, delivery status | `(conversation_id, created_at)` index |
| `message_attachments` | Attachment metadata | FK to message |
| `notification_preferences` | Channel and category toggles | `user_id` unique |
| `notifications` | In-app/outbox records with delivery state | `(user_id, is_read, created_at)` index |

### Commerce

| Table | Purpose | Key constraints / indexes |
| --- | --- | --- |
| `subscription_plans` | Catalog and features | `code` unique |
| `subscriptions` | Entitlements | partial unique active subscription per user (`WHERE status='active'`); `(status, expires_at)` index |
| `payments` | Orders and server-verified captures | unique `(user_id, idempotency_key)`; `provider_payment_id` unique; `(user_id, created_at)` index |
| `payment_webhook_events` | Signed provider events, deduplicated | `event_id` unique |

### AI and audit

| Table | Purpose | Key constraints / indexes |
| --- | --- | --- |
| `ai_recommendations` | AI-assisted recommendations with reason | `(user_id, score)` index |
| `profile_embeddings` | 1536-dim pgvector embeddings | `profile_id` unique; cosine search in the AI service |
| `ai_cost_records` | Per-call provider/token/cost accounting | `created_at` index |
| `audit_logs` | Security/administration audit trail | `(actor_id, created_at)` index; metadata column is `metadata` |

## Transactions and integrity

- Request-scoped `AsyncSession` (`get_db`) commits in services at explicit business boundaries;
  `app/infrastructure/database/transactions.py` provides the transaction helper.
- Interest acceptance, payment verification, subscription activation and webhook processing run
  inside a single database transaction; duplicate submissions are rejected by unique constraints.
- Foreign keys use `ON DELETE CASCADE` for user-owned data, `SET NULL` for audit references and
  `RESTRICT` for plans referenced by payments/subscriptions.
- Payment idempotency is enforced by `uq_payment_idempotency`; webhook replay by `event_id` unique.

## Migrations

```bash
alembic upgrade head       # apply
alembic downgrade -1       # one step back (CI checks a full cycle)
alembic check              # assert models and schema agree
alembic revision --autogenerate -m "change"
```

`0001_initial` creates FastAPI-owned objects only (legacy Django tables are untouched so data can
be copied safely). `0002_seed_plans` seeds the subscription catalog.
`0003_verification_lifestyle` adds lifestyle details, preference income ranges and the profile
verification workflow (guarded so it is safe on both fresh and pre-existing databases). Every
schema change must be a new Alembic revision.

## Capacity notes

Indexes target the discovery predicates (status/gender/age/height), messaging pagination,
notification unread counts and payment lookups. Connection pooling is configured per process
(`DB_POOL_SIZE` + `DB_MAX_OVERFLOW`); size the pool as `(API processes × pool) + (worker
concurrency × pool) < PostgreSQL max_connections`. At 100k users, read replicas and partitioning
of high-volume tables (`messages`, `notifications`, `audit_logs`, `login_history`) are the next
scaling steps; they can be added without changing API contracts.
