"""Metadata checks for learning groups and group memberships."""

from sqlalchemy.dialects import postgresql

from app.db import model_registry
from app.modules.groups.models import GroupMembership, LearningGroup


def test_group_models_are_registered_with_expected_columns_and_constraints() -> None:
    groups = model_registry.metadata.tables["learning_groups"]
    memberships = model_registry.metadata.tables["group_memberships"]

    assert groups is LearningGroup.__table__
    assert memberships is GroupMembership.__table__
    assert groups.c.id.server_default is not None
    assert groups.c.name.type.length == 120
    assert not groups.c.name.nullable
    assert not groups.c.owner_user_profile_id.nullable
    assert groups.c.academic_class_id.nullable
    assert str(groups.c.status.server_default.arg) == "'active'"
    assert "ck_learning_groups_name" in {item.name for item in groups.constraints}
    assert "ck_learning_groups_status" in {item.name for item in groups.constraints}
    assert "uq_learning_groups" not in {item.name for item in groups.constraints}

    assert memberships.c.joined_at.server_default is not None
    assert memberships.c.deactivated_at.nullable
    assert str(memberships.c.status.server_default.arg) == "'active'"
    assert {
        "ck_group_memberships_status",
        "ck_group_memberships_deactivation_state",
        "ck_group_memberships_deactivation_order",
    } <= {item.name for item in memberships.constraints}
    assert GroupMembership.updated_at.server_onupdate is not None
    assert LearningGroup.updated_at.server_onupdate is not None


def test_group_foreign_keys_are_restrictive_and_partial_indexes_are_postgresql() -> (
    None
):
    for table, expected in (
        (
            LearningGroup.__table__,
            {
                "fk_learning_groups_owner_profile": "user_profiles.id",
                "fk_learning_groups_academic_class": "academic_classes.id",
            },
        ),
        (
            GroupMembership.__table__,
            {
                "fk_group_memberships_learning_group": "learning_groups.id",
                "fk_group_memberships_student": "students.id",
            },
        ),
    ):
        actual = {fk.constraint.name: fk.target_fullname for fk in table.foreign_keys}
        assert actual == expected
        assert all(fk.ondelete == "RESTRICT" for fk in table.foreign_keys)
        assert all(fk.onupdate == "RESTRICT" for fk in table.foreign_keys)

    indexes = {index.name: index for index in GroupMembership.__table__.indexes}
    assert indexes["uq_group_memberships_active_group_student"].unique
    assert (
        str(
            indexes["uq_group_memberships_active_group_student"]
            .dialect_options["postgresql"]["where"]
            .compile(dialect=postgresql.dialect())
        )
        == "status = 'active'"
    )
    assert (
        str(
            indexes["ix_group_memberships_active_student"]
            .dialect_options["postgresql"]["where"]
            .compile(dialect=postgresql.dialect())
        )
        == "status = 'active'"
    )

    group_indexes = {index.name: index for index in LearningGroup.__table__.indexes}
    assert tuple(
        column.name
        for column in group_indexes["ix_learning_groups_owner_status"].columns
    ) == (
        "owner_user_profile_id",
        "status",
    )
    assert "IS NOT NULL" in str(
        group_indexes["ix_learning_groups_academic_class_not_null"]
        .dialect_options["postgresql"]["where"]
        .compile(dialect=postgresql.dialect())
    )
