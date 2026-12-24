import uuid

from starlette.requests import Request


def test_health_and_metrics_endpoints(client):
    for path in ('/health/', '/health/live/', '/health/ready/', '/api/v1/health/'):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
        body = response.json()
        assert 'data' in body
        assert body['data']['status'] == 'ok'
    health = client.get('/health/').json()['data']
    assert health['database'] is True
    assert health['redis'] is True
    assert 'hits' in health['cache']

    metrics = client.get('/metrics')
    assert metrics.status_code == 200
    assert 'pellijodi_http_requests_total' in metrics.text
    assert 'pellijodi_http_request_duration_seconds' in metrics.text


def test_metrics_token_protection(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), 'metrics_token', 'metrics-secret')
    assert client.get('/metrics').status_code == 401
    assert client.get('/metrics', headers={'Authorization': 'Bearer wrong'}).status_code == 401
    allowed = client.get('/metrics', headers={'Authorization': 'Bearer metrics-secret'})
    assert allowed.status_code == 200


def test_security_headers_and_request_id(client):
    supplied = client.get('/health/live/', headers={'X-Request-ID': 'req-123'})
    assert supplied.headers['X-Request-ID'] == 'req-123'
    assert supplied.headers['X-Content-Type-Options'] == 'nosniff'
    assert supplied.headers['X-Frame-Options'] == 'DENY'
    assert supplied.headers['Referrer-Policy'] == 'same-origin'
    assert 'camera=()' in supplied.headers['Permissions-Policy']

    generated = client.get('/health/live/')
    uuid.UUID(generated.headers['X-Request-ID'])


def test_trusted_host_and_structured_errors(client):
    bad_host = client.get('/health/live/', headers={'host': 'evil.example.com'})
    assert bad_host.status_code == 400

    not_found = client.get('/api/v1/does-not-exist/')
    assert not_found.status_code == 404
    body = not_found.json()
    assert body['error']['code'] == 'not_found'
    assert body['error']['message']
    assert 'details' in body['error']

    wrong_method = client.delete('/api/v1/auth/login/')
    assert wrong_method.status_code == 405
    assert wrong_method.json()['error']['code'] == 'http_error'

    unauthorized = client.get('/api/v1/profiles/me/')
    assert unauthorized.status_code == 401
    assert unauthorized.json() == {
        'error': {
            'code': 'not_authenticated',
            'message': 'Authentication is required or the session has expired.',
            'details': None,
        }
    }

    invalid = client.post('/api/v1/auth/login/', json={'identifier': 'abc', 'password': 'whatever'})
    assert invalid.status_code == 422
    error = invalid.json()['error']
    assert error['code'] == 'validation_error'
    assert isinstance(error['details'], list)
    assert error['details'][0]['loc'] == ['body', 'identifier']


def test_openapi_exposes_mobile_contract_routes(client):
    spec = client.get('/openapi.json')
    assert spec.status_code == 200
    paths = spec.json()['paths']
    expected = {
        '/api/v1/auth/register/',
        '/api/v1/auth/login/',
        '/api/v1/auth/forgot-password/',
        '/api/v1/auth/reset-password/',
        '/api/v1/auth/refresh/',
        '/api/v1/auth/logout/',
        '/api/v1/auth/logout-all/',
        '/api/v1/auth/me/',
        '/api/v1/profiles/',
        '/api/v1/profiles/me/',
        '/api/v1/profiles/me/onboarding-status/',
        '/api/v1/profiles/me/photos/',
        '/api/v1/profiles/{profile_id}/',
        '/api/v1/discovery/',
        '/api/v1/discovery/recommended/',
        '/api/v1/discovery/recently-joined/',
        '/api/v1/discovery/recently-viewed/',
        '/api/v1/interests/',
        '/api/v1/interests/received/',
        '/api/v1/interests/sent/',
        '/api/v1/interests/{interest_id}/',
        '/api/v1/shortlists/',
        '/api/v1/shortlists/{shortlist_id}/',
        '/api/v1/conversations/',
        '/api/v1/conversations/{conversation_id}/messages/',
        '/api/v1/conversations/{conversation_id}/read/',
        '/api/v1/notifications/',
        '/api/v1/notifications/preferences/',
        '/api/v1/notifications/{notification_id}/read/',
        '/api/v1/moderation/reports/',
        '/api/v1/moderation/blocks/',
        '/api/v1/dashboard/',
        '/api/v1/subscriptions/plans/',
        '/api/v1/subscriptions/me/',
        '/api/v1/payments/orders/',
        '/api/v1/payments/verify/',
        '/api/v1/payments/history/',
        '/api/v1/payments/webhook/',
        '/api/v1/admin/reports/',
    }
    missing = expected - set(paths)
    assert not missing, f'Missing contract routes: {sorted(missing)}'


def test_client_ip_only_trusts_proxy_headers_when_enabled(monkeypatch):
    from app.core.config import get_settings
    from app.domains.authentication.router import client_ip

    request = Request(
        {
            'type': 'http',
            'method': 'POST',
            'path': '/',
            'headers': [(b'x-forwarded-for', b'203.0.113.9, 198.51.100.7')],
            'client': ('10.0.0.5', 4444),
        }
    )
    settings = get_settings()
    monkeypatch.setattr(settings, 'trust_proxy_headers', False)
    assert client_ip(request) == '10.0.0.5'
    monkeypatch.setattr(settings, 'trust_proxy_headers', True)
    assert client_ip(request) == '198.51.100.7'


def test_real_request_id_validation_error_does_not_leak_traceback(client):
    response = client.post('/api/v1/auth/login/', content=b'{bad', headers={'Content-Type': 'application/json'})
    assert response.status_code == 422
    body = response.json()
    assert 'Traceback' not in response.text
    assert body['error']['code'] == 'validation_error'
