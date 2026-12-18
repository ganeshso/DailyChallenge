"""Tests for the model registry and Alembic migration foundation."""

import os
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import get_database_url
from app.db import model_registry
from app.db.base import Base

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


def test_alembic_configuration_has_no_database_url() -> None:
    """The INI contains script and logging setup but no URL placeholder or secret."""
    config = alembic_config()
    script = ScriptDirectory.from_config(config)

    assert Path(script.dir).resolve() == (API_ROOT / "alembic").resolve()
    assert config.get_main_option("sqlalchemy.url") is None
    baseline = script.get_revision("0001_empty_baseline")
    assert baseline is not None
    assert baseline.down_revision is None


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
        assert "offline%secret" not in upgrade_capture.out + upgrade_capture.err
        assert "db.example.test" not in upgrade_capture.out + upgrade_capture.err

        command.downgrade(alembic_config(), "head:base", sql=True)
        downgrade_capture = capsys.readouterr()
        downgrade_sql = downgrade_capture.out
        assert "DELETE FROM alembic_version" in downgrade_sql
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
    config.set_main_option(
        "version_locations",
        os.pathsep.join([str(API_ROOT / "alembic" / "versions"), str(tmp_path)]),
    )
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
        finally:
            Base.metadata.remove(AutogenerationProbe.__table__)
    finally:
        connection.close()
        engine.dispose()
