from tests.helpers import headers, make_user


def pair(client, first='9200000001', second='9200000002', **second_overrides):
    viewer, _ = make_user(client, first, profile_overrides={'gender': 'male', 'full_name': 'Viewer Male'})
    target, target_profile = make_user(
        client, second, profile_overrides={'gender': 'female', 'full_name': 'Target Female', **second_overrides}
    )
    return viewer, target, target_profile


def send_interest(client, sender, profile_id, message=''):
    response = client.post(
        '/api/v1/interests/',
        headers=headers(sender),
        json={'profile_id': profile_id, 'message': message},
    )
    assert response.status_code == 201, response.text
    return response.json()['data']


def test_send_interest_validation(client):
    viewer, target, target_profile = pair(client)
    own_profile = client.get('/api/v1/profiles/me/', headers=headers(viewer)).json()['data']
    self_interest = client.post(
        '/api/v1/interests/', headers=headers(viewer), json={'profile_id': own_profile['id']}
    )
    assert self_interest.status_code == 404
    assert self_interest.json()['error']['code'] == 'profile_not_found'

    bad_uuid = client.post('/api/v1/interests/', headers=headers(viewer), json={'profile_id': 'not-a-uuid'})
    assert bad_uuid.status_code == 422
    assert bad_uuid.json()['error']['code'] == 'validation_error'

    hidden_tokens, hidden_profile = make_user(
        client, '9200000003', profile_overrides={'gender': 'female', 'visibility': 'hidden'}
    )
    hidden = client.post('/api/v1/interests/', headers=headers(viewer), json={'profile_id': hidden_profile['id']})
    assert hidden.status_code == 404


def test_interest_lifecycle_and_listing(client):
    viewer, target, target_profile = pair(client)
    sent = send_interest(client, viewer, target_profile['id'], 'Hello there')
    assert sent['status'] == 'pending'

    duplicate = client.post(
        '/api/v1/interests/', headers=headers(viewer), json={'profile_id': target_profile['id']}
    )
    assert duplicate.status_code == 400
    assert duplicate.json()['error']['code'] == 'interest_exists'

    sent_list = client.get('/api/v1/interests/sent/', headers=headers(viewer))
    assert sent_list.status_code == 200
    sent_body = sent_list.json()
    assert sent_body['meta']['total'] == 1
    item = sent_body['data'][0]
    assert item['id'] == sent['id']
    assert item['status'] == 'pending'
    assert item['direction'] == 'sent'
    assert item['message'] == 'Hello there'
    assert item['profile']['full_name'] == 'Target Female'
    assert item['profile']['interest_status']['status'] == 'pending'
    assert item['created_at']

    received = client.get('/api/v1/interests/received/', headers=headers(target))
    assert received.status_code == 200
    received_item = received.json()['data'][0]
    assert received_item['direction'] == 'received'
    assert received_item['profile']['full_name'] == 'Viewer Male'

    filtered = client.get('/api/v1/interests/received/', headers=headers(target), params={'status': 'accepted'})
    assert filtered.json()['data'] == []

    # Only the recipient can accept.
    sender_accept = client.patch(
        f"/api/v1/interests/{sent['id']}/", headers=headers(viewer), json={'action': 'accept'}
    )
    assert sender_accept.status_code == 403
    invalid_action = client.patch(
        f"/api/v1/interests/{sent['id']}/", headers=headers(target), json={'action': 'nonsense'}
    )
    assert invalid_action.status_code == 422

    accepted = client.patch(
        f"/api/v1/interests/{sent['id']}/", headers=headers(target), json={'action': 'accept'}
    )
    assert accepted.status_code == 200, accepted.text
    accepted_data = accepted.json()['data']
    assert accepted_data['status'] == 'accepted'
    assert accepted_data['conversation_id']

    handled = client.patch(
        f"/api/v1/interests/{sent['id']}/", headers=headers(target), json={'action': 'accept'}
    )
    assert handled.status_code == 400
    assert handled.json()['error']['code'] == 'interest_already_handled'

    # The accepted conversation is visible to both participants.
    conversations = client.get('/api/v1/conversations/', headers=headers(viewer)).json()['data']
    assert conversations[0]['id'] == accepted_data['conversation_id']
    assert conversations[0]['profile']['full_name'] == 'Target Female'


