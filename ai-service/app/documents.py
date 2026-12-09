"""Document intelligence: file -> text -> structured invoice JSON (rules first, LLM only for gaps)."""
from __future__ import annotations

import io
import json
import re
from datetime import datetime

from .llm import LLMUnavailable

REQUIRED = ("vendor", "invoice_number", "invoice_date", "subtotal", "tax", "total")
_NUM = r"([-+]?[\d,]*\.?\d+)"
_CUR = r"(?:₹|rs\.?|inr)?\s*"


def to_number(value) -> float | None:
    if value is None:
        return None
    s = re.sub(r"[₹,\s]|rs\.?|inr", "", str(value), flags=re.I)
    try:
        return float(s)
    except ValueError:
        return None


def norm_date(value) -> str | None:
    if not value:
        return None
    s = str(value).strip().rstrip(".,")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES_PER_REQUEST = 20
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg")
ALLOWED_EXTENSIONS = (".pdf", ".xlsx", ".csv", ".txt", ".md") + IMAGE_EXTENSIONS


def validate_upload(filename: str, data: bytes) -> None:
    """Size, extension and content-signature checks. Raises ValueError with a user-readable message."""
    name = (filename or "").lower()
    if not name.endswith(ALLOWED_EXTENSIONS):
        raise ValueError(f"Unsupported file type: {filename} (use {', '.join(ALLOWED_EXTENSIONS)})")
    if not data:
        raise ValueError(f"{filename} is empty")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"{filename} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    if name.endswith(".pdf") and not data.startswith(b"%PDF-"):
        raise ValueError(f"{filename} is not a real PDF file")
    if name.endswith(".xlsx") and not data.startswith(b"PK\x03\x04"):
        raise ValueError(f"{filename} is not a real Excel (.xlsx) file")
    if name.endswith(".png") and not data.startswith(b"\x89PNG"):
        raise ValueError(f"{filename} is not a real PNG image")
    if name.endswith((".jpg", ".jpeg")) and not data.startswith(b"\xff\xd8"):
        raise ValueError(f"{filename} is not a real JPEG image")
    if name.endswith((".txt", ".md", ".csv")) and b"\x00" in data[:2048]:
        raise ValueError(f"{filename} looks like a binary file, not text")


# ---------------------------------------------------------------- OCR (optional, free: Tesseract)
class OCRUnavailable(RuntimeError):
    """OCR packages or the Tesseract program are not installed."""


def default_ocr(image_bytes: bytes) -> str:
    """Tesseract via pytesseract. Needs: pip install pytesseract pillow, plus the Tesseract program (free)."""
    try:
        import pytesseract
        from PIL import Image
    except ImportError as exc:
        raise OCRUnavailable("OCR needs: pip install pytesseract pillow, and the Tesseract program "
                             "(https://github.com/UB-Mannheim/tesseract/wiki)") from exc
    try:
        return pytesseract.image_to_string(Image.open(io.BytesIO(image_bytes)))
    except pytesseract.TesseractNotFoundError as exc:
        raise OCRUnavailable("Tesseract program not found. Install it and add it to PATH.") from exc


def _pdf_page_images(data: bytes) -> list[bytes]:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise OCRUnavailable("Scanned PDFs need: pip install pypdfium2 pytesseract pillow") from exc
    pdf = pdfium.PdfDocument(data)
    out = []
    for page in pdf:
        buf = io.BytesIO()
        page.render(scale=2).to_pil().save(buf, format="PNG")
        out.append(buf.getvalue())
    return out


def extract_text(filename: str, data: bytes, ocr=None) -> str:
    """Returns text. `ocr` is an injectable callable(bytes)->str (used in tests); defaults to Tesseract."""
    return extract_text_with_meta(filename, data, ocr)[0]


def extract_text_with_meta(filename: str, data: bytes, ocr=None) -> tuple[str, dict]:
    """Returns (text, meta) where meta = {'ocr': bool}. Scanned PDFs and images fall back to OCR."""
    validate_upload(filename, data)
    ocr = ocr or default_ocr
    name = filename.lower()
    if name.endswith(IMAGE_EXTENSIONS):
        return ocr(data), {"ocr": True}
    if name.endswith((".txt", ".md", ".csv")):
        return data.decode("utf-8", errors="replace"), {"ocr": False}
    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("Install pypdf to read PDFs: pip install pypdf") from exc
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        if len(text.strip()) < 20:  # no text layer: it is a scan
            return "\n".join(ocr(img) for img in _pdf_page_images(data)), {"ocr": True}
        return text, {"ocr": False}
    if name.endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("Install openpyxl to read Excel: pip install openpyxl") from exc
        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        lines = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) for c in row if c is not None]
                if cells:
                    lines.append(" | ".join(cells))
        return "\n".join(lines), {"ocr": False}
    raise ValueError(f"Unsupported file type: {filename} (use .pdf, .xlsx, .csv, .txt or .md)")


