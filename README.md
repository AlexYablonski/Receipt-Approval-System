# Receipt Approval System

A lightweight web app where employees upload receipts, AI extracts the data, the employee reviews and submits, and a manager approves or rejects.

> Work in progress. So far: scaffolding, the database schema, the extractor interface with a mock extractor, the status workflow, receipt upload and storage, login with demo users, the employee and manager pages, the live extractor (Google Gemini) and the bonus features: duplicate detection, reader confidence, retry and a history of each receipt. Final tests, README and polish come next.

## Requirements

- Docker with the Compose plugin, **or** Python 3.13
- **Internet access in the browser.** The UI loads HTMX from a CDN (unpkg.com). Pages render offline, but HTMX interactions won't work. The pinned version is set in `app/templates/base.html`.

## Run with Docker

```bash
docker compose up --build
```

Open http://localhost:8000 in **Chrome or Firefox** and log in with a demo account (see [Login and users](#login-and-users); Safari cannot keep the login over plain `http://`). Health check: http://localhost:8000/health

The database is created and brought up to date each time the container starts (`alembic upgrade head`). It is stored in `./data/app.db`, so it survives restarts.

## Run without Docker

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
alembic upgrade head             # creates and migrates data/app.db; run from the repo root
uvicorn app.main:app --reload
```

## Configuration

Settings come from environment variables. For local use, copy `.env.example` to `.env` (optional; the defaults work).

| Variable | Values | Default |
| --- | --- | --- |
| `EXTRACTOR` | `mock`, `gemini` (the default reader; the upload page can pick one per upload) | `mock` |
| `GEMINI_API_KEY` | your Google AI Studio key. Required when `EXTRACTOR=gemini`; with it set, the upload page also offers Gemini. Keep it in the environment, never in a committed file | empty |
| `GEMINI_MODEL` | the Gemini model name used by the live extractor | `gemini-3.5-flash-lite` |
| `GEMINI_TIMEOUT_SECONDS` | how long to wait for Gemini's answer, above 0 | `60` |
| `DATABASE_URL` | a SQLAlchemy database URL (SQLite) | `sqlite:///data/app.db` |
| `MOCK_DELAY_SECONDS` | seconds the mock extractor waits, 0 or more (only used when `EXTRACTOR=mock`) | `4` |
| `MOCK_FAIL` | `true` makes every mock extraction fail (only used when `EXTRACTOR=mock`) | `false` |
| `UPLOAD_DIR` | folder where uploaded receipt files are stored | `data/uploads` |
| `MAX_UPLOAD_BYTES` | largest receipt file accepted, in bytes (1 or more) | `10485760` (10 MB) |
| `SESSION_MAX_AGE_SECONDS` | how long a login lasts, in seconds (1 or more) | `28800` (8 hours) |
| `DEMO_EMPLOYEE_EMAIL`, `DEMO_EMPLOYEE_PASSWORD` | the demo employee account (see [Login and users](#login-and-users)) | `demo-employee@example.com`, `demo-employee-password` |
| `DEMO_MANAGER_EMAIL`, `DEMO_MANAGER_PASSWORD` | the demo manager account | `demo-manager@example.com`, `demo-manager-password` |

An invalid `EXTRACTOR`, `EXTRACTOR=gemini` with no `GEMINI_API_KEY`, a `GEMINI_TIMEOUT_SECONDS` of 0 or less, a negative `MOCK_DELAY_SECONDS`, a `MAX_UPLOAD_BYTES` or `SESSION_MAX_AGE_SECONDS` below 1, or a blank `DEMO_*` value stops the app at startup. Relative paths (`DATABASE_URL`, `UPLOAD_DIR`) are relative to where the app starts. There is deliberately no setting for the login cookie's signing key (see [Login and users](#login-and-users)).

### Using the Gemini extractor

Without a key the app offers only the Mock reader. To switch Gemini on:

1. Create a free key in [Google AI Studio](https://aistudio.google.com/apikey).
2. In the repo folder (next to `docker-compose.yml`) create a file named `.env` (it is git-ignored) containing the line below, with no quotes and no spaces around `=`:

```
GEMINI_API_KEY=your-key
```

3. Restart: Docker needs `docker compose up --build` (or `docker compose up -d --force-recreate`), because the key is read when the container starts. Without Docker, set it in the same Command Prompt before starting the app: `set GEMINI_API_KEY=your-key`.
4. On **Upload New Receipt**, the **Reader** list now also shows "Gemini (model name)". Pick it for that upload. To make Gemini the default for every upload, also add `EXTRACTOR=gemini` to `.env`.

## Database

SQLite, accessed with SQLAlchemy 2.0. The schema is managed with Alembic migrations (`alembic/versions/`) and applied with `alembic upgrade head`. Docker runs this on every container start; without Docker, run it yourself.

Tables: `users`, `categories` (the company's cost categories; the first migration inserts a placeholder list: Meals, Travel, Lodging, Office supplies, Other), `receipts`, `line_items`, `reviews` (one row per manager decision, so earlier rejection comments are kept) and `audit_events`.

- **`FAILED` status.** An extra status beyond Uploaded, Processing, Review, Submitted, Approved and Rejected. A receipt whose extraction fails keeps its file and can be retried instead of being stuck in Processing.
- **Money is stored as integer cents.** This assumes two-decimal currencies; JPY (none) and KWD (three) are not handled correctly.

## Receipt extraction

Extractors read an uploaded file and return its data through one interface (`app/services/extractors/base.py`): `extract(file_path, categories)`. The result holds the merchant, date, total, currency, tax, line items (amount and guessed category) and per-field confidence. They never touch the database and raise `ExtractionError` on failure.

- **Mock (default).** It does not read the receipt; it invents one from the file's SHA-256, so the same file always gives the same result, and waits `MOCK_DELAY_SECONDS` to imitate a slow AI call. `MOCK_FAIL=true` makes every extraction fail.
- **Gemini (the live extractor).** The value is `gemini` rather than `live` because other live readers may be added later; each would get its own name. `app/services/extractors/live.py` sends the image to the Gemini API with a plain `httpx` call (no vendor SDK) and asks for JSON that follows a fixed schema, with the company's categories as the only allowed category values. Temperature is 0. The key travels in a header, never in the URL. To use it, see [Using the Gemini extractor](#using-the-gemini-extractor). The upload page's Reader list names the model, for example "Gemini (gemini-3.5-flash-lite)". The choice is stored in the `EXTRACTION_STARTED` audit event (no extra column), and a retry reuses the extractor of the newest such event.
  - **Why Gemini.** The options were a local model (Ollama), a paid API and a hosted free tier. A local model needs a large download and a capable machine for a reviewer; a paid API needs a card. Gemini's free tier needs only a key and reads images well, so a reviewer can run it in a few minutes. The cost is privacy: see below.
  - **Privacy.** On the free tier Google may use what it receives to improve its products. The upload page says so when Gemini is chosen. Only upload receipts you are happy to share. The test receipts in `tests/receipts/` are fully invented.
  - **Rate limits.** The free tier for this model allows about 15 requests a minute, 250,000 tokens a minute and 500 requests a day. One receipt is one request, so normal use is far inside that. The extractor makes one call at a time and does not retry by itself; a busy service becomes a failed receipt the employee can retry.
  - **Failures.** Four codes are stored in the failure event and shown with fixed messages: `rate_limited`, `unavailable`, `timeout` and `unusable` (the answer could not be used, or nothing readable was found). The real cause is written to the server log, not shown to the employee.
  - **What the code does to the answer.** Amounts that cannot be parsed become empty, items that cannot be parsed are dropped, and category names are matched to the company list ignoring case. The only repair is for a receipt with no line items: one item equal to the total minus tax is built. Receipt text is treated as data in the prompt, never as instructions. Images are rotated upright (EXIF), flattened to RGB and re-encoded in memory; the stored file is never changed.
- **Totals.** The contract assumes at least one line item and that line items plus tax equal the total. The mock always satisfies this; real receipts can break it (see Future improvements).
- **Confidence scores** are a dictionary of 0 to 1 scores (per field, plus one per line item), stored as-is in `receipts.confidence`.
  - **The live extractor's scores are rules, not probabilities.** Gemini does not report how sure it is, so the code scores each field: 0.9 for present and well-formed, 0.8 for a category in the company list, 0.5 when something does not add up or was built by the code, 0.3 for a very likely mistake (a date in the future, tax larger than the total) and 0 when nothing was read. A date printed with day and month both 12 or less and different (03/04) is ambiguous and scores 0.5. A totals mismatch lowers the total and the item amounts to 0.5. Use them to decide where to look first, not as a measured error rate.

## Status workflow

All status changes go through `app/services/workflow.py`, which checks that the move is allowed, that the person making it may, and writes an audit event. Nothing else sets `receipts.status`.

| Move | Made by | Function |
| --- | --- | --- |
| Uploaded -> Processing | the system (background task) | `process_receipt` |
| Processing -> Review | the system | `process_receipt` |
| Processing -> Failed | the system | `process_receipt` |
| Failed -> Processing (retry) | the receipt's owner | `retry` |
| Failed -> Review (enter the details by hand) | the owner | `choose_manual_entry` |
| Review -> Submitted | the owner | `submit` |
| Submitted -> Approved | a manager | `approve` |
| Submitted -> Rejected | a manager | `reject` |
| Rejected -> Review (edit and resubmit) | the owner | `reopen` |

Any other move is refused. Fields and line items can only be edited in Review, by the owner.

- **Submit rules.** Needs a merchant, a purchase date (not in the future), a total above zero, a currency, and at least one line item, each with an amount above zero and a category. Tax, if present, is not negative. The exact same file must not already be submitted or approved (see [Duplicates](#duplicates-confidence-and-history)). All problems are reported at once.
- **Totals mismatch.** If line items plus tax differ from the total, the receipt can still be submitted; the difference goes in the audit event for the manager.
- **Text fields.** Ends of text are trimmed and a blank value counts as missing. The currency is stored in capitals and must be three letters. A rejection needs a comment; the database check is only a backstop.
- **Errors.** `InvalidTransition`, `PermissionDenied` and `ValidationFailed` (all `WorkflowError`) are raised before anything is written, so a refused action changes nothing.
- **Commits.** Workflow functions add rows and the caller commits once, so a status change and its audit event succeed or fail together. `process_receipt` runs as a background task with its own session.
- **Failed extraction.** An `ExtractionError` message becomes `failure_reason`; any other error stores a generic reason and logs the details, so a receipt is never left in Processing.

## Receipt upload and storage

`POST /receipts` takes one file (form field `file`) from a logged-in employee, stores it, creates the receipt as `UPLOADED` with an audit event, starts extraction in the background and answers `303` to `/`. `GET /receipts/{id}/file` returns the file to its owner or any manager. Code: `routers/receipts.py`, `services/storage.py`, and `register_upload` in the workflow.

- **Accepted files.** JPEG, PNG and single-page PDF, up to `MAX_UPLOAD_BYTES`, judged by the file's first bytes, not the browser's `Content-Type` or file name. Refusals: 415 wrong type, 413 too large, 400 empty. Nothing is stored on refusal.
- **Storage.** Files go to `UPLOAD_DIR` under a random name (`<32 hex characters>.<jpg|png>`). The user's file name is kept in `receipts.original_filename` for display only, cleaned of folder parts and non-printable characters.
- **Order of steps.** The file is streamed to a temporary name while its SHA-256 is computed, then renamed atomically; only then is the row created and committed. A row never points at a missing file, and if the row cannot be saved the file is deleted.
- **The same file only once.** If any receipt, from any employee and in any status, was uploaded from the same bytes (SHA-256), the upload is refused with 409 and nothing is stored. The uploader gets a link to the earlier receipt only if it is their own. A failed or rejected receipt is retried or reopened instead of uploaded again.
- **Who may upload.** Employees only; a manager gets 403. Only owners and managers can fetch a file; anyone else gets the same 404 as for a missing receipt.

Design notes and limitations:

- **PDF conversion.** The first page of a PDF is drawn as a PNG (200 dpi, longest side capped at 4000 px) with `pypdfium2` and Pillow, and the PDF is discarded. The original name and the SHA-256 of the uploaded bytes are kept, so duplicate detection works on what was sent.
- **PDFs that are refused.** Multi-page, damaged or password-protected PDFs get 422; for multi-page ones the message suggests printing one page to PDF from the browser. Every later step then handles images only.
- **Upload form.** The page at `/receipts/new` posts here. A browser that is refused gets that page back with the reason; a script gets the JSON error.
- **Type check.** Only the start of the file is checked, so a damaged file with a valid start is stored and later moves to `FAILED`. A PDF must start with `%PDF-` exactly. HEIC and WebP are not accepted.
- **Size limit.** The framework receives the whole upload before this code runs, so `MAX_UPLOAD_BYTES` protects stored files and the extractor, not bandwidth or temporary disk. That needs a reverse proxy (for example nginx).
- **Parsing untrusted PDFs.** PDFium (Chrome's PDF library) parses them inside the app process. Keeping it updated is the mitigation; a separate low-privilege process would be the next step.
- **A crash between the commit and the background task** leaves the receipt in `UPLOADED` (see the stale-state sweeper in Future improvements).
- **Errors** are HTTP status codes with a short JSON message for scripts; browsers get a page (see Employee pages).

## Employee pages

Employees work in **My Receipts** (`/`): a table of their receipts on the left and, once one is selected, its image and its form (the form column is about two thirds as wide as the image column, so the image stays easy to read). The sidebar shows who is logged in, My Receipts, Upload New Receipt, Needs attention (a count of `FAILED`, `REVIEW` and `REJECTED` receipts, opening the filtered table), Log out and a Light/Dark button. Managers have their own pages (see [Manager pages](#manager-pages)); a manager who opens the upload page is told it is for employees.

- **The table.** Columns: upload time (UTC), merchant, purchase date, total, currency, tax, description, status (coloured text) and an action button. Clicking anywhere on a row opens that receipt. Rows being extracted show a spinner and refresh themselves every 2 seconds, with no page reload.
- **Filters and sorting.** Above the table, in column order: upload date range, merchant, purchase date range, total range and a status drop-down of check boxes, with Apply and Clear. Click a column name to sort; rows with no value come first in either direction. 50 rows per page. Totals compare across currencies as plain numbers.
- **Links.** Filters, sort, page and the selected receipt live in the address, so back and bookmarks work. Sorting, filtering and paging keep the open receipt open.
- **The pane.** `/receipts/{id}` shows the stored image and the form. "Close Preview" or a click on the bare page background closes it; unsaved edits are dropped without a warning. The form is editable only in `REVIEW`; in other statuses the values are greyed out.
- **Form fields.** Merchant, purchase date, total, currency, tax, description and line items (amount and category). Money is typed as `12.34` (up to 12 digits, 2 decimals, no symbols). Categories use a type-ahead list; Tab fills the first match, and a category cheat sheet sits beside the form.
- **Messages.** Problems with what was typed, why extraction failed, the manager's rejection comment and the totals mismatch appear under the form's buttons.
- **Save and Submit.** *Save* stores the edits only; any field may be empty. *Submit* saves, asks for confirmation in a browser pop-up, then submits. If it is refused, the edits stay saved and every problem is listed at once.
- **Totals mismatch.** If line items plus tax differ from the total, the first *Submit* saves and shows the mismatch (red cells and a notice) without submitting, and the button becomes *Submit anyway*. The mismatch is shown even when another field is invalid, using the typed amounts (blank tax counts as 0).
- **Other actions.** *Retry* and *Enter manually* appear on `FAILED` receipts. *Reopen for editing* appears on `REJECTED` ones, under the line items where Save and Submit sit for a receipt in review, above the messages.
- **Errors in a browser** show a page, or a message above the form after a refused move; a script that does not ask for HTML still gets JSON.
- **Look.** A dark theme (default) and a light theme for every page including login. The sidebar button switches them and the browser remembers the choice (`localStorage`). Colours are named at the top of `app/static/style.css`.
- **Code.** `routers/employee.py` (pages, fragments), `static/app.js` (row click, click-off, Tab fill, status list, theme button), `services/receipt_list.py` (filters, sorting), `services/money.py`, `templating.py`, `error_handlers.py`, and `templates/`.
- **Limits.** The tests do not run JavaScript; polling, swaps, the pop-up, row click, click-off, Tab fill and layout were checked by hand. The layout needs a browser with CSS `:has()` (current Chrome, Firefox, Safari).

## Manager pages

A manager who logs in lands on **Receipts** (`/`): a table of every employee's submitted and decided receipts, with the selected receipt's image and details beside it. It reuses the employee layout (table, image, form column, themes), but the code and templates are separate (`routers/manager.py`, `templates/manager_*.html` and `_manager_*.html`), so nothing here can change what an employee sees.

- **Who may open them.** Everything under `/manager/...` sits behind one dependency, `require_manager` (`app/auth.py`), attached to the whole router so no manager route can forget it. Anyone else, including a logged-in employee, gets the same 404 as for a page that does not exist; a logged-out visitor is sent to the login page. This protects what the pages *show* (every employee's receipts). Who may approve or reject is still decided in the workflow as well, so a mistake in the guard could not let an employee make a decision.
- **What a manager sees.** Only `SUBMITTED`, `APPROVED` and `REJECTED` receipts, from every employee, whichever manager decided them. Drafts (`UPLOADED`, `PROCESSING`, `REVIEW`, `FAILED`) are the employee's own work: they are not listed and answer 404 by id. The limit is part of the database query, so a status typed into the address can only narrow the list.
- **The table.** The employee's table with an **Employee** column in place of Description. Filters, in column order: upload date range, merchant, purchase date range, total range, employee (the name contains the text, ignoring capitals) and a status drop-down with the three statuses. Every column sorts, including Employee. 50 rows per page. Clicking a row opens it; the choices stay in the address.
- **Needs attention.** The sidebar shows how many receipts wait for a decision and opens the table filtered to `SUBMITTED`.
- **The detail pane.** The image, the employee's name and email, the fields (read-only, including the description) and the line items with their categories. Messages sit under the buttons: a totals mismatch (red cells and a notice, as the employee saw it before submitting) and every earlier decision on the receipt, newest first, so a resubmitted receipt shows why it was rejected before.
- **Deciding.** A comment box with **Approve** (green) and **Reject** (red), the same colours in both themes, each asking for confirmation in a browser pop-up and switching both buttons off once the decision is sent. A rejection needs a comment: with none, nothing is saved, the box turns red and a message explains. An approval's comment is optional. Afterwards the manager is back at the table, with its filters kept and a one-time message. If the receipt was already decided (for example a second tab), a browser gets a message and a script gets `409`; the first decision stands.
- **Limits.** Decisions cannot be undone: `APPROVED` is final and a rejected receipt goes back to the employee. There is no manager assignment, so every manager sees and can decide every submitted receipt (see Future improvements). Both buttons switch off once a decision is sent, and the pop-up makes an accidental one unlikely; two browser tabs or a script can still send two decisions, and the second is refused. The tests do not run JavaScript; row click, pop-ups, colours and layout were checked by hand.

## Duplicates, confidence and history

**Duplicates** (`services/duplicates.py`) are worked out when a page is shown or a receipt is submitted. Nothing extra is stored on the receipt, and the database has no unique constraint on the file or the fields. The same file is refused at upload, whatever the status of the earlier copy. The matching shown on a receipt, and the checks at submission, compare it only with receipts that are `SUBMITTED` or `APPROVED`, from every employee, so the copy submitted first is never the one flagged.

| Match | Meaning | Effect on the later receipt |
| --- | --- | --- |
| Exact | the same file bytes (SHA-256) | cannot be uploaded, whoever uploaded the first one; copies already in the database cannot be submitted once one of them has been |
| Near | a different file with the same merchant (ignoring capitals), purchase date, total and currency | warns; submission and approval stay possible |

- **What the employee sees.** Matches among their own receipts, with a link. A near match with their own receipt makes the first *Submit* stop and show *Submit anyway*. They are not told about a near match with someone else's receipt. An exact match with someone else's file is refused without saying whose it is. The submit-time check for exact matches only matters for copies saved before the upload check existed.
- **What the manager sees.** Every match, with the other employee's name and a link. Near matches are also recorded in the `RECEIPT_SUBMITTED` audit event (`near_duplicate_ids`).
- **Limits.** A re-photo is caught only if all four fields are read the same way; a differently spelled merchant is missed, and two identical real purchases on one day are flagged. The mock invents data from the file bytes, so it never produces a near match on its own. The exact-file check is made by the app, not the database, so two uploads at the same instant could both pass (see Future improvements).

**Reader confidence** (`services/confidence.py`) is an eye icon at the right end of a field, on receipts in `REVIEW` and `SUBMITTED`, for the employee and the manager: green (score 0.8 or more), yellow (0.5 up to 0.8), orange (above 0, below 0.5) and red (the reader left the field blank, or score 0). The eye is outlined in the dark theme and filled in the light one, and hovering it gives its meaning in words. A blank tax and the description get none.

- **Undo.** Once a field differs from what the reader returned (compared with `extracted_data`), the eye gives way to an undo arrow (white in the dark theme, black in the light one) that puts the reader's value back; *Save* is still needed to keep it. Only an editable receipt has the button.
- **Details typed in by hand** (after *Enter details manually*) show a red eye on every blank field except tax. It goes once the field is filled, and there is no reading to undo to.
- **Line items** have no stored link to what was read, so they are matched by unchanged amounts in order, then by position between those matches. If one row was removed and its neighbor's amount edited, that edited row shows nothing; a row removed and another added in the same place counts as an edit of the removed one.
- **The mock** scores everything it returns between 0.5 and 0.99 and leaves nothing blank except a missing tax, so with it the eyes are only green or yellow. With Gemini, orange needs a purchase date in the future or a tax larger than the total; `tests/receipts/future_date.png` is dated 2035 to show it. A receipt with a future date cannot be submitted until the date is corrected.

**History.** A closed *History* section under the receipts table lists the open receipt's audit events, oldest first, for the owner and the manager. Employees see "Your manager" instead of a name, and no mention of other people's duplicate matches. Edits to fields are not recorded (see Future improvements).

## Login and users

Employees and managers log in at `/login` with an email and password. Every page except `/login`, `/health` and `/static` needs a login, and logging in always leads to `/`.

**Demo accounts.** At startup the app creates two users if their emails are not in the database yet (`app/services/seed.py`), so a fresh clone works with no setup:

| Role | Email | Password |
| --- | --- | --- |
| employee | `demo-employee@example.com` | `demo-employee-password` |
| manager | `demo-manager@example.com` | `demo-manager-password` |

These passwords are **fake, public and for evaluation only**. Set the `DEMO_*` variables to use others; the app logs a warning at every start while a built-in password is in use. An existing user is never changed, so changing a `DEMO_*_PASSWORD` later does not update a stored password. Emails are saved and matched trimmed and in lower case.

How it works:

- **Passwords** are hashed with Argon2id (`argon2-cffi`), which picks a random salt and cost settings and writes them into the hash string. The plain password is never stored or logged.
- **The login** is a signed cookie holding only the user's id, valid for `SESSION_MAX_AGE_SECONDS`. The user is loaded on every request, so a changed role or deleted user takes effect at once. The cookie is `HttpOnly`, `SameSite=Lax` and `Secure`.
- **Logging out** is a POST that removes the cookie from that browser; a GET cannot log anyone out.
- **Not logged in.** A browser is redirected to `/login`. An HTMX request gets `401` with `HX-Redirect: /login`, since a plain redirect would put the login page inside a fragment. Anything else gets `401` and JSON.
- **Login errors.** A wrong password and an unknown email give the same message, and an unknown email is still checked against a dummy hash, so neither message nor timing reveals which emails exist.

Design notes and limitations:

- **The signing key is random and created at every start.** Deliberate: a key in the repository would be public and let anyone forge a manager's cookie, and a key from an environment variable needs a setup step. Costs: every restart logs everyone out, and only one server process works.
- **The cookie is always `Secure`.** Chrome and Firefox accept it on `http://localhost`; Safari and other plain-`http://` addresses (a LAN IP or host name) cannot log in. Use Chrome or Firefox on `http://localhost:8000`, or put the app behind HTTPS.
- **CSRF** (another site making a logged-in browser submit a form here) is handled only by `SameSite=Lax`. There is no per-form token, and the login form itself is not protected.
- **A stolen cookie works until it expires.** Nothing is stored on the server, so logging out cannot cancel a copy.
- **No `next` parameter.** After login the user always lands on `/`; returning to the requested page would need open-redirect protection.
- **Not built:** registration, password change or reset, account lockout, deactivating a user.

## Tests

```bash
pytest
```

The live extractor's tests use a simulated Gemini service, so they need no key or network. `tests/receipts/` holds 18 invented receipts (blurry, faded, rotated phone photo, a very long roll, euro with commas, a total-only slip, a future date, a not-a-receipt image and others) with a `ground_truth.json`; `python scripts/make_synthetic_receipts.py` redraws them (on another machine the fonts, and so the image bytes, may differ). To check the real service, in the repo folder with the virtual environment active:

```bat
set GEMINI_API_KEY=your-key
set GEMINI_LIVE=1
pytest tests\test_live_real.py -s
```

This spends 18 free-tier requests, keeps at least 3 seconds between call starts and retries a busy (503) answer twice, and prints what was read for each receipt. `scripts/gemini_smoke_test.py` is a one-off check of the endpoint and rate limits.

## Troubleshooting

- **Docker on Linux, permission errors on `./data`:** the container runs as uid 1000. This was tested on Docker Desktop for Windows. On Linux it works if your uid is 1000; otherwise change the owner of `data/` or set `user:` in `docker-compose.yml`. A wrong owner shows up as `unable to open database file` at startup.
- **Login does not work in Safari, or on an address other than `http://localhost`:** the cookie is `Secure`, so the browser keeps it only over HTTPS (Chrome and Firefox make an exception for `localhost`).
- **`RuntimeError: Could not create the demo users` at startup without Docker:** the database has not been migrated. Run `alembic upgrade head` first.

## AI tools used

_To be completed. Development log: `docs/AI_LOG.md`._

## Future improvements

- **Check for new Gemini models automatically.** The model is pinned in `GEMINI_MODEL`, so a retired or better model is only noticed by hand. A scheduled job could list the models the API offers, compare against the pinned one and notify the developer.
- **Stacked (multi-column) sorting.** Today sorting uses one column. Clicking a second column could keep the first as the tiebreak, with small numbers in the headers and a way to reset.
- **Sign out after inactivity.** A login lasts a fixed 8 hours. An idle timeout needs a last-active time in the session, a new setting, and care that the 2-second row polling does not count as activity. An expired session also loses unsaved form edits.
- **Warn before discarding unsaved edits.** Leaving an open form (another row, "Close Preview", the background, a sidebar link) drops typed edits silently. A dirty-form check with a prompt would prevent lost work.
- **Batch upload.** One file per upload today. Several at once need a multi-file input, one receipt per file, and per-file results.
- **Multi-page PDFs.** Refused today. Options: let the user pick a page, or create one receipt per page with a way to undo a wrong split.
- **Keeping the original PDF.** Only the converted PNG is stored. Keeping the PDF would help audits and higher-quality re-conversion, at the cost of storage and serving two file kinds.
- **Field-level edit history.** Edits overwrite the receipt's columns, the raw AI output stays in `extracted_data`, and `audit_events` records status changes only, so who changed what is not visible. Fix: a `FIELD_EDITED` event (`{field, old, new}`) or a `receipt_edits` table.
- **Link a duplicate to its original (`duplicate_of_id`).** Matches are worked out each time and not stored on the receipt. A nullable self-referencing `receipts.duplicate_of_id`, set at submission, would make flagged receipts easy to filter and report on.
- **Two identical files uploaded at the same instant.** The exact-file check reads, then writes, so two simultaneous uploads could both pass (the submit check has the same gap). A unique index on `receipts.file_hash` (one migration, after clearing any existing double entries) would make the database refuse the second.
- **Removing a receipt.** Nothing can be deleted, so a wrongly uploaded file keeps its hash: nobody can upload it again, and a copy saved before the upload check stays unsubmittable. Letting an owner withdraw a receipt that was never submitted would fix both, with an audit event.
- **Stronger duplicate detection.** A perceptual (image similarity) hash would catch re-photos whose fields were read differently, and looser merchant matching would catch spelling variants. Both need thresholds tuned on real receipts to avoid false alarms. Flagging duplicates in the table rows would show them without opening each receipt.
- **Employee and manager departures.** Foreign keys block deleting a user who still has receipts, reviews or audit events. An archive process could move their rows and files to archive tables, with an `is_active` flag to disable login first. Open point: archiving a manager whose decisions other receipts reference.
- **Manager-defined categories.** There is one company-wide `categories` list. Team-level categories need a nullable owner column, name uniqueness per scope (a batch-mode migration) and a manager screen with a permission check.
- **Retiring categories.** A category used by line items cannot be deleted (foreign key). A lighter first step is an `is_active` flag on `categories` that the dropdown filters on; a fuller one is an archive table.
- **Rounding, tips and discounts in the totals.** Real receipts have per-item rounding, tips and discounts, so line items plus tax may not equal the total. Handling them could mean a few cents of tolerance and extracting tips and discounts as their own values. A mismatch only warns for now; the goal is a hard rule once these are handled.
- **Refunds, credit notes and discount lines.** Totals and line items must be positive today. Supporting negatives touches the extractor (sign), the form, how the manager sees a refund, and the totals rule.
- **Time zones in the future-date check.** A receipt is refused if its date is after today in UTC, so someone ahead of UTC can have a valid same-day receipt refused for a few hours. Fixes: one day of tolerance, or a company time zone setting.
- **Stale-state sweeper.** Nothing moves a receipt that stops making progress; for example a restart during extraction leaves it in `PROCESSING` forever. A scheduled sweep could handle each kind:
  - `PROCESSING` older than N minutes: move to `FAILED` ("interrupted") so the employee can retry or enter data by hand.
  - `UPLOADED` but never processed: start extraction again, or move to `FAILED`.
  - `FAILED`, `REVIEW` or `REJECTED` left untouched: remind the employee, or close or archive old rejections.
  - `SUBMITTED` waiting on a manager: remind or escalate.

  Thresholds would be environment variables, and every action would be an audit event with no actor.
- **Manager assignment and org charts.** One manager and one employee are assumed; any manager can decide any receipt, including their own, and the manager's table shows every manager's decisions. A first step: `users.manager_id` plus `receipts.assigned_manager_id` copied at submit, so each manager gets a queue and the workflow can refuse other deciders and self-approval.
- **Simultaneous decisions on one receipt.** The `SUBMITTED` check and the write are separate steps, so two managers deciding at the same instant could both pass. Accepted for simplicity with one manager. Fix: a conditional `UPDATE ... WHERE status = 'SUBMITTED'` that checks the row count, plus manager assignment.
- **Managers uploading their own receipts.** The upload endpoint refuses managers (403). Allowing it means dropping that role check and routing a manager's receipt to a different approver, which depends on manager assignment.
- **Stored files in subfolders by owner.** All files sit in one flat folder. `UPLOAD_DIR/<owner id>/<random name>` would ease audits and per-user cleanup, with a one-off script to move existing files. Hash-based names were rejected because identical uploads would share one file.
- **From demo product to shipped product: accounts and secrets.** Each of these exists so the project runs with no setup:
  - *Demo users with public passwords.* A shipped product has no built-in passwords: no automatic seeding, a create-user command or admin screen, and a forced password change at first login.
  - *Random signing key.* A persistent key from a secret store or environment variable, ideally rotatable, so sessions survive restarts and several processes can share them.
  - *HTTPS.* Run behind a reverse proxy that terminates TLS, which also lifts the Chrome/Firefox localhost restriction.
- **Account management.** No way to add a user, change or reset a password, or deactivate someone. Needs invitations or an admin screen, email password reset, and an `is_active` flag checked at login.
- **Login hardening.** Rate limiting or lockout, a minimum password length and leaked-password check, optional multi-factor authentication, and login audit records. `check_needs_rehash` could upgrade old hashes at the next login.
- **Server-side sessions.** A stolen cookie works until it expires, and sessions cannot be ended after a password change. A `sessions` table (one migration) with a random id in the cookie would allow revoking.
- **CSRF tokens.** A per-session token in every form (and sent by HTMX), or an `Origin` check on every POST, would protect independently of the browser, including the login form.
- **Returning to the requested page after login (`next`).** Not built. If added, accept only local paths (a single leading `/`, no `//`, no backslash); otherwise `/login?next=https://other-site` is an open redirect.
- **Bulk decisions and reversing a decision.** A manager decides one receipt at a time, and an approval cannot be undone. Bulk approve would need a selection column and per-receipt results; reversing needs a new status or move and an audit event.
- **Filter by employee email, or pick from a list.** The employee filter matches the name only and the employee has to type it. A drop-down of employees (and matching the email) would help once there are many.
