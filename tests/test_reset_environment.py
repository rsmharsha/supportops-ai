"""The reset: refuses any database but the lab, rebuilds the seed data, empties the log and handles Pinecone."""

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import ConfigError
from app.models.common import utc_now
from app.models.support import SupportTicket
from scripts import reset_environment as reset_module
from scripts.reset_environment import UnsafeResetError, reset_environment
from simulations.seed_data import seed_database
from tests.fakes import FakeIndex


def create_file_engine(database_file):
    engine = create_engine(f"sqlite:///{database_file}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, utc_now())
        session.add(SupportTicket(ticket_id="TKT-1001", customer_id=101, subject="Old ticket", description="Old"))
        session.commit()
    return engine


def ticket_count(engine) -> int:
    with Session(engine) as session:
        return len(session.exec(select(SupportTicket)).all())


@pytest.fixture
def lab_engine(tmp_path, monkeypatch):
    """A SQLite file treated as the lab database, with a temporary log, so the reset can run for real."""
    engine = create_file_engine(tmp_path / "lab.db")
    monkeypatch.setattr(reset_module, "LAB_DATABASE_NAME", engine.url.database)
    log_file = tmp_path / "application.log"
    log_file.write_text("2026-10-07 10:00:01 INFO service=ReplenishmentService code=RUN_STARTED\n", encoding="utf-8")
    monkeypatch.setattr(reset_module, "LOG_FILE", log_file)
    yield engine
    engine.dispose()


def test_reset_refuses_any_database_but_the_lab(tmp_path):
    engine = create_file_engine(tmp_path / "supportops_demo.db")

    with pytest.raises(UnsafeResetError, match="Reset only runs against 'supportops_lab'"):
        reset_environment(engine)

    assert ticket_count(engine) == 1
    engine.dispose()


def test_reset_rebuilds_healthy_data_and_empties_the_log(lab_engine):
    reset_environment(lab_engine, clear_learned_incidents=False)

    assert ticket_count(lab_engine) == 0
    assert reset_module.LOG_FILE.read_text(encoding="utf-8") == ""


def test_keeping_learned_incidents_leaves_pinecone_alone(lab_engine):
    # The autouse guard in conftest fails the test if Pinecone is touched.
    assert reset_environment(lab_engine, clear_learned_incidents=False) == "kept, earlier resolutions stay searchable"


def test_reset_clears_only_the_resolved_incidents_namespace(lab_engine, monkeypatch):
    knowledge_index = FakeIndex(vector_counts={"docs": 38, "resolved_incidents": 1})
    monkeypatch.setattr(reset_module, "knowledge_index_exists", lambda: True)
    monkeypatch.setattr(reset_module, "get_knowledge_index", lambda: knowledge_index)

    assert reset_environment(lab_engine) == "cleared"
    assert knowledge_index.deleted_namespaces == ["resolved_incidents"]
    assert knowledge_index.vector_counts["docs"] == 38


def test_reset_without_pinecone_settings_skips_pinecone(lab_engine, monkeypatch):
    def missing_settings():
        raise ConfigError("PINECONE_API_KEY is not set")

    monkeypatch.setattr(reset_module, "knowledge_index_exists", missing_settings)

    assert reset_environment(lab_engine) == "skipped, Pinecone is not configured in .env"
