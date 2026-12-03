import json
from functools import lru_cache
from pathlib import Path
from threading import RLock

from app.core.config import settings

import chromadb
from chromadb.utils import embedding_functions

CHROMA_DIR = settings.chroma_dir
COLLECTION_NAME = "compliance_documents"
INDEX_WRITE_LOCK = RLock()

@lru_cache(maxsize=1)
def get_collection():
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    return client.get_or_create_collection(
        name=COLLECTION_NAME,
        embedding_function=embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="all-MiniLM-L6-v2",
        ),
    )


def index_chunks_file(chunks_path: Path) -> dict:
    with INDEX_WRITE_LOCK:
        return _index_chunks_file(chunks_path)


def _index_chunks_file(chunks_path: Path) -> dict:
    if not chunks_path.exists():
        raise FileNotFoundError("Chunks file not found.")

    chunk_records = json.loads(chunks_path.read_text(encoding="utf-8"))

    if not chunk_records:
        return {
            "indexed_count": 0,
            "message": "No chunks found to index.",
        }

    collection = get_collection()

    ids = []
    documents = []
    metadatas = []

    for chunk in chunk_records:
        chunk_id = f"{chunks_path.stem}-{chunk['chunk_index']}"

        ids.append(chunk_id)
        documents.append(chunk["text"])
        metadatas.append(
            {
                "source_path": chunk["source_path"],
                "chunk_index": chunk["chunk_index"],
                "character_count": chunk["character_count"],
                "chunks_file": str(chunks_path),
            }
        )

    collection.upsert(
        ids=ids,
        documents=documents,
        metadatas=metadatas,
    )

    return {
        "message": "Chunks indexed successfully",
        "indexed_count": len(documents),
        "collection": COLLECTION_NAME,
    }


def remove_document_chunks(source: Path, chunk_files: set[Path]) -> None:
    if not CHROMA_DIR.exists():
        return

    def aliases(paths: set[Path]) -> list[str]:
        return sorted({
            value
            for path in paths
            for version in (path, path.resolve())
            for value in (str(version), version.as_posix())
        })

    filters = [{"source_path": {"$in": aliases({source})}}]
    if chunk_files:
        filters.append({"chunks_file": {"$in": aliases(chunk_files)}})
    get_collection().delete(where=filters[0] if len(filters) == 1 else {"$or": filters})


def search_similar_chunks(query: str, top_k: int = 5) -> dict:
    collection = get_collection()

    results = collection.query(
        query_texts=[query],
        n_results=top_k,
    )

    matches = []

    documents = results.get("documents", [[]])[0]
    metadatas = results.get("metadatas", [[]])[0]
    distances = results.get("distances", [[]])[0]
    ids = results.get("ids", [[]])[0]

    for index, document in enumerate(documents):
        matches.append(
            {
                "id": ids[index],
                "text": document,
                "metadata": metadatas[index],
                "distance": distances[index],
            }
        )

    return {
        "query": query,
        "top_k": top_k,
        "matches": matches,
    }
