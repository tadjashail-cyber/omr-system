"""Examination PERFORMANCE records (Quiz / Unit Test / Mock Exam / Exam). These are NOT official subject grades.
Category overall % = total correct / total items of that category (never an average of percentages)."""
import json
from datetime import date, datetime
from access import enrolled_in, extra_students

CATS = ('Quiz', 'Unit Test', 'Mock Exam', 'Exam')


def passing_for(conn, course_id, cat):
    """Passing % for examination results, set by the Course Admin (default for all categories, optional per category)."""
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'exam_passing:{course_id}',)).fetchone()
    try: d = json.loads(r['value']) if r else {}
    except ValueError: d = {}
    g = conn.execute("SELECT value FROM settings WHERE key='passing_grade'").fetchone()
    default = float(d.get('default', g['value'] if g else 75))
    return float(d.get(cat, default))


def passing_settings(conn, course_id):
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'exam_passing:{course_id}',)).fetchone()
    try: d = json.loads(r['value']) if r else {}
    except ValueError: d = {}
    return {'default': passing_for(conn, course_id, '__none__'), **{c: d[c] for c in CATS if c in d}}


def _pct(earned, total): return round(earned / total * 100, 2) if total else 0.0


def sync_missed(conn, course_id, year, cset, subject_code=None, subject=None):
    """Record ZERO for every required student who has no result for an exam that was already conducted.
    Idempotent: never duplicates, never touches an existing record, skips exams not conducted yet and students who joined later."""
    today = date.today().isoformat(); made = 0
    q = 'SELECT * FROM exams WHERE course_id=? AND year_level=? AND class_set=?'; a = [course_id, year, cset]
    exams = conn.execute(q, a).fetchall()
    studs = conn.execute("SELECT * FROM students WHERE course_id=? AND year_level=? AND class_set=? AND COALESCE(reg_status,'approved')<>'pending'", (course_id, year, cset)).fetchall()
    studs = list(studs) + [x for x in extra_students(conn, course_id, year, cset) if x['id'] not in {s['id'] for s in studs}]   # irregular students added to this class
    cur_sy = conn.execute("SELECT value FROM settings WHERE key='school_year'").fetchone()
    for e in exams:
        if cur_sy and e['school_year'] != cur_sy['value']: continue   # never add zeros for an older school year
        if subject and (e['subject'] or '').lower() != subject.lower(): continue
        d = (e['exam_date'] or e['created_at'] or '')[:10]
        has_res = conn.execute('SELECT 1 FROM results WHERE exam_id=? LIMIT 1', (e['id'],)).fetchone()
        if not (has_res or (d and d < today)): continue          # not conducted yet
        now = datetime.now().isoformat()
        for s in studs:
            if not enrolled_in(conn, s, course_id, year, cset, e['subject'], e['subject_code']): continue   # irregular: not taking this subject
            if conn.execute('SELECT 1 FROM grade_records WHERE exam_id=? AND student_id=?', (e['id'], s['id'])).fetchone(): continue
            if d and (s['created_at'] or '')[:10] > d: continue      # joined after the exam: not required
            kind = e['exam_type'] if e['exam_type'] in CATS else 'Quiz'
            conn.execute("INSERT OR IGNORE INTO grade_records(student_id,teacher_id,course_id,year_level,class_set,subject,subject_code,activity_name,activity_type,record_date,earned,total,computed_grade,remarks,status,exam_id,result_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,0,?,0,'Missed (zero)','draft',?,NULL,?,?)",
                         (s['id'], e['teacher_id'], course_id, year, cset, e['subject'], e['subject_code'], e['exam_name'] or e['subject'], kind, d or today, e['item_count'], e['id'], now, now))
            made += 1
    if made: conn.commit()
    return made


