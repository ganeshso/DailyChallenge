"""Explicitly destructive Alembic lifecycle checks for disposable local DB only."""

import sys

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text
from sqlalchemy.engine import Connection

from alembic import command
from tests.integration_support.database import (
    IntegrationTarget,
    restore_expected_revision,
    run_alembic,
    verify_integration_database,
)

pytestmark = [pytest.mark.integration, pytest.mark.destructive]


def current_revision(connection: Connection) -> str | None:
    if not inspect(connection).has_table("alembic_version"):
        return None
    return MigrationContext.configure(connection).get_current_revision()


def protected_fingerprint(connection: Connection) -> list[tuple[str, ...]]:
    """Capture deterministic object definitions for managed and unmanaged schemas."""
    return list(
        connection.execute(
            text("""SELECT kind, schema_name, object_name,
        detail, owner_name, definition FROM (
          SELECT 'relation',n.nspname,c.relname,c.relkind::text,
                 pg_get_userbyid(c.relowner),coalesce(pg_get_viewdef(c.oid,true),'')
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname IN ('auth','realtime','storage','vault')
             OR (n.nspname='public' AND c.relname NOT IN
                 ('user_profiles','user_profile_roles','alembic_version'))
          UNION ALL
          SELECT 'column',n.nspname,c.relname,a.attname||':'||
                 format_type(a.atttypid,a.atttypmod)
                 ||':'||a.attnotnull::text,pg_get_userbyid(c.relowner),
                 coalesce(pg_get_expr(d.adbin,d.adrelid),'')
          FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace
          LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
          WHERE a.attnum>0 AND NOT a.attisdropped AND (n.nspname IN
              ('auth','realtime','storage','vault') OR n.nspname='public')
             AND c.relname NOT IN
                 ('user_profiles','user_profile_roles','alembic_version')
          UNION ALL
          SELECT 'constraint',n.nspname,c.relname,con.conname,
                 pg_get_userbyid(c.relowner),pg_get_constraintdef(con.oid,true)
          FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname IN ('auth','realtime','storage','vault')
             OR (n.nspname='public' AND c.relname NOT IN
                 ('user_profiles','user_profile_roles','alembic_version'))
          UNION ALL
          SELECT 'function',n.nspname,p.proname||'('||
                 pg_get_function_identity_arguments(p.oid)||')',
                 p.prosecdef::text,pg_get_userbyid(p.proowner),pg_get_functiondef(p.oid)
          FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname IN ('auth','realtime','storage','vault')
             OR (n.nspname='public' AND p.proname NOT IN
                 ('dc_user_profiles_update_audit_fields'))
          UNION ALL
          SELECT 'index',n.nspname,c.relname,i.relname,pg_get_userbyid(c.relowner),
                 pg_get_indexdef(i.oid)
          FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
          JOIN pg_class c ON c.oid=x.indrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname IN ('auth','realtime','storage','vault')
             OR (n.nspname='public' AND c.relname NOT IN
                 ('user_profiles','user_profile_roles','alembic_version'))
          UNION ALL
          SELECT 'trigger',n.nspname,c.relname,t.tgname,pg_get_userbyid(c.relowner),
                 pg_get_triggerdef(t.oid,true)||':'||t.tgenabled
          FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace WHERE NOT t.tgisinternal
          AND (n.nspname IN ('auth','realtime','storage','vault') OR
             (n.nspname='public' AND c.relname NOT IN
                 ('user_profiles','user_profile_roles','alembic_version')))
          UNION ALL
          SELECT 'policy',n.nspname,c.relname,p.polname,pg_get_userbyid(c.relowner),
                 p.polcmd||':'||p.polpermissive||':'||p.polroles::text||':'||
                 coalesce(pg_get_expr(p.polqual,p.polrelid), '')||':'||
                 coalesce(pg_get_expr(p.polwithcheck,p.polrelid), '')
          FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname IN ('auth','realtime','storage','vault') OR
             (n.nspname='public' AND c.relname NOT IN
                 ('user_profiles','user_profile_roles','alembic_version'))
          UNION ALL
          SELECT 'rls',n.nspname,c.relname,'flags',pg_get_userbyid(c.relowner),
                 c.relrowsecurity::text||':'||c.relforcerowsecurity::text
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE c.relrowsecurity OR c.relforcerowsecurity
          AND (n.nspname IN ('auth','realtime','storage','vault') OR n.nspname='public')
          UNION ALL
          SELECT 'privilege',n.nspname,c.relname,
                 coalesce(grantee.rolname,'PUBLIC')||':'||
                 x.privilege_type,pg_get_userbyid(c.relowner),x.is_grantable::text
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          CROSS JOIN LATERAL aclexplode(
              coalesce(c.relacl, acldefault('r',c.relowner))
          ) x
          LEFT JOIN pg_roles grantee ON grantee.oid=x.grantee
          WHERE n.nspname IN ('auth','realtime','storage','vault') OR n.nspname='public'
        ) objects(kind,schema_name,object_name,detail,owner_name,definition)
        ORDER BY kind,schema_name,object_name,detail,owner_name,definition""")
        ).tuples()
    )


