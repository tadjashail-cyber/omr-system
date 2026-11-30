# HFCFI OMR — Final update verification

## Changes in this update
- Login and protected routes accept Admin and Teacher only. Legacy student sessions are denied.
- Student self-signup and the student self-service results page are disabled. Student entries remain as internal academic records for teachers to match scanned sheets and manage grades.
- Student record creation no longer asks for an email or password; it creates a record with no usable login credential.
- Answer-choice headings were moved away from the instruction line and first bubble row. The generator and scanner use the same shared layout coordinates.
- Answer sheets include the supplied school logo and the full name HARDAM FURIGAY FOUNDATION INC.

## Executed verification
- Python compile check: PASS for all application Python files.
- PDF generation: PASS for 1, 30, 37, 50, 75, 100, 101, 150, 200, and 300 items.
- Page counts: 1–100 items = 1 page; 101–200 = 2 pages; 201–300 = 3 pages.
- Synthetic camera-image scanner pipeline: PASS for all tested item counts (1, 30, 37, 50, 75, 100, 101, 150, 200, 300); every expected answer was detected on the correct page in the controlled test conditions.
- Rendered PDF inspection: PASS for 37-item and 100-item layouts; A–E labels are separated from instructions and bubbles; only configured item numbers are printed.

## Not yet verified
- The full Flask integration test suite was not run in this environment because Flask/Werkzeug could not be installed (network unavailable). Run `pip install -r requirements.txt` then `python tests/run_tests.py` on the deployment computer.
- Synthetic scan tests are not a substitute for testing real printed sheets, real pencil marks, phone cameras, lighting, Android Chrome, or iPhone Safari.
- Handwritten Student ID recognition must still be checked by the teacher against the displayed ID image before saving.

## Operational reminder
Use HTTPS for phone-camera access. Keep the original database backup separately. This ZIP intentionally excludes live database files, backups, and secret keys; the app initializes a fresh database on first run.

## Re-check (2026-11-25)
- Tests updated for the current design: the "Examination name" field was removed, so the exam title is now the subject; a teacher adding a student is always placed in their active Year / Set.
- `python tests/test_parts.py` on a fresh install: all checks PASS (sheet + scan for 8 layouts, exam create/setup/delete routes, locking of sheet/scanner until the key is complete).
- Smoke test (Flask test client, Admin and Teacher): every page opened without a server error; exam creation, answer-key, setup, sheet and scanner pages load.
- `python tests/run_tests.py`: the account, student, exam and permission checks PASS. The scanner/OCR section needs the MNIST sample from `mlxtend` (see README section 5), which could not be downloaded in the checking environment; run it on the deployment computer with `pip install mlxtend scikit-learn` and record the result here.
- Still not verified: real phone cameras, real printed sheets, real pencil marks and real student handwriting.

## Update (2026-11-26)
- **System Settings page added** (`/settings`, Admin only; link in the Admin sidebar). It saves grading method, transmutation base, passing grade, maximum items (1–300) and optional weights by activity type. Inputs are validated on the server; Teachers get 403; missing CSRF is rejected. New test: `python tests/test_settings.py` — 20 checks, ALL PASSED.
- **Super Admin leftovers removed:** the unused `templates/courses.html` (it pointed to a non-existent endpoint) and the unreachable `admin`/`courses` branches in `create_account`. The startup migration that deletes a legacy Super Admin account from an older database is kept on purpose, so old databases still upgrade safely.
- **`start-omr.bat` rewritten:** finds `py` or `python`, installs `requirements.txt` on the first run (waitress is now included), shows the laptop's IP for phones, opens the browser, and keeps the window open with a clear message on any error. Not executed in this checking environment (Windows only); the same `app:app` was started with a local server and `/login`, `/signup/admin`, `/signup/teacher` and static files returned 200, `/signup/student` returned 404, protected pages redirected to login.
- Re-run: `tests/test_parts.py` ALL PASSED; `tests/run_tests.py` 32 checks PASS up to the scanner/OCR section, which still needs the `mlxtend` MNIST sample (not downloadable here). All `url_for` endpoints and templates resolve; no unused templates remain.
- Still not verified: the .bat on a real Windows PC, real phone cameras, printed sheets, pencil marks and real student handwriting.

## Update (2026-11-29) — Student ID changed from handwriting to bubbles
- Answer sheet: the six handwritten ID boxes are replaced by a 6 × 10 bubble grid (rows = digits of COL-dd-dddd, columns 0–9). Course / Year-Set / Type / Date / Subject were rearranged to make room; the answer area is unchanged (old sheets still scan their answers).
- Scanner reads the ID from the bubbles with the same darkness rule as the answers. Blank / double / faint rows are flagged and never guessed. Handwriting OCR (`omr/digits.py`, model, training tool, OCR tests) removed. Class-list matching now filters by the clearly shaded rows instead of OCR probabilities.
- Clean ID + exact class student → verified automatically (audit event `id_auto_verified`); unclear IDs keep the manual confirm / Edit Student ID path.
- `python tests/run_tests.py`: 105 checks, 104 pass except the access-control check *“Teacher cannot open exam outside assignment”*, which already failed before this change (a teacher can open the answer-key page of an exam they own even when it is outside their assignment; `app.py` was not touched). Needs the owner's review.
- `python tests/test_parts.py` and `python tests/test_settings.py`: ALL PASSED. Out-of-date checks were corrected (`/courses` route removed, export now needs `?what=`, exam titles are now the subject, Admins can open System Settings).
- Still not verified: real printed sheets, real pencils/pens, real phone cameras.
