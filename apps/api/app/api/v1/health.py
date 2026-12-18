"""Health endpoint for basic API availability checks."""

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.core.database import (
    DatabaseConfigurationError,
    check_database_connectivity,
    get_database_engine,
)

router = APIRouter()


class HealthResponse(BaseModel):
    """Minimal response indicating that the API process is available."""

    status: Literal["ok"]


@router.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    """Return process health without checking external dependencies."""
    return HealthResponse(status="ok")


class DatabaseHealthResponse(BaseModel):
    """Sanitized status of the configured database connection."""

    status: Literal["ok", "unavailable"]


@router.get("/health/database", response_model=DatabaseHealthResponse)
def get_database_health(response: Response) -> DatabaseHealthResponse:
    """Check PostgreSQL availability without returning connection details."""
    try:
        is_available = check_database_connectivity(get_database_engine())
    except DatabaseConfigurationError:
        is_available = False

    if not is_available:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return DatabaseHealthResponse(status="unavailable")
    return DatabaseHealthResponse(status="ok")
