from tests.helpers import adult_dob, authenticate, create_profile, headers, make_user, upload_photo_bytes


def test_create_and_fetch_own_profile(client, auth_tokens):
    tokens = auth_tokens('9000000001')
    created = create_profile(client, tokens)
    assert created['status'] == 'active'
    assert created['completion_percentage'] == 92
    assert created['full_name'] == 'Test User'
    assert created['location']['city'] == 'Hyderabad'
    assert created['religion']['religion'] == 'Hindu'
    assert created['education']['highest_education'] == 'B.Tech'
    assert created['occupation']['occupation'] == 'Software Engineer'
    assert created['preferences']['min_age'] == 21
    assert created['photos'] == []

    me = client.get('/api/v1/profiles/me/', headers=headers(tokens))
    assert me.status_code == 200
    assert me.json()['data']['id'] == created['id']

    duplicate = client.post('/api/v1/profiles/', json={'full_name': 'Again', 'gender': 'male'}, headers=headers(tokens))
    assert duplicate.status_code == 400
    assert duplicate.json()['error']['code'] == 'profile_exists'


def test_profile_requires_authentication(client):
    assert client.get('/api/v1/profiles/me/').status_code == 401
    assert client.get('/api/v1/profiles/me/').json()['error']['code'] == 'not_authenticated'


def test_update_profile_and_onboarding_status(client):
    tokens = authenticate(client, '9000000002')
    initial = client.get('/api/v1/profiles/me/onboarding-status/', headers=headers(tokens))
    assert initial.status_code == 200
    assert initial.json()['data']['status'] == 'not_started'

    created = create_profile(client, tokens)
    updated = client.patch(
        '/api/v1/profiles/me/',
        headers=headers(tokens),
        json={
            'full_name': 'Updated Name',
            'about': 'Updated introduction.',
            'location': {'state': 'Karnataka', 'city': 'Bengaluru'},
            'occupation': {'occupation': 'Doctor', 'annual_income_max': 2500000},
            'preferences': {'min_age': 25, 'max_age': 35, 'religions': ['Hindu'], 'cities': ['Bengaluru']},
        },
    )
    assert updated.status_code == 200, updated.text
    data = updated.json()['data']
    assert data['full_name'] == 'Updated Name'
    assert data['location']['city'] == 'Bengaluru'
    assert data['occupation']['occupation'] == 'Doctor'
    assert data['occupation']['annual_income_min'] == 1200000
    assert data['preferences']['religions'] == ['Hindu']

    status = client.get('/api/v1/profiles/me/onboarding-status/', headers=headers(tokens))
    assert status.status_code == 200
    body = status.json()['data']
    assert body['status'] == 'active'
    assert body['completion_percentage'] == created['completion_percentage']
    assert 'photo' in body['missing_sections']
    assert body['can_resume'] is False

    fetched = client.get('/api/v1/profiles/me/', headers=headers(tokens)).json()['data']
    assert fetched['full_name'] == 'Updated Name'


def test_profile_validation_errors_return_structured_payload(client):
    tokens = authenticate(client, '9000000003')
    bad_age = client.post(
        '/api/v1/profiles/',
        headers=headers(tokens),
        json={'full_name': 'Young', 'gender': 'male', 'date_of_birth': adult_dob(16)},
    )
    assert bad_age.status_code == 422
    assert bad_age.json()['error']['code'] == 'validation_error'

    bad_preferences = client.post(
        '/api/v1/profiles/',
        headers=headers(tokens),
        json={'full_name': 'Bad Prefs', 'gender': 'male', 'preferences': {'min_age': 45, 'max_age': 25}},
    )
    assert bad_preferences.status_code == 422

    bad_income = client.post(
        '/api/v1/profiles/',
        headers=headers(tokens),
        json={
            'full_name': 'Bad Income',
            'gender': 'male',
            'occupation': {'occupation': 'Dev', 'annual_income_min': 100, 'annual_income_max': 50},
        },
    )
    assert bad_income.status_code == 422

    bad_gender = client.post('/api/v1/profiles/', headers=headers(tokens), json={'full_name': 'X', 'gender': 'other'})
    assert bad_gender.status_code == 422

    bad_mobile = client.post('/api/v1/auth/login/', json={'identifier': '12345', 'password': 'whatever'})
    assert bad_mobile.status_code == 422
    assert bad_mobile.json()['error']['code'] == 'validation_error'


