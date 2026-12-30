import sys
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Cloudflare Python Workers have no separate Celery worker process; tasks run eagerly in-isolate.
IS_WORKER_RUNTIME = sys.platform == 'emscripten'


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore')

    app_name: str = 'PelliJodi API'
    environment: str = 'development'
    debug: bool = False
    api_v1_prefix: str = '/api/v1'

    database_url: str = 'postgresql+asyncpg://postgres@/pellijodi?host=/Users/benerje/tools/pellijodi-pgdata'
    db_pool_size: int = 20
    db_max_overflow: int = 20
    db_pool_timeout: int = 10
    db_pool_recycle: int = 1800
    db_statement_timeout_ms: int = 15000
    # CA bundle for managed PostgreSQL that requires TLS (for example AWS RDS, TiDB Cloud).
    # When set, the async engine verifies the server certificate and hostname.
    db_ssl_root_cert: str | None = None

    redis_url: str = 'redis://127.0.0.1:6379/0'
    redis_socket_timeout: float = 2.0
    redis_max_connections: int = 100

    jwt_secret_key: str = 'local-development-secret-change-me-1234567890'
    jwt_algorithm: str = 'HS256'
    access_token_minutes: int = 15
    refresh_token_days: int = 3650  # effectively permanent; refreshed sessions roll forward
    google_client_ids: str = ''

    password_min_length: int = 8
    password_reset_static_code: str | None = None
    password_reset_ttl_seconds: int = 600
    password_reset_resend_seconds: int = 60
    password_reset_max_attempts: int = 5
    password_reset_send_limit_identifier: int = 3
    password_reset_send_limit_ip: int = 10
    login_failure_limit: int = 10
    login_failure_window_seconds: int = 900
    sms_provider: str = 'noop'
    sms_webhook_url: str | None = None
    sms_webhook_token: str | None = None

    cors_origins: str = 'https://pellijodi.in,https://www.pellijodi.in,http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000'
    trusted_hosts: str = 'localhost,127.0.0.1,10.0.2.2,testserver'
    trust_proxy_headers: bool = False
    request_timeout_seconds: int = 30

    media_root: Path = Path('media')
    photo_auto_approve: bool = False
    max_photo_upload_bytes: int = 10 * 1024 * 1024
    s3_bucket: str | None = None
    s3_region: str = 'ap-south-1'
    s3_endpoint_url: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    cdn_base_url: str | None = None

    celery_broker_url: str = 'redis://127.0.0.1:6379/1'
    celery_result_backend: str = 'redis://127.0.0.1:6379/2'
    celery_task_always_eager: bool = True

    llm_provider: str = 'openai'
    llm_model: str = 'gpt-4o-mini'
    llm_fallback_models: str = ''
    llm_api_key: str | None = None
    llm_api_base: str | None = None
    llm_timeout_seconds: int = 20
    llm_max_retries: int = 2
    llm_daily_budget_usd: float = 25.0
    embedding_model: str = 'text-embedding-3-small'

    # Groq - used for biodata structuring
    groq_api_key: str | None = None
    groq_model: str = 'openai/gpt-oss-120b'
    groq_api_url: str = 'https://api.groq.com/openai/v1/chat/completions'

    payment_provider: str = 'razorpay'
    payment_key_id: str | None = None
    payment_key_secret: str | None = None
    payment_webhook_secret: str | None = None

    expo_push_url: str = 'https://exp.host/--/api/v2/push/send'
    brevo_api_key: str | None = None
    email_from: str = 'no-reply@pellijodi.com'
    email_from_name: str = 'PelliJodi'
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = 'no-reply@pellijodi.com'

    sentry_dsn: str | None = None
    otel_service_name: str = 'pellijodi-api'
    otel_exporter_otlp_endpoint: str | None = None
    log_level: str = 'INFO'
    metrics_token: str | None = None

    def model_post_init(self, __context) -> None:
        if self.environment == 'production':
            if self.debug:
                raise ValueError('debug must be disabled in production')
            if len(self.jwt_secret_key) < 40 or self.jwt_secret_key.startswith('local-'):
                raise ValueError('jwt_secret_key must be a strong production secret')
            if self.password_reset_static_code:
                raise ValueError('password_reset_static_code must be unset in production')
            if self.sms_provider == 'noop':
                raise ValueError('a real SMS provider is required in production')
            if self.sms_provider == 'webhook' and not self.sms_webhook_url:
                raise ValueError('sms_webhook_url is required for the webhook SMS provider')
            if self.celery_task_always_eager and not IS_WORKER_RUNTIME:
                raise ValueError('celery_task_always_eager must be false in production')
            if not self.trusted_hosts.strip() or '*' in [host.strip() for host in self.trusted_hosts.split(',')]:
                raise ValueError('trusted_hosts must list explicit production hostnames')


@lru_cache
def get_settings() -> Settings:
    return Settings()
