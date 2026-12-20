"""PostgreSQL metadata and mocked session tests (no database connection)."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import CheckConstraint, Text, Uuid
from sqlalchemy.orm import Session

from app.db.model_registry import metadata
from app.modules.auth.dependencies import AuthenticatedUser
from app.modules.users.models import ApplicationRole, UserProfile, UserProfileRole
from app.modules.users.repository import get_user_profile


def test_profile_metadata():
    table = metadata.tables["user_profiles"]
    assert table is UserProfile.__table__
    assert "auth.users" not in metadata.tables
    assert table.c.keys() == [
        "id",
        "display_name",
        "account_status",
        "created_at",
        "updated_at",
    ]
    assert all(not column.nullable for column in table.c)
    assert table.primary_key.columns.keys() == ["id"]
    assert isinstance(table.c.id.type, Uuid)
    assert table.c.id.server_default is table.c.id.default is None
    (fk,) = table.foreign_keys
    assert fk.parent is table.c.id
    assert fk.target_fullname == "auth.users.id"
    assert (fk.ondelete, fk.onupdate) == ("CASCADE", "RESTRICT")
    assert table.c.display_name.type.length == 120
    assert isinstance(table.c.account_status.type, Text)
    assert str(table.c.account_status.server_default.arg) == "'active'"
    assert {
        str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)
    } == {
        "btrim(display_name) <> ''",
        "account_status IN ('active', 'suspended', 'deactivated')",
    }
    for column in (table.c.created_at, table.c.updated_at):
        assert column.type.timezone
        assert str(column.server_default.arg) == "now()"
    assert table.c.updated_at.server_onupdate is not None


def test_role_metadata():
    table = metadata.tables["user_profile_roles"]
    assert table is UserProfileRole.__table__
    assert table.primary_key.columns.keys() == ["profile_id", "role"]
    assert all(not column.nullable for column in table.c)
    (fk,) = table.foreign_keys
    assert fk.column is UserProfile.__table__.c.id
    assert (fk.ondelete, fk.onupdate) == ("CASCADE", "RESTRICT")
    assert table.c.role.default is table.c.role.server_default is None
    assert table.c.role.type.enums == ["admin", "teacher"]
    assert table.c.role.type.create_constraint
    assert set(ApplicationRole) == {"admin", "teacher"}


def test_display_name_normalization():
    assert UserProfile(display_name=" Sam ").display_name == "Sam"
    with pytest.raises(ValueError):
        UserProfile(display_name="  \t")


@pytest.mark.parametrize("exists", [True, False])
def test_profile_lookup_by_verified_subject(exists):
    identity = uuid4()
    session = Mock(spec=Session)
    profile = UserProfile(id=identity, display_name="Sam") if exists else None
    session.get.return_value = profile
    assert get_user_profile(session, AuthenticatedUser(str(identity))) is profile
    session.get.assert_called_once_with(UserProfile, identity)
    session.add.assert_not_called()
    session.commit.assert_not_called()


@pytest.mark.parametrize("subject", ["", "invalid", uuid4().hex, f"{{{uuid4()}}}"])
def test_invalid_subject_never_queries_database(subject):
    session = Mock(spec=Session)
    with pytest.raises(ValueError, match="^Invalid Supabase subject"):
        get_user_profile(session, AuthenticatedUser(subject))
    assert not session.mock_calls
