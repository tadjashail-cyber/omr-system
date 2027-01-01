"""Database layer: PostgreSQL (Neon) through psycopg2.

The rest of the app (app.py, scan_api.py, access.py, omr/*) was written for sqlite3, so this module keeps
the same small API they already use:

    conn = get_db()
    conn.execute('... WHERE id=?', (1,)).fetchone()['name']      # '?' placeholders, row['col'] or row[0]
    cur = conn.execute('INSERT INTO exams(...) VALUES(...)', ...)  # cur.lastrowid works
    conn.executemany(...), conn.commit(), conn.rollback(), conn.close()

Set the DATABASE_URL environment variable to your Neon connection string
(postgresql://user:password@host/dbname?sslmode=require).

migrate() runs on every start and is safe to repeat:
  * empty Neon database      -> the final (v7) structure is created directly, no default course.
  * Neon database from the older published version (v4 or v5) -> upgraded in place. v7 only ADDS
    columns / tables / indexes; nothing is deleted (the unused placeholder course
    "General / Default Course" is still removed when nothing points at it).
"""
import json
import os
import re
import time
from datetime import datetime

import psycopg2
import psycopg2.extras
from psycopg2 import IntegrityError, Error   # app.py catches these (they replace sqlite3.IntegrityError / sqlite3.Error)

DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
SCHEMA_VERSION = 7
DEFAULT_COURSE = 'General / Default Course'

# Tables whose primary key is a serial column called "id" (INSERT ... RETURNING id fills cursor.lastrowid).
_ID_TABLES = {'courses', 'users', 'students', 'exams', 'answer_keys', 'results', 'grade_records',
              'admin_scopes', 'teacher_assignments', 'scan_audit', 'subjects', 'teacher_requests',
              'calc_grades', 'promotion_log', 'student_extra_subjects'}
_INSERT_RE = re.compile(r'^\s*INSERT\s+(OR\s+IGNORE\s+)?INTO\s+([A-Za-z_]\w*)', re.I)


_IS_NOT_RE = re.compile(r'\bIS\s+NOT\s+\?', re.I)
_IS_RE = re.compile(r'\bIS\s+\?', re.I)
_NAMED_RE = re.compile(r'(?<![:\w]):([A-Za-z_]\w*)')


def _translate(sql, has_params=True, want_id=True, named=False):
    """sqlite-style SQL -> PostgreSQL. Returns (sql, returns_id)."""
    sql = sql.strip().rstrip(';')
    m = _INSERT_RE.match(sql)
    returning = False
    if m:
        if m.group(1):                                   # INSERT OR IGNORE -> ON CONFLICT DO NOTHING
            sql = _INSERT_RE.sub(lambda mm: 'INSERT INTO ' + mm.group(2), sql, count=1) + ' ON CONFLICT DO NOTHING'
        if want_id and m.group(2).lower() in _ID_TABLES and ' returning ' not in sql.lower():
            sql += ' RETURNING id'
            returning = True
    if has_params:
        sql = sql.replace('%', '%%')                     # literal % must be doubled when parameters are used
    sql = _IS_NOT_RE.sub('IS DISTINCT FROM ?', sql)      # sqlite "x IS ?" compares NULL-safely; PostgreSQL spells it differently
    sql = _IS_RE.sub('IS NOT DISTINCT FROM ?', sql)
    if named:
        sql = _NAMED_RE.sub(r'%(\1)s', sql)              # :name -> %(name)s   (dict parameters)
    return sql.replace('?', '%s'), returning


def _adapt(v):
    """bool -> int (our flag columns are INTEGER) and numpy scalars -> plain Python numbers."""
    if isinstance(v, bool):
        return int(v)
    if type(v).__module__ == 'numpy' and hasattr(v, 'item'):
        return v.item()
    return v


class Cursor:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def fetchmany(self, n=None):
        return self._cur.fetchmany(n) if n else self._cur.fetchmany()

    def __iter__(self):
        return iter(self._cur.fetchall())


