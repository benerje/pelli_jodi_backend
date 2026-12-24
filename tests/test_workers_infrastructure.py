import asyncio
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text

from app.core.config import get_settings
from app.workers.tasks import maintenance, media, notifications
from tests.conftest import engine
from tests.helpers import make_user, seed_plan


def run_task(task, *args):
    """Execute an eager Celery task and return its value (binding `self` when required)."""
    result = task.apply(args=args)
    assert result.successful(), result.traceback
    return result.get()


def test_maintenance_tasks_expire_and_cleanup(client):
    make_user(client, '9700000001', profile_overrides={'gender': 'male'})
    plan_id = seed_plan('gold')
    with engine.begin() as connection:
        user_id = connection.execute(text("SELECT id FROM users WHERE mobile_number = '9700000001'")).scalar_one()
        connection.execute(
            text(
                """
                INSERT INTO subscriptions (id, user_id, plan_id, status, started_at, expires_at, auto_renew, created_at, updated_at)
                VALUES (gen_random_uuid(), :user_id, :plan_id, 'active', now() - interval '60 days', now() - interval '1 day', false, now(), now())
                """
            ),
            {'user_id': user_id, 'plan_id': plan_id},
        )
        connection.execute(
            text(
                """
                INSERT INTO login_history (id, user_id, identifier, ip_address, user_agent, success, failure_reason, created_at)
                VALUES (gen_random_uuid(), :user_id, '9700000001', '127.0.0.1', 'test', true, '', now() - interval '120 days'),
                       (gen_random_uuid(), :user_id, '9700000001', '127.0.0.1', 'test', true, '', now() - interval '1 day')
                """
            ),
            {'user_id': user_id},
        )
        connection.execute(
            text(
                """
                INSERT INTO revoked_tokens (id, jti, user_id, expires_at, revoked_at)
                VALUES (gen_random_uuid(), :old_jti, :user_id, now() - interval '1 day', now() - interval '2 days'),
                       (gen_random_uuid(), :live_jti, :user_id, now() + interval '1 day', now())
                """
            ),
            {'user_id': user_id, 'old_jti': f'old-{uuid4()}', 'live_jti': f'live-{uuid4()}'},
        )

    assert maintenance.expire_subscriptions() == 1
    assert maintenance.cleanup_login_history() == 1
    assert maintenance.cleanup_revoked_tokens() == 1

    with engine.connect() as connection:
        status = connection.execute(
            text('SELECT status FROM subscriptions WHERE user_id = :id'), {'id': user_id}
        ).scalar_one()
        history = connection.execute(text('SELECT count(*) FROM login_history')).scalar_one()
        old_history = connection.execute(
            text("SELECT count(*) FROM login_history WHERE created_at < now() - interval '90 days'")
        ).scalar_one()
        revoked = connection.execute(text('SELECT count(*) FROM revoked_tokens')).scalar_one()
    assert status == 'expired'
    # The recent seeded row and the authentication login history remain; the old row was purged.
    assert history == 2
    assert old_history == 0
    assert revoked == 1


def test_send_password_reset_honours_provider_configuration(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, 'sms_provider', 'noop')
    assert run_task(notifications.send_password_reset, '9876543210', 'mobile', '123456') == 'skipped'

    monkeypatch.setattr(settings, 'sms_provider', 'webhook')
    monkeypatch.setattr(settings, 'sms_webhook_url', 'https://sms.example.com/send')
    monkeypatch.setattr(settings, 'sms_webhook_token', 'sms-token')
    calls: list[tuple] = []

    def fake_post_json(url, payload, token=None, timeout=8):
        calls.append((url, payload, token, timeout))
        return 202

    monkeypatch.setattr(notifications, '_post_json', fake_post_json)
    assert run_task(notifications.send_password_reset, '9876543210', 'mobile', '654321') == 'sent'
    assert calls == [
        (
            'https://sms.example.com/send',
            {
                'to': '+919876543210',
                'message': 'Your PelliJodi password reset code is 654321. It expires in 10 minutes.',
                'reference': 'password-reset',
            },
            'sms-token',
            8,
        )
    ]


