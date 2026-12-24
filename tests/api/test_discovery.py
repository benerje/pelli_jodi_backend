from tests.helpers import authenticate, headers, make_user


def setup_candidates(client):
    viewer, _ = make_user(client, '9100000001', profile_overrides={'gender': 'male'})
    a, a_profile = make_user(
        client,
        '9100000002',
        profile_overrides={
            'gender': 'female',
            'full_name': 'Ananya Rao',
            'date_of_birth': '1996-04-10',
            'height_cm': 160,
            'marital_status': 'never_married',
            'religion': {'religion': 'Hindu', 'community': 'Kamma'},
            'education': {'highest_education': 'MBBS'},
            'occupation': {'occupation': 'Doctor', 'annual_income_max': 2500000},
            'location': {'state': 'Telangana', 'city': 'Hyderabad'},
        },
    )
    b, b_profile = make_user(
        client,
        '9100000003',
        profile_overrides={
            'gender': 'female',
            'full_name': 'Brinda Shah',
            'date_of_birth': '1988-02-20',
            'height_cm': 155,
            'marital_status': 'divorced',
            'religion': {'religion': 'Jain', 'community': 'Shah'},
            'education': {'highest_education': 'MBA'},
            'occupation': {'occupation': 'Manager', 'annual_income_max': 1200000},
            'location': {'state': 'Maharashtra', 'city': 'Mumbai'},
            'preferences': {'min_age': 30, 'max_age': 45},
        },
    )
    c, c_profile = make_user(
        client,
        '9100000004',
        profile_overrides={
            'gender': 'female',
            'full_name': 'Chitra Iyer',
            'date_of_birth': '1993-08-05',
            'height_cm': 165,
            'marital_status': 'never_married',
            'religion': {'religion': 'Hindu', 'community': 'Iyer'},
            'education': {'highest_education': 'B.Tech'},
            'occupation': {'occupation': 'Software Engineer', 'annual_income_max': 3000000},
            'location': {'state': 'Karnataka', 'city': 'Bengaluru'},
        },
    )
    d_tokens, d_profile = make_user(client, '9100000005', profile_overrides={'gender': 'female', 'full_name': 'Hidden Person', 'visibility': 'hidden'})
    e_tokens, e_profile = make_user(client, '9100000006', profile_overrides={'gender': 'female', 'full_name': 'Draft Person', 'date_of_birth': None})
    return viewer, [(a, a_profile), (b, b_profile), (c, c_profile)], d_tokens, d_profile, e_profile


def test_discovery_returns_visible_opposite_gender_profiles(client):
    viewer, candidates, _, _, _ = setup_candidates(client)
    response = client.get('/api/v1/discovery/', headers=headers(viewer))
    assert response.status_code == 200, response.text
    body = response.json()
    names = {item['full_name'] for item in body['data']}
    assert names == {'Ananya Rao', 'Brinda Shah', 'Chitra Iyer'}
    assert body['meta']['total'] == 3
    item = next(entry for entry in body['data'] if entry['full_name'] == 'Ananya Rao')
    for key in ('id', 'age', 'height_cm', 'marital_status', 'mother_tongue', 'city', 'state', 'religion', 'community', 'highest_education', 'occupation', 'primary_photo', 'photos_private', 'is_shortlisted', 'interest_status'):
        assert key in item


def test_discovery_filters_and_search(client):
    viewer, _, _, _, _ = setup_candidates(client)
    client_user = headers(viewer)

    def names(params):
        response = client.get('/api/v1/discovery/', headers=client_user, params=params)
        assert response.status_code == 200, response.text
        return [item['full_name'] for item in response.json()['data']]

    assert set(names({'religion': 'Hindu'})) == {'Ananya Rao', 'Chitra Iyer'}
    assert names({'community': 'Iyer'}) == ['Chitra Iyer']
    assert names({'education': 'MBA'}) == ['Brinda Shah']
    assert names({'city': 'Mumbai'}) == ['Brinda Shah']
    assert names({'state': 'Telangana'}) == ['Ananya Rao']
    assert names({'marital_status': 'divorced'}) == ['Brinda Shah']
    assert set(names({'min_age': 28, 'max_age': 33})) == {'Ananya Rao', 'Chitra Iyer'}
    assert names({'min_height_cm': 162}) == ['Chitra Iyer']
    assert set(names({'min_income': 2000000})) == {'Ananya Rao', 'Chitra Iyer'}
    assert set(names({'query': 'software'})) == {'Chitra Iyer'}
    assert set(names({'query': 'hyderabad'})) == {'Ananya Rao'}
    assert set(names({'query': 'Kamma'})) == {'Ananya Rao'}
    assert names({'sort': 'age_asc'}) == ['Ananya Rao', 'Chitra Iyer', 'Brinda Shah']
    assert names({'sort': 'age_desc'}) == ['Brinda Shah', 'Chitra Iyer', 'Ananya Rao']
    assert names({'sort': 'income_desc'}) == ['Chitra Iyer', 'Ananya Rao', 'Brinda Shah']
    assert len(names({'page_size': 2, 'page': 2})) == 1