class Connection:
    def __init__(self, raw):
        self.raw = raw

    def _cursor(self):
        return self.raw.cursor(cursor_factory=psycopg2.extras.DictCursor)   # rows work as row['col'] AND row[0]

    def execute(self, sql, params=None):
        named = isinstance(params, dict)
        params = None if params is None else ({k: _adapt(v) for k, v in params.items()} if named else tuple(_adapt(p) for p in params))
        q, returning = _translate(sql, params is not None, named=named)
        cur = self._cursor()
        try:
            cur.execute(q, params)
            last = None
            if returning:
                row = cur.fetchone()
                last = row[0] if row else None
        except psycopg2.Error:
            self.raw.rollback()    # PostgreSQL aborts the whole transaction on an error; start clean like sqlite did
            raise
        return Cursor(cur, last)

    def executemany(self, sql, seq):
        q, _ = _translate(sql, True, want_id=False)
        rows = [tuple(_adapt(p) for p in r) for r in seq]
        cur = self._cursor()
        try:
            psycopg2.extras.execute_batch(cur, q, rows, page_size=200)
        except psycopg2.Error:
            self.raw.rollback()
            raise
        return Cursor(cur)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        try:
            self.raw.close()
        except Exception:
            pass


def get_db():
    if not DATABASE_URL:
        raise RuntimeError('DATABASE_URL is not set. Put your Neon connection string in the DATABASE_URL environment variable.')
    for attempt in (1, 2, 3, 4):          # Neon may be waking up or briefly unreachable: try again before giving up
        try:
            return Connection(psycopg2.connect(DATABASE_URL, connect_timeout=15))
        except psycopg2.OperationalError as e:
            if attempt == 4: raise
            print(f'Database connection failed (attempt {attempt} of 4): {e}', flush=True)
            time.sleep(attempt * 2)


# ---------------------------------------------------------------------------
# Schema (final v5 structure).
#   users    = people who can log in (system_admin, admin, teacher)
#   students = academic records (optional Gmail for the student portal)
# ---------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS courses(
    id SERIAL PRIMARY KEY,
    name TEXT UNIQUE NOT NULL);

CREATE TABLE IF NOT EXISTS users(
    id SERIAL PRIMARY KEY,
    full_name TEXT NOT NULL,
    email TEXT,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('system_admin','admin','teacher')),
    status TEXT NOT NULL DEFAULT 'pending',
    course_id INTEGER REFERENCES courses(id),
    approved_by INTEGER REFERENCES users(id),
    created_at TEXT);

CREATE TABLE IF NOT EXISTS students(
    id SERIAL PRIMARY KEY,
    student_code TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    course_id INTEGER NOT NULL REFERENCES courses(id),
    year_level TEXT,
    class_set TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT,
    email TEXT,
    self_registered INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS exams(
    id SERIAL PRIMARY KEY,
    exam_name TEXT NOT NULL DEFAULT '',
    exam_type TEXT,
    subject TEXT NOT NULL,
    item_count INTEGER NOT NULL,
    teacher_id INTEGER NOT NULL REFERENCES users(id),
    course_id INTEGER NOT NULL REFERENCES courses(id),
    year_level TEXT,
    class_set TEXT,
    exam_date TEXT,
    sections TEXT,
    created_at TEXT);

CREATE TABLE IF NOT EXISTS answer_keys(
    id SERIAL PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    item_no INTEGER NOT NULL,
    correct_answer TEXT,
    UNIQUE(exam_id, item_no));

CREATE TABLE IF NOT EXISTS results(
    id SERIAL PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    score INTEGER,
    total_items INTEGER,
    percentage DOUBLE PRECISION,
    remarks TEXT,
    answers_json TEXT,
    checked_by INTEGER REFERENCES users(id),
    verified_student_code TEXT,
    id_corrected INTEGER DEFAULT 0,
    pages_json TEXT,
    created_at TEXT,
    UNIQUE(exam_id, student_id));

CREATE TABLE IF NOT EXISTS grade_records(
    id SERIAL PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id),
    teacher_id INTEGER NOT NULL REFERENCES users(id),
    course_id INTEGER NOT NULL,
    year_level TEXT,
    class_set TEXT,
    subject TEXT NOT NULL,
    activity_name TEXT NOT NULL,
    activity_type TEXT NOT NULL DEFAULT 'Quiz',
    record_date TEXT,
    earned DOUBLE PRECISION,
    total DOUBLE PRECISION,
    computed_grade DOUBLE PRECISION,
    remarks TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','published')),
    exam_id INTEGER,
    result_id INTEGER,
    created_at TEXT,
    updated_at TEXT,
    published_at TEXT);

CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS admin_scopes(
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    year_level TEXT NOT NULL,
    class_set TEXT NOT NULL,
    UNIQUE(user_id, year_level, class_set));

CREATE TABLE IF NOT EXISTS teacher_assignments(
    id SERIAL PRIMARY KEY,
    teacher_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL,
    year_level TEXT NOT NULL,
    subject TEXT NOT NULL,
    class_set TEXT NOT NULL,
    UNIQUE(teacher_id, course_id, year_level, subject, class_set));

CREATE TABLE IF NOT EXISTS scan_drafts(
    token TEXT PRIMARY KEY,
    teacher_id INTEGER NOT NULL,
    exam_id INTEGER NOT NULL,
    status TEXT DEFAULT 'open',
    detected_id TEXT,
    id_conf TEXT,
    verified_student_id INTEGER,
    verified_code TEXT,
    id_corrected INTEGER DEFAULT 0,
    id_confirmed INTEGER DEFAULT 0,
    pages_json TEXT DEFAULT '{}',
    created_at TEXT,
    updated_at TEXT);

CREATE TABLE IF NOT EXISTS scan_audit(
    id SERIAL PRIMARY KEY,
    token TEXT,
    teacher_id INTEGER,
    exam_id INTEGER,
    event TEXT,
    detail TEXT,
    created_at TEXT);
"""

# Run AFTER the columns below exist (an older v4 database gets them added first).
_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_users_role_course_status ON users(role, course_id, status);
CREATE INDEX IF NOT EXISTS idx_students_class ON students(course_id, year_level, class_set);
CREATE UNIQUE INDEX IF NOT EXISTS uq_students_email ON students(lower(email)) WHERE email IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_grade_exam_student ON grade_records(exam_id, student_id) WHERE exam_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_grade_student_status ON grade_records(student_id, status);
CREATE INDEX IF NOT EXISTS idx_results_exam ON results(exam_id);
CREATE INDEX IF NOT EXISTS idx_scan_drafts_exam ON scan_drafts(exam_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_scoped_email ON users(role, course_id, lower(email)) WHERE email IS NOT NULL;
"""

# Upgrade of a Neon database created by the older published version (v4). All steps are idempotent.
_UPGRADE_V5 = """
CREATE TABLE IF NOT EXISTS login_guard(email TEXT PRIMARY KEY, tries INTEGER NOT NULL DEFAULT 0, banned INTEGER NOT NULL DEFAULT 0, kind TEXT, until_ts DOUBLE PRECISION DEFAULT 0);
ALTER TABLE students ADD COLUMN IF NOT EXISTS email TEXT;
ALTER TABLE students ADD COLUMN IF NOT EXISTS self_registered INTEGER NOT NULL DEFAULT 0;
ALTER TABLE students ADD COLUMN IF NOT EXISTS reg_status TEXT NOT NULL DEFAULT 'approved';
ALTER TABLE students ADD COLUMN IF NOT EXISTS req_year TEXT;
ALTER TABLE students ADD COLUMN IF NOT EXISTS req_set TEXT;
ALTER TABLE students ADD COLUMN IF NOT EXISTS school_year TEXT;
ALTER TABLE exams ADD COLUMN IF NOT EXISTS exam_name TEXT NOT NULL DEFAULT '';
UPDATE exams SET exam_name=subject WHERE exam_name IS NULL OR btrim(exam_name)='';
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE users ADD CONSTRAINT users_role_check CHECK(role IN ('system_admin','admin','teacher'));
"""

