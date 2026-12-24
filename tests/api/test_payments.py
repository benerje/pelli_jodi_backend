import hashlib
import hmac
import json

import httpx

from tests.helpers import authenticate, headers, seed_plan

KEY_ID = 'rzp_test_key'
KEY_SECRET = 'rzp_test_secret'
WEBHOOK_SECRET = 'whsec_test_secret'


class RazorpayMock:
    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.order_counter = 0
        self.payment_responses: dict[str, dict] = {}
        self.order_failure = False
        self.payment_failure = False
        self.refund_response: dict = {'id': 'rfnd_test_1', 'status': 'processed'}
        self.refund_failure = False
        self._original = None

    def install(self, monkeypatch):
        self._original = httpx.AsyncClient
        original = self._original
        mock = self

        def factory(*args, **kwargs):
            kwargs.pop('auth', None)
            return original(transport=httpx.MockTransport(mock.handler), timeout=5)

        monkeypatch.setattr(httpx, 'AsyncClient', factory)

    async def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        assert request.headers.get('authorization', '').startswith('Basic ')
        path = request.url.path
        if request.method == 'POST' and path == '/v1/orders':
            if self.order_failure:
                return httpx.Response(500, json={'error': 'provider down'})
            self.order_counter += 1
            return httpx.Response(
                200,
                json={
                    'id': f'order_test_{self.order_counter}',
                    'amount': body['amount'],
                    'currency': body['currency'],
                    'status': 'created',
                },
            )
        if request.method == 'GET' and path.startswith('/v1/payments/'):
            if self.payment_failure:
                return httpx.Response(503, json={'error': 'unavailable'})
            payment_id = path.rsplit('/', 1)[-1]
            response = self.payment_responses.get(payment_id)
            if response is None:
                return httpx.Response(404, json={'error': 'not found'})
            return httpx.Response(200, json=response)
        if request.method == 'POST' and path.endswith('/refund'):
            if self.refund_failure:
                return httpx.Response(500, json={'error': 'refund failed'})
            return httpx.Response(200, json=self.refund_response)
        raise AssertionError(f'Unexpected Razorpay call: {request.method} {path}')


def configure(monkeypatch, mock: RazorpayMock | None = None) -> RazorpayMock:
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, 'payment_key_id', KEY_ID)
    monkeypatch.setattr(settings, 'payment_key_secret', KEY_SECRET)
    monkeypatch.setattr(settings, 'payment_webhook_secret', WEBHOOK_SECRET)
    mock = mock or RazorpayMock()
    mock.install(monkeypatch)
    return mock


def create_order(client, token, plan_code='gold', key='idempotency-0001'):
    response = client.post(
        '/api/v1/payments/orders/',
        headers=headers(token),
        json={'plan_code': plan_code, 'idempotency_key': key},
    )
    return response


