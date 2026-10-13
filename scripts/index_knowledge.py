"""Split the knowledge base into sections, embed them, and rebuild the "docs" namespace in Pinecone."""

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from openai import OpenAIError
from pinecone.exceptions import PineconeException

from app.config import PROJECT_ROOT, ConfigError, get_pinecone_index_name
from app.knowledge_store import (
    DOCS_NAMESPACE,
    VectorCountTimeoutError,
    clear_namespace,
    create_knowledge_index,
    embed_texts,
    get_knowledge_index,
    get_knowledge_index_dimension,
    knowledge_index_exists,
    wait_for_vector_count,
)

KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge_base"


class KnowledgeIndexError(Exception):
    """Raised when the knowledge base or the existing index cannot be used as they are."""


@dataclass
class KnowledgeChunk:
    chunk_id: str
    text: str
    metadata: dict


def split_front_matter(file_text: str) -> tuple[dict[str, str], str]:
    """Read the optional header between two '---' lines at the top of a file."""
    lines = file_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, file_text
    try:
        end = lines.index("---", 1)
    except ValueError as error:
        raise KnowledgeIndexError("Header starts with '---' but is never closed") from error
    header = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        header[key.strip()] = value.strip()
    return header, "\n".join(lines[end + 1 :])


def split_sections(body: str) -> tuple[str, list[tuple[str, str]]]:
    """Return the '# ' title and a (heading, text) pair for every '## ' section."""
    title = ""
    sections = []
    heading = "Overview"
    section_lines: list[str] = []
    for line in body.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            if "".join(section_lines).strip():
                sections.append((heading, "\n".join(section_lines).strip()))
            heading = line[3:].strip()
            section_lines = []
        else:
            section_lines.append(line)
    if "".join(section_lines).strip():
        sections.append((heading, "\n".join(section_lines).strip()))
    return title, sections


def slugify(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def build_chunks(file_path: Path, knowledge_dir: Path) -> list[KnowledgeChunk]:
    source = file_path.relative_to(knowledge_dir).as_posix()
    header, body = split_front_matter(file_path.read_text(encoding="utf-8"))
    title, sections = split_sections(body)

    base_metadata: dict = {"source": source, "title": title}
    if "incident_number" in header:
        base_metadata |= {
            "doc_type": "past_incident",
            "incident_number": header["incident_number"],
            "customer_id": int(header["customer_id"]),
            "resolved_at": header["resolved_at"],
        }
    else:
        base_metadata["doc_type"] = "internal_doc"

    chunks = []
    for heading, section_text in sections:
        # The title and heading are part of the embedded text, so a section still makes sense on its own.
        chunk_text = f"{title}\n{heading}\n\n{section_text}"
        chunks.append(
            KnowledgeChunk(
                chunk_id=f"{source}#{slugify(heading)}",
                text=chunk_text,
                metadata={**base_metadata, "section": heading, "text": chunk_text},
            )
        )
    return chunks


def load_knowledge_chunks(knowledge_dir: Path = KNOWLEDGE_DIR) -> list[KnowledgeChunk]:
    chunks = []
    for file_path in sorted(knowledge_dir.rglob("*.md")):
        chunks.extend(build_chunks(file_path, knowledge_dir))
    chunk_ids = [chunk.chunk_id for chunk in chunks]
    duplicate_ids = sorted({chunk_id for chunk_id in chunk_ids if chunk_ids.count(chunk_id) > 1})
    if duplicate_ids:
        raise KnowledgeIndexError(f"Two sections share a heading, so their IDs collide: {duplicate_ids}")
    return chunks


def rebuild_docs_namespace(chunks: list[KnowledgeChunk]) -> None:
    vectors = embed_texts([chunk.text for chunk in chunks])
    dimension = len(vectors[0])
    if not knowledge_index_exists():
        create_knowledge_index(dimension)
    elif get_knowledge_index_dimension() != dimension:
        raise KnowledgeIndexError(
            f"The index stores {get_knowledge_index_dimension()} numbers per vector but the embedding model "
            f"gives {dimension}. Use a new PINECONE_INDEX_NAME or switch back to the original model."
        )

    index = get_knowledge_index()
    clear_namespace(index, DOCS_NAMESPACE)
    wait_for_vector_count(index, DOCS_NAMESPACE, 0)
    index.upsert(
        vectors=[
            {"id": chunk.chunk_id, "values": vector, "metadata": chunk.metadata}
            for chunk, vector in zip(chunks, vectors)
        ],
        namespace=DOCS_NAMESPACE,
        show_progress=False,
    )
    wait_for_vector_count(index, DOCS_NAMESPACE, len(chunks))


def main() -> int:
    try:
        chunks = load_knowledge_chunks()
        rebuild_docs_namespace(chunks)
    except (ConfigError, KnowledgeIndexError, VectorCountTimeoutError) as error:
        print(error)
        return 1
    except OpenAIError as error:
        print(f"OpenAI error: {error}")
        return 1
    except PineconeException as error:
        print(f"Pinecone error: {error}")
        return 1

    file_count = len({chunk.metadata["source"] for chunk in chunks})
    print(
        f"Indexed {len(chunks)} sections from {file_count} files "
        f"into namespace '{DOCS_NAMESPACE}' of index '{get_pinecone_index_name()}'"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
