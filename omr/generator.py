"""HFCFI dynamic OMR answer-sheet generator (blue/white, no QR, no ID bubbles)."""
import io, os
from reportlab.pdfgen import canvas
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from . import layout as L
from .school_logo import SCHOOL_NAME, logo_bytes

BLUE = colors.HexColor('#0B3D91')
LIGHT = colors.HexColor('#E8F0FB')


def fit_header(text, font, size, max_width):
    while text and pdfmetrics.stringWidth(text, font, size) > max_width:
        text = text[:-1]
    return text


def course_text(info):
    """Course on the sheet: its code (e.g. BSCS). If the course has no code yet, the first letters of its name."""
    code = str(info.get('course_code') or '').strip()
    if code: return code
    name = str(info.get('course') or '').strip()
    skip = {'of', 'in', 'and', 'the', 'for', 'on', 'at'}
    short = ''.join(w[0] for w in name.split() if w.lower() not in skip).upper()
    return short or name


def subject_text(exam, info, width, size=8.5):
    """Subject on the sheet: the name OR the code, never both. The name when it fits in `width`, otherwise only the code."""
    try:
        name = str(exam['subject'] or '').strip(); code = str(exam['subject_code'] or '').strip()
    except (KeyError, IndexError, TypeError):
        return str(info.get('subject') or '')
    if not name: return code or str(info.get('subject') or '')
    if not code: return name
    return name if pdfmetrics.stringWidth(name, 'Helvetica', size) <= width else code


def draw_fit(c, text, x, y, maxw, size=8.5, min_size=6.5):
    """Draw text on the line at y: shrink the font to fit; if still too long, wrap to two lines (second one below)."""
    text = str(text or '').strip()
    font = 'Helvetica'
    while size > min_size and pdfmetrics.stringWidth(text, font, size) > maxw:
        size -= .25
    c.setFont(font, size)
    if pdfmetrics.stringWidth(text, font, size) <= maxw:
        c.drawString(x, y, text); return
    words, l1 = text.split(), ''
    while words and pdfmetrics.stringWidth((l1 + ' ' + words[0]).strip(), font, size) <= maxw:
        l1 = (l1 + ' ' + words.pop(0)).strip()
    if not l1:                                              # a single very long word
        l1, words = fit_header(text, font, size, maxw), []
    l2 = fit_header(' '.join(words), font, size, maxw)
    c.drawString(x, y + 2.6, l1); c.drawString(x, y - 4.6, l2)


