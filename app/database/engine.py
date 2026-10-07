from functools import lru_cache

from sqlalchemy import Engine
from sqlmodel import create_engine

from app.config import get_database_url, get_ssl_ca_path


@lru_cache
def get_engine() -> Engine:
    """The one engine for this process, using SSL that verifies the Aiven server certificate."""
    return create_engine(
        get_database_url(),
        connect_args={"ssl": {"ca": str(get_ssl_ca_path())}},
        # Aiven closes idle connections, so check a pooled connection is alive before reusing it.
        pool_pre_ping=True,
    )
