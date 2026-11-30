# HFCFI Web-Based OMR Examination Checking System

This ZIP contains the complete application source. It intentionally does not include a live school database, database backups, or secret key.

## 1. Install / update (Windows)

1. Stop the currently running server. Make a backup copy of the entire existing `omr-system` folder.
2. Extract this ZIP. It creates a fresh `omr-system` folder with the application files.
3. If updating an existing installation, copy your backed-up `database/omr.db`, `database/secret.key`, and `uploads/` folder into the extracted `omr-system` folder. Do not overwrite your backup. If this is a fresh installation, skip this step.
4. **Easiest way: double-click `start-omr.bat`.** It finds Python, installs the required packages on the first run (internet needed once), starts the server with waitress on port 8000 and opens the browser at `http://127.0.0.1:8000`. Keep its window open while the system is in use. Python 3.11–3.13 is recommended (OpenCV wheels may be unavailable for newer versions).
5. Manual alternative: `py -m pip install -r requirements.txt`, then `py app.py` (development server, port 8000).
6. On a fresh database, create an Admin account through the Admin sign-up process. There is no Super Admin account or Super Admin login.

On first start, database migrations run automatically and create a timestamped backup before applying pending migrations. Existing users, courses, exams, answer keys, and records are preserved when you copy the existing database into the new package.

## 2. Roles
Admin (system-wide or course-level permissions) · Teacher (assignment picked after login). Admins also have **System Settings** (sidebar): grading method (percentage or transmuted), transmutation base, passing grade, maximum items per exam (1–300) and optional weights by activity type. Settings apply to the whole system; grades already saved keep their stored value until recalculated. Students are maintained as academic records by authorised personnel and do not have login access.
Accounts created directly by an authorised admin are active immediately; Admin sign-ups are active immediately (one Admin per course), while Teacher applications must be approved by the Admin of the selected course. Student records are created and managed by authorised school personnel; no student email, password, signup, login, or self-service results page is provided.
The application login screen exposes only Admin and Teacher. A one-time startup migration removes any legacy Super Admin account from an older database; the remaining legacy database-schema compatibility check is used only to safely identify and retire that account. Existing student records remain available to authorised personnel; student login is denied.

## 2b. Examination parts (Multiple Choice / True or False)
* **Create examination** → tick **Multiple Choice** (number of items, 2–5 choices) and/or **True or False** (number of items). Both can be used in one exam; Multiple Choice is printed first (Part I), True or False after it (Part II). The total is limited by *max items* in Settings (default 300).
* The answer key is shown as shaded bubbles. It **cannot be saved until every item has an answer** (checked in the browser and again on the server). Until the key is complete the answer sheet and the scanner stay locked.
* **Setup** (per exam): rename, change type/date, and change the parts. Answers that still fit are kept; new items must be answered. Items/choices are locked once students have saved results.
* **Delete** (per exam, owner): asks for confirmation, removes the key, saved results and draft grade records. It is refused while PUBLISHED grades exist for that exam.
* The answer sheet adapts to the parts: columns, row height and bubble size are computed per page (`omr/layout.py`), and the scanner reads the same geometry. **Sheets printed before this update use the old fixed layout — print them again.** Old exams open as 5-choice (A–E).
* Run `python tests/test_parts.py` (temporary database) to verify layout, PDF, scanner and the exam routes.

## 2c. Database structure (v4)
Staff and students are **separate tables**. Students are academic records only: no password, no login, no status.

| Table | Purpose |
|---|---|
| `users` | Login accounts only: `admin` and `teacher` (name, email, password hash, role, status, course). |
| `students` | `student_code` (COL-00-0000, unique), full name, course, year level, class set. |
| `courses`, `admin_scopes`, `teacher_assignments` | Course list, what an Admin / Teacher may see. |
| `exams`, `answer_keys` | Exam setup (subject, type, date, parts) and its correct answers. |
| `results` | One scanned sheet per student per exam (`student_id` -> `students.id`). |
| `grade_records` | Draft / published grades (`student_id` -> `students.id`). |
| `scan_drafts`, `scan_audit`, `settings`, `schema_migrations` | Scanner work-in-progress, audit trail, system settings, version history. |

Upgrading an older database is automatic on first start: a backup (`database/backups/omr_pre-v4_*.db`) is made, students move from `users` to `students` **with the same ids** (so every result and grade stays with the right student), and unused columns are dropped (`employee_id`, `requested_teacher_id`, `requested_subjects`, `exams.title`, `exams.item_count_locked`). A fresh install creates the final structure directly. Run `python tests/test_students_table.py` to verify.

