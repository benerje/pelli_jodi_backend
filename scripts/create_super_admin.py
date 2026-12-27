"""Promote an existing user to super_admin, or create one.

Usage:
  python scripts/create_super_admin.py --email admin@pellijodi.com --password 'StrongPass123'
  python scripts/create_super_admin.py --email admin@pellijodi.com --promote-only
"""

from __future__ import annotations

import argparse
import asyncio
from uuid import uuid4

from sqlalchemy import select

from app.core.security import hash_secret
from app.infrastructure.database.models import User
from app.infrastructure.database.session import AsyncSessionLocal


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--email', required=True)
    parser.add_argument('--password')
    parser.add_argument('--promote-only', action='store_true')
    args = parser.parse_args()

    email = args.email.strip().lower()
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            if args.promote_only:
                raise SystemExit(f'User not found: {email}')
            if not args.password:
                raise SystemExit('--password is required when creating a new super admin')
            user = User(
                id=uuid4(),
                email=email,
                password_hash=hash_secret(args.password),
                role='super_admin',
                is_staff=True,
                is_active=True,
            )
            db.add(user)
            await db.commit()
            print(f'Created super admin: {email}')
            return

        user.role = 'super_admin'
        user.is_staff = True
        user.is_active = True
        if args.password:
            user.password_hash = hash_secret(args.password)
        await db.commit()
        print(f'Promoted to super admin: {email}')


if __name__ == '__main__':
    asyncio.run(main())
