import json
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from types import SimpleNamespace
from app.core.workspace_store import transaction
from app.services import document_jobs
from pydantic import BaseModel, Field
from app.core.config import settings
from app.api.access import CurrentUser, current_user, limit_workflow, require_reviewer
from app.api.documents_reports import router as reports_router
from app.core.model_limits import UnsafeModelInput
from app.services.control_discovery import run_control_discovery
from app.services.control_review import (
    list_controls,
    review_control,
)
from app.services.document_parser import extract_text_from_file
from app.services.rag_graph import run_rag_graph
from app.services.risk_graph import run_risk_graph
from app.services.risk_reports import save_risk_report
from app.services.document_pipeline import (
    build_chunk_records,
    chunk_text_by_method,
    get_extraction_warning,
    get_original_file_extension,
    write_chunks,
    write_text_atomically,
)
from app.services.vector_store import (
    INDEX_WRITE_LOCK, index_chunks_file, remove_document_chunks, search_similar_chunks,
    warm_embedding_model,
)
from app.services.hybrid_retriever import hybrid_search
from app.services.document_registry import (
    delete_document,
    get_document,
    list_documents,
    record_index_recovery,
    register_document,
)
from app.services.document_strategy import recommend_chunking_strategy
from app.services.llamaindex_retriever import (
    index_chunks_with_llamaindex,
    invalidate_document_index,
    search_with_llamaindex,
)
from app.services.document_compare import compare_documents
from app.services.gap_analysis import analyze_contract_gaps
from app.services.ocr_utils import extract_text_with_ocr
from app.services.audit_trail import log_action

router = APIRouter(
    prefix="/documents", tags=["Documents"], dependencies=[Depends(current_user)],
)

UPLOAD_DIR = settings.upload_dir
EXTRACTED_TEXT_DIR = settings.extracted_text_dir
CHUNKS_DIR = settings.chunks_dir

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".csv"}
MAX_UPLOAD_BYTES = settings.max_upload_bytes

class ChunkRequest(BaseModel):
    extracted_text_path: str = Field(max_length=2000)
    chunk_size: int = Field(default=1000, ge=32, le=20000)
    chunk_overlap: int = Field(default=200, ge=0, le=10000)
    chunking_method: str = Field(default="auto", max_length=40)


class IndexRequest(BaseModel):
    chunks_path: str = Field(max_length=2000)


class RetrievalRequest(BaseModel):
    top_k: int = Field(default=5, ge=1, le=50)


class SearchRequest(RetrievalRequest):
    query: str = Field(min_length=1, max_length=8000)
    include_history: bool = False


class AskRequest(RetrievalRequest):
    question: str = Field(min_length=1, max_length=8000)


class RiskAnalysisRequest(SearchRequest):
    pass


class ControlDiscoveryRequest(SearchRequest):
    pass


class ControlReviewRequest(BaseModel):
    control_id: str
    decision: str
    reviewer: str | None = None
    review_note: str | None = None

class CompareRequest(BaseModel):
    document_a_id: str
    document_b_id: str

class GapAnalysisRequest(BaseModel):
    contract_text: str = Field(min_length=1, max_length=60000)
    checklist: str = Field(min_length=1, max_length=20000)

def require_data_path(value: str, directory: Path) -> Path:
    raw = Path(value)
    # Reject traversal before constructing/resolving the path, then keep the
    # resolved containment check as a defence-in-depth backstop.
    if "\x00" in value or any(part == ".." for part in raw.parts):
        raise HTTPException(status_code=400, detail="Path is outside the data directory.")
    path = raw.resolve()
    if not path.is_relative_to(directory.resolve()):
        raise HTTPException(status_code=400, detail="Path is outside the data directory.")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Data file not found.")
    return path


