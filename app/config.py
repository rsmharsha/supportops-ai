import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(PROJECT_ROOT / ".env")


class ConfigError(Exception):
    """Raised when a required setting is missing or points to something that does not exist."""


def get_required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is not set. Copy .env.example to .env and fill it in.")
    return value


def check_mysql_url(setting_name: str, database_url: str) -> str:
    # Aiven's Service URI starts with mysql://, which makes SQLAlchemy look for the MySQLdb driver instead of PyMySQL.
    if not database_url.startswith("mysql+pymysql://"):
        raise ConfigError(
            f"{setting_name} must start with mysql+pymysql:// (Aiven's Service URI starts with mysql://)."
        )
    # PyMySQL rejects Aiven's ssl-mode option. SSL is configured through DB_SSL_CA_PATH instead.
    if "ssl-mode" in database_url:
        raise ConfigError(f"Remove ?ssl-mode=REQUIRED from {setting_name}. SSL is set up through DB_SSL_CA_PATH.")
    return database_url


def get_database_url() -> str:
    return check_mysql_url("DATABASE_URL", get_required_env("DATABASE_URL"))


def get_test_database_url() -> str | None:
    """Optional: a separate database for the end-to-end test on real MySQL. None when not set."""
    test_database_url = os.getenv("TEST_DATABASE_URL", "").strip()
    return check_mysql_url("TEST_DATABASE_URL", test_database_url) if test_database_url else None


def get_ssl_ca_path() -> Path:
    ca_path = Path(get_required_env("DB_SSL_CA_PATH"))
    # Resolve relative paths from the project root so scripts work no matter where they are run from.
    if not ca_path.is_absolute():
        ca_path = PROJECT_ROOT / ca_path
    if not ca_path.is_file():
        raise ConfigError(f"CA certificate not found at {ca_path}. Download ca.pem from the Aiven console.")
    return ca_path


def get_openai_api_key() -> str:
    return get_required_env("OPENAI_API_KEY")


def get_embedding_model() -> str:
    return get_required_env("OPENAI_EMBEDDING_MODEL")


def get_agent_model() -> str:
    """The chat model every agent uses. The Agents SDK reads OPENAI_API_KEY from the environment itself."""
    return get_required_env("OPENAI_MODEL")


def get_pinecone_api_key() -> str:
    return get_required_env("PINECONE_API_KEY")


def get_pinecone_index_name() -> str:
    return get_required_env("PINECONE_INDEX_NAME")
