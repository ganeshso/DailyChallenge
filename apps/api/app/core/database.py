"""SQLAlchemy engine, session lifecycle, and connectivity helpers."""

import logging
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)
DATABASE_CONNECT_TIMEOUT_SECONDS = 10


class DatabaseConfigurationError(ValueError):
    """Raised when the database URL is missing or is not a PostgreSQL URL."""


@lru_cache(maxsize=4)
def _create_engine(database_url: str) -> Engine:
    """Create and cache an engine without opening a database connection."""
    sqlalchemy_url = _make_postgresql_url(database_url)
    return create_engine(
        sqlalchemy_url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": DATABASE_CONNECT_TIMEOUT_SECONDS},
    )


def _make_postgresql_url(database_url: str) -> URL:
    """Parse and normalize a PostgreSQL URL without exposing parse errors."""
    try:
        url = make_url(database_url)
        if url.get_backend_name() != "postgresql":
            raise ValueError
        return url.set(drivername="postgresql+psycopg")
    except Exception:
        # SQLAlchemy and URL parsing exceptions can contain the supplied URL.
        raise DatabaseConfigurationError(
            "DAILY_CHALLENGE_DATABASE_URL must be a valid PostgreSQL connection URL."
        ) from None


def get_database_url(settings: Settings | None = None) -> URL:
    """Return the validated PostgreSQL URL from application settings."""
    configured_settings = settings or get_settings()
    database_url = configured_settings.database_url
    if database_url is None:
        raise DatabaseConfigurationError(
            "Set DAILY_CHALLENGE_DATABASE_URL to a PostgreSQL connection URL."
        )
    return _make_postgresql_url(database_url.get_secret_value())


def get_database_engine(settings: Settings | None = None) -> Engine:
    """Return the lazily created engine for the configured PostgreSQL URL."""
    configured_settings = settings or get_settings()
    database_url = configured_settings.database_url
    if database_url is None:
        raise DatabaseConfigurationError(
            "Set DAILY_CHALLENGE_DATABASE_URL to a PostgreSQL connection URL."
        )
    return _create_engine(database_url.get_secret_value())


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    """Build the reusable SQLAlchemy session factory for the configured engine."""
    return _get_session_factory(get_database_engine(settings))


@lru_cache(maxsize=4)
def _get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Cache one session factory for each reusable engine."""
    return sessionmaker(
        bind=engine,
        class_=Session,
        expire_on_commit=False,
    )


def get_db_session() -> Generator[Session, None, None]:
    """Yield a request-scoped session and always close it after the request."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def check_database_connectivity(engine: Engine) -> bool:
    """Run a lightweight query and return false for safe connectivity failures."""
    try:
        with engine.connect() as connection:
            return connection.execute(text("SELECT 1")).scalar_one() == 1
    except SQLAlchemyError as exc:
        logger.warning("Database connectivity check failed (%s).", type(exc).__name__)
        return False
