"""Shared test fixtures."""

import logging
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.logging_setup import PRODUCT_LOGGER_NAME, build_file_handler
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


@pytest.fixture
def incident(tmp_path):
    """Scenario 01 played on in-memory SQLite, with the application log written to a temporary file."""
    log_file = tmp_path / "application.log"
    product_logger = logging.getLogger(PRODUCT_LOGGER_NAME)
    file_handler = build_file_handler(log_file)
    previous_level = product_logger.level
    product_logger.addHandler(file_handler)
    product_logger.setLevel(logging.INFO)

    # StaticPool keeps one shared connection, so sessions opened by agent tools in other threads see the same data.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, utc_now())
        timeline = play_scenario(session, pause_seconds=0)
        yield Incident(engine=engine, session=session, log_file=log_file, timeline=timeline)

    product_logger.removeHandler(file_handler)
    file_handler.close()
    product_logger.setLevel(previous_level)


@pytest.fixture
def fake_agents(monkeypatch):
    """Replace every agent with a fake that records its arguments. Tests change `outputs` before running."""
    calls = {}
    outputs = default_outputs()

    def make_fake(name):
        def fake(*args):
            calls[name] = args
            if isinstance(outputs[name], Exception):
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
