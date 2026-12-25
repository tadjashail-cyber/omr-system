"""Export helpers shared by every "Export" / "Save a copy" button.

Laptop  -> Excel (.xlsx)
Phone   -> PDF

A "sheet" is (title, head, rows, widths): the same data goes to either format.
"""
import io
import re
from datetime import datetime

_PHONE_RE = re.compile(r'Android|iPhone|iPad|iPod|Mobile', re.I)


def wants_pdf(request):
    """?fmt=pdf / ?fmt=xlsx wins (the page sets it from the device). Without it, decide from the browser's User-Agent."""
    fmt = (request.values.get('fmt') or '').lower()
    if fmt in ('pdf', 'xlsx'):
        return fmt == 'pdf'
    return bool(_PHONE_RE.search(request.headers.get('User-Agent', '')))


def xlsx_bytes(sheets):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    wb.remove(wb.active)
    used = set()
    for title, head, rows, widths in sheets:
        name = re.sub(r'[\[\]\*\?/\\:]', ' ', title)[:31] or 'Sheet'
        while name in used:
            name = (name[:28] + '_' + str(len(used)))[:31]
        used.add(name)
        ws = wb.create_sheet(name)
        ws.append(head)
        for cell in ws[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='0B3D91')
        for r in rows:
            ws.append(list(r))
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == 'f': cell.data_type = 's'      # typed text such as =1+1 must never run as a formula
        for i, w in enumerate(widths or ()):
            ws.column_dimensions[chr(65 + i)].width = w
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _txt(v):
    s = '' if v is None else str(v)
    return s.encode('cp1252', 'replace').decode('cp1252')   # the built-in PDF fonts only know Western characters


def pdf_bytes(title, sheets, subtitle=''):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
    st = getSampleStyleSheet()
    cell = ParagraphStyle('c', parent=st['Normal'], fontSize=7, leading=8.5)
    hcell = ParagraphStyle('h', parent=cell, textColor=colors.white, fontName='Helvetica-Bold')
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=10 * mm, rightMargin=10 * mm, topMargin=12 * mm, bottomMargin=12 * mm, title=_txt(title))
    page_w = landscape(A4)[0] - 20 * mm
    story = [Paragraph(_txt(title), st['Title']),
             Paragraph(_txt(subtitle or 'Saved ' + datetime.now().strftime('%Y-%m-%d %H:%M')), st['Normal']), Spacer(1, 6)]
    for n, (sheet_title, head, rows, widths) in enumerate(sheets):
        if n:
            story.append(PageBreak())
        story.append(Paragraph(_txt(sheet_title), st['Heading2']))
        if not rows:
            story.append(Paragraph('No records.', st['Normal']))
            continue
        data = [[Paragraph(_txt(h), hcell) for h in head]] + [[Paragraph(_txt(c), cell) for c in r] for r in rows]
        w = list(widths or [10] * len(head))
        k = page_w / float(sum(w))
        t = Table(data, colWidths=[x * k for x in w], repeatRows=1)
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0B3D91')),
                               ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F1F5FB')]),
                               ('GRID', (0, 0), (-1, -1), 0.25, colors.HexColor('#C5CEDD')), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                               ('LEFTPADDING', (0, 0), (-1, -1), 3), ('RIGHTPADDING', (0, 0), (-1, -1), 3)]))
        story.append(t)

    def footer(canvas, d):
        canvas.saveState(); canvas.setFont('Helvetica', 7)
        canvas.drawRightString(landscape(A4)[0] - 10 * mm, 7 * mm, 'HFCFI OMR  -  page %d' % d.page)
        canvas.restoreState()
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def make_file(request, title, sheets, filename):
    """Returns (bytes, mimetype, download_name) in the format that fits the device."""
    base = re.sub(r'[^A-Za-z0-9_\-]+', '_', filename).strip('_') or 'HFCFI_Export'
    if wants_pdf(request):
        return pdf_bytes(title, sheets), 'application/pdf', base + '.pdf'
    return xlsx_bytes(sheets), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', base + '.xlsx'
