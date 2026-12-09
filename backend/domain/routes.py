"""Mount the optical inspection, immutable archive and quota settlement routes."""
from fastapi import APIRouter
from domain import archive_routes, optical_routes, settlement_routes

router = APIRouter()
router.include_router(optical_routes.router)
router.include_router(archive_routes.router)
router.include_router(settlement_routes.router)
