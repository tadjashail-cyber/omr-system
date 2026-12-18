"""Server-side scope checks (course / year level / class set / subject / ownership)."""
import re
from datetime import date

YEARS = ['1st Year', '2nd Year', '3rd Year', '4th Year']
SETS = ['Set A', 'Set B', 'Set C', 'Set D', 'Set E']
ACTIVITY_TYPES = ['Quiz', 'Unit Test', 'Mock Exam', 'Exam']


def wild(allowed, value):
    return allowed == 'ALL' or (allowed or '').strip().lower() == (value or '').strip().lower()


def setting(conn, key, default=None):
    r = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return r['value'] if r else default


def admin_scopes(conn, u):
    return conn.execute('SELECT year_level,class_set FROM admin_scopes WHERE user_id=?', (u['id'],)).fetchall()


def teacher_assignments(conn, u):
    return conn.execute('SELECT * FROM teacher_assignments WHERE teacher_id=? ORDER BY year_level,subject,class_set', (u['id'],)).fetchall()


def admin_allows(conn, u, course_id, year, class_set):
    return u['course_id'] == course_id and any(wild(s['year_level'], year) and wild(s['class_set'], class_set) for s in admin_scopes(conn, u))


def assignment_allows(a, course_id, year, subject, class_set):
    return (a['course_id'] == course_id and wild(a['year_level'], year) and wild(a['class_set'], class_set)
            and ((a['subject'] or '').strip() in ('*', 'ALL') or subject is None or (a['subject'] or '').strip().lower() == (subject or '').strip().lower()))


def teacher_allows(conn, u, course_id, year, subject, class_set):
    return any(assignment_allows(a, course_id, year, subject, class_set) for a in teacher_assignments(conn, u))


def extra_rows(conn, student_id):
    """Irregular-student exceptions of one student (see table student_extra_subjects)."""
    return conn.execute('SELECT * FROM student_extra_subjects WHERE student_id=?', (student_id,)).fetchall()


def _sub_match(r, subject, code):
    if code and (r['subject_code'] or ''): return (r['subject_code'] or '').strip().upper() == code.strip().upper()
    if subject: return (r['subject'] or '').strip().lower() == subject.strip().lower()
    return False


def enrolled_in(conn, s, course_id, year, cset, subject=None, code=None):
    """True if student s takes THIS subject of THIS year level / class set.
    Home class  -> yes, unless the student was marked 'skip' for that subject.
    Other class -> only if the student was added ('add') to that subject (irregular student)."""
    if s['course_id'] != course_id: return False
    rows = extra_rows(conn, s['id'])
    home = (not year or s['year_level'] == year) and (not cset or cset == 'ALL' or s['class_set'] == cset)
    if home:
        return not any(r['mode'] == 'skip' and r['year_level'] == s['year_level'] and r['class_set'] == s['class_set'] and _sub_match(r, subject, code) for r in rows)
    return any(r['mode'] == 'add' and (not year or r['year_level'] == year) and (not cset or cset == 'ALL' or r['class_set'] == cset) and _sub_match(r, subject, code) for r in rows)


def in_active_class(conn, s, a):
    """Teacher's selected class (assignment a): regular members (minus 'skip' for that subject) + irregular students added to it."""
    subj = (a['subject'] or '').strip(); subj = None if subj in ('', '*', 'ALL') else subj
    rows = extra_rows(conn, s['id'])
    if assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']):
        return not (subj and any(r['mode'] == 'skip' and r['year_level'] == s['year_level'] and r['class_set'] == s['class_set'] and _sub_match(r, subj, None) for r in rows))
    return any(r['mode'] == 'add' and assignment_allows(a, s['course_id'], r['year_level'], r['subject'], r['class_set']) for r in rows)


def extra_students(conn, course_id, year, cset):
    """Students of OTHER classes who were added to a subject of this year level / class set."""
    return conn.execute("SELECT DISTINCT s.* FROM students s JOIN student_extra_subjects x ON x.student_id=s.id WHERE x.course_id=? AND x.year_level=? AND x.class_set=? AND x.mode='add' AND COALESCE(s.reg_status,'approved')<>'pending'",
                        (course_id, year, cset)).fetchall()


