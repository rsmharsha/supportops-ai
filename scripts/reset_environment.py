"""Drop every table, recreate the schema and load healthy seed data. Only runs against supportops_lab."""

import sys

from pinecone.exceptions import PineconeException
from sqlalchemy import Engine, MetaData, func, select
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.config import ConfigError
from app.database.engine import get_engine
from app.knowledge_store import (
    RESOLVED_INCIDENTS_NAMESPACE,
    clear_namespace,
    get_knowledge_index,
    knowledge_index_exists,
)
from app.logging_setup import LOG_FILE
from app.models.common import utc_now
from simulations.seed_data import seed_database

LAB_DATABASE_NAME = "supportops_lab"


class UnsafeResetError(Exception):
    """Raised when the reset would run against a database other than the lab database."""


def drop_all_tables(engine: Engine) -> None:
    # Read the tables from the database rather than the models, so tables from an older schema are dropped too.
    existing_tables = MetaData()
    existing_tables.reflect(engine)
    existing_tables.drop_all(engine)


def reset_environment(engine: Engine, clear_learned_incidents: bool = True) -> str:
    """Reset MySQL, the log and the resolved incidents in Pinecone. Returns what happened to Pinecone.

    clear_learned_incidents=False keeps earlier resolutions, so a new run can show the system learned from them.
    """
    if engine.url.database != LAB_DATABASE_NAME:
        raise UnsafeResetError(
            f"Refusing to reset database '{engine.url.database}'. Reset only runs against '{LAB_DATABASE_NAME}'."
        )
    drop_all_tables(engine)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, utc_now())
    clear_application_log()
    if not clear_learned_incidents:
        return "kept, earlier resolutions stay searchable"
    return clear_resolved_incidents()


def clear_application_log() -> None:
    # Old lines would describe data that no longer exists, so the log starts empty with the new seed data.
    if LOG_FILE.exists():
        LOG_FILE.write_text("", encoding="utf-8")


def clear_resolved_incidents() -> str:
    # Otherwise a new Scenario 01 run would find the INC-1001 resolved in a previous demo.
    try:
        if not knowledge_index_exists():
            return "skipped, the knowledge index does not exist yet"
        clear_namespace(get_knowledge_index(), RESOLVED_INCIDENTS_NAMESPACE)
    except ConfigError:
        # Without Pinecone settings nothing can have been written there, so there is nothing to clear.
        return "skipped, Pinecone is not configured in .env"
    return "cleared"


def print_row_counts(engine: Engine) -> None:
    with Session(engine) as session:
        for table in SQLModel.metadata.sorted_tables:
            row_count = session.scalar(select(func.count()).select_from(table))
            print(f"{table.name:32} {row_count}")


def main() -> int:
    try:
        engine = get_engine()
    except ConfigError as error:
        print(f"Config problem: {error}")
        return 1

    try:
        pinecone_status = reset_environment(engine)
        print_row_counts(engine)
    except UnsafeResetError as error:
        print(error)
        return 1
    except OperationalError as error:
        print(f"Database error: {error.orig}")
        return 1
    except PineconeException as error:
        print(f"Pinecone error while clearing resolved incidents: {error}")
        return 1
    finally:
        engine.dispose()

    print(f"Pinecone '{RESOLVED_INCIDENTS_NAMESPACE}' namespace: {pinecone_status}")
    print("Reset complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
