"""Admin-confirmed Telegram mapping workflows and safe destination checks."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.modules.groups import repository as group_repository
from app.modules.messaging.errors import MessagingProviderError
from app.modules.messaging.telegram_client import TelegramBotClient, TelegramTransport
from app.modules.telegram_groups import repository
from app.modules.telegram_groups.models import TelegramGroupMapping
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile


@dataclass(frozen=True)
class _Snapshot:
    group_updated: object
    mapping_id: UUID | None
    chat_id: int | None
    mapping_status: str | None
    mapping_updated: object | None


def get_mapping(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> TelegramGroupMapping:
    _authorized_group(session, current, group_id)
    try:
        mapping = repository.get_mapping(session, group_id)
    except SQLAlchemyError:
        raise HTTPException(503, "Database is unavailable.") from None
    if mapping is None:
        raise HTTPException(404, "Telegram mapping not found.")
    return mapping


def save_mapping(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    chat_id: int,
    *,
    transport: TelegramTransport | None = None,
) -> TelegramGroupMapping:
    if ApplicationRole.ADMIN not in current.roles:
        raise HTTPException(403, "Administrator role is required.")
    if type(chat_id) is not int or chat_id == 0 or not -(2**63) <= chat_id <= 2**63 - 1:
        raise HTTPException(422, "Telegram chat identifier is invalid.")
    try:
        group = _authorized_group(session, current, group_id)
        if group.status != "active":
            raise HTTPException(409, "An active learning group is required.")
        mapping = repository.get_mapping(session, group_id)
        snapshot = _snapshot(group, mapping)
    except HTTPException:
        raise
    except SQLAlchemyError:
        session.rollback()
        raise HTTPException(503, "Database is unavailable.") from None
    profile_id = current.profile.id
    session.rollback()  # External Telegram calls must run outside a DB transaction.
    _verify_destination(chat_id, transport)

    try:
        locked_group = group_repository.get_group(session, group_id, for_update=True)
        if locked_group is None or locked_group.status != "active":
            raise HTTPException(409, "An active learning group is required.")
        locked_mapping = repository.get_mapping(session, group_id, for_update=True)
        if _snapshot(locked_group, locked_mapping) != snapshot:
            raise HTTPException(409, "The group mapping changed during verification.")
        if repository.lock_outstanding_publications(session, group_id):
            raise HTTPException(
                409, "Unresolved publication work blocks mapping changes."
            )
        if locked_mapping is None:
            locked_mapping = TelegramGroupMapping(
                learning_group_id=group_id,
                telegram_chat_id=chat_id,
                registered_by_user_profile_id=profile_id,
            )
            session.add(locked_mapping)
        else:
            locked_mapping.telegram_chat_id = chat_id
            locked_mapping.registration_status = "active"
            locked_mapping.registered_by_user_profile_id = profile_id
        session.commit()
        session.refresh(locked_mapping)
        return locked_mapping
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            409, "Telegram chat is already mapped to a learning group."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise HTTPException(503, "Database is unavailable.") from None


def deactivate_mapping(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> TelegramGroupMapping:
    if ApplicationRole.ADMIN not in current.roles:
        raise HTTPException(403, "Administrator role is required.")
    try:
        group = group_repository.get_group(session, group_id, for_update=True)
        if group is None:
            raise HTTPException(404, "Group not found.")
        mapping = repository.get_mapping(session, group_id, for_update=True)
        if mapping is None:
            raise HTTPException(404, "Telegram mapping not found.")
        if repository.lock_outstanding_publications(session, group_id):
            raise HTTPException(
                409, "Unresolved publication work blocks mapping changes."
            )
        mapping.registration_status = "inactive"
        session.commit()
        session.refresh(mapping)
        return mapping
    except HTTPException:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise HTTPException(503, "Database is unavailable.") from None


def _authorized_group(session: Session, current: ActiveUserProfile, group_id: UUID):
    try:
        group = group_repository.get_group(session, group_id)
    except SQLAlchemyError:
        raise HTTPException(503, "Database is unavailable.") from None
    if group is None or (
        ApplicationRole.ADMIN not in current.roles
        and group.owner_user_profile_id != current.profile.id
    ):
        raise HTTPException(404, "Group not found.")
    return group


def _snapshot(group, mapping) -> _Snapshot:
    return _Snapshot(
        group.updated_at,
        mapping.id if mapping else None,
        mapping.telegram_chat_id if mapping else None,
        mapping.registration_status if mapping else None,
        mapping.updated_at if mapping else None,
    )


def _verify_destination(
    chat_id: int,
    transport: TelegramTransport | None,
    *,
    settings: Settings | None = None,
) -> None:
    try:
        client = TelegramBotClient(settings or get_settings(), transport)
        bot_id = client.verify_connectivity().bot_id
        chat = client.get_chat(chat_id)
        member = client.get_chat_member(chat_id, bot_id)
    except MessagingProviderError:
        raise HTTPException(
            422, "Telegram destination could not be verified."
        ) from None
    chat_type = chat.get("type")
    if (
        type(chat.get("id")) is not int
        or chat.get("id") != chat_id
        or not isinstance(chat_type, str)
        or chat_type not in {"group", "supergroup"}
    ):
        raise HTTPException(422, "Telegram destination is not an eligible group.")
    user = member.get("user")
    if (
        not isinstance(user, dict)
        or type(user.get("id")) is not int
        or user.get("id") != bot_id
        or user.get("is_bot") is not True
    ):
        raise HTTPException(422, "Telegram bot membership could not be verified.")
    status = member.get("status")
    if not isinstance(status, str):
        raise HTTPException(422, "Telegram bot membership could not be verified.")
    if status in {"creator", "administrator"}:
        return
    if (
        status == "member"
        and isinstance(chat.get("permissions"), dict)
        and chat["permissions"].get("can_send_polls") is True
    ):
        return
    if (
        status == "restricted"
        and member.get("is_member") is True
        and member.get("can_send_polls") is True
    ):
        return
    raise HTTPException(422, "Telegram bot cannot send polls to this group.")
