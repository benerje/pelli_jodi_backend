# API Contract

Base URL: `https://<host>/api/v1` (local development: `http://127.0.0.1:8000/api/v1`).
All paths retain their trailing slash. JSON request/response bodies use UTF-8.

## Envelopes

Success:

```json
{ "data": { "...": "..." }, "meta": { "page": 1, "page_size": 20, "total": 42, "total_pages": 3 } }
```

`meta` is present only where pagination or dataset metadata applies (lists, discovery,
recommendations). Error:

```json
{ "error": { "code": "validation_error", "message": "Please correct the highlighted fields.", "details": [] } }
```

Pagination query parameters: `page` (default 1) and `page_size` (default 20, capped at 50 for most
lists and discovery). Request/response header `X-Request-ID` is echoed or generated per request.

## Authentication

Email or phone number plus password login, with a password-reset flow. `identifier` accepts an
email address or a 10-digit Indian mobile number. `POST /auth/register/` requires `email` and
accepts an optional `mobile_number`, `password`, `full_name` and optional device fields
(`installation_id`, `platform`, `device_name`, `push_token`); `POST /auth/login/` accepts
`identifier`, `password` and the same device fields.
Both return rotating `access`/`refresh` JWTs, `token_type`, `expires_in`, `is_new_user`, `user`
(`id`, `mobile_number`, `email`), `session_id` and `profile` (or `null`). Passwords are hashed with
Argon2id; login failures are rate-limited and return a generic error.

`POST /auth/forgot-password/` accepts `identifier` and always returns a neutral message with
`expires_in`/`resend_in`; a 6-digit reset code is delivered by email (SMTP) or SMS when the account
exists. `POST /auth/reset-password/` accepts `identifier`, `code` and `new_password`, revokes all
sessions and lets the user sign in again. Development uses `PASSWORD_RESET_STATIC_CODE=654321`;
production rejects a static code.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/auth/register/` | Create an account (email or phone) and return tokens |
| POST | `/auth/login/` | Password sign-in (rate-limited per identifier/IP) |
| POST | `/auth/forgot-password/` | Request a reset code (neutral response, rate-limited) |
| POST | `/auth/reset-password/` | Set a new password with a reset code; revokes sessions |
| POST | `/auth/refresh/` | Rotate refresh token (old token revoked, replay rejected) |
| POST | `/auth/logout/` | Revoke the supplied refresh token and session |
| POST | `/auth/logout-all/` | Revoke all sessions for the current user |
| GET | `/auth/me/` | Current user and compact profile summary |
| GET | `/auth/sessions/` | Active sessions/devices |
| DELETE | `/auth/sessions/{session_id}/` | Revoke one session |
| POST | `/auth/delete-account/` | Soft-delete/deactivate account and revoke sessions |

Send `Authorization: Bearer <access>` on protected routes. Access tokens are short-lived; refresh
rotation is replay-safe. Middleware returns structured 401/403 errors rather than stack traces.

## Profiles

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/profiles/` | Create the authenticated user's profile |
| GET, PATCH | `/profiles/me/` | Read/update own full profile |
| GET | `/profiles/me/onboarding-status/` | Completion status, missing sections, next step |
| GET | `/profiles/{profile_id}/` | Public profile respecting visibility/blocks/private photos |
| GET, POST | `/profiles/me/photos/` | List/upload photos (JPEG/PNG/WebP, size limits) |
| POST | `/profiles/me/photos/presign/` | Presigned S3 upload URL when S3 is configured |
| PATCH, DELETE | `/profiles/me/photos/{photo_id}/` | Promote/set privacy (PATCH); delete (DELETE) |
| GET | `/profiles/me/verification/` | Verification status, verified date and latest request |
| POST | `/profiles/me/verification/` | Submit an identity document (multipart `document_type`, `document`) for review |

