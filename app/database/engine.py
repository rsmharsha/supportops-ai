from sqlalchemy import Engine
from sqlmodel import create_engine

from app.config import get_database_url, get_ssl_ca_path


def get_engine() -> Engine:
    """Create an engine for the Aiven MySQL database that verifies the server certificate."""
    return create_engine(
        get_database_url(),
        connect_args={"ssl": {"ca": str(get_ssl_ca_path())}},
    )
