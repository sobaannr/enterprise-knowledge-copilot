"""Extract embedded PDF text first; OCR only pages without sufficient text."""

import hashlib
from pathlib import Path

from copilot.models import Document


def extract_file(path: Path, ocr=False):
    if path.suffix.lower() in {".txt", ".md"}:
        return path.read_text(encoding="utf-8"), {"pages": 1, "ocr_pages": []}
    if path.suffix.lower() != ".pdf":
        raise ValueError("Supported formats: .txt, .md, .pdf")
    import pdfplumber

    texts, ocr_pages = [], []
    with pdfplumber.open(path) as reader:
        for i, page in enumerate(reader.pages):
            content = page.extract_text() or ""
            if len(content.strip()) < 30:
                if not ocr:
                    raise ValueError(f"Page {i + 1} has little text. Inspect it or rerun with --ocr.")
                import pytesseract

                content = pytesseract.image_to_string(page.to_image(resolution=200).original)
                ocr_pages.append(i + 1)
            if not content.strip():
                raise ValueError(f"No text extracted from page {i + 1}")
            texts.append(f"[Page {i + 1}]\n{content}")
    return "\n\n".join(texts), {"pages": len(texts), "ocr_pages": ocr_pages}


def upsert_document(session, tenant, doc_id, title, kind, body):
    """Insert or update a document by stable ID; changed content, title or kind bumps the revision."""
    key = doc_id if doc_id.startswith(f"{tenant}:") else f"{tenant}:{doc_id}"
    doc = session.get(Document, key)
    if doc and doc.tenant != tenant:
        raise ValueError("Document ID belongs to another tenant")
    if doc:
        if doc.body != body or doc.title != title or doc.kind != kind:
            doc.body, doc.title, doc.kind = body, title, kind
            doc.revision += 1
    else:
        doc = Document(id=key, tenant=tenant, title=title, kind=kind, body=body)
        session.add(doc)
    session.flush()
    return {"id": doc.id, "revision": doc.revision}


def ingest(session, path, tenant, title=None, kind="product", ocr=False, doc_id=None):
    """Ingest a file. Pass doc_id for a stable ID; otherwise the ID derives from the absolute path."""
    path = Path(path)
    body, stats = extract_file(path, ocr)
    if not body.strip():
        raise ValueError("No text extracted")
    key = doc_id or f"upload-{hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:20]}"
    result = upsert_document(session, tenant, key, title or path.stem, kind, body)
    session.commit()
    return {**result, **stats}
