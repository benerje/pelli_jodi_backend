"""Seed the default subscription plans.

Downgrade only removes plans that are not referenced by payments or subscriptions, so rollback
can never fail with a foreign-key violation or delete purchased-plan history.
"""
from alembic import op

revision = '0002_seed_plans'
down_revision = '0001_initial'
branch_labels = None
depends_on = None

PLANS = (
    (
        'free',
        'PelliJodi Free',
        'Create your profile and discover matches.',
        0,
        3650,
        '["Profile discovery", "Limited interests", "Shortlists"]',
        0,
        0,
    ),
    (
        'gold',
        'PelliJodi Gold',
        'Connect with more matches and unlock contact details.',
        99900,
        30,
        '["Unlimited interests", "20 contact unlocks", "Priority support"]',
        20,
        1,
    ),
    (
        'platinum',
        'PelliJodi Platinum',
        'Premium visibility and unlimited contact unlocks.',
        249900,
        90,
        '["Unlimited interests", "Unlimited contact unlocks", "Featured profile"]',
        999999,
        2,
    ),
)


def upgrade() -> None:
    for code, name, description, price_paise, duration_days, features, contact_unlocks, sort_order in PLANS:
        op.execute(
            f"""
            INSERT INTO subscription_plans
                (id, code, name, description, price_paise, duration_days, features,
                 contact_unlocks, is_active, sort_order, created_at, updated_at)
            VALUES
                (gen_random_uuid(), '{code}', '{name}', '{description}', {price_paise}, {duration_days},
                 '{features}'::json, {contact_unlocks}, true, {sort_order}, now(), now())
            ON CONFLICT (code) DO NOTHING
            """
        )


def downgrade() -> None:
    codes = ', '.join(f"'{plan[0]}'" for plan in PLANS)
    op.execute(
        f"""
        DELETE FROM subscription_plans
        WHERE code IN ({codes})
          AND id NOT IN (SELECT plan_id FROM payments)
          AND id NOT IN (SELECT plan_id FROM subscriptions)
        """
    )
