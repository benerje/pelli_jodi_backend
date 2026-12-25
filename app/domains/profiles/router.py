from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.exceptions import DomainError
from app.domains.matching.service import ProfileViewService, photo_urls, serialize_profiles
from app.infrastructure.database.models import User
from app.infrastructure.database.session import get_db
from app.shared.responses import ok

from .schemas import ProfileWrite
from .serializers import own_payload
from .service import (
    ProfileService,
    can_view_private_photos,
    get_own_profile,
    get_visible_profile,
    visible_photos,
)
from .verification_service import VerificationService

router = APIRouter(prefix='/profiles', tags=['profiles'])


@router.post('/', status_code=201)
async def create_profile(payload: ProfileWrite, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await ProfileService.create(db, user.id, payload.model_dump(exclude_unset=True, exclude_none=True))
    return ok(own_payload(profile))


@router.get('/me/')
async def my_profile(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    if not profile:
        raise DomainError('profile_not_found', 'Profile has not been created yet.', 400)
    return ok(own_payload(profile))


@router.patch('/me/')
async def update_profile(payload: ProfileWrite, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    if not profile:
        raise DomainError('profile_not_found', 'Create your profile before editing it.', 400)
    profile = await ProfileService.update(db, profile, payload.model_dump(exclude_unset=True, exclude_none=True))
    return ok(own_payload(profile))


@router.get('/me/onboarding-status/')
async def onboarding_status(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_own_profile(db, user.id)
    if not profile:
        return ok(
            {
                'status': 'not_started',
                'completion_percentage': 0,
                'missing_sections': ['basic_details'],
                'next_step': 'basic_details',
                'can_resume': False,
            }
        )
    return ok(ProfileService.onboarding_status(profile))


@router.get('/me/verification/')
async def verification_status(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return ok(await VerificationService.status(db, user.id))


@router.post('/me/verification/', status_code=201)
async def submit_verification(
    document_type: str = Form(...),
    document: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return ok(await VerificationService.submit(db, user.id, document, document_type))


@router.get('/{profile_id}/')
async def public_profile(profile_id: UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    profile = await get_visible_profile(db, user.id, profile_id)
    serialized = (await serialize_profiles(db, user.id, [profile]))[0]
    allowed_private = await can_view_private_photos(db, user.id, profile)
    serialized.update(
        {
            'about': profile.about,
            'photos': [photo_urls(photo) for photo in visible_photos(user.id, profile, allowed_private)],
            'education_detail': (
                {
                    'highest_education': profile.education.highest_education,
                    'field_of_study': profile.education.field_of_study,
                    'institution': profile.education.institution,
                }
                if profile.education
                else None
            ),
            'occupation_detail': (
                {'occupation': profile.career.occupation, 'employment_type': profile.career.employment_type}
                if profile.career
                else None
            ),
            'family_detail': (
                {
                    'family_type': profile.family.family_type,
                    'family_status': profile.family.family_status,
                    'brothers': profile.family.brothers,
                    'sisters': profile.family.sisters,
                }
                if profile.family
                else None
            ),
            'lifestyle_detail': (
                {
                    'diet': profile.lifestyle.diet,
                    'smoking': profile.lifestyle.smoking,
                    'drinking': profile.lifestyle.drinking,
                    'exercise': profile.lifestyle.exercise,
                }
                if profile.lifestyle
                else None
            ),
            'income_range': (
                {
                    'min': profile.career.annual_income_min,
                    'max': profile.career.annual_income_max,
                    'currency': profile.career.currency,
                }
                if profile.show_income and profile.career
                else None
            ),
        }
    )
    if profile.owner_type == 'partner':
        contact_visible = not profile.hide_contact and not profile.is_locked
        serialized['contact_hidden'] = not contact_visible
        serialized['contact'] = (
            {
                'contact_number': profile.contact_number,
                'whatsapp_number': profile.whatsapp_number or profile.contact_number,
            }
            if contact_visible and (profile.contact_number or profile.whatsapp_number)
            else None
        )
        serialized['profile_for'] = profile.profile_for
        serialized['horoscope_notes'] = profile.horoscope_notes
        serialized['family_location'] = profile.family_location
        serialized['religion_detail'] = (
            {
                'religion': profile.religion.religion,
                'community': profile.religion.community,
                'sub_community': profile.religion.sub_community,
                'gothram': profile.religion.gothram,
                'raasi': profile.religion.raasi,
                'star': profile.religion.star,
                'manglik_status': profile.religion.manglik_status,
            }
            if profile.religion
            else None
        )
        serialized['family'] = (
            {
                'family_type': profile.family.family_type,
                'family_status': profile.family.family_status,
                'brothers': profile.family.brothers,
                'sisters': profile.family.sisters,
            }
            if profile.family
            else None
        )
    if profile.user_id != user.id:
        await ProfileViewService.record(db, user.id, profile)
    return ok(serialized)
