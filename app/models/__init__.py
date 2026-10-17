"""Importing this package registers every table on SQLModel.metadata."""

from app.models import business, configuration, support

__all__ = ["business", "configuration", "support"]
