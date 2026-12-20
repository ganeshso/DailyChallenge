"""Student roster use cases and sanitized database error handling."""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.students import repository
from app.modules.students.models import Student
from app.modules.students.schemas import StudentCreate, StudentUpdate


def list_students(
    session: Session,
    *,
    class_id: UUID | None = None,
    status_filter: str | None = None,
) -> list[Student]:
    try:
        return repository.list_students(
            session, class_id=class_id, status=status_filter
        )
    except SQLAlchemyError:
        raise _unavailable() from None


def get_student(
    session: Session, student_id: UUID, *, for_update: bool = False
) -> Student:
    try:
        student = repository.get_student(session, student_id, for_update=for_update)
    except SQLAlchemyError:
        raise _unavailable() from None
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found.")
    return student


def create_student(session: Session, data: StudentCreate) -> Student:
    _require_active_class(session, data.academic_class_id)
    if data.user_profile_id is not None:
        _require_profile(session, data.user_profile_id)
    student = Student(**data.model_dump())
    try:
        session.add(student)
        session.commit()
        session.refresh(student)
        return student
    except IntegrityError as error:
        session.rollback()
        constraint = _constraint_name(error)
        if constraint == "uq_students_user_profile_id":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A student is already linked to that profile.",
            ) from None
        if constraint == "fk_students_academic_class":
            raise _invalid_association(
                "An existing active academic class is required."
            ) from None
        if constraint == "fk_students_user_profile":
            raise _invalid_association(
                "The selected user profile does not exist."
            ) from None
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Student data conflicts with existing records.",
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def update_student(session: Session, student_id: UUID, data: StudentUpdate) -> Student:
    student = get_student(session, student_id, for_update=True)
    changes = data.model_dump(exclude_unset=True)
    reactivating = changes.get("status") == "active" and student.status != "active"
    active_groups = []
    if "status" in changes or "academic_class_id" in changes:
        try:
            active_groups = repository.lock_active_groups_for_student(
                session, student_id
            )
        except SQLAlchemyError:
            raise _unavailable() from None
    if changes.get("status") == "inactive" and active_groups:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A student with active group memberships cannot be deactivated.",
        )
    class_ids_to_lock: set[UUID] = set()
    if "academic_class_id" in changes:
        class_ids_to_lock.add(changes["academic_class_id"])
        if student.status == "active":
            class_ids_to_lock.add(student.academic_class_id)
    if reactivating:
        class_ids_to_lock.add(student.academic_class_id)
    try:
        locked_classes = repository.lock_classes(session, class_ids_to_lock)
    except SQLAlchemyError:
        raise _unavailable() from None
    resulting_class_id = changes.get("academic_class_id", student.academic_class_id)
    if "academic_class_id" in changes or reactivating:
        resulting_class = locked_classes.get(resulting_class_id)
        if resulting_class is None or resulting_class.status != "active":
            raise _invalid_association("An existing active academic class is required.")
    if "academic_class_id" in changes and any(
        group.academic_class_id is not None
        and group.academic_class_id != resulting_class_id
        for group in active_groups
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The class change would make an active group membership incompatible."
            ),
        )
    profile_id = changes.get("user_profile_id")
    if profile_id is not None:
        _require_profile(session, profile_id)
    for key, value in changes.items():
        setattr(student, key, value)
    try:
        session.commit()
        session.refresh(student)
        return student
    except IntegrityError as error:
        session.rollback()
        constraint = _constraint_name(error)
        if constraint == "uq_students_user_profile_id":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A student is already linked to that profile.",
            ) from None
        if constraint == "fk_students_academic_class":
            raise _invalid_association(
                "An existing active academic class is required."
            ) from None
        if constraint == "fk_students_user_profile":
            raise _invalid_association(
                "The selected user profile does not exist."
            ) from None
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Student data conflicts with existing records.",
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def _require_active_class(session: Session, class_id: UUID) -> None:
    try:
        item = repository.lock_classes(session, {class_id}).get(class_id)
    except SQLAlchemyError:
        raise _unavailable() from None
    if item is None or item.status != "active":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="An existing active academic class is required.",
        )


def _require_profile(session: Session, profile_id: UUID) -> None:
    try:
        profile = repository.get_profile(session, profile_id)
    except SQLAlchemyError:
        raise _unavailable() from None
    if profile is None:
        raise _invalid_association("The selected user profile does not exist.")


def _invalid_association(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=detail,
    )


def _constraint_name(error: IntegrityError) -> str | None:
    diagnostic = getattr(error.orig, "diag", None)
    return getattr(diagnostic, "constraint_name", None)


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
