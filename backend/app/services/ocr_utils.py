def extract_text_with_ocr(file_path, page_texts: list[str] | None = None) -> str:
    """Extract text from scanned PDFs using OCR.

    Uses pytesseract if available. Falls back to empty string if OCR
    is not installed so the main pipeline can continue.
    """
    try:
        import fitz
        import pytesseract
        from PIL import Image
    except ImportError:
        return ""

    try:
        if page_texts and any(page.strip() for page in page_texts):
            return ""

        combined_pages = []

        with fitz.open(file_path) as document:
            if len(document) > 10:
                return ""
            for page in document:
                scale = min(2.0, 2000 / max(page.rect.width, page.rect.height))
                page_image = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB)
                with Image.frombytes(
                    "RGB", (page_image.width, page_image.height), page_image.samples,
                ) as image:
                    combined_pages.append(pytesseract.image_to_string(image, timeout=5))

        return "\n\n".join(combined_pages)

    except Exception:
        return ""
