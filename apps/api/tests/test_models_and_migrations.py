"""Tests for the model registry and Alembic migration foundation."""

import shutil
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import (
    Column,
    Engine,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateTable

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import get_database_url
from app.db import model_registry
from app.db.alembic_filters import make_include_name
from app.db.base import Base
from app.modules.users.models import UserProfile

API_ROOT = Path(__file__).resolve().parents[1]


def alembic_config() -> Config:
    """Load the repository Alembic configuration without a connection URL."""
    return Config(str(API_ROOT / "alembic.ini"))


def test_declarative_base_exposes_shared_metadata() -> None:
    """The public Base and Alembic registry share DeclarativeBase metadata."""
    assert issubclass(Base, DeclarativeBase)
    assert model_registry.metadata is Base.metadata


def test_feature_model_registration_is_visible_in_registry() -> None:
    """Declarative feature models register in the metadata Alembic consumes."""

    class MetadataRegistrationProbe(Base):
        __tablename__ = "dc19_metadata_registration_probe"

        id: Mapped[int] = mapped_column(primary_key=True)

    try:
        assert "dc19_metadata_registration_probe" in model_registry.metadata.tables
    finally:
        model_registry.metadata.remove(MetadataRegistrationProbe.__table__)


def test_dc87_durable_automation_cursor_shape_is_registered() -> None:
    """The rotating continuation state is internal and has a small stable key."""
    table = model_registry.metadata.tables["automation_stage_cursors"]

    assert set(table.c.keys()) == {"stage_key", "last_candidate_id", "updated_at"}
    assert table.c.stage_key.primary_key
    assert not table.c.updated_at.nullable


def test_alembic_configuration_has_no_database_url() -> None:
    """The INI contains script and logging setup but no URL placeholder or secret."""
    config = alembic_config()
    script = ScriptDirectory.from_config(config)

    assert Path(script.dir).resolve() == (API_ROOT / "alembic").resolve()
    assert config.get_main_option("sqlalchemy.url") is None
    baseline = script.get_revision("0001_empty_baseline")
    assert baseline is not None
    assert baseline.down_revision is None
    assert script.get_heads() == ["0030_automation_stage_cursors"]
    assert script.get_revision("0002_user_profiles").down_revision == baseline.revision
    assert (
        script.get_revision("0003_students_and_classes").down_revision
        == "0002_user_profiles"
    )
    assert (
        script.get_revision("0004_groups_and_memberships").down_revision
        == "0003_students_and_classes"
    )
    assert (
        script.get_revision("0005_subjects_and_topics").down_revision
        == "0004_groups_and_memberships"
    )
    assert (
        script.get_revision("0006_questions_and_options").down_revision
        == "0005_subjects_and_topics"
    )
    assert (
        script.get_revision("0007_challenges").down_revision
        == "0006_questions_and_options"
    )
    assert (
        script.get_revision("0008_challenge_participants").down_revision
        == "0007_challenges"
    )
    assert (
        script.get_revision("0009_message_outbox").down_revision
        == "0008_challenge_participants"
    )
    assert (
        script.get_revision("0010_outbox_refs").down_revision == "0009_message_outbox"
    )
    assert (
        script.get_revision("0011_telegram_group_mappings").down_revision
        == "0010_outbox_refs"
    )
    assert (
        script.get_revision("0012_messaging_inbound_updates").down_revision
        == "0011_telegram_group_mappings"
    )
    assert (
        script.get_revision("0013_student_identity_linking").down_revision
        == "0012_messaging_inbound_updates"
    )
    assert (
        script.get_revision("0014_identity_lifecycle").down_revision
        == "0013_student_identity_linking"
    )
    assert (
        script.get_revision("0015_provider_poll_associations").down_revision
        == "0014_identity_lifecycle"
    )
    assert (
        script.get_revision("0016_challenge_responses_history").down_revision
        == "0015_provider_poll_associations"
    )


def test_message_outbox_model_has_approved_identity_and_delivery_fields() -> None:
    table = model_registry.metadata.tables["message_outbox"]
    assert set(table.c.keys()) == {
        "id",
        "challenge_id",
        "provider_poll_association_id",
        "student_id",
        "finalization_id",
        "event_type",
        "idempotency_key",
        "payload",
        "delivery_status",
        "attempt_count",
        "available_at",
        "claimed_at",
        "sent_at",
        "provider_reference",
        "last_error",
        "created_at",
        "updated_at",
    }
    assert {constraint.name for constraint in table.constraints} >= {
        "pk_message_outbox",
        "fk_message_outbox_challenge",
        "fk_message_outbox_private_participant",
        "fk_message_outbox_finalization_participant",
        "uq_message_outbox_idempotency_key",
        "ck_message_outbox_event_type",
        "ck_message_outbox_recipient_shape",
        "ck_message_outbox_private_payload",
        "ck_message_outbox_delivery_status",
        "ck_message_outbox_attempt_count",
        "ck_message_outbox_payload_object",
        "ck_message_outbox_timestamps",
        "ck_message_outbox_provider_reference_nonblank",
        "ck_message_outbox_published_sent_reference",
    }
    payload_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_message_outbox_final_group_payload"
    )
    assert "jsonb_object_length" not in str(payload_constraint.sqltext)
    assert "payload - ARRAY" in str(payload_constraint.sqltext)
    recipient_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_message_outbox_recipient_shape"
    )
    assert str(recipient_constraint.sqltext).count("finalization_id IS NOT NULL") == 2
    assert "private_correct_congratulations" in str(recipient_constraint.sqltext)
    private_payload_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_message_outbox_private_payload"
    )
    assert "payload->>'text' IS NOT NULL" in str(private_payload_constraint.sqltext)


