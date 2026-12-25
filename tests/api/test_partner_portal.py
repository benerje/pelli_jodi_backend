"""End-to-end tests for the partner portal, business discovery and ownership rules."""

from io import BytesIO

from PIL import Image
from sqlalchemy import text

from tests.conftest import engine
from tests.helpers import (
    TEST_PASSWORD,
    authenticate,
    headers,
    make_user,
    profile_payload,
)

PARTNER_PASSWORD = 'PartnerPass123!'
REGISTER = '/api/v1/partner/auth/register/'
LOGIN = '/api/v1/partner/auth/login/'


def pheaders(tokens: dict) -> dict[str, str]:
    return {'Authorization': f"Bearer {tokens['access']}"}


def register_partner(
    client,
    email: str = 'bureau@example.com',
    mobile: str = '9000000001',
    business_name: str = 'Sri Lakshmi Matrimony',
    **extra,
):
    payload = {
        'business_name': business_name,
        'owner_name': 'Lakshmi Devi',
        'email': email,
        'mobile': mobile,
        'password': PARTNER_PASSWORD,
        'confirm_password': PARTNER_PASSWORD,
        'business_location': 'Hyderabad, Telangana',
        'business_type': 'marriage_bureau',
        'terms_accepted': True,
        **extra,
    }
    response = client.post(REGISTER, json=payload)
    assert response.status_code == 201, response.text
    return response.json()['data']


def partner_profile_payload(**overrides):
    payload = profile_payload(gender='female', full_name='Ananya Reddy')
    payload.update(
        {
            'contact_number': '9876500001',
            'whatsapp_number': '9876500001',
            'preferences': {
                'min_age': 24,
                'max_age': 34,
                'min_height_cm': None,
                'max_height_cm': None,
                'min_income': None,
                'max_income': None,
                'religions': [],
                'communities': [],
                'mother_tongues': [],
                'educations': [],
                'occupations': [],
                'marital_statuses': [],
                'states': [],
                'cities': [],
            },
        }
    )
    payload.update(overrides)
    return payload


