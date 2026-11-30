"""Grade computation driven by school-configurable settings (Admin > System Settings).
Default = plain percentage with a configurable passing grade. NOTE: HFCFI's official transmutation/weights
must be entered in System Settings; the defaults are placeholders and are not an official grading policy."""
import json


def cfg(conn):
    rows = {r['key']: r['value'] for r in conn.execute('SELECT key,value FROM settings')}
    try: weights = json.loads(rows.get('type_weights', '{}') or '{}')
    except ValueError: weights = {}
    return {'method': rows.get('grading_method', 'percentage'), 'passing': float(rows.get('passing_grade', 75)),
            'base': float(rows.get('transmute_base', 60)), 'weights': weights}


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
        if den: return grade_for(num / den, 100, c)
    return grade_for(sum(r['earned'] for r in recs), sum(r['total'] for r in recs), c)