def boxes_for(conn, student_id, course_id, subject=None, released_only=False, sy=None):
    """{(subject, code): {category: {'rows': [...], 'earned', 'total', 'pct', 'status'}}} for one student."""
    sql = 'SELECT g.*, e.exam_name, e.item_count FROM grade_records g LEFT JOIN exams e ON e.id=g.exam_id WHERE g.student_id=?'; a = [student_id]
    if subject: sql += ' AND lower(g.subject)=lower(?)'; a.append(subject)
    if released_only: sql += " AND g.status='published'"
    if sy and sy != 'all': sql += ' AND g.school_year=?'; a.append(sy)
    sql += ' ORDER BY g.subject, COALESCE(g.record_date, g.created_at), g.id'
    out = {}
    for g in conn.execute(sql, a):
        box = out.setdefault((g['subject'], g['subject_code']), {c: {'rows': [], 'earned': 0.0, 'total': 0.0} for c in CATS})
        cat = g['activity_type'] if g['activity_type'] in CATS else 'Exam'
        b = box[cat]; e_, t_ = float(g['earned'] or 0), float(g['total'] or 0)
        b['rows'].append({'id': g['id'], 'exam_id': g['exam_id'], 'name': g['exam_name'] or g['activity_name'], 'earned': e_, 'total': t_, 'pct': _pct(e_, t_),
                          'missed': (g['remarks'] or '').startswith('Missed') and g['result_id'] is None, 'status': g['status']})
        b['earned'] += e_; b['total'] += t_
    for box in out.values():
        for c, b in box.items():
            b['pct'] = _pct(b['earned'], b['total']); b['passing'] = passing_for(conn, course_id, c)
            b['status'] = ('PASSED' if b['pct'] >= b['passing'] else 'FAILED') if b['rows'] else None
    return out


def item_analysis(conn, exam_id, student_id):
    """Per-item analysis of ONE examination (never mixed with another). A missed exam shows every item as no answer."""
    key = [r['correct_answer'] for r in conn.execute('SELECT correct_answer FROM answer_keys WHERE exam_id=? ORDER BY item_no', (exam_id,))]
    res = conn.execute('SELECT * FROM results WHERE exam_id=? AND student_id=?', (exam_id, student_id)).fetchone()
    try: ans = json.loads(res['answers_json']) if res and res['answers_json'] else []
    except ValueError: ans = []
    items = []
    for i, k in enumerate(key):
        a = ans[i] if i < len(ans) else ''
        items.append({'n': i + 1, 'chosen': a or '—', 'correct': k or '—', 'ok': bool(a) and a == k})
    return {'items': items, 'scanned': bool(res), 'right': sum(1 for x in items if x['ok'])}


def class_exams(conn, course_id, year, cset, subject=None, sy=None):
    """Exams of a class with how many of their records are released."""
    rows = []
    for e in conn.execute('SELECT * FROM exams WHERE course_id=? AND year_level=? AND class_set=? ORDER BY COALESCE(exam_date,created_at), id', (course_id, year, cset)):
        if subject and (e['subject'] or '').lower() != subject.lower(): continue
        if sy and sy != 'all' and e['school_year'] != sy: continue
        n = conn.execute('SELECT COUNT(*) n, SUM(CASE WHEN status=\'published\' THEN 1 ELSE 0 END) p FROM grade_records WHERE exam_id=?', (e['id'],)).fetchone()
        rows.append(dict(e, n=n['n'], released=n['p'] or 0, cat=e['exam_type'] if e['exam_type'] in CATS else 'Quiz'))
    return rows


def final_grade(cat_pct, weights, extras):
    """Grade Calculator. weights = Course Admin weights {cat: %} (sum 100). extras = [(earned, total, weight%)] the teacher added.
    Result = weighted OMR categories scaled to (100 - extra weights) + extras. Returns (grade, notes)."""
    ew = sum(w for _e, _t, w in extras); notes = []
    base = 0.0
    for c, w in weights.items():
        if cat_pct.get(c) is None: notes.append(f'No {c} records: counted as 0.')
        base += (cat_pct.get(c) or 0.0) * w / 100.0
    g = base * (100 - ew) / 100.0 + sum(_pct(e, t) * w / 100.0 for e, t, w in extras)
    return round(g, 2), notes
