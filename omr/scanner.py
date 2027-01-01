"""Phone-photo processing: cleaning, alignment, page/ID/answer detection.
Honest limits: this is classical computer vision + a small digit model. Always review before saving."""
import io, itertools, math, threading
import numpy as np
import cv2
from PIL import Image
from . import layout as L

SCAN_LOCK = threading.Lock()              # one picture at a time: the free server has only 512 MB of memory

S = 2                                   # warped pixels per PDF point
OUT_W, OUT_H = L.PAGE_W * S, L.PAGE_H * S
FILL_MARK, FILL_FAINT = 0.30, 0.15      # darkness (relative to paper) thresholds
MIN_SHARPNESS, MIN_BRIGHTNESS = 40.0, 70.0


def _px(x, y):
    return int(round(x * S)), int(round((L.PAGE_H - y) * S))


def decode(image_bytes):
    flag = cv2.IMREAD_COLOR
    try:                                  # very large photos are shrunk while decoding, to save memory
        side = max(Image.open(io.BytesIO(image_bytes)).size)    # reads the header only
        if side >= 10400: flag = cv2.IMREAD_REDUCED_COLOR_4
        elif side >= 5200: flag = cv2.IMREAD_REDUCED_COLOR_2
    except Exception:
        pass                              # unknown header: let OpenCV decide
    img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), flag)
    if img is None:
        return None
    m = max(img.shape[:2])
    if m > 2600:
        f = 2600 / m
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    return img


def quality(gray):
    small = cv2.resize(gray, None, fx=.5, fy=.5) if max(gray.shape) > 1600 else gray
    sharp = float(cv2.Laplacian(small, cv2.CV_64F).var())
    return {'sharpness': round(sharp, 1), 'brightness': round(float(gray.mean()), 1)}


def clean(img):
    """Noise reduction, grayscale, brightness/contrast (CLAHE + background flattening), sharpening."""
    den = cv2.fastNlMeansDenoisingColored(img, None, 3, 3, 5, 15) if max(img.shape[:2]) <= 1800 else cv2.GaussianBlur(img, (3, 3), 0)
    gray = cv2.cvtColor(den, cv2.COLOR_BGR2GRAY)
    k = int(max(gray.shape) * 0.07) | 1                                          # kernel must be larger than the black marks
    bg = cv2.medianBlur(cv2.dilate(gray, np.ones((k, k), np.uint8)), 31)         # remove shadows / uneven light
    flat = cv2.divide(gray, bg, scale=235)
    flat = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(flat)
    blur = cv2.GaussianBlur(flat, (0, 0), 1.6)
    return cv2.addWeighted(flat, 1.6, blur, -0.6, 0)                              # unsharp mask


