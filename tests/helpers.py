from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient


def headers(tokens: dict) -> dict[str, str]:
    return {'Authorization': f"Bearer {tokens['access']}"}


TEST_PASSWORD = 'Testpass123!'


def authenticate(client: TestClient, mobile: str = '9876543210', **extra: Any) -> dict:
    """Register (or sign in, if the account already exists) and return the auth payload."""
    registered = client.post(
        '/api/v1/auth/register/',
        json={
            'mobile_number': mobile,
            'email': f'{mobile}@example.com',
            'password': TEST_PASSWORD,
            'full_name': 'Test User',
            **extra,
        },
    )
    if registered.status_code == 409:
        registered = client.post(
            '/api/v1/auth/login/', json={'identifier': mobile, 'password': TEST_PASSWORD, **extra}
        )
    assert registered.status_code in (200, 201), registered.text
    return registered.json()['data']


def adult_dob(years: int = 30) -> str:
    today = date.today()
    try:
        born = today.replace(year=today.year - years)
    except ValueError:
        born = today.replace(year=today.year - years, day=28)
    return (born - timedelta(days=1)).isoformat()


def profile_payload(gender: str = 'male', **overrides: Any) -> dict:
    payload: dict[str, Any] = {
        'full_name': 'Test User' if gender == 'male' else 'Test Partner',
        'profile_for': 'self',
        'gender': gender,
        'date_of_birth': adult_dob(30),
        'height_cm': 170,
        'marital_status': 'never_married',
        'mother_tongue': 'Telugu',
        'about': 'A detailed and genuine introduction for compatibility.',
        'location': {'country': 'India', 'state': 'Telangana', 'city': 'Hyderabad'},
        'religion': {'religion': 'Hindu', 'community': 'Kamma'},
        'education': {'highest_education': 'B.Tech', 'field_of_study': 'Engineering', 'institution': 'JNTU'},
        'occupation': {
            'occupation': 'Software Engineer',
            'employer': 'Acme',
            'employment_type': 'private',
            'annual_income_min': 1200000,
            'annual_income_max': 1800000,
            'currency': 'INR',
        },
        'family': {'family_type': 'nuclear', 'family_status': 'middle_class'},
        'preferences': {
            'min_age': 21,
            'max_age': 40,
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
    payload.update(overrides)
    return payload


def create_profile(client: TestClient, tokens: dict, **overrides: Any) -> dict:
    payload = profile_payload(**overrides)
    response = client.post('/api/v1/profiles/', json=payload, headers=headers(tokens))
    assert response.status_code == 201, response.text
    return response.json()['data']


def make_user(
    client: TestClient,
    mobile: str,
    *,
    create: bool = True,
    profile_overrides: dict | None = None,
    **overrides: Any,
) -> tuple[dict, dict | None]:
    tokens = authenticate(client, mobile, **overrides)
    profile = None
    if create:
        profile = create_profile(client, tokens, **(profile_overrides or {}))
    return tokens, profile


def upload_photo_bytes(client: TestClient, tokens: dict, *, is_private: bool = False) -> dict:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new('RGB', (64, 64), color=(120, 80, 200)).save(buffer, format='JPEG')
    response = client.post(
        '/api/v1/profiles/me/photos/',
        headers=headers(tokens),
        data={'is_private': str(is_private).lower()},
        files={'photo': ('test.jpg', buffer.getvalue(), 'image/jpeg')},
    )
    assert response.status_code == 201, response.text
    return response.json()['data']


def set_staff(mobile: str) -> None:
    """Mark a user as staff using the test database (there is no public staff-creation endpoint)."""
    from sqlalchemy import text

    from tests.conftest import engine

    with engine.begin() as connection:
        connection.execute(text("UPDATE users SET is_staff = true WHERE mobile_number = :mobile"), {'mobile': mobile})


def seed_plan(
    code: str = 'gold',
    *,
    name: str = 'PelliJodi Gold',
    price_paise: int = 99900,
    duration_days: int = 30,
    is_active: bool = True,
) -> str:
    from sqlalchemy import text

    from tests.conftest import engine

    with engine.begin() as connection:
        plan_id = connection.execute(
            text(
                '''
                INSERT INTO subscription_plans
                    (id, code, name, description, price_paise, duration_days, features,
                     contact_unlocks, is_active, sort_order, created_at, updated_at)
                VALUES
                    (gen_random_uuid(), :code, :name, :name, :price_paise, :duration_days,
                     '[]'::json, 20, :is_active, 1, now(), now())
                ON CONFLICT (code) DO UPDATE SET price_paise = EXCLUDED.price_paise,
                    duration_days = EXCLUDED.duration_days, is_active = EXCLUDED.is_active
                RETURNING id
                '''
            ),
            {
                'code': code,
                'name': name,
                'price_paise': price_paise,
                'duration_days': duration_days,
                'is_active': is_active,
            },
        ).scalar_one()
    return str(plan_id)


def accepted_conversation(client, mobile_a: str = '9300000001', mobile_b: str = '9300000002'):
    a, _ = make_user(client, mobile_a, profile_overrides={'gender': 'male', 'full_name': 'Alpha User'})
    b, b_profile = make_user(client, mobile_b, profile_overrides={'gender': 'female', 'full_name': 'Beta User'})
    sent = client.post('/api/v1/interests/', headers=headers(a), json={'profile_id': b_profile['id']})
    assert sent.status_code == 201, sent.text
    accepted = client.patch(
        f"/api/v1/interests/{sent.json()['data']['id']}/", headers=headers(b), json={'action': 'accept'}
    )
    assert accepted.status_code == 200, accepted.text
    return a, b, accepted.json()['data']['conversation_id'], b_profile


def receive_until(ws, event_type: str, limit: int = 20) -> dict:
    for _ in range(limit):
        event = ws.receive_json()
        if event.get('type') == event_type:
            return event
    raise AssertionError(f'Did not receive {event_type!r} event within {limit} messages')