Own profile responses include nested `location`, `religion`, `education`, `occupation`, `family`,
`lifestyle`, `preferences` (including `min_income`/`max_income`) and `photos`, plus
`verification_status` and `verified`. Public profiles expose privacy-filtered fields plus `about`,
`photos`, `lifestyle_detail`, `verified`, `income_range` (only when `show_income`),
`interest_status`, `is_shortlisted`, and nested detail objects where applicable. Creating/updating a
profile recalculates completion and invalidates discovery/match caches.

Verification document types: `government_id`, `passport`, `driving_license`, `aadhaar`. Documents are
stored privately, are accessible only to staff reviewers, and are never returned by user endpoints.
A profile can have one pending request at a time; rejected users may resubmit.

## Discovery and matching

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/discovery/` | Paginated filtered discovery/search |
| GET | `/discovery/recommended/` | Cached match recommendations with score/reasons |
| GET | `/discovery/recently-joined/` | Recently joined profiles (recent sort) |
| GET | `/discovery/recently-viewed/` | Profiles the viewer recently opened |

Discovery filters: `gender`, `min_age`, `max_age`, `min_height_cm`, `max_height_cm`, `religion`,
`community`, `mother_tongue`, `education`, `occupation`, `marital_status`, `state`, `city`,
`min_income`, `verified` (`true` restricts to verified profiles), `query`, `sort` (`recent`,
`age_asc`, `age_desc`, `income_desc`), `page`,
`page_size`. Defaults show active, public, non-deleted, opposite-gender candidates excluding
blocked users and users with declined interests. Recommendations respect all viewer preference
lists (religion, community, mother tongue, education, occupation, marital status, state, city)
and age/height ranges.

## Interests and shortlists

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/interests/` | Send interest (`profile_id`, optional `message`) |
| GET | `/interests/received/`, `/interests/sent/` | Paginated interest lists with profile data |
| PATCH | `/interests/{interest_id}/` | Receiver responds `{ "action": "accept" \| "decline" }`; accept creates a conversation |
| GET, POST | `/shortlists/` | List / add shortlist (`profile_id`) |
| DELETE | `/shortlists/{shortlist_id}/` | Remove shortlist |

Interest list items contain `id`, `status`, `message`, `direction`, `created_at`,
`responded_at` and `profile`. Accepting an interest returns the updated interest including
`conversation_id`.

## Messaging

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/conversations/` | Paginated conversations with other profile, unread count, last message |
| GET | `/conversations/{conversation_id}/messages/` | Paginated message history |
| POST | `/conversations/{conversation_id}/messages/` | Send `{ "body": "..." }` |
| PATCH | `/conversations/{conversation_id}/read/` | Mark inbound messages read; returns `marked_read` |

WebSocket:

- `ws://<host>/ws/chat/{conversation_id}?token=<access_token>` — sends `ready`, `presence`,
  `typing`, `read`, `ack` and `error` events. Client events: `message` (`body`), `typing`
  (`is_typing`), `read`, `ping` (`pong`). Malformed JSON/non-object/unknown events return an
  `error` event without closing the socket. Invalid token closes with code `4401`; unavailable
  conversation closes with `4404`.
- `ws://<host>/ws/notifications?token=<access_token>` — sends `ready` and `notification` events
  for newly created notifications.

Redis Pub/Sub carries cross-process realtime events; presence is tracked in Redis.

## Notifications

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/notifications/` | Paginated notifications; `unread=true` filters unread |
| GET, PATCH | `/notifications/preferences/` | Read/update push/email/SMS and category preferences |
| PATCH | `/notifications/{notification_id}/read/` | Mark one notification read |
| GET | `/dashboard/` | Counts: received/sent interests, shortlists, unread notifications, completion |

Notifications are persisted, delivered over WebSocket, and pushed to Expo only when a device
push token exists and push is enabled. Without a device they remain `in-app`; provider failures
are marked failed and retried by the Celery worker.

## Subscriptions and payments

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/subscriptions/plans/` | Active plans (`code`, prices in paise/INR, duration, features) |
| GET | `/subscriptions/me/` | Active subscription with plan, or `null` |
| POST | `/payments/orders/` | Create provider order (`plan_code`, `idempotency_key`); idempotent |
| POST | `/payments/verify/` | Verify `order_id`, `payment_id`, HMAC `signature`; activates subscription |
| POST | `/payments/{payment_id}/refund/` | Refund a successful payment; cancels matching subscription |
| GET | `/payments/history/` | Paginated payment history |
| POST | `/payments/webhook/` | Razorpay webhook (raw body + `X-Razorpay-Signature`) |

