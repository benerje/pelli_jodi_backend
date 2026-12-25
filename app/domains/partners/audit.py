"""Partner activity feed + security audit trail helpers."""

from fastapi import Request

from app.core.config import get_settings
from app.infrastructure.database.models import AuditLog, PartnerActivity


def client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get('X-Forwarded-For')
        if forwarded:
            candidate = forwarded.split(',')[-1].strip()
            if candidate:
                return candidate
    return request.client.host if request.client else None


def add_audit(
    db,
    *,
    partner_id,
    action: str,
    entity_type: str = 'partner',
    entity_id: str = '',
    ip_address: str | None = None,
    details: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            partner_id=partner_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id or ''),
            ip_address=ip_address,
            event_data=details or {},
        )
    )


def add_activity(
    db,
    *,
    partner_id,
    action: str,
    description: str = '',
    entity_type: str = 'profile',
    entity_id: str = '',
) -> None:
    db.add(
        PartnerActivity(
            partner_id=partner_id,
            action=action,
            description=description[:255],
            entity_type=entity_type,
            entity_id=str(entity_id or ''),
        )
    )
