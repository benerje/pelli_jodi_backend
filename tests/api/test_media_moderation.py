from io import BytesIO

from PIL import Image

from tests.helpers import headers, make_user, set_staff, upload_photo_bytes


def jpeg_bytes() -> bytes:
    buffer = BytesIO()
    Image.new('RGB', (48, 48), color=(10, 140, 90)).save(buffer, format='JPEG')
    return buffer.getvalue()


def test_photo_upload_validation_errors(client):
    tokens, _ = make_user(client, '9400000001', profile_overrides={'gender': 'male'})
    auth = headers(tokens)

    wrong_type = client.post(
        '/api/v1/profiles/me/photos/',
        headers=auth,
        files={'photo': ('note.txt', b'hello', 'text/plain')},
    )
    assert wrong_type.status_code == 400
    assert wrong_type.json()['error']['code'] == 'invalid_photo_type'

    corrupt = client.post(
        '/api/v1/profiles/me/photos/',
        headers=auth,
        files={'photo': ('fake.jpg', b'definitely not a jpeg', 'image/jpeg')},
    )
    assert corrupt.status_code == 400
    assert corrupt.json()['error']['code'] == 'invalid_image'

    png = BytesIO()
    Image.new('RGB', (32, 32), color=(255, 0, 0)).save(png, format='PNG')
    stored = client.post(
        '/api/v1/profiles/me/photos/',
        headers=auth,
        files={'photo': ('pic.png', png.getvalue(), 'image/png')},
    )
    assert stored.status_code == 201, stored.text
    assert stored.json()['data']['url'].endswith('.png')

    unauthenticated = client.post(
        '/api/v1/profiles/me/photos/',
        files={'photo': ('test.jpg', jpeg_bytes(), 'image/jpeg')},
    )
    assert unauthenticated.status_code == 401


