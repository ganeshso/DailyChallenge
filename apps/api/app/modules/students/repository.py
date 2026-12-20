"""Database queries for the shared student roster."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.classes.models import AcademicClass
from app.modules.students.models import Student
from app.modules.users.models import UserProfile


def list_students(
    session: Session,
    *,
    class_id: UUID | None = None,
    status: str | None = None,
) -> list[Student]:
    """Return roster rows, optionally filtered by class and lifecycle status."""
    statement = select(Student).order_by(Student.display_name, Student.id)
    if class_id is not None:
        statement = statement.where(Student.academic_class_id == class_id)
    if status is not None:
        statement = statement.where(Student.status == status)
    return list(session.scalars(statement).all())


def get_student(
    session: Session, student_id: UUID, *, for_update: bool = False
) -> Student | None:
    """Find one student, optionally locking it for a lifecycle update."""
    statement = select(Student).where(Student.id == student_id)
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def lock_classes(session: Session, class_ids: set[UUID]) -> dict[UUID, AcademicClass]:
    """Lock referenced classes in stable UUID order for lifecycle writes."""
    if not class_ids:
        return {}
    statement = (
        select(AcademicClass)
        .where(AcademicClass.id.in_(class_ids))
        .order_by(AcademicClass.id)
        .with_for_update()
    )
    return {item.id: item for item in session.scalars(statement).all()}


def get_profile(session: Session, profile_id: UUID) -> UserProfile | None:
    """Find the application profile selected for a student login link."""
    return session.get(UserProfile, profile_id)
