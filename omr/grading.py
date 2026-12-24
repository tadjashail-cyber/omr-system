"""Grade computation. Every grade follows the formula the Course Admin sets for the course (Grading Method page):
    grade = (score / items) x VALUE1 + VALUE2          default: VALUE1 = 40, VALUE2 = 60
so with 40 and 60 a score of 0 gives 60 and a perfect score gives 100. VALUE1 + VALUE2 must be 100.
VALUE1 = 100 and VALUE2 = 0 is the plain percentage. The passing grade is set in the settings (default 75)."""
import json


CATEGORIES = ('Quiz', 'Unit Test', 'Mock Exam', 'Exam')
SEPARATE = ('Mock Exam',)                    # pre-board: always graded on its own, never in the combined subject grade
MOCK_YEAR = '4th Year'                       # the only year level that takes a Mock Exam
DEFAULT_MULT, DEFAULT_BASE = 40.0, 60.0     # Value 1 and Value 2 until the Course Admin changes them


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
    if any(k in w for k in SEPARATE):        # older saves: take Mock Exam out and bring the rest back to 100%
        w = {k: v for k, v in w.items() if k not in SEPARATE}
        total = sum(w.values())
        w = {k: v * 100 / total for k, v in w.items()}
    p = {k: float(v) for k, v in (d.get('passing') or {}).items() if k in CATEGORIES and k not in w}
    return {'weights': w, 'passing': p}


def course_formula(conn, course_id):
    """(value1, value2) of the course: grade = score / items x value1 + value2. Defaults 40 and 60."""
    if not course_id: return DEFAULT_MULT, DEFAULT_BASE
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'course_formula:{course_id}',)).fetchone()
    try:
        d = json.loads(r['value']) if r else {}
        m, b = float(d['mult']), float(d['base'])
        if m >= 0 and b >= 0: return m, b
    except (ValueError, KeyError, TypeError): pass
    return DEFAULT_MULT, DEFAULT_BASE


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


def _exam_passing(rows, course_id):
    try: return {k: float(v) for k, v in json.loads(rows.get(f'exam_passing:{course_id}') or '{}').items()}
    except (ValueError, TypeError, AttributeError): return {}


def is_percent(cat, c):
    """Categories graded on their own (Mock Exam, and any without a weight) are plain percentages: no formula."""
    return cat in individual_cats(c)


def pass_mark(c, cat):
    """Passing percentage of one category. Used by Examination Records and Subject Grades alike."""
    e = c['exam_passing']
    return c['cat_passing'].get(cat, e.get(cat, e.get('default', c['passing'])))


def regrade(conn, course_id, cats=None):
    """Recompute saved records of the given categories (default: the percentage ones). Teacher-typed remarks are kept."""
    c = cfg(conn, course_id); cats = individual_cats(c) if cats is None else cats
    auto = (None, '', 'Passed', 'Failed')
    for r in conn.execute('SELECT * FROM grade_records WHERE course_id=?', (course_id,)).fetchall():
        if r['activity_type'] not in cats or not r['total']: continue
        gr = grade_for(r['earned'], r['total'], c, r['activity_type'])
        rem = remarks_for(gr, c, r['activity_type']) if r['remarks'] in auto else r['remarks']
        if (gr, rem) != (r['computed_grade'], r['remarks']):
            conn.execute('UPDATE grade_records SET computed_grade=?,remarks=? WHERE id=?', (gr, rem, r['id']))
    for r in conn.execute('SELECT r.id,r.score,r.total_items,r.remarks,e.exam_type FROM results r JOIN exams e ON e.id=r.exam_id WHERE e.course_id=?', (course_id,)).fetchall():
        kind = r['exam_type'] if r['exam_type'] in CATEGORIES else 'Quiz'
        if kind not in cats or not r['total_items']: continue
        rem = remarks_for(grade_for(r['score'], r['total_items'], c, kind), c, kind)
        if rem != r['remarks']: conn.execute('UPDATE results SET remarks=? WHERE id=?', (rem, r['id']))


def cfg(conn, course_id=None):
    rows = {r['key']: r['value'] for r in conn.execute('SELECT key,value FROM settings')}
    mult, base = course_formula(conn, course_id)
    c = {'method': 'percentage' if (mult, base) == (100.0, 0.0) else 'formula', 'passing': float(rows.get('passing_grade', 75)),
         'mult': mult, 'base': base, 'exam_passing': _exam_passing(rows, course_id), 'weights': {}, 'cat_passing': {}, 'saved': False, 'released': grades_released(conn, course_id)}
    g = course_grading(conn, course_id)
    if g:
        c['saved'] = True; c['weights'] = g['weights']; c['cat_passing'] = g['passing']
    return c


def individual_cats(c):
    """Categories graded on their own: all those without a weight, once the Course Admin saved a Grading Method."""
    return [k for k in CATEGORIES if k not in c['weights']] if c['saved'] else list(SEPARATE)


def grade_for(earned, total, c, cat=None):
    if not total: return None
    pct = max(0.0, min(100.0, earned / total * 100.0))
    if cat and is_percent(cat, c): return round(pct, 2)
    return round(pct * c['mult'] / 100.0 + c['base'], 2)


def remarks_for(grade, c, cat=None):
    if grade is None: return None
    return 'Passed' if grade >= (pass_mark(c, cat) if cat and is_percent(cat, c) else c['passing']) else 'Failed'


def subject_grade(records, c):
    """records: iterable of dicts with activity_type, earned, total. Weighted by activity type when weights are
    configured (weights sum need not be 100); otherwise points are pooled."""
    recs = [r for r in records if r['total'] and r['activity_type'] not in SEPARATE]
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
        g = grade_for(sum(r['earned'] for r in rs), sum(r['total'] for r in rs), c, cat) if rs else None
        out[cat] = {'grade': g, 'result': None if g is None else remarks_for(g, c, cat)}
    return out
