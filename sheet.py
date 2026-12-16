"""Append reviewed lines to the shared POs spreadsheet."""

import json
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from config import (
    GOOGLE_IMPERSONATE,
    GOOGLE_SERVICE_ACCOUNT_JSON,
    SCOPES,
    SHEET_ID,
    SHEET_TAB,
    SHEET_URL,
)
from rows import build_sheet_values, partition_new, validate_rows

logger = logging.getLogger("purchase_desk")


class SheetError(Exception):
    pass


def credentials(scopes=None):
    if not GOOGLE_SERVICE_ACCOUNT_JSON:
        raise SheetError("Set GOOGLE_SERVICE_ACCOUNT_JSON to the service account JSON.")
    try:
        info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
    except json.JSONDecodeError as error:
        raise SheetError("GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON.") from error
    creds = service_account.Credentials.from_service_account_info(info, scopes=scopes or SCOPES)
    if GOOGLE_IMPERSONATE:
        creds = creds.with_subject(GOOGLE_IMPERSONATE)
    return creds


def tab_range(cells: str, tab: str) -> str:
    title = tab.replace("'", "''")
    return f"'{title}'!{cells}"


def current_year() -> int:
    return datetime.now(ZoneInfo("America/New_York")).year


def pick_tab(titles: list[str], configured: str, year: int) -> tuple[str, str]:
    """The tracking tab for this year, and a note when it had to fall back.

    The tab is named after its year (PO/SO/INV TRACKING 2026) and a new one is
    made each January. This year's tab wins. If it doesn't exist yet, the newest
    earlier year's tab is used, with a note saying so. A name without a year is
    used as it is.
    """
    found = re.search(r"(?<!\d)20\d\d(?!\d)", configured)
    if not found:
        return configured, ""
    before, after = configured[:found.start()], configured[found.end():]
    wanted = f"{before}{year}{after}"
    if wanted in titles:
        return wanted, ""
    pattern = re.compile(rf"{re.escape(before)}(20\d\d){re.escape(after)}")
    earlier = sorted(
        (int(match.group(1)), title)
        for title in titles
        if (match := pattern.fullmatch(title)) and int(match.group(1)) < year
    )
    if not earlier:
        raise SheetError(f"The spreadsheet has no tab named {wanted}.")
    used = earlier[-1][1]
    return used, f"There is no {wanted} tab yet, so the lines went to {used}."


def tracking_tab(sheets) -> tuple[str, int, str]:
    """(tab title, its sheet id, note) for this year's tracking tab."""
    meta = sheets.spreadsheets().get(spreadsheetId=SHEET_ID, fields="sheets.properties").execute()
    ids = {sheet["properties"]["title"]: sheet["properties"]["sheetId"] for sheet in meta.get("sheets") or []}
    title, note = pick_tab(list(ids), SHEET_TAB, current_year())
    return title, ids[title], note


# Column M (Sales Amount) and the tab's width through AC (Backlog Note).
SALES_AMOUNT_COLUMN = 12
SHEET_WIDTH = 29
LAST_WRITTEN_COLUMN = "T"


def _cell(row, index) -> str:
    if index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()


def row_is_open(row) -> bool:
    """A row can be reused when it is empty, or when column M is only the $0.00 formula."""
    for index in range(SHEET_WIDTH):
        value = _cell(row, index)
        if index == SALES_AMOUNT_COLUMN:
            if value not in ("", "$0.00"):
                return False
        elif value:
            return False
    return True


def first_writable_row(existing, count: int) -> int:
    needed = max(count, 1)
    start = 1
    limit = len(existing) + needed
    while start <= limit:
        if all(
            row_is_open(existing[start + offset] if start + offset < len(existing) else [])
            for offset in range(needed)
        ):
            return start + 1
        start += 1
    return len(existing) + 1


def existing_po_numbers(sheets, tab: str) -> set[str]:
    result = sheets.spreadsheets().values().get(spreadsheetId=SHEET_ID, range=tab_range("B:B", tab)).execute()
    numbers = set()
    for row in result.get("values") or []:
        if not row:
            continue
        number = str(row[0]).strip()
        if number and number != "CUSTOMER PO #":
            numbers.add(number)
    return numbers