def test_empty_birth_date_and_draft_status(client):
    tokens = authenticate(client, '9000000004')
    response = client.post(
        '/api/v1/profiles/',
        headers=headers(tokens),
        json={'full_name': 'Draft User', 'gender': 'female', 'date_of_birth': ''},
    )
    assert response.status_code == 201, response.text
    data = response.json()['data']
    assert data['date_of_birth'] is None
    assert data['status'] == 'draft'
    assert data['age'] is None
    status = client.get('/api/v1/profiles/me/onboarding-status/', headers=headers(tokens)).json()['data']
    assert status['status'] == 'draft'
    assert status['can_resume'] is True


def test_public_profile_visibility_and_blocks(client):
    viewer_tokens, _ = make_user(client, '9000000005', profile_overrides={'gender': 'male'})
    target_tokens, target = make_user(client, '9000000006', profile_overrides={'gender': 'female'})

    response = client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer_tokens))
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['full_name'] == 'Test Partner'
    assert 'about' in data and 'photos' in data and 'education_detail' in data
    assert data['income_range'] is None  # show_income defaults to false

    hidden = client.patch('/api/v1/profiles/me/', headers=headers(target_tokens), json={'visibility': 'hidden'})
    assert hidden.status_code == 200
    assert client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer_tokens)).status_code == 404

    client.patch('/api/v1/profiles/me/', headers=headers(target_tokens), json={'visibility': 'public', 'show_income': True})
    visible = client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer_tokens)).json()['data']
    assert visible['income_range']['max'] == 1800000

    blocked = client.post('/api/v1/moderation/blocks/', headers=headers(viewer_tokens), json={'user_id': target_tokens['user']['id']})
    assert blocked.status_code == 201
    assert client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer_tokens)).status_code == 404
    assert client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(target_tokens)).status_code == 200


def test_private_photos_hidden_until_interest_accepted(client):
    viewer_tokens, _ = make_user(client, '9000000007', profile_overrides={'gender': 'male'})
    target_tokens, target = make_user(
        client, '9000000008', profile_overrides={'gender': 'female', 'photos_private': True}
    )
    public_photo = upload_photo_bytes(client, target_tokens)
    private_photo = upload_photo_bytes(client, target_tokens, is_private=True)

    own = client.get('/api/v1/profiles/me/photos/', headers=headers(target_tokens)).json()['data']
    assert len(own) == 2

    before = client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer_tokens)).json()['data']
    assert [photo['id'] for photo in before['photos']] == [public_photo['id']]

    client.post(
        '/api/v1/interests/',
        headers=headers(viewer_tokens),
        json={'profile_id': target['id']},
    )
    received = client.get('/api/v1/interests/received/', headers=headers(target_tokens)).json()['data']
    accepted = client.patch(
        f"/api/v1/interests/{received[0]['id']}/", headers=headers(target_tokens), json={'action': 'accept'}
    )
    assert accepted.status_code == 200

    after = client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer_tokens)).json()['data']
    assert {photo['id'] for photo in after['photos']} == {public_photo['id'], private_photo['id']}


def test_profile_photo_upload_updates_completion_and_public_payload(client):
    tokens, profile = make_user(client, '9000000009', profile_overrides={'gender': 'female'})
    assert profile['completion_percentage'] == 92
    photo = upload_photo_bytes(client, tokens)
    assert photo['is_primary'] is True
    assert photo['moderation_status'] == 'approved'
    assert photo['url'].endswith('.jpg')

    refreshed = client.get('/api/v1/profiles/me/', headers=headers(tokens)).json()['data']
    assert refreshed['completion_percentage'] == 100
    assert len(refreshed['photos']) == 1

    media_path = photo['url']
    served = client.get(media_path)
    assert served.status_code == 200
    assert served.headers['content-type'] == 'image/jpeg'

    viewer, _ = make_user(client, '9000000010', profile_overrides={'gender': 'male'})
    public = client.get(f"/api/v1/profiles/{profile['id']}/", headers=headers(viewer)).json()['data']
    assert public['primary_photo']['id'] == photo['id']
