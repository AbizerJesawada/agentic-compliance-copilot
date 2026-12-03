from pathlib import Path
import csv
from zipfile import ZipFile

from docx import Document
import fitz

MAX_PDF_PAGES = 100
MAX_DOCX_EXPANDED_BYTES = 40 * 1024 * 1024



def extract_text_from_file(file_path: Path) -> str:
    file_extension = file_path.suffix.lower()

    if file_extension == ".txt":
        return extract_text_from_txt(file_path)

    if file_extension == ".csv":
        return extract_text_from_csv(file_path)

    if file_extension == ".pdf":
        return extract_text_from_pdf(file_path)

    if file_extension == ".docx":
        return extract_text_from_docx(file_path)

    raise ValueError(f"Unsupported file type: {file_extension}")


def extract_text_from_txt(file_path: Path) -> str:
    return file_path.read_text(encoding="utf-8", errors="ignore")


def extract_text_from_csv(file_path: Path) -> str:
    rows = []

    with file_path.open("r", encoding="utf-8", errors="ignore", newline="") as csv_file:
        reader = csv.reader(csv_file)

        for row in reader:
            rows.append(" | ".join(row))

    return "\n".join(rows)


def extract_text_from_pdf(file_path: Path) -> str:
    with fitz.open(file_path) as document:
        if len(document) > MAX_PDF_PAGES:
            raise ValueError("PDF exceeds the page limit.")
        return "\n\n".join(page.get_text("text") for page in document)


def extract_text_from_docx(file_path: Path) -> str:
    with ZipFile(file_path) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_DOCX_EXPANDED_BYTES:
            raise ValueError("DOCX exceeds the expanded file size limit.")
    document = Document(str(file_path))
    paragraphs = []

    for paragraph in document.paragraphs:
        if paragraph.text.strip():
            paragraphs.append(paragraph.text)

    return "\n".join(paragraphs)
