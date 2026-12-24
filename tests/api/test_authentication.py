from sqlalchemy import text

from tests.conftest import engine
from tests.helpers import TEST_PASSWORD, authenticate, headers

RESET_CODE = '654321'


def register(client, identifier: str, password: str = TEST_PASSWORD, **extra):
    payload: dict = {'password': password, 'full_name': 'Test User', **extra}
    if '@' in identifier:
        payload.setdefault('email', identifier)
    else:
        payload.setdefault('mobile_number', identifier)
        payload.setdefault('email', f'{identifier}@example.com')
    return client.post('/api/v1/auth/register/', json=payload)


def login(client, identifier: str, password: str = TEST_PASSWORD, **extra):
    return client.post('/api/v1/auth/login/', json={'identifier': identifier, 'password': password, **extra})


def test_register_creates_account_and_never_returns_secrets(client):
    response = register(client, '9876543210')
    assert response.status_code == 201, response.text
    data = response.json()['data']
    assert data['is_new_user'] is True
    assert data['user']['mobile_number'] == '9876543210'
    assert data['user']['email'] == '9876543210@example.com'
    assert data['access'] and data['refresh']
    assert 'password' not in response.text.lower()

    duplicate = register(client, '9876543210')
    assert duplicate.status_code == 409
    assert duplicate.json()['error']['code'] == 'account_exists'


def test_register_with_email_normalizes_and_logs_in(client):
    registered = register(client, 'User@Example.com')
    assert registered.status_code == 201, registered.text
    assert registered.json()['data']['user']['email'] == 'user@example.com'

    signed_in = login(client, 'user@example.com')
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()['data']['is_new_user'] is False

    wrong = login(client, 'user@example.com', password='wrong-password')
    assert wrong.status_code == 401
    assert wrong.json()['error']['code'] == 'not_authenticated'


def test_invalid_identifier_and_short_password_are_rejected(client):
    assert register(client, '12345').status_code == 422
    assert register(client, '9876543210', password='short').status_code == 422
    assert login(client, 'not-an-identifier', password='whatever').status_code == 422


def test_register_with_email_and_mobile_allows_login_with_either(client):
    created = register(client, '9876543210', email='Both@Example.com')
    assert created.status_code == 201, created.text
    user = created.json()['data']['user']
    assert user['email'] == 'both@example.com'
    assert user['mobile_number'] == '9876543210'

    assert login(client, '9876543210').status_code == 200
    assert login(client, 'both@example.com').status_code == 200


def test_forgot_password_sends_the_code_to_the_account_email(client, monkeypatch):
    register(client, '9876543210', email='both@example.com')
    calls: list[tuple] = []

    import app.workers.tasks.notifications as notifications

    class FakeTask:
        @staticmethod
        def delay(*args):
            calls.append(args)

    monkeypatch.setattr(notifications, 'send_password_reset', FakeTask)

    response = client.post('/api/v1/auth/forgot-password/', json={'identifier': '9876543210'})
    assert response.status_code == 200
    assert calls == [('both@example.com', 'email', RESET_CODE)]


def test_register_requires_email(client):
    response = client.post(
        '/api/v1/auth/register/',
        json={'mobile_number': '9876543210', 'password': TEST_PASSWORD, 'full_name': 'Test User'},
    )
    assert response.status_code == 422
    assert client.post(
        '/api/v1/auth/register/',
        json={'email': 'not-an-email', 'password': TEST_PASSWORD, 'full_name': 'Test User'},
    ).status_code == 422


def test_refresh_rotation_and_logout(client):
    tokens = authenticate(client, '9876543210')
    rotated = client.post('/api/v1/auth/refresh/', json={'refresh': tokens['refresh']})
    assert rotated.status_code == 200
    new_tokens = rotated.json()['data']
    assert new_tokens['refresh'] != tokens['refresh']

    replay = client.post('/api/v1/auth/refresh/', json={'refresh': tokens['refresh']})
    assert replay.status_code == 401

    assert client.post('/api/v1/auth/logout/', headers=headers(new_tokens), json={'refresh': new_tokens['refresh']}).status_code == 200
    assert client.get('/api/v1/auth/me/', headers=headers(new_tokens)).status_code == 401


def test_logout_all_revokes_sessions(client):
    first = authenticate(client, '9876543210')
    second = login(client, '9876543210').json()['data']
    response = client.post('/api/v1/auth/logout-all/', headers=headers(first), json={'refresh': first['refresh']})
    assert response.status_code == 200
    assert client.get('/api/v1/auth/me/', headers=headers(first)).status_code == 401
    assert client.get('/api/v1/auth/me/', headers=headers(second)).status_code == 401


def test_forgot_and_reset_password(client):
    tokens = authenticate(client, '9876543210')
    forgot = client.post('/api/v1/auth/forgot-password/', json={'identifier': '9876543210'})
    assert forgot.status_code == 200, forgot.text
    assert 'If an account exists' in forgot.json()['data']['message']

    wrong = client.post(
        '/api/v1/auth/reset-password/',
        json={'identifier': '9876543210', 'code': '000000', 'new_password': 'Newpass123!'},
    )
    assert wrong.status_code == 400
    assert wrong.json()['error']['code'] == 'invalid_reset_code'

    reset = client.post(
        '/api/v1/auth/reset-password/',
        json={'identifier': '9876543210', 'code': RESET_CODE, 'new_password': 'Newpass123!'},
    )
    assert reset.status_code == 200, reset.text

    assert login(client, '9876543210', password=TEST_PASSWORD).status_code == 401
    assert login(client, '9876543210', password='Newpass123!').status_code == 200
    # Existing sessions are revoked by a password reset.
    assert client.get('/api/v1/auth/me/', headers=headers(tokens)).status_code == 401


def test_forgot_password_cooldown_and_unknown_identifier_stays_generic(client):
    unknown = client.post('/api/v1/auth/forgot-password/', json={'identifier': '9000000999'})
    assert unknown.status_code == 200
    assert 'If an account exists' in unknown.json()['data']['message']

    again = client.post('/api/v1/auth/forgot-password/', json={'identifier': '9000000999'})
    assert again.status_code == 429


def test_login_failure_rate_limit(client):
    authenticate(client, '9876543210')
    for _ in range(10):
        assert login(client, '9876543210', password='wrong-password').status_code == 401
    limited = login(client, '9876543210', password='wrong-password')
    assert limited.status_code == 429
    assert limited.json()['error']['code'] == 'rate_limited'


def test_existing_phone_account_without_password_requires_reset(client):
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (id, mobile_number, is_active, is_staff, role, password_hash, created_at, updated_at)
                VALUES (gen_random_uuid(), '9111111111', true, false, 'member', '', now(), now())
                """
            )
        )
    assert login(client, '9111111111').status_code == 401

    assert client.post('/api/v1/auth/forgot-password/', json={'identifier': '9111111111'}).status_code == 200
    reset = client.post(
        '/api/v1/auth/reset-password/',
        json={'identifier': '9111111111', 'code': RESET_CODE, 'new_password': 'Freshpass123!'},
    )
    assert reset.status_code == 200, reset.text
    assert login(client, '9111111111', password='Freshpass123!').status_code == 200
