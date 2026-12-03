from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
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
)
from app.services.vector_store import (
    INDEX_WRITE_LOCK, index_chunks_file, remove_document_chunks, search_similar_chunks,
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
    extracted_text_path: str
    chunk_size: int = 1000
    chunk_overlap: int = 200
    chunking_method: str = "auto"


class IndexRequest(BaseModel):
    chunks_path: str


class RetrievalRequest(BaseModel):
    top_k: int = Field(default=5, ge=1, le=50)


class SearchRequest(RetrievalRequest):
    query: str


class AskRequest(RetrievalRequest):
    question: str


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
    contract_text: str
    checklist: str

def require_data_path(value: str, directory: Path) -> Path:
    path = Path(value)
    if not path.resolve().is_relative_to(directory.resolve()):
        raise HTTPException(status_code=400, detail="Path is outside the data directory.")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Data file not found.")
    return path


@router.post("/upload", dependencies=[Depends(limit_workflow("upload", 30))])
def upload_document(user: CurrentUser, file: UploadFile = File(...)):
    file_extension = Path(file.filename or "").suffix.lower()

    if file_extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Allowed types: PDF, DOCX, TXT, CSV.",
        )

    UPLOAD_DIR.mkdir(exist_ok=True)
    EXTRACTED_TEXT_DIR.mkdir(exist_ok=True)
    CHUNKS_DIR.mkdir(exist_ok=True)

    safe_filename = f"{uuid4()}{file_extension}"
    file_path = UPLOAD_DIR / safe_filename

    file_content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(file_content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Upload exceeds 10 MiB.")
    file_path.write_bytes(file_content)

    try:
        extracted_text = extract_text_from_file(file_path)

        if file_extension == ".pdf" and len(extracted_text.strip()) < 100:
            ocr_text = extract_text_with_ocr(file_path)

            if ocr_text.strip():
                extracted_text = ocr_text

    except Exception as error:
        file_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=422,
            detail="Could not extract text from the uploaded document.",
        ) from error

    extracted_text_filename = f"{file_path.stem}.txt"
    extracted_text_path = EXTRACTED_TEXT_DIR / extracted_text_filename
    extracted_text_path.write_text(
        extracted_text,
        encoding="utf-8",
    )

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

    chunk_records = build_chunk_records(chunks, extracted_text_path, chunking_method)

    chunks_filename = f"{extracted_text_path.stem}_{chunking_method}.json"
    chunks_path = CHUNKS_DIR / chunks_filename
    write_chunks(chunks_path, chunk_records)

    with INDEX_WRITE_LOCK:
        try:
            index_result = index_chunks_file(chunks_path)
            index_error = None

        except Exception as error:
            index_result = None
            index_error = "The search index could not finish processing the document."

        document_record = register_document(
            original_filename=file.filename,
            saved_filename=safe_filename,
            file_path=file_path,
            extracted_text_path=extracted_text_path,
            chunks_path=chunks_path if index_result else None,
            size_bytes=len(file_content),
            character_count=len(extracted_text),
            owner=user["username"],
        )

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
        "size_bytes": len(file_content),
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
    with INDEX_WRITE_LOCK:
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

    remove_document_chunks(source, chunk_files)
    invalidate_document_index(source)
    for path in chunk_files | {source, Path(document["file_path"])}:
        path.unlink(missing_ok=True)

    deleted = delete_document(document_id)

    if not deleted:
        raise HTTPException(
            status_code=500,
            detail="Could not delete document record.",
        )

    log_action(
        action="document.deleted",
        username=user["username"],
        details={
            "filename": document.get("original_filename"),
        },
    )

    return {
        "message": "Document deleted successfully.",
        "document_id": document_id,
    }


@router.post("/chunk")
def chunk_document(request: ChunkRequest):
    with INDEX_WRITE_LOCK:
        return chunk_extracted_document(request)


def chunk_extracted_document(request: ChunkRequest):
    extracted_text_path = require_data_path(request.extracted_text_path, EXTRACTED_TEXT_DIR)

    CHUNKS_DIR.mkdir(exist_ok=True)

    text = extracted_text_path.read_text(
        encoding="utf-8",
        errors="ignore",
    )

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

@router.post("/index")
def index_document_chunks(request: IndexRequest):
    chunks_path = require_data_path(request.chunks_path, CHUNKS_DIR)

    try:
        result = index_chunks_file(chunks_path)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))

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
    )

@router.post("/llamaindex/index")
def index_chunks_with_llamaindex_endpoint(request: IndexRequest):
    chunks_path = require_data_path(request.chunks_path, CHUNKS_DIR)

    try:
        return index_chunks_with_llamaindex(chunks_path)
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
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

@router.post("/ask")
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


@router.post("/analyze-risk")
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


@router.post("/discover-controls")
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

    if not extracted_text_path or not Path(extracted_text_path).exists():
        raise HTTPException(
            status_code=404,
            detail="Extracted text file was not found for this document.",
        )

    extracted_text = Path(extracted_text_path).read_text(
        encoding="utf-8",
    )

    return {
        "document_id": document_id,
        "original_filename": document["original_filename"],
        "character_count": len(extracted_text),
        "content": extracted_text[:preview_chars] if preview_chars else extracted_text,
    }


@router.post("/compare")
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

    document_a_text = Path(document_a_path).read_text(encoding="utf-8")
    document_b_text = Path(document_b_path).read_text(encoding="utf-8")

    try:
        conflicts = compare_documents(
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
            "conflict_count": len(conflicts),
        },
    )

    return {
        "document_a": document_a["original_filename"],
        "document_b": document_b["original_filename"],
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }


@router.post("/gap-analysis")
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