def _find(pattern: str, text: str, flags=re.I | re.M):
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else None


def parse_invoice_text(text: str) -> dict:
    """Rule-based extraction. Deterministic, free, and good enough for template-like invoices."""
    inv: dict = {
        "vendor": _find(r"^\s*(?:vendor|supplier|sold by|from)\s*[:\-]\s*(.+?)\s*$", text),
        "gstin": (_find(r"\bGSTIN\b\s*(?:of\s+\w+)?\s*[:\-]?\s*([0-9A-Za-z]{10,16})", text) or "").upper() or None,
        "invoice_number": _find(r"invoice\s*(?:no\.?|number|#)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-/]*)", text),
        "invoice_date": norm_date(_find(r"invoice\s*date\s*[:\-]?\s*(.+?)\s*$", text)),
        "due_date": norm_date(_find(r"due\s*date\s*[:\-]?\s*(.+?)\s*$", text)),
        "subtotal": to_number(_find(rf"sub\s*-?\s*total\s*[:\-]?\s*{_CUR}{_NUM}", text)),
    }

    # Tax lines: "GST (18%): 9000", "CGST 9%: 4500", "SGST 9%: 4500", "IGST @ 18%: 9000"
    tax_total, rate_total, found = 0.0, 0.0, False
    for line in re.findall(r"^\s*((?:cgst|sgst|igst|gst|tax)\b.*)$", text, re.I | re.M):
        amount = re.search(rf"[:\-]\s*{_CUR}{_NUM}\s*$", line)
        if not amount:
            continue
        found = True
        tax_total += to_number(amount.group(1)) or 0.0
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", line)
        if pct:
            rate_total += float(pct.group(1))
    inv["tax"] = round(tax_total, 2) if found else None
    inv["tax_rate"] = rate_total or None

    totals = re.findall(rf"^\s*(?:grand\s*)?total(?:\s*(?:amount|due|payable))?\s*[:\-]?\s*{_CUR}{_NUM}\s*$", text, re.I | re.M)
    inv["total"] = to_number(totals[-1]) if totals else None

    items = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 4:
            qty, rate, amount = (to_number(p) for p in parts[1:])
            if None not in (qty, rate, amount):
                items.append({"description": parts[0], "qty": qty, "rate": rate, "amount": amount})
    inv["line_items"] = items
    return inv


def _missing(inv: dict) -> list[str]:
    return [k for k in REQUIRED if inv.get(k) in (None, "")]


def extract_invoice(text: str, llm=None, prompt: str | None = None, ocr_used: bool = False) -> dict:
    """Rules first; if required fields are missing and an LLM is available, ask it for just those fields."""
    inv = parse_invoice_text(text)
    inv["extraction"] = "rules"
    # Per-field confidence: a field found by a labelled rule is trusted more than one the LLM filled in; OCR lowers both.
    base = 0.8 if ocr_used else 0.97
    conf = {k: base for k in REQUIRED + ("gstin", "due_date") if inv.get(k) not in (None, "")}
    missing = _missing(inv)
    if missing and llm is not None and prompt:
        try:
            res = llm.chat(
                [{"role": "system", "content": prompt}, {"role": "user", "content": text[:6000]}],
                json_mode=True, label="invoice_extraction",
            )
            data = json.loads(res.text)
            for key in missing:
                value = data.get(key)
                if key.endswith("date"):
                    value = norm_date(value)
                elif key in ("subtotal", "tax", "total"):
                    value = to_number(value)
                if value not in (None, ""):
                    inv[key] = value
                    conf[key] = 0.55 if not ocr_used else 0.45
                    inv["extraction"] = "rules+llm"
        except (LLMUnavailable, json.JSONDecodeError, AttributeError, TypeError):
            pass  # keep rule-based result; missing fields are reported to the user
    inv["missing"] = _missing(inv)
    inv["field_confidence"] = conf
    inv["ocr_used"] = ocr_used
    inv["confidence"] = round(sum(conf.get(k, 0.0) for k in REQUIRED) / len(REQUIRED), 2)  # 0 for any missing required field
    return inv
