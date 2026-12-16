"""Accounts payable: invoices in a Drive folder become lines on the APs tab.

Each document gets one Gemini call, sent in the cheapest form that works:

- A PDF with a text layer is sent as its text, which costs fewer tokens than
  the page itself (about 450 instead of 560 for a typical page).
- A scanned PDF or an image has no text to pull out, so it is sent as a picture.
- A spreadsheet is sent as text, since Gemini can't open Excel files.

When the answer is missing the vendor or amount, the document is
read once more as a picture: a text PDF whose vendor is only in its logo, or a
faint scan, which then gets a high-resolution look. Only those documents pay twice.
"""

import base64
import csv
import io
import json
import re
from datetime import date, datetime

import requests
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload
from pypdf import PdfReader, PdfWriter

from config import (
    AP_FOLDER_ID,
    AP_SHEET_ID,
    AP_SHEET_URL,
    AP_TAB,
    DRIVE_SCOPES,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    GEMINI_THINKING,
)
from extract_po import ExtractError, _message, log_gemini_usage
from rows import clean_text
from sheet import SheetError, credentials, tab_range

PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS = "application/vnd.ms-excel"
CSV = "text/csv"
GOOGLE_SHEET = "application/vnd.google-apps.spreadsheet"
GOOGLE_FOLDER = "application/vnd.google-apps.folder"
IMAGES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
CONVERTED_IMAGES = {"image/tiff", "image/bmp", "image/gif"}
KINDS = {PDF: "PDF", XLSX: "Excel", XLS: "Excel", CSV: "CSV", GOOGLE_SHEET: "Google Sheet"}

MAX_BYTES = 30 * 1024 * 1024
# Long documents are cut to their first and last pages: the totals and terms are there.
FIRST_PAGES = 8
LAST_PAGES = 2
MAX_TEXT = 30_000
# A PDF is read as text only when every page has at least this much text.
# Fewer characters means a scan, or a page that is mostly a picture.
TEXT_PAGE_MIN = 40

PROMPT = """You read one accounts-payable document sent to Cincinnati Valve Company: usually a vendor invoice, sometimes a scan of a paper invoice or a spreadsheet. Return these fields:
- Vendor: the company that issued the document and is owed the money. Never Cincinnati Valve Company, CVC or Lunkenheimer: they are the customer.
- Invoice Number: the invoice number as printed. Not a purchase order, customer, account or tracking number.
- Invoice Date: the date of the invoice, as MM-DD-YYYY.
- Amount: the amount still to pay on this document, including tax and shipping: the total, minus any deposit or earlier payment the document subtracts (balance due, remaining balance). A plain number with a dot for decimals and no currency sign or thousands separator. A credit is negative.
- Due Date: the date payment is due, as MM-DD-YYYY. Use the due date printed on the document. When none is printed but the terms or other text say when payment is due (Net 30, due in one week, due on receipt), work out that date from the invoice date. When nothing on the document says when payment is due, use an empty string: never assume usual terms.
Use an empty string for anything the document does not show. Never guess."""

FIELDS = ("Vendor", "Invoice Number", "Invoice Date", "Amount", "Due Date")
SCHEMA = {
    "type": "OBJECT",
    "properties": {field: {"type": "STRING"} for field in FIELDS},
    "required": list(FIELDS),
    "propertyOrdering": list(FIELDS),
}


class APError(Exception):
    pass


