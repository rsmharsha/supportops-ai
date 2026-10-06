"""Check that the Aiven MySQL database is reachable over SSL."""

import ssl
import sys

from sqlalchemy.exc import ArgumentError, OperationalError
from sqlmodel import create_engine, text

from app.config import ConfigError, get_database_url, get_ssl_ca_path


def main() -> int:
    try:
        engine = create_engine(
            get_database_url(),
            connect_args={"ssl": {"ca": str(get_ssl_ca_path())}},
        )
    except ConfigError as error:
        print(f"Config problem: {error}")
        return 1
    except ArgumentError:
        print("DATABASE_URL is not a valid URL. Expected mysql+pymysql://user:password@host:port/database")
        return 1

    print(f"Connecting to {engine.url.render_as_string(hide_password=True)}")

    try:
        with engine.connect() as connection:
            mysql_version = connection.execute(text("SELECT VERSION()")).scalar_one()
            database_name = connection.execute(text("SELECT DATABASE()")).scalar_one()
            ssl_cipher = connection.execute(text("SHOW SESSION STATUS LIKE 'Ssl_cipher'")).one()[1]
    except ssl.SSLError as error:
        print(f"SSL problem, check that DB_SSL_CA_PATH points to the Aiven ca.pem: {error}")
        return 1
    except OperationalError as error:
        print(f"Could not connect to MySQL: {error.orig}")
        return 1
    finally:
        engine.dispose()

    if not ssl_cipher:
        print("Connected, but the connection is not encrypted. Check DB_SSL_CA_PATH.")
        return 1

    print(f"MySQL version: {mysql_version}")
    print(f"Database:      {database_name}")
    print(f"SSL cipher:    {ssl_cipher}")
    print("Connection OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
