import json
from functools import lru_cache
from pathlib import Path

from llama_index.core import Document, VectorStoreIndex
from llama_index.embeddings.huggingface import HuggingFaceEmbedding

from app.services.document_registry import retrieval_documents
from app.services.vector_store import INDEX_WRITE_LOCK


EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"

@lru_cache(maxsize=1)
def get_embedding_model() -> HuggingFaceEmbedding:
    return HuggingFaceEmbedding(model_name=EMBEDDING_MODEL_NAME)

llamaindex_index: VectorStoreIndex | None = None
indexed_chunks_path: str | None = None
# Snapshot source identities, not just filenames: a later registration at a
# reused path must never authorize nodes cached for an earlier version.
indexed_sources: dict[Path, str] = {}


def load_documents_from_chunks(chunks_path: Path) -> list[Document]:
    if not chunks_path.exists():
        raise FileNotFoundError(
            f"Chunks file not found: {chunks_path}"
        )

    chunk_records = json.loads(
        chunks_path.read_text(encoding="utf-8")
    )

    documents = []

    for chunk_record in chunk_records:
        document = Document(
            text=chunk_record["text"],
            metadata={
                "source_path": chunk_record["source_path"],
                "chunk_index": chunk_record["chunk_index"],
                "character_count": chunk_record["character_count"],
                "chunking_method": chunk_record.get(
                    "chunking_method",
                    "unknown",
                ),
            },
        )

        documents.append(document)

    return documents


def index_chunks_with_llamaindex(chunks_path: Path) -> dict:
    with INDEX_WRITE_LOCK:
        return _index_chunks_with_llamaindex(chunks_path)


def _index_chunks_with_llamaindex(chunks_path: Path) -> dict:
    global llamaindex_index
    global indexed_chunks_path
    global indexed_sources

    current = {Path(row['extracted_text_path']).resolve(): row['id'] for row in retrieval_documents()}
    documents = load_documents_from_chunks(chunks_path)
    sources = {Path(doc.metadata['source_path']).resolve() for doc in documents}
    if not sources or not sources.issubset(current):
        raise ValueError("The comparison index requires current, indexed document sources.")

    llamaindex_index = VectorStoreIndex.from_documents(
        documents,
        embed_model=get_embedding_model(),
    )

    indexed_chunks_path = str(chunks_path)
    indexed_sources = {source: current[source] for source in sources}

    return {
        "message": "Chunks indexed with LlamaIndex successfully",
        "indexed_count": len(documents),
        "chunks_path": indexed_chunks_path,
        "embedding_model": EMBEDDING_MODEL_NAME,
    }


def invalidate_document_index(source: Path) -> None:
    global llamaindex_index, indexed_chunks_path, indexed_sources
    if source.resolve() in indexed_sources:
        llamaindex_index = None
        indexed_chunks_path = None
        indexed_sources = {}


def search_with_llamaindex(
    query: str,
    top_k: int = 5,
) -> dict:
    if not query.strip():
        raise ValueError("Search query cannot be empty.")

    with INDEX_WRITE_LOCK:
        index = llamaindex_index
        chunks_path = indexed_chunks_path
        source_ids = indexed_sources
    if index is None:
        raise ValueError(
            "No LlamaIndex index exists. Index a chunks file first."
        )

    retriever = index.as_retriever(
        similarity_top_k=top_k
    )
    retrieved_nodes = retriever.retrieve(query)

    # Recheck the shared registry after inference, before emitting cached text.
    # Other API processes/workers cannot invalidate this process's Python heap.
    eligible = {
        source for row in retrieval_documents()
        if (source := Path(row['extracted_text_path']).resolve()) in source_ids
        and source_ids[source] == row['id']
    }
    matches = []
    for result in retrieved_nodes:
        node = result.node
        if Path(node.metadata['source_path']).resolve() not in eligible:
            continue
        matches.append(
            {
                "text": node.get_content(),
                "metadata": node.metadata,
                "score": round(result.score, 4),
            }
        )

    return {
        "query": query,
        "retrieval_method": "llamaindex",
        "indexed_chunks_path": chunks_path,
        "embedding_model": EMBEDDING_MODEL_NAME,
        "matches": matches,
    }
