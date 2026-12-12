# Online version – update notes (PostgreSQL / Neon + Render)

This is the **online** build of the current local version. Everything new in the local version is in here, on top of
the online-only parts (Neon/PostgreSQL, Render, login CAPTCHA + Blocked Logins, SEO / robots / sitemap, `/healthz`).

## Latest fixes
- Year-end Cleanup "Delete" now saves a copy of the student data first (table `db_backups`, newest 5), like the local version. Restore with `python restore_backup.py`.
- Fixed: a student with a saved Grade Calculator draft could not be deleted.
- Fixed: deleting an empty course that still had subjects gave a server error.
- Fixed: the CAPTCHA answer could be read from the session cookie.
- Two sign-in requests at the same moment can no longer collide; Blocked Logins shows each email once.
- Removed one unused function.
- 5 wrong passwords now lock the email for 15 minutes instead of deactivating the account.

## Deploy (keeps all data)
1. **Back up first.** In the Neon dashboard make a branch (or backup) of your database. This is your safety net.
2. Replace the files of your repository with this folder (keep your own `.env` / Render settings; nothing secret is inside).
3. Push. Render rebuilds and starts the app. On start `migrate()` upgrades the existing Neon database in place (schema v7).
   It only ADDS columns, tables and indexes; nothing is deleted. It is safe to restart repeatedly.
4. Environment variables are unchanged: `DATABASE_URL`, `OMR_SECRET_KEY`, `OMR_HTTPS`, optional `DEVELOPER_NAME`,
   `CONTACT_EMAIL`, `GOOGLE_SITE_VERIFICATION`.

## What is new compared with the old online version
- Course Code and Subject Codes (Subjects page for the Course Admin); one teacher per subject code per class.
- Teacher sign-up / Admin "Add teacher": Year Levels + Subject(s) + Class Set(s). Teacher login shows only assigned classes.
- Examination Records (Quiz / Unit Test / Mock Exam / Exam boxes, PASSED/FAILED, item analysis, release to students).
- Grade Calculator (draft only), Promote to Next Year (with log), Year-end Cleanup.
- Grading Method with Weighted / Individual radio and one Passing percentage. Academic Records are created only by scanning.
- System Admin: System Settings page and "Add teacher" removed; no 300-item limit (hidden safety guard of 1000).
- Fixes for PostgreSQL in the new code (e.g. `SUM(boolean)`, `BEGIN IMMEDIATE`, double-quoted string literals).
- Cleanup: dead code and the old `app.py.orig` / `settings.html` removed.

## Notes
- Old exams and records without a Subject Code keep working (they simply show no code).
- Students who are already promoted/registered are not touched by the upgrade.
- `tests/test_flows_pg.py` WIPES every table of the database in `DATABASE_URL`. Run it only against an EMPTY TEST
  database with `OMR_TEST_WIPE=yes`. Never run it against your live Neon database.
