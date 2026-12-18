"""Declarative base shared by feature-owned SQLAlchemy models."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class whose metadata collects registered application models."""
