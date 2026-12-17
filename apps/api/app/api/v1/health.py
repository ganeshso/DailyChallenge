"""Health endpoint for basic API availability checks."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()


class HealthResponse(BaseModel):
    """Minimal response indicating that the API process is available."""

    status: Literal["ok"]


@router.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    """Return process health without checking external dependencies."""
    return HealthResponse(status="ok")
