"""Initial empty schema baseline.

Revision ID: 0001_empty_baseline
Revises:
Create Date: 2026-12-18

"""

from collections.abc import Sequence

revision: str = "0001_empty_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Record the baseline without creating domain tables."""


def downgrade() -> None:
    """Remove only the baseline marker managed by Alembic."""
