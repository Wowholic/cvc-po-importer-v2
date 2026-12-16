import io
import unittest
from unittest import mock

from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter

import ap
from test_highlight import make_pdf
from ap import _kind, _last_filled, _sheet_values, _short_pdf, ap_line, document_part, sheet_text


def found(**fields):
    base = {"Vendor": "UPS", "Invoice Number": "E43857506", "Invoice Date": "12-12-2026",
            "Amount": "83.02", "Due Date": ""}
    return {**base, **fields}


class LineTest(unittest.TestCase):
    def test_geminis_due_date_is_used(self):
        self.assertEqual(ap_line(found(**{"Due Date": "12-21-2026"}))["due"], "2026-12-21")

    def test_no_due_date_stays_empty(self):
        self.assertEqual(ap_line(found())["due"], "")

    def test_bad_values_are_dropped(self):
        line = ap_line(found(**{"Invoice Date": "sometime", "Amount": "$1,250.50", "Due Date": "soon"}))
        self.assertEqual((line["date"], line["amount"], line["due"]), ("", "1250.50", ""))
        self.assertEqual(ap_line(found(Amount="(42.00)"))["amount"], "-42.00")
        self.assertEqual(ap_line(found(Amount="about 40"))["amount"], "")


class SheetValuesTest(unittest.TestCase):
    def test_values_as_typed_into_the_sheet(self):
        line = {"vendor": "UPS", "invoice": "00123", "date": "2026-12-12", "amount": "83.02", "due": "2026-12-21"}
        self.assertEqual(_sheet_values(line), ["'UPS", "'00123", "12/12/2026", "83.02", "12/21/2026"])

    def test_missing_values_stay_empty_and_formulas_stay_text(self):
        values = _sheet_values({"vendor": "=HYPERLINK(1)", "invoice": "", "date": "x", "amount": "", "due": ""})
        self.assertEqual(values, ["'=HYPERLINK(1)", "", "", "", ""])

    def test_lines_go_under_the_last_filled_row(self):
        rows = [["VENDOR", "INV#"], ["UPS", "E1"], [], ["", "", "", "", "", "", "", "", "note"], []]
        self.assertEqual(_last_filled(rows), 4)
        self.assertEqual(_last_filled([["VENDOR"]]), 1)

    def test_only_the_filled_columns_are_written(self):
        calls = {}

        class Request:
            def __init__(self, answer):
                self.answer = answer

            def execute(self):
                return self.answer

        class Values:
            def get(self, **kwargs):
                return Request({"values": [["VENDOR"], ["UPS", "E1"]]})

            def batchUpdate(self, **kwargs):
                calls.update(kwargs)
                return Request({})

        sheets = mock.Mock()
        sheets.spreadsheets.return_value.values.return_value = Values()
        line = {"vendor": "UPS", "invoice": "E2", "date": "2026-12-12", "amount": "5", "due": ""}
        with mock.patch.object(ap, "build", return_value=sheets), mock.patch.object(ap, "credentials"):
            result = ap.write_lines([line, {"vendor": ""}])
        self.assertEqual(result["written"], 1)
        ranges = [part["range"] for part in calls["body"]["data"]]
        self.assertEqual(ranges, ["'APs'!A3:D3", "'APs'!G3:G3"])
        self.assertEqual(calls["body"]["data"][0]["values"], [["'UPS", "'E2", "12/12/2026", "5"]])


class DocumentTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(_kind("application/pdf", "a.pdf"), "pdf")
        self.assertEqual(_kind("image/jpeg", "a.jpg"), "image")
        self.assertEqual(_kind("application/octet-stream", "Invoice.XLSX"), "xlsx")
        self.assertEqual(_kind("application/vnd.ms-excel", "a.xls"), "xls")
        self.assertEqual(_kind("application/vnd.google-apps.spreadsheet", "a"), "csv")
        self.assertIsNone(_kind("application/zip", "a.zip"))

    def test_a_spreadsheet_is_sent_as_text(self):
        book = Workbook()
        book.active.append(["Invoice #", "AF-5512"])
        book.active.append([])
        book.active.append(["Total", 1337.5])
        content = io.BytesIO()
        book.save(content)
        part, visual = document_part("xlsx", "", content.getvalue())
        self.assertFalse(visual)
        self.assertIn("Invoice #,AF-5512\nTotal,1337.5", part["text"])

    def test_csv_text(self):
        self.assertEqual(sheet_text("csv", b"\xef\xbb\xbfa,b\n,\nc,d\n"), "a,b\nc,d")

    def test_a_long_pdf_keeps_its_first_and_last_pages(self):
        writer = PdfWriter()
        for _ in range(14):
            writer.add_blank_page(100, 100)
        content = io.BytesIO()
        writer.write(content)
        self.assertEqual(len(PdfReader(io.BytesIO(_short_pdf(content.getvalue()))).pages), 10)

    def test_a_scanned_pdf_is_sent_as_a_picture(self):
        part, picture = document_part("pdf", "application/pdf", make_pdf(["INVOICE"]))
        self.assertTrue(picture)
        self.assertEqual(part["inline_data"]["mime_type"], "application/pdf")

    def test_a_text_pdf_is_sent_as_its_text(self):
        content = make_pdf(["Midwest Industrial Supply Co.", "Invoice MIS-20871", "Total due 242.96 USD"])
        part, picture = document_part("pdf", "application/pdf", content)
        self.assertFalse(picture)
        self.assertIn("Invoice MIS-20871", part["text"])


class RetryTest(unittest.TestCase):
    def read(self, content, answers):
        with mock.patch.object(ap, "_drive") as drive, \
                mock.patch.object(ap, "_download", return_value=content), \
                mock.patch.object(ap, "_ask_gemini", side_effect=answers) as ask:
            drive.return_value.files.return_value.get.return_value.execute.return_value = {
                "id": "x" * 20, "name": "a.pdf", "mimeType": "application/pdf", "parents": [ap.AP_FOLDER_ID],
            }
            line = ap.read_document("x" * 20)
        return line, ask

    def test_a_scan_missing_a_key_field_is_read_again_at_high_resolution(self):
        line, ask = self.read(make_pdf(["INVOICE"]), [found(Amount=""), found()])
        self.assertEqual(ask.call_args_list[1].args[1], "MEDIA_RESOLUTION_HIGH")
        self.assertEqual(ask.call_args_list[0].kwargs["name"], "a.pdf")
        self.assertEqual(line["amount"], "83.02")

    def test_a_missing_invoice_number_alone_is_not_read_again(self):
        line, ask = self.read(make_pdf(["INVOICE"]), [found(**{"Invoice Number": ""})])
        self.assertEqual((ask.call_count, line["invoice"]), (1, ""))

    def test_a_text_pdf_missing_the_vendor_is_read_again_as_a_picture(self):
        content = make_pdf(["Invoice E43857506 dated 12/12/2026", "Amount due 83.02 USD"])
        line, ask = self.read(content, [found(Vendor=""), found()])
        self.assertIn("text", ask.call_args_list[0].args[0])
        self.assertIn("inline_data", ask.call_args_list[1].args[0])
        self.assertEqual(line["vendor"], "UPS")

    def test_a_complete_answer_is_read_once(self):
        _line, ask = self.read(make_pdf(["INVOICE"]), [found()])
        self.assertEqual(ask.call_count, 1)

    def test_files_outside_the_folder_are_refused(self):
        with mock.patch.object(ap, "_drive") as drive:
            drive.return_value.files.return_value.get.return_value.execute.return_value = {
                "id": "x" * 20, "name": "a.pdf", "mimeType": "application/pdf", "parents": ["elsewhere"],
            }
            with self.assertRaises(ap.APError):
                ap.read_document("x" * 20)


if __name__ == "__main__":
    unittest.main()
