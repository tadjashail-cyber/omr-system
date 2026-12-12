"""Grade computation driven by school-configurable settings (Admin > System Settings).
Default = plain percentage with a configurable passing grade. NOTE: HFCFI's official transmutation/weights
must be entered in System Settings; the defaults are placeholders and are not an official grading policy."""
import json


CATEGORIES = ('Quiz', 'Unit Test', 'Mock Exam', 'Exam')


def course_grading(conn, course_id):
    """The Grading Method a Course Admin saved for their course, or None if never saved:
    {'weights': {cat: %}, 'passing': {cat: grade}}. A category with a weight is part of the combined subject grade;
    every other category is graded on its own (its own passing grade, else the system one).
    Old saves ({'method': 'weighted'|'individual', ...}) are read as the same thing."""
    if not course_id: return None
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'course_grading:{course_id}',)).fetchone()
    try: d = json.loads(r['value']) if r else None
    except ValueError: d = None
    if not isinstance(d, dict) or not ({'weights', 'passing', 'method'} & set(d)): return None
    w = {k: float(v) for k, v in (d.get('weights') or {}).items() if k in CATEGORIES and float(v) > 0}
    p = {k: float(v) for k, v in (d.get('passing') or {}).items() if k in CATEGORIES and k not in w}
    return {'weights': w, 'passing': p}


def grades_released(conn, course_id):
    """True once the Course Admin released the grades of this course to the students (until then they see points only)."""
    if not course_id: return False
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'grades_released:{course_id}',)).fetchone()
    return bool(r) and r['value'] == '1'


def class_scopes(conn, course_id):
    """Classes a teacher released grades for: [[subject, year_level, class_set], ...] (ALL / * = every one)."""
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'grades_scopes:{course_id}',)).fetchone()
    try: d = json.loads(r['value']) if r else []
    except ValueError: d = []
    return [list(x) for x in d if isinstance(x, (list, tuple)) and len(x) == 3]


def cfg(conn, course_id=None):
    rows = {r['key']: r['value'] for r in conn.execute('SELECT key,value FROM settings')}
    # Grade computation is always the plain percentage now (no more System Admin choice / transmutation).
    c = {'method': 'percentage', 'passing': float(rows.get('passing_grade', 75)),
         'base': 60.0, 'weights': {}, 'cat_passing': {}, 'saved': False, 'released': grades_released(conn, course_id)}
    g = course_grading(conn, course_id)
    if g:
        c['saved'] = True; c['weights'] = g['weights']; c['cat_passing'] = g['passing']
    return c


def individual_cats(c):
    """Categories graded on their own: all those without a weight, once the Course Admin saved a Grading Method."""
    return [k for k in CATEGORIES if k not in c['weights']] if c['saved'] else []


def grade_for(earned, total, c):
    if not total: return None
    pct = max(0.0, min(100.0, earned / total * 100.0))
    return round(pct if c['method'] == 'percentage' else c['base'] + pct * (100 - c['base']) / 100.0, 2)


def remarks_for(grade, c):
    return None if grade is None else ('Passed' if grade >= c['passing'] else 'Failed')


def subject_grade(records, c):
    """records: iterable of dicts with activity_type, earned, total. Weighted by activity type when weights are
    configured (weights sum need not be 100); otherwise points are pooled."""
    recs = [r for r in records if r['total']]
    if not recs: return None
    w = c['weights']
    if w:
        by = {}
        for r in recs:
            e, t = by.get(r['activity_type'], (0, 0)); by[r['activity_type']] = (e + r['earned'], t + r['total'])
        num = den = 0.0
        for typ, (e, t) in by.items():
            wt = float(w.get(typ, 0))
            if wt: num += wt * (e / t * 100); den += wt
        return grade_for(num / den, 100, c) if den else None   # weighted categories only
    return grade_for(sum(r['earned'] for r in recs), sum(r['total'] for r in recs), c)


def category_grades(records, c, cats=None):
    """Individual / Per-Category method: for each of Quiz, Unit Test, Mock Exam and Exam a dict {'grade', 'result'}
    (points pooled inside the category; the pass mark is the category's own passing grade, else the system one)."""
    out = {}
    for cat in (CATEGORIES if cats is None else cats):
        rs = [r for r in records if r['activity_type'] == cat and r['total']]
        g = grade_for(sum(r['earned'] for r in rs), sum(r['total'] for r in rs), c) if rs else None
        out[cat] = {'grade': g, 'result': None if g is None else ('Passed' if g >= c['cat_passing'].get(cat, c['passing']) else 'Failed')}
    return out