def plain_format(sheets, sheet_id: int, start: int, end: int) -> None:
    solid_border = {"style": "SOLID", "width": 1, "color": {"red": 0, "green": 0, "blue": 0}}

    def cell_range(first_column: int, last_column: int) -> dict:
        return {
            "sheetId": sheet_id,
            "startRowIndex": start - 1,
            "endRowIndex": end,
            "startColumnIndex": first_column,
            "endColumnIndex": last_column,
        }

    sheets.spreadsheets().batchUpdate(
        spreadsheetId=SHEET_ID,
        body={"requests": [
            {
                "repeatCell": {
                    "range": cell_range(0, 13),
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": {"red": 1, "green": 1, "blue": 1},
                            "horizontalAlignment": "CENTER",
                            "verticalAlignment": "MIDDLE",
                            "wrapStrategy": "OVERFLOW_CELL",
                            "textFormat": {
                                "foregroundColor": {"red": 0, "green": 0, "blue": 0},
                                "fontFamily": "Arial",
                                "fontSize": 10,
                                "bold": False,
                                "italic": False,
                                "underline": False,
                                "strikethrough": False,
                            },
                            "borders": {
                                "top": solid_border,
                                "bottom": solid_border,
                                "left": solid_border,
                                "right": solid_border,
                            },
                        }
                    },
                    "fields": ",".join([
                        "userEnteredFormat.backgroundColor",
                        "userEnteredFormat.horizontalAlignment",
                        "userEnteredFormat.verticalAlignment",
                        "userEnteredFormat.wrapStrategy",
                        "userEnteredFormat.textFormat",
                        "userEnteredFormat.borders",
                    ]),
                }
            },
            {
                "repeatCell": {
                    "range": cell_range(13, 20),
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "CENTER",
                            "verticalAlignment": "MIDDLE",
                        }
                    },
                    "fields": "userEnteredFormat.horizontalAlignment,userEnteredFormat.verticalAlignment",
                }
            },
            {
                "repeatCell": {
                    "range": cell_range(4, 5),
                    "cell": {"userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "m/d/yyyy"}}},
                    "fields": "userEnteredFormat.numberFormat",
                }
            },
            {
                "repeatCell": {
                    "range": cell_range(8, 11),
                    "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "General"}}},
                    "fields": "userEnteredFormat.numberFormat",
                }
            },
            {
                "repeatCell": {
                    "range": cell_range(11, 13),
                    "cell": {"userEnteredFormat": {"numberFormat": {"type": "CURRENCY", "pattern": '"$"#,##0.00'}}},
                    "fields": "userEnteredFormat.numberFormat",
                }
            },
        ]},
    ).execute()


def append_purchase_orders(raw_rows, sales_order_number: str = "") -> dict:
    rows = validate_rows(raw_rows)
    try:
        sheets = build("sheets", "v4", credentials=credentials(), cache_discovery=False)
        tab, sheet_id, note = tracking_tab(sheets)
        known = existing_po_numbers(sheets, tab)
        fresh, skipped = partition_new(rows, known)
        if fresh:
            existing = sheets.spreadsheets().values().get(
                spreadsheetId=SHEET_ID,
                range=tab_range("A:AC", tab),
                valueRenderOption="FORMATTED_VALUE",
            ).execute()
            start = first_writable_row(existing.get("values") or [], len(fresh))
            values = build_sheet_values(fresh, start, sales_order_number)
            end = start + len(values) - 1
            sheets.spreadsheets().values().update(
                spreadsheetId=SHEET_ID,
                range=tab_range(f"A{start}:{LAST_WRITTEN_COLUMN}{end}", tab),
                valueInputOption="USER_ENTERED",
                body={"values": values},
            ).execute()
            try:
                plain_format(sheets, sheet_id, start, end)
            except (HttpError, SheetError):
                logger.exception("row formatting failed after the lines were written")
    except SheetError:
        raise
    except HttpError as error:
        status = getattr(error.resp, "status", "")
        raise SheetError(f"The spreadsheet rejected the update ({status}).") from error
    except (json.JSONDecodeError, OSError, ValueError) as error:
        raise SheetError(str(error)) from error
    result = {"written": len(fresh), "skipped": skipped, "url": SHEET_URL}
    if note:
        # Shown in the result banner, which turns orange so it gets noticed.
        result["message"] = note
    return result
