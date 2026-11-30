"""Single source of truth for the HFCFI answer-sheet geometry.
Coordinates are PDF points (A4 = 595 x 842, origin bottom-left).
The generator draws from this and the scanner reads from the same numbers.

An exam is made of one or two PARTS ("sections"):
    {'type': 'MC', 'count': n, 'choices': 2..5}   Multiple Choice  -> bubbles A, B, C ...
    {'type': 'TF', 'count': n}                    True or False    -> bubbles T, F
Parts are printed one after the other (MC first). Columns, row height and bubble size are
computed per page from the parts on that page, so the sheet always fills the page evenly.
"""
import json, math

PAGE_W, PAGE_H = 595, 842
ITEMS_PER_PAGE = 100
BUBBLE_R = 5.2                      # smallest bubble radius (used when a page is crowded)
LETTERS = 'ABCDE'
# Alignment marks: (center_x, center_y, size). Top-left is larger -> orientation.
MARKS = {'TL': (34, 808, 22), 'TR': (561, 808, 14), 'BR': (561, 34, 14), 'BL': (34, 34, 14)}
HEADER_BAND = (56, 786, 483, 40)  # x, y, w, h
# Student ID = six shaded digits (COL-dd-dddd). One row per digit, ten bubbles 0-9 per row. No handwriting.
ID_ROWS, ID_COLS = 6, 10
ID_X0, ID_DX = 401.0, 13.6                  # centre of the "0" bubble / spacing between bubbles
ID_Y0, ID_DY = 755.0, 12.0                  # centre of the first row / spacing between rows
ID_R = 4.5                                  # bubble radius
ID_GRID = (362.0, 686.0, 177.0, 96.0)       # x, y, w, h of the whole ID block (frame + labels), also the review crop


def id_bubbles():
    """[[(x, y) of digit 0..9] for each of the six ID rows], top row = first digit of COL-dd-dddd."""
    return [[(ID_X0 + j * ID_DX, ID_Y0 - i * ID_DY) for j in range(ID_COLS)] for i in range(ID_ROWS)]


PAGE_BOX = 10
AREA_LEFT, AREA_RIGHT = 56.0, 539.0         # answer area (same width as the header band)
Y_START, Y_BOTTOM = 676.0, 76.0             # top of the first heading / lowest edge of the last row


# ---------------------------------------------------------------- exam structure
def _row_get(exam, key):
    try:
        return exam[key]
    except (KeyError, IndexError):
        return None


def get_sections(exam):
    """Parts of an exam. Exams created before parts existed were 5-choice (A-E) Multiple Choice."""
    raw = _row_get(exam, 'sections')
    secs = None
    if raw:
        try:
            secs = json.loads(raw)
        except (ValueError, TypeError):
            secs = None
    if not secs:
        secs = [{'type': 'MC', 'count': int(exam['item_count']), 'choices': 5}]
    return secs


def sec_labels(s):
    return 'TF' if s['type'] == 'TF' else LETTERS[:s['choices']]


def item_labels(exam):
    """One string of valid answer letters per item, e.g. ['ABCD', 'ABCD', ..., 'TF', 'TF']."""
    out = []
    for s in get_sections(exam):
        out += [sec_labels(s)] * s['count']
    return out


def describe(exam):
    parts = []
    for s in get_sections(exam):
        parts.append(f"Multiple Choice {s['count']} (A–{LETTERS[s['choices'] - 1]})" if s['type'] == 'MC' else f"True/False {s['count']}")
    return ' + '.join(parts)


def part_title(labels):
    return 'TRUE OR FALSE' if labels == 'TF' else 'MULTIPLE CHOICE'


# ---------------------------------------------------------------- pages
def page_count(item_count):
    return max(1, math.ceil(item_count / ITEMS_PER_PAGE))


def items_on_page(item_count, page):
    start = (page - 1) * ITEMS_PER_PAGE
    return max(0, min(ITEMS_PER_PAGE, item_count - start))


