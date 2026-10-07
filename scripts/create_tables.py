"""Create every SupportOps AI table that does not exist yet, then confirm they are all on the database."""

import sys

from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError
from sqlmodel import SQLModel

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.config import ConfigError
from app.database.engine import get_engine


def main() -> int:
    try:
        engine = get_engine()
    except ConfigError as error:
        print(f"Config problem: {error}")
        return 1

    expected_tables = set(SQLModel.metadata.tables)
    try:
        SQLModel.metadata.create_all(engine)
        existing_tables = set(inspect(engine).get_table_names())
    except OperationalError as error:
        print(f"Database error: {error.orig}")
        return 1
    finally:
        engine.dispose()

    missing_tables = expected_tables - existing_tables
    for table_name in sorted(expected_tables):
        table_status = "MISSING" if table_name in missing_tables else "ok"
        print(f"{table_name:32} {table_status}")

    if missing_tables:
        print(f"{len(missing_tables)} of {len(expected_tables)} tables are missing")
        return 1
    print(f"All {len(expected_tables)} tables exist")
    return 0


if __name__ == "__main__":
    sys.exit(main())
