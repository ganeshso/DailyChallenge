"""Protected Telegram mapping endpoints under the existing group resource."""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.modules.telegram_groups import services
from app.modules.telegram_groups.schemas import (
    TelegramMappingRequest,
    TelegramMappingResponse,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(prefix="/groups/{group_id}/telegram-mapping")
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)
_admin = require_roles(ApplicationRole.ADMIN)


@router.get("", response_model=TelegramMappingResponse)
def get_mapping(
    group_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
):
    return services.get_mapping(session, current, group_id)


@router.put("", response_model=TelegramMappingResponse)
def save_mapping(
    group_id: UUID,
    data: TelegramMappingRequest,
    current: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
):
    return services.save_mapping(session, current, group_id, data.telegram_chat_id)


@router.delete("", response_model=TelegramMappingResponse)
def deactivate_mapping(
    group_id: UUID,
    current: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
):
    return services.deactivate_mapping(session, current, group_id)
