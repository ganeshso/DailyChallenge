"""Database queries for learning groups and membership periods."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.classes.models import AcademicClass
from app.modules.groups.models import GroupMembership, LearningGroup
from app.modules.students.models import Student


def list_groups(
    session: Session, *, owner_id: UUID | None = None
) -> list[LearningGroup]:
    """List groups visible to the caller in stable name order."""
    statement = select(LearningGroup).order_by(LearningGroup.name, LearningGroup.id)
    if owner_id is not None:
        statement = statement.where(LearningGroup.owner_user_profile_id == owner_id)
    return list(session.scalars(statement).all())


def get_group(
    session: Session, group_id: UUID, *, for_update: bool = False
) -> LearningGroup | None:
    """Fetch one group and optionally lock it for a lifecycle transaction."""
    statement = select(LearningGroup).where(LearningGroup.id == group_id)
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    return session.scalar(statement)


def get_class(
    session: Session, class_id: UUID, *, for_update: bool = False
) -> AcademicClass | None:
    """Fetch or lock a class whose status controls group eligibility."""
    statement = select(AcademicClass).where(AcademicClass.id == class_id)
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    return session.scalar(statement)


def get_student(
    session: Session, student_id: UUID, *, for_update: bool = False
) -> Student | None:
    """Fetch or lock a student before membership changes."""
    statement = select(Student).where(Student.id == student_id)
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    return session.scalar(statement)


def list_members(
    session: Session, group_id: UUID
) -> list[tuple[GroupMembership, Student]]:
    """Return active members with only the student row needed for responses."""
    statement = (
        select(GroupMembership, Student)
        .join(Student, Student.id == GroupMembership.student_id)
        .where(
            GroupMembership.learning_group_id == group_id,
            GroupMembership.status == "active",
        )
        .order_by(Student.display_name, Student.id)
    )
    return list(session.execute(statement).all())


def active_membership(
    session: Session, group_id: UUID, student_id: UUID, *, for_update: bool = False
) -> GroupMembership | None:
    """Find the current membership period, optionally locking it for leave."""
    statement = select(GroupMembership).where(
        GroupMembership.learning_group_id == group_id,
        GroupMembership.student_id == student_id,
        GroupMembership.status == "active",
    )
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    return session.scalar(statement)


def active_memberships_for_group(
    session: Session, group_id: UUID
) -> list[tuple[GroupMembership, Student]]:
    """Return active membership rows and student class/status for validation."""
    statement = (
        select(GroupMembership, Student)
        .join(Student, Student.id == GroupMembership.student_id)
        .where(
            GroupMembership.learning_group_id == group_id,
            GroupMembership.status == "active",
        )
    )
    return list(session.execute(statement).all())