def sign_payment(order_id: str, payment_id: str) -> str:
    return hmac.new(KEY_SECRET.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()


def sign_webhook(raw: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def post_webhook(client, payload, *, secret: str = WEBHOOK_SECRET):
    raw = json.dumps(payload).encode() if not isinstance(payload, (bytes, str)) else (
        payload.encode() if isinstance(payload, str) else payload
    )
    return client.post(
        '/api/v1/payments/webhook/',
        content=raw,
        headers={'Content-Type': 'application/json', 'X-Razorpay-Signature': sign_webhook(raw, secret)},
    )


def test_plans_and_order_idempotency(client, monkeypatch):
    seed_plan('gold', price_paise=99900)
    seed_plan('hidden', name='Hidden Plan', is_active=False)
    plans = client.get('/api/v1/subscriptions/plans/')
    assert plans.status_code == 200
    assert [plan['code'] for plan in plans.json()['data']] == ['gold']
    plan = plans.json()['data'][0]
    assert plan['price_paise'] == 99900
    assert plan['price_inr'] == 999.0
    assert plan['duration_days'] == 30

    token = authenticate(client, '9500000001')

    unconfigured = create_order(client, token)
    assert unconfigured.status_code == 503
    assert unconfigured.json()['error']['code'] == 'payment_not_configured'

    mock = configure(monkeypatch)
    assert client.post('/api/v1/payments/orders/', json={'plan_code': 'gold'}).status_code == 401
    unknown = create_order(client, token, plan_code='missing')
    assert unknown.status_code == 404
    assert unknown.json()['error']['code'] == 'plan_not_found'

    created = create_order(client, token)
    assert created.status_code == 201, created.text
    data = created.json()['data']
    assert data['provider_order_id'] == 'order_test_1'
    assert data['amount_paise'] == 99900
    assert data['currency'] == 'INR'
    assert data['key_id'] == KEY_ID
    assert len(mock.calls) == 1
    order_call = mock.calls[0]
    assert order_call[0] == 'POST' and order_call[1] == '/v1/orders'
    assert order_call[2]['amount'] == 99900 and order_call[2]['currency'] == 'INR'

    duplicate = create_order(client, token)
    assert duplicate.status_code == 201
    assert duplicate.json()['data']['payment_id'] == data['payment_id']
    assert duplicate.json()['data']['provider_order_id'] == 'order_test_1'
    assert len(mock.calls) == 1

    second = create_order(client, token, key='idempotency-0002')
    assert second.status_code == 201
    assert second.json()['data']['provider_order_id'] == 'order_test_2'
    assert len(mock.calls) == 2

    mock.order_failure = True
    failed = create_order(client, token, key='idempotency-0003')
    assert failed.status_code == 502
    assert failed.json()['error']['code'] == 'payment_order_failed'


def test_verify_payment_success_and_mismatches(client, monkeypatch):
    plan_id = seed_plan('gold', price_paise=99900)
    assert plan_id
    mock = configure(monkeypatch)
    token = authenticate(client, '9500000010')
    other = authenticate(client, '9500000011')

    created = create_order(client, token).json()['data']
    order_id = created['provider_order_id']
    good_payment = {
        'id': 'pay_test_1',
        'order_id': order_id,
        'amount': 99900,
        'currency': 'INR',
        'status': 'captured',
    }
    mock.payment_responses['pay_test_1'] = good_payment

    def verify(payment_id='pay_test_1', signature=None, target=token, order=order_id):
        return client.post(
            '/api/v1/payments/verify/',
            headers=headers(target),
            json={
                'order_id': order,
                'payment_id': payment_id,
                'signature': signature or sign_payment(order, payment_id),
            },
        )

    bad_signature = verify(signature='0' * 64)
    assert bad_signature.status_code == 403
    assert bad_signature.json()['error']['code'] == 'permission_denied'

    wrong_user = verify(target=other)
    assert wrong_user.status_code == 404
    assert wrong_user.json()['error']['code'] == 'payment_not_found'

    mock.payment_responses['pay_test_1'] = {**good_payment, 'amount': 1}
    mismatch = verify()
    assert mismatch.status_code == 400
    assert mismatch.json()['error']['code'] == 'payment_mismatch'

    mock.payment_responses['pay_test_1'] = {**good_payment, 'currency': 'USD'}
    mismatch_currency = verify()
    assert mismatch_currency.status_code == 400

    mock.payment_responses['pay_test_1'] = {**good_payment, 'order_id': 'order_other'}
    mismatch_order = verify()
    assert mismatch_order.status_code == 400

    mock.payment_responses['pay_test_1'] = {**good_payment, 'status': 'failed'}
    not_captured = verify()
    assert not_captured.status_code == 400
    assert not_captured.json()['error']['code'] == 'payment_not_successful'

    mock.payment_responses['pay_test_1'] = good_payment
    success = verify()
    assert success.status_code == 200, success.text
    assert success.json()['data'] == {'payment_id': created['payment_id'], 'status': 'success'}

    calls_after_success = len(mock.calls)
    repeated = verify()
    assert repeated.status_code == 200
    assert repeated.json()['data']['status'] == 'success'
    assert len(mock.calls) == calls_after_success

    subscription = client.get('/api/v1/subscriptions/me/', headers=headers(token))
    assert subscription.status_code == 200
    sub_data = subscription.json()['data']
    assert sub_data['status'] == 'active'
    assert sub_data['plan']['code'] == 'gold'
    assert sub_data['expires_at'] > sub_data['started_at']

    history = client.get('/api/v1/payments/history/', headers=headers(token))
    assert history.status_code == 200
    assert history.json()['meta']['total'] == 1
    assert history.json()['data'][0]['status'] == 'success'

    mock.payment_responses['pay_test_1'] = good_payment
    mock.payment_failure = True
    mock.payment_responses['pay_test_2'] = {**good_payment, 'id': 'pay_test_2'}
    created2 = create_order(client, token, key='idempotency-0010').json()['data']
    failed_provider = client.post(
        '/api/v1/payments/verify/',
        headers=headers(token),
        json={
            'order_id': created2['provider_order_id'],
            'payment_id': 'pay_test_2',
            'signature': sign_payment(created2['provider_order_id'], 'pay_test_2'),
        },
    )
    assert failed_provider.status_code == 502
    assert failed_provider.json()['error']['code'] == 'payment_verification_failed'


def test_refund_flow(client, monkeypatch):
    seed_plan('gold', price_paise=99900)
    mock = configure(monkeypatch)
    token = authenticate(client, '9500000020')
    other = authenticate(client, '9500000021')
    created = create_order(client, token).json()['data']
    order_id = created['provider_order_id']
    mock.payment_responses['pay_refund_1'] = {
        'id': 'pay_refund_1',
        'order_id': order_id,
        'amount': 99900,
        'currency': 'INR',
        'status': 'captured',
    }
    verified = client.post(
        '/api/v1/payments/verify/',
        headers=headers(token),
        json={
            'order_id': order_id,
            'payment_id': 'pay_refund_1',
            'signature': sign_payment(order_id, 'pay_refund_1'),
        },
    )
    assert verified.status_code == 200
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data']['status'] == 'active'

    wrong_user = client.post(f"/api/v1/payments/{created['payment_id']}/refund/", headers=headers(other))
    assert wrong_user.status_code == 404

    mock.refund_failure = True
    failed = client.post(f"/api/v1/payments/{created['payment_id']}/refund/", headers=headers(token))
    assert failed.status_code == 502
    assert failed.json()['error']['code'] == 'refund_failed'

    mock.refund_failure = False
    refunded = client.post(f"/api/v1/payments/{created['payment_id']}/refund/", headers=headers(token))
    assert refunded.status_code == 200, refunded.text
    assert refunded.json()['data'] == {'payment_id': created['payment_id'], 'status': 'refunded'}

    refund_call = mock.calls[-1]
    assert refund_call[0] == 'POST'
    assert refund_call[1] == '/v1/payments/pay_refund_1/refund'
    assert refund_call[2]['amount'] == 99900
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data'] is None
    assert client.get('/api/v1/payments/history/', headers=headers(token)).json()['data'][0]['status'] == 'refunded'

    again = client.post(f"/api/v1/payments/{created['payment_id']}/refund/", headers=headers(token))
    assert again.status_code == 400
    assert again.json()['error']['code'] == 'refund_not_allowed'

    verified_after = client.post(
        '/api/v1/payments/verify/',
        headers=headers(token),
        json={
            'order_id': order_id,
            'payment_id': 'pay_refund_1',
            'signature': sign_payment(order_id, 'pay_refund_1'),
        },
    )
    assert verified_after.status_code == 400
    assert verified_after.json()['error']['code'] == 'payment_refunded'


def test_webhook_capture_duplicate_validation_and_mismatch(client, monkeypatch):
    seed_plan('gold', price_paise=99900)
    configure(monkeypatch)
    token = authenticate(client, '9500000030')
    created = create_order(client, token).json()['data']
    order_id = created['provider_order_id']

    invalid = post_webhook(
        client,
        {
            'event': 'payment.captured',
            'payload': {'payment': {'entity': {'id': 'pay_wh_1', 'order_id': order_id, 'amount': 99900}}},
        },
        secret='wrong',
    )
    assert invalid.status_code == 403
    assert invalid.json()['error']['code'] == 'permission_denied'

    malformed = client.post(
        '/api/v1/payments/webhook/',
        content=b'{not-json',
        headers={'X-Razorpay-Signature': sign_webhook(b'{not-json')},
    )
    assert malformed.status_code == 400
    assert malformed.json()['error']['code'] == 'invalid_webhook_payload'

    non_object = post_webhook(client, '[]')
    assert non_object.status_code == 400

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), 'payment_webhook_secret', None)
    missing_secret = post_webhook(client, {'event': 'payment.captured', 'payload': {}})
    assert missing_secret.status_code == 503
    monkeypatch.setattr(get_settings(), 'payment_webhook_secret', WEBHOOK_SECRET)

    mismatch_payload = {
        'event': 'payment.captured',
        'payload': {
            'payment': {
                'entity': {
                    'id': 'pay_wh_mismatch',
                    'order_id': order_id,
                    'amount': 1,
                    'currency': 'INR',
                    'status': 'captured',
                }
            }
        },
    }
    mismatch = post_webhook(client, mismatch_payload)
    assert mismatch.status_code == 200
    assert mismatch.json()['data'] == {'received': True, 'duplicate': False}
    assert client.get('/api/v1/payments/history/', headers=headers(token)).json()['data'][0]['status'] == 'pending'
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data'] is None

    captured_payload = {
        'event': 'payment.captured',
        'payload': {
            'payment': {
                'entity': {
                    'id': 'pay_wh_1',
                    'order_id': order_id,
                    'amount': 99900,
                    'currency': 'INR',
                    'status': 'captured',
                }
            }
        },
    }
    captured = post_webhook(client, captured_payload)
    assert captured.status_code == 200, captured.text
    assert captured.json()['data'] == {'received': True, 'duplicate': False}
    history = client.get('/api/v1/payments/history/', headers=headers(token)).json()['data'][0]
    assert history['status'] == 'success'
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data']['status'] == 'active'

    duplicate = post_webhook(client, captured_payload)
    assert duplicate.status_code == 200
    assert duplicate.json()['data'] == {'received': True, 'duplicate': True}


