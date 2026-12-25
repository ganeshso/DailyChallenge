"""Administrator endpoints for verified student Telegram identities."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.messaging.identity_service import (
    IdentityLinkError,
    issue_telegram_link,
    revoke_telegram_identity,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(prefix="/admin/students")
_admin = require_roles(ApplicationRole.ADMIN)


class TelegramIdentityLinkResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deep_link: str
    expires_at: datetime


@router.post(
    "/{student_id}/telegram-identity-link",
    response_model=TelegramIdentityLinkResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_telegram_identity_link(
    student_id: UUID,
    response: Response,
    current: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
) -> TelegramIdentityLinkResponse:
    """Issue a one-use Telegram deep link to an authenticated administrator."""
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    try:
        issued = issue_telegram_link(
            session,
            get_settings(),
            student_id=student_id,
            admin_profile_id=current.profile.id,
        )
    except IdentityLinkError as error:
        raise _identity_http_error(error) from None
    except SQLAlchemyError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from None
    return TelegramIdentityLinkResponse(
        deep_link=issued.deep_link, expires_at=issued.expires_at
    )


@router.delete(
    "/{student_id}/external-identities/{identity_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_telegram_identity(
    student_id: UUID,
    identity_id: UUID,
    current: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
) -> Response:
    """Idempotently revoke a Telegram link and pending links for its student."""
    try:
        revoke_telegram_identity(
            session,
            get_settings(),
            student_id=student_id,
            identity_id=identity_id,
            admin_profile_id=current.profile.id,
        )
    except IdentityLinkError as error:
        raise _identity_http_error(error) from None
    except SQLAlchemyError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _identity_http_error(error: IdentityLinkError) -> HTTPException:
    if str(error) in {"student_not_found", "identity_not_found"}:
        return HTTPException(status_code=404, detail="Record not found.")
    if str(error) == "student_inactive":
        return HTTPException(status_code=409, detail="Student is not eligible.")
    if str(error) == "identity_already_linked":
        return HTTPException(status_code=409, detail="Student is already linked.")
    return HTTPException(
        status_code=503, detail="Telegram identity linking is not configured."
    )
