"""Shared access to OpenAI embeddings and the Pinecone knowledge index."""

import time
from functools import lru_cache

from openai import OpenAI
from pinecone import Pinecone, ServerlessSpec
from pinecone.index import Index

from app.config import get_embedding_model, get_openai_api_key, get_pinecone_api_key, get_pinecone_index_name

DOCS_NAMESPACE = "docs"
RESOLVED_INCIDENTS_NAMESPACE = "resolved_incidents"
INDEX_READY_TIMEOUT_SECONDS = 120


class VectorCountTimeoutError(Exception):
    """Raised when uploaded vectors do not show up in the index in time."""


@lru_cache
def get_openai_client() -> OpenAI:
    return OpenAI(api_key=get_openai_api_key())


@lru_cache
def get_pinecone_client() -> Pinecone:
    return Pinecone(api_key=get_pinecone_api_key())


def embed_texts(texts: list[str]) -> list[list[float]]:
    """One embedding per text, in the same order."""
    response = get_openai_client().embeddings.create(input=texts, model=get_embedding_model())
    return [item.embedding for item in response.data]


def knowledge_index_exists() -> bool:
    return get_pinecone_client().has_index(get_pinecone_index_name())


def create_knowledge_index(dimension: int) -> None:
    get_pinecone_client().create_index(
        name=get_pinecone_index_name(),
        dimension=dimension,
        metric="cosine",
        spec=ServerlessSpec(cloud="aws", region="us-east-1"),
        timeout=INDEX_READY_TIMEOUT_SECONDS,
    )


def get_knowledge_index_dimension() -> int:
    return get_pinecone_client().describe_index(get_pinecone_index_name()).dimension


def get_knowledge_index() -> Index:
    return get_pinecone_client().Index(name=get_pinecone_index_name())


def namespace_vector_count(index: Index, namespace: str) -> int:
    summary = index.describe_index_stats().namespaces.get(namespace)
    return summary.vector_count if summary else 0


def clear_namespace(index: Index, namespace: str) -> None:
    # Deleting from a namespace that does not exist yet is an error in Pinecone, so check first.
    if namespace_vector_count(index, namespace) > 0:
        index.delete(delete_all=True, namespace=namespace)


def wait_for_vector_count(
    index: Index, namespace: str, expected_count: int, timeout_seconds: float = 60, poll_seconds: float = 2
) -> None:
    """Wait until the namespace holds the expected number of vectors. New vectors take a few seconds to appear."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        current_count = namespace_vector_count(index, namespace)
        if current_count == expected_count:
            return
        if time.monotonic() >= deadline:
            raise VectorCountTimeoutError(
                f"Namespace '{namespace}' has {current_count} vectors after {timeout_seconds}s, "
                f"expected {expected_count}."
            )
        time.sleep(poll_seconds)