def test_send_password_reset_email(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, 'smtp_host', None)
    assert run_task(notifications.send_password_reset, 'user@example.com', 'email', '123456') == 'skipped'
    recorded: dict = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            recorded['connect'] = (host, port, timeout)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            recorded['tls'] = True

        def login(self, username, password):
            recorded['login'] = (username, password)

        def send_message(self, message):
            recorded['message'] = message.as_string()

    monkeypatch.setattr(settings, 'smtp_host', 'smtp.example.com')
    monkeypatch.setattr(notifications.smtplib, 'SMTP', FakeSMTP)
    assert run_task(notifications.send_password_reset, 'user@example.com', 'email', '123456') == 'sent'
    assert recorded['connect'] == ('smtp.example.com', 587, 15)
    assert recorded['tls'] is True
    assert 'user@example.com' in recorded['message']
    assert '123456' in recorded['message']


def test_send_password_reset_uses_brevo_when_configured(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, 'brevo_api_key', 'test-brevo-key')
    recorded: list[dict] = []

    class FakeResponse:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=0):
        recorded.append(
            {'url': request.full_url, 'headers': dict(request.header_items()), 'body': request.data}
        )
        return FakeResponse()

    monkeypatch.setattr(notifications.urllib.request, 'urlopen', fake_urlopen)
    assert run_task(notifications.send_password_reset, 'user@example.com', 'email', '123456') == 'sent'
    assert recorded[0]['url'] == 'https://api.brevo.com/v3/smtp/email'
    assert recorded[0]['headers']['Api-key'] == 'test-brevo-key'
    assert b'user@example.com' in recorded[0]['body']
    assert b'123456' in recorded[0]['body']


def test_provider_webhook_requires_http_scheme():
    for url in ('file:///etc/passwd', 'ftp://example.com/send', 'not-a-url'):
        with pytest.raises(ValueError):
            notifications._post_json(url, {'ok': True})


def test_deliver_notification_updates_delivery_status(client, monkeypatch):
    tokens, _ = make_user(client, '9700000010', create=False)
    assert tokens
    with engine.begin() as connection:
        user_id = connection.execute(text("SELECT id FROM users WHERE mobile_number = '9700000010'")).scalar_one()
        notification_id = connection.execute(
            text(
                """
                INSERT INTO notifications (id, user_id, category, title, body, data, is_read, delivery_status, created_at, updated_at)
                VALUES (gen_random_uuid(), :user_id, 'interest', 'Hello', 'Body', '{}'::json, false, 'queued', now(), now())
                RETURNING id
                """
            ),
            {'user_id': user_id},
        ).scalar_one()

    # No registered push token: stays in-app and is marked accordingly.
    assert run_task(notifications.deliver_notification, str(notification_id)) == 'no-device'
    with engine.connect() as connection:
        status = connection.execute(
            text('SELECT delivery_status FROM notifications WHERE id = :id'), {'id': notification_id}
        ).scalar_one()
    assert status == 'in-app'

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO devices (id, user_id, installation_id, platform, name, push_token, last_seen_at, created_at, updated_at)
                VALUES (gen_random_uuid(), :user_id, 'install-1', 'android', 'Pixel', 'ExponentPushToken[abc]', now(), now(), now())
                """
            ),
            {'user_id': user_id},
        )
        connection.execute(
            text("UPDATE notifications SET delivery_status = 'queued' WHERE id = :id"), {'id': notification_id}
        )

    sent: list[tuple] = []

    def fake_post_json(url, payload, token=None, timeout=8):
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(notifications, '_post_json', fake_post_json)
    assert run_task(notifications.deliver_notification, str(notification_id)) == 'sent'
    assert sent[0][0] == get_settings().expo_push_url
    assert sent[0][1][0]['to'] == 'ExponentPushToken[abc]'
    assert sent[0][1][0]['title'] == 'Hello'
    with engine.connect() as connection:
        status = connection.execute(
            text('SELECT delivery_status FROM notifications WHERE id = :id'), {'id': notification_id}
        ).scalar_one()
    assert status == 'sent'
    # Already sent notifications are not re-delivered.
    assert run_task(notifications.deliver_notification, str(notification_id)) == 'sent'
    assert len(sent) == 1

    # Disabled push preference keeps the next notification in-app even with a device token.
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO notification_preferences (id, user_id, push_enabled, email_enabled, sms_enabled,
                    interest_notifications, message_notifications, recommendation_notifications, created_at, updated_at)
                VALUES (gen_random_uuid(), :user_id, false, false, false, true, true, true, now(), now())
                """
            ),
            {'user_id': user_id},
        )
        next_id = connection.execute(
            text(
                """
                INSERT INTO notifications (id, user_id, category, title, body, data, is_read, delivery_status, created_at, updated_at)
                VALUES (gen_random_uuid(), :user_id, 'message', 'Hi', 'Body', '{}'::json, false, 'queued', now(), now())
                RETURNING id
                """
            ),
            {'user_id': user_id},
        ).scalar_one()
    assert run_task(notifications.deliver_notification, str(next_id)) == 'no-device'
    assert len(sent) == 1