def page_boxes(total_pages):
    """Small 'PAGE' indicator boxes at the bottom centre; the k-th is printed filled on page k."""
    w = total_pages * PAGE_BOX + (total_pages - 1) * 4
    x0 = PAGE_W / 2 - w / 2 + 28
    return [(x0 + i * (PAGE_BOX + 4), 40, PAGE_BOX, PAGE_BOX) for i in range(total_pages)]


def page_layout(labels, page):
    """Geometry of one answer page.
    labels: list with the valid letters of every item of the exam (see item_labels).
    Returns {'runs','items','gap','r','multi','empty_slots'}; every item has n, label_x, y, bubbles[(x,y)], labels."""
    start = (page - 1) * ITEMS_PER_PAGE
    chunk = labels[start:start + ITEMS_PER_PAGE]
    if not chunk:
        return {'runs': [], 'items': [], 'gap': 24.0, 'r': BUBBLE_R, 'multi': False, 'empty_slots': []}
    multi = len(set(labels)) > 1
    runs, i = [], 0
    while i < len(chunk):                                   # consecutive items with the same answer letters
        j = i
        while j < len(chunk) and chunk[j] == chunk[i]:
            j += 1
        runs.append({'labels': chunk[i], 'ch': len(chunk[i]), 'count': j - i, 'start': start + i + 1})
        i = j
    width = AREA_RIGHT - AREA_LEFT
    for run in runs:
        block_min = 28 + (run['ch'] - 1) * 17.5 + BUBBLE_R + 4
        run['maxcols'] = max(1, int(width // (block_min + 6)))
    overhead = sum(14 + (17 if multi else 0) for _ in runs) + 8 * (len(runs) - 1)
    avail = Y_START - Y_BOTTOM - overhead
    for target in (22, 20, 18, 16, 14):                     # prefer roomy rows: add columns until everything fits
        rmax = int(avail // target)
        for run in runs:
            run['cols'] = 1
        while True:
            rows = [math.ceil(r['count'] / r['cols']) for r in runs]
            if sum(rows) <= rmax:
                break
            cand = [k for k, r in enumerate(runs) if r['cols'] < r['maxcols']]
            if not cand:
                break
            k = max(cand, key=lambda k: rows[k])
            runs[k]['cols'] += 1
        if sum(rows) <= rmax:
            break
    for run in runs:
        run['rows'] = math.ceil(run['count'] / run['cols'])
        run['cols'] = math.ceil(run['count'] / run['rows'])   # drop columns that would stay empty
        run['col_w'] = width / run['cols']
        run['pitch'] = max(17.5, min(28.0, (run['col_w'] - 40) / run['ch']))
    gap = min(26.0, avail / sum(r['rows'] for r in runs))
    r = min(6.5, max(BUBBLE_R, min(run['pitch'] for run in runs) * .28))
    cur, items, empty = Y_START, [], []
    for idx, run in enumerate(runs):
        run['title_y'] = None
        if multi:
            run['title_y'] = cur - 13; cur -= 17
        run['letters_y'] = cur - 8; cur -= 14
        run['block'] = block = 28 + (run['ch'] - 1) * run['pitch'] + r + 4
        run['top'] = cur
        for k in range(run['count']):
            c, row = divmod(k, run['rows'])
            x0 = AREA_LEFT + c * run['col_w'] + (run['col_w'] - block) / 2
            y = cur - (row + .5) * gap
            items.append({'n': run['start'] + k, 'run': idx, 'col': c, 'row': row, 'x0': x0, 'label_x': x0 + 17, 'y': y,
                          'labels': run['labels'], 'bubbles': [(x0 + 28 + j * run['pitch'], y) for j in range(run['ch'])]})
        if idx == len(runs) - 1:                            # slots after the last item of each column must stay empty
            for c in range(run['cols']):
                n_col = min(run['rows'], run['count'] - c * run['rows'])
                y = cur - (n_col + .5) * gap
                if y - r > Y_BOTTOM + 2:
                    x0 = AREA_LEFT + c * run['col_w'] + (run['col_w'] - block) / 2
                    empty.append([(x0 + 28 + j * run['pitch'], y) for j in range(run['ch'])])
        cur -= run['rows'] * gap + 8
    return {'runs': runs, 'items': items, 'gap': gap, 'r': r, 'multi': multi, 'empty_slots': empty}
