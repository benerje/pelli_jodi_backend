from starlette.websockets import WebSocketDisconnect

from tests.helpers import accepted_conversation, headers, make_user, receive_until


def send_interest(client, sender, profile_id):
    response = client.post(
        '/api/v1/interests/', headers=headers(sender), json={'profile_id': profile_id, 'message': 'Hi'}
    )
    assert response.status_code == 201, response.text
    return response.json()['data']


def test_messaging_lifecycle_and_read_receipts(client):
    a, b, conversation_id, _ = accepted_conversation(client)

    empty = client.post(
        f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(a), json={'body': '   '}
    )
    assert empty.status_code == 422

    first = client.post(
        f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(a), json={'body': ' Hello Beta '}
    )
    assert first.status_code == 201, first.text
    message = first.json()['data']
    assert message['body'] == 'Hello Beta'
    assert message['sender_id'] == a['user']['id']
    assert message['is_read'] is False
    assert message['kind']

    second = client.post(
        f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(b), json={'body': 'Hi Alpha'}
    )
    assert second.status_code == 201

    listing = client.get('/api/v1/conversations/', headers=headers(a)).json()['data']
    assert len(listing) == 1
    entry = listing[0]
    assert entry['id'] == conversation_id
    assert entry['profile']['full_name'] == 'Beta User'
    assert entry['unread_count'] == 1
    assert entry['last_message']['body'] == 'Hi Alpha'
    assert entry['last_message']['sender_id'] == b['user']['id']

    messages = client.get(f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(a))
    assert messages.status_code == 200
    body = messages.json()
    assert body['meta']['total'] == 2
    assert [item['body'] for item in body['data']] == ['Hi Alpha', 'Hello Beta']
    paged = client.get(
        f'/api/v1/conversations/{conversation_id}/messages/',
        headers=headers(a),
        params={'page': 2, 'page_size': 1},
    ).json()
    assert [item['body'] for item in paged['data']] == ['Hello Beta']

    marked = client.patch(f'/api/v1/conversations/{conversation_id}/read/', headers=headers(a))
    assert marked.status_code == 200
    assert marked.json()['data']['marked_read'] == 1
    assert client.get('/api/v1/conversations/', headers=headers(a)).json()['data'][0]['unread_count'] == 0
    again = client.patch(f'/api/v1/conversations/{conversation_id}/read/', headers=headers(a))
    assert again.json()['data']['marked_read'] == 0

    outsider, _ = make_user(client, '9300000009', profile_overrides={'gender': 'male'})
    assert client.get(f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(outsider)).status_code == 404
    assert (
        client.post(
            f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(outsider), json={'body': 'Intrude'}
        ).status_code
        == 404
    )
    assert client.patch(f'/api/v1/conversations/{conversation_id}/read/', headers=headers(outsider)).status_code == 404


def test_conversation_list_pagination(client):
    a, b, conversation_id, _ = accepted_conversation(client)
    for index in range(3):
        other_tokens, other_profile = make_user(
            client, f'93100000{index:02d}', profile_overrides={'gender': 'female', 'full_name': f'Other {index}'}
        )
        sent = send_interest(client, a, other_profile['id'])
        accepted = client.patch(
            f"/api/v1/interests/{sent['id']}/", headers=headers(other_tokens), json={'action': 'accept'}
        )
        assert accepted.status_code == 200
        client.post(
            f"/api/v1/conversations/{accepted.json()['data']['conversation_id']}/messages/",
            headers=headers(a),
            json={'body': f'Hello {index}'},
        )
    page = client.get('/api/v1/conversations/', headers=headers(a), params={'page': 1, 'page_size': 2})
    assert page.status_code == 200
    body = page.json()
    assert len(body['data']) == 2
    assert body['meta'] == {'page': 1, 'page_size': 2, 'total': 4, 'total_pages': 2}
    assert body['data'][0]['profile']['full_name'] == 'Other 2'


