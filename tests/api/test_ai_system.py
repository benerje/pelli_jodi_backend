import json
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from tests.helpers import headers


def install_llm_mocks(monkeypatch, *, responses=None, embedding=None, fail_models=()):
    from app.core.config import get_settings
    from app.infrastructure.ai_providers import litellm_service

    settings = get_settings()
    monkeypatch.setattr(settings, 'llm_api_key', 'test-llm-key')
    monkeypatch.setattr(settings, 'llm_model', 'primary-model')
    monkeypatch.setattr(settings, 'llm_fallback_models', 'fallback-model')
    monkeypatch.setattr(settings, 'llm_api_base', None)
    monkeypatch.setattr(settings, 'embedding_model', 'embedding-model')

    calls = {'completion': [], 'embedding': []}
    payload = responses or {
        'description': 'A warm and credible introduction generated for testing.',
        'translation': 'Translated introduction text',
        'score': 84,
        'suggestions': ['Add a hobby', 'Describe your family', 'Share a photo'],
        'summary': 'Solid profile',
        'is_safe': True,
        'categories': [],
        'reason': 'No issues',
    }

    async def acompletion(**kwargs):
        calls['completion'].append(kwargs['model'])
        if kwargs['model'] in fail_models:
            raise RuntimeError('provider unavailable')
        content = json.dumps(payload)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
            _hidden_params={'response_cost': 0.001},
        )

    async def aembedding(**kwargs):
        calls['embedding'].append(kwargs['model'])
        vector = embedding or ([0.01] * 1536)
        return SimpleNamespace(data=[{'embedding': vector} for _ in kwargs['input']])

    monkeypatch.setattr(litellm_service.litellm, 'acompletion', acompletion)
    monkeypatch.setattr(litellm_service.litellm, 'aembedding', aembedding)
    return calls


def test_ai_endpoints_fail_honestly_without_credentials(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), 'llm_api_key', None)
    tokens = authenticate_user(client, '9600000001')

    missing_profile = client.post('/api/v1/ai/profile-description/', headers=headers(tokens), json={})
    assert missing_profile.status_code == 404
    assert missing_profile.json()['error']['code'] == 'not_found'

    from tests.helpers import create_profile

    create_profile(client, tokens, gender='male')
    for path, payload in (
        ('/api/v1/ai/profile-description/', {}),
        ('/api/v1/ai/profile-quality/', None),
        ('/api/v1/ai/translate/', {'text': 'A sufficiently long text to translate.'}),
        ('/api/v1/ai/moderate/', {'text': 'Check this text'}),
        ('/api/v1/ai/embed-profile/', None),
        ('/api/v1/ai/semantic-search/', {'query': 'software engineer'}),
    ):
        response = client.post(path, headers=headers(tokens), json=payload)
        assert response.status_code == 503, (path, response.text)
        assert response.json()['error']['code'] == 'ai_not_configured'

    short_translate = client.post('/api/v1/ai/translate/', headers=headers(tokens), json={'text': 'short'})
    assert short_translate.status_code == 422


def authenticate_user(client, mobile):
    from tests.helpers import authenticate

    return authenticate(client, mobile)