@router.post("/upload", dependencies=[Depends(limit_workflow("upload", 30))])
def upload_document(user: CurrentUser, file: UploadFile = File(...), defer_processing: bool = False):
    file_extension = Path(file.filename or "").suffix.lower()

    if file_extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Allowed types: PDF, DOCX, TXT, CSV.",
        )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    EXTRACTED_TEXT_DIR.mkdir(parents=True, exist_ok=True)
    CHUNKS_DIR.mkdir(parents=True, exist_ok=True)

    safe_filename = f"{uuid4()}{file_extension}"
    file_path = UPLOAD_DIR / safe_filename

    file_content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(file_content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Upload exceeds 10 MiB.")
    file_path.write_bytes(file_content)
    try:
        job = document_jobs.create_job(user["username"], "upload", {
            "original_filename": file.filename, "saved_filename": safe_filename,
            "content_type": file.content_type, "file_path": str(file_path),
            "extracted_text_path": str(EXTRACTED_TEXT_DIR / f"{file_path.stem}.txt"),
            "chunks_dir": str(CHUNKS_DIR), "size_bytes": len(file_content),
        })
    except Exception:
        file_path.unlink(missing_ok=True)
        raise
    if defer_processing:
        return JSONResponse(status_code=202, content={"job": document_jobs.public_job(job)})
    return execute_document_job(job["id"])


def execute_document_job(job_id: str, *, retry_failed: bool = False) -> dict:
    try:
        with document_jobs.operation_lock(job_id):
            return _execute_document_job(job_id, retry_failed=retry_failed)
    except document_jobs.DocumentJobBusy as error:
        raise HTTPException(409, "This document operation is already running.") from error


def _execute_document_job(job_id: str, *, retry_failed: bool = False) -> dict:
    job = document_jobs.claim_job(job_id, retry_failed=retry_failed)
    if job is None:
        existing = document_jobs.get_job(job_id)
        if existing and existing["status"] == "completed":
            return existing["result"]
        raise HTTPException(409, "This document operation is already running or needs an explicit retry.")
    try:
        if job["kind"] == "delete":
            result = complete_document_deletion(job)
        else:
            result = process_uploaded_job(job)
        result["job_id"] = job_id
        if result.get("index_error"):
            document_jobs.fail_job(job_id, result["index_error"], expected_attempt=job["attempts"])
        else:
            document_jobs.finish_job(job_id, result, expected_attempt=job["attempts"])
        return result
    except Exception:
        document_jobs.fail_job(job_id, "Document processing failed. Review the source and retry the operation.", expected_attempt=job["attempts"])
        raise


def process_uploaded_job(job: dict) -> dict:
    payload = job["payload"]
    file = SimpleNamespace(filename=payload["original_filename"], content_type=payload["content_type"])
    file_path = Path(payload["file_path"])
    safe_filename = payload["saved_filename"]
    file_extension = file_path.suffix.lower()
    user = {"username": job["owner"]}
    document_jobs.checkpoint(job["id"], "extracting", expected_attempt=job["attempts"])
    try:
        extracted_text = extract_text_from_file(file_path)

        if file_extension == ".pdf" and len(extracted_text.strip()) < 100:
            ocr_text = extract_text_with_ocr(file_path)

            if ocr_text.strip():
                extracted_text = ocr_text

    except Exception as error:
        # Keep the original for an owner-scoped retry; never lose evidence on
        # a parser/OCR outage. Failed jobs are visible via the operation API.
        raise HTTPException(
            status_code=422,
            detail="Could not extract text from the uploaded document.",
        ) from error

    extracted_text_path = Path(payload["extracted_text_path"])
    extracted_text_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(extracted_text_path, extracted_text)

    extraction_warning = get_extraction_warning(extracted_text)

    strategy = recommend_chunking_strategy(
        file_extension=file_extension,
        extracted_text=extracted_text,
    )

    chunking_method = strategy["chunking_method"]

    try:
        chunks = chunk_text_by_method(extracted_text, chunking_method)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    document_jobs.checkpoint(job["id"], "chunking", expected_attempt=job["attempts"])
    chunk_records = build_chunk_records(chunks, extracted_text_path, chunking_method)

    chunks_filename = f"{extracted_text_path.stem}_{chunking_method}.json"
    chunks_path = Path(payload["chunks_dir"]) / chunks_filename
    chunks_path.parent.mkdir(parents=True, exist_ok=True)
    write_chunks(chunks_path, chunk_records)

    document_jobs.checkpoint(job["id"], "indexing", expected_attempt=job["attempts"])
    # Loading the model inside the cross-process index lock serialises cold
    # uploads across workers; warm it first so the lock only covers index writes.
    # A warm-up failure is left to the normal index path, which records an
    # index_error and keeps the uploaded source for retry.
    try:
        warm_embedding_model()
    except Exception:
        pass
    with INDEX_WRITE_LOCK:
        try:
            index_result = index_chunks_file(chunks_path)
            index_error = None

        except Exception:
            index_result = None
            index_error = "The search index could not finish processing the document."

        document_record = register_document(
            original_filename=file.filename,
            saved_filename=safe_filename,
            file_path=file_path,
            extracted_text_path=extracted_text_path,
            chunks_path=chunks_path if index_result and index_result.get("indexed_count") else None,
            size_bytes=payload["size_bytes"],
            character_count=len(extracted_text),
            owner=user["username"],
        )
        if document_record["status"] == "uploaded" and index_result and index_result.get("indexed_count"):
            record_index_recovery(document_record["id"], chunks_path, user["username"], index_result["indexed_count"])
        if settings.storage_backend == "postgres" and settings.s3_bucket:
            from app.services.file_migration import store_document_files
            from app.services.object_store import S3ObjectStore

            try:
                store_document_files(
                    S3ObjectStore(
                        settings.s3_endpoint, settings.s3_access_key,
                        settings.s3_secret_key, settings.s3_bucket,
                    ),
                    document_record,
                )
            except Exception as error:
                delete_document(document_record["id"])
                raise HTTPException(
                    status_code=503,
                    detail="Document storage is unavailable. The upload was rolled back.",
                ) from error

    log_action(
        action="document.uploaded",
        username=user["username"],
        details={
            "filename": file.filename,
            "chunking_method": chunking_method,
            "chunk_count": len(chunks),
            "indexed": bool(index_result),
        },
    )

    return {
        "message": (
            "Document uploaded, chunked, and indexed successfully"
            if index_result and index_result["indexed_count"]
            else "Document uploaded without searchable passages"
        ),
        "original_filename": file.filename,
        "saved_filename": safe_filename,
        "content_type": file.content_type,
        "size_bytes": payload["size_bytes"],
        "path": str(file_path),
        "extracted_text_path": str(extracted_text_path),
        "character_count": len(extracted_text),
        "text_preview": extracted_text[:500],
        "extraction_warning": extraction_warning,
        "recommended_strategy": strategy,
        "chunking_method": chunking_method,
        "chunk_count": len(chunks),
        "chunks_path": str(chunks_path),
        "index_result": index_result,
        "index_error": index_error,
        "document_id": document_record["id"],
        "version": document_record.get("version", 1),
    }


@router.get("")
def get_all_documents():
    documents = list_documents()

    return {
        "document_count": len(documents),
        "documents": documents,
    }


@router.delete("/{document_id}")
def delete_uploaded_document(document_id: str, user: CurrentUser):
    return delete_document_and_indexes(document_id, user)


def delete_document_and_indexes(document_id: str, user: dict):
    document = get_document(document_id)

    if not document:
        raise HTTPException(
            status_code=404,
            detail="Document not found.",
        )

    if user["role"] != "admin" and document.get("owner") != user["username"]:
        raise HTTPException(status_code=403, detail="Only the owner or an admin may delete this document.")
    source = Path(document["extracted_text_path"])
    chunk_files = set(CHUNKS_DIR.glob(f"{source.stem}_*.json"))
    if document.get("chunks_path"):
        chunk_files.add(Path(document["chunks_path"]))

    job = document_jobs.create_job(user["username"], "delete", {
        "document_id": document_id, "source": str(source),
        "chunk_files": [str(path) for path in chunk_files],
        "file_path": document["file_path"], "original_filename": document.get("original_filename"),
        "allowed_roots": [str(path.resolve()) for path in (UPLOAD_DIR, EXTRACTED_TEXT_DIR, CHUNKS_DIR)],
    })
    return execute_document_job(job["id"])


def complete_document_deletion(job: dict) -> dict:
    payload = job["payload"]
    document_id = payload["document_id"]
    source = Path(payload["source"])
    chunk_files = {Path(path) for path in payload["chunk_files"]}
    paths = chunk_files | {source, Path(payload["file_path"])}
    roots = [Path(root).resolve() for root in payload["allowed_roots"]]
    if any(not any(path.resolve().is_relative_to(root) for root in roots) for path in paths):
        raise HTTPException(409, "Stored document paths require administrator reconciliation.")
    with INDEX_WRITE_LOCK:
        # Exclude the source before removing any bytes. On partial failure the
        # tombstone survives and a journal retry completes cleanup.
        with transaction() as db:
            db.execute("UPDATE documents SET status='deleting' WHERE id=?", (document_id,))
        document_jobs.checkpoint(job["id"], "removing_indexes", expected_attempt=job["attempts"])
        remove_document_chunks(source, chunk_files)
        invalidate_document_index(source)
        document_jobs.checkpoint(job["id"], "removing_files", expected_attempt=job["attempts"])
        for path in paths:
            path.unlink(missing_ok=True)
        delete_document(document_id)  # Idempotent when a crash followed deletion.
    log_action(action="document.deleted", username=job["owner"], details={
        "document_id": document_id, "filename": payload.get("original_filename"), "job_id": job["id"],
    })
    return {"message": "Document deleted successfully.", "document_id": document_id}


def visible_document_job(job_id: str, user: dict) -> dict:
    job = document_jobs.get_job(job_id)
    if not job or (job["owner"] != user["username"] and user["role"] != "admin"):
        raise HTTPException(404, "Document operation not found.")
    return job


@router.get("/jobs")
def list_document_jobs(user: CurrentUser):
    return {"jobs": document_jobs.list_jobs(user["username"], admin=user["role"] == "admin")}


@router.get("/jobs/{job_id}")
def get_document_job(job_id: str, user: CurrentUser):
    return document_jobs.public_job(visible_document_job(job_id, user))


@router.post("/jobs/{job_id}/retry", dependencies=[Depends(limit_workflow("document_job_retry", 10))])
def retry_document_job(job_id: str, user: CurrentUser):
    visible_document_job(job_id, user)
    return execute_document_job(job_id, retry_failed=True)


def authorize_source_mutation(source: Path, user: dict) -> dict:
    document = next((record for record in list_documents()
                     if Path(record["extracted_text_path"]).resolve() == source.resolve()), None)
    if not document:
        raise HTTPException(404, "Registered document not found.")
    if user["role"] != "admin" and document.get("owner") != user["username"]:
        raise HTTPException(403, "Only the owner or an admin may modify this document.")
    if document.get("superseded_by") or document["status"] not in {"uploaded", "indexed"}:
        raise HTTPException(409, "Only the current document version can be modified.")
    return document


@router.post("/chunk", dependencies=[Depends(limit_workflow("chunk", 20))])
def chunk_document(request: ChunkRequest, user: CurrentUser):
    with INDEX_WRITE_LOCK:
        source = require_data_path(request.extracted_text_path, EXTRACTED_TEXT_DIR)
        authorize_source_mutation(source, user)
        return chunk_extracted_document(request)


def chunk_extracted_document(request: ChunkRequest):
    extracted_text_path = require_data_path(request.extracted_text_path, EXTRACTED_TEXT_DIR)

    CHUNKS_DIR.mkdir(exist_ok=True)

    # Older CSV extraction artifacts flattened records with pipes. Use the
    # retained upload for row chunking rather than trying to infer boundaries.
    csv_source = UPLOAD_DIR / f"{extracted_text_path.stem}.csv"
    if request.chunking_method in {"auto", "csv_rows"} and csv_source.is_file():
        text = extract_text_from_file(require_data_path(str(csv_source), UPLOAD_DIR))
    else:
        with extracted_text_path.open(encoding="utf-8", errors="ignore", newline="") as source:
            text = source.read()

    selected_chunking_method = request.chunking_method
    strategy = None

    if selected_chunking_method == "auto":
        original_file_extension = get_original_file_extension(
            extracted_text_path, UPLOAD_DIR,
        )

        strategy = recommend_chunking_strategy(
            file_extension=original_file_extension,
            extracted_text=text,
        )

        selected_chunking_method = strategy["chunking_method"]

    try:
        chunks = chunk_text_by_method(
            text,
            selected_chunking_method,
            chunk_size=request.chunk_size,
            chunk_overlap=request.chunk_overlap,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    chunk_records = build_chunk_records(
        chunks, extracted_text_path, selected_chunking_method,
    )
    chunk_previews = [
        {
            "chunk_index": record["chunk_index"],
            "character_count": record["character_count"],
            "preview": record["text"][:300],
        }
        for record in chunk_records
    ]

    chunks_filename = (
        f"{extracted_text_path.stem}_{selected_chunking_method}.json"
    )
    chunks_path = CHUNKS_DIR / chunks_filename
    write_chunks(chunks_path, chunk_records)

    return {
        "message": "Text chunked successfully",
        "source_path": str(extracted_text_path),
        "chunks_path": str(chunks_path),
        "requested_chunking_method": request.chunking_method,
        "chunking_method": selected_chunking_method,
        "strategy": strategy,
        "chunk_size": request.chunk_size,
        "chunk_overlap": request.chunk_overlap,
        "chunk_count": len(chunks),
        "chunks": chunk_previews,
}

@router.post("/index", dependencies=[Depends(limit_workflow("index", 20))])
def index_document_chunks(request: IndexRequest, user: CurrentUser):
    with INDEX_WRITE_LOCK:
        chunks_path = require_data_path(request.chunks_path, CHUNKS_DIR)
        with chunks_path.open("rb") as source:
            data = source.read(MAX_UPLOAD_BYTES * 4 + 1)
        if len(data) > MAX_UPLOAD_BYTES * 4:
            raise HTTPException(413, "The stored chunk file exceeds the indexing limit.")
        try:
            records = json.loads(data)
            if not isinstance(records, list) or not records or len(records) > 20000:
                raise ValueError("Invalid stored chunk records.")
            sources = {require_data_path(record["source_path"], EXTRACTED_TEXT_DIR) for record in records}
            if len(sources) != 1:
                raise ValueError("A chunk file must belong to one registered document.")
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(422, "The stored chunk file is invalid.") from error
        document = authorize_source_mutation(next(iter(sources)), user)
        # Fail closed while replacing the two non-transactional indexes. If the
        # write fails, the uploaded state is recoverable but never searchable.
        with transaction() as db:
            db.execute("UPDATE documents SET status='uploaded', chunks_path=NULL WHERE id=?", (document["id"],))
        result = index_chunks_file(chunks_path, document=document)
        with transaction() as db:
            db.execute("UPDATE documents SET chunks_path=?, status='indexed' WHERE id=? "
                       "AND superseded_by IS NULL AND status IN ('uploaded','indexed')",
                       (str(chunks_path), document["id"]))
        return result


@router.post("/{document_id}/retry-index", dependencies=[Depends(limit_workflow("retry_index", 30))])
def retry_document_index(document_id: str, user: CurrentUser):
    with INDEX_WRITE_LOCK:
        document = get_document(document_id)
        if not document:
            raise HTTPException(404, "Document not found.")
        if user["role"] != "admin" and document.get("owner") != user["username"]:
            raise HTTPException(403, "Only the owner or an admin may retry this document.")
        if document["status"] == "indexed":
            return {"status": "indexed"}
        if document["status"] != "uploaded":
            raise HTTPException(409, "Only the current uploaded version can be retried.")
        source = require_data_path(document["extracted_text_path"], EXTRACTED_TEXT_DIR)
        candidates = list(CHUNKS_DIR.glob(f"{source.stem}_*.json"))
        if len(candidates) != 1:
            raise HTTPException(409, "Retry requires exactly one stored chunk file for this version.")
        chunks = require_data_path(str(candidates[0]), CHUNKS_DIR)
        try:
            result = index_chunks_file(chunks)
        except Exception as failure:
            raise HTTPException(503, "The document index is currently unavailable.") from failure
        if not result["indexed_count"]:
            raise HTTPException(422, "This document has no searchable passages.")
        if not record_index_recovery(document_id, chunks, user["username"], result["indexed_count"]):
            raise HTTPException(409, "The document version changed during recovery.")
        return {"status": "indexed", "indexed_count": result["indexed_count"]}


@router.post("/search")
def search_documents(request: SearchRequest):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Search query cannot be empty.",
        )

    return search_similar_chunks(
        query=request.query,
        top_k=request.top_k,
        **({"include_history": True} if request.include_history else {}),
    )

@router.post("/llamaindex/index", dependencies=[Depends(limit_workflow("llamaindex", 10))])
def index_chunks_with_llamaindex_endpoint(request: IndexRequest, user: CurrentUser):
    chunks_path = require_data_path(request.chunks_path, CHUNKS_DIR)
    # This optional comparison index is mutable workspace state; keep it
    # reviewer-only rather than allowing arbitrary analysts to replace it.
    if user["role"] not in {"reviewer", "admin"}:
        raise HTTPException(403, "Reviewer access is required for the comparison index.")

    try:
        return index_chunks_with_llamaindex(chunks_path)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        )


