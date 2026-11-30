"""Multiple Choice / True-or-False parts: layout, PDF, scanner and the exam routes.
Runs on a temporary database; needs pdftoppm (poppler). Usage:  python tests/test_parts.py"""
import os, sys, json, random, re, tempfile, shutil
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, 'tests'))
tmp = tempfile.mkdtemp(); os.makedirs(os.path.join(tmp, 'database'))
import models; models.DB_PATH = os.path.join(tmp, 'database', 'omr.db'); models.BACKUP_DIR = os.path.join(tmp, 'backups')
os.environ['OMR_SECRET_KEY'] = 'test'
import numpy as np, cv2
import synth
from omr import layout as L
from omr.scanner import process_page
from omr.generator import make_answer_sheet
FAIL = []
def check(name, ok, extra=''):
    print(('PASS ' if ok else 'FAIL ') + name + (' ' + str(extra) if extra and not ok else '')); 
    if not ok: FAIL.append(name)

def exam(secs, i=1):
    return {'id': i, 'title': 'T', 'exam_type': 'Quiz', 'item_count': sum(s['count'] for s in secs), 'sections': json.dumps(secs)}
INFO = {'course': 'BSIT', 'year_set': '1st / A', 'subject': 'Math', 'date': '2026-11-22'}
CFGS = [[{'type': 'MC', 'count': 50, 'choices': 4}], [{'type': 'MC', 'count': 30, 'choices': 4}, {'type': 'TF', 'count': 20}],
        [{'type': 'TF', 'count': 40}], [{'type': 'MC', 'count': 60, 'choices': 5}, {'type': 'TF', 'count': 40}],
        [{'type': 'MC', 'count': 10, 'choices': 2}, {'type': 'TF', 'count': 5}], [{'type': 'MC', 'count': 100, 'choices': 5}],
        [{'type': 'MC', 'count': 130, 'choices': 4}, {'type': 'TF', 'count': 45}], [{'type': 'MC', 'count': 1, 'choices': 3}, {'type': 'TF', 'count': 1}]]
for k, secs in enumerate(CFGS):
    e = exam(secs); labels = L.item_labels(e); pages = L.page_count(e['item_count']); rnd = random.Random(k); ok = True; bad = []
    for p in range(1, pages + 1):
        lay = L.page_layout(labels, p)
        mx = max(it['y'] for it in lay['items']); mn = min(it['y'] for it in lay['items'])
        if mn - lay['gap'] / 2 < L.Y_BOTTOM - 1: ok = False; bad.append(('overflow', p))
        img = synth.render(e, INFO, p); truth = {}
        for it in lay['items']:
            if rnd.random() < .1: continue
            truth[it['n']] = rnd.choice(it['labels'])
        synth.fill_bubbles(img, e, p, truth)
        kw = dict(angle=rnd.uniform(-4, 4), persp=.02, blur=1.0, noise=3, dark=.95, seed=k)
        r = process_page(synth.to_jpeg(synth.phone_photo(img, **kw)), labels, pages)
        if not r['ok']: ok = False; bad.append(('scan', p, r['error'])); continue
        wrong = [a['n'] for a in r['answers'] if a['ans'] != truth.get(a['n'], '')]
        if wrong or r['page'] != p: ok = False; bad.append(('wrong', p, wrong[:8]))
    check(f'sheet + scan: {L.describe(e)} ({pages} page)', ok, bad)
# a sheet of another structure must be rejected
e1 = exam(CFGS[1]); e2 = exam([{'type': 'MC', 'count': 50, 'choices': 4}]); img = synth.render(e1, INFO, 1)
r = process_page(synth.to_jpeg(synth.phone_photo(img, angle=1, persp=.02, blur=1, noise=3, dark=.95, seed=1)), L.item_labels(e2), 1)
check('other exam structure is rejected', not r['ok'])
# ---- routes
from app import app
import app as A
app.config['TESTING'] = True
c = app.test_client()
from werkzeug.security import generate_password_hash
conn = A.get_db(); cid = conn.execute('SELECT id FROM courses ORDER BY id LIMIT 1').fetchone()['id']
for nm, em, role in (('Teacher', 't@t.com', 'teacher'),):
    conn.execute("INSERT INTO users(full_name,email,password_hash,role,status,course_id,created_at) VALUES(?,?,?,?, 'approved',?, 'x')", (nm, em, generate_password_hash('pass12345'), role, cid))
