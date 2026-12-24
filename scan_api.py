"""Live-camera scanner endpoints. Nothing is saved to results until the teacher confirms (POST .../save)."""
import os, json, uuid, re
from datetime import datetime
import cv2
from flask import request, jsonify, render_template, send_file, abort, current_app
from access import assignment_allows, can_see_student, enrolled_in
from omr import layout as L
from omr.scanner import process_page, compose_id, marked_image
from omr import idmatch
from omr.grader import grade_answers
from omr.grading import cfg, grade_for, remarks_for

AUTO_VERIFY_CLEAN_ID = True   # all six ID rows shaded clearly + exact student of the class -> no extra confirm click


def register(app, D):
    db, roles, cu, active_assignment, visible_exams, ID_RE, exam_or_404 = (D[k] for k in ('db', 'roles', 'current_user', 'active_assignment', 'visible_exams', 'ID_RE', '_exam_or_404'))

    def audit(token, exam_id, event, detail=''):
        db().execute('INSERT INTO scan_audit(token,teacher_id,exam_id,event,detail,created_at) VALUES(?,?,?,?,?,?)', (token, cu()['id'], exam_id, event, str(detail)[:500], datetime.now().isoformat()))

    def get_draft(token):
        d = db().execute('SELECT * FROM scan_drafts WHERE token=? AND teacher_id=?', (token, cu()['id'])).fetchone()
        if not d or d['status'] != 'open': abort(404)
        e = db().execute('SELECT * FROM exams WHERE id=?', (d['exam_id'],)).fetchone()
        return d, e

    def folder(token):
        p = os.path.join(current_app.config['SCAN_FOLDER'], re.sub(r'[^a-f0-9-]', '', token)); os.makedirs(p, exist_ok=True); return p

    def find_student(code, exam):
        """Exact match only; student must be approved, in the exam's course/year/set and inside this teacher's assignment."""
        u = cu(); s = db().execute('SELECT * FROM students WHERE student_code=?', (code,)).fetchone()
        if not s or s['course_id'] != exam['course_id']: return None
        if not enrolled_in(db(), s, exam['course_id'], exam['year_level'], exam['class_set'], exam['subject'], exam['subject_code']): return None   # regular member OR irregular student added to this subject
        return s if can_see_student(db(), u, s) else None

    def key_of(eid): return [r['correct_answer'] for r in db().execute('SELECT correct_answer FROM answer_keys WHERE exam_id=? ORDER BY item_no', (eid,))]

    def key_complete(e):
        labs = L.item_labels(e); rows = {r['item_no']: r['correct_answer'] for r in db().execute('SELECT item_no,correct_answer FROM answer_keys WHERE exam_id=?', (e['id'],))}
        return len(rows) == len(labs) and all((rows.get(i + 1) or '') and rows.get(i + 1) in labs[i] for i in range(len(labs)))

    def clean_answers(raw, e):
        """Keep only letters that are valid for that item (A-E for multiple choice, T/F for true-or-false)."""
        labs = L.item_labels(e); raw = list(raw or [])[:len(labs)]
        return [a if isinstance(a, str) and a and a in labs[i] else '' for i, a in enumerate(raw)] + [''] * (len(labs) - len(raw))

    def merged_items(d, e):
        pages = json.loads(d['pages_json'] or '{}'); items = {}
        for p in pages.values():
            for it in p['answers']: items[it['n']] = it
        return pages, [items.get(i) for i in range(1, e['item_count'] + 1)]

    def roster(exam):
        """(code, name) of every student this teacher may scan for this exam (same rules as find_student)."""
        u = cu(); out = []
        for s in db().execute('SELECT * FROM students WHERE course_id=?', (exam['course_id'],)):
            if not enrolled_in(db(), s, exam['course_id'], exam['year_level'], exam['class_set'], exam['subject'], exam['subject_code']): continue
            if s['student_code'] and can_see_student(db(), u, s): out.append((s['student_code'], s['full_name']))
        return out

    def resolve_id(page, exam):
        """Student ID of one scanned page, read from the six shaded rows. Returns (code, how, candidates).
        how = 'bubbles'    all six rows clearly shaded and the ID is a real student of this class (exact, no guessing)
              'class-list' some rows were blank / multiple / faint and exactly one student of the class fits the clear rows (teacher confirms)
              'read'       anything else (complete ID of nobody in this class, or unreadable rows)"""
        raw = compose_id(page.get('id_digits') or [])
        cands, auto = idmatch.rank(page.get('id_rows'), roster(exam))
        if raw and find_student(raw, exam): return raw, 'bubbles', cands
        if auto: return auto, 'class-list', cands
        return raw, 'read', cands

    def summary(d, e):
        pages, items = merged_items(d, e); total_pages = L.page_count(e['item_count'])
        s = db().execute('SELECT * FROM students WHERE id=?', (d['verified_student_id'],)).fetchone() if d['verified_student_id'] else None
        det_student = find_student(d['detected_id'], e) if d['detected_id'] else None
        ex = db().execute('SELECT * FROM results WHERE exam_id=? AND student_id=?', (e['id'], s['id'])).fetchone() if s else None
        first = pages.get('1') or next(iter(pages.values()), None)
        id_state = 'none' if not pages else ('verified' if d['id_confirmed'] else ('matched' if det_student else ('unmatched' if d['detected_id'] else 'incomplete')))
        flagged = [it['n'] for it in items if it and it['status'] in ('multi', 'uncertain')]
        ans = [it['ans'] if it and it['status'] == 'ok' else '' for it in items]
        g_ = grade_answers(ans, key_of(e['id'])) if len(pages) == total_pages else None
        return {'token': d['token'], 'exam': {'id': e['id'], 'subject': e['subject'], 'type': e['exam_type'], 'items': e['item_count'], 'pages': total_pages,
                                              'year': e['year_level'], 'set': e['class_set']},
                'pages': [{'page': p, 'scanned': str(p) in pages, 'warnings': pages[str(p)]['warnings'] if str(p) in pages else [],
                           'quality': pages[str(p)]['quality'] if str(p) in pages else None, 'marks': pages[str(p)].get('marks', 4) if str(p) in pages else None,
                           'orig': f'/scan/img/{d["token"]}/p{p}_orig.jpg' if str(p) in pages else None, 'clean': f'/scan/img/{d["token"]}/p{p}_clean.jpg' if str(p) in pages else None,
                           'header': f'/scan/img/{d["token"]}/p{p}_header.jpg' if str(p) in pages else None, 'idimg': f'/scan/img/{d["token"]}/p{p}_id.jpg' if str(p) in pages else None} for p in range(1, total_pages + 1)],
                'complete': len(pages) == total_pages, 'id_state': id_state, 'id_candidates': (resolve_id(first, e)[2] if first and not d['id_confirmed'] else []), 'id_how': (first or {}).get('id_how'), 'detected_id': d['detected_id'], 'id_digits': first['id_digits'] if first else None, 'id_rows': [{'status': r['status'], 'digit': r['digit']} for r in (first or {}).get('id_rows', [])] if first else None, 'id_grid_ok': (first or {}).get('id_grid_ok', True), 'id_auto': bool(d['id_confirmed'] and not d['id_corrected'] and d['verified_code'] == d['detected_id'] and (first or {}).get('id_how') == 'bubbles'),
                'detected_student': ({'name': det_student['full_name'], 'code': det_student['student_code'], 'year': det_student['year_level'], 'set': det_student['class_set']} if det_student else None),
                'student': ({'name': s['full_name'], 'code': s['student_code'], 'year': s['year_level'], 'set': s['class_set'], 'course': db().execute('SELECT name FROM courses WHERE id=?', (s['course_id'],)).fetchone()['name']} if s and d['id_confirmed'] else None),
                'id_corrected': bool(d['id_corrected']), 'id_conflict': pages_id_conflict(pages), 'items': [it and {'n': it['n'], 'ans': it['ans'], 'status': it['status'], 'marks': it['marks'] + ('+' + it['faint'] if it['faint'] else ''), 'letters': it.get('letters') or 'ABCDE'} for it in items],
                'flagged': flagged, 'grade': g_, 'existing': ({'score': ex['score'], 'total': ex['total_items'], 'percentage': ex['percentage'], 'date': (ex['created_at'] or '')[:16], 'published': bool(db().execute("SELECT 1 FROM grade_records WHERE exam_id=? AND student_id=? AND status='published'", (e['id'], ex['student_id'])).fetchone())} if ex else None)}

    def pages_id_conflict(pages):
        codes = {p.get('id_code') or compose_id(p['id_digits']) for p in pages.values() if (p.get('id_code') or compose_id(p['id_digits']))}
        return len(codes) > 1

    @app.route('/scan')
    @roles('teacher')
    def scan():
        a = active_assignment(); rows = visible_exams(cu(), a)
        return render_template('scan_pick.html', exams=rows)

    @app.route('/scan/<int:eid>')
    @roles('teacher')
    def scanner(eid):
        e = exam_or_404(eid)
        if not assignment_allows(active_assignment(), e['course_id'], e['year_level'], e['subject'], e['class_set']): abort(404)
        if not key_complete(e): abort(400, 'Answer key is incomplete. Open the exam and complete every answer first.')
        return render_template('scanner.html', exam=e, pages=L.page_count(e['item_count']))

    @app.route('/scan/api/start', methods=['POST'])
    @roles('teacher')
    def scan_start():
        eid = (request.get_json(silent=True) or {}).get('exam_id')
        e = db().execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone()
        if not e or not assignment_allows(active_assignment(), e['course_id'], e['year_level'], e['subject'], e['class_set']): return jsonify(error='Examination not available in your assignment.'), 404
        token = str(uuid.uuid4()); now = datetime.now().isoformat()
        db().execute('INSERT INTO scan_drafts(token,teacher_id,exam_id,created_at,updated_at) VALUES(?,?,?,?,?)', (token, cu()['id'], e['id'], now, now)); db().commit()
        audit(token, e['id'], 'start'); db().commit()
        d, e = get_draft(token); return jsonify(summary(d, e))

    @app.route('/scan/api/<token>', methods=['GET'])
    @roles('teacher')
    def scan_get(token):
        d, e = get_draft(token); return jsonify(summary(d, e))

    @app.route('/scan/api/<token>/page', methods=['POST'])
    @roles('teacher')
    def scan_page(token):
        d, e = get_draft(token); f = request.files.get('image')
        if not f: return jsonify(error='No picture received.'), 400
        raw = f.read()
        total_pages = L.page_count(e['item_count'])
        r = process_page(raw, L.item_labels(e), total_pages)
        if not r['ok']:
            audit(token, e['id'], 'rejected', r['error']); db().commit()
            return jsonify(error=r['error'], quality=r.get('quality')), 422
        fol = folder(token); p = r['page']
        orig = r['original']; m = max(orig.shape[:2])
        if m > 1600: orig = cv2.resize(orig, None, fx=1600 / m, fy=1600 / m, interpolation=cv2.INTER_AREA)
        cv2.imwrite(os.path.join(fol, f'p{p}_orig.jpg'), orig, [cv2.IMWRITE_JPEG_QUALITY, 82])
        cv2.imwrite(os.path.join(fol, f'p{p}_clean.jpg'), r['cleaned'], [cv2.IMWRITE_JPEG_QUALITY, 85])
        cv2.imwrite(os.path.join(fol, f'p{p}_header.jpg'), r['header'], [cv2.IMWRITE_JPEG_QUALITY, 85])
        cv2.imwrite(os.path.join(fol, f'p{p}_id.jpg'), r['idcrop'], [cv2.IMWRITE_JPEG_QUALITY, 92])
        pages = json.loads(d['pages_json'] or '{}')
        rows = r['id_rows']
        pages[str(p)] = {'answers': r['answers'], 'id_digits': r['id_digits'], 'id_rows': rows, 'id_grid_ok': r['id_grid_ok'], 'id_conf': [1.0 if x['status'] == 'ok' else 0.0 for x in rows], 'quality': r['quality'], 'warnings': r['warnings'], 'marks': r.get('marks', 4)}
        code, how, _c = resolve_id(pages[str(p)], e); pages[str(p)]['id_code'] = code; pages[str(p)]['id_how'] = how
        # identity: prefer a page whose six rows were all clearly shaded and match a real student; otherwise the first page that yields an ID.
        det = None
        for exact_only in (True, False):
            for k in sorted(pages, key=int):
                c = pages[k].get('id_code') or compose_id(pages[k]['id_digits'])
                if c and (not exact_only or pages[k].get('id_how') == 'bubbles'): det = c; break
            if det: break
        db().execute('UPDATE scan_drafts SET pages_json=?, detected_id=?, id_conf=?, updated_at=? WHERE token=?', (json.dumps(pages), det, json.dumps(pages[str(p)]['id_conf']), datetime.now().isoformat(), token))
        # No second check needed when every row is clearly shaded and the ID belongs to a student of this class: verify it automatically.
        # (Unclear rows, unknown IDs and teacher-entered IDs still go through the manual confirm / Edit Student ID path.)
        if AUTO_VERIFY_CLEAN_ID and det and not d['id_confirmed'] and not d['verified_student_id'] and any(v.get('id_how') == 'bubbles' and v.get('id_code') == det for v in pages.values()):
            st_ = find_student(det, e)
            if st_:
                db().execute('UPDATE scan_drafts SET verified_student_id=?,verified_code=?,id_confirmed=1,id_corrected=0 WHERE token=?', (st_['id'], st_['student_code'], token))
                audit(token, e['id'], 'id_auto_verified', det)
        audit(token, e['id'], 'page_captured', f'page {p}; id={det}'); db().commit()
        d, e = get_draft(token); out = summary(d, e); out['captured_page'] = p
        if d['id_confirmed'] and det and det != d['verified_code'] and not d['id_corrected']:
            out['warnings'] = ['The ID written on this page differs from the verified student. Check that all pages belong to the same student.']
        return jsonify(out)

    @app.route('/scan/api/<token>/retake', methods=['POST'])
    @roles('teacher')
    def scan_retake(token):
        d, e = get_draft(token); p = str((request.get_json(silent=True) or {}).get('page'))
        pages = json.loads(d['pages_json'] or '{}'); pages.pop(p, None)
        db().execute('UPDATE scan_drafts SET pages_json=?,updated_at=? WHERE token=?', (json.dumps(pages), datetime.now().isoformat(), token)); audit(token, e['id'], 'page_removed', p); db().commit()
        d, e = get_draft(token); return jsonify(summary(d, e))

    @app.route('/scan/api/<token>/id', methods=['POST'])
    @roles('teacher')
    def scan_id(token):
        """Edit Student ID: validate COL-00-0000, exact DB match inside this assignment, then store as the verified identity of THIS scan only."""
        d, e = get_draft(token); code = ((request.get_json(silent=True) or {}).get('student_id') or '').strip().upper()
        if not ID_RE.fullmatch(code): return jsonify(error='Invalid format. Use COL-00-0000.'), 422
        s = find_student(code, e)
        if not s:
            audit(token, e['id'], 'id_not_found', code); db().commit()
            return jsonify(error=f'No student with ID {code} was found in this examination\'s class. Check the ID and try again.'), 404
        corrected = 1 if code != (d['detected_id'] or '') else 0
        db().execute('UPDATE scan_drafts SET verified_student_id=?,verified_code=?,id_corrected=?,id_confirmed=0,updated_at=? WHERE token=?', (s['id'], code, corrected, datetime.now().isoformat(), token))
        audit(token, e['id'], 'id_corrected' if corrected else 'id_entered', f'detected={d["detected_id"]} entered={code}'); db().commit()
        return jsonify(candidate={'name': s['full_name'], 'code': s['student_code'], 'year': s['year_level'], 'set': s['class_set']}, corrected=bool(corrected))

    @app.route('/scan/api/<token>/confirm-id', methods=['POST'])
    @roles('teacher')
    def scan_confirm_id(token):
        d, e = get_draft(token)
        if d['verified_student_id'] and d['verified_code']:     # manual entry already validated -> teacher confirms it
            sid = d['verified_student_id']; code = d['verified_code']
        else:
            s = find_student(d['detected_id'], e) if d['detected_id'] else None
            if not s: return jsonify(error='The detected ID does not match a student. Use Edit Student ID.'), 422
            sid, code = s['id'], s['student_code']
        db().execute('UPDATE scan_drafts SET verified_student_id=?,verified_code=?,id_confirmed=1,updated_at=? WHERE token=?', (sid, code, datetime.now().isoformat(), token))
        audit(token, e['id'], 'id_confirmed', code); db().commit()
        d, e = get_draft(token); return jsonify(summary(d, e))

    @app.route('/scan/api/<token>/grade', methods=['POST'])
    @roles('teacher')
    def scan_grade(token):
        d, e = get_draft(token); ans = (request.get_json(silent=True) or {}).get('answers') or []
        ans = clean_answers(ans, e)
        g_ = grade_answers(ans, key_of(e['id'])); c = cfg(db(), e['course_id']); kind = e['exam_type'] or 'Quiz'; gr = grade_for(g_['score'], g_['total'], c, kind); g_['grade'] = gr; g_['remarks'] = remarks_for(gr, c, kind)
        key = key_of(e['id']); g_['result'] = ['right' if a and i < len(key) and a == key[i] else ('wrong' if a else '') for i, a in enumerate(ans)]   # per item, for the green / red colours
        return jsonify(g_)

    @app.route('/scan/api/<token>/marked/<int:page>', methods=['POST'])
    @roles('teacher')
    def scan_marked(token, page):
        """The cleaned page with every chosen bubble circled green (correct) or red (wrong), using the answers on the teacher's screen."""
        d, e = get_draft(token)
        if not 1 <= page <= L.page_count(e['item_count']): abort(404)
        path = os.path.join(folder(token), f'p{page}_clean.jpg')
        if not os.path.exists(path): abort(404)
        ans = clean_answers((request.get_json(silent=True) or {}).get('answers'), e)
        out = marked_image(cv2.imread(path), L.item_labels(e), page, ans, key_of(e['id']))
        ok, buf = cv2.imencode('.jpg', out, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok: abort(500)
        r = current_app.response_class(buf.tobytes(), mimetype='image/jpeg'); r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/scan/api/<token>/save', methods=['POST'])
    @roles('teacher')
    def scan_save(token):
        d, e = get_draft(token); body = request.get_json(silent=True) or {}; conn = db()
        pages, items = merged_items(d, e)
        if len(pages) != L.page_count(e['item_count']): return jsonify(error='Not all pages were scanned. Scan the missing page(s) first.'), 409
        if not d['id_confirmed'] or not d['verified_student_id']: return jsonify(error='Verify the student identity before saving.'), 409
        if body.get('confirm') is not True: return jsonify(error='Teacher confirmation is required.'), 409
        ans = clean_answers(body.get('answers'), e)
        if len(body.get('answers') or []) != e['item_count']: return jsonify(error='Answer list does not match the number of items.'), 400
        ack = {int(x) for x in body.get('ack', []) if str(x).isdigit()}
        unresolved = [it['n'] for it in items if it['status'] in ('multi', 'uncertain') and it['n'] not in ack]
        if unresolved: return jsonify(error='Review these uncertain / multiple-mark items first: ' + ', '.join(map(str, unresolved[:15])), unresolved=unresolved), 409
        s = conn.execute('SELECT * FROM students WHERE id=?', (d['verified_student_id'],)).fetchone()
        if not s or not find_student(s['student_code'], e): return jsonify(error='Student is no longer available in your assignment.'), 403
        old = conn.execute('SELECT * FROM results WHERE exam_id=? AND student_id=?', (e['id'], s['id'])).fetchone()
        pub = conn.execute("SELECT 1 FROM grade_records WHERE exam_id=? AND student_id=? AND status='published'", (e['id'], s['id'])).fetchone() if old else None
        if old and (body.get('replace') is not True or (pub and body.get('ack_published') is not True)):
            return jsonify(error='A result already exists for this student and examination.', duplicate={'score': old['score'], 'total': old['total_items'], 'percentage': old['percentage'], 'date': (old['created_at'] or '')[:16], 'published': bool(pub)}), 409
        key = key_of(e['id']); g_ = grade_answers(ans, key); c = cfg(conn, e['course_id']); kind = e['exam_type'] or 'Quiz'; gr = grade_for(g_['score'], g_['total'], c, kind); rem = remarks_for(gr, c, kind); now = datetime.now().isoformat()
        payload = json.dumps(ans); pj = json.dumps({k: {'id_digits': v['id_digits'], 'id_conf': v.get('id_conf')} for k, v in pages.items()})
        if old:
            conn.execute('UPDATE results SET score=?,total_items=?,percentage=?,remarks=?,answers_json=?,checked_by=?,created_at=?,verified_student_code=?,id_corrected=?,pages_json=? WHERE id=?',
                         (g_['score'], g_['total'], g_['percentage'], rem, payload, cu()['id'], now, d['verified_code'], d['id_corrected'], pj, old['id'])); rid = old['id']
        else:
            rid = conn.execute('INSERT INTO results(exam_id,student_id,score,total_items,percentage,remarks,answers_json,checked_by,created_at,verified_student_code,id_corrected,pages_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                               (e['id'], s['id'], g_['score'], g_['total'], g_['percentage'], rem, payload, cu()['id'], now, d['verified_code'], d['id_corrected'], pj)).lastrowid
        # mirror into academic records as a DRAFT (teacher publishes separately; students never see drafts)
        rec = conn.execute('SELECT id FROM grade_records WHERE exam_id=? AND student_id=?', (e['id'], s['id'])).fetchone()
        vals = (g_['score'], g_['total'], gr, rem, now)
        if rec: conn.execute("UPDATE grade_records SET earned=?,total=?,computed_grade=?,remarks=?,updated_at=?,status='draft',published_at=NULL,result_id=? WHERE id=?", vals + (rid, rec['id']))
        else: conn.execute('INSERT INTO grade_records(student_id,teacher_id,course_id,year_level,class_set,subject,subject_code,activity_name,activity_type,record_date,earned,total,computed_grade,remarks,status,exam_id,result_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                               (s['id'], cu()['id'], e['course_id'], e['year_level'] or s['year_level'], e['class_set'] if e['class_set'] not in (None, '', 'ALL') else s['class_set'], e['subject'], e['subject_code'], e['subject'], e['exam_type'] or 'Quiz', (e['exam_date'] or now[:10]), g_['score'], g_['total'], gr, rem, 'draft', e['id'], rid, now, now))
        conn.execute("UPDATE scan_drafts SET status='saved',updated_at=? WHERE token=?", (now, token))
        audit(token, e['id'], 'replaced' if old else 'saved', f'student={s["student_code"]} score={g_["score"]}/{g_["total"]} id_corrected={d["id_corrected"]}'); conn.commit()
        return jsonify(ok=True, score=g_['score'], total=g_['total'], percentage=g_['percentage'], student=s['full_name'])

    @app.route('/scan/img/<token>/<name>')
    @roles('teacher')
    def scan_img(token, name):
        d = db().execute('SELECT 1 FROM scan_drafts WHERE token=? AND teacher_id=?', (token, cu()['id'])).fetchone()
        if not d or not re.fullmatch(r'p\d_(orig|clean|header|id)\.jpg', name): abort(404)
        p = os.path.join(folder(token), name)
        if not os.path.exists(p): abort(404)
        return send_file(p, mimetype='image/jpeg', max_age=0)