def list_documents() -> dict:
    """The documents to read in the AP folder, and the files that can't be read."""
    files = []
    page = None
    try:
        drive = _drive()
        while True:
            answer = drive.files().list(
                q=f"'{AP_FOLDER_ID}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, size)",
                orderBy="name",
                pageSize=200,
                pageToken=page,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            files.extend(answer.get("files") or [])
            page = answer.get("nextPageToken")
            if not page:
                break
    except HttpError as error:
        raise APError(_drive_problem(error)) from error
    documents, skipped = [], []
    for item in files:
        mime = item.get("mimeType", "")
        if mime == GOOGLE_FOLDER:
            continue
        if _kind(mime, item.get("name", "")) is None:
            skipped.append({"name": item.get("name", ""), "reason": "this kind of file can't be read"})
        elif int(item.get("size") or 0) > MAX_BYTES:
            skipped.append({"name": item.get("name", ""), "reason": "larger than 30 MB"})
        else:
            documents.append({"id": item["id"], "name": item.get("name", "")})
    return {"documents": documents, "skipped": skipped}


def read_document(file_id: str) -> dict:
    """One APs line for one Drive file."""
    if not re.fullmatch(r"[\w-]{10,200}", str(file_id or "")):
        raise APError("That is not a Drive file.")
    try:
        drive = _drive()
        meta = drive.files().get(fileId=file_id, fields="id, name, mimeType, parents", supportsAllDrives=True).execute()
        if AP_FOLDER_ID not in (meta.get("parents") or []):
            raise APError("That file is not in the AP folder.")
        mime = meta.get("mimeType", "")
        kind = _kind(mime, meta.get("name", ""))
        if kind is None:
            raise APError("This kind of file can't be read.")
        content = _download(drive, file_id, mime)
    except HttpError as error:
        raise APError(_drive_problem(error)) from error
    part, picture = document_part(kind, mime, content)
    name = meta.get("name", "")
    found = _ask_gemini(part, name=name)
    if not _complete(found) and kind in ("pdf", "image"):
        if picture:
            # A faint scan or small print: one more look at high resolution.
            found = _ask_gemini(part, "MEDIA_RESOLUTION_HIGH", name)
        else:
            # The text missed something, such as a vendor name that is only in the logo.
            found = _ask_gemini(_inline(PDF, _short_pdf(content)), name=name)
    return ap_line(found)


def _complete(found: dict) -> bool:
    # Not the invoice number: utility and phone bills often have none, and a second
    # look can't find what isn't printed.
    return all(str(found.get(field) or "").strip() for field in ("Vendor", "Amount"))


def document_part(kind: str, mime: str, content: bytes) -> tuple[dict, bool]:
    """What Gemini is sent for a file, and whether it is a picture of the document."""
    if kind == "pdf":
        text = pdf_text(content)
        if text:
            return {"text": "The document, as text:\n" + text}, False
        return _inline(PDF, _short_pdf(content)), True
    if kind == "image":
        if mime in CONVERTED_IMAGES:
            return _inline("image/png", _png(content)), True
        return _inline(mime, content), True
    return {"text": "The document, as text:\n" + sheet_text(kind, content)}, False


def pdf_text(content: bytes) -> str:
    """The PDF's text, or "" when any page is a scan or mostly a picture."""
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(content)) as document:
            pages = document.pages
            if len(pages) > FIRST_PAGES + LAST_PAGES:
                pages = [*pages[:FIRST_PAGES], *pages[-LAST_PAGES:]]
            texts = [page.extract_text() or "" for page in pages]
    except Exception:
        return ""
    if not texts or any(len(text.strip()) < TEXT_PAGE_MIN for text in texts):
        return ""
    return "\n\n".join(texts)[:MAX_TEXT]


def ap_line(found: dict) -> dict:
    """Gemini's answer as an APs line, with dates and the amount checked."""
    invoice_date = _date(found.get("Invoice Date"))
    due = _date(found.get("Due Date"))
    return {
        "vendor": clean_text(found.get("Vendor")).lstrip("'"),
        "invoice": clean_text(found.get("Invoice Number")).lstrip("'"),
        "date": invoice_date.isoformat() if invoice_date else "",
        "amount": _amount(found.get("Amount")),
        "due": due.isoformat() if due else "",
    }


