"""Class-list (roster) help for Student IDs that were shaded unclearly.

The six ID rows are read from bubbles. A row is TRUSTED only when exactly one bubble is clearly shaded. When every row is
trusted the ID is exact and no guessing is involved. When some rows are blank / multiple / faint, the real students of the
exam's class are filtered by the rows that ARE trusted (a student must agree with all of them, and with one of the marked
digits of a multi-marked row). If exactly one student fits, that student is suggested; if a few fit, they are offered as
choices. A suggestion is never saved without the teacher confirming it.
"""
import re

MIN_CLEAN_ROWS = 4       # fewer trusted rows than this -> too little information, suggest nobody
MAX_CHOICES = 5


def digits_of(code):
    d = re.sub(r'\D', '', code or '')
    return d if len(d) == 6 else None


def fits(rows, digits):
    for row, ch in zip(rows, digits):
        c = int(ch)
        if row['status'] == 'ok' and c != row['digit']:
            return False
        if row['status'] == 'multi' and c not in row['marks']:
            return False
        if row['status'] == 'faint' and c not in row['faint']:
            return False
    return True


def rank(rows, roster):
    """rows: six dicts from omr.scanner.read_student_id. roster: iterable of (code, name).
    Returns (candidates, auto_code). candidates = [{'code','name'}] (at most MAX_CHOICES); auto_code is set only when exactly one student fits."""
    if not rows or len(rows) != 6:
        return [], None
    if sum(1 for r in rows if r['status'] == 'ok') < MIN_CLEAN_ROWS:
        return [], None
    found = [{'code': code, 'name': name} for code, name in roster if digits_of(code) and fits(rows, digits_of(code))]
    if len(found) == 1:
        return found, found[0]['code']
    return found[:MAX_CHOICES], None