tid = conn.execute("SELECT id FROM users WHERE email='t@t.com'").fetchone()['id']; sid = conn.execute("INSERT INTO students(student_code,full_name,course_id,year_level,class_set,created_at) VALUES('COL-24-0001','Student',?,'1st Year','Set A','x')", (cid,)).lastrowid
aid = conn.execute("INSERT INTO teacher_assignments(teacher_id,course_id,year_level,subject,class_set) VALUES(?,?,?,?,?)", (tid, cid, 'ALL', 'Math', 'ALL')).lastrowid
conn.commit(); conn.close()
with c.session_transaction() as s: s['user_id'] = tid; s['assignment_id'] = aid; s['_csrf'] = 'tok'
def post(path, data=None, **kw):
    d = {'_csrf': 'tok'}; d.update(data or {}); return c.post(path, data=d, **kw)
def db(): return A.get_db()
YEAR, SET = A.YEARS[0], A.SETS[0]
base = {'title': 'Quiz 1', 'exam_type': 'Quiz', 'year_level': YEAR, 'class_set': SET, 'use_mc': '1', 'mc_items': 30, 'mc_choices': 4, 'use_tf': '1', 'tf_items': 20}
def answers(secs, skip=()):
    out = {}; n = 1
    for s in secs:
        lab = L.sec_labels(s)
        for k in range(s['count']):
            if n not in skip: out[f'answer_{n}'] = lab[k % len(lab)]
            n += 1
    return out
