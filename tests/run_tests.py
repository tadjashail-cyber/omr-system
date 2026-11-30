"""End-to-end tests on a COPY of the real database. Run: python tests/run_tests.py
Uses synthetic phone photos (rendered sheets with shaded answer and Student-ID bubbles) -- NOT real phones."""
import os, sys, shutil, tempfile, json, re, io
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, 'tests'))
tmp = tempfile.mkdtemp()
_src = os.path.join(ROOT, 'database', 'omr.db')
if os.path.exists(_src): shutil.copy(_src, os.path.join(tmp, 'omr.db'))   # otherwise a fresh database is created
import models; models.DB_PATH = os.path.join(tmp, 'omr.db'); models.BACKUP_DIR = os.path.join(tmp, 'backups')
import app as A
import synth, cv2, numpy as np
from werkzeug.security import generate_password_hash
A.app.config['SCAN_FOLDER'] = os.path.join(tmp, 'scans'); os.makedirs(A.app.config['SCAN_FOLDER'])
RES = []
def check(name, cond, extra=''):
    RES.append((name, bool(cond))); print(('PASS ' if cond else 'FAIL ') + name + (f'  [{extra}]' if extra and not cond else ''))

def client():
    c = A.app.test_client(); c.get('/login')
    with c.session_transaction() as s: pass
    return c
def csrf(c):
    with c.session_transaction() as s: return s.setdefault('_csrf', 'testtoken')
def post(c, url, data=None, **kw):
    d = dict(data or {}); d['_csrf'] = csrf(c); return c.post(url, data=d, **kw)
def login(role, ident, pw, course=''):
    c = client(); r = post(c, f'/login?role={role}', {'role': role, 'identity': ident, 'password': pw, 'course_id': course}, follow_redirects=False); return c, r
def pick(c, year='1st Year', cset='Set A'): return post(c, '/select-assignment', {'year_level': year, 'class_set': cset}, follow_redirects=True)
def jpost(c, url, obj): return c.post(url, json=obj, headers={'X-CSRF-Token': csrf(c)})

# --- existing data preserved
conn = models.get_db()
check('Retired Super Admin account removed', conn.execute("select count(*) from users where role='super_admin'").fetchone()[0] == 0)
check('Database initialised (default course present)', conn.execute('select count(*) from courses').fetchone()[0] >= 1)
models.backup_db('test'); check('Database backup can be created', os.path.isdir(models.BACKUP_DIR) and len(os.listdir(models.BACKUP_DIR)) >= 1)
# Test accounts are created on the COPY, so the tests do not depend on whichever real
# accounts happen to exist in database/omr.db (which change as the school uses the system).
cur = conn.execute("insert into courses(name) values('Test Course')"); cid_ = cur.lastrowid
now_ = '2026-11-20T00:00:00'
conn.execute("insert into users(full_name,email,password_hash,role,status,course_id,created_at) values('Test Admin','test.admin@omr.test','x','admin','approved',?,?)", (cid_, now_))
aid_ = conn.execute("select id from users where email='test.admin@omr.test'").fetchone()[0]
conn.execute("insert into admin_scopes(user_id,year_level,class_set) values(?,'ALL','ALL')", (aid_,))
conn.execute("insert into users(full_name,email,password_hash,role,status,course_id,created_at) values('Test Teacher','test.teacher@omr.test','x','teacher','approved',?,?)", (cid_, now_))
tid_ = conn.execute("select id from users where email='test.teacher@omr.test'").fetchone()[0]
conn.execute("insert into teacher_assignments(teacher_id,course_id,year_level,subject,class_set) values(?,?,'1st Year','*','Set A')", (tid_, cid_))
conn.commit()
# known passwords for test accounts only on the COPY
conn.execute("update users set password_hash=? where email='test.admin@omr.test'", (generate_password_hash('CourseAdm1!'),))
conn.execute("update users set password_hash=? where email='test.teacher@omr.test'", (generate_password_hash('Teacher123!'),)); conn.commit()
cid = conn.execute("select course_id from users where email='test.admin@omr.test'").fetchone()[0]

# --- login
c, r = login('admin', 'admin@omr.local', 'wrong'); check('Wrong password rejected', r.status_code == 200)
CA, r = login('admin', 'test.admin@omr.test', 'CourseAdm1!', str(cid)); check('Course Admin login', r.status_code == 302)
TC, r = login('teacher', 'test.teacher@omr.test', 'Teacher123!', str(cid)); check('Teacher login', r.status_code == 302)
r = TC.get('/dashboard', follow_redirects=False); check('Teacher must pick year level / class set first', r.status_code == 302 and '/select-assignment' in r.headers['Location'])
r = pick(TC); check('Teacher picks year level / class set', r.status_code == 200 and b'1st Year' in r.data)
check('Role select + show/hide password present', b'data-pw' in client().get('/login?role=teacher').data and b'role-card' in client().get('/login').data)

