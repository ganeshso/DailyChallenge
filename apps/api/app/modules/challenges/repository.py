"""Database queries for challenge management."""

from datetime import date
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.modules.challenges.models import Challenge
from app.modules.groups.models import GroupMembership, LearningGroup
from app.modules.students.models import Student


def challenge_statement(
    *,
    owner_id: UUID | None = None,
    learning_group_id: UUID | None = None,
    status_value: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Select[tuple[Challenge]]:
    """Build a stable list query with ownership applied in SQL."""
    statement = select(Challenge)
    if owner_id is not None:
        statement = statement.join(
            LearningGroup, LearningGroup.id == Challenge.learning_group_id
        ).where(LearningGroup.owner_user_profile_id == owner_id)
    if learning_group_id is not None:
        statement = statement.where(Challenge.learning_group_id == learning_group_id)
    if status_value is not None:
        statement = statement.where(Challenge.status == status_value)
    if date_from is not None:
        statement = statement.where(Challenge.challenge_date >= date_from)
    if date_to is not None:
        statement = statement.where(Challenge.challenge_date <= date_to)
    return statement.order_by(Challenge.challenge_date.desc(), Challenge.id)


def list_challenges(
    session: Session,
    *,
    owner_id: UUID | None,
    learning_group_id: UUID | None,
    status_value: str | None,
    date_from: date | None,
    date_to: date | None,
    limit: int,
    offset: int,
) -> list[Challenge]:
    """Return authorized matching challenges in deterministic order."""
    statement = (
        challenge_statement(
            owner_id=owner_id,
            learning_group_id=learning_group_id,
            status_value=status_value,
            date_from=date_from,
            date_to=date_to,
        )
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement).all())


def get_challenge(
    session: Session, challenge_id: UUID, *, for_update: bool = False
) -> Challenge | None:
    """Fetch one challenge and refresh mapped values when acquiring a lock."""
    statement = select(Challenge).where(Challenge.id == challenge_id)
    if for_update:
        statement = statement.execution_options(
            populate_existing=True
        ).with_for_update()
    return session.scalar(statement)


def get_group(
    session: Session, group_id: UUID, *, for_update: bool = False
) -> LearningGroup | None:
    """Read or lock the group that controls challenge ownership and eligibility."""
    statement = select(LearningGroup).where(LearningGroup.id == group_id)
    if for_update:
        statement = statement.execution_options(
            populate_existing=True
        ).with_for_update()
    return session.scalar(statement)


def lock_groups(session: Session, group_ids: set[UUID]) -> dict[UUID, LearningGroup]:
    """Lock groups by UUID to match membership workflows' student/group order."""
    if not group_ids:
        return {}
    statement = (
        select(LearningGroup)
        .where(LearningGroup.id.in_(group_ids))
        .order_by(LearningGroup.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    return {group.id: group for group in session.scalars(statement).all()}


def eligible_student_count(
    session: Session, *, group_id: UUID, academic_class_id: UUID
) -> int:
    """Count active members in the question's grade for a publication preflight."""
    statement = (
        select(func.count(Student.id))
        .select_from(GroupMembership)
        .join(Student, Student.id == GroupMembership.student_id)
        .where(
            GroupMembership.learning_group_id == group_id,
            GroupMembership.status == "active",
            Student.status == "active",
            Student.academic_class_id == academic_class_id,
        )
    )
    return int(session.scalar(statement) or 0)


def lock_eligible_students(
    session: Session, *, group_id: UUID, academic_class_id: UUID
) -> list[UUID]:
    """Lock eligible students in identity order before group/membership locks."""
    statement = (
        select(Student.id)
        .join(GroupMembership, GroupMembership.student_id == Student.id)
        .where(
            GroupMembership.learning_group_id == group_id,
            GroupMembership.status == "active",
            Student.status == "active",
            Student.academic_class_id == academic_class_id,
        )
        .order_by(Student.id)
        .with_for_update(of=Student)
    )
    return list(session.scalars(statement).all())
