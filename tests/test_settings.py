"""System Settings page (Admin only): save, validation, access control. Temporary database. Usage: python tests/test_settings.py"""
import os, sys, json, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp(); os.makedirs(os.path.join(tmp, 'database'))
import models; models.DB_PATH = os.path.join(tmp, 'database', 'omr.db'); models.BACKUP_DIR = os.path.join(tmp, 'backups')
os.environ['OMR_SECRET_KEY'] = 'test'
from werkzeug.security import generate_password_hash
import app as A
from omr.grading import cfg
A.app.config['TESTING'] = True
FAIL = []
def check(name, ok, extra=''):
    print(('PASS ' if ok else 'FAIL ') + name + (' ' + str(extra) if extra and not ok else ''))
    if not ok: FAIL.append(name)
conn = A.get_db(); cid = conn.execute('SELECT id FROM courses ORDER BY id LIMIT 1').fetchone()['id']
for nm, em, role in (('Admin', 'a@a.com', 'admin'), ('Teacher', 't@t.com', 'teacher')):
    conn.execute("INSERT INTO users(full_name,email,password_hash,role,status,course_id,created_at) VALUES(?,?,?,?, 'approved',?, 'x')", (nm, em, generate_password_hash('pass12345'), role, cid))
aid = conn.execute("SELECT id FROM users WHERE email='a@a.com'").fetchone()['id']; tid = conn.execute("SELECT id FROM users WHERE email='t@t.com'").fetchone()['id']
asg = conn.execute("INSERT INTO teacher_assignments(teacher_id,course_id,year_level,subject,class_set) VALUES(?,?,?,?,?)", (tid, cid, 'ALL', 'Math', 'ALL')).lastrowid
conn.execute("INSERT INTO admin_scopes(user_id,year_level,class_set) VALUES(?,?,?)", (aid, 'ALL', 'ALL')); conn.commit(); conn.close()
def client(uid, assignment=None):
    c = A.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = uid; s['_csrf'] = 'tok'
        if assignment: s['assignment_id'] = assignment
    return c
adm, tch = client(aid), client(tid, asg)
GOOD = {'_csrf': 'tok', 'grading_method': 'transmuted', 'transmute_base': '60', 'passing_grade': '75', 'max_items': '150', 'w_Quiz': '30', 'w_Unit Examination': '70'}
r = adm.get('/settings'); check('admin opens System Settings', r.status_code == 200 and b'System settings' in r.data)
check('admin sidebar has System Settings link', b'/settings' in adm.get('/dashboard').data)
check('teacher cannot open settings', tch.get('/settings').status_code == 403)
check('teacher cannot save settings', tch.post('/settings', data=GOOD).status_code == 403)
check('teacher sidebar has no settings link', b'System Settings' not in tch.get('/dashboard').data)
r = adm.post('/settings', data=GOOD); check('valid settings saved (redirect)', r.status_code == 302)
conn = A.get_db(); c = cfg(conn)
check('method/base/passing stored', c['method'] == 'transmuted' and c['base'] == 60 and c['passing'] == 75, c)
check('weights stored (blank ignored)', c['weights'] == {'Quiz': 30.0, 'Unit Examination': 70.0}, c)
check('max_items stored', A.setting(conn, 'max_items') == '150'); conn.close()
check('page shows saved values', b'value="150"' in adm.get('/settings').data)
def bad(label, **kw):
    d = dict(GOOD); d.update(kw); r = adm.post('/settings', data=d); check(label, r.status_code == 200 and b'alert error' in r.data)
bad('unknown method rejected', grading_method='x'); bad('passing above 100 rejected', passing_grade='101'); bad('non-number rejected', passing_grade='abc')
bad('max items 0 rejected', max_items='0'); bad('max items above 300 rejected', max_items='301'); bad('negative weight rejected', **{'w_Quiz': '-5'})
bad('transmute base 100 rejected', transmute_base='100')
conn = A.get_db(); check('invalid posts did not change stored settings', A.setting(conn, 'max_items') == '150'); conn.close()
r = adm.post('/settings', data={k: v for k, v in GOOD.items() if k != '_csrf'}); check('missing CSRF rejected', r.status_code == 400)
d = dict(GOOD); d.update(grading_method='percentage', max_items='300'); d.pop('w_Quiz'); d.pop('w_Unit Examination')
adm.post('/settings', data=d); conn = A.get_db(); c = cfg(conn)
check('reset to percentage, no weights', c['method'] == 'percentage' and c['weights'] == {}, c); conn.close()
print('\nALL PASSED' if not FAIL else '\nFAILED: ' + ', '.join(FAIL)); sys.exit(1 if FAIL else 0)