def test_photo_update_primary_private_and_delete(client):
    tokens, _ = make_user(client, '9400000002', profile_overrides={'gender': 'female'})
    auth = headers(tokens)
    first = upload_photo_bytes(client, tokens)
    second = upload_photo_bytes(client, tokens, is_private=True)
    assert first['is_primary'] is True
    assert second['is_primary'] is False
    assert second['is_private'] is True

    promoted = client.patch(
        f"/api/v1/profiles/me/photos/{second['id']}/", headers=auth, json={'is_primary': True, 'is_private': False}
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()['data']['is_primary'] is True
    assert promoted.json()['data']['is_private'] is False

    listing = client.get('/api/v1/profiles/me/photos/', headers=auth).json()['data']
    primaries = [photo for photo in listing if photo['is_primary']]
    assert len(primaries) == 1 and primaries[0]['id'] == second['id']

    # Never demote via PATCH is_primary=False.
    demote = client.patch(f"/api/v1/profiles/me/photos/{second['id']}/", headers=auth, json={'is_primary': False})
    assert demote.json()['data']['is_primary'] is True

    # Another user cannot modify or delete the photos.
    viewer, _ = make_user(client, '9400000003', profile_overrides={'gender': 'male'})
    forbidden = client.patch(
        f"/api/v1/profiles/me/photos/{first['id']}/", headers=headers(viewer), json={'is_primary': True}
    )
    assert forbidden.status_code == 404
    assert client.delete(f"/api/v1/profiles/me/photos/{first['id']}/", headers=headers(viewer)).json()['data'] == {
        'deleted': True
    }
    assert len(client.get('/api/v1/profiles/me/photos/', headers=auth).json()['data']) == 2
    assert client.patch('/api/v1/profiles/me/photos/not-a-uuid/', headers=auth, json={}).status_code == 422

    deleted = client.delete(f"/api/v1/profiles/me/photos/{second['id']}/", headers=auth)
    assert deleted.status_code == 200
    remaining = client.get('/api/v1/profiles/me/photos/', headers=auth).json()['data']
    assert len(remaining) == 1
    assert remaining[0]['id'] == first['id']
    assert remaining[0]['is_primary'] is True

    delete_missing = client.delete(f"/api/v1/profiles/me/photos/{second['id']}/", headers=auth)
    assert delete_missing.status_code == 200


def test_presign_requires_and_uses_storage_config(client, monkeypatch):
    from app.core.config import get_settings
    from app.infrastructure.storage.service import s3_client

    tokens, _ = make_user(client, '9400000004', profile_overrides={'gender': 'male'})
    auth = headers(tokens)
    settings = get_settings()
    missing = client.post('/api/v1/profiles/me/photos/presign/', headers=auth, json={'content_type': 'image/jpeg'})
    assert missing.status_code == 503
    assert missing.json()['error']['code'] == 'storage_not_configured'

    monkeypatch.setattr(settings, 's3_bucket', 'test-bucket')
    monkeypatch.setattr(settings, 's3_region', 'ap-south-1')
    monkeypatch.setattr(settings, 's3_access_key_id', 'test-key')
    monkeypatch.setattr(settings, 's3_secret_access_key', 'test-secret')
    s3_client.cache_clear()
    try:
        response = client.post(
            '/api/v1/profiles/me/photos/presign/', headers=auth, json={'content_type': 'image/jpeg'}
        )
        assert response.status_code == 200, response.text
        data = response.json()['data']
        assert data['object_key'].startswith(f"profiles/{tokens['user']['id']}/")
        assert data['object_key'].endswith('.jpg')
        assert 'test-bucket' in data['upload_url'] or 'X-Amz-Signature' in data['upload_url']
    finally:
        s3_client.cache_clear()


def test_admin_reports_suspend_restore_and_permissions(client):
    reporter, _ = make_user(client, '9410000001', profile_overrides={'gender': 'male'})
    target, target_profile = make_user(
        client, '9410000002', profile_overrides={'gender': 'female', 'full_name': 'Reported User'}
    )
    staff_tokens, _ = make_user(client, '9410000003', profile_overrides={'gender': 'male'})
    set_staff('9410000003')

    report = client.post(
        '/api/v1/moderation/reports/',
        headers=headers(reporter),
        json={'profile_id': target_profile['id'], 'reason': 'fake_profile', 'details': 'Looks fake'},
    )
    assert report.status_code == 201
    report_id = report.json()['data']['id']

    forbidden = client.get('/api/v1/admin/reports/', headers=headers(reporter))
    assert forbidden.status_code == 403
    assert forbidden.json()['error']['code'] == 'permission_denied'
    assert client.get('/api/v1/admin/reports/').status_code == 401

    listing = client.get('/api/v1/admin/reports/', headers=headers(staff_tokens), params={'status': 'pending'})
    assert listing.status_code == 200
    rows = listing.json()['data']
    assert [row['id'] for row in rows] == [report_id]
    assert rows[0]['reason'] == 'fake_profile'
    assert rows[0]['reported_profile_id'] == target_profile['id']

    suspended = client.post(
        f"/api/v1/admin/profiles/{target_profile['id']}/suspend/",
        headers=headers(staff_tokens),
        json={'reason': 'Confirmed fake profile'},
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()['data']['status'] == 'suspended'
    assert client.get(f"/api/v1/profiles/{target_profile['id']}/", headers=headers(reporter)).status_code == 404
    assert client.get('/api/v1/discovery/', headers=headers(reporter)).json()['data'] == []

    restored = client.post(
        f"/api/v1/admin/profiles/{target_profile['id']}/restore/",
        headers=headers(staff_tokens),
        json={'reason': 'Appeal accepted'},
    )
    assert restored.status_code == 200
    assert restored.json()['data']['status'] == 'active'
    assert client.get(f"/api/v1/profiles/{target_profile['id']}/", headers=headers(reporter)).status_code == 200

    missing = client.post(
        '/api/v1/admin/profiles/11111111-1111-1111-1111-111111111111/suspend/',
        headers=headers(staff_tokens),
        json={'reason': 'Missing profile'},
    )
    assert missing.status_code == 404
    invalid = client.post(
        f"/api/v1/admin/profiles/{target_profile['id']}/suspend/",
        headers=headers(staff_tokens),
        json={'reason': ''},
    )
    assert invalid.status_code == 422
