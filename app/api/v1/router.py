from fastapi import APIRouter

from app.domains.ai.router import router as ai_router
from app.domains.analytics.router import router as analytics_router
from app.domains.authentication.router import router as auth_router
from app.domains.favorites.router import router as favorites_router
from app.domains.interests.router import router as interests_router
from app.domains.matching.router import router as matching_router
from app.domains.media.router import router as media_router
from app.domains.messaging.router import router as messaging_router
from app.domains.moderation.router import router as moderation_router
from app.domains.notifications.router import router as notifications_router
from app.domains.partners.router import auth_router as partner_auth_router
from app.domains.partners.router import business_router as businesses_router
from app.domains.partners.router import portal_router as partner_portal_router
from app.domains.payments.router import router as payments_router
from app.domains.profiles.router import router as profiles_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(partner_auth_router)
api_router.include_router(partner_portal_router)
api_router.include_router(businesses_router)
api_router.include_router(profiles_router)
api_router.include_router(matching_router)
api_router.include_router(interests_router)
api_router.include_router(favorites_router)
api_router.include_router(messaging_router)
api_router.include_router(notifications_router)
api_router.include_router(payments_router)
api_router.include_router(media_router)
api_router.include_router(moderation_router)
api_router.include_router(analytics_router)
api_router.include_router(ai_router)