def test_private_outbox_migration_downgrade_restores_pre_0025_checks() -> None:
    migration = (
        API_ROOT / "alembic/versions/0025_private_message_outbox.py"
    ).read_text()
    downgrade = migration.split("def downgrade() -> None:", maxsplit=1)[1]
    assert "'final_group_explanation')" in downgrade
    assert "event_type = 'final_group_explanation' AND " in downgrade
    assert "provider_poll_association_id IS NOT NULL" in downgrade
    assert "event_type <> 'final_group_explanation' AND " in downgrade
    assert "provider_poll_association_id IS NULL" in downgrade


def test_inbound_update_model_has_durable_receipt_and_claim_fields() -> None:
    table = model_registry.metadata.tables["messaging_inbound_updates"]
    assert {
        "provider",
        "provider_account_id",
        "provider_update_id",
        "provider_sequence",
        "sequence_epoch",
        "event_kind",
        "normalized_payload",
        "rate_limit_subject_digest",
        "received_at",
        "claim_token",
        "lease_expires_at",
        "last_error_code",
    } <= set(table.c.keys())
    assert {
        "uq_messaging_inbound_updates_provider_update",
        "ck_messaging_inbound_updates_event_kind",
        "ck_messaging_inbound_updates_lifecycle",
    } <= {constraint.name for constraint in table.constraints}
    assert table.c.received_at.server_default is not None
    assert {foreign_key.constraint.name for foreign_key in table.foreign_keys} == {
        "fk_messaging_inbound_updates_poll_association"
    }


def test_challenge_model_is_registered_with_approved_constraints() -> None:
    table = model_registry.metadata.tables["challenges"]
    assert set(table.c.keys()) == {
        "id",
        "learning_group_id",
        "question_id",
        "created_by_user_profile_id",
        "challenge_date",
        "time_zone",
        "status",
        "lifecycle_policy_version",
        "poll_duration_minutes",
        "answer_revision_minutes",
        "participation_threshold_percent",
        "participation_evaluation_delay_minutes",
        "private_explanation_delay_minutes",
        "early_completion_threshold_percent",
        "eligible_participant_count",
        "participation_required_count",
        "early_completion_required_count",
        "closes_at",
        "published_at",
        "closed_at",
        "created_at",
        "updated_at",
    }
    assert {constraint.name for constraint in table.constraints} >= {
        "pk_challenges",
        "uq_challenges_group_date",
        "fk_challenges_group",
        "fk_challenges_question",
        "fk_challenges_creator",
        "ck_challenges_status",
        "ck_challenges_timezone_nonblank",
        "ck_challenges_lifecycle_policy_version",
        "ck_challenges_lifecycle_settings",
        "ck_challenges_participation_counts",
        "ck_challenges_lifecycle_policy_snapshot",
        "ck_challenges_lifecycle_timestamps",
    }


