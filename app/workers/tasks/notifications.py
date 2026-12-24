import json
import logging
import smtplib
import urllib.request
from email.message import EmailMessage
from urllib.parse import urlparse

from sqlalchemy import select

from app.core.config import IS_WORKER_RUNTIME, get_settings
from app.infrastructure.database.models import Device, Notification, NotificationPreference
from app.infrastructure.database.session import SyncSessionLocal
from app.workers.task_compat import shared_task

logger = logging.getLogger(__name__)


class SMSDeliveryError(Exception):
    pass


def _validate_provider_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {'https', 'http'} or not parsed.netloc:
        raise ValueError('Provider webhook URL must be an absolute http(s) URL.')


async def _post_json_async(url: str, payload: object, token: str | None = None, timeout: int = 8) -> int:  # noqa: ASYNC109
    """HTTPS POST through Cloudflare's fetch API (Pyodide sockets cannot do TLS)."""
    _validate_provider_url(url)
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    from app.infrastructure.worker_compat import fetch_json

    status, _ = await fetch_json('POST', url, headers=headers, json_body=payload, timeout=timeout)
    return status


def _post_json(url: str, payload: object, token: str | None = None, timeout: int = 8) -> int:
    """POST JSON to an explicitly configured HTTP(S) endpoint and return the status code."""
    _validate_provider_url(url)
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(  # noqa: S310 - scheme validated above
        url,
        data=json.dumps(payload).encode(),
        headers=headers,
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - scheme validated above
        return int(response.status)


def _send_email(to_address: str, subject: str, body: str) -> str:
    settings = get_settings()
    if settings.brevo_api_key:
        payload = {
            'sender': {'name': settings.email_from_name, 'email': settings.email_from},
            'to': [{'email': to_address}],
            'subject': subject,
            'textContent': body,
        }
        request = urllib.request.Request(
            'https://api.brevo.com/v3/smtp/email',
            data=json.dumps(payload).encode(),
            headers={'api-key': settings.brevo_api_key, 'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - fixed https endpoint
            if int(response.status) >= 300:
                raise OSError(f'Brevo returned HTTP {response.status}')
        return 'sent'
    if not settings.smtp_host:
        logger.info('Password reset email skipped: no email provider is configured', extra={'channel': 'email'})
        return 'skipped'
    message = EmailMessage()
    message['From'] = settings.smtp_from
    message['To'] = to_address
    message['Subject'] = subject
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password or '')
        smtp.send_message(message)
    return 'sent'


async def _send_email_async(to_address: str, subject: str, body: str) -> str:
    settings = get_settings()
    if settings.brevo_api_key:
        from app.infrastructure.worker_compat import fetch_json

        payload = {
            'sender': {'name': settings.email_from_name, 'email': settings.email_from},
            'to': [{'email': to_address}],
            'subject': subject,
            'textContent': body,
        }
        status, _ = await fetch_json(
            'POST',
            'https://api.brevo.com/v3/smtp/email',
            headers={'api-key': settings.brevo_api_key, 'Content-Type': 'application/json'},
            json_body=payload,
            timeout=15,
        )
        if status >= 300:
            raise OSError(f'Brevo returned HTTP {status}')
        return 'sent'
    if not settings.smtp_host:
        logger.info('Password reset email skipped: no email provider is configured', extra={'channel': 'email'})
        return 'skipped'
    # Raw SMTP with STARTTLS cannot run over Pyodide's TLS-less sockets.
    logger.warning('Password reset email skipped: SMTP is not available in the Workers runtime', extra={'channel': 'email'})
    return 'skipped'


async def _send_password_reset_async(identifier: str, channel: str, code: str) -> str:
    """Worker-runtime delivery using Cloudflare fetch for HTTPS provider calls."""
    settings = get_settings()
    if channel == 'email':
        return await _send_email_async(
            identifier,
            'Your PelliJodi password reset code',
            f'Your PelliJodi password reset code is {code}.\n\n'
            'It expires in 10 minutes. If you did not request this, you can ignore this email.',
        )
    if settings.sms_provider == 'noop':
        logger.info('Password reset SMS skipped by noop provider', extra={'channel': 'sms'})
        return 'skipped'
    if settings.sms_provider != 'webhook' or not settings.sms_webhook_url:
        raise SMSDeliveryError('SMS provider is not configured')
    try:
        status = await _post_json_async(
            settings.sms_webhook_url,
            {
                'to': f'+91{identifier}',
                'message': f'Your PelliJodi password reset code is {code}. It expires in 10 minutes.',
                'reference': 'password-reset',
            },
            token=settings.sms_webhook_token,
        )
    except (OSError, ValueError) as exc:
        raise SMSDeliveryError(type(exc).__name__) from exc
    if status >= 300:
        raise SMSDeliveryError(f'SMS provider returned HTTP {status}')
    return 'sent'


@shared_task(
    bind=True,
    autoretry_for=(SMSDeliveryError, OSError),
    retry_backoff=15,
    retry_backoff_max=120,
    max_retries=3,
)
def send_password_reset(self, identifier: str, channel: str, code: str) -> str:
    """Deliver a password reset code by email or SMS. Idempotent; retried with backoff."""
    if IS_WORKER_RUNTIME:
        from app.infrastructure.worker_compat import run_background

        async def _deliver() -> None:
            try:
                await _send_password_reset_async(identifier, channel, code)
            except Exception as exc:  # noqa: BLE001 - background delivery must not crash the isolate
                logger.warning('Password reset delivery failed: %s', type(exc).__name__)

        run_background(_deliver())
        return 'queued'
    settings = get_settings()
    if channel == 'email':
        return _send_email(
            identifier,
            'Your PelliJodi password reset code',
            f'Your PelliJodi password reset code is {code}.\n\n'
            'It expires in 10 minutes. If you did not request this, you can ignore this email.',
        )
    if settings.sms_provider == 'noop':
        logger.info('Password reset SMS skipped by noop provider', extra={'channel': 'sms'})
        return 'skipped'
    if settings.sms_provider != 'webhook' or not settings.sms_webhook_url:
        raise SMSDeliveryError('SMS provider is not configured')

    try:
        status = _post_json(
            settings.sms_webhook_url,
            {
                'to': f'+91{identifier}',
                'message': f'Your PelliJodi password reset code is {code}. It expires in 10 minutes.',
                'reference': 'password-reset',
            },
            token=settings.sms_webhook_token,
        )
    except (OSError, ValueError) as exc:
        raise SMSDeliveryError(type(exc).__name__) from exc
    if status >= 300:
        raise SMSDeliveryError(f'SMS provider returned HTTP {status}')
    return 'sent'


async def _deliver_notification_async(notification_id: str) -> str:
    """Worker-runtime push delivery through Cloudflare fetch."""
    with SyncSessionLocal() as db:
        notification = db.get(Notification, notification_id)
        if not notification:
            return 'missing'
        if notification.delivery_status == 'sent':
            return 'sent'
        settings = get_settings()
        preference = (
            db.execute(
                select(NotificationPreference).where(NotificationPreference.user_id == notification.user_id)
            )
        ).scalar_one_or_none()
        devices = list(
            db.execute(
                select(Device).where(Device.user_id == notification.user_id, Device.push_token != '')
            ).scalars()
        )
        if (preference and not preference.push_enabled) or not devices:
            notification.delivery_status = 'in-app'
            db.commit()
            return 'no-device'
        payload = [
            {
                'to': device.push_token,
                'title': notification.title,
                'body': notification.body,
                'data': notification.data,
                'sound': 'default',
            }
            for device in devices
        ]
        try:
            status = await _post_json_async(settings.expo_push_url, payload)
            if status >= 300:
                raise OSError(f'Expo push returned HTTP {status}')
            notification.delivery_status = 'sent'
            db.commit()
            return 'sent'
        except (OSError, ValueError) as exc:
            notification.delivery_status = 'failed'
            db.commit()
            logger.warning('Expo push delivery failed: %s', type(exc).__name__)
            return 'failed'


@shared_task(bind=True, max_retries=3, retry_backoff=20)
def deliver_notification(self, notification_id: str) -> str:
    """Deliver an Expo push for the persisted in-app notification when configured."""
    if IS_WORKER_RUNTIME:
        from app.infrastructure.worker_compat import run_background

        run_background(_deliver_notification_async(notification_id))
        return 'queued'
    with SyncSessionLocal() as db:
        notification = db.get(Notification, notification_id)
        if not notification:
            return 'missing'
        if notification.delivery_status == 'sent':
            return 'sent'
        settings = get_settings()
        preference = (
            db.execute(
                select(NotificationPreference).where(NotificationPreference.user_id == notification.user_id)
            )
        ).scalar_one_or_none()
        devices = list(
            db.execute(
                select(Device).where(Device.user_id == notification.user_id, Device.push_token != '')
            ).scalars()
        )
        if (preference and not preference.push_enabled) or not devices:
            notification.delivery_status = 'in-app'
            db.commit()
            return 'no-device'
        payload = [
            {
                'to': device.push_token,
                'title': notification.title,
                'body': notification.body,
                'data': notification.data,
                'sound': 'default',
            }
            for device in devices
        ]
        try:
            status = _post_json(settings.expo_push_url, payload)
            if status >= 300:
                raise OSError(f'Expo push returned HTTP {status}')
            notification.delivery_status = 'sent'
            db.commit()
            return 'sent'
        except (OSError, ValueError) as exc:
            notification.delivery_status = 'failed'
            db.commit()
            raise self.retry(exc=exc) from exc
