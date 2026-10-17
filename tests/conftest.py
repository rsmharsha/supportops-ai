"""Shared test fixtures, and guards that keep every test away from real money, real data and the real log."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from agents import Runner
from sqlalchemy import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app import knowledge_store
from app.logging_setup import LOG_FILE, PRODUCT_LOGGER_NAME, build_file_handler
from app.models.common import utc_now
from simulations.scenario_01_supplier_inactive import ScenarioTimeline, play_scenario
from simulations.seed_data import seed_database
from tests.fakes import FAKED_AGENTS, FakeIndex, default_outputs, fake_embed
from workflow import resolution_workflow


@dataclass
class Incident:
    engine: Engine
    session: Session
    log_file: Path
    timeline: ScenarioTimeline


def log_file_state() -> tuple:
    if not LOG_FILE.exists():
        return (False, 0, 0)
    stat = LOG_FILE.stat()
    return (True, stat.st_size, stat.st_mtime_ns)


@pytest.fixture(autouse=True, scope="session")
def application_log_untouched():
    """Fails the run if any test wrote to logs/application.log. Tests must use a temporary log file."""
    before = log_file_state()
    yield
    assert log_file_state() == before, "A test wrote to logs/application.log; use a temporary log file instead"


@pytest.fixture(autouse=True)
def no_real_ai_or_pinecone(request, monkeypatch):
    """Unless a test is marked live, any real LLM, embedding or Pinecone call fails instead of quietly costing money."""
    if request.node.get_closest_marker("live"):
        return

    def refuse(*args, **kwargs):
        raise RuntimeError("This test called a real LLM, embedding or Pinecone; fake it or mark the test live")

    monkeypatch.setattr(Runner, "run_sync", refuse)
    monkeypatch.setattr(knowledge_store, "get_openai_client", refuse)
    monkeypatch.setattr(knowledge_store, "get_pinecone_client", refuse)


@contextmanager
def product_log_to(log_file: Path) -> Iterator[None]:
    """Send the product services' log lines to the given file for the duration of a test."""
    product_logger = logging.getLogger(PRODUCT_LOGGER_NAME)
    file_handler = build_file_handler(log_file)
    previous_level = product_logger.level
    product_logger.addHandler(file_handler)
    product_logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        product_logger.removeHandler(file_handler)
        file_handler.close()
        product_logger.setLevel(previous_level)


def create_sqlite_engine() -> Engine:
    # StaticPool keeps one shared connection, so sessions opened by agent tools in other threads see the same data.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture
def temporary_log(tmp_path) -> Iterator[Path]:
    """A temporary application log that the product services write to during the test."""
    log_file = tmp_path / "application.log"
    with product_log_to(log_file):
        yield log_file


@pytest.fixture
def incident(tmp_path):
    """Scenario 01 played on in-memory SQLite, with the application log written to a temporary file."""
    log_file = tmp_path / "application.log"
    engine = create_sqlite_engine()
    with product_log_to(log_file), Session(engine) as session:
        seed_database(session, utc_now())
        timeline = play_scenario(session, pause_seconds=0)
        yield Incident(engine=engine, session=session, log_file=log_file, timeline=timeline)


@pytest.fixture
def fake_agents(monkeypatch):
    """Replace every agent with a fake that records its arguments. Tests change `outputs` before running."""
    calls = {}
    outputs = default_outputs()

    def make_fake(name):
        def fake(*args):
            calls[name] = args
            if isinstance(outputs[name], BaseException):
                raise outputs[name]
            return outputs[name]

        return fake

    for module, function_name, name in FAKED_AGENTS:
        monkeypatch.setattr(module, function_name, make_fake(name))

    # Resolving an incident indexes it, so Pinecone and the embeddings are faked too.
    knowledge_index = FakeIndex()
    monkeypatch.setattr(resolution_workflow, "embed_texts", fake_embed)
    monkeypatch.setattr(resolution_workflow, "get_knowledge_index", lambda: knowledge_index)
    return {"calls": calls, "outputs": outputs, "index": knowledge_index}