def test_challenge_participant_model_has_composite_identity_and_snapshot_fields() -> (
    None
):
    table = model_registry.metadata.tables["challenge_participants"]
    assert set(table.c.keys()) == {
        "challenge_id",
        "student_id",
        "display_name_snapshot",
        "grade_level_snapshot",
        "snapshot_at",
    }
    assert {constraint.name for constraint in table.constraints} >= {
        "pk_challenge_participants",
        "fk_challenge_participants_challenge",
        "fk_challenge_participants_student",
        "ck_challenge_participants_name_nonblank",
        "ck_challenge_participants_grade_range",
    }
    primary_key = table.primary_key
    assert [column.name for column in primary_key.columns] == [
        "challenge_id",
        "student_id",
    ]


def test_schema_filter_allows_only_registered_default_schema_tables() -> None:
    """App tables are inspected; external schemas and public objects are not."""
    include_name = make_include_name(model_registry.metadata)
    for schema in (None, "public"):
        assert include_name(schema, "schema", {}) is True
    for schema in ("auth", "realtime", "storage", "vault", "other_external"):
        assert include_name(schema, "schema", {}) is False
    assert include_name("user_profiles", "table", {"schema_name": None}) is True
    assert include_name("user_profiles", "table", {"schema_name": "public"}) is True
    assert (
        include_name("unmanaged_public_object", "table", {"schema_name": "public"})
        is False
    )
    assert include_name("external_table", "table", {"schema_name": "storage"}) is False


def test_default_schema_metadata_preserves_external_auth_foreign_key() -> None:
    """Unqualified app FKs match PostgreSQL reflection; Auth stays explicit."""
    assert "auth.users" not in model_registry.metadata.tables
    assert UserProfile.__table__.schema is None
    (foreign_key,) = UserProfile.__table__.foreign_keys
    assert foreign_key.target_fullname == "auth.users.id"
    role_table = model_registry.metadata.tables["user_profile_roles"]
    (role_foreign_key,) = role_table.c.profile_id.foreign_keys
    assert role_foreign_key.target_fullname == "user_profiles.id"
    sql = str(CreateTable(UserProfile.__table__).compile(dialect=postgresql.dialect()))
    assert "REFERENCES auth.users (id)" in sql
    assert "CREATE TABLE auth.users" not in sql


def test_autogeneration_keeps_genuine_application_drift() -> None:
    """The allowlist still compares registered columns and foreign keys."""
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE parents (id INTEGER PRIMARY KEY)"))
        connection.execute(
            text(
                "CREATE TABLE children (id INTEGER PRIMARY KEY, parent_id INTEGER, "
                "FOREIGN KEY(parent_id) REFERENCES parents(id) ON DELETE RESTRICT)"
            )
        )

    metadata = MetaData()
    Table("parents", metadata, Column("id", Integer, primary_key=True))
    Table(
        "children",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_id", Integer),
        Column("new_column", String(20)),
        ForeignKeyConstraint(
            ["parent_id"], ["parents.id"], ondelete="CASCADE", name="fk_children_parent"
        ),
    )
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={"include_name": make_include_name(metadata)},
        )
        differences = compare_metadata(context, metadata)
    engine.dispose()
    rendered = repr(differences)
    assert "add_column" in rendered
    assert "remove_fk" in rendered
    assert "add_fk" in rendered


def test_settings_url_is_normalized_without_exposing_password() -> None:
    """Alembic obtains a psycopg URL as a URL object, avoiding INI interpolation."""
    settings = Settings(
        _env_file=None,
        database_url="postgresql://migration_user:p%25%40ss@db.example.test/database",
    )

    url = get_database_url(settings)

    assert url.drivername == "postgresql+psycopg"
    assert url.password == "p%@ss"
    assert "p%@ss" not in repr(url)


