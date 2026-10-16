"""Knowledge base chunking, indexing and search. Pinecone and OpenAI are replaced by fakes, so no keys are needed."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app import knowledge_store
from app.services.replenishment_service import ReplenishmentCode
from scripts import index_knowledge
from scripts.index_knowledge import (
    KNOWLEDGE_DIR,
    KnowledgeIndexError,
    build_chunks,
    load_knowledge_chunks,
    split_front_matter,
    split_sections,
)
from simulations.seed_data import CUSTOMERS
from tests.fakes import FakeIndex, fake_embed
from tools import knowledge_tools
from tools.common import ToolError
from tools.knowledge_tools import search_knowledge


def make_match(chunk_id, score, **metadata):
    base = {"doc_type": "internal_doc", "source": "doc.md", "title": "Title", "section": "Section", "text": "Text"}
    return SimpleNamespace(id=chunk_id, score=score, metadata={**base, **metadata})


def test_front_matter_is_read_and_removed():
    header, body = split_front_matter("---\nincident_number: INC-0907\ncustomer_id: 102\n---\n# Title\n")
    assert header == {"incident_number": "INC-0907", "customer_id": "102"}
    assert body.strip() == "# Title"


def test_unclosed_front_matter_is_an_error():
    with pytest.raises(KnowledgeIndexError):
        split_front_matter("---\ncustomer_id: 102\n# Title\n")


def test_sections_split_on_level_two_headings():
    title, sections = split_sections("# Guide\nIntro line.\n## First\nOne.\n## Second\nTwo.\n")
    assert title == "Guide"
    assert sections == [("Overview", "Intro line."), ("First", "One."), ("Second", "Two.")]


def test_internal_doc_chunks_have_fixed_ids_and_metadata():
    chunks = build_chunks(KNOWLEDGE_DIR / "supplier_eligibility.md", KNOWLEDGE_DIR)

    by_id = {chunk.chunk_id: chunk for chunk in chunks}
    chunk = by_id["supplier_eligibility.md#reactivating-a-supplier"]
    assert chunk.metadata["doc_type"] == "internal_doc"
    assert chunk.metadata["section"] == "Reactivating a supplier"
    assert chunk.text.startswith("Supplier Eligibility\nReactivating a supplier")
    assert "customer_id" not in chunk.metadata


def test_past_incident_chunks_carry_the_customer_only_in_metadata():
    chunks = build_chunks(KNOWLEDGE_DIR / "past_incidents" / "INC-0907.md", KNOWLEDGE_DIR)

    assert {chunk.metadata["doc_type"] for chunk in chunks} == {"past_incident"}
    assert {chunk.metadata["customer_id"] for chunk in chunks} == {102}
    assert {chunk.metadata["incident_number"] for chunk in chunks} == {"INC-0907"}
    assert chunks[0].chunk_id.startswith("past_incidents/INC-0907.md#")


def test_past_incident_text_never_names_a_customer():
    customer_words = [name for _, code, name, _ in CUSTOMERS] + [code for _, code, _, _ in CUSTOMERS]
    for incident_file in (KNOWLEDGE_DIR / "past_incidents").glob("*.md"):
        _, body = split_front_matter(incident_file.read_text(encoding="utf-8"))
        for word in customer_words:
            assert word.lower() not in body.lower(), f"{incident_file.name} mentions {word}"


def test_inc_0907_confirms_intent_before_reactivating():
    _, body = split_front_matter((KNOWLEDGE_DIR / "past_incidents" / "INC-0907.md").read_text(encoding="utf-8"))
    _, sections = split_sections(body)
    resolution = dict(sections)["Resolution"]
    assert resolution.index("confirm") < resolution.index("is_active")
    assert "alternative active supplier" in resolution


def test_whole_knowledge_base_has_unique_ids():
    chunks = load_knowledge_chunks()
    assert len(chunks) > 20
    assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)


def test_troubleshooting_covers_every_log_code():
    troubleshooting = (KNOWLEDGE_DIR / "troubleshooting.md").read_text(encoding="utf-8")
    missing = [code.value for code in ReplenishmentCode if code.value not in troubleshooting]
    assert missing == []


def test_rebuild_creates_index_with_detected_dimension(monkeypatch):
    fake_index = FakeIndex()
    created = []
    monkeypatch.setattr(index_knowledge, "embed_texts", fake_embed)
    monkeypatch.setattr(index_knowledge, "knowledge_index_exists", lambda: False)
    monkeypatch.setattr(index_knowledge, "create_knowledge_index", created.append)
    monkeypatch.setattr(index_knowledge, "get_knowledge_index", lambda: fake_index)
    chunks = load_knowledge_chunks()

    index_knowledge.rebuild_docs_namespace(chunks)

    assert created == [3]
    [(namespace, vectors)] = fake_index.upserts
    assert namespace == "docs"
    assert len(vectors) == len(chunks)


def test_rebuild_only_clears_the_docs_namespace(monkeypatch):
    fake_index = FakeIndex(vector_counts={"docs": 5, "resolved_incidents": 2})
    monkeypatch.setattr(index_knowledge, "embed_texts", fake_embed)
    monkeypatch.setattr(index_knowledge, "knowledge_index_exists", lambda: True)
    monkeypatch.setattr(index_knowledge, "get_knowledge_index_dimension", lambda: 3)
    monkeypatch.setattr(index_knowledge, "get_knowledge_index", lambda: fake_index)

    index_knowledge.rebuild_docs_namespace(load_knowledge_chunks())

    assert fake_index.deleted_namespaces == ["docs"]
    assert fake_index.vector_counts["resolved_incidents"] == 2


def test_rebuild_refuses_an_index_with_another_dimension(monkeypatch):
    monkeypatch.setattr(index_knowledge, "embed_texts", fake_embed)
    monkeypatch.setattr(index_knowledge, "knowledge_index_exists", lambda: True)
    monkeypatch.setattr(index_knowledge, "get_knowledge_index_dimension", lambda: 1536)

    with pytest.raises(KnowledgeIndexError, match="1536"):
        index_knowledge.rebuild_docs_namespace(load_knowledge_chunks())


def test_clear_namespace_skips_an_empty_namespace():
    fake_index = FakeIndex(vector_counts={})
    knowledge_store.clear_namespace(fake_index, "resolved_incidents")
    assert fake_index.deleted_namespaces == []


def test_wait_for_vector_count_times_out():
    with pytest.raises(knowledge_store.VectorCountTimeoutError, match="expected 5"):
        knowledge_store.wait_for_vector_count(FakeIndex(vector_counts={"docs": 3}), "docs", 5, timeout_seconds=0)


def test_search_merges_namespaces_and_marks_the_customer(monkeypatch):
    fake_index = FakeIndex(
        matches_by_namespace={
            "docs": [
                make_match("supplier_eligibility.md#the-rule", 0.82),
                make_match(
                    "past_incidents/INC-0907.md#root-cause",
                    0.91,
                    doc_type="past_incident",
                    incident_number="INC-0907",
                    customer_id=102.0,
                ),
            ],
            "resolved_incidents": [
                make_match(
                    "INC-0999#summary", 0.87, doc_type="past_incident", incident_number="INC-0999", customer_id=101.0
                )
            ],
        }
    )
    monkeypatch.setattr(knowledge_tools, "embed_texts", fake_embed)
    monkeypatch.setattr(knowledge_tools, "get_knowledge_index", lambda: fake_index)

    hits = search_knowledge(101, "supplier inactive after import", top_k=3)

    assert [hit.chunk_id for hit in hits] == [
        "past_incidents/INC-0907.md#root-cause",
        "INC-0999#summary",
        "supplier_eligibility.md#the-rule",
    ]
    assert [hit.namespace for hit in hits] == ["docs", "resolved_incidents", "docs"]
    assert (hits[0].incident_customer_id, hits[0].same_customer) == (102, False)
    assert (hits[1].incident_customer_id, hits[1].same_customer) == (101, True)
    assert (hits[2].incident_customer_id, hits[2].same_customer) == (None, None)
    assert {query["namespace"] for query in fake_index.queries} == {"docs", "resolved_incidents"}


def test_search_passes_the_doc_type_filter(monkeypatch):
    fake_index = FakeIndex()
    monkeypatch.setattr(knowledge_tools, "embed_texts", fake_embed)
    monkeypatch.setattr(knowledge_tools, "get_knowledge_index", lambda: fake_index)

    search_knowledge(101, "forecast missing", doc_type="past_incident")

    assert all(query["filter"] == {"doc_type": {"$eq": "past_incident"}} for query in fake_index.queries)


def test_search_rejects_bad_input():
    with pytest.raises(ToolError, match="empty"):
        search_knowledge(101, "   ")
    with pytest.raises(ToolError, match="top_k"):
        search_knowledge(101, "supplier", top_k=0)


def test_search_never_returns_the_incident_being_investigated(monkeypatch):
    # The earlier INC-1001 and the current one share a number but not an incident_uid.
    earlier = make_match(
        "INC-1001-20261016T194716Z",
        0.93,
        doc_type="past_incident",
        incident_number="INC-1001",
        incident_uid="INC-1001-20261016T194611Z",
        customer_id=101.0,
    )
    current = make_match(
        "INC-1001-20261017T090000Z",
        0.99,
        doc_type="past_incident",
        incident_number="INC-1001",
        incident_uid="INC-1001-20261017T085900Z",
        customer_id=101.0,
    )
    fake_index = FakeIndex(matches_by_namespace={"resolved_incidents": [earlier, current]})
    monkeypatch.setattr(knowledge_tools, "embed_texts", fake_embed)
    monkeypatch.setattr(knowledge_tools, "get_knowledge_index", lambda: fake_index)

    hits = search_knowledge(101, "supplier inactive", exclude_incident_uid="INC-1001-20261017T085900Z")

    assert [hit.chunk_id for hit in hits] == ["INC-1001-20261016T194716Z"]
    assert hits[0].same_customer is True


def test_make_incident_uid_tells_repeated_numbers_apart():
    first = knowledge_store.make_incident_uid("INC-1001", datetime(2026, 10, 16, 19, 46, 11, tzinfo=UTC))
    second = knowledge_store.make_incident_uid("INC-1001", datetime(2026, 10, 17, 8, 59, 0, tzinfo=UTC))
    assert first == "INC-1001-20261016T194611Z"
    assert first != second

