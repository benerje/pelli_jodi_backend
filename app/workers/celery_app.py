from celery import Celery

from app.core.config import IS_WORKER_RUNTIME, get_settings

settings = get_settings()

celery_app = Celery(
    'pellijodi',
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        'app.workers.tasks.notifications',
        'app.workers.tasks.media',
        'app.workers.tasks.maintenance',
        'app.workers.tasks.ai',
    ],
)

celery_app.conf.update(
    # Cloudflare Workers have no separate Celery worker process or broker; run tasks eagerly.
    task_always_eager=settings.celery_task_always_eager or IS_WORKER_RUNTIME,
    task_eager_propagates=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=90,
    task_soft_time_limit=75,
    task_default_retry_delay=30,
    task_max_retries=3,
    result_expires=3600,
    task_routes={
        'app.workers.tasks.notifications.*': {'queue': 'notifications'},
        'app.workers.tasks.media.*': {'queue': 'media'},
        'app.workers.tasks.ai.*': {'queue': 'ai'},
        'app.workers.tasks.maintenance.*': {'queue': 'maintenance'},
    },
    beat_schedule={
        'expire-subscriptions-hourly': {
            'task': 'app.workers.tasks.maintenance.expire_subscriptions',
            'schedule': 3600.0,
        },
        'cleanup-login-history-daily': {
            'task': 'app.workers.tasks.maintenance.cleanup_login_history',
            'schedule': 86400.0,
        },
        'cleanup-revoked-tokens-daily': {
            'task': 'app.workers.tasks.maintenance.cleanup_revoked_tokens',
            'schedule': 86400.0,
        },
    },
)