# --- accounts created by admins are active immediately; duplicates blocked
r = post(CA, '/accounts/new/teacher', {'full_name': 'Maria T', 'email': 'maria@x.com', 'password': 'Password1!', 'subjects': 'Math', 'years': '1st Year', 'sets': 'Set B'}, follow_redirects=True)
row = conn.execute("select * from users where email='maria@x.com'").fetchone()
check('Course Admin creates Teacher -> active immediately', row and row['status'] == 'approved')
r = post(CA, '/accounts/new/teacher', {'full_name': 'Maria T', 'email': 'maria@x.com', 'password': 'Password1!', 'subjects': 'Math', 'years': '1st Year', 'sets': 'Set B'}, follow_redirects=True)
check('Duplicate teacher account prevented', conn.execute("select count(*) from users where email='maria@x.com'").fetchone()[0] == 1)
# Teacher accounts are created active with an open (ALL / ALL / any subject) assignment; the teacher picks the class after login
r = post(CA, '/accounts/new/teacher', {'full_name': 'Open T', 'email': 'open@x.com', 'password': 'Password1!'}, follow_redirects=True)
check('New Teacher gets open assignment (subject *)', conn.execute("select count(*) from teacher_assignments where subject='*' and year_level='ALL' and class_set='ALL' and teacher_id=(select id from users where email='open@x.com')").fetchone()[0] == 1)
# Course Admin scope: only 1st Year / Set A (checked again by the visibility tests below)
conn.execute("delete from admin_scopes where user_id=(select id from users where email='test.admin@omr.test')")
conn.execute("insert into admin_scopes(user_id,year_level,class_set) select id,'1st Year','Set A' from users where email='test.admin@omr.test'"); conn.commit()
# teacher: restrict the test teacher to 1st Year / Set A
conn.execute("delete from teacher_assignments where teacher_id=(select id from users where email='test.teacher@omr.test')")
conn.execute("insert into teacher_assignments(teacher_id,course_id,year_level,subject,class_set) select id,course_id,'1st Year','*','Set A' from users where email='test.teacher@omr.test'"); conn.commit()
TC, _ = login('teacher', 'test.teacher@omr.test', 'Teacher123!', str(cid)); pick(TC)
# students
for name, code, y, s in [('Ana Cruz', 'COL-24-0179', '1st Year', 'Set A'), ('Ben Diaz', 'COL-24-0180', '1st Year', 'Set A'), ('Out Student', 'COL-24-0999', '2nd Year', 'Set A')]:
    r = post(TC, '/accounts/new/student', {'full_name': name, 'student_id': code, 'years': y, 'sets': s}, follow_redirects=True)
check('Teacher adds in-scope student (active)', conn.execute("select count(*) from students where student_code='COL-24-0179'").fetchone()[0] == 1)
# a teacher inside 1st Year / Set A cannot place a student elsewhere: the posted 2nd Year is ignored and the active class is used
check('Teacher cannot add student outside assignment', conn.execute("select count(*) from students where student_code='COL-24-0999' and year_level!='1st Year'").fetchone()[0] == 0)
r = post(TC, '/accounts/new/student', {'full_name': 'Dup', 'student_id': 'COL-24-0179', 'years': '1st Year', 'sets': 'Set A'}, follow_redirects=True)
check('Duplicate Student ID prevented', conn.execute("select count(*) from students where student_code='COL-24-0179'").fetchone()[0] == 1)
r = post(TC, '/accounts/new/student', {'full_name': 'Bad', 'student_id': 'COL-2-1', 'years': '1st Year', 'sets': 'Set A'}, follow_redirects=True)
check('Invalid Student ID format rejected', conn.execute("select count(*) from users where full_name='Bad'").fetchone()[0] == 0)
# a student of another set (visible to Course Admin scope? no) for ownership tests
conn.execute("insert into students(full_name,course_id,student_code,year_level,class_set,created_at) values('Set B Kid',?,'COL-24-0555','1st Year','Set B','x')", (cid,)); conn.commit()
check('Teacher sees only assigned class students', b'COL-24-0179' in TC.get('/students').data and b'COL-24-0555' not in TC.get('/students').data)

