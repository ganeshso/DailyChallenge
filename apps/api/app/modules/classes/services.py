"""Class catalog use cases and HTTP-safe database error handling."""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.classes import repository
from app.modules.classes.models import AcademicClass
from app.modules.classes.schemas import AcademicClassCreate, AcademicClassUpdate


def list_classes(session: Session) -> list[AcademicClass]:
    try:
        return repository.list_classes(session)
    except SQLAlchemyError:
        raise _unavailable() from None


def get_class(
    session: Session, class_id: UUID, *, for_update: bool = False
) -> AcademicClass:
    try:
        item = repository.get_class(session, class_id, for_update=for_update)
    except SQLAlchemyError:
        raise _unavailable() from None
    if item is None:
        raise HTTPException(status_code=404, detail="Academic class not found.")
    return item


def create_class(session: Session, data: AcademicClassCreate) -> AcademicClass:
    item = AcademicClass(**data.model_dump())
    try:
        session.add(item)
        session.commit()
        session.refresh(item)
        return item
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An academic class with that grade level already exists.",
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def update_class(
    session: Session, class_id: UUID, data: AcademicClassUpdate
) -> AcademicClass:
    item = get_class(session, class_id, for_update=True)
    changes = data.model_dump(exclude_unset=True)
    if changes.get("status") == "inactive":
        try:
            if repository.count_active_students(session, class_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A class with active students cannot be deactivated.",
                )
            if repository.count_active_groups(session, class_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "A class referenced by an active group cannot be deactivated."
                    ),
                )
        except SQLAlchemyError:
            raise _unavailable() from None
    for key, value in changes.items():
        setattr(item, key, value)
    try:
        session.commit()
        session.refresh(item)
        return item
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An academic class with that grade level already exists.",
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