def write_lines(lines) -> dict:
    """Add the lines under the last filled row of the APs tab.

    Only VENDOR, INV#, INV DATE, AMOUNT (A to D) and DUE DATE (G) are written,
    so PO ATTACHED, RECEIPT ATTACHED, CHECK NO and REMARKS keep whatever is there.
    """
    values = [_sheet_values(line) for line in lines if isinstance(line, dict)]
    values = [row for row in values if any(row)]
    if not values:
        raise APError("There is nothing to add to the spreadsheet.")
    try:
        sheets = build("sheets", "v4", credentials=credentials(), cache_discovery=False)
        existing = sheets.spreadsheets().values().get(
            spreadsheetId=AP_SHEET_ID, range=tab_range("A:I", AP_TAB)
        ).execute().get("values") or []
        start = max(_last_filled(existing) + 1, 2)
        end = start + len(values) - 1
        sheets.spreadsheets().values().batchUpdate(
            spreadsheetId=AP_SHEET_ID,
            body={
                "valueInputOption": "USER_ENTERED",
                "data": [
                    {"range": tab_range(f"A{start}:D{end}", AP_TAB), "values": [row[:4] for row in values]},
                    {"range": tab_range(f"G{start}:G{end}", AP_TAB), "values": [[row[4]] for row in values]},
                ],
            },
        ).execute()
    except SheetError as error:
        raise APError(str(error)) from error
    except HttpError as error:
        status = getattr(error.resp, "status", "")
        raise APError(f"The AP spreadsheet rejected the update ({status}).") from error
    return {"written": len(values), "url": AP_SHEET_URL}


def sheet_text(kind: str, content: bytes) -> str:
    """Every non-empty row of every sheet, as comma-separated text."""
    lines = []
    if kind == "xlsx":
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        for sheet in book.worksheets:
            lines.append(f"# {sheet.title}")
            lines.extend(_csv_line(row) for row in sheet.iter_rows(values_only=True))
    elif kind == "xls":
        import xlrd

        book = xlrd.open_workbook(file_contents=content)
        for sheet in book.sheets():
            lines.append(f"# {sheet.name}")
            for index in range(sheet.nrows):
                cells = []
                for cell in sheet.row(index):
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        cells.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                    else:
                        cells.append(cell.value)
                lines.append(_csv_line(cells))
    else:
        text = content.decode("utf-8-sig", errors="replace")
        lines.extend(_csv_line(row) for row in csv.reader(io.StringIO(text)))
    return "\n".join(line for line in lines if line.strip(", "))[:MAX_TEXT]


def _ask_gemini(part: dict, resolution: str = "", name: str = "") -> dict:
    if not GEMINI_API_KEY:
        raise ExtractError("Set GEMINI_API_KEY before reading invoices.")
    config = {"responseMimeType": "application/json", "responseSchema": SCHEMA, "thinkingConfig": GEMINI_THINKING}
    if resolution:
        config["mediaResolution"] = resolution
    response = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
        headers={"x-goog-api-key": GEMINI_API_KEY},
        json={"contents": [{"parts": [part, {"text": _prompt(name)}]}], "generationConfig": config},
        timeout=120,
    )
    if not response.ok:
        raise ExtractError(_message(response), f"Gemini API answered HTTP {response.status_code}: {_message(response)}")
    body = response.json()
    log_gemini_usage("read invoice" + (f", {resolution.split('_')[-1].lower()} resolution" if resolution else ""), body)
    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        found = json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ExtractError("Gemini could not read this document.", f"Gemini's reply could not be read: {error}") from error
    if not isinstance(found, dict):
        raise ExtractError("Gemini could not read this document.", "Gemini's reply is not an object.")
    return found


def _prompt(name: str) -> str:
    """The prompt, with the file name: names such as "Remaining Balance" are good hints."""
    name = " ".join(str(name or "").split())[:200]
    return f"{PROMPT}\nThe file is named: {name}" if name else PROMPT


def _drive():
    return build("drive", "v3", credentials=credentials(DRIVE_SCOPES), cache_discovery=False)