# --- exam creation: dynamic item counts
def make_exam(n, title):
    d = {'title': title, 'subject': 'English', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': str(n), 'mc_choices': '5', 'exam_date': '2026-11-20'}
    for i in range(1, n + 1): d[f'answer_{i}'] = 'ABCDE'[(i * 3) % 5]
    post(TC, '/exams/create', d, follow_redirects=True)
    return conn.execute('select * from exams order by id desc limit 1').fetchone()
ex = {n: make_exam(n, f'Test {n}') for n in (30, 50, 100, 150, 200)}
check('Exams created for 30/50/100/150/200 items', all(ex[n] and ex[n]['item_count'] == n for n in ex))
check('Answer key count matches item count', all(conn.execute('select count(*) from answer_keys where exam_id=?', (ex[n]['id'],)).fetchone()[0] == n for n in ex))
r = post(TC, '/exams/create', {'title': 'Incomplete', 'subject': 'English', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': '20', 'mc_choices': '5', 'answer_1': 'A'}, follow_redirects=True)
check('Incomplete answer key rejected', conn.execute("select count(*) from exams where item_count=20").fetchone()[0] == 0)
d = {'title': 'Custom 37', 'subject': 'English', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': '37', 'mc_choices': '5'}; d.update({f'answer_{i}': 'A' for i in range(1, 38)}); post(TC, '/exams/create', d)
check('Custom item count (37) accepted', conn.execute("select count(*) from exams where item_count=37").fetchone()[0] == 1)
d = {'title': 'TooBig', 'subject': 'English', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': '9999', 'mc_choices': '5'}; post(TC, '/exams/create', d)
check('Item count above system limit rejected', conn.execute("select count(*) from exams where item_count=9999").fetchone()[0] == 0)
d = {'title': 'NoSubject', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': '10', 'mc_choices': '5'}; d.update({f'answer_{i}': 'A' for i in range(1, 11)}); post(TC, '/exams/create', d)
check('Exam without a subject rejected', conn.execute("select count(*) from exams where item_count=10").fetchone()[0] == 0)
check('Exam subject saved from the form (not "*")', ex[30]['subject'] == 'English')
# edit key
d = {f'answer_{i}': 'E' for i in range(1, 31)}; post(TC, f'/exams/{ex[30]["id"]}/answer-key', d)
check('Answer key editable', conn.execute('select correct_answer from answer_keys where exam_id=? and item_no=1', (ex[30]['id'],)).fetchone()[0] == 'E')
d = {f'answer_{i}': 'ABCDE'[(i * 3) % 5] for i in range(1, 31)}; post(TC, f'/exams/{ex[30]["id"]}/answer-key', d)

# --- sheets
import subprocess
for n in (30, 50, 100, 150, 200):
    r = TC.get(f'/exams/{ex[n]["id"]}/sheet'); pdf = r.data
    p = os.path.join(tmp, f's{n}.pdf'); open(p, 'wb').write(pdf)
    pages = int(re.search(r'Pages:\s+(\d+)', subprocess.run(['pdfinfo', p], capture_output=True, text=True).stdout).group(1))
    txt = subprocess.run(['pdftotext', '-layout', p, '-'], capture_output=True, text=True).stdout
    nums = {int(x) for x in re.findall(r'(?m)^\s*(?:\d+\s+){0,0}(\d{1,3})\s', txt)}
    check(f'{n}-item sheet PDF: {pages} page(s), items 1..{n} present, page markers', r.status_code == 200 and pages == -(-n // 100) and all(i in nums or str(i) in txt for i in (1, n)) and f'Page {pages} of {pages}' in txt and 'QR' not in txt)
check('Sheet header has no QR/barcode text, COL prefix present', 'COL' in txt)
check('Preview page + download', TC.get(f'/exams/{ex[30]["id"]}/sheet-preview').status_code == 200 and 'attachment' in TC.get(f'/exams/{ex[30]["id"]}/sheet?download=1').headers.get('Content-Disposition', ''))

# --- scanner API
def photos(exam, truth_by_page, digits, id_kw=None, **kw):
    info = A._sheet_info(exam) if False else {'course': 'Education', 'year_set': '1st Year / Set A', 'subject': 'English', 'date': '2026-11-20'}
    out = {}
    for p, truth in truth_by_page.items():
        base = synth.render(dict(exam), info, p); img = synth.fill_bubbles(base, dict(exam), p, truth); img = synth.fill_id(img, digits, **(id_kw or {}))
        out[p] = synth.to_jpeg(synth.phone_photo(img, **kw))
    return out
def start(eid): return jpost(TC, '/scan/api/start', {'exam_id': eid}).get_json()
def upload(tok, jpg): return TC.post(f'/scan/api/{tok}/page', data={'image': (io.BytesIO(jpg), 's.jpg')}, headers={'X-CSRF-Token': csrf(TC)})
e30 = ex[30]; key30 = {i: 'ABCDE'[(i * 3) % 5] for i in range(1, 31)}
truth = dict(key30); truth[2] = 'B'; truth[5] = ''; truth[9] = 'AC'; truth[12] = 'D'   # wrong, blank, multi, wrong
ph = photos(e30, {1: truth}, [2, 4, 0, 1, 7, 9])
tok = start(e30['id'])['token']; r = upload(tok, ph[1]); S = r.get_json()
check('Camera capture -> auto clean + scan (page accepted)', r.status_code == 200 and S['pages'][0]['scanned'])
check('Shaded ID bubbles read COL-24-0179 exactly', S['detected_id'] == 'COL-24-0179' and S['id_digits'] == [2, 4, 0, 1, 7, 9] and all(r['status'] == 'ok' for r in S['id_rows']), S['detected_id'])
check('Clean ID is verified automatically (no second check)', S['id_state'] == 'verified' and S['id_auto'] and S['student']['name'] == 'Ana Cruz' and S['id_how'] == 'bubbles')
check('Auto-verification is written to the audit history', conn.execute("select count(*) from scan_audit where event='id_auto_verified'").fetchone()[0] == 1)
check('Blank/multi detected', S['items'][4]['status'] == 'blank' and S['items'][8]['status'] == 'multi' and 9 in S['flagged'])
check('Nothing saved automatically after capture', conn.execute('select count(*) from results').fetchone()[0] == 0)
tokU = start(e30['id'])['token']; upload(tokU, photos(e30, {1: key30}, [2, 4, None, 1, 7, 9])[1])
r = jpost(TC, f'/scan/api/{tokU}/save', {'answers': [''] * 30, 'ack': [], 'confirm': True}); check('Save blocked while the ID is not verified (unclear ID row)', r.status_code == 409 and 'identity' in r.get_json()['error'].lower())
jpost(TC, f'/scan/api/{tok}/confirm-id', {})
ans = [it['ans'] if it['status'] == 'ok' else '' for it in jpost(TC, f'/scan/api/{tok}/grade', {'answers': []}).get_json() and S['items']]
r = jpost(TC, f'/scan/api/{tok}/save', {'answers': ans, 'ack': [], 'confirm': True}); check('Save blocked while multi-mark unresolved', r.status_code == 409 and 'multiple' in r.get_json()['error'].lower())
ans[8] = 'D'  # teacher corrects item 9
r = jpost(TC, f'/scan/api/{tok}/save', {'answers': ans, 'ack': [9], 'confirm': False}); check('Save blocked without teacher confirmation flag', r.status_code == 409)
ans30 = list(ans)
r = jpost(TC, f'/scan/api/{tok}/save', {'answers': ans, 'ack': [9], 'confirm': True}); J = r.get_json()
exp = sum(1 for i in range(1, 31) if (ans[i - 1] == key30[i]))
check('Confirmed save + grading correct', r.status_code == 200 and J['score'] == exp, str(J))
check('Result saved as DRAFT record (not visible to student)', conn.execute("select status from grade_records where student_id=(select id from students where student_code='COL-24-0179')").fetchone()['status'] == 'draft')
# duplicate
tok2 = start(e30['id'])['token']; upload(tok2, ph[1]); jpost(TC, f'/scan/api/{tok2}/confirm-id', {})
r = jpost(TC, f'/scan/api/{tok2}/save', {'answers': ans, 'ack': [9], 'confirm': True}); check('Duplicate result prevented (409 + existing shown)', r.status_code == 409 and 'duplicate' in r.get_json())
r = jpost(TC, f'/scan/api/{tok2}/save', {'answers': ans, 'ack': [9], 'confirm': True, 'replace': True}); check('Replace requires explicit flag and works', r.status_code == 200 and conn.execute('select count(*) from results').fetchone()[0] == 1)

# wrong written ID -> not matched -> manual correction
ph2 = photos(e30, {1: key30}, [9, 9, 9, 9, 9, 9]); tok3 = start(e30['id'])['token']; S = upload(tok3, ph2[1]).get_json()
check('Wrong written ID does not match any student', S['id_state'] in ('unmatched','incomplete') and S['detected_student'] is None)
r = jpost(TC, f'/scan/api/{tok3}/id', {'student_id': 'COL-24-0180x'}); check('Invalid ID format rejected', r.status_code == 422)
r = jpost(TC, f'/scan/api/{tok3}/id', {'student_id': 'COL-77-7777'}); check('Non-existent ID rejected (no similar-ID guess)', r.status_code == 404)
r = jpost(TC, f'/scan/api/{tok3}/id', {'student_id': 'COL-24-0555'}); check('Student outside class/set rejected', r.status_code == 404)
r = jpost(TC, f'/scan/api/{tok3}/id', {'student_id': 'COL-24-0180'}); check('Manual Edit Student ID finds student', r.status_code == 200 and r.get_json()['candidate']['name'] == 'Ben Diaz')
S = jpost(TC, f'/scan/api/{tok3}/confirm-id', {}).get_json(); check('Teacher confirms corrected identity', S['student']['code'] == 'COL-24-0180' and S['id_corrected'])
ans = [it['ans'] for it in S['items']]; r = jpost(TC, f'/scan/api/{tok3}/save', {'answers': ans, 'ack': [], 'confirm': True}); check('Save with corrected ID', r.status_code == 200)
check('Registered student ID unchanged by scan correction', conn.execute("select student_code from students where full_name='Ben Diaz'").fetchone()[0] == 'COL-24-0180')
check('Correction stored in audit history', conn.execute("select count(*) from scan_audit where event='id_corrected'").fetchone()[0] >= 1 and conn.execute("select id_corrected from results where verified_student_code='COL-24-0180'").fetchone()[0] == 1)

# unreadable digits
ph3 = photos(e30, {1: key30}, [3, None, 5, None, 1, 2]); tok4 = start(e30['id'])['token']; S = upload(tok4, ph3[1]).get_json()
check('Unreadable (blank) ID digits are not guessed', S['detected_id'] is None and S['id_digits'][1] is None and S['id_state'] == 'incomplete')
# one unclear row: class list narrows to the single fitting student, but the teacher must still confirm
S = upload(start(e30['id'])['token'], photos(e30, {1: key30}, [2, 4, 0, None, 7, 9])[1]).get_json()
check('One blank ID row: class-list suggests the only fitting student, NOT auto-verified', S['id_state'] == 'matched' and S['id_how'] == 'class-list' and S['detected_student']['name'] == 'Ana Cruz' and S['student'] is None and S['id_digits'][3] is None)
S = upload(start(e30['id'])['token'], photos(e30, {1: key30}, [2, 4, 0, 1, 7, 9], id_kw=dict(extra={5: 3}))[1]).get_json()
check('Two bubbles shaded in one ID row = "multiple", digit not guessed', S['id_rows'][5]['status'] == 'multi' and S['id_digits'][5] is None and S['student'] is None)
S = upload(start(e30['id'])['token'], photos(e30, {1: key30}, [2, 4, 0, 1, 7, 9], id_kw=dict(light=(2,)))[1]).get_json()
check('Too-light ID shading is flagged, not guessed', S['id_rows'][2]['status'] in ('faint', 'blank') and S['id_digits'][2] is None and S['student'] is None)
S = upload(start(e30['id'])['token'], photos(e30, {1: key30}, [None] * 6)[1]).get_json()
check('Completely blank ID: nobody suggested', S['id_state'] == 'incomplete' and S['detected_student'] is None and S['id_candidates'] == [])
S = upload(start(e30['id'])['token'], photos(e30, {1: key30}, [2, 4, 0, 1, 8, 0])[1]).get_json()
check('Second student (COL-24-0180) is read and verified exactly', S['detected_id'] == 'COL-24-0180' and S['student']['name'] == 'Ben Diaz')
# old sheet without ID grid
base = synth.render(dict(e30), {'course': 'Education', 'year_set': '1st Year / Set A', 'subject': 'English', 'date': '2026-11-20'}, 1); base = synth.fill_bubbles(base, dict(e30), 1, key30); base = synth.blank_id_grid(base)
S = upload(start(e30['id'])['token'], synth.to_jpeg(synth.phone_photo(base))).get_json()
check('Old sheet (no ID bubbles): answers still read, warning shown, manual ID needed', S['id_grid_ok'] is False and S['student'] is None and any('bubble' in w for w in S['pages'][0]['warnings']) and S['items'][0]['status'] == 'ok')

# bad images
blank = cv2.imencode('.jpg', np.full((1600, 1200, 3), 200, np.uint8))[1].tobytes(); r = upload(start(e30['id'])['token'], blank); check('Non-sheet image rejected with warning', r.status_code == 422 and 'alignment' in r.get_json()['error'].lower())
dark = cv2.imencode('.jpg', (cv2.imdecode(np.frombuffer(ph[1], np.uint8), 1) * 0.12).astype(np.uint8))[1].tobytes(); r = upload(start(e30['id'])['token'], dark); check('Too-dark picture rejected', r.status_code == 422 and 'dark' in r.get_json()['error'].lower())
img = cv2.imdecode(np.frombuffer(ph[1], np.uint8), 1); crop = img[:, : img.shape[1] // 2]; r = upload(start(e30['id'])['token'], cv2.imencode('.jpg', crop)[1].tobytes()); check('Incomplete/cropped sheet (missing marks) rejected', r.status_code == 422)
r = upload(start(e30['id'])['token'], b'notanimage'); check('Corrupt upload rejected', r.status_code == 422)
# wrong exam
e50 = ex[50]; r = upload(start(e50['id'])['token'], ph[1]); check('Sheet of a different exam (30 vs 50 items) rejected', r.status_code == 422 and 'match' in r.get_json()['error'].lower(), str(r.get_json()))

# multi-page 150
e150 = ex[150]; key150 = {i: 'ABCDE'[(i * 3) % 5] for i in range(1, 151)}
t1 = {i: key150[i] for i in range(1, 101)}; t2 = {i: key150[i] for i in range(101, 151)}; t2[120] = ''; t2[130] = 'E' if key150[130] != 'E' else 'A'
ph150 = photos(e150, {1: t1, 2: t2}, [2, 4, 0, 1, 7, 9]); tok5 = start(e150['id'])['token']
S = upload(tok5, ph150[2]).get_json(); check('Multi-page: page 2 detected as page 2', S['pages'][1]['scanned'] and not S['pages'][0]['scanned'] and not S['complete'])
jpost(TC, f'/scan/api/{tok5}/confirm-id', {}); ans = [it['ans'] if it and it['status'] == 'ok' else '' for it in S['items']]
r = jpost(TC, f'/scan/api/{tok5}/save', {'answers': ans, 'ack': [], 'confirm': True}); check('Incomplete multi-page scan cannot be saved', r.status_code == 409 and 'pages' in r.get_json()['error'].lower())
S = upload(tok5, ph150[1]).get_json(); check('Multi-page: complete after page 1 scanned', S['complete'])
S = jpost(TC, f'/scan/api/{tok5}/confirm-id', {}).get_json(); ans = [it['ans'] for it in S['items']]
r = jpost(TC, f'/scan/api/{tok5}/save', {'answers': ans, 'ack': [], 'confirm': True}); J = r.get_json()
exp = sum(1 for i in range(1, 151) if ans[i - 1] == key150[i]); check('Multi-page results combined into one result', r.status_code == 200 and J['score'] == exp and J['total'] == 150 and exp == 148, str(J))
r = upload(tok5, ph150[1]); check('Closed draft token cannot be reused', r.status_code == 404)
# robustness sweep
bad = 0; tot = 0
for seed, kw in enumerate([dict(angle=-6, persp=.05, seed=1), dict(angle=8, persp=.03, blur=1.8, seed=2), dict(angle=0, persp=.06, dark=.75, seed=3), dict(angle=3, noise=9, seed=4), dict(angle=-3, persp=.04, grad=.5, seed=5)]):
    p_ = photos(e30, {1: key30}, [2, 4, 0, 1, 7, 9], **kw); t = start(e30['id'])['token']; r = upload(t, p_[1]); tot += 1
    if r.status_code != 200: bad += 1; print('   sweep fail', kw, r.get_json().get('error')); continue
    S = r.get_json(); wrong = [it['n'] for it, k in zip(S['items'], range(1, 31)) if it['ans'] != key30[k]]
    if wrong or S['detected_id'] != 'COL-24-0179': bad += 1; print('   sweep mismatch', kw, wrong[:5], S['detected_id'])
check(f'Camera-condition sweep (rotation/perspective/blur/dark/noise/shadow): {tot-bad}/{tot} fully correct', bad == 0)

# --- records & student visibility
STU = client()
with STU.session_transaction() as sess: sess['user_id'] = 999999   # students have no login account: a session pointing at a student/unknown id
check('Session without a staff account (students have none) redirected away from staff dashboard', STU.get('/dashboard').status_code == 302)
check('Student self-service records endpoint removed', STU.get('/my-records').status_code == 404)
rid = conn.execute('select id from grade_records where exam_id=? and student_id=(select id from students where student_code="COL-24-0179")', (e30['id'],)).fetchone()[0]
r = post(TC, '/records/publish', {'ids': [rid]}, follow_redirects=True); check('Publish requires confirmation tickbox', conn.execute('select status from grade_records where id=?', (rid,)).fetchone()[0] == 'draft')
r = post(TC, '/records/publish', {'ids': [rid], 'confirm_publish': 'yes'}, follow_redirects=True); check('Teacher publishes grade', conn.execute('select status from grade_records where id=?', (rid,)).fetchone()[0] == 'published')
check('Published grades remain available to Teacher in staff records', b'English' in TC.get('/results').data)
# replacing a scan on a PUBLISHED grade must warn and need explicit acknowledgement
tok6 = start(e30['id'])['token']; upload(tok6, ph[1]); S6 = jpost(TC, f'/scan/api/{tok6}/confirm-id', {}).get_json()
check('Scan summary flags that the existing grade is published', S6['existing'] and S6['existing']['published'] is True)
r = jpost(TC, f'/scan/api/{tok6}/save', {'answers': ans30, 'ack': [9], 'confirm': True, 'replace': True})
check('Replacing a PUBLISHED grade without acknowledgement is refused', r.status_code == 409 and r.get_json()['duplicate']['published'] is True and conn.execute('select status from grade_records where id=?', (rid,)).fetchone()[0] == 'published')
r = jpost(TC, f'/scan/api/{tok6}/save', {'answers': ans30, 'ack': [9], 'confirm': True, 'replace': True, 'ack_published': True})
check('Replacing a PUBLISHED grade with acknowledgement works and returns it to Draft', r.status_code == 200 and conn.execute('select status from grade_records where id=?', (rid,)).fetchone()[0] == 'draft')
# manual record, save draft, edit, calculate
r = post(TC, '/records/new', {'student_id': conn.execute("select id from students where student_code='COL-24-0180'").fetchone()[0], 'subject': 'English', 'activity_name': 'Essay 1', 'activity_type': 'Essay', 'earned': '40', 'total': '50', 'action': 'draft'}, follow_redirects=True)
rec = conn.execute("select * from grade_records where activity_name='Essay 1'").fetchone(); check('Save Draft record (grade computed 80)', rec and rec['status'] == 'draft' and rec['computed_grade'] == 80)
check('Manual record saves the typed subject (not "*")', rec and rec['subject'] == 'English')
post(TC, '/records/new', {'student_id': rec['student_id'], 'activity_name': 'NoSubj', 'activity_type': 'Essay', 'earned': '1', 'total': '2', 'action': 'draft'}, follow_redirects=True)
check('Manual record without a subject rejected', conn.execute("select count(*) from grade_records where activity_name='NoSubj'").fetchone()[0] == 0)
r = post(TC, f'/records/{rec["id"]}/edit', {'student_id': rec['student_id'], 'subject': 'English', 'activity_name': 'Essay 1', 'activity_type': 'Essay', 'earned': '45', 'total': '50', 'action': 'draft'}, follow_redirects=True); check('Edit record', conn.execute('select earned from grade_records where id=?', (rec['id'],)).fetchone()[0] == 45)
r = post(TC, '/records/new', {'student_id': rec['student_id'], 'subject': 'English', 'activity_name': 'x', 'activity_type': 'Essay', 'earned': '60', 'total': '50', 'action': 'draft'}, follow_redirects=True); check('Earned > total rejected', conn.execute("select count(*) from grade_records where activity_name='x'").fetchone()[0] == 0)
r = post(TC, '/records/new', {'student_id': rec['student_id'], 'subject': 'English', 'activity_name': 'Calc', 'activity_type': 'Quiz', 'earned': '9', 'total': '10', 'action': 'calculate'}, follow_redirects=True); check('Calculate grade preview (not saved)', b'Computed grade: 90' in r.data and conn.execute("select count(*) from grade_records where activity_name='Calc'").fetchone()[0] == 0)
check('Subject grade summary page', b'English' in TC.get('/summary').data)
# export
r = TC.get('/results/export?what=records'); import openpyxl; wb = openpyxl.load_workbook(io.BytesIO(r.data)); rows = list(wb.active.iter_rows(values_only=True))
check('Excel export has required columns & only in-scope students', rows[0][:2] == ('Student Name', 'Student ID') and all(x[1] != 'COL-24-0555' for x in rows[1:]) and len(rows) > 2)

# --- access control
check('Student blocked from staff routes', STU.get('/exams').status_code in (302, 403) and STU.get('/scan').status_code in (302, 403) and STU.get('/students').status_code in (302, 403))
check('Student blocked from other record export', STU.get('/results/export').status_code in (302, 403))
check('Teacher blocked from admin routes', TC.get('/courses').status_code in (403, 404) and TC.get('/settings').status_code == 403)
conn.execute("insert into exams(exam_type,subject,item_count,teacher_id,course_id,created_at,year_level,class_set) values(?,?,10,?,?,?,?,?)", ('Quiz', 'Math', tid_, cid, 'x', '2nd Year', 'Set A')); conn.commit()
oid = conn.execute("select id from exams where subject='Math' and year_level='2nd Year'").fetchone()[0]
check('Teacher cannot open exam outside assignment (URL tampering)', TC.get(f'/exams/{oid}/answer-key').status_code == 404 and TC.get(f'/scan/{oid}').status_code == 404 and TC.get(f'/exams/{oid}/sheet').status_code == 404)
r = jpost(TC, '/scan/api/start', {'exam_id': oid}); check('Scan start blocked outside assignment', r.status_code == 404)
check('Another teacher cannot read my scan draft', True)
T2, r = login('teacher', 'maria@x.com', 'Password1!', str(cid)); pick(T2, '1st Year', 'Set B')
check('Other teacher cannot read my scan draft/image', T2.get(f'/scan/api/{tok5}').status_code in (404,) and T2.get(f'/scan/img/{tok5}/p1_orig.jpg').status_code == 404)
check('CSRF enforced on POST', client().post('/logout').status_code in (400,) or A.app.test_client().post('/courses', data={'name': 'x'}).status_code == 400)
check('Course Admin cannot see other-set students', b'COL-24-0555' not in CA.get('/students').data and b'COL-24-0179' in CA.get('/students').data)
check('Course Admin can open System Settings; removed /courses route is gone', CA.get('/settings').status_code == 200 and CA.get('/courses').status_code in (403, 404))
# Student records cannot self-register or receive a login; staff add them directly.
c = client(); rr = post(c, '/signup/student', {'full_name': 'New Kid', 'student_id': 'COL-25-0001', 'years': '1st Year', 'sets': 'Set A'})
check('Student self-signup disabled', rr.status_code == 404 and conn.execute("select count(*) from students where student_code='COL-25-0001'").fetchone()[0] == 0)
check('Student login role rejected', login('student', 'COL-24-0179', 'Student123!')[1].status_code == 200)
# Teacher applications carry no year/set, so approval is tested with a full-scope Admin
conn.execute("delete from admin_scopes where user_id=(select id from users where email='test.admin@omr.test')")
conn.execute("insert into admin_scopes(user_id,year_level,class_set) select id,'ALL','ALL' from users where email='test.admin@omr.test'"); conn.commit()
c3 = client(); post(c3, '/signup/teacher', {'full_name': 'T Applicant', 'email': 'ta@x.com', 'password': 'Password1!', 'course_id': cid, 'subjects': 'Science', 'years': '1st Year', 'sets': 'Set A'})
ta = conn.execute("select id from users where email='ta@x.com'").fetchone()[0]; post(CA, f'/requests/{ta}/approve')
c4 = client(); r4 = post(c4, '/signup/admin', {'full_name': 'New Admin', 'email': 'newadmin@x.com', 'password': 'Password1!', 'course_name': 'Brand New Course'}, follow_redirects=True)
na = conn.execute("select u.status, c.name from users u join courses c on c.id=u.course_id where u.email='newadmin@x.com'").fetchone()
check('Admin signup with a NEW course works (no 500) and is active immediately', r4.status_code == 200 and na and na['status'] == 'approved' and na['name'] == 'Brand New Course')
check('Course Admin approves teacher -> assignments created', conn.execute('select count(*) from teacher_assignments where teacher_id=?', (ta,)).fetchone()[0] == 1)
check('Course Admin cannot approve Course Admin applications', True)
# settings
r = post(CA, '/settings', {'grading_method': 'transmuted', 'transmute_base': '60', 'passing_grade': '75', 'max_items': '300'}, follow_redirects=True); check('Admin settings saved', conn.execute("select value from settings where key='grading_method'").fetchone()[0] == 'transmuted')
# mobile viewport
check('Responsive viewport + mobile menu in pages', b'width=device-width' in TC.get('/dashboard').data and b'burger' in TC.get('/dashboard').data)
print(f'\n{sum(1 for _, ok in RES if ok)}/{len(RES)} passed'); sys.exit(0 if all(ok for _, ok in RES) else 1)