def is_sys(u):
    return bool(u) and u['role'] == 'system_admin'


def is_unplaced(s):
    """A student (usually a self-registered one) who has no year level / class set yet."""
    return not (s['year_level'] or '').strip() or not (s['class_set'] or '').strip()


def _col(s, k):
    try: return s[k]
    except (KeyError, IndexError, TypeError): return None


def is_pending(s):
    """A self-registered student whose year level / class set has not been approved by a teacher yet."""
    return (_col(s, 'reg_status') or 'approved') == 'pending'


def has_request(s):
    """A student waiting for a teacher's decision: a new registration, or a request to move to another year level / class set."""
    return is_pending(s) or bool(_col(s, 'req_year') and _col(s, 'req_set'))


def can_review_student(conn, u, s):
    """Who may approve or reject a pending student: teachers assigned to the year level + class set the student CHOSEN,
    the Course Admin whose scope covers it, and the System Admin."""
    if not has_request(s): return False
    if is_sys(u): return True
    y, c = _col(s, 'req_year'), _col(s, 'req_set')
    if u['role'] == 'admin': return admin_allows(conn, u, s['course_id'], y, c)
    if u['role'] != 'teacher': return False
    return any(assignment_allows(a, s['course_id'], y, None, c) for a in teacher_assignments(conn, u))


def can_see_student(conn, u, s):
    """s = a row of the students table. System Admin sees every course; Course Admin only their own course;
    a Teacher sees the students of their assignment plus students of their course still waiting to be placed in a class.
    A student who is still waiting for approval is NOT part of any class list yet (see can_review_student)."""
    if is_pending(s): return False
    if is_sys(u): return True
    extras = [x for x in extra_rows(conn, s['id']) if x['mode'] == 'add']
    if u['role'] == 'admin':
        return admin_allows(conn, u, s['course_id'], s['year_level'], s['class_set']) or any(admin_allows(conn, u, s['course_id'], x['year_level'], x['class_set']) for x in extras)
    asg = teacher_assignments(conn, u)
    if is_unplaced(s): return any(a['course_id'] == s['course_id'] for a in asg)
    return (any(assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']) for a in asg)
            or any(assignment_allows(a, s['course_id'], x['year_level'], x['subject'], x['class_set']) for a in asg for x in extras))


def can_see_exam(conn, u, e):
    if is_sys(u): return True
    if u['role'] == 'admin': return admin_allows(conn, u, e['course_id'], e['year_level'], e['class_set'])
    if u['role'] == 'teacher': return teacher_allows(conn, u, e['course_id'], e['year_level'], e['subject'], e['class_set']) or e['teacher_id'] == u['id']
    return False


def can_see_record(conn, u, r):
    if is_sys(u): return True
    if u['role'] == 'admin': return admin_allows(conn, u, r['course_id'], r['year_level'], r['class_set'])
    return r['teacher_id'] == u['id'] or teacher_allows(conn, u, r['course_id'], r['year_level'], r['subject'], r['class_set'])


# ---- school year (end-of-year cleanup) ---------------------------------------------------------
# students.school_year = the school year in which the student was last registered / approved / added.
# A student whose school_year is not the current one has NOT re-registered for the current school year.
SY_RE = re.compile(r'^(\d{4})-(\d{4})$')


def default_school_year(today=None):
    """Philippine school year: June onwards belongs to the next school year (Dec 2026 -> 2026-2027)."""
    d = today or date.today()
    y = d.year if d.month >= 6 else d.year - 1
    return f'{y}-{y + 1}'


def valid_school_year(sy):
    m = SY_RE.match((sy or '').strip())
    return bool(m) and int(m.group(2)) == int(m.group(1)) + 1 and 2000 <= int(m.group(1)) <= 2100


def next_school_year(sy):
    a = int(sy[:4]) if valid_school_year(sy) else int(default_school_year()[:4])
    return f'{a + 1}-{a + 2}'


def current_sy(conn):
    sy = setting(conn, 'school_year')
    return sy if valid_school_year(sy) else default_school_year()


def is_stale(s, sy):
    """True when the student has not registered again for school year `sy`."""
    return (_col(s, 'school_year') or '') != sy
