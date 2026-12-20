"""Database queries for the academic class catalog."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.classes.models import AcademicClass
from app.modules.students.models import Student


def list_classes(session: Session) -> list[AcademicClass]:
    """Return the shared grade catalog in grade order."""
    return list(
        session.scalars(select(AcademicClass).order_by(AcademicClass.grade_level)).all()
    )


def get_class(session: Session, class_id: UUID) -> AcademicClass | None:
    """Find a class by its application UUID."""
    return session.get(AcademicClass, class_id)


def count_active_students(session: Session, class_id: UUID) -> int:
    """Count active students currently assigned to a class."""
    statement = (
        select(func.count())
        .select_from(Student)
        .where(
            Student.academic_class_id == class_id,
            Student.status == "active",
        )
    )
    return session.scalar(statement) or 0