Payment verification requires provider credentials. Verification checks the HMAC signature and
provider-side `order_id`, `amount`, `currency` and `captured`/`authorized` status before marking
success. Refunds validate the provider response. Webhooks verify the signature over the raw body,
deduplicate events, validate amounts/currency/order, handle `payment.captured`, `payment.failed`
and refund events, and cancel matching subscriptions. Unconfigured payments return
`503 payment_not_configured`; missing plans return `404 plan_not_found`.

## Moderation and administration

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/moderation/reports/` | Report a profile with category/reason/details |
| GET, POST | `/moderation/blocks/` | List blocked users / block `{ "user_id": "..." }` |
| DELETE | `/moderation/blocks/{user_id}/` | Unblock |
| GET | `/admin/reports/` | Staff-only report queue (optional `status`) |
| POST | `/admin/profiles/{profile_id}/suspend/` | Staff-only suspend profile |
| POST | `/admin/profiles/{profile_id}/restore/` | Staff-only restore profile |
| GET | `/admin/verifications/` | Staff-only verification queue (`status=pending` by default) |
| GET | `/admin/verifications/{verification_id}/document/` | Staff-only document bytes (`no-store`, audited) |
| POST | `/admin/verifications/{verification_id}/approve/` | Staff-only approve; sets the profile verified |
| POST | `/admin/verifications/{verification_id}/reject/` | Staff-only reject with a required `reason` |

## AI endpoints

All require a completed profile and a configured LiteLLM provider/model; otherwise they return
`503 ai_not_configured` (or `503 ai_provider_error` for upstream failures) and never fabricate
output. Daily budget enforcement returns `429 rate_limited`.

| Method | Path | Body / purpose |
| --- | --- | --- |
| POST | `/ai/profile-description/` | `{ "save": false }` generate introduction; optionally save |
| POST | `/ai/profile-quality/` | Score, summary and suggestions |
| POST | `/ai/translate/` | `{ "text": "...", "target_language": "..." }` |
| POST | `/ai/moderate/` | `{ "text": "..." }` safety classification |
| POST | `/ai/embed-profile/` | Create/update 1536-dim pgvector embedding for own profile |
| POST | `/ai/semantic-search/` | `{ "query": "...", "limit": 10 }` cosine similarity over visible profiles |

## System endpoints

| Path | Notes |
| --- | --- |
| `/health/`, `/health/live/`, `/health/ready/`, `/api/v1/health/` | DB/Redis status; readiness returns 503 if DB is unavailable |
| `/metrics` | Prometheus text format; requires `Authorization: Bearer <METRICS_TOKEN>` when token set |
| `/media/...` | Local-disk media mode only (not mounted when `S3_BUCKET` is set) |

## Common error codes

`validation_error` (422), `not_authenticated` (401), `permission_denied` (403), `not_found`
(404), `profile_not_found` (400/404), `rate_limited` (429), `invalid_reset_code`, `account_unavailable`,
`account_exists`, `weak_password`,
`photo_too_large`, `invalid_photo_type`, `invalid_image`, `payment_not_configured`,
`payment_order_failed`, `payment_not_found`, `payment_refunded`, `payment_mismatch`,
`payment_not_successful`, `refund_failed`, `refund_not_allowed`, `invalid_webhook_payload`,
`ai_not_configured`, `ai_provider_error`, `http_error` (404/405), `server_error` (500),
`request_timeout` (504), `invalid_document_type`, `verification_pending`, `already_verified`,
`verification_not_found`, `verification_not_pending`, `reason_required`. The mobile client surfaces
`error.message` directly.