def test_decline_withdraw_and_resend(client):
    viewer, target, target_profile = pair(client, '9200000010', '9200000011')
    first = send_interest(client, viewer, target_profile['id'])
    declined = client.patch(
        f"/api/v1/interests/{first['id']}/", headers=headers(target), json={'action': 'decline'}
    )
    assert declined.status_code == 200
    assert declined.json()['data']['status'] == 'declined'
    assert declined.json()['data']['conversation_id'] is None

    conversations = client.get('/api/v1/conversations/', headers=headers(viewer)).json()['data']
    assert conversations == []

    again = send_interest(client, viewer, target_profile['id'], 'Trying again')
    assert again['id'] == first['id']
    assert again['status'] == 'pending'

    target_withdraw = client.patch(
        f"/api/v1/interests/{again['id']}/", headers=headers(target), json={'action': 'withdraw'}
    )
    assert target_withdraw.status_code == 403

    withdrawn = client.patch(
        f"/api/v1/interests/{again['id']}/", headers=headers(viewer), json={'action': 'withdraw'}
    )
    assert withdrawn.status_code == 200
    assert withdrawn.json()['data']['status'] == 'withdrawn'

    unknown = client.patch(
        '/api/v1/interests/11111111-1111-1111-1111-111111111111/', headers=headers(viewer), json={'action': 'accept'}
    )
    assert unknown.status_code == 404


def test_interests_pagination(client):
    viewer, target, target_profile = pair(client, '9200000020', '9200000021')
    for index in range(3):
        extra_tokens, extra_profile = make_user(
            client, f'92000001{index:02d}', profile_overrides={'gender': 'female', 'full_name': f'Extra {index}'}
        )
        send_interest(client, viewer, extra_profile['id'])

    page = client.get('/api/v1/interests/sent/', headers=headers(viewer), params={'page_size': 2})
    body = page.json()
    assert len(body['data']) == 2
    assert body['meta'] == {'page': 1, 'page_size': 2, 'total': 3, 'total_pages': 2}
    second = client.get('/api/v1/interests/sent/', headers=headers(viewer), params={'page_size': 2, 'page': 2})
    assert len(second.json()['data']) == 1


def test_shortlist_add_list_and_delete(client):
    viewer, target, target_profile = pair(client, '9200000030', '9200000031')
    added = client.post('/api/v1/shortlists/', headers=headers(viewer), json={'profile_id': target_profile['id']})
    assert added.status_code == 201
    shortlist_id = added.json()['data']['id']

    duplicate = client.post('/api/v1/shortlists/', headers=headers(viewer), json={'profile_id': target_profile['id']})
    assert duplicate.status_code == 201
    assert duplicate.json()['data']['id'] == shortlist_id

    listing = client.get('/api/v1/shortlists/', headers=headers(viewer)).json()
    assert listing['meta']['total'] == 1
    item = listing['data'][0]
    assert item['id'] == target_profile['id']
    assert item['shortlist_id'] == shortlist_id
    assert item['is_shortlisted'] is True
    assert item['full_name'] == 'Target Female'

    detail = client.get(f"/api/v1/profiles/{target_profile['id']}/", headers=headers(viewer)).json()['data']
    assert detail['is_shortlisted'] is True

    # The recommendations cache must be invalidated too, otherwise cards keep their old state.
    warmed = client.get('/api/v1/discovery/recommended/', headers=headers(viewer)).json()['data']
    assert next(item for item in warmed if item['id'] == target_profile['id'])['is_shortlisted'] is True

    # Another user cannot remove someone else's shortlist entry.
    other_tokens, _ = make_user(client, '9200000032', profile_overrides={'gender': 'male'})
    blocked_delete = client.delete(f'/api/v1/shortlists/{shortlist_id}/', headers=headers(other_tokens))
    assert blocked_delete.status_code == 200
    assert client.get('/api/v1/shortlists/', headers=headers(viewer)).json()['meta']['total'] == 1

    removed = client.delete(f'/api/v1/shortlists/{shortlist_id}/', headers=headers(viewer))
    assert removed.status_code == 200
    assert client.get('/api/v1/shortlists/', headers=headers(viewer)).json()['data'] == []

    toggled_on = client.post('/api/v1/shortlists/toggle/', headers=headers(viewer), json={'profile_id': target_profile['id']})
    assert toggled_on.status_code == 200
    assert toggled_on.json()['data']['shortlisted'] is True
    toggled_off = client.post('/api/v1/shortlists/toggle/', headers=headers(viewer), json={'profile_id': target_profile['id']})
    assert toggled_off.json()['data']['shortlisted'] is False
    assert client.get('/api/v1/shortlists/', headers=headers(viewer)).json()['data'] == []

    hidden_tokens, hidden_profile = make_user(
        client, '9200000033', profile_overrides={'gender': 'female', 'visibility': 'hidden'}
    )
    hidden = client.post('/api/v1/shortlists/', headers=headers(viewer), json={'profile_id': hidden_profile['id']})
    assert hidden.status_code == 404