def test_ai_profile_tools_with_mocked_provider_and_fallback(client, monkeypatch):
    calls = install_llm_mocks(monkeypatch, fail_models=('primary-model',))
    tokens = authenticate_user(client, '9600000010')
    from tests.helpers import create_profile

    profile = create_profile(client, tokens, gender='male')
    auth = headers(tokens)

    description = client.post('/api/v1/ai/profile-description/', headers=auth, json={})
    assert description.status_code == 200, description.text
    assert description.json()['data']['saved'] is False
    assert description.json()['data']['description'].startswith('A warm')
    assert calls['completion'] == ['primary-model', 'fallback-model']
    assert client.get('/api/v1/profiles/me/', headers=auth).json()['data']['about'] != description.json()['data']['description']

    saved = client.post('/api/v1/ai/profile-description/', headers=auth, json={'save': True})
    assert saved.status_code == 200
    assert saved.json()['data']['saved'] is True
    assert client.get('/api/v1/profiles/me/', headers=auth).json()['data']['about'].startswith('A warm')

    quality = client.post('/api/v1/ai/profile-quality/', headers=auth)
    assert quality.status_code == 200
    assert quality.json()['data']['score'] == 84
    assert len(quality.json()['data']['suggestions']) == 3

    translated = client.post(
        '/api/v1/ai/translate/', headers=auth, json={'text': 'Hello, I would like to know you better.', 'target_language': 'Telugu'}
    )
    assert translated.status_code == 200
    assert translated.json()['data']['translation'] == 'Translated introduction text'
    assert translated.json()['data']['target_language'] == 'Telugu'

    moderated = client.post('/api/v1/ai/moderate/', headers=auth, json={'text': 'Please share your phone number'})
    assert moderated.status_code == 200
    assert moderated.json()['data']['is_safe'] is True

    embedded = client.post('/api/v1/ai/embed-profile/', headers=auth)
    assert embedded.status_code == 200, embedded.text
    assert embedded.json()['data'] == {
        'profile_id': profile['id'],
        'model': 'embedding-model',
        'dimensions': 1536,
    }
    assert calls['embedding'] == ['embedding-model']

    # A second embedding updates the existing row instead of duplicating it.
    embedded_again = client.post('/api/v1/ai/embed-profile/', headers=auth)
    assert embedded_again.status_code == 200


def test_semantic_search_returns_embedded_visible_profiles(client, monkeypatch):
    install_llm_mocks(monkeypatch)
    viewer = authenticate_user(client, '9600000020')
    from tests.helpers import create_profile

    create_profile(client, viewer, gender='male')
    candidate_tokens = authenticate_user(client, '9600000021')
    candidate = create_profile(client, candidate_tokens, gender='female', full_name='Embedded Candidate')

    for tokens in (viewer, candidate_tokens):
        response = client.post('/api/v1/ai/embed-profile/', headers=headers(tokens))
        assert response.status_code == 200, response.text

    response = client.post(
        '/api/v1/ai/semantic-search/', headers=headers(viewer), json={'query': 'software engineer', 'limit': 5}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['meta'] == {'total': 1}
    assert body['data'][0]['id'] == candidate['id']
    assert body['data'][0]['match_reasons'] == ['Semantic compatibility']


def test_ai_budget_and_provider_errors(client, monkeypatch):
    from app.core.config import get_settings

    install_llm_mocks(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, 'llm_daily_budget_usd', 0.0005)
    tokens = authenticate_user(client, '9600000030')
    from tests.helpers import create_profile

    create_profile(client, tokens, gender='male')
    first = client.post('/api/v1/ai/moderate/', headers=headers(tokens), json={'text': 'First request'})
    assert first.status_code == 200
    second = client.post('/api/v1/ai/moderate/', headers=headers(tokens), json={'text': 'Second request'})
    assert second.status_code == 429
    assert second.json()['error']['code'] == 'rate_limited'

    monkeypatch.setattr(settings, 'llm_daily_budget_usd', 100.0)

    async def failing(**kwargs):
        raise RuntimeError('all providers down')

    from app.infrastructure.ai_providers import litellm_service

    monkeypatch.setattr(litellm_service.litellm, 'acompletion', failing)
    error = client.post('/api/v1/ai/moderate/', headers=headers(tokens), json={'text': 'Another request'})
    assert error.status_code == 503
    assert error.json()['error']['code'] == 'ai_provider_error'


def test_production_settings_validation():
    good = {
        'environment': 'production',
        'debug': False,
        'jwt_secret_key': 's' * 48,
        'password_reset_static_code': None,
        'sms_provider': 'webhook',
        'sms_webhook_url': 'https://sms.example.com/send',
        'celery_task_always_eager': False,
        'trusted_hosts': 'api.pellijodi.com',
    }
    assert Settings(**good).environment == 'production'

    for override in (
        {'debug': True},
        {'jwt_secret_key': 'short'},
        {'jwt_secret_key': 'local-development-secret-change-me-1234567890'},
        {'password_reset_static_code': '654321'},
        {'sms_provider': 'noop'},
        {'sms_webhook_url': None},
        {'celery_task_always_eager': True},
        {'trusted_hosts': ''},
        {'trusted_hosts': '*'},
    ):
        with pytest.raises(ValueError):
            Settings(**{**good, **override})