def application_objects_absent(connection: Connection) -> bool:
    return connection.execute(
        text("""SELECT to_regclass('public.user_profiles') IS NULL
        AND to_regclass('public.user_profile_roles') IS NULL
        AND to_regprocedure('public.dc_user_profiles_update_audit_fields()') IS NULL
        AND NOT EXISTS (SELECT 1 FROM pg_trigger
            WHERE tgname='trg_user_profiles_update_audit')""")
    ).scalar_one()


def preflight(connection: Connection, revision: str | None) -> None:
    if revision not in ("0001_empty_baseline", "0002_user_profiles"):
        raise AssertionError(f"Unexpected application revision: {revision!r}")
    if revision == "0001_empty_baseline" and not application_objects_absent(connection):
        raise AssertionError("Unexpected DC-42 objects exist at baseline.")
    if revision == "0002_user_profiles":
        present = connection.execute(
            text("""SELECT to_regclass('public.user_profiles') IS NOT NULL
            AND to_regclass('public.user_profile_roles') IS NOT NULL
            AND to_regprocedure(
                'public.dc_user_profiles_update_audit_fields()'
            ) IS NOT NULL""")
        ).scalar_one()
        if not present:
            raise AssertionError(
                "DC-42 revision is present but its schema is incomplete."
            )
        if connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM public.user_profiles) "
                "OR EXISTS(SELECT 1 FROM public.user_profile_roles)"
            )
        ).scalar_one():
            raise AssertionError(
                "Application tables must be empty before destructive testing."
            )
    unexpected = connection.execute(
        text("""SELECT count(*) FROM pg_class c JOIN pg_namespace n
        ON n.oid=c.relnamespace WHERE n.nspname='public'
        AND c.relkind IN ('r','p','v','m','S')
        AND c.relname NOT IN
          ('user_profiles','user_profile_roles','alembic_version')""")
    ).scalar_one()
    if unexpected:
        raise AssertionError("Unexpected public objects prevent destructive testing.")


def test_full_dc42_migration_lifecycle(
    destructive_integration_engine: Engine, integration_target: IntegrationTarget
) -> None:
    with destructive_integration_engine.connect() as connection:
        verify_integration_database(connection, integration_target)
        acquired = connection.execute(
            text("SELECT pg_try_advisory_lock(420042)")
        ).scalar_one()
        if not acquired:
            raise AssertionError("Another destructive integration run holds the lock.")
        revision = current_revision(connection)
        preflight(connection, revision)
        fingerprint = protected_fingerprint(connection)
        failure = None
        try:
            if revision == "0002_user_profiles":
                connection.rollback()
                run_alembic(
                    connection,
                    integration_target,
                    lambda cfg: command.downgrade(cfg, "0001_empty_baseline"),
                    destructive=True,
                )
            assert current_revision(connection) == "0001_empty_baseline"
            assert application_objects_absent(connection)
            assert connection.execute(
                text("SELECT to_regclass('auth.users') IS NOT NULL")
            ).scalar_one()
            connection.rollback()
            run_alembic(
                connection,
                integration_target,
                lambda cfg: command.upgrade(cfg, "0002_user_profiles"),
                destructive=True,
            )
            run_alembic(connection, integration_target, command.check)
            run_alembic(
                connection,
                integration_target,
                lambda cfg: command.downgrade(cfg, "0001_empty_baseline"),
                destructive=True,
            )
            assert application_objects_absent(connection)
        except BaseException:
            failure = sys.exc_info()

        restoration_error = None
        try:
            with destructive_integration_engine.connect() as recovery:

                def restore() -> None:
                    run_alembic(
                        recovery,
                        integration_target,
                        lambda cfg: command.upgrade(cfg, "0002_user_profiles"),
                    )

                restore_expected_revision(
                    lambda: current_revision(recovery),
                    lambda: verify_integration_database(recovery, integration_target),
                    restore,
                    lambda: preflight(recovery, current_revision(recovery)),
                )
            with destructive_integration_engine.connect() as final:
                verify_integration_database(final, integration_target)
                if current_revision(final) != "0002_user_profiles":
                    raise AssertionError(
                        "Recovery did not restore revision 0002_user_profiles."
                    )
                if protected_fingerprint(final) != fingerprint:
                    raise AssertionError("Protected database fingerprint changed.")
                verify_integration_database(final, integration_target)
                run_alembic(final, integration_target, command.check)
        except BaseException as exc:
            restoration_error = exc
        finally:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(420042)"))
            except BaseException as unlock_error:
                restoration_error = restoration_error or unlock_error

        if restoration_error is not None:
            report = (
                "Migration restoration failed; inspect local database manually: "
                f"{restoration_error}"
            )
            if failure:
                raise RuntimeError(report) from failure[1]
            raise RuntimeError(report) from restoration_error
        if failure:
            raise failure[1].with_traceback(failure[2])