def _page(c, exam, info, page, pages):
    W, H = L.PAGE_W, L.PAGE_H
    c.setFillColor(colors.black)
    for key, (cx, cy, s) in L.MARKS.items():
        c.rect(cx - s / 2, cy - s / 2, s, s, fill=1, stroke=0)
    x, y, w, h = L.HEADER_BAND
    c.setFillColor(BLUE); c.rect(x, y, w, h, fill=1, stroke=0)
    c.setFillColor(colors.white)
    # Official school logo: the file in static/images if present, otherwise the built-in copy (never skipped).
    img_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static', 'images')
    logo = None
    for fn in ('hardam-furigay-foundation-logo.png', 'hardam-furigay-foundation-logo.jpg'):
        if os.path.exists(os.path.join(img_dir, fn)): logo = ImageReader(os.path.join(img_dir, fn)); break
    if logo is None: logo = ImageReader(io.BytesIO(logo_bytes()))
    # transparent HD logo (white outline keeps the blue rays visible on the blue band); slightly larger than the band
    c.drawImage(logo, x + 3, y - 2, width=66.6, height=44, preserveAspectRatio=True, anchor='c', mask='auto')
    c.setFont('Helvetica-Bold', 9.2); c.drawString(x + 76, y + 23, SCHOOL_NAME)
    c.setFont('Helvetica', 7.2)
    c.drawString(x + 76, y + 10, 'OMR EXAMINATION ANSWER SHEET')
    c.setFont('Helvetica-Bold', 10); c.drawRightString(x + w - 10, y + 24, f'EX-{exam["id"]:06d}')
    c.setFont('Helvetica', 8); c.drawRightString(x + w - 10, y + 10, f'Page {page} of {pages}')
    # student block
    c.setFillColor(colors.black); c.setStrokeColor(BLUE); c.setLineWidth(.8)
    c.setFont('Helvetica-Bold', 7); c.setFillColor(BLUE)
    c.drawString(56, 774, 'STUDENT NAME')
    c.setStrokeColor(colors.black); c.line(56, 750, 356, 750)
    # Student ID: six horizontal COL positions; each column has digits 0-9 vertically.
    gx, gy, gw, gh = L.ID_GRID
    c.setFillColor(LIGHT); c.setStrokeColor(BLUE); c.setLineWidth(.8); c.roundRect(gx, gy, gw, gh, 3, fill=1, stroke=1)
    c.setFillColor(BLUE); c.setFont('Helvetica-Bold', 7)
    c.drawString(gx + 8, gy + gh - 9, 'STUDENT ID')
    c.setFont('Helvetica', 6)
    c.drawRightString(gx + gw - 6, gy + gh - 9, 'COL-00-0000  ·  shade 1 per column')
    bub = L.id_bubbles()
    c.setFillColor(colors.black); c.setFont('Helvetica-Bold', 5.5)
    for i, col in enumerate(bub):
        bx = col[0][0]
        c.drawCentredString(bx, L.ID_Y0 + 8.0, str(i + 1))
        for digit, (dx, dy) in enumerate(col):
            c.setFont('Helvetica-Bold', 5.8)
            c.drawRightString(dx - L.ID_R - 2.0, dy - 2.0, str(digit))
            c.setStrokeColor(colors.black); c.setLineWidth(.75)
            c.circle(dx, dy, L.ID_R, stroke=1, fill=0)
    def fit(text, font, size, maxw):
        while text and pdfmetrics.stringWidth(text, font, size) > maxw: text = text[:-1]
        return text
    try:
        exam_name = str(exam['exam_name'] or '').strip()
    except (KeyError, IndexError):
        exam_name = ''
    rows = [('COURSE', course_text(info), 56, 104), ('EXAMINATION NAME', exam_name or '-', 168, 116), ('YEAR / SET', info['year_set'], 294, 62)]
    for lab, val, px, mw in rows:
        c.setFont('Helvetica-Bold', 6.5); c.setFillColor(BLUE); c.drawString(px, 734, lab)
        c.setFillColor(colors.black); draw_fit(c, val, px, 724, mw)
    for lab, val, px, mw in [('TYPE', exam['exam_type'] or '-', 56, 75), ('DATE', info['date'], 140, 75), ('SUBJECT', subject_text(exam, info, 135), 225, 135)]:
        c.setFont('Helvetica-Bold', 6.5); c.setFillColor(BLUE); c.drawString(px, 710, lab)
        c.setFont('Helvetica', 8.5); c.setFillColor(colors.black); c.drawString(px, 700, fit(str(val), 'Helvetica', 8.5, mw))
    c.setFont('Helvetica-Oblique', 6.8); c.setFillColor(colors.HexColor('#444444'))
    c.drawString(56, 690, 'Use a dark pencil or pen. Fill ONE bubble per item completely.')
    c.drawString(56, 681.5, 'Erase changes fully. Do not fold or stain; keep all 4 black marks clean.')
    # items: parts (Multiple Choice / True or False) are laid out by omr.layout so the page is always filled evenly
    labels = L.item_labels(exam)
    lay = L.page_layout(labels, page); gap, r = lay['gap'], lay['r']
    roman = ['I', 'II', 'III']
    for k, run in enumerate(lay['runs']):
        if run['title_y'] is not None:
            c.setFillColor(BLUE); c.rect(L.AREA_LEFT, run['title_y'], L.AREA_RIGHT - L.AREA_LEFT, 13, fill=1, stroke=0)
            c.setFillColor(colors.white); c.setFont('Helvetica-Bold', 7.5)
            c.drawString(L.AREA_LEFT + 8, run['title_y'] + 3.8, f"PART {roman[k]} · {L.part_title(run['labels'])} · ITEMS {run['start']}–{run['start'] + run['count'] - 1}")
        c.setFillColor(BLUE); c.setFont('Helvetica-Bold', 6.5)
        for it in lay['items']:
            if it['run'] == k and it['row'] == 0:
                for j, ch in enumerate(run['labels']):
                    c.drawCentredString(it['bubbles'][j][0], run['letters_y'], ch)
    for it in lay['items']:
        blk = lay['runs'][it['run']]['block']
        if it['row'] % 2 == 0:
            c.setFillColor(LIGHT); c.rect(it['label_x'] - 20, it['y'] - gap / 2 + 1, blk + 4, gap - 2, fill=1, stroke=0)
        c.setFillColor(colors.black); c.setFont('Helvetica-Bold', 8); c.drawRightString(it['label_x'], it['y'] - 2.8, str(it['n']))
        c.setStrokeColor(colors.black); c.setLineWidth(.8)
        for (bx, by) in it['bubbles']:
            c.circle(bx, by, r, stroke=1, fill=0)
    # page indicator + footer
    c.setFont('Helvetica-Bold', 6.5); c.setFillColor(BLUE); c.drawString(L.page_boxes(pages)[0][0] - 30, 42, 'PAGE')
    c.setStrokeColor(colors.black); c.setLineWidth(.8)
    for i, (bx, by, bw, bh) in enumerate(L.page_boxes(pages), 1):
        c.rect(bx, by, bw, bh, fill=1 if i == page else 0, stroke=1)
    c.setFont('Helvetica', 6.5); c.setFillColor(colors.HexColor('#444444'))
    c.drawCentredString(W / 2, 62, f'EX-{exam["id"]:06d} | {subject_text(exam, info, 190, 6.5)[:40]} | {exam["item_count"]} items | {L.describe(exam)} | Page {page}/{pages}')
    c.drawCentredString(W / 2, 28, f'{SCHOOL_NAME} | OMR EXAMINATION CHECKING SYSTEM')


def make_answer_sheet(exam, info):
    """exam: row/dict (id,title,exam_type,item_count). info: course, year_set, subject, date."""
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=(L.PAGE_W, L.PAGE_H))
    pages = L.page_count(exam['item_count'])
    for p in range(1, pages + 1):
        _page(c, exam, info, p, pages)
        c.showPage()
    c.save()
    return out.getvalue()
