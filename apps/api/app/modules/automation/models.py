"""Durable fairness cursors for bounded automation candidate scans."""

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AutomationStageCursor(Base):
    """Last candidate key examined by one bounded lifecycle stage."""

    __tablename__ = "automation_stage_cursors"

    stage_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_candidate_id: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
