# Order Entry

Order Entry turns a customer's purchase-order PDF into an order. Gemini reads the PDF and the app fills a form. A person checks the form, then sends the order to:

- this year's **PO/SO/INV TRACKING** tab (2026 now) of the [Sales Order Tracker](https://docs.google.com/spreadsheets/d/1clSeKesFcx5F8ceOVZEX6EoUNoe3EzKXBWbDGpFxhVE/edit) spreadsheet, and/or
- **Zoho Books**, as a draft sales order with the PDF attached.

The app never emails the customer, confirms the Zoho order, or creates customers or items.

A second page, **/ap**, imports supplier invoices for accounts payable (see [Accounts payable](#accounts-payable-ap)).

## Tools it uses

| Tool | What for |
| --- | --- |
| **Gemini** (Google AI) | Reads the PDF. Helps match a field only when the app can't decide on its own. |
| **Google Sheets** | Writes order lines to the tracking tab. Reads figure numbers and sizes from the INVENTORY tab. |
| **Google Drive** | The /ap page reads invoices from the AP folder. Read only. |
| **Zoho Books** | Reads customers, items, payment terms and delivery methods. Creates the draft sales order. |
| **Flask** (Python) | Runs the web app. |
| **pdfplumber**, **pypdf**, **openpyxl**, **xlrd** (Python) | Find where text sits in the PDF, draw the highlights, merge PDFs for Print Sales Order, and read Excel invoices on /ap. |

## How to use it

1. Sign in. One shared username and password covers the whole team. The session lasts 12 hours.
2. Drop a PDF on the page (under 32 MB) and press **Read purchase order**.
3. Check the form. The PDF shows on the left, with the text Gemini used highlighted in yellow so you can find each value quickly. Correct anything that was read or matched wrong.
4. Tick **Spreadsheet**, **Zoho Books**, or both, and press **Submit**.
5. A green banner confirms what was added, with links to the spreadsheet and the sales order. If something fails, the form stays open with the error.
6. **Print Sales Order** prints everything for the order in one go: the Zoho sales order (the PDF Zoho builds from its template), followed by the client PO with its highlights. Without a Zoho order it prints only the client PO. It stays available until you drop the next PDF.

**Sync Zoho Books Data** (top right) reloads the saved customers, items, payment terms, delivery methods and inventory figures, and forgets the saved customer addresses. Press it after any of those change in Zoho or in the INVENTORY tab. The time of the last sync is shown next to the button, in Cincinnati time.

## Fields

What Gemini reads from the PDF:

| Field | Meaning |
| --- | --- |
| Company | The customer who sent the order. Never Cincinnati Valve or CVC. |
| CUSTOMER PO # | The customer's purchase order number. |
| PO DATE | The date the order was issued (MM-DD-YYYY). |
| Payment Terms | As printed, e.g. Net 30. |
| Delivery Method | The carrier or ship method. |
| Other | The customer's shipping account number, if printed. |
| Ship To | The delivery address. Used only to match the shipping address. |
| FIG# | The part or figure number. |
| Description | The line's description. Used only for matching. |
| Qty | Quantity. |
| Unit Price | Price per unit. |

Fields the person fills in by hand:

| Field | Meaning |
| --- | --- |
| VENDOR PO # | Written to the spreadsheet. |
| Customer Notes | Sent to Zoho. |

Two fields are matched for each line:

| Field | Meaning |
| --- | --- |
| Fig# for Spreadsheet | The figure number from column C of the INVENTORY tab. |
| Fig# for Zoho Books | The Zoho item. |

One field is matched for the order:

| Field | Meaning |
| --- | --- |
| Shipping Address | One of the customer's Zoho addresses. Sent to Zoho only. |

## Highlights

Gemini also returns the text it used, copied as printed, one entry per printed line (its **Sources**). `highlight.py` finds those words in the PDF's text layer and draws see-through yellow over them in a copy of the PDF. That copy is what the preview shows and what the print buttons print. The PDF attached to the Zoho sales order is the original, without highlights.

- Case and punctuation are ignored (`Inc` = `Inc.`), and a number glued to a label is still found (`62600619` in `With:62600619*`).
- An address Gemini wrote on one line is found by its comma parts.
- Text printed more than 4 times, such as `EA`, isn't highlighted, because that wouldn't help anyone find anything.
- All highlights on a page are one shape: overlapping boxes merge instead of getting darker, and boxes on neighbouring lines join into one block.
- A scanned PDF has no text layer, so it gets no highlights. Neither do rotated pages. The form still works the same.

## How matching works

The app first compares what Gemini read with the saved lists, without calling Gemini again. The customer, payment terms and delivery method are matched by name.

When Gemini reads the PDF, it also gets three short lists taken from the saved data: the figure families in the INVENTORY tab (`1837`, `3072`…), the sizes in column B (`1/2`, `3`…), and the materials Zoho item names start with (`BRONZE`, `STEEL`…). For each line it picks a **Family**, **Size** and **Material** from those lists, or none. Gemini handles how each customer writes them (`3-Inch`, `Fig. 3072`, `MSP_18374X1/4"`, `BRZ`), so the app doesn't have to. These picks are only used for matching and aren't shown or saved. Gemini's reply follows a fixed schema, so it's always valid JSON with these fields.

A line's Zoho item and inventory figure are matched in this order:

1. **Gemini's family + size.** Family `3072` + size `3` gives the inventory row `3072030` (column B says 3"). That's the FIG# for Spreadsheet, and the Zoho item with the same name is chosen (`STEEL - 3072030`). If several Zoho items share it, Gemini's material decides, then the rules below.
2. **Family + size read from the text.** The same idea, as a fallback when Gemini's picks give nothing. An inventory figure is a family plus a 3-digit size code: `1837005` = family `1837` + size `005`. If the FIG# contains a family and the PDF gives a size, the app finds the inventory row whose column B (**SIZE**) matches and the Zoho item with the same name (`BRONZE - 1837005`). If several Zoho items share that figure (`180020` and `BRONZE - 180020`), the material named in the description (`BRZ`) decides; if none is named, only those items are offered. The size comes from the description (`1"`, `1-1/2 IN`, or a leading `1/2`, ignoring the FIG# if the description repeats it) or from the FIG# (the `1/4` in `MSP_18374X1/4`).
3. **Exact name.** A Zoho item whose whole name or SKU is the FIG# (`1837`, `T-811X`) is chosen, unless the description names a material (`BRZ`/`BZ` = BRONZE, `STL` = STEEL, `SS`, `CI`…) that other items with that part number carry before " - " (`BRONZE - 1837005`). Then those items compete in step 4.
4. **Part number.** A code from the FIG# matches an item name or SKU, including all-digit codes like `1837`. If it clearly wins, it's chosen. A code found only in the description, such as `CR13`, counts for less. If several items are close (e.g. every size of `906BS`), the size from the PDF picks the one whose SIZE matches.
5. **Gemini's family alone.** If nothing above found an item but Gemini gave a family (no size), that family's items are offered, never picked.
6. **Gemini.** Anything still undecided goes to Gemini in one call. Gemini can only choose from the options the app offers.

**Shipping address.** Once the company is chosen, the app fetches that customer's addresses from Zoho in one request and saves them in `cache/addresses.json` until the next Sync. It compares each one with the PDF's Ship To, without Gemini: same ZIP code, same street number, shared street words (`Road` = `Rd`, `Suite` = `Ste`, and so on), same city. A clear winner is chosen. Otherwise the customer's default shipping address is chosen and the field says to check it.

The person can change every match before submitting.

## Spreadsheet

- **File:** [Sales Order Tracker](https://docs.google.com/spreadsheets/d/1clSeKesFcx5F8ceOVZEX6EoUNoe3EzKXBWbDGpFxhVE/edit) (`1clSeKesFcx5F8ceOVZEX6EoUNoe3EzKXBWbDGpFxhVE`)
- **Writes to:** this year's tracking tab, **PO/SO/INV TRACKING 2026** in 2026. The app swaps the year in `SHEET_TAB` for the current year in Cincinnati, so on January 1 it moves to **PO/SO/INV TRACKING 2027** by itself, without a settings change. Until that tab exists, lines go to the newest earlier year's tab and the result banner says so.
- **Reads from:** the **INVENTORY** tab, column B (SIZE) and column C (Fig. No. QB)

New lines go on the first free row. A row is free if it's empty, or if its only value is `$0.00` in column M from the prefilled formula. If the customer PO number is already in column B, the line is skipped and the banner says so.

| Column | What is written |
| --- | --- |
| A | Company |
| B | CUSTOMER PO # |
| C | VENDOR PO # |
| D | SO No. from Zoho, without `SO-` (only when Zoho was ticked too) |
| E | PO DATE, as `m/d/yyyy` |
| H | FIG# for Spreadsheet |
| I | Quantity Ordered |
| L | Unit Price |
| M | Sales Amount, formula `=L*I` |
| Q | PAYMENT STATUS: `Not Paid` |
| T | SHIPMENT STATUS: `NOT SHIIPED` (spelled as in the sheet's dropdown) |

All other columns are left empty or untouched. That includes J–K (partial and balance quantities) and everything from U onwards.

## Zoho Books

Creates one **draft** sales order and attaches the PDF. It needs a customer, payment term, delivery method, PO date, and a Zoho item, quantity and price on every line.

- The customer PO number goes in **Reference #**.
- The chosen **Shipping Address** goes on the order. The customer's own record in Zoho is not changed.
- **Other** goes in the custom field `cf_other`, and **Customer Notes** in Customer Notes.
- The custom field `cf_shipment_status` is set to **Not Shipped**. Both custom fields must exist in Zoho.

If both destinations are ticked, Zoho goes first so its SO number can be written in column D. If Zoho fails, nothing is written to the spreadsheet.

## Accounts payable (/ap)

The **/ap** page has one button, **Import invoices**. It reads every document in the [AP folder](https://drive.google.com/drive/folders/1CyggEZtYsROzhzh5cQFa9izyzA5BgWfK) on Google Drive and adds one line per document to the **APs** tab of the [AP spreadsheet](https://docs.google.com/spreadsheets/d/1Pkvjtlfba51DLhMJeJA_e9rDmwMC6YUhWUkXZ3Lit-k/edit).

1. The page lists the folder and shows how many documents it found.
2. It reads them three at a time and counts progress ("Read 4 of 12…"). Each document is its own request, so a full folder never hits the server's time limit.
3. When all are read, it adds the lines in one write, then says it's done, with a link to the spreadsheet. If some documents couldn't be read, it says how many (their names are in the browser console). Files of other kinds (Word, zip…) are ignored.

The app only reads the folder. It never moves or deletes a file, so **every document in the folder is added again on the next run**: empty the folder once its lines are in.

| Column | What is written |
| --- | --- |
| A VENDOR | The company that sent the invoice (never CVC). |
| B INV# | The invoice number, kept as text so leading zeros stay. |
| C INV DATE | The invoice date. |
| D AMOUNT | The total due, with tax and shipping. A credit is negative. |
| G DUE DATE | The due date printed on the document. Otherwise Gemini works it out from the terms or text (`Net 30`, "due in one week", "due on receipt"). Empty when nothing on the document says when payment is due: no usual terms are assumed. |

PO ATTACHED, RECEIPT ATTACHED, CHECK NO and REMARKS (E, F, H, I) are left alone. New lines go under the last row with anything in A to I.

**What it reads, and how it keeps Gemini cheap.** One Gemini call per document, with a short prompt and a fixed answer format.

- **PDFs with text** are sent as their text, about 20% fewer tokens than the page (roughly 450 instead of 560). If the answer then lacks the vendor or amount, for example because the vendor's name is only in its logo, the PDF is read again as a picture.
- **Scanned PDFs** have no text to pull out, so they are sent as pictures, at normal resolution. Low resolution would halve their cost but can misread small digits in amounts, and a wrong amount wouldn't be noticed. A PDF over 10 pages is cut to its first 8 and last 2 pages.
- **Images** (JPG, PNG, WebP, HEIC; TIFF, BMP and GIF are converted to PNG) are sent as they are.
- **Spreadsheets** (`.xlsx`, `.xls`, `.csv`, Google Sheets) are turned into plain text first, since Gemini can't open Excel files.
- When a scan or image comes back without a vendor or amount (not the invoice number: utility bills often have none), it's read once more at high resolution. Only faint or small-print scans pay for that second look.

Measured: a text PDF or spreadsheet invoice costs about $0.0004–0.0005, a one-page scan about $0.0013. A document that isn't an invoice (a purchase order, a statement) can make Gemini think longer, up to about a cent.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then fill in the values below
```

`.env` holds the passwords and keys and is never committed.

| Variable | What it is |
| --- | --- |
| `GEMINI_API_KEY` | Gemini API key. |
| `GEMINI_MODEL` | Gemini model. Default `gemini-flash-latest`. |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google service account JSON, on one line. |
| `GOOGLE_IMPERSONATE` | The Google user the service account acts as. That user needs edit access to the spreadsheet. |
| `SHEET_ID` / `SHEET_TAB` | Spreadsheet and tab to write to. Defaults: the Sales Order Tracker, `PO/SO/INV TRACKING 2026`. The year in the tab name is replaced by the current year (see [Spreadsheet](#spreadsheet)). |
| `INVENTORY_TAB` | The inventory tab, always in the same spreadsheet as `SHEET_ID`. Default `INVENTORY`. |
| `ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET`, `ZOHO_REFRESH_TOKEN` | Zoho API access. Token scopes: `ZohoBooks.contacts.READ`, `ZohoBooks.settings.READ`, `ZohoBooks.salesorders.CREATE`, `ZohoBooks.salesorders.READ` (for Print Sales Order). |
| `ZOHO_ORGANIZATION_ID` | Zoho Books organization id. |
| `ZOHO_ACCOUNTS_DOMAIN` / `ZOHO_API_DOMAIN` | Default `accounts.zoho.com` / `www.zohoapis.com`. Use the `.eu` versions for an EU account. |
| `AUTH_USER` / `AUTH_PASSWORD` | Shared sign-in. Password: at least 12 characters. |
| `AUTH_SECRET` | Random key for the session cookie, at least 32 characters (`openssl rand -hex 32`). |
| `AP_FOLDER_ID` / `AP_SHEET_ID` / `AP_TAB` | The /ap page's Drive folder, spreadsheet and tab. Defaults: the AP folder, the AP spreadsheet, `APs`. |
| `PORT` | Local port. Default `8080`. |

**Drive access for /ap.** The service account acts as `GOOGLE_IMPERSONATE` through domain-wide delegation. Reading the AP folder needs the `https://www.googleapis.com/auth/drive.readonly` scope added to that delegation, once, by a Google Workspace admin. In the [Admin console](https://admin.google.com): Security → Access and data control → API controls → Manage domain-wide delegation, edit client ID `113804108566673191363`, and add the scope next to the existing spreadsheets one. The **Google Drive API** must also be enabled in the service account's Google Cloud project (`po-importer`): [enable it here](https://console.cloud.google.com/apis/api/drive.googleapis.com/overview?project=867726093540). The impersonated user also needs access to the AP folder and edit access to the AP spreadsheet.

## Run

Locally:

```bash
PORT=8080 .venv/bin/python app.py
```

Open http://127.0.0.1:8080. Restart after code changes; it does not reload by itself.

On a server:

```bash
.venv/bin/gunicorn --bind 127.0.0.1:8080 --timeout 180 app:app
```

The 180-second timeout leaves room for slow PDF reads, syncs and Zoho saves.

## Pages and API

Everything except the sign-in page needs a signed-in session. Without one, the API answers `401`. Five wrong passwords in 15 minutes lock that address out for 15 minutes.

| Method and path | What it does |
| --- | --- |
| `GET /login`, `POST /login` | Sign-in page and sign-in. |
| `POST /logout` | Sign out. |
| `GET /` | The main page. |
| `GET /ap` | The accounts payable page. |
| `POST /api/ap/documents` | The documents in the AP folder (`documents`), and files that can't be read (`skipped`). |
| `POST /api/ap/read` | Send `{"id": "<Drive file id>"}`. Gemini reads that document and returns its APs line. |
| `POST /api/ap/write` | Send `{"lines": [...]}`. Adds them under the last filled row of the APs tab. |
| `POST /api/extract` | Upload a PDF (`pdf`). Gemini reads it and returns the lines, and the highlighted PDF in base64 (`highlighted`, or `null`). |
| `POST /api/resolve` | Send the lines. Returns the customer, terms, delivery method, figure and item matches. |
| `POST /api/submit` | Send the order. Fields: `spreadsheet` and `zoho` (`"true"`/`"false"`), `rows` (JSON lines), `order` (Zoho details), `pdf`. |
| `GET /api/salesorders/<id>/pdf` | The sales order PDF from Zoho (Print Sales Order). |
| `POST /api/pdf/merge` | Send two or more PDFs (`pdf`, repeated). Returns one PDF with their pages in that order (Print Sales Order). |
| `POST /api/addresses` | Send `customerId` and `shipTo`. Returns the customer's addresses and the best match. |
| `GET /api/catalog` | The saved Zoho and inventory lists. |
| `POST /api/catalog/refresh` | Reload those lists (the Sync button). |
| `GET /api/customers?company=`, `POST /api/items`, `POST /api/item-matches`, `POST /api/order-options`, `POST /api/figures` | Fallbacks used only when the saved lists aren't ready yet. |

## Costs

Only Gemini is charged per use. Google Sheets and Zoho Books calls have no per-call cost beyond the existing subscriptions.

Every Gemini call prints its cost in the terminal running the app and in the browser console:

```text
Gemini read PDF (gemini-3.8-flash): 4,769 input tokens, 1,339 output tokens including 1,169 thinking, $0.0086
Gemini match leftovers (gemini-3.8-flash): 996 input tokens, 6,937 output tokens including 6,850 thinking, $0.0268
```

A typical PDF costs around one to four cents. These are estimates from the list prices in `_RATES` in `extract_po.py`. Flash costs $0.75 per million input tokens and $3.75 per million output tokens until December 31, 2026, then $1.50 and $7.50.

The real bill:

- Charges for the API key: https://console.cloud.google.com/billing
- Gemini prices: https://ai.google.dev/gemini-api/docs/pricing
- Billing tiers (free vs paid): https://ai.google.dev/gemini-api/docs/billing

## Tests

```bash
.venv/bin/python -m unittest
```

The tests don't call Gemini, Zoho or Google Sheets. `test_real_orders.py` runs lines from real purchase orders against the saved catalog (it's skipped if `cache/catalog.json` is missing). When a PDF is matched wrong, add its line there with the right answer. `test_highlight.py` builds a small PDF itself to test the highlights. `test_ap.py` covers the /ap page: sheet values, file kinds, text-first PDFs and the second reads.

## Files

| File | Role |
| --- | --- |
| `app.py` | Pages, sign-in and API routes. |
| `extract_po.py` | Reads the PDF with Gemini and prints the cost. |
| `resolve.py` | Matching: part number, size, family + size, then Gemini. |
| `highlight.py` | Highlights the text Gemini used in a copy of the PDF, and merges PDFs for Print Sales Order. |
| `addresses.py` | Fetches and saves a customer's addresses, and matches the Ship To. |
| `catalog.py` | Saves the Zoho and inventory lists in `cache/catalog.json`. |
| `figures.py` | Reads figure numbers and sizes from the INVENTORY tab. |
| `rows.py` | Puts each line into the tracking-tab columns. |
| `sheet.py` | Picks this year's tracking tab, finds the first free row and writes to the spreadsheet. |
| `zoho_customers.py` | Reads customers, items, payment terms and delivery methods from Zoho. |
| `zoho_orders.py` | Creates the Zoho draft, attaches the PDF, and downloads the sales order PDF. |
| `ap.py` | The /ap page: lists the Drive folder, reads each invoice with Gemini, works out the due date and writes the APs tab. |
| `auth.py` | Shared sign-in, session cookie and lockout. |
| `config.py` | Reads `.env`. |
| `templates/`, `static/` | The web page. |
