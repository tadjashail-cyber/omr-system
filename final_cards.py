"""Final grade cards (System Admin). A subject grade appears only after its Teacher published the FINAL grade
and no draft is left. It is computed from PUBLISHED records only."""
import json
from access import wild, assignment_allows
from omr.grading import cfg, subject_grade, remarks_for


SEMESTERS = ['1st Semester', '2nd Semester', 'Summer']
NO_SEM = 'Semester not set'


def final_scopes(conn, course_id, school_year):
    """[[subject, year_level, class_set], ...] whose final grade the Teacher published."""
    r = conn.execute('SELECT value FROM settings WHERE key=?', (f'final_scopes:{course_id}:{school_year}',)).fetchone()
    try: return json.loads(r['value']) if r else []
    except ValueError: return []


def _released(scopes, subject, year, class_set):
    return any((s in ('*', 'ALL') or (s or '').strip().lower() == subject.strip().lower())
               and wild(y, year) and wild(c, class_set) for s, y, c in scopes)


def build_cards(conn, course_ids, school_year):
    cards = []
    for cid in course_ids:
        c = cfg(conn, cid); scopes = final_scopes(conn, cid, school_year)
        assigns = conn.execute('SELECT * FROM teacher_assignments WHERE course_id=?', (cid,)).fetchall()
        sems = {(x['name'] or '').strip().lower(): x['semester'] for x in conn.execute('SELECT name,semester FROM subjects WHERE course_id=?', (cid,)).fetchall()}
        recs = {}
        for r in conn.execute('SELECT * FROM grade_records WHERE course_id=? AND school_year=? ORDER BY id', (cid, school_year)).fetchall():
            recs.setdefault(r['student_id'], []).append(dict(r))
        extras = {}
        for x in conn.execute('SELECT * FROM student_extra_subjects WHERE course_id=?', (cid,)).fetchall(): extras.setdefault(x['student_id'], []).append(x)
        for s in conn.execute('SELECT * FROM students WHERE course_id=? ORDER BY full_name', (cid,)).fetchall():
            mine = recs.get(s['id'], [])
            if not mine:
                continue
            # the card shows the student's OWN class; an irregular student's extra subject keeps the class of that subject
            year, cset = (s['year_level'], s['class_set']) if (s['year_level'] and s['class_set']) else (mine[-1]['year_level'], mine[-1]['class_set'])
            ex = extras.get(s['id'], [])
            def skipped(sub): return any(x['mode'] == 'skip' and (x['subject'] or '').strip().lower() == sub.lower() for x in ex)
            names = {}; where = {}                 # subject -> display name / (year level, class set) the subject is taken in
            for a in assigns:
                sub = (a['subject'] or '').strip()
                if sub not in ('', '*', 'ALL') and assignment_allows(a, cid, year, None, cset) and not skipped(sub):
                    names.setdefault(sub.lower(), sub); where.setdefault(sub.lower(), (year, cset))
            for x in ex:                           # irregular: subject of a lower / other year the student still has to take (a slot with no grade yet)
                if x['mode'] == 'add':
                    k = (x['subject'] or '').strip().lower(); names.setdefault(k, (x['subject'] or '').strip()); where[k] = (x['year_level'], x['class_set'])
            for r in mine:
                k = (r['subject'] or '').strip().lower(); names.setdefault(k, (r['subject'] or '').strip()); where[k] = (r['year_level'], r['class_set'])   # the class the grade was recorded in
            rows = []
            for key, sub in sorted(names.items()):
                v = [r for r in mine if (r['subject'] or '').strip().lower() == key]
                sy_, sc_ = where.get(key, (year, cset)); grade = None
                if v and _released(scopes, sub, sy_, sc_) and all(r['status'] == 'published' for r in v):
                    grade = subject_grade(v, c) if (c['weights'] or not c['saved']) else None
                rows.append({'subject': sub, 'grade': grade, 'result': remarks_for(grade, c)})
            for x in ex:                           # irregular: home-class subject not taken yet, still listed on the record
                sub = (x['subject'] or '').strip()
                if x['mode'] == 'skip' and sub.lower() not in names:
                    rows.append({'subject': sub, 'grade': None, 'result': None, 'not_taken': True})
            rows.sort(key=lambda r: r['subject'].lower())
            if not any(r['grade'] is not None for r in rows):
                continue
            terms = []
            for label in SEMESTERS + [NO_SEM]:
                part = [r for r in rows if (sems.get(r['subject'].lower()) or NO_SEM) == label]
                if not part:
                    continue
                taken = [r for r in part if not r.get('not_taken')]      # a subject not taken yet is shown but not averaged
                done = [r['grade'] for r in taken if r['grade'] is not None]
                complete = bool(taken) and len(done) == len(taken) and label != NO_SEM
                total = round(sum(done) / len(done), 2) if complete else None
                terms.append({'label': label, 'rows': part, 'count': len(taken), 'done': len(done), 'complete': complete, 'total': total, 'result': remarks_for(total, c)})
            cards.append({'name': s['full_name'], 'code': s['student_code'], 'year': year, 'set': cset, 'terms': terms})
    return cards


SEM_TITLE = {'1st Semester': 'First Semester', '2nd Semester': 'Second Semester', 'Summer': 'Summer', NO_SEM: NO_SEM}


def split_by_sem(cards, always=False):
    """[(label, title, [card with ONE semester])]: every semester gets its own list, so 1st and 2nd Semester are never mixed.
    always=True keeps the 1st and 2nd Semester sections even when empty."""
    out = []
    for label in SEMESTERS + [NO_SEM]:
        part = [dict(k, terms=[t]) for k in cards for t in k['terms'] if t['label'] == label]
        if part or (always and label in SEMESTERS[:2]):
            out.append((label, SEM_TITLE[label], part))
    return out