def find_marks(gray):
    H, W = gray.shape
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    th = cv2.morphologyEx(th, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(th, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    cands = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        a = cv2.contourArea(c)
        if a < W * H * 0.00004 or a > W * H * 0.02 or x <= 1 or y <= 1 or x + w >= W - 1 or y + h >= H - 1:
            continue
        (_, _), (rw, rh), _ = cv2.minAreaRect(c)                 # rotation-safe measurements
        if rw < 1 or rh < 1 or not 0.7 < rw / rh < 1.43:
            continue
        hull = cv2.contourArea(cv2.convexHull(c))
        if a / max(hull, 1) < 0.9 or a / (rw * rh) < 0.85:         # solid square, not a ring/circle/text
            continue
        mask = np.zeros((h, w), np.uint8)                          # hollow boxes (ID boxes, rings) must fail this
        cv2.drawContours(mask, [c - [x, y]], -1, 255, -1)
        if np.count_nonzero(th[y:y + h, x:x + w][mask > 0]) < 0.85 * max(np.count_nonzero(mask), 1):
            continue
        m = cv2.moments(c)
        cands.append((m['m10'] / m['m00'], m['m01'] / m['m00'], a))
    if len(cands) < 4:
        return None, len(cands)
    cands = sorted(cands, key=lambda p: -p[2])[:8]
    best, best_area = None, 0
    for combo in itertools.combinations(cands, 4):
        pts = np.float32([[p[0], p[1]] for p in combo])
        hull = cv2.convexHull(pts)
        if len(hull) < 4:
            continue
        areas = sorted(p[2] for p in combo)
        if areas[-1] < 1.5 * np.mean(areas[:3]) or areas[-1] > 4.0 * np.mean(areas[:3]):
            continue                                  # need exactly one clearly larger (top-left) mark
        ar = cv2.contourArea(hull)
        if ar > best_area:
            best, best_area = combo, ar
    if best is None:
        return None, len(cands)
    big = max(best, key=lambda p: p[2])
    cx = np.mean([p[0] for p in best]); cy = np.mean([p[1] for p in best])
    ordered = sorted(best, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))     # clockwise on screen
    i = ordered.index(big)
    ordered = ordered[i:] + ordered[:i]                                        # TL, TR, BR, BL
    return np.float32([[p[0], p[1]] for p in ordered]), 4


def warp(img, pts):
    dst = np.float32([_px(*L.MARKS['TL'][:2]), _px(*L.MARKS['TR'][:2]), _px(*L.MARKS['BR'][:2]), _px(*L.MARKS['BL'][:2])])
    M = cv2.getPerspectiveTransform(pts, dst)
    return cv2.warpPerspective(img, M, (OUT_W, OUT_H), flags=cv2.INTER_CUBIC, borderValue=255)


def _disk_mean(g, cx, cy, r):
    x, y = _px(cx, cy)
    rr = int(r * S)
    roi = g[max(0, y - rr):y + rr + 1, max(0, x - rr):x + rr + 1]
    if roi.size == 0:
        return 255.0
    yy, xx = np.ogrid[:roi.shape[0], :roi.shape[1]]
    cyy, cxx = roi.shape[0] // 2, roi.shape[1] // 2
    return float(roi[(yy - cyy) ** 2 + (xx - cxx) ** 2 <= rr * rr].mean())


def _ring_present(g, cx, cy, r=L.BUBBLE_R):
    x, y = _px(cx, cy)
    rr = int(r * S)
    roi = g[y - rr - 3:y + rr + 4, x - rr - 3:x + rr + 4]
    if roi.shape[0] < 4:
        return False
    yy, xx = np.ogrid[:roi.shape[0], :roi.shape[1]]
    d = np.sqrt((yy - roi.shape[0] // 2) ** 2 + (xx - roi.shape[1] // 2) ** 2)
    ring = roi[(d >= rr - 1.5) & (d <= rr + 1.5)].mean()
    outside = roi[d >= rr + 3].mean() if np.any(d >= rr + 3) else 235
    return (outside - ring) > 28 or _disk_mean(g, cx, cy, r - 1) < outside - 40


def read_page_number(g, total_pages):
    vals = []
    for (bx, by, bw, bh) in L.page_boxes(total_pages):
        x, y = _px(bx + bw / 2, by + bh / 2)
        r = int(bw / 4 * S)
        vals.append(float(g[y - r:y + r, x - r:x + r].mean()))
        px_, py_ = _px(bx + bw / 2, by + bh + 4.5)
        vals.append(float(g[py_ - 3:py_ + 3, px_ - 8:px_ + 8].mean()))   # blank paper just above the box
    inner, paper = vals[0::2], vals[1::2]
    dark = [(p - v) / max(p, 1) for v, p in zip(inner, paper)]
    filled = [i + 1 for i, d in enumerate(dark) if d > 0.35]
    return filled[0] if len(filled) == 1 else None


def read_student_id(g):
    """Read six horizontal Student-ID columns (digits 0-9 top-to-bottom, one bubble per column).
    Returns (digits, columns, grid_ok): digits = six ints/None, columns = per-column detail.
    A column is trusted only when exactly one bubble is clearly shaded; blank / multiple / faint columns give None."""
    bub = L.id_bubbles(); r = L.ID_R - 1.4
    means = [[_disk_mean(g, bx, by, r) for (bx, by) in row] for row in bub]
    # Blank-paper reference measured per bubble from its neighbours in the same column (median of up to 5 bubbles, at most
    # 1-2 of them shaded), so shadows / uneven phone lighting down the ID block cannot make clean bubbles look faintly shaded
    # and repeated digits (e.g. 111111) cannot disturb the reference either.
    paper = [[float(np.median(ms[max(0, j - 2):j + 3])) for j in range(len(ms))] for ms in means]
    digits, rows = [], []
    for ms, ps in zip(means, paper):
        d = [(p_ - m) / max(p_, 1) for m, p_ in zip(ms, ps)]
        marks = [j for j, v in enumerate(d) if v >= FILL_MARK]
        faint = [j for j, v in enumerate(d) if FILL_FAINT <= v < FILL_MARK]
        if len(marks) == 1 and not faint:
            st, dig = 'ok', marks[0]
        elif not marks and not faint:
            st, dig = 'blank', None
        elif len(marks) >= 2 or (marks and faint):
            st, dig = 'multi', None
        else:
            st, dig = 'faint', None
        digits.append(dig)
        rows.append({'status': st, 'digit': dig, 'marks': marks, 'faint': faint, 'darkness': [round(float(v), 2) for v in d]})
    hit = sum(1 for row in bub for (x, y) in row if _ring_present(g, x, y, L.ID_R))
    return digits, rows, hit / (L.ID_ROWS * L.ID_COLS) >= 0.90


def id_review_image(g, rows):
    """Cleaned crop of the ID block with the read result drawn on it (green = read digit, red = row needs attention)."""
    gx, gy, gw, gh = L.ID_GRID
    img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR) if g.ndim == 2 else g.copy()
    for row, bub in zip(rows, L.id_bubbles()):
        for j, (bx, by) in enumerate(bub):
            x, y = _px(bx, by); rr = int((L.ID_R + 1.6) * S)
            if row['status'] == 'ok' and j == row['digit']:
                cv2.circle(img, (x, y), rr, (60, 170, 20), 2)
            elif j in row['marks'] or j in row['faint']:
                cv2.circle(img, (x, y), rr, (30, 30, 220), 2)
    x0, y1 = _px(gx, gy); x1, y0 = _px(gx + gw, gy + gh)
    return img[y0:y1, x0:x1]


def marked_image(g, labels, page, answers, key):
    """The cleaned sheet with the student's chosen bubble of every item circled: green = correct, red = wrong.
    answers / key: lists indexed by item number - 1. Blank items get no circle."""
    img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR) if g.ndim == 2 else g.copy()
    shade = img.copy(); rings = []
    lay = L.page_layout(labels, page); r = lay['r']
    for it in lay['items']:
        i = it['n'] - 1
        a = answers[i] if i < len(answers) else ''
        if not a or a not in it['labels']: continue
        k = key[i] if i < len(key) else ''
        col = (60, 170, 20) if (k and a == k) else (30, 30, 220)          # BGR: green / red
        x, y = _px(*it['bubbles'][it['labels'].index(a)]); rr = int((r + 1.6) * S)
        cv2.circle(shade, (x, y), rr, col, -1); rings.append((x, y, rr, col))
    img = cv2.addWeighted(shade, 0.38, img, 0.62, 0)                       # soft fill so the pencil mark stays visible
    for x, y, rr, col in rings: cv2.circle(img, (x, y), rr, col, 3, cv2.LINE_AA)
    return img


def read_answers(g, labels, page):
    """labels: valid letters of every item of the exam (omr.layout.item_labels)."""
    lay = L.page_layout(labels, page); r = lay['r']
    items = lay['items']
    means = [[_disk_mean(g, bx, by, r - 1.6) for (bx, by) in it['bubbles']] for it in items]
    # "blank paper" level, measured separately for shaded and white rows (the sheet shades every other row).
    # The 90th percentile is the bright (= unmarked) bubbles even when half of them are marked (true/false pages).
    allv = [m for ms in means for m in ms]
    glob = float(np.percentile(allv, 90)) if allv else 235.0
    paper = {}
    for b in (0, 1):
        vs = [m for it, ms in zip(items, means) if it['row'] % 2 == b for m in ms]
        paper[b] = float(np.percentile(vs, 90)) if len(vs) >= 8 else None
    if paper[0] is None or paper[1] is None:                    # too few bubbles to tell the two row types apart
        paper = {0: glob, 1: glob}
    out = []
    for it, ms in zip(items, means):
        lab = it['labels']
        pp = paper[it['row'] % 2]
        d = [(pp - m) / max(pp, 1) for m in ms]
        marks = [lab[i] for i in range(len(lab)) if d[i] >= FILL_MARK]
        faint = [lab[i] for i in range(len(lab)) if FILL_FAINT <= d[i] < FILL_MARK]
        if len(marks) == 1 and not faint:
            ans, st = marks[0], 'ok'
        elif len(marks) == 0 and not faint:
            ans, st = '', 'blank'
        elif len(marks) + len(faint) >= 2 and (len(marks) >= 2 or (marks and faint)):
            ans, st = '', 'multi'
        else:
            ans, st = '', 'uncertain'
        out.append({'n': it['n'], 'ans': ans, 'status': st, 'marks': ''.join(marks), 'faint': ''.join(faint), 'letters': lab,
                    'darkness': [round(float(x), 2) for x in d]})
    return out


def refine_alignment(g, labels, page):
    """Second alignment pass. The 4 corner marks fix a flat sheet, but lens distortion or a slightly curled page still
    shifts the bubbles in the middle. Find where the printed rings really are (template match around every expected
    bubble), fit a smooth correction through them (outliers such as shaded bubbles are thrown out) and un-warp the page.
    Returns g unchanged when there is not enough evidence or the shift looks wrong."""
    try:
        lay = L.page_layout(labels, page); r = lay['r']
        anchors = [(b, r) for it in lay['items'] for b in it['bubbles']]
        anchors += [(b, L.ID_R) for row in L.id_bubbles() for b in row]
        H, W = g.shape[:2]; pad = 12
        tmpls = {}
        pts, offs = [], []
        for (x, y), rad in anchors:
            rr = int(round(rad * S))
            if rr not in tmpls:
                sz = 2 * (rr + 4) + 1; t = np.full((sz, sz), 255, np.uint8); cv2.circle(t, (sz // 2, sz // 2), rr, 0, 2, cv2.LINE_AA); tmpls[rr] = t
            t = tmpls[rr]; cx, cy = _px(x, y); half = rr + pad
            if cx - half < 0 or cy - half < 0 or cx + half >= W or cy + half >= H:
                continue
            patch = g[cy - half:cy + half + 1, cx - half:cx + half + 1]
            res = cv2.matchTemplate(patch, t, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(res)
            if mv < 0.5:
                continue
            pts.append((cx, cy)); offs.append((ml[0] - (pad - 4), ml[1] - (pad - 4)))
        if len(pts) < 40:
            return g
        P = np.array(pts, np.float64); D = np.array(offs, np.float64)
        u = (P[:, 0] - W / 2) / (W / 2); v = (P[:, 1] - H / 2) / (H / 2)
        def terms(u, v):
            return np.stack([np.ones_like(u), u, v, u * u, u * v, v * v, u ** 3, u * u * v, u * v * v, v ** 3], 1)
        A = terms(u, v); keep = np.ones(len(P), bool)
        for _ in range(4):                                         # fit, drop points that disagree, fit again
            cx_, *_ = np.linalg.lstsq(A[keep], D[keep, 0], rcond=None); cy_, *_ = np.linalg.lstsq(A[keep], D[keep, 1], rcond=None)
            err = np.hypot(A @ cx_ - D[:, 0], A @ cy_ - D[:, 1])
            nk = err < 1.5
            if nk.sum() < 40 or (nk == keep).all():
                keep = nk if nk.sum() >= 40 else keep; break
            keep = nk
        if keep.sum() < 40 or err[keep].mean() > 1.0:
            return g
        gy_, gx_ = np.mgrid[0:H, 0:W].astype(np.float32)
        T = terms(((gx_ - W / 2) / (W / 2)).ravel().astype(np.float64), ((gy_ - H / 2) / (H / 2)).ravel().astype(np.float64))
        dx = (T @ cx_).reshape(H, W).astype(np.float32); dy = (T @ cy_).reshape(H, W).astype(np.float32)
        if max(float(np.abs(dx).max()), float(np.abs(dy).max())) > 16:
            return g                                               # not a believable correction
        if max(float(np.abs(dx).max()), float(np.abs(dy).max())) < 1.6:
            return g                                               # already aligned
        return cv2.remap(g, gx_ + dx, gy_ + dy, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    except Exception:
        return g


def layout_matches(g, labels, page):
    """Check that printed bubble rings sit where this exam's layout expects them (rejects other exams)."""
    lay = L.page_layout(labels, page); r = lay['r']
    pts = [b for it in lay['items'] for b in it['bubbles']]
    hit = sum(1 for (x, y) in pts if _ring_present(g, x, y, r))
    # the slot just below the last item of each column of the last part must be empty (no extra items printed)
    extra = sum(1 for slot in lay['empty_slots'] for (x, y) in slot if _ring_present(g, x, y, r))
    return (hit / max(len(pts), 1)) >= 0.90 and extra <= 1, round(hit / max(len(pts), 1), 3)


def process_page(image_bytes, labels, total_pages):
    with SCAN_LOCK:
        return _process_page(image_bytes, labels, total_pages)


def _process_page(image_bytes, labels, total_pages):
    """Full pipeline for one captured page. Returns dict with ok/error/warnings and artefacts."""
    img = decode(image_bytes)
    if img is None:
        return {'ok': False, 'error': 'The image could not be opened. Please retake the picture.'}
    gray0 = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    q = quality(gray0)
    warnings = []
    if q['brightness'] < MIN_BRIGHTNESS:
        return {'ok': False, 'quality': q, 'error': 'The picture is too dark. Move to better light and retake.'}
    if q['sharpness'] < MIN_SHARPNESS:
        warnings.append('The picture looks blurry. Hold the phone steady; retake if results look wrong.')
    cleaned = clean(img)
    pts, ncand = find_marks(cleaned)
    if pts is None:
        return {'ok': False, 'quality': q, 'cleaned': cleaned,
                'error': 'The four black alignment marks were not all detected (found %d). Show the whole sheet, keep the corners inside the frame and retake.' % ncand}
    g = warp(cleaned, pts)
    page_no = read_page_number(g, total_pages)
    if page_no is None:
        return {'ok': False, 'quality': q, 'cleaned': g, 'original': img,
                'error': 'The page number box could not be read. This may be a sheet from another examination or an unclear photo.'}
    g = refine_alignment(g, labels, page_no)
    ok_layout, ratio = layout_matches(g, labels, page_no)
    if not ok_layout:
        return {'ok': False, 'quality': q, 'cleaned': g, 'original': img,
                'error': 'This sheet does not match the selected examination (item layout mismatch). Check that you chose the right exam.'}
    digits, rows, id_grid_ok = read_student_id(g)
    if not id_grid_ok:
        warnings.append('This sheet has no Student-ID bubble grid (printed before the bubble-ID update). Print the sheet again; for now use Edit Student ID.')
    answers = read_answers(g, labels, page_no)
    header = g[_px(0, 842)[1]:_px(0, L.Y_START)[1], :]
    idcrop = id_review_image(g, rows)
    return {'ok': True, 'marks': 4, 'quality': q, 'warnings': warnings, 'page': page_no, 'layout_ratio': ratio,
            'id_digits': digits, 'id_rows': rows, 'id_grid_ok': id_grid_ok, 'answers': answers, 'cleaned': g, 'original': img, 'header': header, 'idcrop': idcrop}


def compose_id(digits):
    if any(d is None for d in digits):
        return None
    s = ''.join(str(d) for d in digits)
    return f'COL-{s[:2]}-{s[2:]}'
