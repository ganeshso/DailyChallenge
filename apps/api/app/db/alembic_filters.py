"""Filters for comparing only application-managed default-schema tables."""

from collections.abc import Callable
from typing import Any


def make_include_name(
    metadata: Any, default_schema: str = "public"
) -> Callable[[str | None, str, dict[str, Any]], bool]:
    """Build an Alembic filter for registered app tables in the default schema.

    PostgreSQL may represent its default schema as either ``None`` or its
    concrete name. External schemas and unregistered objects in ``public`` are
    excluded before Alembic reflects them. Registered metadata tables remain
    fully compared, including their columns, indexes, constraints and FKs.
    """
    managed_tables = {
        (None if table.schema == default_schema else table.schema, table.name)
        for table in metadata.tables.values()
    }

    def include_name(
        name: str | None, type_: str, parent_names: dict[str, Any]
    ) -> bool:
        if type_ == "schema":
            return name in (None, default_schema)
        if type_ == "table":
            schema = parent_names.get("schema_name")
            normalized_schema = None if schema == default_schema else schema
            return (normalized_schema, name) in managed_tables
        return True

    return include_name