def test_offline_upgrade_and_downgrade_use_application_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Offline migration modes use configured settings and emit baseline SQL."""
    monkeypatch.setenv(
        "DAILY_CHALLENGE_DATABASE_URL",
        "postgresql://offline_user:offline%25secret@db.example.test/daily_challenge",
    )
    get_settings.cache_clear()
    try:
        command.upgrade(alembic_config(), "head", sql=True)
        upgrade_capture = capsys.readouterr()
        upgrade_sql = upgrade_capture.out
        assert "CREATE TABLE alembic_version" in upgrade_sql
        assert "INSERT INTO alembic_version" in upgrade_sql
        assert "CREATE TABLE public.user_profiles" in upgrade_sql
        assert (
            "REFERENCES auth.users (id) ON DELETE CASCADE ON UPDATE RESTRICT"
            in upgrade_sql
        )
        assert "PRIMARY KEY (profile_id, role)" in upgrade_sql
        assert "role IN ('admin', 'teacher')" in upgrade_sql
        assert "CREATE TRIGGER trg_user_profiles_update_audit" in upgrade_sql
        assert "dc_user_profiles_update_audit_fields" in upgrade_sql
        assert "CREATE TABLE public.academic_classes" in upgrade_sql
        assert "CREATE TABLE public.students" in upgrade_sql
        assert "CREATE TABLE public.learning_groups" in upgrade_sql
        assert "CREATE TABLE public.group_memberships" in upgrade_sql
        assert "CREATE TABLE public.subjects" in upgrade_sql
        assert "CREATE TABLE public.topics" in upgrade_sql
        assert "CREATE TABLE public.topic_academic_classes" in upgrade_sql
        assert "CREATE TABLE public.questions" in upgrade_sql
        assert "CREATE TABLE public.question_options" in upgrade_sql
        assert "uq_subjects_name_lower" in upgrade_sql
        assert "uq_topics_subject_name_lower" in upgrade_sql
        assert "ix_topics_subject_status_order" in upgrade_sql
        assert "ix_topic_academic_classes_academic_class_id" in upgrade_sql
        assert "Division" in upgrade_sql and "Fractions" in upgrade_sql
        assert "Measurement" in upgrade_sql and "Money" in upgrade_sql
        assert "grade_level IN (3, 4, 5)" in upgrade_sql
        assert "dc_subjects_topics_update_audit_fields" in upgrade_sql
        assert "trg_subjects_update_audit" in upgrade_sql
        assert "trg_topics_update_audit" in upgrade_sql
        assert "grade_level BETWEEN 1 AND 12" in upgrade_sql
        assert "VALUES (3), (4), (5)" in upgrade_sql
        assert "REFERENCES public.user_profiles (id) ON DELETE SET NULL" in upgrade_sql
        assert (
            "REFERENCES public.academic_classes (id) ON DELETE RESTRICT" in upgrade_sql
        )
        assert "CREATE INDEX ix_students_academic_class_status" in upgrade_sql
        assert "trg_academic_classes_update_audit" in upgrade_sql
        assert "trg_students_update_audit" in upgrade_sql
        assert "CREATE INDEX ix_learning_groups_owner_status" in upgrade_sql
        assert "academic_class_id IS NOT NULL" in upgrade_sql
        assert (
            "CREATE UNIQUE INDEX uq_group_memberships_active_group_student"
            in upgrade_sql
        )
        assert "CREATE INDEX ix_group_memberships_active_student" in upgrade_sql
        assert "deactivated_at >= joined_at" in upgrade_sql
        assert "Membership join time is immutable" in upgrade_sql
        assert "trg_learning_groups_update_audit" in upgrade_sql
        assert "trg_group_memberships_update_audit" in upgrade_sql
        assert "ix_questions_topic_status_difficulty" in upgrade_sql
        assert "ix_questions_class_status_difficulty" in upgrade_sql
        assert "uq_question_options_one_correct" in upgrade_sql
        assert "DEFERRABLE INITIALLY DEFERRED" in upgrade_sql
        assert "dc_validate_question_option_set" in upgrade_sql
        assert "Question identity and creation time are immutable" in upgrade_sql
        assert "An option cannot change its question" in upgrade_sql
        assert "CREATE TABLE public.challenges" in upgrade_sql
        assert "uq_challenges_group_date" in upgrade_sql
        assert "trg_challenges_lifecycle_guard" in upgrade_sql
        assert "CREATE TABLE public.challenge_participants" in upgrade_sql
        assert "pk_challenge_participants" in upgrade_sql
        assert "trg_challenge_participants_immutable" in upgrade_sql
        assert "trg_challenges_require_participants" in upgrade_sql
        assert "CREATE TABLE telegram_group_mappings" in upgrade_sql
        assert "uq_telegram_group_mappings_telegram_chat" in upgrade_sql
        assert "dc_telegram_group_mappings_update_audit_fields" in upgrade_sql
        assert "CREATE TABLE messaging_inbound_updates" in upgrade_sql
        assert "uq_messaging_inbound_updates_provider_update" in upgrade_sql
        assert "trg_messaging_inbound_updates_update_audit" in upgrade_sql
        assert "dc_student_external_identities_guard_assignment" in upgrade_sql
        assert "dc_student_external_identities_lifecycle" in upgrade_sql
        assert "dc_student_identity_link_requests_lifecycle" in upgrade_sql
        assert "CREATE TABLE provider_poll_associations" in upgrade_sql
        assert "uq_provider_poll_associations_publication" in upgrade_sql
        assert "uq_provider_poll_associations_provider_poll" in upgrade_sql
        assert "CREATE TABLE challenge_responses" in upgrade_sql
        assert "uq_challenge_responses_participant" in upgrade_sql
        assert "fk_challenge_responses_participant" in upgrade_sql
        assert "CREATE TABLE challenge_response_history" in upgrade_sql
        assert "uq_challenge_response_history_inbound_update" in upgrade_sql
        assert "fk_challenge_response_history_response_participant" in upgrade_sql
        assert "trg_challenge_response_history_append_only" in upgrade_sql
        assert "CREATE TABLE public.challenge_response_finalizations" in upgrade_sql
        assert "trg_challenge_response_finalizations_append_only" in upgrade_sql
        assert "acceptance_disposition IN ('applied_current', 'stale_sequence')" in (
            upgrade_sql
        )
        assert "CREATE TABLE public.badges" in upgrade_sql
        assert "CREATE TABLE public.student_badges" in upgrade_sql
        assert "uq_student_badges_challenge_award" in upgrade_sql
        assert "uq_student_badges_group_award" in upgrade_sql
        assert "trg_badges_immutable" in upgrade_sql
        assert "trg_student_badges_immutable" in upgrade_sql
        assert "Approved badge definition mismatch" in upgrade_sql
        assert "CREATE TABLE public.challenge_publication_schedules" in upgrade_sql
        assert "ck_challenge_publication_schedules_status" in upgrade_sql
        assert "ck_challenge_publication_schedules_grant_provenance" in upgrade_sql
        assert "trg_challenge_publication_schedules_update_audit" in upgrade_sql
        assert "CREATE TABLE public.challenge_schedule_authorization_events" in (
            upgrade_sql
        )
        assert "trg_challenge_schedule_authorization_events_immutable" in upgrade_sql
        assert upgrade_sql.count("ENABLE ROW LEVEL SECURITY") == 30
        assert upgrade_sql.count("FROM PUBLIC, anon, authenticated") == 21
        assert "FROM PUBLIC, anon, authenticated" in upgrade_sql
        assert "CREATE TABLE auth." not in upgrade_sql
        assert "DROP TABLE auth." not in upgrade_sql
        assert "ALTER TABLE auth." not in upgrade_sql
        assert "offline%secret" not in upgrade_capture.out + upgrade_capture.err
        assert "db.example.test" not in upgrade_capture.out + upgrade_capture.err

        command.downgrade(alembic_config(), "head:base", sql=True)
        downgrade_capture = capsys.readouterr()
        downgrade_sql = downgrade_capture.out
        assert "DELETE FROM alembic_version" in downgrade_sql
        assert downgrade_sql.index(
            "DROP TABLE public.user_profile_roles"
        ) < downgrade_sql.index("DROP TABLE public.user_profiles")
        assert downgrade_sql.index(
            "DROP TRIGGER trg_user_profiles_update_audit"
        ) < downgrade_sql.index("DROP TABLE public.user_profiles")
        assert (
            "DROP FUNCTION public.dc_user_profiles_update_audit_fields()"
            in downgrade_sql
        )
        assert "DROP TABLE auth." not in downgrade_sql
        assert downgrade_sql.index("DROP TABLE public.students") < downgrade_sql.index(
            "DROP TABLE public.academic_classes"
        )
        assert downgrade_sql.index(
            "DROP TABLE public.group_memberships"
        ) < downgrade_sql.index("DROP TABLE public.learning_groups")
        assert downgrade_sql.index(
            "DROP TABLE public.question_options"
        ) < downgrade_sql.index("DROP TABLE public.questions")
        assert downgrade_sql.index(
            "DROP TRIGGER trg_challenges_lifecycle_guard"
        ) < downgrade_sql.index("DROP TABLE public.challenges")
        assert downgrade_sql.index(
            "DROP TRIGGER trg_question_options_set_check"
        ) < downgrade_sql.index("DROP TABLE public.question_options")
        assert downgrade_sql.index(
            "DROP TRIGGER trg_group_memberships_update_audit"
        ) < downgrade_sql.index("DROP TABLE public.group_memberships")
        assert (
            "DROP FUNCTION public.dc_groups_memberships_update_audit_fields()"
            in downgrade_sql
        )
        assert downgrade_sql.index(
            "DROP TABLE public.topic_academic_classes"
        ) < downgrade_sql.index("DROP TABLE public.topics")
        assert downgrade_sql.index("DROP TABLE public.topics") < downgrade_sql.index(
            "DROP TABLE public.subjects"
        )
        assert (
            "DROP FUNCTION public.dc_subjects_topics_update_audit_fields()"
            in downgrade_sql
        )
        assert "DROP TRIGGER trg_students_update_audit" in downgrade_sql
        assert (
            "DROP FUNCTION public.dc_students_classes_update_audit_fields()"
            in downgrade_sql
        )
        assert "ALTER TABLE auth." not in downgrade_sql
        assert "offline%secret" not in downgrade_capture.out + downgrade_capture.err
        assert "db.example.test" not in downgrade_capture.out + downgrade_capture.err
        for rendered_sql in (upgrade_sql, downgrade_sql):
            assert "offline%secret" not in rendered_sql
            assert "db.example.test" not in rendered_sql
    finally:
        get_settings.cache_clear()


def test_online_upgrade_downgrade_and_autogeneration_are_isolated(
    tmp_path: Path,
) -> None:
    """Alembic upgrades, downgrades, and detects metadata on isolated SQLite."""
    engine: Engine = create_engine("sqlite://")
    connection = engine.connect()
    config = alembic_config()
    # SQLite supports the empty baseline only. Exercise real autogeneration
    # against that revision without translating PostgreSQL DDL to SQLite.
    shutil.copy(API_ROOT / "alembic/versions/0001_empty_baseline.py", tmp_path)
    config.set_main_option("version_locations", str(tmp_path))
    config.attributes["connection"] = connection

    try:
        command.upgrade(config, "0001_empty_baseline")
        assert inspect(connection).has_table("alembic_version")
        assert inspect(connection).get_table_names() == ["alembic_version"]

        command.downgrade(config, "base")
        assert inspect(connection).has_table("alembic_version")
        assert (
            connection.execute(
                text("SELECT COUNT(*) FROM alembic_version")
            ).scalar_one()
            == 0
        )
        command.upgrade(config, "head")

        class AutogenerationProbe(Base):
            __tablename__ = "dc19_autogeneration_probe"

            id: Mapped[int] = mapped_column(primary_key=True)

        try:
            generated = command.revision(
                config,
                message="metadata registry smoke test",
                autogenerate=True,
                version_path=str(tmp_path),
            )
            assert generated is not None
            revision_text = Path(generated.path).read_text(encoding="utf-8")
            assert "dc19_autogeneration_probe" in revision_text
            assert "user_profiles" in revision_text
            assert "user_profile_roles" in revision_text
            assert "CREATE TABLE auth" not in revision_text
            assert "DROP TABLE auth" not in revision_text
            assert "ALTER TABLE auth" not in revision_text
        finally:
            Base.metadata.remove(AutogenerationProbe.__table__)
    finally:
        connection.close()
        engine.dispose()
