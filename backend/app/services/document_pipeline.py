"""Reusable document chunking pipeline.

The upload and manual-chunk routes used to duplicate the same branching over
chunking strategies. Keeping it here makes the route handlers thin, gives the
strategy one place to evolve, and lets tests exercise chunking without HTTP.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from app.services.text_chunker import (
    chunk_csv_rows,
    chunk_text,
    chunk_text_by_paragraphs,
    chunk_text_by_sections,
    chunk_text_recursive,
)

SUPPORTED_METHODS = {"auto", "fixed", "paragraph", "csv_rows", "sections", "recursive"}


def get_extraction_warning(extracted_text: str) -> str | None:
    if len(extracted_text.strip()) < 100:
        return (
            "Extracted text is very short. The document may be scanned or "
            "image-based. OCR may be required."
        )
    if "\ufffd" in extracted_text:
        return "Extracted text contains invalid character replacements. Review the source."
    return None


def get_original_file_extension(extracted_text_path: Path, upload_dir: Path) -> str:
    uploaded_files = list(upload_dir.glob(f"{extracted_text_path.stem}.*"))
    if not uploaded_files:
        return ".txt"
    return uploaded_files[0].suffix.lower()


def chunk_text_by_method(
    text: str,
    method: str,
    *,
    chunk_size: int = 1000,
    chunk_overlap: int = 200,
) -> list[str]:
    if method not in SUPPORTED_METHODS:
        raise ValueError(
            "Unsupported chunking method. Use 'auto', 'fixed', 'paragraph', "
            "'csv_rows', 'sections', or 'recursive'."
        )
    if method == "fixed":
        return chunk_text(text=text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    if method == "paragraph":
        return chunk_text_by_paragraphs(text=text, chunk_size=chunk_size)
    if method == "csv_rows":
        return chunk_csv_rows(text=text)
    if method == "sections":
        return chunk_text_by_sections(text=text, chunk_size=chunk_size)
    if method == "recursive":
        return chunk_text_recursive(
            text=text, chunk_size=chunk_size, chunk_overlap=chunk_overlap,
        )
    return chunk_text(text=text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)


def build_chunk_records(
    chunks: list[str],
    source_path: Path,
    method: str,
) -> list[dict]:
    return [
        {
            "chunk_index": index,
            "character_count": len(chunk),
            "text": chunk,
            "source_path": str(source_path),
            "chunking_method": method,
        }
        for index, chunk in enumerate(chunks)
    ]


def write_text_atomically(path: Path, text: str) -> Path:
    """Readers see either the complete previous artifact or the complete new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def write_chunks(path: Path, records: list[dict]) -> Path:
    return write_text_atomically(path, json.dumps(records, indent=2, ensure_ascii=False))
