from fastapi import APIRouter

from app.api.v1 import (
    account,
    admin,
    admin_ai,
    admin_ai_usage,
    admin_billing,
    admin_business,
    admin_dev_mode,
    admin_iot,
    admin_knowledge,
    admin_plans,
    admin_shop,
    admin_stats,
    admin_strains,
    admin_users,
    ai,
    auth,
    billing,
    bob,
    bobby,
    bobby_changes,
    credits,
    diary,
    environment_readings,
    feature_flags,
    grows,
    iot,
    landing,
    notifications,
    plans,
    plants,
    sensors,
    shop,
    strains,
    support,
    uploads,
    usage,
    users,
    weather,
)

api_router = APIRouter()

api_router.include_router(admin.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_ai.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_ai_usage.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_users.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_plans.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_knowledge.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_strains.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_stats.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_iot.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_dev_mode.router, prefix="/admin", tags=["admin"])
api_router.include_router(feature_flags.admin_router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_business.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_billing.router, prefix="/admin", tags=["admin"])
api_router.include_router(admin_shop.router, prefix="/admin", tags=["admin"])
api_router.include_router(landing.admin_router, prefix="/admin", tags=["admin"])
api_router.include_router(landing.public_router, tags=["landing"])
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(grows.router, prefix="/grows", tags=["grows"])
api_router.include_router(environment_readings.router, prefix="/grows", tags=["grows"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(notifications.router, prefix="/users", tags=["users"])
api_router.include_router(bobby.router, prefix="/bob", tags=["bob"])
api_router.include_router(credits.router, prefix="/credits", tags=["credits"])
api_router.include_router(shop.router, prefix="/shop", tags=["shop"])
api_router.include_router(usage.router, prefix="/usage", tags=["usage"])
api_router.include_router(billing.router, prefix="/billing", tags=["billing"])
api_router.include_router(account.router, prefix="/account", tags=["account"])
api_router.include_router(support.router, prefix="/support", tags=["support"])
api_router.include_router(bob.router, prefix="/plants", tags=["plants"])
api_router.include_router(plants.router, prefix="/plants", tags=["plants"])
api_router.include_router(bobby_changes.router, tags=["bob"])
api_router.include_router(plans.router, prefix="/plans", tags=["plans"])
api_router.include_router(strains.router, prefix="/strains", tags=["strains"])
api_router.include_router(sensors.router, prefix="/sensors", tags=["sensors"])
api_router.include_router(iot.router, prefix="/iot", tags=["iot"])
api_router.include_router(ai.router, prefix="/ai", tags=["ai"])
api_router.include_router(diary.router, prefix="/diary", tags=["diary"])
api_router.include_router(uploads.router, prefix="/uploads", tags=["uploads"])
api_router.include_router(feature_flags.public_router, tags=["feature-flags"])
api_router.include_router(weather.router, tags=["weather"])