def create_partner_profile(client, tokens: dict, **overrides) -> dict:
    response = client.post('/api/v1/partner/profiles/', headers=pheaders(tokens), json=partner_profile_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()['data']


def publish(client, tokens: dict, profile_id: str) -> dict:
    response = client.post(f'/api/v1/partner/profiles/{profile_id}/publish/', headers=pheaders(tokens))
    assert response.status_code == 200, response.text
    return response.json()['data']


def image_bytes(fmt: str = 'PNG') -> bytes:
    buffer = BytesIO()
    Image.new('RGB', (96, 96), color=(73, 38, 79)).save(buffer, format=fmt)
    return buffer.getvalue()


# --------------------------------------------------------------------------- auth
def test_partner_registration_provisions_free_plan_and_scoped_tokens(client):
    tokens = register_partner(client)
    assert tokens['token_type'] == 'Bearer'
    assert tokens['partner']['business_name'] == 'Sri Lakshmi Matrimony'
    assert tokens['partner']['business_type_label'] == 'Marriage Bureau'
    assert tokens['partner']['verified'] is False

    me = client.get('/api/v1/partner/auth/me/', headers=pheaders(tokens))
    assert me.status_code == 200, me.text
    data = me.json()['data']
    assert data['subscription']['plan']['code'] == 'free'
    assert data['subscription']['plan']['limits']['max_profiles'] == 3
    assert data['subscription']['plan']['limits']['max_active_profiles'] == 2

    # Duplicate email/mobile is rejected.
    duplicate = client.post(
        REGISTER,
        json={
            'business_name': 'Another Bureau',
            'email': 'bureau@example.com',
            'mobile': '9000000002',
            'password': PARTNER_PASSWORD,
            'terms_accepted': True,
        },
    )
    assert duplicate.status_code == 409

    # Terms must be accepted.
    no_terms = client.post(
        REGISTER,
        json={
            'business_name': 'No Terms Bureau',
            'email': 'noterms@example.com',
            'mobile': '9000000003',
            'password': PARTNER_PASSWORD,
            'terms_accepted': False,
        },
    )
    assert no_terms.status_code == 422


def test_partner_and_member_tokens_are_not_interchangeable(client):
    partner = register_partner(client)
    member = authenticate(client, '9111111111')

    assert client.get('/api/v1/partner/dashboard/', headers=headers(member)).status_code == 401
    assert client.get('/api/v1/auth/me/', headers=pheaders(partner)).status_code == 401
    assert client.get('/api/v1/partner/dashboard/', headers=pheaders(partner)).status_code == 200

    wrong_refresh = client.post('/api/v1/partner/auth/refresh/', json={'refresh': member['refresh']})
    assert wrong_refresh.status_code == 401
    wrong_member_refresh = client.post('/api/v1/auth/refresh/', json={'refresh': partner['refresh']})
    assert wrong_member_refresh.status_code == 401


def test_partner_login_remember_me_refresh_logout_and_password_reset(client):
    register_partner(client)

    bad_login = client.post(LOGIN, json={'identifier': 'bureau@example.com', 'password': 'WrongPass123!'})
    assert bad_login.status_code == 401

    login = client.post(
        LOGIN, json={'identifier': '9000000001', 'password': PARTNER_PASSWORD, 'remember_me': False}
    )
    assert login.status_code == 200, login.text
    tokens = login.json()['data']
    assert tokens['remember_me'] is False

    refreshed = client.post('/api/v1/partner/auth/refresh/', json={'refresh': tokens['refresh']})
    assert refreshed.status_code == 200, refreshed.text
    rotated = refreshed.json()['data']
    assert rotated['access'] and rotated['refresh'] != tokens['refresh']
    # Refresh tokens are single-use.
    replay = client.post('/api/v1/partner/auth/refresh/', json={'refresh': tokens['refresh']})
    assert replay.status_code == 401

    logout = client.post('/api/v1/partner/auth/logout/', headers=pheaders(rotated), json={'refresh': rotated['refresh']})
    assert logout.status_code == 200
    # Access token is tied to the revoked server-side session.
    assert client.get('/api/v1/partner/auth/me/', headers=pheaders(rotated)).status_code == 401

    # Forgot password is rate limited per identifier, so use a fresh partner for the happy path.
    register_partner(client, email='reset@example.com', mobile='9000000010')
    assert client.post('/api/v1/partner/auth/forgot-password/', json={'identifier': 'reset@example.com'}).status_code == 200
    wrong = client.post(
        '/api/v1/partner/auth/reset-password/',
        json={'identifier': 'reset@example.com', 'code': '000000', 'new_password': 'NewPartnerPass1!'},
    )
    assert wrong.status_code == 400
    reset = client.post(
        '/api/v1/partner/auth/reset-password/',
        json={'identifier': 'reset@example.com', 'code': '654321', 'new_password': 'NewPartnerPass1!'},
    )
    assert reset.status_code == 200, reset.text
    old_password = client.post(LOGIN, json={'identifier': 'reset@example.com', 'password': PARTNER_PASSWORD})
    assert old_password.status_code == 401
    new_password = client.post(LOGIN, json={'identifier': 'reset@example.com', 'password': 'NewPartnerPass1!'})
    assert new_password.status_code == 200, new_password.text

    # Unknown identifiers receive the same generic response.
    unknown = client.post('/api/v1/partner/auth/forgot-password/', json={'identifier': 'nobody@example.com'})
    assert unknown.status_code == 200
    assert 'If a partner account exists' in unknown.json()['data']['message']


def test_partner_account_settings_and_password_change(client):
    tokens = register_partner(client)
    updated = client.patch(
        '/api/v1/partner/settings/', headers=pheaders(tokens), json={'owner_name': 'Lakshmi Rao', 'mobile': '9000000099'}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()['data']['owner_name'] == 'Lakshmi Rao'
    assert updated.json()['data']['mobile'] == '9000000099'

    wrong = client.post(
        '/api/v1/partner/auth/change-password/',
        headers=pheaders(tokens),
        json={'current_password': 'NotMyPassword1!', 'new_password': 'ChangedPass123!'},
    )
    assert wrong.status_code == 400
    changed = client.post(
        '/api/v1/partner/auth/change-password/',
        headers=pheaders(tokens),
        json={'current_password': PARTNER_PASSWORD, 'new_password': 'ChangedPass123!'},
    )
    assert changed.status_code == 200, changed.text
    relogin = client.post(LOGIN, json={'identifier': 'bureau@example.com', 'password': 'ChangedPass123!'})
    assert relogin.status_code == 200


# --------------------------------------------------------------------------- business profile
def test_business_branding_logo_and_public_discovery(client):
    tokens = register_partner(client)
    partner_id = tokens['partner']['id']

    update = client.patch(
        '/api/v1/partner/business/',
        headers=pheaders(tokens),
        json={
            'business_name': 'Sri Lakshmi Matrimony',
            'business_description': 'Serving families across Telangana since 2005.',
            'business_address': 'Road No. 12, Banjara Hills, Hyderabad',
            'contact_email': 'hello@example.com',
            'contact_phone': '+91 98765 43210',
            'whatsapp_number': '9876543210',
            'website': 'srilakshmimatrimony.in',
            'social_links': [
                {'label': 'Instagram', 'url': 'https://instagram.com/srilakshmi'},
                {'label': 'Broken', 'url': ''},
            ],
        },
    )
    assert update.status_code == 200, update.text
    data = update.json()['data']
    assert data['website'] == 'https://srilakshmimatrimony.in'
    assert data['contact_phone'] == '9876543210'
    assert [link['label'] for link in data['social_links']] == ['Instagram']
    assert data['social_links'][0]['url'] == 'https://instagram.com/srilakshmi'

    invalid_logo = client.post(
        '/api/v1/partner/business/logo/',
        headers=pheaders(tokens),
        files={'logo': ('logo.txt', b'not an image', 'text/plain')},
    )
    assert invalid_logo.status_code == 400

    logo = client.post(
        '/api/v1/partner/business/logo/',
        headers=pheaders(tokens),
        files={'logo': ('logo.png', image_bytes(), 'image/png')},
    )
    assert logo.status_code == 200, logo.text
    logo_url = logo.json()['data']['logo_url']
    assert logo_url

    # Without an active profile the business does not appear in discovery stories yet.
    assert client.get('/api/v1/businesses/').json()['data'] == []

    profile = create_partner_profile(client, tokens)
    publish(client, tokens, profile['id'])

    stories = client.get('/api/v1/businesses/').json()['data']
    assert len(stories) == 1
    assert stories[0]['business_name'] == 'Sri Lakshmi Matrimony'
    assert stories[0]['total_active_profiles'] == 1
    assert stories[0]['logo_url'].startswith(logo_url.split('?')[0])
    assert stories[0]['verified'] is False

    detail = client.get(f'/api/v1/businesses/{partner_id}/')
    assert detail.status_code == 200, detail.text
    detail_data = detail.json()['data']
    assert detail_data['business_address'].startswith('Road No. 12')
    assert detail_data['contact_email'] == 'hello@example.com'
    assert detail_data['website'] == 'https://srilakshmimatrimony.in'

    removed = client.delete('/api/v1/partner/business/logo/', headers=pheaders(tokens))
    assert removed.status_code == 200
    assert removed.json()['data']['logo_url'] == ''


# --------------------------------------------------------------------------- profiles + discovery
def test_partner_profile_lifecycle_lock_and_discovery(client):
    partner = register_partner(client)
    partner_id = partner['partner']['id']
    profile = create_partner_profile(client, partner)
    assert profile['status'] == 'draft'
    assert profile['is_locked'] is False
    assert profile['hide_contact'] is True
    assert profile['contact_number'] == '9876500001'
    assert profile['owner_type'] == 'partner'
    assert profile['is_publicly_visible'] is False
    profile_id = profile['id']

    # Drafts are never public.
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/').json()['data'] == []

    published = publish(client, partner, profile_id)
    assert published['status'] == 'active'
    assert published['is_publicly_visible'] is True

    # Business-scoped listing returns only this business's profiles, with contact hidden by default.
    listing = client.get(f'/api/v1/businesses/{partner_id}/profiles/')
    assert listing.status_code == 200
    items = listing.json()['data']
    assert [item['id'] for item in items] == [profile_id]
    assert items[0]['contact'] is None
    assert items[0]['contact_hidden'] is True
    assert items[0]['business']['business_name'] == 'Sri Lakshmi Matrimony'
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/?gender=male').json()['data'] == []
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/?education=B.Tech').json()['data'][0]['id'] == profile_id
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/?query=Ananya').json()['data'][0]['id'] == profile_id

    # Contact is revealed only when the partner opts in.
    revealed = client.patch(
        f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(partner), json={'hide_contact': False}
    )
    assert revealed.status_code == 200, revealed.text
    shown = client.get(f'/api/v1/businesses/{partner_id}/profiles/').json()['data'][0]
    assert shown['contact_hidden'] is False
    assert shown['contact']['contact_number'] == '9876500001'

    # Partner-managed profiles appear in regular member discovery with co-brand info.
    viewer, _ = make_user(client, '9222222222', profile_overrides={'gender': 'male', 'full_name': 'Rahul Verma'})
    discovery = client.get('/api/v1/discovery/', headers=headers(viewer))
    assert discovery.status_code == 200, discovery.text
    found = [item for item in discovery.json()['data'] if item['id'] == profile_id]
    assert len(found) == 1
    assert found[0]['is_partner_profile'] is True
    assert found[0]['business']['id'] == partner_id
    assert found[0]['business']['business_name'] == 'Sri Lakshmi Matrimony'

    detail = client.get(f'/api/v1/profiles/{profile_id}/', headers=headers(viewer))
    assert detail.status_code == 200, detail.text
    assert detail.json()['data']['contact']['contact_number'] == '9876500001'
    assert detail.json()['data']['business']['id'] == partner_id

    # Interests reach the partner's enquiry inbox and can be accepted.
    sent = client.post('/api/v1/interests/', headers=headers(viewer), json={'profile_id': profile_id, 'message': 'Hello'})
    assert sent.status_code == 201, sent.text
    interest_id = sent.json()['data']['id']
    inbox = client.get('/api/v1/partner/interests/?status=pending', headers=pheaders(partner))
    assert inbox.status_code == 200, inbox.text
    inbox_items = inbox.json()['data']
    assert len(inbox_items) == 1
    assert inbox_items[0]['id'] == interest_id
    assert inbox_items[0]['sender']['full_name'] == 'Rahul Verma'
    assert inbox_items[0]['profile']['id'] == profile_id
    accepted = client.patch(
        f'/api/v1/partner/interests/{interest_id}/', headers=pheaders(partner), json={'action': 'accept'}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['data']['status'] == 'accepted'

    # Locking hides the profile everywhere, hides contact and blocks new interests.
    locked = client.post(f'/api/v1/partner/profiles/{profile_id}/lock/', headers=pheaders(partner))
    assert locked.status_code == 200
    assert locked.json()['data']['is_locked'] is True
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/').json()['data'] == []
    assert client.get('/api/v1/businesses/').json()['data'] == []
    assert client.get(f'/api/v1/businesses/{partner_id}/').json()['data']['total_active_profiles'] == 0
    viewer2, _ = make_user(client, '9333333333', profile_overrides={'gender': 'male', 'full_name': 'Vikram Rao'})
    assert all(item['id'] != profile_id for item in client.get('/api/v1/discovery/', headers=headers(viewer2)).json()['data'])
    assert client.get(f'/api/v1/profiles/{profile_id}/', headers=headers(viewer2)).status_code == 404
    blocked = client.post('/api/v1/interests/', headers=headers(viewer2), json={'profile_id': profile_id})
    assert blocked.status_code == 404
    # Existing accepted enquiry is unaffected.
    assert client.get('/api/v1/partner/interests/', headers=pheaders(partner)).json()['meta']['total'] == 1

    # Unlocking restores visibility (and the published status was never lost).
    unlocked = client.post(f'/api/v1/partner/profiles/{profile_id}/unlock/', headers=pheaders(partner))
    assert unlocked.status_code == 200
    assert unlocked.json()['data']['is_locked'] is False
    assert unlocked.json()['data']['status'] == 'active'
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/').json()['data'][0]['id'] == profile_id

    # Unpublish hides it while keeping it as a non-draft profile; re-publishing works.
    unpublished = client.post(f'/api/v1/partner/profiles/{profile_id}/unpublish/', headers=pheaders(partner))
    assert unpublished.status_code == 200
    assert unpublished.json()['data']['status'] == 'unpublished'
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/').json()['data'] == []
    assert publish(client, partner, profile_id)['status'] == 'active'

    # Soft delete removes it from every partner surface.
    deleted = client.delete(f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(partner))
    assert deleted.status_code == 200
    assert client.get(f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(partner)).status_code == 404
    assert client.get('/api/v1/partner/profiles/', headers=pheaders(partner)).json()['data'] == []
    assert client.get(f'/api/v1/businesses/{partner_id}/profiles/').json()['data'] == []


def test_partner_profile_publish_validation_and_photos(client):
    tokens = register_partner(client)
    draft = client.post(
        '/api/v1/partner/profiles/',
        headers=pheaders(tokens),
        json={'full_name': 'Partial Draft'},
    )
    assert draft.status_code == 201, draft.text
    profile_id = draft.json()['data']['id']
    assert draft.json()['data']['status'] == 'draft'

    incomplete = client.post(f'/api/v1/partner/profiles/{profile_id}/publish/', headers=pheaders(tokens))
    assert incomplete.status_code == 400
    assert incomplete.json()['error']['code'] == 'profile_incomplete'
    missing = incomplete.json()['error']['details']['missing']
    assert 'Gender' in missing and 'Education' in missing

    # Clearing a required field on a published profile is rejected.
    complete = client.patch(
        f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(tokens), json=partner_profile_payload()
    )
    assert complete.status_code == 200, complete.text
    publish(client, tokens, profile_id)
    cleared = client.patch(
        f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(tokens), json={'full_name': ''}
    )
    assert cleared.status_code == 400
    assert cleared.json()['error']['code'] == 'profile_incomplete'
    after = client.get(f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(tokens)).json()['data']
    assert after['full_name'] == 'Ananya Reddy'

    # Photos: upload, set primary, privacy toggle, delete.
    first = client.post(
        f'/api/v1/partner/profiles/{profile_id}/photos/',
        headers=pheaders(tokens),
        files={'photo': ('one.png', image_bytes(), 'image/png')},
    )
    assert first.status_code == 201, first.text
    assert first.json()['data']['moderation_status'] == 'approved'
    second = client.post(
        f'/api/v1/partner/profiles/{profile_id}/photos/',
        headers=pheaders(tokens),
        files={'photo': ('two.png', image_bytes(), 'image/png')},
    )
    assert second.status_code == 201, second.text
    first_id = first.json()['data']['id']
    second_id = second.json()['data']['id']
    primary = client.patch(
        f'/api/v1/partner/profiles/{profile_id}/photos/{second_id}/',
        headers=pheaders(tokens),
        json={'is_primary': True, 'is_private': False},
    )
    assert primary.status_code == 200, primary.text
    assert primary.json()['data']['is_primary'] is True
    payload = client.get(f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(tokens)).json()['data']
    flags = {photo['id']: photo['is_primary'] for photo in payload['photos']}
    assert flags == {first_id: False, second_id: True}

    removed = client.delete(
        f'/api/v1/partner/profiles/{profile_id}/photos/{second_id}/', headers=pheaders(tokens)
    )
    assert removed.status_code == 200
    payload = client.get(f'/api/v1/partner/profiles/{profile_id}/', headers=pheaders(tokens)).json()['data']
    assert [photo['id'] for photo in payload['photos']] == [first_id]
    assert payload['photos'][0]['is_primary'] is True

    # Invalid images are rejected.
    bad = client.post(
        f'/api/v1/partner/profiles/{profile_id}/photos/',
        headers=pheaders(tokens),
        files={'photo': ('bad.gif', b'GIF89a', 'image/gif')},
    )
    assert bad.status_code in (400, 422)


# --------------------------------------------------------------------------- plans + limits
def test_plan_limits_are_driven_by_database_and_cannot_be_bypassed(client):
    tokens = register_partner(client)
    ids = []
    for index in range(3):
        created = create_partner_profile(client, tokens, full_name=f'Profile {index}')
        ids.append(created['id'])

    # Free plan: 3 profiles max.
    fourth = client.post('/api/v1/partner/profiles/', headers=pheaders(tokens), json=partner_profile_payload())
    assert fourth.status_code == 403
    assert fourth.json()['error']['code'] == 'plan_limit_reached'
    assert fourth.json()['error']['details']['limit_key'] == 'max_profiles'

    # Free plan: 2 active profiles max.
    publish(client, tokens, ids[0])
    publish(client, tokens, ids[1])
    third_publish = client.post(f'/api/v1/partner/profiles/{ids[2]}/publish/', headers=pheaders(tokens))
    assert third_publish.status_code == 403
    assert third_publish.json()['error']['details']['limit_key'] == 'max_active_profiles'

    # Deleting a draft frees a profile slot.
    assert client.delete(f'/api/v1/partner/profiles/{ids[2]}/', headers=pheaders(tokens)).status_code == 200
    replacement = create_partner_profile(client, tokens, full_name='Replacement')
    assert replacement['status'] == 'draft'

    # Raising the limit in the database (no code change, no cache) immediately changes enforcement.
    with engine.begin() as connection:
        connection.execute(text("UPDATE partner_plans SET max_profiles = 5 WHERE code = 'free'"))
    fourth_after = create_partner_profile(client, tokens, full_name='Fourth Profile')
    assert fourth_after['status'] == 'draft'

    plans = client.get('/api/v1/partner/plans/', headers=pheaders(tokens))
    assert plans.status_code == 200, plans.text
    data = plans.json()['data']
    codes = [plan['code'] for plan in data['plans']]
    assert codes == ['free', 'basic', 'premium', 'enterprise']
    free_plan = next(plan for plan in data['plans'] if plan['code'] == 'free')
    assert free_plan['limits']['max_profiles'] == 5
    assert data['current']['plan']['code'] == 'free'
    assert data['usage']['profiles']['used'] == 4
    assert data['usage']['profiles']['limit'] == 5

    # Paid upgrades are gated by payment configuration, downgrades to Free respect usage.
    paid = client.post(
        '/api/v1/partner/subscription/change/', headers=pheaders(tokens), json={'plan_code': 'basic'}
    )
    assert paid.status_code == 503
    assert paid.json()['error']['code'] == 'payment_not_configured'
    downgrade = client.post(
        '/api/v1/partner/subscription/change/', headers=pheaders(tokens), json={'plan_code': 'free'}
    )
    assert downgrade.status_code == 200


def test_expired_partner_subscription_falls_back_to_free(client):
    tokens = register_partner(client)
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE partner_subscriptions SET expires_at = now() - interval '1 day', status = 'active'")
        )
    dashboard = client.get('/api/v1/partner/dashboard/', headers=pheaders(tokens))
    assert dashboard.status_code == 200, dashboard.text
    data = dashboard.json()['data']
    assert data['subscription']['plan']['code'] == 'free'
    assert data['subscription']['status'] == 'active'


def test_contact_request_quota_blocks_new_enquiries(client):
    tokens = register_partner(client)
    with engine.begin() as connection:
        connection.execute(text("UPDATE partner_plans SET monthly_contact_requests = 1 WHERE code = 'free'"))
    profile = create_partner_profile(client, tokens)
    publish(client, tokens, profile['id'])

    first_user, _ = make_user(client, '9444444444', profile_overrides={'gender': 'male', 'full_name': 'First Sender'})
    second_user, _ = make_user(client, '9555555555', profile_overrides={'gender': 'male', 'full_name': 'Second Sender'})
    first = client.post('/api/v1/interests/', headers=headers(first_user), json={'profile_id': profile['id']})
    assert first.status_code == 201, first.text
    second = client.post('/api/v1/interests/', headers=headers(second_user), json={'profile_id': profile['id']})
    assert second.status_code == 409
    assert second.json()['error']['code'] == 'contact_limit_reached'

    dashboard = client.get('/api/v1/partner/dashboard/', headers=pheaders(tokens)).json()['data']
    assert dashboard['stats']['contact_requests'] == 1
    assert dashboard['usage']['monthly_contact_requests']['reached'] is True


# --------------------------------------------------------------------------- ownership + dashboard
def test_partner_cannot_access_another_partners_profiles_or_enquiries(client):
    owner = register_partner(client)
    profile = create_partner_profile(client, owner)
    publish(client, owner, profile['id'])

    viewer, _ = make_user(client, '9666666666', profile_overrides={'gender': 'male', 'full_name': 'Enquirer'})
    sent = client.post('/api/v1/interests/', headers=headers(viewer), json={'profile_id': profile['id']})
    assert sent.status_code == 201

    intruder = register_partner(client, email='other@example.com', mobile='9000000020', business_name='Other Bureau')
    pid = profile['id']
    assert client.get(f'/api/v1/partner/profiles/{pid}/', headers=pheaders(intruder)).status_code == 404
    assert client.patch(
        f'/api/v1/partner/profiles/{pid}/', headers=pheaders(intruder), json={'full_name': 'Hijacked'}
    ).status_code == 404
    assert client.post(f'/api/v1/partner/profiles/{pid}/lock/', headers=pheaders(intruder)).status_code == 404
    assert client.post(f'/api/v1/partner/profiles/{pid}/unpublish/', headers=pheaders(intruder)).status_code == 404
    assert client.delete(f'/api/v1/partner/profiles/{pid}/', headers=pheaders(intruder)).status_code == 404
    assert client.post(
        f'/api/v1/partner/profiles/{pid}/photos/', headers=pheaders(intruder),
        files={'photo': ('x.png', image_bytes(), 'image/png')},
    ).status_code == 404
    assert client.patch(
        f"/api/v1/partner/interests/{sent.json()['data']['id']}/", headers=pheaders(intruder), json={'action': 'accept'}
    ).status_code == 404
    assert client.get('/api/v1/partner/interests/', headers=pheaders(intruder)).json()['data'] == []
    assert client.get('/api/v1/partner/profiles/', headers=pheaders(intruder)).json()['data'] == []
    # Other business listing stays empty because the profile does not belong to the intruder.
    assert client.get(f"/api/v1/businesses/{intruder['partner']['id']}/profiles/").json()['data'] == []


def test_dashboard_aggregates_and_recent_activity(client):
    tokens = register_partner(client)
    profile = create_partner_profile(client, tokens)
    publish(client, tokens, profile['id'])
    locked_draft = create_partner_profile(client, tokens, full_name='Locked Draft')
    client.post(f"/api/v1/partner/profiles/{locked_draft['id']}/lock/", headers=pheaders(tokens))

    dashboard = client.get('/api/v1/partner/dashboard/', headers=pheaders(tokens))
    assert dashboard.status_code == 200, dashboard.text
    data = dashboard.json()['data']
    stats = data['stats']
    assert stats['total_profiles'] == 2
    assert stats['active_profiles'] == 1
    assert stats['locked_profiles'] == 1
    assert stats['draft_profiles'] == 1
    assert data['business']['business_name'] == 'Sri Lakshmi Matrimony'
    assert len(data['charts']['daily']) == 7
    actions = [item['action'] for item in data['recent_activity']]
    assert 'profile_created' in actions
    assert 'profile_published' in actions
    assert 'profile_locked' in actions
    assert data['usage']['profiles']['used'] == 2
    assert data['usage']['profiles']['limit'] == 3
    assert data['usage']['profiles']['unlimited'] is False

    activity = client.get('/api/v1/partner/activity/', headers=pheaders(tokens))
    assert activity.status_code == 200
    assert len(activity.json()['data']) >= 4


def test_business_profiles_endpoint_never_mixes_businesses(client):
    first = register_partner(client, email='first@example.com', mobile='9000000031', business_name='First Bureau')
    second = register_partner(client, email='second@example.com', mobile='9000000032', business_name='Second Bureau')
    first_profile = create_partner_profile(client, first, full_name='First Candidate')
    second_profile = create_partner_profile(client, second, full_name='Second Candidate')
    publish(client, first, first_profile['id'])
    publish(client, second, second_profile['id'])

    stories = client.get('/api/v1/businesses/').json()['data']
    assert {item['business_name'] for item in stories} == {'First Bureau', 'Second Bureau'}

    first_listing = client.get(f"/api/v1/businesses/{first['partner']['id']}/profiles/").json()['data']
    assert [item['id'] for item in first_listing] == [first_profile['id']]
    assert all(item['business']['id'] == first['partner']['id'] for item in first_listing)

    second_listing = client.get(f"/api/v1/businesses/{second['partner']['id']}/profiles/").json()['data']
    assert [item['id'] for item in second_listing] == [second_profile['id']]

    # Filters and pagination metadata are honoured.
    page = client.get(f"/api/v1/businesses/{first['partner']['id']}/profiles/?page=1&page_size=1&gender=female&sort=recent")
    meta = page.json()['meta']
    assert meta['total'] == 1 and meta['total_pages'] == 1 and meta['business_id'] == first['partner']['id']
    empty = client.get(f"/api/v1/businesses/{first['partner']['id']}/profiles/?min_age=45&max_age=50")
    assert empty.json()['data'] == []


def test_member_profile_endpoints_remain_isolated_from_partner_apis(client):
    """Existing member flows keep working unchanged alongside partner-managed profiles."""
    tokens, profile = make_user(client, '9777777777', full_name='Member User')
    assert profile['id']
    fetched = client.get('/api/v1/profiles/me/', headers=headers(tokens))
    assert fetched.status_code == 200
    data = fetched.json()['data']
    assert data['owner_type'] == 'user'
    assert data['is_locked'] is False
    assert client.get('/api/v1/partner/dashboard/', headers=headers(tokens)).status_code == 401
    # A member profile never shows up under any partner business.
    partner = register_partner(client)
    assert client.get(f"/api/v1/businesses/{partner['partner']['id']}/profiles/").status_code == 200
    assert client.get(f"/api/v1/businesses/{partner['partner']['id']}/profiles/").json()['data'] == []
    # And partner auth credentials are not member credentials.
    assert client.post('/api/v1/auth/login/', json={'identifier': 'bureau@example.com', 'password': PARTNER_PASSWORD}).status_code == 401
    assert client.post('/api/v1/auth/login/', json={'identifier': '9777777777', 'password': TEST_PASSWORD}).status_code == 200