def test_webhook_failed_and_refund_events(client, monkeypatch):
    seed_plan('gold', price_paise=99900)
    configure(monkeypatch)
    token = authenticate(client, '9500000040')
    created = create_order(client, token).json()['data']
    order_id = created['provider_order_id']

    failed = post_webhook(
        client,
        {
            'event': 'payment.failed',
            'payload': {
                'payment': {
                    'entity': {'id': 'pay_fail_1', 'order_id': order_id, 'amount': 99900, 'currency': 'INR'}
                }
            },
        },
    )
    assert failed.status_code == 200
    assert client.get('/api/v1/payments/history/', headers=headers(token)).json()['data'][0]['status'] == 'failed'

    # A fresh order captured via webhook, then refunded via a refund-only event payload.
    second = create_order(client, token, key='idempotency-0041').json()['data']
    second_order = second['provider_order_id']
    captured = post_webhook(
        client,
        {
            'event': 'payment.captured',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_wh_refund',
                        'order_id': second_order,
                        'amount': 99900,
                        'currency': 'INR',
                    }
                }
            },
        },
    )
    assert captured.status_code == 200
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data']['status'] == 'active'

    refund_event = {
        'event': 'refund.processed',
        'payload': {
            'refund': {
                'entity': {'id': 'rfnd_wh_1', 'payment_id': 'pay_wh_refund', 'amount': 99900, 'status': 'processed'}
            }
        },
    }
    refunded = post_webhook(client, refund_event)
    assert refunded.status_code == 200, refunded.text
    assert refunded.json()['data'] == {'received': True, 'duplicate': False}
    history = {item['id']: item for item in client.get('/api/v1/payments/history/', headers=headers(token)).json()['data']}
    assert history[second['payment_id']]['status'] == 'refunded'
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data'] is None
    duplicate = post_webhook(client, refund_event)
    assert duplicate.json()['data']['duplicate'] is True

    # Refund amount mismatch must not flip the payment to refunded.
    third = create_order(client, token, key='idempotency-0042').json()['data']
    third_order = third['provider_order_id']
    post_webhook(
        client,
        {
            'event': 'payment.captured',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_wh_3',
                        'order_id': third_order,
                        'amount': 99900,
                        'currency': 'INR',
                    }
                }
            },
        },
    )
    mismatch_refund = post_webhook(
        client,
        {
            'event': 'refund.processed',
            'payload': {
                'refund': {'entity': {'id': 'rfnd_wh_2', 'payment_id': 'pay_wh_3', 'amount': 5}}
            },
        },
    )
    assert mismatch_refund.status_code == 200
    history = {item['id']: item for item in client.get('/api/v1/payments/history/', headers=headers(token)).json()['data']}
    assert history[third['payment_id']]['status'] == 'success'
    assert client.get('/api/v1/subscriptions/me/', headers=headers(token)).json()['data']['status'] == 'active'