@router.post("/llamaindex/search")
def search_documents_with_llamaindex(request: SearchRequest):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Search query cannot be empty.",
        )

    try:
        return search_with_llamaindex(
            query=request.query,
            top_k=request.top_k,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

@router.post("/retrieval-compare")
def compare_retrieval_methods(request: SearchRequest):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Search query cannot be empty.",
        )

    try:
        hybrid_result = hybrid_search(
            query=request.query,
            top_k=request.top_k,
        )

        llamaindex_result = search_with_llamaindex(
            query=request.query,
            top_k=request.top_k,
        )

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

    return {
        "query": request.query,
        "hybrid_retrieval": {
            "matches": hybrid_result["matches"],
        },
        "llamaindex_retrieval": {
            "matches": llamaindex_result["matches"],
        },
}

@router.post("/search-hybrid")
def search_documents_hybrid(request: SearchRequest):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Search query cannot be empty.",
        )

    try:
        return hybrid_search(
            query=request.query,
            top_k=request.top_k,
            **({"include_history": True} if request.include_history else {}),
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

@router.post("/ask", dependencies=[Depends(limit_workflow("ask", 30))])
def ask_document_question(request: AskRequest):
    if not request.question.strip():
        raise HTTPException(
            status_code=400,
            detail="Question cannot be empty.",
        )

    return run_rag_graph(
        question=request.question,
        top_k=request.top_k,
    )


@router.post("/analyze-risk", dependencies=[Depends(limit_workflow("risk", 20))])
def analyze_document_risk(request: RiskAnalysisRequest, user: CurrentUser):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Risk analysis query cannot be empty.",
        )

    result = run_risk_graph(
        query=request.query,
        top_k=request.top_k,
    )

    save_risk_report(result, user["username"])

    return result


