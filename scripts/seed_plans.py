"""Idempotently create or update the default subscription plans.

Usage: python -m scripts.seed_plans
"""
import json

from sqlalchemy import text

from app.infrastructure.database.session import SyncSessionLocal

PLANS = [
    {
        'code': 'free',
        'name': 'PelliJodi Free',
        'description': 'Create your profile and discover matches.',
        'price_paise': 0,
        'duration_days': 3650,
        'features': ['Profile discovery', 'Limited interests', 'Shortlists'],
        'contact_unlocks': 0,
        'sort_order': 0,
    },
    {
        'code': 'gold',
        'name': 'PelliJodi Gold',
        'description': 'Connect with more matches and unlock contact details.',
        'price_paise': 99900,
        'duration_days': 30,
        'features': ['Unlimited interests', '20 contact unlocks', 'Priority support'],
        'contact_unlocks': 20,
        'sort_order': 1,
    },
    {
        'code': 'platinum',
        'name': 'PelliJodi Platinum',
        'description': 'Premium visibility and unlimited contact unlocks.',
        'price_paise': 249900,
        'duration_days': 90,
        'features': ['Unlimited interests', 'Unlimited contact unlocks', 'Featured profile'],
        'contact_unlocks': 999999,
        'sort_order': 2,
    },
]


def seed() -> None:
    statement = text(
        """
        INSERT INTO subscription_plans
            (id, code, name, description, price_paise, duration_days, features,
             contact_unlocks, is_active, sort_order, created_at, updated_at)
        VALUES
            (gen_random_uuid(), :code, :name, :description, :price_paise, :duration_days,
             CAST(:features AS json), :contact_unlocks, true, :sort_order, now(), now())
        ON CONFLICT (code) DO UPDATE SET
            name = EXCLUDED.name,
            description = EXCLUDED.description,
            price_paise = EXCLUDED.price_paise,
            duration_days = EXCLUDED.duration_days,
            features = EXCLUDED.features,
            contact_unlocks = EXCLUDED.contact_unlocks,
            sort_order = EXCLUDED.sort_order,
            updated_at = now()
        """
    )
    with SyncSessionLocal() as db:
        for plan in PLANS:
            payload = {**plan, 'features': json.dumps(plan['features'])}
            db.execute(statement, payload)
        db.commit()


if __name__ == '__main__':
    seed()
    print('Seeded subscription plans.')