def test_photo_variant_task_creates_thumbnail_and_medium(client, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, 'media_root', tmp_path)
    tokens, _ = make_user(client, '9700000020', profile_overrides={'gender': 'female'})
    buffer = BytesIO()
    Image.new('RGB', (1600, 1200), color=(40, 90, 160)).save(buffer, format='JPEG')
    response = client.post(
        '/api/v1/profiles/me/photos/',
        headers={'Authorization': f"Bearer {tokens['access']}"},
        files={'photo': ('large.jpg', buffer.getvalue(), 'image/jpeg')},
    )
    assert response.status_code == 201, response.text
    photo_id = response.json()['data']['id']

    with engine.connect() as connection:
        row = connection.execute(
            text('SELECT object_key, thumbnail_key, medium_key FROM profile_photos WHERE id = :id'), {'id': photo_id}
        ).one()
    assert row.object_key.endswith('.jpg')
    assert row.thumbnail_key.endswith('-thumbnail.jpg')
    assert row.medium_key.endswith('-medium.jpg')
    for key in (row.object_key, row.thumbnail_key, row.medium_key):
        assert (tmp_path / key).exists(), key

    with Image.open(tmp_path / row.thumbnail_key) as thumb:
        assert max(thumb.size) <= 320
    with Image.open(tmp_path / row.medium_key) as medium:
        assert max(medium.size) <= 1024

    # Direct task run is idempotent and returns processed.
    assert run_task(media.process_photo_variants, photo_id) == 'processed'
    assert run_task(media.process_photo_variants, str(uuid4())) == 'missing'
    assert media.delete_photo_objects.run([row.thumbnail_key, 'missing/key']) == 2


def test_local_storage_round_trip(client, monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, 'media_root', tmp_path)
    monkeypatch.setattr(settings, 'cdn_base_url', None)
    monkeypatch.setattr(settings, 's3_bucket', None)
    from app.infrastructure.storage import service

    key = service.save_object('profiles/test/a.txt', b'hello', 'text/plain')
    assert key == 'profiles/test/a.txt'
    assert service.read_object(key) == b'hello'
    assert service.object_url(key) == '/media/profiles/test/a.txt'
    assert service.presigned_upload_url(key, 'text/plain') == ''
    service.delete_object(key)
    service.delete_object(key)
    assert not (tmp_path / key).exists()

    monkeypatch.setattr(settings, 'cdn_base_url', 'https://cdn.example.com/')
    assert service.object_url(key) == 'https://cdn.example.com/profiles/test/a.txt'


def test_cache_uses_local_fallback_when_redis_fails(monkeypatch):
    from app.infrastructure.cache.redis import SafeRedisCache

    local_cache = SafeRedisCache()

    async def broken_get(*args, **kwargs):
        raise RedisConnectionError('down')

    async def broken_set(*args, **kwargs):
        raise RedisConnectionError('down')

    def broken_pipeline(*args, **kwargs):
        raise RedisConnectionError('down')

    monkeypatch.setattr(local_cache.client, 'get', broken_get)
    monkeypatch.setattr(local_cache.client, 'set', broken_set)
    monkeypatch.setattr(local_cache.client, 'pipeline', broken_pipeline)

    async def scenario():
        await local_cache.set_json('fallback:key', {'value': 1}, ttl=60)
        assert await local_cache.get_json('fallback:key') == {'value': 1}
        assert await local_cache.add('fallback:lock', 1, ttl=60) is True
        assert await local_cache.add('fallback:lock', 1, ttl=60) is False
        await local_cache.delete('fallback:key')
        assert await local_cache.get_json('fallback:key') is None
        assert await local_cache.increment('fallback:count', ttl=60) == 1
        assert await local_cache.increment('fallback:count', ttl=60, amount=2) == 3
        await local_cache.close()

    asyncio.run(scenario())
    assert local_cache.metrics['errors'] >= 6
    assert local_cache.fallback.values['fallback:count'][1] == 3
