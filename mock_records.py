"""Mock Exam (pre-board) records and calculator of the Course Admin.
Per subject: total correct / total items of all Mock Exams of that subject.
Overall: total correct / total items of all subjects, or a weighted average when the Course Admin saved subject weights."""
import json
from access import can_see_record
from exam_records import passing_for, sync_missed

CAT = 'Mock Exam'


def _pct(e, t): return round(e / t * 100, 2) if t else 0.0


def get_weights(conn, course_id):
    """{subject in lower case: weight %}. Empty = no weights (points are pooled)."""
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'mock_weights:{course_id}',)).fetchone()
    try: return {k: float(v) for k, v in json.loads(r['value']).items()} if r else {}
    except (ValueError, TypeError, AttributeError): return {}


def save_weights(conn, course_id, weights):
    conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                 (f'mock_weights:{course_id}', json.dumps(weights)))
    conn.commit()


def mock_students(conn, u, sy=None):
    """(students, subjects, passing %) of every student in the admin's scope who has a Mock Exam record."""
    cid = u['course_id']
    for c in conn.execute('SELECT DISTINCT year_level,class_set FROM exams WHERE course_id=? AND exam_type=?', (cid, CAT)).fetchall():
        sync_missed(conn, cid, c['year_level'], c['class_set'])     # absent students are recorded as zero
    sql = ('SELECT g.*, s.full_name, s.student_code, e.exam_name FROM grade_records g JOIN students s ON s.id=g.student_id '
           'LEFT JOIN exams e ON e.id=g.exam_id WHERE g.course_id=? AND g.activity_type=?'); a = [cid, CAT]
    if sy and sy != 'all': sql += ' AND g.school_year=?'; a.append(sy)
    sql += ' ORDER BY s.full_name, g.subject, COALESCE(g.record_date, g.created_at), g.id'
    passing = passing_for(conn, cid, CAT); weights = get_weights(conn, cid)
    studs = {}; subjects = {}
    for g in conn.execute(sql, a).fetchall():
        if not can_see_record(conn, u, g): continue
        key = (g['subject'] or '').strip().lower(); subjects.setdefault(key, (g['subject'] or '').strip())
        s = studs.setdefault(g['student_id'], {'id': g['student_id'], 'name': g['full_name'], 'code': g['student_code'],
                                               'year': g['year_level'], 'set': g['class_set'], 'subjects': {}})
        x = s['subjects'].setdefault(key, {'name': subjects[key], 'earned': 0.0, 'total': 0.0, 'exams': []})
        e_, t_ = float(g['earned'] or 0), float(g['total'] or 0)
        x['earned'] += e_; x['total'] += t_
        x['exams'].append({'exam_id': g['exam_id'], 'name': g['exam_name'] or g['activity_name'], 'earned': e_, 'total': t_, 'pct': _pct(e_, t_),
                           'missed': (g['remarks'] or '').startswith('Missed') and g['result_id'] is None, 'released': g['status'] == 'published'})
    for s in studs.values():
        for x in s['subjects'].values():
            x['pct'] = _pct(x['earned'], x['total']); x['status'] = 'PASSED' if x['pct'] >= passing else 'FAILED'
        s['passed'] = sum(1 for x in s['subjects'].values() if x['status'] == 'PASSED')
        s['failed'] = len(s['subjects']) - s['passed']
        _overall(s, weights, passing)
    return list(studs.values()), dict(sorted(subjects.items())), passing


def _overall(s, weights, passing):
    subs = s['subjects']
    if weights:     # a weighted subject the student has no record in: no overall result yet (never guessed as zero)
        if any(k not in subs for k in weights): s['overall'] = None; s['result'] = 'INCOMPLETE'; return
        s['overall'] = round(sum(subs[k]['pct'] * w for k, w in weights.items()) / sum(weights.values()), 2)
    else:
        s['overall'] = _pct(sum(x['earned'] for x in subs.values()), sum(x['total'] for x in subs.values()))
    s['result'] = 'PASSED' if s['overall'] >= passing else 'FAILED'
