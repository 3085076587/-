from fastapi import APIRouter

from app.api import advertiser, auth, login_log, oauth, overview, plan, plugin, query, reminder, team, token

api_router = APIRouter(prefix="/api")
api_router.include_router(auth.router)
api_router.include_router(login_log.router)
api_router.include_router(oauth.router)
api_router.include_router(advertiser.router)
api_router.include_router(overview.router)
api_router.include_router(plan.router)
api_router.include_router(plugin.router)
api_router.include_router(reminder.router)
api_router.include_router(team.router)
api_router.include_router(token.router)
api_router.include_router(query.router)
