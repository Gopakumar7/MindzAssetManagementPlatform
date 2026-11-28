from fastapi import APIRouter

from app.api.v1.routes import (
    alerts,
    asset_transfers,
    assets,
    auth,
    finance,
    goods_returns,
    health,
    maintenance,
    notifications,
    organization,
    procurement,
    reports,
    security_admin,
    verification,
)

router = APIRouter()
router.include_router(health.router)
router.include_router(auth.router)
router.include_router(security_admin.router)
router.include_router(organization.router)
router.include_router(assets.router)
router.include_router(asset_transfers.router)
router.include_router(procurement.router)
router.include_router(goods_returns.router)
router.include_router(maintenance.router)
router.include_router(reports.router)
router.include_router(verification.router)
router.include_router(finance.router)
router.include_router(alerts.router)
router.include_router(notifications.router)