def test_block_unblock_listing_and_discovery_effects(client):
    viewer, target, target_profile = pair(client, '9200000040', '9200000041')
    client.post('/api/v1/shortlists/', headers=headers(viewer), json={'profile_id': target_profile['id']})
    sent = send_interest(client, viewer, target_profile['id'])
    accepted = client.patch(
        f"/api/v1/interests/{sent['id']}/", headers=headers(target), json={'action': 'accept'}
    ).json()['data']
    conversation_id = accepted['conversation_id']

    blocked = client.post(
        '/api/v1/moderation/blocks/',
        headers=headers(viewer),
        json={'user_id': target['user']['id'], 'reason': 'Harassment'},
    )
    assert blocked.status_code == 201
    blocks = client.get('/api/v1/moderation/blocks/', headers=headers(viewer)).json()['data']
    assert blocks[0]['user_id'] == target['user']['id']
    assert blocks[0]['full_name'] == 'Target Female'
    assert blocks[0]['reason'] == 'Harassment'

    assert client.get('/api/v1/shortlists/', headers=headers(viewer)).json()['data'] == []
    conversation = client.get('/api/v1/conversations/', headers=headers(viewer)).json()['data'][0]
    assert conversation['id'] == conversation_id
    assert conversation['is_active'] is False
    message = client.post(
        f"/api/v1/conversations/{conversation_id}/messages/", headers=headers(viewer), json={'body': 'Blocked'}
    )
    assert message.status_code == 400
    assert message.json()['error']['code'] == 'conversation_inactive'

    unblocked = client.delete(f"/api/v1/moderation/blocks/{target['user']['id']}/", headers=headers(viewer))
    assert unblocked.status_code == 200
    assert client.get('/api/v1/moderation/blocks/', headers=headers(viewer)).json()['data'] == []
    active = client.get('/api/v1/conversations/', headers=headers(viewer)).json()['data'][0]
    assert active['is_active'] is True

    self_block = client.post('/api/v1/moderation/blocks/', headers=headers(viewer), json={'user_id': viewer['user']['id']})
    assert self_block.status_code == 404
    missing_user = client.post(
        '/api/v1/moderation/blocks/',
        headers=headers(viewer),
        json={'user_id': '11111111-1111-1111-1111-111111111111'},
    )
    assert missing_user.status_code == 404


def test_reports_validation_and_duplicates(client):
    viewer, target, target_profile = pair(client, '9200000050', '9200000051')
    report = client.post(
        '/api/v1/moderation/reports/',
        headers=headers(viewer),
        json={'profile_id': target_profile['id'], 'reason': 'spam', 'details': 'Spam messages'},
    )
    assert report.status_code == 201
    assert report.json()['data']['status'] == 'pending'

    duplicate = client.post(
        '/api/v1/moderation/reports/',
        headers=headers(viewer),
        json={'profile_id': target_profile['id'], 'reason': 'spam'},
    )
    assert duplicate.status_code == 400
    assert duplicate.json()['error']['code'] == 'report_exists'

    invalid_reason = client.post(
        '/api/v1/moderation/reports/',
        headers=headers(viewer),
        json={'profile_id': target_profile['id'], 'reason': 'made_up'},
    )
    assert invalid_reason.status_code == 422

    own_profile = client.get('/api/v1/profiles/me/', headers=headers(viewer)).json()['data']
    own_report = client.post(
        '/api/v1/moderation/reports/',
        headers=headers(viewer),
        json={'profile_id': own_profile['id'], 'reason': 'spam'},
    )
    assert own_report.status_code == 404