def _download(drive, file_id: str, mime: str) -> bytes:
    if mime == GOOGLE_SHEET:
        return drive.files().export(fileId=file_id, mimeType=CSV).execute()
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, drive.files().get_media(fileId=file_id, supportsAllDrives=True))
    done = False
    while not done:
        _status, done = downloader.next_chunk()
        if buffer.tell() > MAX_BYTES:
            raise APError("The file is larger than 30 MB.")
    return buffer.getvalue()


def _drive_problem(error: HttpError) -> str:
    status = getattr(error.resp, "status", "")
    if "accessNotConfigured" in str(getattr(error, "content", b"")):
        return "The Google Drive API is turned off in the app's Google Cloud project. See Setup in the README."
    if status in (401, 403):
        return "The app is not allowed to read the AP Drive folder. See Setup in the README."
    if status == 404:
        return "The AP Drive folder or file was not found. It may have been moved or deleted."
    return f"Google Drive answered with an error ({status})."


def _kind(mime: str, name: str):
    if mime == PDF:
        return "pdf"
    if mime in IMAGES or mime in CONVERTED_IMAGES:
        return "image"
    if mime == XLSX or name.lower().endswith(".xlsx"):
        return "xlsx"
    if mime == XLS or name.lower().endswith(".xls"):
        return "xls"
    if mime in (CSV, GOOGLE_SHEET) or name.lower().endswith(".csv"):
        return "csv"
    return None


def _inline(mime: str, content: bytes) -> dict:
    return {"inline_data": {"mime_type": mime, "data": base64.standard_b64encode(content).decode("ascii")}}


def _short_pdf(content: bytes) -> bytes:
    """The PDF, or only its first and last pages when it is long."""
    try:
        reader = PdfReader(io.BytesIO(content))
        count = len(reader.pages)
    except Exception:
        return content
    if count <= FIRST_PAGES + LAST_PAGES:
        return content
    writer = PdfWriter()
    for index in [*range(FIRST_PAGES), *range(count - LAST_PAGES, count)]:
        writer.add_page(reader.pages[index])
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _png(content: bytes) -> bytes:
    from PIL import Image

    output = io.BytesIO()
    with Image.open(io.BytesIO(content)) as picture:
        picture.convert("RGB").save(output, "PNG")
    return output.getvalue()


def _csv_line(cells) -> str:
    output = io.StringIO()
    # Runs of spaces and line breaks inside a cell are squeezed to one space: every character costs tokens.
    csv.writer(output).writerow(["" if cell is None else " ".join(str(cell).split()) for cell in cells])
    return output.getvalue().rstrip("\r\n")


def _date(value):
    text = str(value or "").strip()
    for pattern in ("%m-%d-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            parsed = datetime.strptime(text, pattern).date()
        except ValueError:
            continue
        return parsed if 2000 <= parsed.year <= 2100 else None
    return None


def _amount(value) -> str:
    text = str(value if value is not None else "").replace(",", "").replace("$", "").strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    return text if re.fullmatch(r"-?\d+(\.\d+)?", text) else ""


def _sheet_values(line: dict) -> list[str]:
    """[VENDOR, INV#, INV DATE, AMOUNT, DUE DATE] as typed into the sheet.

    The apostrophe keeps text as text: invoice 00123 keeps its zeros and never
    turns into a number or a date.
    """
    vendor = clean_text(line.get("vendor")).lstrip("'")
    invoice = clean_text(line.get("invoice")).lstrip("'")
    return [
        f"'{vendor}" if vendor else "",
        f"'{invoice}" if invoice else "",
        _sheet_date(line.get("date")),
        _amount(line.get("amount")),
        _sheet_date(line.get("due")),
    ]


def _sheet_date(value) -> str:
    try:
        parsed = date.fromisoformat(str(value or ""))
    except ValueError:
        return ""
    return f"{parsed.month}/{parsed.day}/{parsed.year}"


def _last_filled(rows: list[list]) -> int:
    """The number of the last row with anything in A to I (1 for the header)."""
    last = 1
    for index, row in enumerate(rows, start=1):
        if any(str(cell).strip() for cell in row):
            last = index
    return last
