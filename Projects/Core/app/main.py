from fastapi import FastAPI
from datetime import datetime
from app.core.registry import get_modules
from app.core.config import settings
from app.modules.loader import get_loaded_modules
from app.modules.tradingbot.router import router as tradingbot_router
from app.modules.ai.router import router as ai_router
from app.modules.ai.phone import router as phone_router
from app.core.auth.router import router as auth_router
from app.core.approvals.router import router as approvals_router
from app.core.hub.router import router as hub_router



app = FastAPI(
    title=settings.app_name,
    version=settings.version
)

app.include_router(tradingbot_router)
app.include_router(ai_router)
app.include_router(phone_router)
app.include_router(auth_router)
app.include_router(approvals_router)
app.include_router(hub_router)




@app.get("/")
def home():
    return {
        "system": settings.app_name,
        "module": "Core",
        "environment": settings.environment,
        "status": "online",
        "time": datetime.now().isoformat()
    }

@app.get("/modules")
def module_list():
    return get_modules()


@app.get("/loaded-modules")
def loaded_modules():
    return get_loaded_modules()
