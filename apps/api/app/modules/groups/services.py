"""Group and membership use cases with resource authorization and safe writes."""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.groups import repository
from app.modules.groups.models import GroupMembership, LearningGroup
from app.modules.groups.schemas import (
    GroupMemberResponse,
    GroupMembershipResponse,
    LearningGroupCreate,
    LearningGroupUpdate,
    member_response,
    membership_response,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile


def list_groups(session: Session, current: ActiveUserProfile) -> list[LearningGroup]:
    """List all groups for Admins or only owned groups for Teachers."""
    try:
        owner_id = (
            None if ApplicationRole.ADMIN in current.roles else current.profile.id
        )
        return repository.list_groups(session, owner_id=owner_id)
    except SQLAlchemyError:
        raise _unavailable() from None


def get_group(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> LearningGroup:
    """Return a group only to its owner or an Admin."""
    return _load_group(session, current, group_id)


def create_group(
    session: Session, current: ActiveUserProfile, data: LearningGroupCreate
) -> LearningGroup:
    """Create a group owned by the verified application profile."""
    if data.academic_class_id is not None:
        _require_class(
            session,
            data.academic_class_id,
            must_be_active=data.status == "active",
        )
    group = LearningGroup(
        name=data.name,
        owner_user_profile_id=current.profile.id,
        academic_class_id=data.academic_class_id,
        status=data.status,
    )
    try:
        session.add(group)
        session.commit()
        session.refresh(group)
        return group
    except IntegrityError as error:
        session.rollback()
        if _constraint_name(error) == "fk_learning_groups_academic_class":
            raise _invalid("The selected academic class does not exist.") from None
        if _constraint_name(error) == "fk_learning_groups_owner_profile":
            raise _invalid("The active owner profile is unavailable.") from None
        raise HTTPException(
            409, "Group data conflicts with existing records."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def update_group(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    data: LearningGroupUpdate,
) -> LearningGroup:
    """Update allowlisted group fields while preserving active member eligibility."""
    group = _load_group(session, current, group_id, for_update=True)
    changes = data.model_dump(exclude_unset=True)
    resulting_class_id = changes.get("academic_class_id", group.academic_class_id)
    resulting_status = changes.get("status", group.status)

    if resulting_class_id is not None:
        _require_class(
            session, resulting_class_id, must_be_active=resulting_status == "active"
        )
    try:
        active_members = repository.active_memberships_for_group(session, group_id)
    except SQLAlchemyError:
        raise _unavailable() from None
    if resulting_status == "inactive" and active_members:
        raise HTTPException(
            status_code=409,
            detail="A group with active members cannot be deactivated.",
        )
    if "academic_class_id" in changes:
        for _, student in active_members:
            if (
                resulting_class_id is not None
                and student.academic_class_id != resulting_class_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "The class change would make an active membership incompatible."
                    ),
                )

    for key, value in changes.items():
        setattr(group, key, value)
    try:
        session.commit()
        session.refresh(group)
        return group
    except IntegrityError as error:
        session.rollback()
        if _constraint_name(error) == "fk_learning_groups_academic_class":
            raise _invalid("The selected academic class does not exist.") from None
        raise HTTPException(
            409, "Group data conflicts with existing records."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def list_members(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> list[GroupMemberResponse]:
    """Return the authorized group's active roster with minimal student fields."""
    _load_group(session, current, group_id)
    try:
        return [
            member_response(membership, student)
            for membership, student in repository.list_members(session, group_id)
        ]
    except SQLAlchemyError:
        raise _unavailable() from None


def add_member(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    student_id: UUID,
) -> GroupMembershipResponse:
    """Add an eligible student; parent row locks serialize lifecycle checks."""
    _load_group(session, current, group_id)
    try:
        # Student first matches student lifecycle updates; group next serializes
        # membership changes with group deactivation and class-context changes.
        student = repository.get_student(session, student_id, for_update=True)
        if student is None:
            raise HTTPException(status_code=404, detail="Student not found.")
        group = _load_group(session, current, group_id, for_update=True)
        if group.status != "active":
            raise HTTPException(
                status_code=409, detail="Inactive groups cannot accept members."
            )
        if student.status != "active":
            raise HTTPException(
                status_code=422, detail="Only active students can join a group."
            )
        if group.academic_class_id is not None:
            academic_class = repository.get_class(
                session, group.academic_class_id, for_update=True
            )
            if academic_class is None or academic_class.status != "active":
                raise HTTPException(
                    status_code=409,
                    detail="The group's academic class is not active.",
                )
            if student.academic_class_id != group.academic_class_id:
                raise HTTPException(
                    status_code=422,
                    detail="The student is not assigned to the group's academic class.",
                )
        if repository.active_membership(session, group_id, student_id) is not None:
            raise HTTPException(
                status_code=409, detail="The student is already a group member."
            )
        membership = GroupMembership(
            learning_group_id=group_id,
            student_id=student_id,
            status="active",
        )
        session.add(membership)
        session.commit()
        session.refresh(membership)
        return membership_response(membership, student)
    except HTTPException:
        raise
    except IntegrityError as error:
        session.rollback()
        if _constraint_name(error) == "uq_group_memberships_active_group_student":
            raise HTTPException(409, "The student is already a group member.") from None
        if _constraint_name(error) in {
            "fk_group_memberships_learning_group",
            "fk_group_memberships_student",
        }:
            raise _invalid("The selected group or student does not exist.") from None
        raise HTTPException(
            409, "Membership data conflicts with existing records."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def remove_member(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    student_id: UUID,
) -> GroupMembershipResponse:
    """Deactivate the current membership and preserve its historical row."""
    _load_group(session, current, group_id)
    try:
        student = repository.get_student(session, student_id, for_update=True)
        if student is None:
            raise HTTPException(status_code=404, detail="Student not found.")
        _load_group(session, current, group_id, for_update=True)
        membership = repository.active_membership(
            session, group_id, student_id, for_update=True
        )
        if membership is None:
            raise HTTPException(
                status_code=404, detail="Active group membership not found."
            )
        membership.status = "inactive"
        membership.deactivated_at = func.clock_timestamp()
        session.commit()
        session.refresh(membership)
        return membership_response(membership, student)
    except HTTPException:
        raise
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def _load_group(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    *,
    for_update: bool = False,
) -> LearningGroup:
    try:
        group = repository.get_group(session, group_id, for_update=for_update)
    except SQLAlchemyError:
        raise _unavailable() from None
    if group is None or (
        ApplicationRole.ADMIN not in current.roles
        and group.owner_user_profile_id != current.profile.id
    ):
        raise HTTPException(status_code=404, detail="Group not found.")
    return group


def _require_class(session: Session, class_id: UUID, *, must_be_active: bool) -> None:
    try:
        academic_class = repository.get_class(session, class_id, for_update=True)
    except SQLAlchemyError:
        raise _unavailable() from None
    if academic_class is None:
        raise _invalid("The selected academic class does not exist.")
    if must_be_active and academic_class.status != "active":
        raise _invalid("An active academic class is required.")


def _constraint_name(error: IntegrityError) -> str | None:
    diagnostic = getattr(error.orig, "diag", None)
    return getattr(diagnostic, "constraint_name", None)


def _invalid(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail
    )


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