## 3. Scanning workflow
Scan Answer Sheets → choose exam → **Open camera** (rear camera preferred) → align sheet in the guide → capture → Continue →
automatic cleaning/alignment/bubble detection → review (original + cleaned images, Student-ID bubbles as read, student, answers, grade) →
fix uncertain items → **Confirm and save**. When the six Student-ID rows are shaded clearly and the ID belongs to a student of the exam's class, the student is **verified automatically** (no extra click, no comparing handwriting). Only unclear IDs ask the teacher to confirm / **Edit Student ID**.
Nothing is saved before confirmation. Results are saved as **draft** grade records; publish from *Grades & records*.
Gallery upload exists only as a backup (collapsed under the camera).

## 4. Deploy for phones (HTTPS is required for the camera)
Browsers only allow camera access on `https://` (or `localhost`). Deploy on a server with a domain and HTTPS, e.g.:
```
pip install -r requirements.txt   (waitress is included)
set OMR_HTTPS=1            (Linux: export)
set OMR_SECRET_KEY=<long random string>   (optional; otherwise a random key is stored in database/secret.key)
waitress-serve --host=127.0.0.1 --port=8000 app:app
```
Put a reverse proxy (Caddy / nginx / IIS) with a TLS certificate in front of it. Do **not** expose `py app.py` (development server) publicly.
Environment variables: `OMR_HOST`, `OMR_PORT` (default 8000), `OMR_DEBUG=1` (local only), `OMR_HTTPS=1`, `OMR_SECRET_KEY`.
Back up `database/omr.db` and `uploads/` regularly. Internet access is required for the hosted system.

## 5. Student ID = shaded bubbles (no handwriting, no OCR)
The Student ID `COL-dd-dddd` is shaded on the sheet: **6 rows (one per digit) × 10 bubbles (0–9)**, one bubble per row. The scanner reads it exactly like an answer.
* A row is trusted only if exactly **one** bubble is clearly shaded. Blank, double-shaded or very light rows are shown as “?” and are **never guessed**.
* All six rows clear + the ID is a real student of the class → verified automatically (`AUTO_VERIFY_CLEAN_ID` in `scan_api.py`; set it to `False` to make the teacher click confirm again).
* Some rows unclear → the class list is filtered by the clear rows; if exactly one student fits it is suggested (teacher must confirm), if a few fit they are shown as tap-to-select names.
* Sheets printed before this update have no ID grid: the scanner still reads the answers, shows a warning, and the teacher uses **Edit Student ID**. **Print the sheets again.**
* The geometry is in `omr/layout.py` (`ID_*`).

## 6. Tests
`python tests/run_tests.py` (runs on a temporary COPY of the database). See `TEST_REPORT.md`.
Test photos are **synthetic** (rendered sheets with shaded bubbles, simulated phone conditions).

## 7. Known limitations (read before real use)
* **Student ID bubbles.** Accuracy depends on the student shading ONE bubble per row, fully and darkly. Unclear rows are flagged, never guessed. A student who shades a wrong-but-valid ID of another classmate cannot be detected by the computer (same as any OMR sheet); the student's name is shown in the review.
* The exam identity of a sheet is not machine-readable (no QR/barcode by requirement). The scanner checks page number and item layout, rejects other layouts, and shows the printed header for the teacher to confirm; two different exams with identical layouts cannot be told apart by the computer.
* Pencil/pen marks very light, erasures, folds, shadows and heavy blur reduce accuracy; unclear marks are flagged for review, not auto-counted.
* The grading defaults (percentage, passing 75, optional transmutation/weights) are **placeholders**: an Admin must enter HFCFI's official method in **System Settings** before real grades are published.
* No login lockout/rate limiting, no email password reset (admins reset passwords). SQLite suits a small school; use HTTPS and regular backups.
* Not tested on real phones, Safari/Edge/Android Chrome, real printers, or with real student handwriting (see TEST_REPORT.md).


## Student access policy

Only Admin and Teacher accounts can sign in. Students do not have login accounts and cannot view results in the system. Teachers manage student records and examination results internally.

## Official answer-sheet branding

Generated answer sheets display the supplied Hardam Furigay Foundation Inc. logo and the full school name in the header. Student name, Student ID, course, year/section, subject, examination details, and OMR bubbles remain part of the printed sheet.
