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


def password_reset_email(code: str) -> tuple[str, str, str]:
    subject = 'Your PelliJodi password reset code'
    text = (
        f'Your PelliJodi password reset code is {code}.\n\n'
        'It expires in 10 minutes. If you did not request this, you can ignore this email.'
    )
    html = '''<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>PelliJodi password reset</title>
  </head>
  <body style="margin:0;padding:0;background:#FBF6F0;font-family:Georgia,'Times New Roman',serif;color:#3A2A22;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#FBF6F0;padding:24px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#FFFDF9;border:1px solid #EADBCB;border-radius:20px;overflow:hidden;box-shadow:0 8px 28px rgba(90,45,31,0.08);">
            <tr>
              <td style="background:linear-gradient(135deg,#7A2E2E 0%,#A34A2A 45%,#C98A3A 100%);padding:28px 28px 22px;text-align:center;">
                <div style="font-size:13px;letter-spacing:3px;text-transform:uppercase;color:#F7E7C6;">PelliJodi</div>
                <div style="margin-top:10px;font-size:30px;line-height:1.2;color:#FFF8EF;font-weight:700;">Pelli Pandiri</div>
                <div style="margin-top:8px;font-size:14px;color:#F6E6D2;">A warm step back to your matrimony journey</div>
              </td>
            </tr>
            <tr>
              <td style="padding:8px 28px 0;text-align:center;">
                <div style="height:4px;background:linear-gradient(90deg,#F3D9A6,#D4A24C,#F3D9A6);border-radius:999px;margin:18px 0 0;"></div>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 32px 10px;text-align:center;">
                <div style="display:inline-block;padding:8px 16px;background:#FFF4DE;border:1px solid #F0D9A8;border-radius:999px;color:#8A4B1A;font-size:12px;letter-spacing:1.5px;text-transform:uppercase;font-family:Arial,Helvetica,sans-serif;">Password Reset</div>
                <h1 style="margin:18px 0 10px;font-size:28px;line-height:1.3;color:#5A2D1F;font-weight:700;">Reset your password</h1>
                <p style="margin:0;font-size:16px;line-height:1.7;color:#6A564B;font-family:Arial,Helvetica,sans-serif;">
                  Use the code below to reset your PelliJodi password. This keeps your account safe while you continue your search.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 32px 8px;text-align:center;">
                <div style="background:#FFF8EE;border:1px solid #EBCF9A;border-radius:16px;padding:22px 16px;">
                  <div style="font-size:12px;letter-spacing:2px;text-transform:uppercase;color:#8A5A2B;font-family:Arial,Helvetica,sans-serif;">Your verification code</div>
                  <div style="margin-top:12px;font-size:40px;line-height:1;letter-spacing:10px;font-weight:700;color:#7A2E2E;font-family:Arial,Helvetica,sans-serif;">__CODE__</div>
                </div>
              </td>
            </tr>
            <tr>
              <td style="padding:10px 32px 0;text-align:center;">
                <p style="margin:0;font-size:14px;line-height:1.7;color:#7A675C;font-family:Arial,Helvetica,sans-serif;">
                  This code expires in <strong style="color:#5A2D1F;">10 minutes</strong>.
                </p>
                <p style="margin:10px 0 0;font-size:14px;line-height:1.7;color:#7A675C;font-family:Arial,Helvetica,sans-serif;">
                  If you did not request a password reset, you can safely ignore this email.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 32px 0;">
                <div style="border-top:1px solid #ECDDCB;"></div>
              </td>
            </tr>
            <tr>
              <td style="padding:20px 32px 30px;text-align:center;">
                <p style="margin:0;font-size:13px;line-height:1.7;color:#8A786D;font-family:Arial,Helvetica,sans-serif;">
                  With warm wishes,<br />
                  <strong style="color:#7A2E2E;">Team PelliJodi</strong>
                </p>
                <p style="margin:14px 0 0;font-size:12px;line-height:1.7;color:#A08F84;font-family:Arial,Helvetica,sans-serif;">
                  This is an automated message. Please do not share your code with anyone.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>'''.replace('__CODE__', code)
    return subject, text, html


def _send_email(to_address: str, subject: str, body: str, html: str | None = None) -> str:
    settings = get_settings()
    if settings.brevo_api_key:
        payload = {
            'sender': {'name': settings.email_from_name, 'email': settings.email_from},
            'to': [{'email': to_address}],
            'subject': subject,
            'textContent': body,
        }
        if html:
            payload['htmlContent'] = html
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
    if html:
        message.add_alternative(html, subtype='html')
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password or '')
        smtp.send_message(message)
    return 'sent'


async def _send_email_async(to_address: str, subject: str, body: str, html: str | None = None) -> str:
    settings = get_settings()
    if settings.brevo_api_key:
        from app.infrastructure.worker_compat import fetch_json

        payload = {
            'sender': {'name': settings.email_from_name, 'email': settings.email_from},
            'to': [{'email': to_address}],
            'subject': subject,
            'textContent': body,
        }
        if html:
            payload['htmlContent'] = html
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
        subject, text, html = password_reset_email(code)
        return await _send_email_async(identifier, subject, text, html=html)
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
        subject, text, html = password_reset_email(code)
        return _send_email(identifier, subject, text, html=html)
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