# v7 (additive only): Course Code, Subject catalog with Subject Code, Subject Code on assignments / exams / records,
# teacher sign-up requests, saved grade calculator drafts and the promotion log. Safe to repeat.
_UPGRADE_V7 = """
ALTER TABLE courses ADD COLUMN IF NOT EXISTS code TEXT;
ALTER TABLE teacher_assignments ADD COLUMN IF NOT EXISTS subject_code TEXT;
ALTER TABLE exams ADD COLUMN IF NOT EXISTS subject_code TEXT;
ALTER TABLE grade_records ADD COLUMN IF NOT EXISTS subject_code TEXT;

CREATE TABLE IF NOT EXISTS subjects(
    id SERIAL PRIMARY KEY,
    course_id INTEGER NOT NULL REFERENCES courses(id),
    name TEXT NOT NULL,
    code TEXT NOT NULL,
    created_at TEXT);

CREATE TABLE IF NOT EXISTS teacher_requests(
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    year_level TEXT NOT NULL,
    subject_id INTEGER NOT NULL REFERENCES subjects(id),
    class_set TEXT NOT NULL,
    UNIQUE(user_id, year_level, subject_id, class_set));

CREATE TABLE IF NOT EXISTS calc_grades(
    id SERIAL PRIMARY KEY,
    teacher_id INTEGER NOT NULL,
    student_id INTEGER NOT NULL REFERENCES students(id),
    course_id INTEGER NOT NULL,
    year_level TEXT,
    class_set TEXT,
    subject TEXT,
    subject_code TEXT,
    cat_json TEXT,
    extras_json TEXT,
    computed_grade DOUBLE PRECISION,
    result TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT,
    updated_at TEXT);

CREATE TABLE IF NOT EXISTS promotion_log(
    id SERIAL PRIMARY KEY,
    student_id INTEGER NOT NULL,
    teacher_id INTEGER,
    from_year TEXT,
    from_set TEXT,
    to_year TEXT,
    to_set TEXT,
    created_at TEXT);

-- Irregular students: a student keeps ONE record (home year level / class set). This table lists the exceptions:
--   mode 'add'  = also takes this subject of ANOTHER year level / class set (shows in that subject's list)
--   mode 'skip' = does NOT take this subject of the home class (no roster, no zero for missed exams)
CREATE TABLE IF NOT EXISTS student_extra_subjects(
    id SERIAL PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL,
    year_level TEXT NOT NULL,
    class_set TEXT NOT NULL,
    subject_code TEXT,
    subject TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'add',
    created_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS uq_extra_subj ON student_extra_subjects(student_id, year_level, class_set, upper(subject), mode);
CREATE UNIQUE INDEX IF NOT EXISTS uq_subjects_course_code ON subjects(course_id, upper(code));
CREATE UNIQUE INDEX IF NOT EXISTS uq_courses_code ON courses(upper(code)) WHERE code IS NOT NULL AND code<>'';
-- copy of the student data taken before a year-end delete (see backup_db)
CREATE TABLE IF NOT EXISTS db_backups(
    id SERIAL PRIMARY KEY,
    label TEXT,
    created_at TEXT,
    data TEXT);

-- a class may have only ONE teacher per subject code (old rows without a code are left alone)
-- a subject belongs to ONE year level (empty for subjects added before this version; the Course Admin sets it)
ALTER TABLE subjects ADD COLUMN IF NOT EXISTS year_level TEXT;
ALTER TABLE subjects ADD COLUMN IF NOT EXISTS semester TEXT;

-- students move 1st Semester -> 2nd Semester -> next Year Level (existing students start at 1st Semester)
ALTER TABLE students ADD COLUMN IF NOT EXISTS semester TEXT NOT NULL DEFAULT '1st Semester';
ALTER TABLE promotion_log ADD COLUMN IF NOT EXISTS from_sem TEXT;
ALTER TABLE promotion_log ADD COLUMN IF NOT EXISTS to_sem TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS uq_assign_class_subject ON teacher_assignments(course_id, year_level, class_set, upper(subject_code))
    WHERE subject_code IS NOT NULL AND subject_code<>'';
"""

_DEFAULT_SETTINGS = {'grading_method': 'percentage', 'passing_grade': '75', 'transmute_base': '60'}


def _drop_unused_default_course(cur):
    """Delete the placeholder course only when nothing points at it."""
    cur.execute('SELECT id FROM courses WHERE lower(btrim(name))=lower(%s)', (DEFAULT_COURSE,))
    row = cur.fetchone()
    if not row:
        return
    cid = row[0]
    for t in ('users', 'students', 'exams', 'teacher_assignments', 'grade_records'):
        cur.execute('SELECT 1 FROM %s WHERE course_id=%%s LIMIT 1' % t, (cid,))
        if cur.fetchone():
            return
    cur.execute('DELETE FROM courses WHERE id=%s', (cid,))