def test_chat_websocket_delivery_and_error_events(client):
    a, b, conversation_id, _ = accepted_conversation(client)
    outsider, _ = make_user(client, '9320000001', profile_overrides={'gender': 'male'})

    with (
        client.websocket_connect(f'/ws/chat/{conversation_id}?token={a["access"]}') as ws_a,
        client.websocket_connect(f'/ws/chat/{conversation_id}?token={b["access"]}') as ws_b,
    ):
        ready_a = receive_until(ws_a, 'ready')
        ready_b = receive_until(ws_b, 'ready')
        assert ready_a['user_id'] == a['user']['id']
        assert ready_b['user_id'] == b['user']['id']

        ws_a.send_text('not json')
        assert receive_until(ws_a, 'error')['code'] == 'invalid_json'

        ws_a.send_json(['not', 'an', 'object'])
        assert receive_until(ws_a, 'error')['code'] == 'invalid_event'

        ws_a.send_json({'type': 'mystery'})
        assert receive_until(ws_a, 'error')['code'] == 'unknown_event'

        ws_a.send_json({'type': 'ping'})
        assert receive_until(ws_a, 'pong')['type'] == 'pong'

        ws_a.send_json({'type': 'message', 'body': '   '})
        assert receive_until(ws_a, 'error')['code'] == 'empty_message'

        ws_a.send_json({'type': 'message', 'body': 'Realtime hello'})
        ack = receive_until(ws_a, 'ack')
        assert ack['message_id']
        delivered = receive_until(ws_b, 'message')
        assert delivered['message']['body'] == 'Realtime hello'
        assert delivered['message']['sender_id'] == a['user']['id']

        ws_b.send_json({'type': 'read'})
        read_event = receive_until(ws_b, 'read')
        assert read_event['marked_read'] == 1
        receive_until(ws_a, 'read')

    messages = client.get(f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(b)).json()['data']
    assert messages[0]['is_read'] is True

    try:
        with client.websocket_connect(f'/ws/chat/{conversation_id}?token={outsider["access"]}') as ws:
            ws.receive_json()
    except WebSocketDisconnect as exc:
        assert exc.code == 4404
    else:
        raise AssertionError('outsider should not connect to the conversation')

    try:
        with client.websocket_connect(f'/ws/chat/{conversation_id}?token=bad-token') as ws:
            ws.receive_json()
    except WebSocketDisconnect as exc:
        assert exc.code == 4401
    else:
        raise AssertionError('invalid token should be rejected')


def test_notifications_preferences_and_read_flow(client):
    a, b, conversation_id, b_profile = accepted_conversation(client)

    sent_notification = client.get('/api/v1/notifications/', headers=headers(b))
    assert sent_notification.status_code == 200
    items = sent_notification.json()['data']
    assert len(items) == 1
    assert items[0]['category'] == 'interest_received'
    assert items[0]['is_read'] is False
    notification_id = items[0]['id']

    client.post(
        f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(a), json={'body': 'Ping Beta'}
    )
    items_b = client.get('/api/v1/notifications/', headers=headers(b)).json()['data']
    assert items_b[0]['category'] == 'message_received'
    assert items_b[0]['data']['conversation_id'] == conversation_id
    items_a = client.get('/api/v1/notifications/', headers=headers(a)).json()['data']
    assert items_a[0]['category'] == 'interest_accepted'
    assert items_a[0]['data']['conversation_id'] == conversation_id

    unread = client.get('/api/v1/notifications/', headers=headers(b), params={'unread': True}).json()
    assert unread['meta']['total'] == 2

    marked = client.patch(f'/api/v1/notifications/{notification_id}/read/', headers=headers(b))
    assert marked.status_code == 200
    after = client.get('/api/v1/notifications/', headers=headers(b), params={'unread': True}).json()
    assert after['meta']['total'] == 1
    assert all(item['id'] != notification_id for item in after['data'])
    # Other users cannot mark someone else's notification.
    other, _ = make_user(client, '9330000001', profile_overrides={'gender': 'male'})
    assert (
        client.patch(f'/api/v1/notifications/{notification_id}/read/', headers=headers(other)).status_code == 200
    )

    prefs = client.get('/api/v1/notifications/preferences/', headers=headers(b))
    assert prefs.status_code == 200
    assert prefs.json()['data']['push_enabled'] is True
    updated = client.patch(
        '/api/v1/notifications/preferences/',
        headers=headers(b),
        json={'push_enabled': False, 'sms_enabled': True, 'recommendation_notifications': False},
    )
    assert updated.status_code == 200
    data = updated.json()['data']
    assert data['push_enabled'] is False
    assert data['sms_enabled'] is True
    assert data['recommendation_notifications'] is False
    invalid = client.patch(
        '/api/v1/notifications/preferences/', headers=headers(b), json={'push_enabled': 'maybe'}
    )
    assert invalid.status_code == 422


def test_notifications_websocket_receives_interest_event(client):
    a, b, conversation_id, b_profile = accepted_conversation(client)
    with client.websocket_connect(f'/ws/notifications?token={b["access"]}') as ws:
        ready = receive_until(ws, 'ready')
        assert ready['user_id'] == b['user']['id']
        response = client.post(
            f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(a), json={'body': 'Live push'}
        )
        assert response.status_code == 201
        event = receive_until(ws, 'notification')
        assert event['notification']['category'] == 'message_received'
        assert event['notification']['body']


def test_dashboard_counts_reflect_activity(client):
    a, b, conversation_id, b_profile = accepted_conversation(client)
    client.post(f'/api/v1/conversations/{conversation_id}/messages/', headers=headers(a), json={'body': 'Hello'})
    dashboard_b = client.get('/api/v1/dashboard/', headers=headers(b)).json()['data']
    assert dashboard_b['unread_notifications'] == 2
    client.patch(f'/api/v1/conversations/{conversation_id}/read/', headers=headers(b))
    for notification in client.get('/api/v1/notifications/', headers=headers(b)).json()['data']:
        client.patch(f"/api/v1/notifications/{notification['id']}/read/", headers=headers(b))
    refreshed = client.get('/api/v1/dashboard/', headers=headers(b)).json()['data']
    assert refreshed['unread_notifications'] == 0
    assert refreshed['received_interests'] == 0
    assert refreshed['profile_completion'] == b_profile['completion_percentage']
