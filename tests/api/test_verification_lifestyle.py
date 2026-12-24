"""Profile verification workflow, lifestyle preferences and preference income filters."""
from io import BytesIO

from PIL import Image

from tests.helpers import authenticate, headers, make_user, set_staff


def image_bytes() -> bytes:
    buffer = BytesIO()
    Image.new('RGB', (80, 80), color=(30, 120, 200)).save(buffer, format='JPEG')
    return buffer.getvalue()


def submit_verification(client, tokens, *, document_type: str = 'government_id', content=None, content_type='image/jpeg'):
    return client.post(
        '/api/v1/profiles/me/verification/',
        headers=headers(tokens),
        data={'document_type': document_type},
        files={'document': ('document.jpg', content if content is not None else image_bytes(), content_type)},
    )


def test_lifestyle_and_income_preferences_roundtrip(client):
    tokens, _ = make_user(
        client,
        '9000000101',
        profile_overrides={
            'lifestyle': {'diet': 'vegetarian', 'smoking': 'never', 'drinking': 'occasionally', 'exercise': 'daily'},
            'preferences': {'min_age': 24, 'max_age': 32, 'min_income': 500000, 'max_income': 2500000},
        },
    )
    me = client.get('/api/v1/profiles/me/', headers=headers(tokens)).json()['data']
    assert me['lifestyle'] == {'diet': 'vegetarian', 'smoking': 'never', 'drinking': 'occasionally', 'exercise': 'daily'}
    assert me['preferences']['min_income'] == 500000
    assert me['preferences']['max_income'] == 2500000
    assert me['verification_status'] == 'unverified'
    assert me['verified'] is False

    updated = client.patch(
        '/api/v1/profiles/me/',
        headers=headers(tokens),
        json={'lifestyle': {'diet': 'vegan'}, 'preferences': {'min_income': 900000}},
    )
    assert updated.status_code == 200, updated.text
    payload = updated.json()['data']
    assert payload['lifestyle']['diet'] == 'vegan'
    assert payload['lifestyle']['smoking'] == 'never'
    assert payload['preferences']['min_income'] == 900000

    invalid = client.patch('/api/v1/profiles/me/', headers=headers(tokens), json={'lifestyle': {'diet': 'junk'}})
    assert invalid.status_code == 422
    invalid_range = client.patch(
        '/api/v1/profiles/me/', headers=headers(tokens), json={'preferences': {'min_income': 10, 'max_income': 5}}
    )
    assert invalid_range.status_code == 422


def test_verification_upload_review_and_public_badge(client):
    user_tokens, profile = make_user(client, '9000000102')
    admin_tokens = authenticate(client, '9000000103')
    set_staff('9000000103')

    submitted = submit_verification(client, user_tokens)
    assert submitted.status_code == 201, submitted.text
    payload = submitted.json()['data']
    assert payload['status'] == 'pending'
    assert payload['latest_request']['document_type'] == 'government_id'
    assert 'object_key' not in submitted.text

    duplicate = submit_verification(client, user_tokens)
    assert duplicate.status_code == 409
    assert duplicate.json()['error']['code'] == 'verification_pending'

    status = client.get('/api/v1/profiles/me/verification/', headers=headers(user_tokens)).json()['data']
    assert status['status'] == 'pending'
    verification_id = status['latest_request']['id']

    assert client.get('/api/v1/admin/verifications/', headers=headers(user_tokens)).status_code == 403
    queue = client.get('/api/v1/admin/verifications/', headers=headers(admin_tokens))
    assert queue.status_code == 200, queue.text
    assert [item['id'] for item in queue.json()['data']] == [verification_id]

    document = client.get(f'/api/v1/admin/verifications/{verification_id}/document/', headers=headers(admin_tokens))
    assert document.status_code == 200
    assert document.headers['content-type'] == 'image/jpeg'
    assert document.content[:3] == b'\xff\xd8\xff'
    assert client.get(f'/api/v1/admin/verifications/{verification_id}/document/', headers=headers(user_tokens)).status_code == 403

    approved = client.post(f'/api/v1/admin/verifications/{verification_id}/approve/', headers=headers(admin_tokens))
    assert approved.status_code == 200, approved.text
    assert approved.json()['data']['status'] == 'verified'

    public = client.get(f"/api/v1/profiles/{profile['id']}/", headers=headers(admin_tokens)).json()['data']
    assert public['verified'] is True

    other_tokens, other_profile = make_user(client, '9000000104', profile_overrides={'gender': 'female'})
    assert other_profile
    verified_only = client.get('/api/v1/discovery/', headers=headers(other_tokens), params={'verified': 'true'})
    assert verified_only.status_code == 200
    assert profile['id'] in [item['id'] for item in verified_only.json()['data']]

    again = submit_verification(client, user_tokens)
    assert again.status_code == 409
    assert again.json()['error']['code'] == 'already_verified'


def test_verification_rejection_flow_and_validation(client):
    user_tokens, profile = make_user(client, '9000000105')
    admin_tokens = authenticate(client, '9000000106')
    set_staff('9000000106')

    bad_type = submit_verification(client, user_tokens, document_type='selfie')
    assert bad_type.status_code == 400
    assert bad_type.json()['error']['code'] == 'invalid_document_type'

    bad_file = submit_verification(client, user_tokens, content=b'not an image', content_type='image/jpeg')
    assert bad_file.status_code == 400
    assert bad_file.json()['error']['code'] == 'invalid_image'

    first = submit_verification(client, user_tokens)
    assert first.status_code == 201, first.text
    verification_id = first.json()['data']['latest_request']['id']

    missing_reason = client.post(
        f'/api/v1/admin/verifications/{verification_id}/reject/', headers=headers(admin_tokens), json={'reason': ''}
    )
    assert missing_reason.status_code == 400
    assert missing_reason.json()['error']['code'] == 'reason_required'

    rejected = client.post(
        f'/api/v1/admin/verifications/{verification_id}/reject/',
        headers=headers(admin_tokens),
        json={'reason': 'Document photo is unreadable.'},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()['data']['status'] == 'rejected'
    assert rejected.json()['data']['latest_request']['rejection_reason'] == 'Document photo is unreadable.'

    public = client.get(f"/api/v1/profiles/{profile['id']}/", headers=headers(admin_tokens)).json()['data']
    assert public['verified'] is False

    double_review = client.post(f'/api/v1/admin/verifications/{verification_id}/approve/', headers=headers(admin_tokens))
    assert double_review.status_code == 409
    assert double_review.json()['error']['code'] == 'verification_not_pending'

    resubmitted = submit_verification(client, user_tokens)
    assert resubmitted.status_code == 201, resubmitted.text
    assert resubmitted.json()['data']['status'] == 'pending'
