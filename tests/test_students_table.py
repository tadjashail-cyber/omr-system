"""Staff (users) and students are separate tables: signup/approval, add/edit/delete student, records, exports. Run: python tests/test_students_table.py (temporary database)."""
import os, sys, tempfile, io
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
import models; models.DB_PATH = os.path.join(tmp, 'omr.db'); models.BACKUP_DIR = os.path.join(tmp, 'b')
import app as A
A.app.config['TESTING'] = True; A.app.config['SCAN_FOLDER'] = os.path.join(tmp, 's'); os.makedirs(A.app.config['SCAN_FOLDER'])
def client():
    c = A.app.test_client(); c.get('/login'); return c
def tok(c):
    with c.session_transaction() as s: return s.setdefault('_csrf', 't')
def post(c, url, d=None, **kw):
    d = dict(d or {}); d['_csrf'] = tok(c); return c.post(url, data=d, **kw)
ok = lambda n, v: print(('PASS ' if v else 'FAIL ') + n)

# fresh DB: sign up admin, teacher applies, admin approves
c = client(); r = post(c, '/signup/admin', {'full_name': 'Ad Min', 'email': 'ad@x.com', 'password': 'Passw0rd!!', 'course_name': 'BSIT'}); ok('admin signup', r.status_code == 302)
cn = models.get_db(); cid = cn.execute('select id from courses where name="BSIT"').fetchone()[0]
t = client(); r = post(t, '/signup/teacher', {'full_name': 'Te Acher', 'email': 'te@x.com', 'password': 'Passw0rd!!', 'course_id': cid}); ok('teacher applies', r.status_code == 302)
r = post(c, '/login?role=admin', {'role': 'admin', 'identity': 'ad@x.com', 'password': 'Passw0rd!!', 'course_id': cid}); ok('admin login', r.status_code == 302)
ok('admin sees pending teacher on /requests', b'Te Acher' in c.get('/requests').data)
uid = cn.execute('select id from users where email="te@x.com"').fetchone()[0]
post(c, f'/requests/{uid}/approve'); ok('teacher approved', cn.execute('select status from users where id=?', (uid,)).fetchone()[0] == 'approved')
r = post(c, '/accounts/new/teacher', {'full_name': 'Second T', 'email': 'sec@x.com', 'password': 'Passw0rd!!'}); ok('admin adds teacher directly', cn.execute('select count(*) from users where email="sec@x.com" and role="teacher" and status="approved"').fetchone()[0] == 1)
ok('students table untouched by teacher creation', cn.execute('select count(*) from students').fetchone()[0] == 0)
ok('/teachers page renders', c.get('/teachers').status_code == 200)

# teacher logs in, picks class, adds students
r = post(t, '/login?role=teacher', {'role': 'teacher', 'identity': 'te@x.com', 'password': 'Passw0rd!!', 'course_id': cid}); ok('teacher login', r.status_code == 302)
post(t, '/select-assignment', {'year_level': '1st Year', 'class_set': 'Set A'})
post(t, '/accounts/new/student', {'full_name': 'Ann Cruz', 'student_id': 'col-24-0179'})
row = cn.execute('select * from students').fetchall(); ok('student stored in STUDENTS table (code upper-cased, class from assignment)', len(row) == 1 and row[0]['student_code'] == 'COL-24-0179' and row[0]['year_level'] == '1st Year' and row[0]['class_set'] == 'Set A' and row[0]['created_by'] == uid)
ok('no student row leaked into USERS', cn.execute('select count(*) from users where full_name="Ann Cruz"').fetchone()[0] == 0)
post(t, '/accounts/new/student', {'full_name': 'Dup', 'student_id': 'COL-24-0179'}); ok('duplicate student code rejected', cn.execute('select count(*) from students').fetchone()[0] == 1)
post(t, '/accounts/new/student', {'full_name': 'Bad', 'student_id': 'XYZ'}); ok('bad code format rejected', cn.execute('select count(*) from students').fetchone()[0] == 1)
r = t.get('/students'); ok('/students page lists the student', r.status_code == 200 and b'COL-24-0179' in r.data and b'Ann Cruz' in r.data)
sid = row[0]['id']
post(t, f'/students/{sid}/edit', {'full_name': 'Ann C. Cruz', 'student_id': 'COL-24-0179', 'year_level': '1st Year', 'class_set': 'Set A'}); ok('student edit', cn.execute('select full_name from students where id=?', (sid,)).fetchone()[0] == 'Ann C. Cruz')
r = t.get('/records/new'); ok('record form lists student', r.status_code == 200 and b'COL-24-0179' in r.data)
r = post(t, '/records/new', {'student_id': sid, 'subject': 'Math', 'activity_name': 'Q1', 'activity_type': 'Quiz', 'earned': '8', 'total': '10', 'action': 'draft'}, follow_redirects=True)
g = cn.execute('select * from grade_records').fetchall(); ok('grade record saved for student', len(g) == 1 and g[0]['student_id'] == sid and g[0]['class_set'] == 'Set A')
for url in ('/results', '/summary', '/dashboard'): ok(f'{url} renders', t.get(url).status_code == 200)
for kind in ('students', 'exams', 'grades', 'records'):
    r = t.get(f'/results/export?what={kind}'); ok(f'teacher export {kind}', r.status_code == 200 and r.data[:2] == b'PK')
r = c.get('/results/export?what=teachers'); ok('admin export teachers', r.status_code == 200 and r.data[:2] == b'PK')
ok('admin dashboard shows students count', c.get('/dashboard').status_code == 200)
ok('admin /students renders', c.get('/students').status_code == 200 and b'Ann C. Cruz' in c.get('/students').data)
# a student id can never log in
r = post(client(), '/login?role=teacher', {'role': 'teacher', 'identity': 'COL-24-0179', 'password': 'x', 'course_id': cid}); ok('student code cannot log in', r.status_code == 200)
# delete student removes dependants
post(t, f'/students/{sid}/delete'); ok('delete student removes student + grade records', cn.execute('select count(*) from students').fetchone()[0] == 0 and cn.execute('select count(*) from grade_records').fetchone()[0] == 0)
print('fk_check:', cn.execute('pragma foreign_key_check').fetchall())
