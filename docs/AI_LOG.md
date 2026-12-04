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

## Module 8: Manager UI (2026-12-02)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, with access to my project folder and its sandbox.
- **What it did:** Laid out the design choices first (who may open manager pages, what a manager sees, the decision form, double decisions), then drafted the manager router, templates, table queries and tests, and the manager guard. Ran the suite, deliberate-break checks, a live server and headless Chrome. After my manual checks it added the employee filter, narrowed the form column in both views, and moved the Reopen button. It also found and fixed a bug in module 7's flash messages: a second queued message was lost because the list was changed in place and the session cookie was not updated.
- **What I decided or did by hand:** Chose a router-level guard that answers 404 to non-managers, a separate manager route and templates for `/`, managers seeing only submitted, approved and rejected receipts, green Approve and red Reject with confirmation pop-ups, a required rejection comment shown by a red box, and landing back at the table after a decision. After testing I asked for the employee filter, a form column about 60 to 70 percent of its old width in both views, and Reopen under the line items. I reviewed every file before committing.
- **Verification:** In Claude's sandbox, 594 tests passed with the one known warning, plus 41 deliberate breaks (one survivor, a weak assertion, was strengthened), a live run with curl and headless Chrome. On my machine I ran pytest in the virtual environment, and checked the pages in Firefox and in Docker, on the first draft. The employee filter, the narrower form column and the Reopen move came after those checks. I re-ran pytest and re-checked these three changes on my machine afterwards. The last two changes (the Back to Receipts link on the error page, and decision buttons that switch off after a click, as the upload button does) were verified in the sandbox only: 594 tests and a headless Chrome check that a cancelled pop-up leaves the buttons on and an accepted one still sends the chosen action. Chrome, Safari and Linux were not tested.

## Module 9: Live extractor (2026-12-02 to 2026-12-03)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, with access to my project folder and its sandbox.
- **What it did:** Laid out the provider options first (local model, paid API, hosted free tier), then drafted the Gemini extractor, the per-upload reader choice, the failure codes and messages, the confidence rules, the upload-page note, 17 invented test receipts with ground truth, and the tests. Ran the suite, deliberate-break checks, a live server with headless Chrome, and walked me through the API key and a smoke test script.
- **What I decided or did by hand:** Switched from Ollama to the Gemini free tier, pinned `gemini-3.5-flash-lite`, kept the reader choice in the audit event instead of a new column, wrote the four failure messages, and kept the table's category spelling. I created the API key myself and kept it out of chat and files, ran the smoke and burst tests with it, and checked the free-tier limits in AI Studio.
- **Verification:** 772 tests passed in Claude's sandbox (17 real-service tests skipped). The sandbox cannot reach Google, so a live upload there ended in the expected `unavailable` failure. The extractor against the real service is checked on my machine with `tests/test_live_real.py`.


## Module 10: Duplicates, confidence and history (2026-12-03)

- **Tool:** Claude (Sonnet 5.5) in a claude.ai Project chat, with access to my project folder and its sandbox.
- **What it did:** Reported where the four bonus features stood and laid out the design choices, then drafted duplicate detection, the confidence display, the History section, the tests and the README text. After I reviewed the first draft it replaced the background colors with eye icons, moved the history under the table, and made line items keep their own scores when a row is removed. After my checks on my machine it moved the exact-file check to upload time, added the undo button, red eyes for typed-in details, a filled eye for the light theme and a larger History heading. It later made the light-theme undo arrow black and added a future-dated synthetic receipt, so an orange eye can be produced with Gemini. Ran the suite, deliberate-break checks, a live server and headless Chrome. It also pointed out that the README claimed a duplicate check that did not exist yet.
- **What I decided or did by hand:** Chose no unique constraint, matching by file hash and by four fields across all employees, refusing exact duplicates and only warning on near ones, computing matches when needed, confidence colors that disappear on edit and show only in review and submitted (first as field backgrounds, then, to cut clutter, as eye icons), no flag on cleared fields or a missing tax, refusing a repeated file already at upload (after I ended up with a stranded duplicate), an undo button in place of the eye on edited fields, red eyes when details are entered by hand, a history section for both roles, and no logging of field edits.
- **Verification:** On my machine the second draft passed `pytest` and my manual checks, except for the problems that led to the changes above. On the third draft, `pytest` passed on my machine and I checked the upload refusal, the undo button, the History heading, the light-theme eyes and the red eyes on typed-in details; I asked for a black arrow in place of its grey square. The final version passed 871 tests in Claude's sandbox (18 real-service tests skipped). I then checked the black arrow and the future-dated receipt with Gemini: both worked.