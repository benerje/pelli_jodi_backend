"""Copy legacy Django rows into the FastAPI schema, preserving UUIDs and all legacy tables.

Run after `alembic upgrade head`. This script is additive/idempotent: ON CONFLICT DO NOTHING is used
for every table, and it never drops or truncates a legacy table.
"""
import re

from sqlalchemy import create_engine, text

from app.core.config import get_settings

_IDENTIFIER = re.compile(r'^[a-z_][a-z0-9_]*$')


def _checked(name: str) -> str:
    if not _IDENTIFIER.fullmatch(name):
        raise ValueError(f'Unsafe SQL identifier in migration map: {name!r}')
    return name

MAPPINGS = {
    'users': ('accounts_user', 'id,mobile_number,is_active,is_staff,last_seen_at,created_at,updated_at'),
    'devices': ('accounts_device', 'id,user_id,installation_id,platform,name,push_token,last_seen_at,created_at,updated_at'),
    'user_sessions': ('accounts_usersession', 'id,user_id,device_id,user_agent,ip_address,last_seen_at,expires_at,revoked_at,is_active,created_at,updated_at'),
    'profiles': ('profiles_profile', 'id,user_id,full_name,profile_for,gender,date_of_birth,height_cm,marital_status,mother_tongue,about,status,visibility,photos_private,show_income,completion_percentage,is_deleted,deleted_at,created_at,updated_at'),
    'profile_locations': ('profiles_profilelocation', 'id,profile_id,country,state,city,created_at,updated_at'),
    'profile_religions': ('profiles_profilereligion', 'id,profile_id,religion,community,sub_community,gothram,star,manglik_status,created_at,updated_at'),
    'education_details': ('profiles_profileeducation', 'id,profile_id,highest_education,field_of_study,institution,created_at,updated_at'),
    'career_details': ('profiles_profileoccupation', 'id,profile_id,occupation,employer,employment_type,annual_income_min,annual_income_max,currency,created_at,updated_at'),
    'family_details': ('profiles_profilefamily', 'id,profile_id,family_type,family_status,father_occupation,mother_occupation,brothers,sisters,created_at,updated_at'),
    'partner_preferences': ('profiles_profilepreferences', 'id,profile_id,min_age,max_age,min_height_cm,max_height_cm,religions,communities,mother_tongues,educations,occupations,marital_statuses,states,cities,created_at,updated_at'),
    'profile_photos': ('profiles_profilephoto', 'id,profile_id,object_key,thumbnail_key,medium_key,mime_type,size_bytes,width,height,sort_order,is_private,is_primary,moderation_status,created_at,updated_at'),
    'interests': ('interests_interest', 'id,sender_id,receiver_id,message,status,responded_at,created_at,updated_at'),
    'favorites': ('favorites_shortlist', 'id,user_id,profile_id,created_at,updated_at'),
    'blocks': ('matchmaking_blockeduser', 'id,blocker_id,blocked_id,reason,created_at,updated_at'),
    'profile_views': ('matchmaking_profileview', 'id,viewer_id,profile_id,view_count,first_viewed_at,last_viewed_at'),
    'match_recommendations': ('matchmaking_matchrecommendation', 'id,user_id,profile_id,score,reasons,computed_at'),
    'conversations': ('messaging_conversation', 'id,user_one_id,user_two_id,is_active,last_message_at,created_at,updated_at'),
    'messages': ('messaging_message', 'id,conversation_id,sender_id,body,kind,is_read,read_at,created_at,updated_at'),
    'message_attachments': ('messaging_messageattachment', 'id,message_id,object_key,mime_type,size_bytes,created_at,updated_at'),
    'notifications': ('notifications_notification', 'id,user_id,category,title,body,data,is_read,read_at,created_at,updated_at'),
    'subscription_plans': ('subscriptions_subscriptionplan', 'id,code,name,description,price_paise,duration_days,features,contact_unlocks,is_active,sort_order,created_at,updated_at'),
    'subscriptions': ('subscriptions_subscription', 'id,user_id,plan_id,status,started_at,expires_at,created_at,updated_at'),
    'payments': ('payments_payment', 'id,user_id,plan_id,amount_paise,currency,provider,provider_payment_id,idempotency_key,status,provider_response,created_at,updated_at'),
    'reports': ('moderation_report', 'id,reporter_id,reported_profile_id,reason,details,status,created_at,updated_at'),
    'moderation_actions': ('moderation_moderationaction', 'id,moderator_id,profile_id,action,reason,created_at,updated_at'),
}


EXTRA_COLUMNS = {
    'users': [('role', "'member'"), ('password_hash', "''")],
    'profiles': [('verification_status', "'unverified'")],
    'subscriptions': [('auto_renew', 'false')],
    'messages': [('delivery_status', "'sent'")],
    'notifications': [('delivery_status', "'queued'")],
}


def main() -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url.replace('+asyncpg', '+psycopg'))
    with engine.begin() as connection:
        for new_table, (old_table, columns) in MAPPINGS.items():
            extras = EXTRA_COLUMNS.get(new_table, [])
            insert_columns = columns + ''.join(f', {name}' for name, _ in extras)
            select_columns = columns + ''.join(f', {expression}' for _, expression in extras)
            exists = connection.scalar(
                text("SELECT count(*) FROM information_schema.tables WHERE table_name = :name"),
                {'name': old_table},
            )
            if not exists:
                print(f'SKIP {old_table} (not present)')
                continue
            new_table_sql = _checked(new_table)
            old_table_sql = _checked(old_table)
            result = connection.execute(
                text(
                    f'INSERT INTO {new_table_sql} ({insert_columns}) SELECT {select_columns} FROM {old_table_sql} ON CONFLICT (id) DO NOTHING'  # noqa: S608
                )
            )
            new_count = connection.scalar(text(f'SELECT count(*) FROM {new_table_sql}'))  # noqa: S608
            old_count = connection.scalar(text(f'SELECT count(*) FROM {old_table_sql}'))  # noqa: S608
            print(f'{old_table} -> {new_table}: inserted={result.rowcount}, total={new_count}, legacy={old_count}')

        connection.execute(
            text(
                """
                INSERT INTO login_history (id, user_id, identifier, ip_address, user_agent, success, failure_reason, created_at)
                SELECT id, user_id, mobile_number, host(ip_address), user_agent, success, failure_reason, created_at
                FROM accounts_loginhistory
                ON CONFLICT (id) DO NOTHING
                """
            )
        )

        connection.execute(
            text(
                """
                INSERT INTO interest_responses (id, interest_id, actor_id, action, note, created_at)
                SELECT gen_random_uuid(), i.id,
                       CASE WHEN i.status IN ('accepted', 'declined') THEN i.receiver_id ELSE i.sender_id END,
                       CASE WHEN i.status IN ('accepted', 'declined') THEN i.status ELSE 'sent' END,
                       i.message,
                       COALESCE(i.responded_at, i.created_at)
                FROM interests_interest i
                WHERE NOT EXISTS (SELECT 1 FROM interest_responses r WHERE r.interest_id = i.id)
                """
            )
        )
        print('Data copy complete. Legacy tables remain untouched for backup/verification.')


if __name__ == '__main__':
    main()
