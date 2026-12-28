from sqlalchemy import text

from tests.conftest import engine
from tests.helpers import headers, make_user


def _make_super_admin(client, mobile: str = '9500000000') -> dict:
    tokens = make_user(client, mobile, create=False)[0]
    with engine.begin() as connection:
        connection.execute(text("UPDATE users SET role = 'super_admin' WHERE mobile_number = :mobile"), {'mobile': mobile})
    return tokens


def test_admin_single_and_bulk_delete_profiles(client):
    admin = _make_super_admin(client)
    admin_auth = headers(admin)
    _, first = make_user(client, '9500000001', profile_overrides={'gender': 'female'})
    _, second = make_user(client, '9500000002', profile_overrides={'gender': 'female'})
    _, third = make_user(client, '9500000003', profile_overrides={'gender': 'female'})

    # Only a super admin can delete.
    member_tokens, _ = make_user(client, '9500000004', profile_overrides={'gender': 'male'})
    forbidden = client.post(
        f"/api/v1/admin/profiles/{first['id']}/delete/",
        headers=headers(member_tokens),
        json={'reason': 'Not allowed'},
    )
    assert forbidden.status_code == 403

    single = client.post(
        f"/api/v1/admin/profiles/{first['id']}/delete/",
        headers=admin_auth,
        json={'reason': 'Duplicate profile'},
    )
    assert single.status_code == 200, single.text
    assert single.json()['data'] == {'profile_id': first['id'], 'deleted': True}
    assert client.get(f"/api/v1/profiles/{first['id']}/", headers=headers(member_tokens)).status_code == 404

    bulk = client.post(
        '/api/v1/admin/profiles/delete-bulk/',
        headers=admin_auth,
        json={'profile_ids': [second['id'], third['id'], first['id']], 'reason': 'Cleanup batch'},
    )
    assert bulk.status_code == 200, bulk.text
    data = bulk.json()['data']
    assert sorted(data['deleted_ids']) == sorted([second['id'], third['id']])
    assert data['missing_ids'] == [first['id']]
    assert data['deleted_count'] == 2

    discovery = client.get('/api/v1/discovery/?page_size=50', headers=headers(member_tokens))
    assert discovery.status_code == 200
    remaining_ids = {row['id'] for row in discovery.json()['data']}
    assert first['id'] not in remaining_ids
    assert second['id'] not in remaining_ids
    assert third['id'] not in remaining_ids
