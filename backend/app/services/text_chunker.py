import re
import csv
from io import StringIO

def chunk_text(
    text: str,
    chunk_size: int = 1000,
    chunk_overlap: int = 200,
) -> list[str]:
    cleaned_text = text.strip()

    if not cleaned_text:
        return []

    if chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be smaller than chunk_size.")

    chunks = []
    start = 0

    while start < len(cleaned_text):
        end = min(start + chunk_size, len(cleaned_text))
        chunk = cleaned_text[start:end].strip()

        if chunk:
            chunks.append(chunk)

        if end >= len(cleaned_text):
            break

        start += chunk_size - chunk_overlap

    return chunks


def split_long_paragraph(
    paragraph: str,
    chunk_size: int,
) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", paragraph.strip())

    chunks = []
    current_chunk = ""

    for sentence in sentences:
        if not sentence:
            continue

        if len(sentence) > chunk_size:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            chunks.extend(
                chunk_text(
                    text=sentence,
                    chunk_size=chunk_size,
                    chunk_overlap=0,
                )
            )
            continue

        possible_chunk = f"{current_chunk} {sentence}".strip()

        if len(possible_chunk) <= chunk_size:
            current_chunk = possible_chunk
        else:
            if current_chunk:
                chunks.append(current_chunk.strip())

            current_chunk = sentence

    if current_chunk:
        chunks.append(current_chunk.strip())

    return chunks
def is_heading(paragraph: str) -> bool:
    cleaned_paragraph = paragraph.strip()

    return (
        len(cleaned_paragraph) <= 100
        and "\n" not in cleaned_paragraph
        and not re.search(r"[.!?]$", cleaned_paragraph)
    )


def group_headings_with_content(paragraphs: list[str]) -> list[str]:
    grouped_paragraphs = []
    index = 0

    while index < len(paragraphs):
        current_paragraph = paragraphs[index].strip()

        if (
            is_heading(current_paragraph)
            and index + 1 < len(paragraphs)
        ):
            next_paragraph = paragraphs[index + 1].strip()

            grouped_paragraphs.append(
                f"{current_paragraph}\n\n{next_paragraph}"
            )

            index += 2
            continue

        grouped_paragraphs.append(current_paragraph)
        index += 1

    return grouped_paragraphs

def chunk_text_by_paragraphs(
    text: str,
    chunk_size: int = 1000,
) -> list[str]:
    cleaned_text = text.strip()

    if not cleaned_text:
        return []

    raw_paragraphs = re.split(r"\n\s*\n+", cleaned_text)

    paragraphs = group_headings_with_content(
    [
        paragraph
        for paragraph in raw_paragraphs
        if paragraph.strip()
    ]
)

    chunks = []
    current_chunk = ""

    for paragraph in paragraphs:
        paragraph = paragraph.strip()

        if not paragraph:
            continue

        if len(paragraph) > chunk_size:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            chunks.extend(
                split_long_paragraph(
                    paragraph=paragraph,
                    chunk_size=chunk_size,
                )
            )
            continue

        possible_chunk = f"{current_chunk}\n\n{paragraph}".strip()

        if len(possible_chunk) <= chunk_size:
            current_chunk = possible_chunk
        else:
            if current_chunk:
                chunks.append(current_chunk.strip())

            current_chunk = paragraph

    if current_chunk:
        chunks.append(current_chunk.strip())

    return chunks

def chunk_text_by_sections(
    text: str,
    chunk_size: int = 1000,
) -> list[str]:
    cleaned_text = text.strip()

    if not cleaned_text:
        return []

    section_patterns = [
        r"(?m)^\d+[.)]\s+.+$",
        r"(?m)^[A-Za-z]\.\s+.+$",
        r"(?m)^[A-Z][A-Z0-9 ]{2,60}$",
    ]

    matches = []
    first_match_pos = None

    for pattern in section_patterns:
        for match in re.finditer(pattern, cleaned_text):
            matches.append((match.start(), match.group()))
            if first_match_pos is None or match.start() < first_match_pos:
                first_match_pos = match.start()

    if first_match_pos is None:
        return chunk_text_by_paragraphs(text=text, chunk_size=chunk_size)

    sections = []
    matched_positions = sorted(set(pos for pos, _ in matches))

    for index, position in enumerate(matched_positions):
        start = position
        end = (
            matched_positions[index + 1]
            if index + 1 < len(matched_positions)
            else len(cleaned_text)
        )
        section_text = cleaned_text[start:end].strip()

        if not section_text:
            continue

        if len(section_text) <= chunk_size:
            sections.append(section_text)
        else:
            sections.extend(
                _recursive_split(
                    text=section_text,
                    chunk_size=chunk_size,
                    chunk_overlap=0,
                    separators=["\n\n", "\n", ". ", "! ", "? ", "; ", " "],
                )
            )

    return sections


def chunk_text_recursive(
    text: str,
    chunk_size: int = 1000,
    chunk_overlap: int = 200,
) -> list[str]:
    cleaned_text = text.strip()

    if not cleaned_text:
        return []

    separators = ["\n\n", "\n", ". ", "! ", "? ", "; ", " "]

    return _recursive_split(
        text=cleaned_text,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=separators,
    )


def _recursive_split(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
    separators: list[str],
) -> list[str]:
    if len(text) <= chunk_size:
        return [text] if text.strip() else []

    if not separators:
        return chunk_text(
            text=text,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

    separator = separators[0]
    remaining_separators = separators[1:]
    parts = re.split(f"({re.escape(separator)})", text)

    if len(parts) <= 1:
        return _recursive_split(
            text=text,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            separators=remaining_separators,
        )

    chunks = []
    current_chunk = ""

    for part in parts:
        candidate = f"{current_chunk}{part}"

        if len(candidate) <= chunk_size:
            current_chunk = candidate
            continue

        if current_chunk.strip():
            chunks.append(current_chunk.strip())

        if len(part) <= chunk_size:
            current_chunk = part
        else:
            current_chunk = ""
            chunks.extend(
                _recursive_split(
                    text=part,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                    separators=remaining_separators,
                )
            )

    if current_chunk.strip():
        chunks.append(current_chunk.strip())

    return [chunk for chunk in chunks if chunk]


def chunk_csv_rows(text: str) -> list[str]:
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    try:
        rows = (row for row in reader if row)  # Ignore blank records, not empty cells.
        headers = next(rows, None)
        if headers is None:
            return []
        chunks = []
        for row_number, values in enumerate(rows, start=1):
            if len(headers) != len(values):
                raise ValueError("CSV row has a different number of values than headers.")
            fields = [f"{header}: {value}" for header, value in zip(headers, values)]
            chunks.append("\n".join([f"CSV row: {row_number}", *fields]))
        return chunks
    except csv.Error as error:
        raise ValueError(f"Invalid CSV: {error}") from error
