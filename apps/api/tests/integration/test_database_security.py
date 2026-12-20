"""Database security checks separate from DC-43 application authorization."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.integration_support.database import require_permission_denied

pytestmark = pytest.mark.integration


def expect_role_denial(session: Session, role: str, statement: str) -> None:
    """Check an operation fails under SET LOCAL ROLE and always roll it back."""
    connection = session.connection()
    connection.exec_driver_sql(f"SET LOCAL ROLE {role}")
    try:
        try:
            with session.begin_nested():
                session.execute(text(statement))
                raise AssertionError(f"{role} unexpectedly had access.")
        except DBAPIError as error:
            require_permission_denied(error)
    finally:
        connection.exec_driver_sql("RESET ROLE")
    assert session.execute(text("SELECT current_user")).scalar_one() == "postgres"


def test_rls_backend_access_and_public_acl(integration_session: Session) -> None:
    for table in ("user_profiles", "user_profile_roles"):
        state = integration_session.execute(
            text("""SELECT relrowsecurity,relforcerowsecurity,
                            pg_get_userbyid(relowner) AS owner
                     FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                     WHERE n.nspname='public' AND c.relname=:table"""),
            {"table": table},
        ).one()
        assert state.relrowsecurity is True
        assert state.relforcerowsecurity is False
        assert state.owner == "postgres"
        assert (
            integration_session.execute(
                text(f"SELECT 1 FROM public.{table} LIMIT 0")
            ).all()
            == []
        )
        public_privileges = integration_session.execute(
            text("""SELECT count(*) FROM pg_class c
                     JOIN pg_namespace n ON n.oid=c.relnamespace
                     CROSS JOIN LATERAL aclexplode(
                         coalesce(c.relacl,acldefault('r',c.relowner))
                     ) acl
                     WHERE n.nspname='public' AND c.relname=:table
                       AND acl.grantee=0"""),
            {"table": table},
        ).scalar_one()
        assert public_privileges == 0
        public_column_privileges = integration_session.execute(
            text("""SELECT count(*) FROM information_schema.column_privileges
                     WHERE table_schema='public' AND table_name=:table
                       AND grantee='PUBLIC'"""),
            {"table": table},
        ).scalar_one()
        assert public_column_privileges == 0

    policy_count = integration_session.execute(
        text("""SELECT count(*) FROM pg_policies
                 WHERE schemaname='public'
                   AND tablename IN ('user_profiles','user_profile_roles')""")
    ).scalar_one()
    assert policy_count == 0


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_browser_roles_cannot_read_or_write_tables(
    integration_session: Session, role: str, profile_identity
) -> None:
    operations = [
        "SELECT id FROM public.user_profiles LIMIT 0",
        "SELECT profile_id FROM public.user_profile_roles LIMIT 0",
        "INSERT INTO public.user_profiles (id,display_name) VALUES (:id,'blocked')",
        "INSERT INTO public.user_profile_roles (profile_id,role) VALUES (:id,'admin')",
        "UPDATE public.user_profiles SET display_name='blocked' WHERE false",
        "UPDATE public.user_profile_roles SET role='admin' WHERE false",
        "DELETE FROM public.user_profiles WHERE false",
        "DELETE FROM public.user_profile_roles WHERE false",
        "TRUNCATE public.user_profiles",
        "TRUNCATE public.user_profile_roles",
    ]
    for statement in operations:
        expect_role_denial(
            integration_session,
            role,
            statement.replace(":id", f"'{profile_identity}'"),
        )


def test_expected_constraints_and_audit_trigger_are_present(
    integration_session: Session,
) -> None:
    constraints = integration_session.execute(
        text("""SELECT conname,contype,convalidated,pg_get_constraintdef(oid,true)
                 FROM pg_constraint WHERE conrelid IN
                   ('public.user_profiles'::regclass,
                    'public.user_profile_roles'::regclass)""")
    ).all()
    by_name = {row.conname: row for row in constraints}
    expected = {
        "pk_user_profiles",
        "fk_user_profiles_auth_users",
        "ck_user_profiles_display_name",
        "ck_user_profiles_account_status",
        "pk_user_profile_roles",
        "fk_user_profile_roles_profile",
        "ck_user_profile_roles_role",
    }
    assert expected <= by_name.keys()
    assert all(by_name[name].convalidated for name in expected)

    trigger = integration_session.execute(
        text("""SELECT t.tgenabled,pg_get_triggerdef(t.oid,true) AS definition,
                        p.proname,p.prosecdef,pg_get_userbyid(p.proowner) AS owner
                 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                 JOIN pg_namespace n ON n.oid=c.relnamespace
                 JOIN pg_proc p ON p.oid=t.tgfoid
                 WHERE n.nspname='public' AND c.relname='user_profiles'
                   AND t.tgname='trg_user_profiles_update_audit'""")
    ).one()
    assert trigger.tgenabled == "O"
    assert "BEFORE UPDATE" in trigger.definition
    assert "FOR EACH ROW" in trigger.definition
    assert trigger.proname == "dc_user_profiles_update_audit_fields"
    assert trigger.prosecdef is False
    assert trigger.owner == "postgres"
    assert (
        "ON UPDATE RESTRICT ON DELETE CASCADE"
        in by_name["fk_user_profiles_auth_users"][3]
    )
    assert (
        "ON UPDATE RESTRICT ON DELETE CASCADE"
        in by_name["fk_user_profile_roles_profile"][3]
    )


def test_effective_table_privileges_and_backend_crud(
    integration_session: Session, profile_identity
) -> None:
    privileges = (
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "REFERENCES",
        "TRIGGER",
    )
    for table in ("user_profiles", "user_profile_roles"):
        for role in ("anon", "authenticated"):
            for privilege in privileges:
                allowed = integration_session.execute(
                    text("SELECT has_table_privilege(:role,:table,:privilege)"),
                    {"role": role, "table": f"public.{table}", "privilege": privilege},
                ).scalar_one()
                assert allowed is False, (role, table, privilege)
        for privilege in privileges:
            allowed = integration_session.execute(
                text("SELECT has_table_privilege('postgres',:table,:privilege)"),
                {"table": f"public.{table}", "privilege": privilege},
            ).scalar_one()
            assert allowed is True, ("postgres", table, privilege)
        for role in ("postgres", "anon", "authenticated"):
            usage, create = integration_session.execute(
                text(
                    "SELECT has_schema_privilege(:role,'public','USAGE'), "
                    "has_schema_privilege(:role,'public','CREATE')"
                ),
                {"role": role},
            ).one()
            assert usage is True
            assert create is (role == "postgres")
        column_grants = integration_session.execute(
            text("""SELECT count(*) FROM information_schema.column_privileges
                WHERE table_schema='public' AND table_name=:table
                AND grantee IN ('anon','authenticated','PUBLIC')"""),
            {"table": table},
        ).scalar_one()
        assert column_grants == 0

    role_escalation = integration_session.execute(
        text("""SELECT count(*) FROM pg_roles r
            WHERE r.rolname IN ('anon','authenticated')
              AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb)""")
    ).scalar_one()
    assert role_escalation == 0
    for role in ("anon", "authenticated"):
        sensitive_membership = integration_session.execute(
            text("""SELECT bool_or(pg_has_role(:role,privileged,'MEMBER'))
                FROM unnest(ARRAY['pg_read_all_data','pg_write_all_data',
                    'pg_read_server_files','pg_write_server_files',
                    'pg_execute_server_program','pg_signal_backend']) privileged"""),
            {"role": role},
        ).scalar_one()
        assert sensitive_membership is False
    function = integration_session.execute(
        text("""SELECT p.prosecdef,
            has_function_privilege('anon',p.oid,'EXECUTE') AS anon_execute,
            has_function_privilege('authenticated',p.oid,'EXECUTE')
                AS authenticated_execute,
            has_function_privilege('postgres',p.oid,'EXECUTE') AS backend_execute,
            EXISTS (SELECT 1 FROM aclexplode(
                coalesce(p.proacl,acldefault('f',p.proowner))) acl
                WHERE acl.grantee=0 AND acl.privilege_type='EXECUTE') AS public_execute
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public'
              AND p.proname='dc_user_profiles_update_audit_fields'""")
    ).one()
    assert function.prosecdef is False
    assert function.backend_execute is True

    # Real backend CRUD in the fixture's rollback-only transaction.
    integration_session.execute(
        text("UPDATE user_profiles SET display_name='Updated' WHERE id=:id"),
        {"id": profile_identity},
    )
    integration_session.execute(
        text("INSERT INTO user_profile_roles (profile_id,role) VALUES (:id,'admin')"),
        {"id": profile_identity},
    )
    integration_session.execute(
        text("DELETE FROM user_profile_roles WHERE profile_id=:id AND role='admin'"),
        {"id": profile_identity},
    )
    integration_session.execute(
        text("DELETE FROM user_profiles WHERE id=:id"),
        {"id": profile_identity},
    )
