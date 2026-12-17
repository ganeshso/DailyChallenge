"""FastAPI application factory and ASGI entry point."""

from fastapi import FastAPI

from app.api.v1.router import router as api_v1_router
from app.core.config import Settings, get_settings

API_V1_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the API application with its versioned routes and metadata."""
    app_settings = settings or get_settings()
    application = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        description="Daily Challenge backend API.",
        debug=app_settings.debug,
    )
    application.include_router(api_v1_router, prefix=API_V1_PREFIX)
    return application


app = create_app()