# every exam and grade record remembers its school year (used by the school-year switch)
_RECORD_YEARS = """
ALTER TABLE exams ADD COLUMN IF NOT EXISTS school_year TEXT;
ALTER TABLE grade_records ADD COLUMN IF NOT EXISTS school_year TEXT;
UPDATE exams SET school_year=(SELECT value FROM settings WHERE key='school_year') WHERE school_year IS NULL;
UPDATE grade_records SET school_year=(SELECT value FROM settings WHERE key='school_year') WHERE school_year IS NULL;
CREATE OR REPLACE FUNCTION set_record_sy() RETURNS trigger AS $$
BEGIN
  IF NEW.school_year IS NULL AND TG_TABLE_NAME = 'grade_records' THEN
    IF NEW.exam_id IS NOT NULL THEN SELECT school_year INTO NEW.school_year FROM exams WHERE id = NEW.exam_id; END IF;
  END IF;
  IF NEW.school_year IS NULL THEN SELECT value INTO NEW.school_year FROM settings WHERE key = 'school_year'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS exams_sy ON exams;
CREATE TRIGGER exams_sy BEFORE INSERT ON exams FOR EACH ROW EXECUTE FUNCTION set_record_sy();
DROP TRIGGER IF EXISTS grade_records_sy ON grade_records;
CREATE TRIGGER grade_records_sy BEFORE INSERT ON grade_records FOR EACH ROW EXECUTE FUNCTION set_record_sy();
"""


def _seed_school_year(cur):
    """First start with the end-of-year cleanup: set the current school year and count every existing student
    as registered for it, so nobody is flagged until the System Admin starts the NEXT school year."""
    from access import default_school_year
    cur.execute("SELECT value FROM settings WHERE key='school_year'")
    if cur.fetchone(): return
    sy = default_school_year()
    cur.execute("INSERT INTO settings(key,value) VALUES('school_year',%s) ON CONFLICT DO NOTHING", (sy,))
    cur.execute('UPDATE students SET school_year=%s WHERE school_year IS NULL', (sy,))


def migrate():
    """Create every table/index that is missing (safe to run on every start), upgrade an older database, seed defaults."""
    conn = get_db()
    try:
        cur = conn.raw.cursor()
        cur.execute('SELECT pg_advisory_xact_lock(7355608)')          # one process at a time
        cur.execute(_SCHEMA)
        cur.execute(_UPGRADE_V5)
        cur.execute(_INDEXES)
        cur.execute(_UPGRADE_V7)
        for k, v in _DEFAULT_SETTINGS.items():
            cur.execute('INSERT INTO settings(key,value) VALUES(%s,%s) ON CONFLICT DO NOTHING', (k, v))
        _drop_unused_default_course(cur)
        _seed_school_year(cur)
        cur.execute(_RECORD_YEARS)
        cur.execute('INSERT INTO schema_migrations(version,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                    (4, datetime.now().isoformat()))
        for ver in (5, 7):
            cur.execute('INSERT INTO schema_migrations(version,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                        (ver, datetime.now().isoformat()))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


init_db = migrate   # app.py keeps calling init_db()


BACKUP_TABLES = ('students', 'exams', 'answer_keys', 'results', 'grade_records', 'calc_grades', 'student_extra_subjects')   # parents first: restore order
BACKUPS_KEPT = 5


def backup_db(label='pre-migration'):
    """Online counterpart of the local backup: save the student data as JSON inside the database
    (Render's disk is wiped on every restart). Only the newest BACKUPS_KEPT copies are kept."""
    conn = get_db()
    try:
        data = {t: [dict(r) for r in conn.execute('SELECT * FROM %s ORDER BY id' % t).fetchall()] for t in BACKUP_TABLES}
        conn.execute('INSERT INTO db_backups(label,created_at,data) VALUES(?,?,?)',
                     (label, datetime.now().isoformat(), json.dumps(data, default=str)))
        conn.execute('DELETE FROM db_backups WHERE id NOT IN (SELECT id FROM db_backups ORDER BY id DESC LIMIT %d)' % BACKUPS_KEPT)
        conn.commit()
    finally:
        conn.close()


def wipe_all():
    """Delete EVERY table of this app (used only by the tests). Not called by the app itself."""
    conn = get_db()
    try:
        cur = conn.raw.cursor()
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        names = [r[0] for r in cur.fetchall()]
        if names:
            cur.execute('DROP TABLE IF EXISTS %s CASCADE' % ', '.join('"%s"' % n for n in names))
        conn.commit()
    finally:
        conn.close()
