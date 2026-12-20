"""Metadata contracts for the DC-44 student and academic class models."""

from sqlalchemy.dialects import postgresql

from app.db.model_registry import metadata
from app.modules.classes.models import AcademicClass
from app.modules.students.models import Student


def test_academic_class_metadata_and_grade_constraints() -> None:
    table = AcademicClass.__table__
    assert table.name == "academic_classes"
    assert table.c.id.type.compile(dialect=postgresql.dialect()) == "UUID"
    assert str(table.c.id.server_default.arg) == "gen_random_uuid()"
    assert table.c.grade_level.type.compile(dialect=postgresql.dialect()) == "SMALLINT"
    assert not table.c.grade_level.nullable
    assert table.c.description.nullable
    assert str(table.c.status.server_default.arg) == "'active'"
    assert table.c.created_at.server_default is not None
    assert table.c.updated_at.server_onupdate is not None
    assert {constraint.name for constraint in table.constraints} >= {
        "pk_academic_classes",
        "uq_academic_classes_grade_level",
        "ck_academic_classes_grade_level",
        "ck_academic_classes_status",
    }


def test_student_metadata_relationships_and_composite_index() -> None:
    table = Student.__table__
    assert table.name == "students"
    assert table.c.display_name.type.length == 120
    assert not table.c.display_name.nullable
    assert str(table.c.id.server_default.arg) == "gen_random_uuid()"
    assert str(table.c.status.server_default.arg) == "'active'"
    assert table.c.created_at.server_default is not None
    assert table.c.updated_at.server_onupdate is not None

    profile_fk = next(iter(table.c.user_profile_id.foreign_keys))
    class_fk = next(iter(table.c.academic_class_id.foreign_keys))
    assert table.c.user_profile_id.nullable
    assert profile_fk.target_fullname == "user_profiles.id"
    assert profile_fk.ondelete == "SET NULL"
    assert class_fk.target_fullname == "academic_classes.id"
    assert class_fk.ondelete == "RESTRICT"
    assert "uq_students_user_profile_id" in {
        constraint.name for constraint in table.constraints
    }

    index = next(
        index
        for index in table.indexes
        if index.name == "ix_students_academic_class_status"
    )
    assert [column.name for column in index.columns] == [
        "academic_class_id",
        "status",
    ]

    assert "students" in metadata.tables
    assert "academic_classes" in metadata.tables
    assert Student.academic_class.property.back_populates == "students"
    assert AcademicClass.students.property.back_populates == "academic_class"
