# AI Log

One entry per module: which tool was used, what it did, and what I changed by hand.

## Module 1: Scaffolding & Docker (2026-11-20)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat.
- **What it did:** Proposed the design choices (config loading, test client, HTMX delivery, Docker run mode) and drafted the app skeleton, `/health` endpoint, Dockerfile, compose file, requirements and smoke tests. Checked the pinned dependencies install and the tests pass on Python 3.13.
- **What I did by hand:** Ran the Docker commands, checked the container and port, installed the dependencies and ran pytest (5 passed, 1 expected HTMX warning). Made three edits (`app/config.py`, `.env.example`, `README.md`) to drop a Claude extractor option, then committed.

## Module 2: DB schema & migrations (2026-11-21)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, using its sandbox to run code.
- **What it did:** Walked through the schema decisions with me first (edited vs original values, comment history, line items, duplicates, foreign keys), then drafted the models, the Alembic setup, the first migration with seed categories, the schema tests and the Docker migration step. Ran the migration and 20 tests in its sandbox.
- **What I did by hand:** No code changes. Placed the files, ran the migration up and down, the drift check and pytest (25 passed), and confirmed in Docker that the container creates the database, migrates at startup and reports healthy.

## Module 3: Extractor interface + mock (2026-11-22)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, using its sandbox to run code.
- **What it did:** Discussed the design first (what the extractor takes and returns, confidence storage, category assignment, the totals rule, mock failure), then drafted the extractor package, its tests and the `MOCK_DELAY_SECONDS` and `MOCK_FAIL` settings. Ran 20 new tests and deliberately broke the mock to confirm the tests catch it.
- **What I did by hand:** No code changes. Placed the files, deleted a stray empty `.Rhistory` file, and confirmed pytest passes and the mock gives consistent output and fails on request.

## Module 4: Status workflow (2026-11-22 to 2026-11-24)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, using its sandbox to run code.
- **What it did:** Walked through the design first (transitions and who may make them, permissions, transactions, editing, audit events, errors, submit rules), then drafted `app/services/workflow.py`, 203 tests and a shared test-fixture move. Broke the workflow in 16 ways to confirm the tests catch each. Diagnosed my one failing test.
- **What I decided or did by hand:** Kept scope small (one manager, one employee; documented concurrency compromise) and set the submit rules (positive amounts, no future dates, warn only on a totals mismatch). Fixed a logging failure in `alembic/env.py` by hand, then ran the full suite and `alembic check`.

## Module 5: Upload & storage (2026-11-28)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, with access to my project folder and its sandbox.
- **What it did:** Walked through the design first (file types, size limit, save order, stored names, serving files, test hooks), reordered the modules so auth comes before the UIs, and drafted the upload endpoint, storage code and 59 tests. Ran them, broke the code in 24 ways, and tried a live upload in its sandbox.
- **What I decided or did by hand:** Moved auth earlier instead of adding a dev login, limited uploads to employees, chose the 10 MB limit and file-first save order, and dropped startup folder creation. Ran the full suite (307 passed) and `docker compose up --build`; a real upload was checked after login existed.

## Module 6: Auth & roles (2026-11-29)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, with access to my project folder and its sandbox.
- **What it did:** Walked through the design first (hashing, session cookie, signing key, CSRF, unauthenticated responses, demo users), then drafted the password, seeding and login code, the session setup and 56 new or changed tests. Ran them, broke the code in 31 ways, and ran a live server with curl.
- **What I decided or did by hand:** Chose Argon2id through a library, a signed id-only cookie and a random key per start (defended in the README), and demo users with fake public defaults. Left CSRF to `SameSite=Lax` and out-of-scope items as future improvements. Ran 363 tests, a Firefox login check and a real Docker upload.

## Module 7: Employee UI (2026-12-01)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, with access to my project folder and its sandbox.
- **What it did:** Walked through the design first (page layout, live row status, save and submit, errors, PDF handling, filters), then drafted the employee pages, templates, styling and JavaScript, the PDF-to-image conversion and the new tests. Ran the suite, deliberate-break checks, a live server and headless Chrome, and made my requested changes after each manual test.
- **What I decided or did by hand:** Chose the one-page table-and-pane layout, converting PDFs to images at upload, retry now, and approved `pypdfium2` and Pillow. After manual testing I directed layout, wording and behavior changes (row click, filter placement, themes, Tab fill) and listed sign-out and stacked sorting as future work.
- **Verification:** 530 tests passed. I checked the app in Docker and in a browser, including both themes and the login redirect after a restart.
