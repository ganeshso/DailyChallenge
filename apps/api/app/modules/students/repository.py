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


def get_student(session: Session, student_id: UUID) -> Student | None:
    """Find one student by UUID."""
    return session.get(Student, student_id)


def get_class(session: Session, class_id: UUID) -> AcademicClass | None:
    """Find the class used for a student assignment."""
    return session.get(AcademicClass, class_id)


def get_profile(session: Session, profile_id: UUID) -> UserProfile | None:
    """Find the application profile selected for a student login link."""
    return session.get(UserProfile, profile_id)