@router.post("/discover-controls", dependencies=[Depends(limit_workflow("discovery", 20))])
def discover_document_controls(request: ControlDiscoveryRequest):
    if not request.query.strip():
        raise HTTPException(
            status_code=400,
            detail="Discovery query cannot be empty.",
        )

    return {
        "query": request.query,
        **run_control_discovery(request.query, request.query, request.top_k),
    }

@router.get("/controls/review")
def get_controls_for_review(
    status: str | None = None,
    search: str | None = None,
):
    return {
        "controls": list_controls(status=status, search=search),
    }




@router.post("/controls/review")
def review_discovered_control(
    request: ControlReviewRequest,
    user: Annotated[dict, Depends(require_reviewer)],
):
    try:
        reviewed_control = review_control(
            control_id=request.control_id,
            decision=request.decision,
            reviewer=user["username"],
            review_note=request.review_note,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

    return {
        "message": "Control reviewed successfully.",
        "control": reviewed_control,
    }

@router.get("/{document_id}/content")
def get_document_content(document_id: str, preview_chars: int = 0):
    document = get_document(document_id)

    if not document:
        raise HTTPException(
            status_code=404,
            detail="Document was not found.",
        )

    extracted_text_path = document.get("extracted_text_path")
    if not extracted_text_path:
        raise HTTPException(
            status_code=404,
            detail="Extracted text file was not found for this document.",
        )
    try:
        from app.services.document_files import read_text

        extracted_text = read_text(document, "extracted_text_path")
    except (OSError, KeyError, UnicodeError) as error:
        raise HTTPException(
            status_code=404,
            detail="Extracted text file was not found for this document.",
        ) from error

    return {
        "document_id": document_id,
        "original_filename": document["original_filename"],
        "character_count": len(extracted_text),
        "content": extracted_text[:preview_chars] if preview_chars else extracted_text,
    }


@router.post("/compare", dependencies=[Depends(limit_workflow("compare", 20))])
def compare_two_documents(request: CompareRequest, user: CurrentUser):
    document_a = get_document(request.document_a_id)
    document_b = get_document(request.document_b_id)

    if not document_a or not document_b:
        raise HTTPException(
            status_code=404,
            detail="One or both documents were not found.",
        )

    document_a_path = document_a.get("extracted_text_path")
    document_b_path = document_b.get("extracted_text_path")

    if not document_a_path or not document_b_path:
        raise HTTPException(
            status_code=404,
            detail="Extracted text files were not found.",
        )

    try:
        from app.services.document_files import read_text

        document_a_text = read_text(document_a, "extracted_text_path")
        document_b_text = read_text(document_b, "extracted_text_path")
    except (OSError, KeyError, UnicodeError) as error:
        raise HTTPException(
            status_code=404,
            detail="Extracted text files were not found.",
        ) from error

    try:
        comparison = compare_documents(
            document_a=document_a_text,
            document_b=document_b_text,
            document_a_name=document_a["original_filename"],
            document_b_name=document_b["original_filename"],
        )
    except UnsafeModelInput as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail="The comparison model could not complete the request.",
        ) from error

    log_action(
        action="document.compare",
        username=user["username"],
        details={
            "document_a": document_a["original_filename"],
            "document_b": document_b["original_filename"],
            "assessment_status": comparison["assessment_status"],
            "rejected_count": comparison["rejected_count"],
            "conflict_count": len(comparison["conflicts"]),
        },
    )

    return {
        "document_a": document_a["original_filename"],
        "document_b": document_b["original_filename"],
        "conflict_count": len(comparison["conflicts"]),
        **comparison,
    }


@router.post("/gap-analysis", dependencies=[Depends(limit_workflow("gap_analysis", 20))])
def analyze_gaps(request: GapAnalysisRequest):
    try:
        gap_analysis = analyze_contract_gaps(
            contract=request.contract_text,
            checklist=request.checklist,
        )
    except UnsafeModelInput as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail="The gap analysis model could not complete the request.",
        ) from error

    return gap_analysis


router.include_router(reports_router)
