"""Database queries for the academic class catalog."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.classes.models import AcademicClass
from app.modules.groups.models import LearningGroup
from app.modules.students.models import Student


def list_classes(session: Session) -> list[AcademicClass]:
    """Return the shared grade catalog in grade order."""
    return list(
        session.scalars(select(AcademicClass).order_by(AcademicClass.grade_level)).all()
    )


def get_class(
    session: Session, class_id: UUID, *, for_update: bool = False
) -> AcademicClass | None:
    """Find a class, optionally locking its row until the session transaction ends."""
    statement = select(AcademicClass).where(AcademicClass.id == class_id)
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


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


def count_active_groups(session: Session, class_id: UUID) -> int:
    """Count active groups whose class context must remain active."""
    statement = (
        select(func.count())
        .select_from(LearningGroup)
        .where(
            LearningGroup.academic_class_id == class_id,
            LearningGroup.status == "active",
        )
    )
    return session.scalar(statement) or 0
