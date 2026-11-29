# Receipt Approval System

A lightweight web app where employees upload receipts, AI extracts the data, the employee reviews and submits, and a manager approves or rejects.

> Work in progress. So far: the project scaffolding, the database schema (tables and migrations), the receipt extractor interface with a mock extractor, the status workflow, receipt upload and storage, and login with demo users.

## Requirements

- Docker with the Compose plugin, **or** Python 3.13
- **Internet access in the browser.** The UI loads HTMX from a CDN (unpkg.com). Pages render offline, but HTMX interactions won't work. The pinned version is set in `app/templates/base.html`.

## Run with Docker

```bash
docker compose up --build
```

Open http://localhost:8000 in **Chrome or Firefox** and log in with a demo account (see [Login and users](#login-and-users); Safari cannot keep the login over plain `http://`). Health check: http://localhost:8000/health

The database is created and brought up to date automatically each time the container starts (`alembic upgrade head`). It is stored in `./data/app.db` on your machine, so it survives restarts.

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
| `EXTRACTOR` | `mock`, `ollama` | `mock` |
| `DATABASE_URL` | a SQLAlchemy database URL (SQLite) | `sqlite:///data/app.db` |
| `MOCK_DELAY_SECONDS` | seconds the mock extractor waits, 0 or more (only used when `EXTRACTOR=mock`) | `2` |
| `MOCK_FAIL` | `true` makes every mock extraction fail (only used when `EXTRACTOR=mock`) | `false` |
| `UPLOAD_DIR` | folder where uploaded receipt files are stored | `data/uploads` |
| `MAX_UPLOAD_BYTES` | largest receipt file accepted, in bytes (1 or more) | `10485760` (10 MB) |
| `SESSION_MAX_AGE_SECONDS` | how long a login lasts, in seconds (1 or more) | `28800` (8 hours) |
| `DEMO_EMPLOYEE_EMAIL`, `DEMO_EMPLOYEE_PASSWORD` | the demo employee account (see [Login and users](#login-and-users)) | `demo-employee@example.com`, `demo-employee-password` |
| `DEMO_MANAGER_EMAIL`, `DEMO_MANAGER_PASSWORD` | the demo manager account | `demo-manager@example.com`, `demo-manager-password` |

An invalid `EXTRACTOR` value, a negative `MOCK_DELAY_SECONDS`, a `MAX_UPLOAD_BYTES` or `SESSION_MAX_AGE_SECONDS` below 1, or a blank `DEMO_*` value stops the app at startup with an error. A relative SQLite path in `DATABASE_URL`, and a relative `UPLOAD_DIR`, are relative to where the app starts (the repo root without Docker, `/app` in Docker). There is deliberately no setting for the key that signs the login cookie (see [Login and users](#login-and-users)).

## Database

SQLite, accessed with SQLAlchemy 2.0. The schema is managed with Alembic migrations (`alembic/versions/`) and applied with `alembic upgrade head`. Docker runs this on every container start; without Docker, run it yourself (see above).

Tables: `users`, `categories` (the company's cost categories; the first migration inserts a placeholder starting list: Meals, Travel, Lodging, Office supplies, Other), `receipts`, `line_items`, `reviews` (one row per manager decision, so earlier rejection comments are never overwritten) and `audit_events`.

Design notes and limitations:

- **`FAILED` status.** It is an additional status beyond Uploaded, Processing, Review, Submitted, Approved and Rejected. A receipt whose extraction fails moves to `FAILED`, keeps its uploaded file and can be retried, instead of being stuck in Processing.
- **Money is stored as integer cents.** This assumes currencies with two decimal places. Currencies with none (JPY) or three (KWD) are not handled correctly.

## Receipt extraction

Extractors read an uploaded file and return the receipt's data. They all follow one interface (`app/services/extractors/base.py`): `extract(file_path, categories)`, where `categories` is the company's list of category names. The result holds the merchant, purchase date, total, currency, tax, the line items (an amount and a guessed category each) and a confidence score per field. An extractor never touches the database, and raises `ExtractionError` if it cannot read the receipt. The `EXTRACTOR` setting picks which one runs (`get_extractor()` in `app/services/extractors/__init__.py`).

- **Mock (default).** It does not read the receipt. It invents a plausible one from the file's SHA-256 hash, so the same file always gives the same result, and it waits `MOCK_DELAY_SECONDS` to imitate a slow AI call. Setting `MOCK_FAIL=true` makes every extraction fail, to test the failed state and retry.
- **Ollama.** Planned, for live extraction with a local model. The `EXTRACTOR` setting accepts `ollama`, but the extractor is not built yet.

Design notes and limitations:

- **Totals.** The extractor contract assumes every receipt has at least one line item and that the line items plus tax equal the total. The mock always satisfies this. Real receipts can break it (see Future improvements).
- **Confidence scores** are a dictionary of scores from 0 to 1 (one per field, plus one entry per line item), meant to be stored as-is in the `receipts.confidence` JSON column.

## Status workflow

All status changes go through `app/services/workflow.py`, which checks that the move is allowed, checks that the person making it is allowed to, and writes an audit event. Nothing else sets `receipts.status`.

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

Any other move is refused. Fields and line items can only be edited in Review, by the owner (`update_receipt`, `set_line_items`).

Design notes and limitations:

- **Submit rules.** A receipt can be submitted when it has a merchant, a purchase date (not in the future), a total above zero and a currency; at least one line item; an amount above zero and a category on every line item; and a tax that is not negative, if present. Every problem is reported at once.
- **Totals mismatch.** If the line items plus tax differ from the total, the receipt can still be submitted. The difference is recorded in the audit event so the manager can see it (see Future improvements).
- **Text fields.** Spaces, tabs and newlines at the ends of text are trimmed before saving, and a blank value counts as missing. The currency is stored in capitals and must be three letters. A rejection needs a comment. The database check on the rejection comment is only a backstop: it catches empty and spaces-only comments, and the workflow catches the rest.
- **Errors.** The workflow raises `InvalidTransition`, `PermissionDenied` or `ValidationFailed` (all subclasses of `WorkflowError`) before it writes anything, so a refused action changes nothing.
- **Commits.** Workflow functions add rows but do not commit. The caller commits once, so a status change, its audit event and any review row succeed or fail together. `process_receipt` runs after the response has been sent, as a background task, so it opens its own database session and commits itself.
- **Failed extraction.** If the extractor raises `ExtractionError`, its message becomes the receipt's `failure_reason`. Any other error stores a generic reason and logs the details, so a receipt is not left in Processing.

## Receipt upload and storage

`POST /receipts` takes one file (form field `file`) from a logged-in employee, stores it, creates the receipt in `UPLOADED` with a `RECEIPT_UPLOADED` audit event, starts the extraction in the background and answers `303 See Other` with `Location: /receipts/{id}`. `GET /receipts/{id}/file` returns the stored file to the receipt's owner or to any manager. The code is split in three: `app/routers/receipts.py` handles the requests, `app/services/storage.py` checks, hashes and saves the bytes, and `register_upload` in `app/services/workflow.py` creates the row and the audit event.

- **Accepted files.** JPEG, PNG and PDF, up to `MAX_UPLOAD_BYTES`. The type is decided from the first bytes of the file. The browser's `Content-Type` and the file name are supplied by the user, so they are ignored. A refused file gets 415 (wrong type), 413 (too large) or 400 (empty), and nothing is stored.
- **Storage.** Files go to `UPLOAD_DIR` under a random name (`<32 hex characters>.<jpg|png|pdf>`); the extension comes from the detected type. The name the user's browser sent is kept in `receipts.original_filename` for display only, after dropping any folder part and non-printable characters. Each save creates the upload folder if it is missing, so deleting it by hand does no harm.
- **Order of steps.** The file is streamed to a temporary name while its SHA-256 is computed, then renamed to its final name (an atomic step: the file appears whole or not at all). Only then is the database row created and committed, and the extraction starts after the response. So a row never points at a missing file. If the row cannot be saved, the stored file is deleted again.
- **Who may upload.** Employees only. A manager gets 403 (see Future improvements). Only owners and managers can fetch a file; anyone else gets the same 404 as for a receipt that does not exist.

Design notes and limitations:

- **No upload form yet.** The employee UI module builds it. Until then a receipt can be uploaded by logging in and posting the file with a tool such as curl, and the tests cover the endpoint (most of them pick the user by replacing `get_current_user`; `tests/test_auth.py` uses the real login).
- **No receipt page yet.** The 303 redirect points at `/receipts/{id}`, which the employee UI module will build. Until then that address answers 404.
- **Type check.** Only the start of the file is checked, so a damaged or hand-made file with a valid start is stored; the extractor then fails and the receipt moves to `FAILED`. A PDF must start with `%PDF-` exactly. HEIC (iPhone) and WebP images are not accepted.
- **Size limit.** The web framework receives the whole upload into a temporary file before this code runs, so `MAX_UPLOAD_BYTES` protects the stored files and the extractor, not the server's bandwidth or temporary disk space. Limiting that needs a reverse proxy (for example nginx's `client_max_body_size`) in front of the app.
- **PDFs and the extractor.** The mock extractor accepts any file. Ollama's vision models read images, not PDFs, so the live extractor module has to convert PDF pages to images.
- **A crash between the commit and the background task** (for example a server restart) leaves the receipt in `UPLOADED`. The stale-state sweeper in Future improvements covers it.
- **Errors** are plain HTTP status codes with a short JSON message. The employee UI module will show them in the page.

## Login and users

Employees and managers log in at `/login` with an email and a password. Every page except `/login`, `/health` and `/static` needs a login. Logging in always leads to `/`, which for now only shows who is logged in and a logout button (the employee and manager screens come in later modules).

**Demo accounts.** When the app starts it creates two users if their emails are not in the database yet (`app/services/seed.py`), so a fresh clone works with no setup:

| Role | Email | Password |
| --- | --- | --- |
| employee | `demo-employee@example.com` | `demo-employee-password` |
| manager | `demo-manager@example.com` | `demo-manager-password` |

These passwords are **fake, public and for evaluation only**. Set the `DEMO_*` variables (see Configuration) to use other values, and the app logs a warning at every start while a built-in demo password is in use. An existing user is never changed, so changing a `DEMO_*_PASSWORD` value later does not update a password that is already in the database. Emails are saved and matched trimmed and in lower case.

How it works:

- **Passwords** are hashed with Argon2id (the `argon2-cffi` library) before they are saved in `users.password_hash`. The library chooses a random salt and its recommended cost settings, and writes them into the hash string. The plain password is never stored or logged.
- **The login** is a cookie that holds only the user's id, signed so it cannot be edited. The user is loaded from the database on every request, so a changed role or a deleted user takes effect at once. It lasts `SESSION_MAX_AGE_SECONDS` (8 hours). The cookie is `HttpOnly` (page scripts cannot read it), `SameSite=Lax` (browsers do not send it with requests started by other sites) and `Secure` (sent only over HTTPS).
- **Logging out** is a POST that removes the cookie from that browser. A GET cannot log anyone out.
- **Not logged in.** A browser opening a page is redirected to `/login`. An HTMX request gets `401` with an `HX-Redirect: /login` header (a plain redirect would put the login page inside a page fragment). Anything else gets `401` and a short JSON message.
- **Login errors.** A wrong password and an unknown email get the same message, and an unknown email is still checked against a dummy hash, so neither the message nor the response time shows which emails exist.

Design notes and limitations:

- **The signing key is random and is created every time the app starts.** This is deliberate. A key written in the repository would be public, and anyone who knew it could forge a manager's cookie without a password. A key supplied through an environment variable would need a setup step before `docker compose up` works. Generating it at startup needs neither, and nothing secret is shipped. The costs: every restart or rebuild logs everyone out (running with `--reload` logs you out each time a Python file changes), and the app works only as a single server process, because a second process or container would have a different key and reject the first one's cookies. The start command runs one process, so this holds. There is no setting for the key on purpose; a real deployment needs one (see Future improvements).
- **The cookie is always `Secure`.** Chrome and Firefox accept it on `http://localhost`, so local use works there. Safari does not, and neither does any other address served over plain `http://` (a LAN IP address or a host name), so login fails in those cases. Use Chrome or Firefox on `http://localhost:8000`, or put the app behind HTTPS.
- **CSRF** (another site making a logged-in browser submit a form to this app) is handled only by `SameSite=Lax`. There is no per-form token, so the protection depends on the browser honoring that attribute, and the login form itself is not protected.
- **A stolen cookie works until it expires.** The login lives in the cookie and nothing is stored on the server, so logging out removes it from that browser but cannot cancel a copy.
- **No `next` parameter.** After login the user always lands on `/`, never on the page they first asked for. Returning to that page would need protection against open redirects (see Future improvements).
- **Not built:** registration, password change or reset, account lockout, deactivating a user. The accounts are the two demo users.

## Tests

```bash
pytest
```

## Troubleshooting

- **Docker on Linux, permission errors on `./data`:** the container runs as uid 1000 (a non-root user). This was tested on Docker Desktop for Windows, where it is handled for you. On Linux it works out of the box when your user's uid is 1000 (typically the first user account); otherwise change the owner of `data/` or set `user:` in `docker-compose.yml`. A wrongly owned `data/` usually shows up as a SQLite `unable to open database file` error from the migration step when the container starts.

- **Login does not work in Safari, or on an address other than `http://localhost`:** the login cookie is `Secure`, so the browser only keeps it over HTTPS (Chrome and Firefox make an exception for `localhost`). Use Chrome or Firefox on `http://localhost:8000`.
- **`RuntimeError: Could not create the demo users` at startup without Docker:** the database has not been migrated. Run `alembic upgrade head` first (see Run without Docker).

## AI tools used

_To be completed. Development log: `docs/AI_LOG.md`._

## Future improvements

- **Field-level edit history.** Today an employee's edits overwrite the receipt's columns, the raw AI output is kept unchanged in `receipts.extracted_data`, and `audit_events` records status changes only. So the net difference between the AI's values and the final values is visible, but not who changed what, when, or any intermediate edits. A field-level history would close that gap, which matters for audits and disputes. Either write a `FIELD_EDITED` event into `audit_events.detail` (`{field, old, new}`) whenever an edit is saved, or add a `receipt_edits` table (receipt_id, field, old, new, actor_id, created_at). It needs one new migration and one write at the edit endpoint. The saved `extracted_data` is the baseline the first edit is compared against.
- **Link a duplicate to its original (`duplicate_of_id`).** Today, uploads are checked against existing receipts with the same `file_hash` and flagged. The flag is worked out when a receipt is displayed, and no specific link is stored. A nullable, self-referencing `receipts.duplicate_of_id`, set at upload in a second migration, would let a manager click through to the exact earlier receipt, and would make the flag a stable record that can be queried and reported on. This is one migration (a column plus a foreign key, rebuilt in batch mode on SQLite) and a small change to the upload code.
- **Employee and manager departures.** Today, foreign keys block deleting a user who still has receipts, reviews or audit events. A standard archive process for separations could move the departing user's rows (and files) into archive tables, possibly with an `is_active` flag on `users` to deactivate login first. Open point: how to archive a manager whose decisions are referenced by other people's receipts.
- **Manager-defined categories.** Today there is one company-wide `categories` list, defined by the company. Letting managers add or edit categories for their own team or department would give flexibility in a large company. Structurally this means a nullable owner or department column on `categories`, name uniqueness per scope instead of global (a constraint change, so a batch-mode migration), and a manager-facing screen with a permission check.
- **Retiring categories.** Today the list can grow (new categories are added by migration), but a category that line items use cannot be deleted (foreign key, no cascading deletes), so retiring one isn't supported. The same kind of archive process as for users could move retired categories to an archive table while old line items keep their reference. A lighter first step is an `is_active` flag on `categories` (one migration, plus a filter so the category dropdown hides inactive ones).
- **Rounding, tips and discounts in the totals.** Today the extractor contract assumes the line items plus tax equal the total, and the mock always produces receipts that do. Real receipts often break this: tax may be rounded per item or per receipt, a tip or service charge may be added after tax, and discounts or coupons reduce the total. Handling them could mean allowing a tolerance of a few cents, extracting tips and discounts as their own values, and showing a mismatch to the employee as a warning with the reason instead of a hard error. The status workflow deliberately takes the softer line for now: a mismatch does not block submission. It is recorded in the submit audit event so the manager can see it, because blocking would strand legitimate receipts that include a tip, a discount or per-item tax rounding. Once those cases are handled, the goal is to turn this warning into a hard rule.
- **Refunds, credit notes and discount lines.** Today a receipt can only be submitted with a positive total, and every line item must have a positive amount, so a refund (a negative total) or a discount line (a negative line item) cannot be submitted. Supporting them touches several places: the extractor has to read the sign correctly (receipts often print a refund without a minus sign), the form has to accept a minus sign, the UI has to make a refund obvious to the manager, and the totals rule has to hold with negative amounts. The submit rules also reject a purchase date in the future, which catches typing mistakes and placeholder dates.
- **Time zones in the future-date check.** Today a receipt is refused at submit if its purchase date is after today's date in UTC. For someone whose local date is ahead of UTC (in Australia, early in the morning, for example), a valid same-day receipt is refused for a few hours each day. Possible fixes: allow one day of tolerance, or compare against today's date in a company time zone set by an environment variable.
- **Stale-state sweeper.** Today nothing moves a receipt that stops making progress. The motivating case: if the server restarts while a receipt is being extracted, the background thread dies with it and the receipt stays in `PROCESSING` forever, because nothing else will move it. A scheduled sweep would find receipts that have sat in one status longer than a threshold and handle each kind:
  - `PROCESSING` older than N minutes: move to `FAILED` with a reason such as "interrupted", so the employee can retry or enter the data by hand.
  - `UPLOADED` but never processed: start extraction again, or move to `FAILED` if it cannot start.
  - `FAILED` and not reviewed: remind the employee to retry or enter the data by hand.
  - `REVIEW` left untouched: remind the employee to finish and submit.
  - `SUBMITTED` waiting on a manager: remind or escalate to the manager.
  - `REJECTED` older than a threshold: close it or archive it, or remind the employee.

  Thresholds would be environment variables, and every action the sweeper takes would be written as an audit event with no actor (the system).
- **Manager assignment and org charts.** Today the system assumes one manager and one employee. Any manager can decide any submitted receipt, and nothing stops a manager from approving their own receipt. A real company needs each receipt to go to one specific manager. A first step is a nullable self-referencing `users.manager_id` (each employee has one manager), plus a `receipts.assigned_manager_id` copied when the receipt is submitted, so the receipt keeps a permanent record of who it was sent to even if the org chart changes later. That gives the manager a simple queue (their assigned, submitted receipts) and lets the workflow check that only that manager may decide, and that nobody decides their own receipt. Companies with several approvers per employee would need a many-to-many table and a way to choose one at submit time. This needs one migration (a column and a foreign key, rebuilt in batch mode on SQLite), seeded demo relationships, and changes to the manager screen and the workflow checks.
- **Simultaneous decisions on one receipt.** Before saving a manager's decision, the workflow checks that the receipt is still `SUBMITTED`. That check and the write are two separate steps, so if two managers decide the same receipt at the same instant, both could pass the check, and the later write would win. With one manager in the assumed user network this is unlikely, and I accepted it for simplicity. The fix is a conditional update (`UPDATE receipts SET status = ... WHERE id = ? AND status = 'SUBMITTED'`) that checks how many rows changed, together with the manager assignment above so only one manager can decide a given receipt.
- **Managers uploading their own receipts.** Today only employees can upload a receipt; the upload endpoint refuses a manager (403). A manager who travels or buys supplies has no way to expense it. Allowing it means dropping the role check in the upload workflow function and deciding who approves a manager's receipt, because a manager approving their own receipt is not blocked today. That depends on the manager assignment above: route a manager's receipt to a different manager, or to a second approver, and refuse self-approval in the workflow.
- **Stored files in subfolders by owner.** Today every receipt file sits in one flat folder (`UPLOAD_DIR`) under a random name, so finding one person's files means looking each receipt up in the database. Storing them as `UPLOAD_DIR/<owner id>/<random name>` would make manual audits and per-user cleanup simple at scale (and keep any single folder from growing very large). The path would be built from `owner_id` and `generated_filename`, or the owner folder could be stored as part of `generated_filename`, which needs no schema change. Moving existing files is a one-off script. Hash-based file names were rejected, because identical uploads would then share one file and deleting one receipt would remove the file of another.
- **From demo product to shipped product: accounts and secrets.** Several login choices exist so the project runs with no setup, and each would have to change before a real deployment:
  - *Demo users with public passwords.* The two accounts and their passwords are written in the code and this README. A shipped product would have no built-in passwords: no automatic seeding (or seeding only when the operator supplies the values), a create-user command or an admin screen, and a forced password change at first login.
  - *Random signing key.* The key is generated at every start (see Login and users), so restarts log everyone out and only one process works. A shipped product needs a persistent key from a secret store or an environment variable, ideally with support for rotating it, so sessions survive restarts and several processes or containers can share them.
  - *HTTPS.* The cookie is already `Secure`; production needs the app behind HTTPS (TLS terminated by a reverse proxy), which also lifts the local-only Chrome/Firefox restriction.
- **Account management.** Today there is no way to add a user, change a password, reset a forgotten one or deactivate someone. Needs invitations or an admin screen, a password reset by email, and an `is_active` flag on `users` (the same flag mentioned under departures above) that the login checks.
- **Login hardening.** Rate limiting or temporary lockout after repeated failed logins, a minimum password length and a check against known leaked passwords, optional multi-factor authentication, and an audit record of logins. The password library can also report when a stored hash used older cost settings (`check_needs_rehash`), so hashes could be upgraded at the next successful login.
- **Server-side sessions.** Today the login lives in the cookie, so a stolen cookie works until it expires and "log out everywhere" or ending a user's sessions after a password change is impossible. A `sessions` table (one migration) holding a random id in the cookie would allow revoking sessions.
- **CSRF tokens.** Today only `SameSite=Lax` protects form posts. A per-session token in every form (and sent as a header by HTMX), or a check of the `Origin` header on every POST, would add protection that does not depend on the browser, including for the login form.
- **Returning to the requested page after login (`next`).** Deliberately not built: after login the user always lands on `/`. If added, only local paths may be accepted (start with a single `/`, no `//`, no backslash), otherwise `/login?next=https://other-site` becomes an open redirect that sends a freshly logged-in user to a look-alike site.
- **Role guard for pages.** Who may make each move is decided in the workflow, and routers only check that someone is logged in. Once the manager screens exist, a small dependency that refuses non-managers on manager-only pages (before any workflow call) would give them a clean 403 page.
