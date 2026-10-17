"""Settings from .env: database URL checks and the CA certificate path."""

import pytest

from app.config import ConfigError, get_database_url, get_ssl_ca_path, get_test_database_url

GOOD_URL = "mysql+pymysql://user:secret@mysql.example.com:12345/supportops_lab"


def test_a_pymysql_url_is_accepted(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", GOOD_URL)
    assert get_database_url() == GOOD_URL


def test_a_missing_database_url_is_reported(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "  ")
    with pytest.raises(ConfigError, match="DATABASE_URL is not set"):
        get_database_url()


def test_the_aiven_service_uri_is_rejected(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "mysql://user:secret@mysql.example.com:12345/supportops_lab")
    with pytest.raises(ConfigError, match="must start with mysql\\+pymysql://"):
        get_database_url()


def test_ssl_mode_in_the_url_is_rejected(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", GOOD_URL + "?ssl-mode=REQUIRED")
    with pytest.raises(ConfigError, match="Remove \\?ssl-mode=REQUIRED from DATABASE_URL"):
        get_database_url()


def test_the_test_database_url_is_optional(monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    assert get_test_database_url() is None


def test_the_test_database_url_gets_the_same_checks(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "mysql://user:secret@mysql.example.com:12345/supportops_test")
    with pytest.raises(ConfigError, match="TEST_DATABASE_URL must start with mysql\\+pymysql://"):
        get_test_database_url()


def test_a_relative_ca_path_is_resolved_from_the_project_root(monkeypatch, tmp_path):
    monkeypatch.setattr("app.config.PROJECT_ROOT", tmp_path)
    (tmp_path / "certs").mkdir()
    (tmp_path / "certs" / "ca.pem").write_text("certificate", encoding="utf-8")
    monkeypatch.setenv("DB_SSL_CA_PATH", "certs/ca.pem")

    assert get_ssl_ca_path() == tmp_path / "certs" / "ca.pem"


def test_a_missing_ca_file_is_reported(monkeypatch, tmp_path):
    monkeypatch.setenv("DB_SSL_CA_PATH", str(tmp_path / "missing.pem"))
    with pytest.raises(ConfigError, match="CA certificate not found"):
        get_ssl_ca_path()
