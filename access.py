"""Server-side scope checks (course / year level / class set / subject / ownership)."""
import json

YEARS = ['1st Year', '2nd Year', '3rd Year', '4th Year']
SETS = ['Set A', 'Set B', 'Set C', 'Set D', 'Set E']
ACTIVITY_TYPES = ['OMR Examination', 'Quiz', 'Long Quiz', 'Unit Examination', 'Midterm Examination', 'Final Examination',
                  'Essay', 'Written Activity', 'Project', 'Other']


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


def can_see_student(conn, u, s):
    """s = a row of the students table."""
    if u['role'] == 'admin': return admin_allows(conn, u, s['course_id'], s['year_level'], s['class_set'])
    return any(assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']) for a in teacher_assignments(conn, u))


def can_see_exam(conn, u, e):
    if u['role'] == 'admin': return admin_allows(conn, u, e['course_id'], e['year_level'], e['class_set'])
    if u['role'] == 'teacher': return teacher_allows(conn, u, e['course_id'], e['year_level'], e['subject'], e['class_set']) or e['teacher_id'] == u['id']
    return False


def can_see_record(conn, u, r):
    if u['role'] == 'admin': return admin_allows(conn, u, r['course_id'], r['year_level'], r['class_set'])
    return r['teacher_id'] == u['id'] or teacher_allows(conn, u, r['course_id'], r['year_level'], r['subject'], r['class_set'])