def test_discovery_pagination_meta(client):
    setup_candidates(client)
    viewer = authenticate(client, '9100000001')
    page = client.get('/api/v1/discovery/', headers=headers(viewer), params={'page_size': 2, 'page': 1})
    assert page.status_code == 200
    body = page.json()
    assert len(body['data']) == 2
    assert body['meta'] == {'page': 1, 'page_size': 2, 'total': 3, 'total_pages': 2}
    clamped = client.get('/api/v1/discovery/', headers=headers(viewer), params={'page_size': 500})
    assert clamped.status_code == 200
    assert clamped.json()['meta']['page_size'] == 50


def test_recently_joined_orders_by_creation(client):
    setup_candidates(client)
    viewer = authenticate(client, '9100000001')
    response = client.get('/api/v1/discovery/recently-joined/', headers=headers(viewer), params={'page_size': 50})
    assert response.status_code == 200
    assert response.json()['meta']['total'] == 3


def test_recommendations_respect_preferences(client):
    viewer, _, _, _, _ = setup_candidates(client)
    client.patch(
        '/api/v1/profiles/me/',
        headers=headers(viewer),
        json={'preferences': {'min_age': 28, 'max_age': 33, 'religions': ['Hindu'], 'cities': ['Hyderabad']}},
    )
    response = client.get('/api/v1/discovery/recommended/', headers=headers(viewer))
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data, 'expected at least one recommendation'
    assert all(item['full_name'] != 'Brinda Shah' for item in data)
    assert data[0]['full_name'] == 'Ananya Rao'
    assert data[0]['match_score'] >= 50
    assert isinstance(data[0]['match_reasons'], list)
    assert response.json()['meta']['generated_at']
    second = client.get('/api/v1/discovery/recommended/', headers=headers(viewer))
    assert second.json()['data'] == data


def test_recommendations_support_scalar_and_relationship_preferences(client):
    viewer, _, _, _, _ = setup_candidates(client)
    patched = client.patch(
        '/api/v1/profiles/me/',
        headers=headers(viewer),
        json={
            'preferences': {
                'min_age': 25,
                'max_age': 40,
                'religions': ['Hindu'],
                'communities': ['Kamma'],
                'mother_tongues': ['Telugu'],
                'educations': ['MBBS'],
                'occupations': ['Doctor'],
                'marital_statuses': ['never_married'],
                'states': ['Telangana'],
                'cities': ['Hyderabad'],
            }
        },
    )
    assert patched.status_code == 200, patched.text
    response = client.get('/api/v1/discovery/recommended/', headers=headers(viewer))
    assert response.status_code == 200, response.text
    names = [item['full_name'] for item in response.json()['data']]
    assert names == ['Ananya Rao']


def test_recently_viewed_records_profile_views(client):
    viewer, candidates, _, _, _ = setup_candidates(client)
    target = candidates[0][1]
    first = client.get('/api/v1/discovery/recently-viewed/', headers=headers(viewer))
    assert first.status_code == 200
    assert first.json()['data'] == []

    detail = client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer))
    assert detail.status_code == 200
    client.get(f"/api/v1/profiles/{target['id']}/", headers=headers(viewer))
    viewed = client.get('/api/v1/discovery/recently-viewed/', headers=headers(viewer))
    assert viewed.status_code == 200
    assert [item['id'] for item in viewed.json()['data']] == [target['id']]


def test_blocked_profiles_are_excluded(client):
    viewer, candidates, _, _, _ = setup_candidates(client)
    target_tokens, target = candidates[0]
    blocked = client.post(
        '/api/v1/moderation/blocks/',
        headers=headers(viewer),
        json={'user_id': target_tokens['user']['id']},
    )
    assert blocked.status_code == 201
    response = client.get('/api/v1/discovery/', headers=headers(viewer))
    names = {item['full_name'] for item in response.json()['data']}
    assert 'Ananya Rao' not in names
    assert len(names) == 2
