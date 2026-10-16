from typing import Literal

from pydantic import BaseModel

from app.knowledge_store import DOCS_NAMESPACE, RESOLVED_INCIDENTS_NAMESPACE, embed_texts, get_knowledge_index
from tools.common import ToolError

SEARCHED_NAMESPACES = [DOCS_NAMESPACE, RESOLVED_INCIDENTS_NAMESPACE]
MAX_TOP_K = 20


class KnowledgeHit(BaseModel):
    chunk_id: str
    namespace: str
    score: float
    doc_type: str
    source: str
    title: str
    section: str
    text: str
    incident_number: str | None = None
    # Who the past incident happened to. Other customers' incidents may guide the investigation,
    # but must never reach anything customer-facing.
    incident_customer_id: int | None = None
    same_customer: bool | None = None


def search_knowledge(
    customer_id: int,
    query: str,
    top_k: int = 5,
    doc_type: Literal["internal_doc", "past_incident"] | None = None,
    exclude_incident_uid: str | None = None,
) -> list[KnowledgeHit]:
    """Search internal docs and past incidents by meaning. Returns the best matches, best first.

    exclude_incident_uid leaves out the incident being investigated, so it never finds itself.
    """
    if not query.strip():
        raise ToolError("query must not be empty")
    if not 1 <= top_k <= MAX_TOP_K:
        raise ToolError(f"top_k must be between 1 and {MAX_TOP_K}")

    [query_vector] = embed_texts([query])
    index = get_knowledge_index()
    metadata_filter = {"doc_type": {"$eq": doc_type}} if doc_type else None

    hits = []
    for namespace in SEARCHED_NAMESPACES:
        response = index.query(
            vector=query_vector, top_k=top_k, namespace=namespace, filter=metadata_filter, include_metadata=True
        )
        hits.extend(
            make_hit(match, namespace, customer_id)
            for match in response.matches
            if exclude_incident_uid is None or match.metadata.get("incident_uid") != exclude_incident_uid
        )
    hits.sort(key=lambda hit: hit.score, reverse=True)
    return hits[:top_k]


def make_hit(match, namespace: str, customer_id: int) -> KnowledgeHit:
    metadata = match.metadata
    # Pinecone returns every number as a float, so the customer ID comes back as 102.0.
    incident_customer_id = int(metadata["customer_id"]) if "customer_id" in metadata else None
    return KnowledgeHit(
        chunk_id=match.id,
        namespace=namespace,
        score=match.score,
        doc_type=metadata["doc_type"],
        source=metadata["source"],
        title=metadata["title"],
        section=metadata["section"],
        text=metadata["text"],
        incident_number=metadata.get("incident_number"),
        incident_customer_id=incident_customer_id,
        same_customer=incident_customer_id == customer_id if incident_customer_id is not None else None,
    )
