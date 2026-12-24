"""Locust load test for the PelliJodi FastAPI backend.

Each simulated user performs the development OTP login once, creates a profile and then exercises
the read-heavy mobile paths. Run against an isolated database/Redis logical DB with generous OTP
limits so the baseline measures API latency rather than OTP throttling:

    LOCUST_HOST=http://127.0.0.1:8001 locust -f loadtests/locustfile.py \
        --headless -u 20 -r 5 -t 30s --only-summary
"""
import os
import random
import uuid

from locust import HttpUser, between, task


def unique_mobile() -> str:
    return f'9{uuid.uuid4().int % 1_000_000_000:09d}'


class PelliJodiUser(HttpUser):
    wait_time = between(1, 3)
    host = os.getenv('LOCUST_HOST', 'http://127.0.0.1:8000')

    def on_start(self) -> None:
        self.token_ready = False
        self.mobile = unique_mobile()
        self.password = os.getenv('LOAD_TEST_PASSWORD', 'Loadtest123!')
        credentials = {
            'mobile_number': self.mobile,
            'email': f'{self.mobile}@loadtest.example',
            'password': self.password,
            'installation_id': f'load-{self.mobile}',
            'platform': 'android',
        }
        response = self.client.post(
            '/api/v1/auth/register/',
            json={**credentials, 'full_name': f'Load User {self.mobile[-4:]}'},
            name='auth register',
        )
        if response.status_code == 409:
            response = self.client.post(
                '/api/v1/auth/login/',
                json={'identifier': self.mobile, 'password': self.password},
                name='auth login',
            )
        if response.status_code not in (200, 201):
            return
        payload = response.json()['data']
        self.token = payload['access']
        self.refresh = payload['refresh']
        self.headers = {'Authorization': f'Bearer {self.token}'}
        gender = random.choice(('male', 'female'))
        profile = self.client.post(
            '/api/v1/profiles/',
            headers=self.headers,
            json={
                'full_name': f'Load User {self.mobile[-4:]}',
                'profile_for': 'self',
                'gender': gender,
                'date_of_birth': '1996-06-15',
                'height_cm': 168,
                'marital_status': 'never_married',
                'mother_tongue': 'Telugu',
                'about': 'Load test profile used for baseline performance validation.',
                'location': {'country': 'India', 'state': 'Telangana', 'city': 'Hyderabad'},
                'religion': {'religion': 'Hindu', 'community': 'Kamma'},
                'education': {'highest_education': 'B.Tech'},
                'occupation': {'occupation': 'Software Engineer', 'annual_income_max': 1500000},
            },
            name='profiles create',
        )
        if profile.status_code == 201:
            self.profile_id = profile.json()['data']['id']
            self.token_ready = True

    @task(6)
    def discovery(self) -> None:
        if not self.token_ready:
            return
        self.client.get('/api/v1/discovery/', headers=self.headers, params={'page_size': 20}, name='discovery')

    @task(4)
    def recommendations(self) -> None:
        if not self.token_ready:
            return
        self.client.get('/api/v1/discovery/recommended/', headers=self.headers, name='discovery recommended')

    @task(3)
    def dashboard(self) -> None:
        if not self.token_ready:
            return
        self.client.get('/api/v1/dashboard/', headers=self.headers, name='dashboard')

    @task(3)
    def notifications(self) -> None:
        if not self.token_ready:
            return
        self.client.get('/api/v1/notifications/', headers=self.headers, params={'page_size': 20}, name='notifications')

    @task(2)
    def conversations(self) -> None:
        if not self.token_ready:
            return
        self.client.get('/api/v1/conversations/', headers=self.headers, params={'page_size': 20}, name='conversations')

    @task(2)
    def my_profile(self) -> None:
        if not self.token_ready:
            return
        self.client.get('/api/v1/profiles/me/', headers=self.headers, name='profiles me')

    @task(1)
    def plans(self) -> None:
        self.client.get('/api/v1/subscriptions/plans/', name='subscription plans')

    @task(1)
    def health(self) -> None:
        self.client.get('/health/live/', name='health live')

    def on_stop(self) -> None:
        if getattr(self, 'refresh', None):
            self.client.post('/api/v1/auth/logout/', headers={'Authorization': f'Bearer {self.token}'}, json={'refresh': self.refresh}, name='auth logout')
