"""Database layer: PostgreSQL (Neon) through psycopg2.

The rest of the app (app.py, scan_api.py, access.py, omr/*) was written for sqlite3, so this module keeps
the same small API they already use:

    conn = get_db()
    conn.execute('... WHERE id=?', (1,)).fetchone()['name']      # '?' placeholders, row['col'] or row[0]
    cur = conn.execute('INSERT INTO exams(...) VALUES(...)', ...)  # cur.lastrowid works
    conn.executemany(...), conn.commit(), conn.rollback(), conn.close()

Set the DATABASE_URL environment variable to your Neon connection string
(postgresql://user:password@host/dbname?sslmode=require).
"""
import os
import re
from datetime import datetime

import psycopg2
import psycopg2.extras
from psycopg2 import IntegrityError, Error   # app.py catches these (they replace sqlite3.IntegrityError / sqlite3.Error)

DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
SCHEMA_VERSION = 4

# Tables whose primary key is a serial column called "id" (INSERT ... RETURNING id fills cursor.lastrowid).
_ID_TABLES = {'courses', 'users', 'students', 'exams', 'answer_keys', 'results', 'grade_records',
              'admin_scopes', 'teacher_assignments', 'scan_audit'}
_INSERT_RE = re.compile(r'^\s*INSERT\s+(OR\s+IGNORE\s+)?INTO\s+([A-Za-z_]\w*)', re.I)


def _translate(sql, has_params=True, want_id=True):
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
        params = None if params is None else tuple(_adapt(p) for p in params)
        q, returning = _translate(sql, params is not None)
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
    return Connection(psycopg2.connect(DATABASE_URL, connect_timeout=15))


# ---------------------------------------------------------------------------
# Schema (final v4 structure).
#   users    = people who can log in (admin, teacher)
#   students = academic records only (no login)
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
    role TEXT NOT NULL CHECK(role IN ('admin','teacher')),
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
    created_at TEXT);

CREATE TABLE IF NOT EXISTS exams(
    id SERIAL PRIMARY KEY,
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

CREATE INDEX IF NOT EXISTS idx_users_role_course_status ON users(role, course_id, status);
CREATE INDEX IF NOT EXISTS idx_students_class ON students(course_id, year_level, class_set);
CREATE UNIQUE INDEX IF NOT EXISTS uq_grade_exam_student ON grade_records(exam_id, student_id) WHERE exam_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_grade_student_status ON grade_records(student_id, status);
CREATE INDEX IF NOT EXISTS idx_results_exam ON results(exam_id);
CREATE INDEX IF NOT EXISTS idx_scan_drafts_exam ON scan_drafts(exam_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_scoped_email ON users(role, course_id, lower(email)) WHERE email IS NOT NULL;
"""

_DEFAULT_SETTINGS = {'grading_method': 'percentage', 'passing_grade': '75', 'transmute_base': '60',
                     'max_items': '300', 'type_weights': '{}'}


def migrate():
    """Create every table/index that is missing (safe to run on every start) and seed the defaults."""
    conn = get_db()
    try:
        cur = conn.raw.cursor()
        cur.execute('SELECT pg_advisory_xact_lock(7355608)')          # one process at a time
        cur.execute(_SCHEMA)
        for k, v in _DEFAULT_SETTINGS.items():
            cur.execute('INSERT INTO settings(key,value) VALUES(%s,%s) ON CONFLICT DO NOTHING', (k, v))
        cur.execute("INSERT INTO courses(name) SELECT 'General / Default Course' WHERE NOT EXISTS (SELECT 1 FROM courses)")
        cur.execute('INSERT INTO schema_migrations(version,applied_at) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                    (SCHEMA_VERSION, datetime.now().isoformat()))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


init_db = migrate   # app.py keeps calling init_db()
