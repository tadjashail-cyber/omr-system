"""Builds realistic synthetic phone photos of generated sheets (for pipeline tests only)."""
import io, sys, os, subprocess, tempfile
import numpy as np, cv2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from omr.generator import make_answer_sheet
from omr import layout as L

def render(exam, info, page, dpi=200):
    pdf = make_answer_sheet(exam, info)
    d = tempfile.mkdtemp(); open(d + '/a.pdf', 'wb').write(pdf)
    subprocess.run(['pdftoppm', '-r', str(dpi), '-png', '-f', str(page), '-l', str(page), d + '/a.pdf', d + '/p'], check=True)
    f = [x for x in os.listdir(d) if x.endswith('.png')][0]
    return cv2.imread(d + '/' + f)

def sc(dpi): return dpi / 72.0

def px(x, y, dpi=200): return int(x * sc(dpi)), int((L.PAGE_H - y) * sc(dpi))

def fill_bubbles(img, exam, page, answers, dpi=200, level=95, rng=None):
    """answers: {item_no: 'A'} (or 'T'/'F' for True-or-False items; several letters = multi mark)."""
    rng = rng or np.random.default_rng(0)
    lay = L.page_layout(L.item_labels(exam), page)
    for it in lay['items']:
        a = answers.get(it['n'])
        if not a: continue
        for ch in a:
            bx, by = it['bubbles'][it['labels'].index(ch)]
            x, y = px(bx, by, dpi); r = int(lay['r'] * sc(dpi) * rng.uniform(.8, 1.0))
            ov = img.copy(); cv2.circle(ov, (x + int(rng.integers(-2, 3)), y + int(rng.integers(-2, 3))), r, (level,) * 3, -1)
            img[:] = cv2.addWeighted(ov, .9, img, .1, 0)
    return img

def fill_id(img, digits, dpi=200, rng=None, extra=None, light=()):
    """Shade the Student-ID bubbles. digits: six ints (None = leave the row blank).
    extra: {row: digit} shades a SECOND bubble in that row (double mark). light: rows shaded too faintly."""
    rng = rng or np.random.default_rng(1)
    bub = L.id_bubbles()
    todo = [(i, d) for i, d in enumerate(digits) if d is not None] + list((extra or {}).items())
    for i, d in todo:
        bx, by = bub[i][d]; x, y = px(bx, by, dpi); r = int(L.ID_R * sc(dpi) * rng.uniform(.85, 1.0))
        lvl = 225 if i in light else 95
        ov = img.copy(); cv2.circle(ov, (x + int(rng.integers(-2, 3)), y + int(rng.integers(-2, 3))), r, (lvl,) * 3, -1)
        img[:] = cv2.addWeighted(ov, .9, img, .1, 0)
    return img

def blank_id_grid(img, dpi=200):
    """Simulates an OLD sheet (no ID bubble grid) by whiting out the ID block."""
    gx, gy, gw, gh = L.ID_GRID; x0, y1 = px(gx, gy, dpi); x1, y0 = px(gx + gw, gy + gh, dpi)
    img[y0:y1, x0:x1] = 255
    return img

def phone_photo(img, angle=4, persp=.04, blur=1.2, noise=4, dark=1.0, grad=.25, seed=0, size=(1500, 2000)):
    rng = np.random.default_rng(seed)
    h, w = img.shape[:2]
    canvas_w, canvas_h = size
    sh = min(canvas_w * .86 / w, canvas_h * .86 / h)
    sm = cv2.resize(img, None, fx=sh, fy=sh, interpolation=cv2.INTER_AREA)
    sh_, sw_ = sm.shape[:2]
    bg = np.full((canvas_h, canvas_w, 3), (60, 90, 120), np.uint8)
    ox, oy = (canvas_w - sw_) // 2, (canvas_h - sh_) // 2
    bg[oy:oy + sh_, ox:ox + sw_] = sm
    src = np.float32([[ox, oy], [ox + sw_, oy], [ox + sw_, oy + sh_], [ox, oy + sh_]])
    j = persp * canvas_w
    dst = src + rng.uniform(-j, j, src.shape).astype(np.float32)
    M = cv2.getPerspectiveTransform(src, dst); out = cv2.warpPerspective(bg, M, (canvas_w, canvas_h), borderValue=(60, 90, 120))
    R = cv2.getRotationMatrix2D((canvas_w / 2, canvas_h / 2), angle, 1); out = cv2.warpAffine(out, R, (canvas_w, canvas_h), borderValue=(60, 90, 120))
    gx = np.linspace(1 - grad, 1, canvas_w)[None, :, None]; out = (out * gx * dark).astype(np.float32)
    out = cv2.GaussianBlur(out, (0, 0), blur) + rng.normal(0, noise, out.shape)
    return np.clip(out, 0, 255).astype(np.uint8)

def to_jpeg(img, q=85): return cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, q])[1].tobytes()
