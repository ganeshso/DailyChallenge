"""Configure Alembic from application settings and registered model metadata."""

from logging.config import fileConfig

from sqlalchemy.engine import Connection

from alembic import context
from app.core.config import get_settings
from app.core.database import get_database_engine, get_database_url
from app.db import model_registry
from app.db.alembic_filters import make_include_name

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = model_registry.metadata
include_name = make_include_name(target_metadata)


def run_migrations_offline() -> None:
    """Render migration SQL using the application URL without connecting."""
    settings = get_settings()
    context.configure(
        url=get_database_url(settings),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_schemas=True,
        include_name=include_name,
    )

    with context.begin_transaction():
        context.run_migrations()


def _run_migrations_on_connection(connection: Connection) -> None:
    """Run migrations on a provided connection and shared model metadata."""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_schemas=True,
        include_name=include_name,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations using the engine already configured by the API."""
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_migrations_on_connection(connection)
        return

    engine = get_database_engine(get_settings())
    with engine.connect() as connection:
        _run_migrations_on_connection(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