S1 = [{'type': 'MC', 'count': 30, 'choices': 4}, {'type': 'TF', 'count': 20}]
check('create page loads', c.get('/exams/create').status_code == 200)
r = post('/exams/create', {**base, **answers(S1, skip=(40,))})
check('incomplete key is NOT saved (create)', r.status_code == 200 and db().execute('SELECT COUNT(*) FROM exams').fetchone()[0] == 0)
r = post('/exams/create', {**base, **answers(S1), 'answer_40': 'C'})
check('MC letter inside a True/False item is rejected', r.status_code == 200 and db().execute('SELECT COUNT(*) FROM exams').fetchone()[0] == 0)
r = post('/exams/create', {k: v for k, v in {**base, **answers(S1)}.items() if k not in ('use_mc', 'use_tf')})
check('no part chosen is rejected', r.status_code == 200 and db().execute('SELECT COUNT(*) FROM exams').fetchone()[0] == 0)
r = post('/exams/create', {**base, **answers(S1), 'mc_items': 290})
check('more than 300 items is rejected', db().execute('SELECT COUNT(*) FROM exams').fetchone()[0] == 0)
r = post('/exams/create', {**base, **answers(S1)})
e = db().execute('SELECT * FROM exams').fetchone(); eid = e['id'] if e else None
check('mixed exam created (30 MC + 20 TF)', r.status_code == 302 and e and e['item_count'] == 50 and len(L.get_sections(e)) == 2)
keys = [k['correct_answer'] for k in db().execute('SELECT * FROM answer_keys WHERE exam_id=? ORDER BY item_no', (eid,))]
check('key stores T/F for items 31-50', len(keys) == 50 and set(keys[30:]) <= {'T', 'F'} and set(keys[:30]) <= set('ABCD'))
check('exams list + key page + setup page load', all(c.get(p).status_code == 200 for p in ('/exams', f'/exams/{eid}/answer-key', f'/exams/{eid}/setup')) and 'True/False 20' in c.get('/exams').data.decode())
pdf = c.get(f'/exams/{eid}/sheet'); open('/tmp/parts.pdf', 'wb').write(pdf.data)
import subprocess; txt = subprocess.run(['pdftotext', '-layout', '/tmp/parts.pdf', '-'], capture_output=True, text=True).stdout
check('PDF sheet has Part I / Part II headings', pdf.status_code == 200 and 'PART I · MULTIPLE CHOICE' in txt and 'PART II · TRUE OR FALSE' in txt)
check('scanner page opens', c.get(f'/scan/{eid}').status_code == 200)
# incomplete key save on the edit page
r = post(f'/exams/{eid}/answer-key', {k: v for k, v in answers(S1, skip=(5,)).items()})
check('incomplete key is NOT saved (edit)', r.status_code == 302 and [k['correct_answer'] for k in db().execute('SELECT * FROM answer_keys WHERE exam_id=? ORDER BY item_no', (eid,))] == keys)
# edit setup: more MC items with 5 choices, fewer TF
r = post(f'/exams/{eid}/setup', {'subject': 'Quiz 1b', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': 40, 'mc_choices': 5, 'use_tf': '1', 'tf_items': 10})
e = db().execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone(); k2 = [k['correct_answer'] for k in db().execute('SELECT * FROM answer_keys WHERE exam_id=? ORDER BY item_no', (eid,))]
check('setup edit changes items and keeps matching answers', e['item_count'] == 50 and k2[:30] == keys[:30] and all(x is None for x in k2[30:40]) and k2[40:] == keys[30:40])
check('sheet and scanner locked while key is incomplete', c.get(f'/exams/{eid}/sheet').status_code == 400 and c.get(f'/scan/{eid}').status_code == 400 and 'Incomplete key' in c.get('/exams').data.decode())
S2 = [{'type': 'MC', 'count': 40, 'choices': 5}, {'type': 'TF', 'count': 10}]
r = post(f'/exams/{eid}/answer-key', answers(S2))
check('complete key saved, sheet unlocked', r.status_code == 302 and c.get(f'/exams/{eid}/sheet').status_code == 200 and c.get(f'/scan/{eid}').status_code == 200)
# saved results lock the structure; delete needs confirmation
cn = db(); cn.execute("INSERT INTO results(exam_id,student_id,score,total_items,percentage,answers_json,created_at) VALUES(?,?,?,?,?,?,?)", (eid, sid, 1, 50, 2.0, '[]', 'x')); cn.commit(); cn.close()
r = post(f'/exams/{eid}/setup', {'subject': 'Renamed', 'exam_type': 'Quiz', 'use_mc': '1', 'mc_items': 5, 'mc_choices': 2})
e = db().execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone()
check('with saved results: title editable, structure locked', e['item_count'] == 50)
post(f'/exams/{eid}/delete'); check('delete refused without confirmation when results exist', db().execute('SELECT COUNT(*) FROM exams WHERE id=?', (eid,)).fetchone()[0] == 1)
cn = db(); cn.execute("INSERT INTO grade_records(student_id,teacher_id,course_id,subject,activity_name,status,exam_id) VALUES(?,?,?,?,?,?,?)", (sid, tid, cid, 'Math', 'x', 'published', eid)); cn.commit(); cn.close()
post(f'/exams/{eid}/delete', {'confirm_results': '1'}); check('delete refused when grades are published', db().execute('SELECT COUNT(*) FROM exams WHERE id=?', (eid,)).fetchone()[0] == 1)
cn = db(); cn.execute("UPDATE grade_records SET status='draft' WHERE exam_id=?", (eid,)); cn.commit(); cn.close()
r = post(f'/exams/{eid}/delete', {'confirm_results': '1'})
d = db(); check('delete with confirmation removes exam, key, results and grades', r.status_code == 302 and all(d.execute(q, (eid,)).fetchone()[0] == 0 for q in (
    'SELECT COUNT(*) FROM exams WHERE id=?', 'SELECT COUNT(*) FROM answer_keys WHERE exam_id=?', 'SELECT COUNT(*) FROM results WHERE exam_id=?', 'SELECT COUNT(*) FROM grade_records WHERE exam_id=?')))
# an exam created before parts existed (sections NULL) behaves as 5-choice A-E
cn = db(); lid = cn.execute("INSERT INTO exams(exam_type,subject,item_count,teacher_id,course_id,created_at,year_level,class_set) VALUES('Quiz','Math',20,?,?,'x',?,?)", (tid, cid, YEAR, SET)).lastrowid
cn.executemany('INSERT INTO answer_keys(exam_id,item_no,correct_answer) VALUES(?,?,?)', [(lid, i + 1, 'ABCDE'[i % 5]) for i in range(20)]); cn.commit(); cn.close()
check('legacy exam (no parts) still opens, prints and scans', all(c.get(p).status_code == 200 for p in (f'/exams/{lid}/answer-key', f'/exams/{lid}/sheet', f'/scan/{lid}', f'/exams/{lid}/setup')) and L.item_labels(db().execute('SELECT * FROM exams WHERE id=?', (lid,)).fetchone()) == ['ABCDE'] * 20)
print('\n%d check(s) failed' % len(FAIL) if FAIL else '\nALL PASSED'); shutil.rmtree(tmp, ignore_errors=True); sys.exit(1 if FAIL else 0)
