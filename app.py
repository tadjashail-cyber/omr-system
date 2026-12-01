import os, io, re, json, secrets
from datetime import datetime
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file, abort, g, jsonify, Response
from markupsafe import Markup
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from models import init_db, get_db, IntegrityError, Error as DBError
from access import *
from omr.generator import make_answer_sheet
from omr.grading import cfg, grade_for, remarks_for, subject_grade
from omr import layout as LAYOUT

BASE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
if os.environ.get('RENDER'): app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)   # Render sits behind a proxy


def _secret():
    if os.environ.get('OMR_SECRET_KEY'): return os.environ['OMR_SECRET_KEY']
    if os.environ.get('RENDER'):
        raise RuntimeError('OMR_SECRET_KEY is not set. Add it in Render > Environment, otherwise everyone is logged out on every restart.')
    p = os.path.join(BASE, 'database', 'secret.key')        # local use only: persistent random key (never a shared default)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if not os.path.exists(p):
        with open(p, 'w') as f: f.write(secrets.token_hex(32))
    return open(p).read().strip()


app.secret_key = _secret()
app.jinja_env.globals['describe_exam'] = lambda e: LAYOUT.describe(e)
app.config.update(MAX_CONTENT_LENGTH=16 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  SESSION_COOKIE_SECURE=os.environ.get('OMR_HTTPS') == '1', SCAN_FOLDER=os.path.join(BASE, 'uploads', 'scans'))
os.makedirs(app.config['SCAN_FOLDER'], exist_ok=True)
init_db()
ID_RE = re.compile(r'^COL-\d{2}-\d{4}$')
ROLE_LABEL = {'admin': 'Admin', 'teacher': 'Teacher'}


def db():
    if 'database' not in g: g.database = get_db()
    return g.database


@app.teardown_appcontext
def close_db(error=None):
    conn = g.pop('database', None)
    if conn is not None: conn.close()


def current_user():
    if 'user_id' not in session: return None
    if not hasattr(g, '_user'):
        g._user = db().execute("SELECT users.*, courses.name AS course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE users.id=? AND users.status='approved'", (session['user_id'],)).fetchone()
    return g._user


def active_assignment():
    u = current_user()
    if not u or u['role'] != 'teacher' or not session.get('assignment_id'): return None
    return db().execute('SELECT * FROM teacher_assignments WHERE id=? AND teacher_id=?', (session['assignment_id'], u['id'])).fetchone()


def login_required(fn):
    @wraps(fn)
    def w(*a, **kw):
        u = current_user()
        if not u or u['role'] not in ('admin', 'teacher'):
            session.clear()
            return redirect(url_for('login'))
        return fn(*a, **kw)
    return w


def roles(*allowed, need_assignment=True):
    def deco(fn):
        @wraps(fn)
        def w(*a, **kw):
            u = current_user()
            if not u:
                if request.path.startswith('/scan/api'): return jsonify(error='Session expired. Please log in again.'), 401
                return redirect(url_for('login'))
            if u['role'] not in ('admin', 'teacher') or u['role'] not in allowed: abort(403)
            if u['role'] == 'teacher' and need_assignment and not active_assignment():
                return redirect(url_for('select_assignment'))
            return fn(*a, **kw)
        return w
    return deco


# ---- CSRF (all POSTs) ------------------------------------------------------
@app.before_request
def csrf_protect():
    if request.method == 'POST':
        tok = session.get('_csrf')
        sent = request.form.get('_csrf') or request.headers.get('X-CSRF-Token')
        if not tok or not sent or not secrets.compare_digest(tok, sent): abort(400, 'Invalid or missing CSRF token. Reload the page.')


def csrf():
    session.setdefault('_csrf', secrets.token_hex(16))
    return Markup(f'<input type="hidden" name="_csrf" value="{session["_csrf"]}">')


@app.context_processor
def inject():
    u = current_user()
    return {'me': u, 'now_year': datetime.now().year, 'csrf': csrf, 'csrf_token': lambda: session.setdefault('_csrf', secrets.token_hex(16)),
            'role_label': ROLE_LABEL, 'YEARS': YEARS, 'SETS': SETS, 'ACTIVITY_TYPES': ACTIVITY_TYPES, 'active': active_assignment() if u else None}


@app.after_request
def headers(r):
    r.headers['X-Content-Type-Options'] = 'nosniff'; r.headers['X-Frame-Options'] = 'SAMEORIGIN'
    r.headers['Permissions-Policy'] = 'camera=(self)'
    return r


@app.errorhandler(403)
def e403(e): return render_template('error.html', code=403, msg='You do not have access to this page.'), 403


@app.errorhandler(404)
def e404(e): return render_template('error.html', code=404, msg='Page or record not found.'), 404


@app.errorhandler(400)
def e400(e): return render_template('error.html', code=400, msg=getattr(e, 'description', 'Bad request.')), 400


# ---- auth ------------------------------------------------------------------
@app.route('/')
def home(): return redirect(url_for('dashboard') if current_user() else url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    sel = request.form.get('role', '') if request.method == 'POST' else request.args.get('role', '')
    identity_value = ''; pw_value = ''
    if request.method == 'POST':
        identity_value = request.form.get('identity', '').strip()
        pw_value = request.form.get('password', '')
        if sel not in ('admin', 'teacher'):
            flash('Only Admin and Teacher accounts can access this system.', 'error')
        else:
            roles_to_check = ('admin',) if sel == 'admin' else ('teacher',)
            marks = ','.join('?' for _ in roles_to_check)
            candidates = db().execute(f"SELECT * FROM users WHERE role IN ({marks}) AND lower(email)=lower(?) AND status='approved'", (*roles_to_check, identity_value)).fetchall()
            ok = [u for u in candidates if check_password_hash(u['password_hash'], pw_value)]
            if len(ok) == 1:
                session.clear(); session['user_id'] = ok[0]['id']; session['_csrf'] = secrets.token_hex(16)
                session.pop('assignment_id', None)
                return redirect(url_for('dashboard'))
            flash('Login failed. Check your email and password. Your entries have been kept.', 'error')
    response = app.make_response(render_template('login.html', courses=[], sel=sel, identity_value=identity_value))
    response.headers['Cache-Control'] = 'no-store'
    return response

@app.route('/logout')
def logout(): session.clear(); return redirect(url_for('login'))


@app.route('/select-assignment', methods=['GET', 'POST'])
@roles('teacher', need_assignment=False)
def select_assignment():
    u = current_user(); conn = db()
    if request.method == 'POST':
        year = request.form.get('year_level', '')
        class_set = request.form.get('class_set', '')
        if year not in YEARS or class_set not in SETS:
            flash('Choose a valid year level and class set.', 'error')
        else:
            row = conn.execute("SELECT * FROM teacher_assignments WHERE teacher_id=? AND course_id=? AND year_level=? AND class_set=? AND subject='*'", (u['id'],u['course_id'],year,class_set)).fetchone()
            if not row:
                conn.execute("INSERT OR IGNORE INTO teacher_assignments(teacher_id,course_id,year_level,subject,class_set) VALUES(?,?,?,'*',?)", (u['id'],u['course_id'],year,class_set)); conn.commit()
                row = conn.execute("SELECT * FROM teacher_assignments WHERE teacher_id=? AND course_id=? AND year_level=? AND class_set=? AND subject='*'", (u['id'],u['course_id'],year,class_set)).fetchone()
            session['assignment_id'] = row['id']; return redirect(url_for('dashboard'))
    return render_template('select_assignment.html', rows=[], years=YEARS, sets=SETS)

@app.route('/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    if request.method == 'POST':
        f = request.form; u = current_user()
        if not check_password_hash(u['password_hash'], f.get('current_password', '')): flash('Current password is incorrect.', 'error')
        elif len(f.get('new_password', '')) < 8: flash('New password must be at least 8 characters.', 'error')
        elif f.get('new_password') != f.get('confirm_password'): flash('New passwords do not match.', 'error')
        else:
            db().execute('UPDATE users SET password_hash=? WHERE id=?', (generate_password_hash(f['new_password']), u['id'])); db().commit()
            flash('Password updated.', 'success'); return redirect(url_for('dashboard'))
    return render_template('change_password.html')


@app.route('/change-email', methods=['POST'])
@login_required
def change_email():
    u = current_user(); new = request.form.get('new_email', '').strip().lower()
    if not new or '@' not in new: flash('Enter a valid email address.', 'error')
    elif not check_password_hash(u['password_hash'], request.form.get('email_password', '')): flash('Password confirmation is incorrect.', 'error')
    else:
        try:
            db().execute('UPDATE users SET email=? WHERE id=?', (new, u['id'])); db().commit(); flash('Email updated.', 'success')
        except IntegrityError: flash('That email is already used for the same role and course.', 'error')
    return redirect(url_for('change_password'))


@app.route('/settings', methods=['GET', 'POST'])
@roles('admin')
def system_settings():
    """Official grading method, passing grade, item limit and optional weights by activity type (Admin only)."""
    conn = db()
    if request.method == 'POST':
        f = request.form

        def num(name, label, lo, hi):
            try: v = float(f.get(name, '').strip())
            except ValueError: raise ValueError(f'{label} must be a number.')
            if not lo <= v <= hi: raise ValueError(f'{label} must be between {lo:g} and {hi:g}.')
            return v
        try:
            method = f.get('grading_method', '')
            if method not in ('percentage', 'transmuted'): raise ValueError('Choose a grade computation method.')
            base = num('transmute_base', 'Transmutation base', 0, 99.99)
            passing = num('passing_grade', 'Passing grade', 0, 100)
            mx = int(num('max_items', 'Maximum items per exam', 1, 300))
            weights = {}
            for t in ACTIVITY_TYPES:
                if f.get(f'w_{t}', '').strip():
                    w = num(f'w_{t}', f'Weight for {t}', 0, 100)
                    if w: weights[t] = w
        except ValueError as e:
            flash(str(e), 'error')
        else:
            for k, v in (('grading_method', method), ('transmute_base', f'{base:g}'), ('passing_grade', f'{passing:g}'),
                         ('max_items', str(mx)), ('type_weights', json.dumps(weights))):
                conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (k, v))
            conn.commit()
            flash('Settings saved. New and recalculated grades use these values; grades already saved keep their stored value until they are recalculated.', 'success')
            return redirect(url_for('system_settings'))
    return render_template('settings.html', c=cfg(conn), max_items=int(setting(conn, 'max_items', 300)))


@app.route('/backup/download', methods=['POST'])
@roles('admin')
def download_backup():
    """Admin only: download a copy of this course's data (JSON) to keep on your own computer."""
    u = current_user(); conn = db(); cid = u['course_id']
    queries = (
        ('courses', 'SELECT * FROM courses WHERE id=?'),
        ('users', 'SELECT * FROM users WHERE course_id=? ORDER BY id'),
        ('students', 'SELECT * FROM students WHERE course_id=? ORDER BY id'),
        ('exams', 'SELECT * FROM exams WHERE course_id=? ORDER BY id'),
        ('answer_keys', 'SELECT * FROM answer_keys WHERE exam_id IN (SELECT id FROM exams WHERE course_id=?) ORDER BY id'),
        ('results', 'SELECT * FROM results WHERE exam_id IN (SELECT id FROM exams WHERE course_id=?) ORDER BY id'),
        ('grade_records', 'SELECT * FROM grade_records WHERE course_id=? ORDER BY id'),
        ('admin_scopes', 'SELECT * FROM admin_scopes WHERE user_id IN (SELECT id FROM users WHERE course_id=?) ORDER BY id'),
        ('teacher_assignments', 'SELECT * FROM teacher_assignments WHERE course_id=? ORDER BY id'),
    )
    data = {'_meta': {'system': 'HFCFI OMR', 'created': datetime.now().isoformat(timespec='seconds'), 'course_id': cid}}
    for name, sql in queries:
        data[name] = [dict(r) for r in conn.execute(sql, (cid,)).fetchall()]
    data['settings'] = [dict(r) for r in conn.execute('SELECT * FROM settings ORDER BY key').fetchall()]
    body = json.dumps(data, ensure_ascii=False, indent=1, default=str)
    fname = 'omr-backup-%s.json' % datetime.now().strftime('%Y%m%d-%H%M')
    return Response(body, mimetype='application/json', headers={'Content-Disposition': 'attachment; filename=' + fname, 'Cache-Control': 'no-store'})


@app.route('/course/rename', methods=['POST'])
@roles('admin')
def rename_course():
    """Admin can rename their own course. Everything references course_id, so the new name shows everywhere automatically. There is intentionally no delete."""
    u = current_user(); conn = db(); name = ' '.join(request.form.get('course_name', '').split())
    cur = conn.execute('SELECT name FROM courses WHERE id=?', (u['course_id'],)).fetchone()
    if not cur: abort(404)
    if not name: flash('Enter a course name.', 'error')
    elif len(name) > 100: flash('Course name is too long (max 100 characters).', 'error')
    elif name == cur['name']: flash('That is already the course name.', 'error')
    elif not check_password_hash(u['password_hash'], request.form.get('course_password', '')): flash('Password confirmation is incorrect.', 'error')
    elif conn.execute('SELECT 1 FROM courses WHERE lower(trim(name))=lower(?) AND id<>?', (name, u['course_id'])).fetchone(): flash('Another course already uses that name.', 'error')
    else:
        conn.execute('UPDATE courses SET name=? WHERE id=?', (name, u['course_id'])); conn.commit()
        flash(f'Course name changed to \u201c{name}\u201d. It is now updated everywhere.', 'success')
    return redirect(url_for('change_password'))


# ---- account creation helpers -----------------------------------------------
def _dup_error(conn, role, email, course_id, student_id=None):
    if student_id and conn.execute('SELECT 1 FROM students WHERE student_code=?', (student_id,)).fetchone(): return 'That Student ID is already registered.'
    if email and conn.execute("SELECT 1 FROM users WHERE role=? AND course_id IS NOT DISTINCT FROM ? AND lower(email)=lower(?) AND status IN ('approved','pending')", (role, course_id, email)).fetchone():
        return 'An account or pending application with this email already exists for this role and course.'
    return None


def _pairs(years, sets):
    return [(y, s) for y in (years or ['ALL']) for s in (sets or ['ALL'])]


def _clean_list(vals, allowed):
    vals = [v for v in vals if v in allowed or v == 'ALL']
    return ['ALL'] if 'ALL' in vals else vals


def _add_assignments(conn, tid, course_id, years, sets, subjects):
    for y, s in _pairs(years, sets):
        for sub in subjects:
            conn.execute('INSERT OR IGNORE INTO teacher_assignments(teacher_id,course_id,year_level,subject,class_set) VALUES(?,?,?,?,?)', (tid, course_id, y, sub, s))


def _add_scopes(conn, uid, years, sets):
    for y, s in _pairs(years, sets): conn.execute('INSERT OR IGNORE INTO admin_scopes(user_id,year_level,class_set) VALUES(?,?,?)', (uid, y, s))


def _subjects(text): return [x.strip() for x in re.split(r'[,\n;]', text or '') if x.strip()]


@app.route('/signup/<role>', methods=['GET', 'POST'])
def signup(role):
    if role not in ('admin', 'teacher'): abort(404)
    conn = db(); courses = conn.execute("SELECT c.* FROM courses c WHERE EXISTS (SELECT 1 FROM users u WHERE u.role='admin' AND u.course_id=c.id AND u.status='approved') ORDER BY c.name").fetchall()
    if request.method == 'POST':
        f=request.form; name=f.get('full_name','').strip(); email=f.get('email','').strip().lower(); pw=f.get('password','')
        try:
            if not name or not email or len(pw)<8: raise ValueError('Complete the form. Password must be at least 8 characters.')
            if role == 'admin':
                course_name=f.get('course_name','').strip()
                if not course_name: raise ValueError('Enter your course.')
                existing=conn.execute('SELECT id FROM courses WHERE lower(trim(name))=lower(trim(?))',(course_name,)).fetchone()
                if existing: cid=existing['id']
                else:
                    cur=conn.execute('INSERT INTO courses(name) VALUES(?)',(course_name,)); cid=cur.lastrowid
                if conn.execute("SELECT 1 FROM users WHERE role='admin' AND course_id=? AND status IN ('approved','pending')",(cid,)).fetchone(): raise ValueError('An Admin is already registered for this course.')
                status='approved'
            else:
                cid=f.get('course_id',type=int)
                if not cid or not conn.execute('SELECT 1 FROM courses WHERE id=?',(cid,)).fetchone(): raise ValueError('Select an existing course.')
                status='pending'
            if role == 'teacher' and conn.execute("SELECT 1 FROM users WHERE role='teacher' AND lower(email)=lower(?) AND status IN ('approved','pending')",(email,)).fetchone(): raise ValueError('This email already has a Teacher account or pending application.')
            err=_dup_error(conn,role,email,cid)
            if err: raise ValueError(err)
            cur_u=conn.execute('INSERT INTO users(full_name,email,password_hash,role,status,course_id,created_at) VALUES(?,?,?,?,?,?,?)',(name,email,generate_password_hash(pw),role,status,cid,datetime.now().isoformat()))
            if role=='admin':
                uid=cur_u.lastrowid; _add_scopes(conn,uid,['ALL'],['ALL'])
            conn.commit()
            flash('Admin account created. You can sign in.' if role=='admin' else 'Teacher application submitted. The Admin of the selected course must approve it.','success')
            return redirect(url_for('login',role=role))
        except ValueError as e: flash(str(e),'error')
        except IntegrityError: flash('Email or course is already registered.','error')
    return render_template('signup.html',role=role,courses=courses)

# ---- dashboards --------------------------------------------------------------
def _n(sql, *a): return db().execute(sql, a).fetchone()['n']


def visible_students(u, active=None):
    conn = db()
    rows = conn.execute('SELECT * FROM students WHERE course_id=? ORDER BY full_name', (u['course_id'],)).fetchall()
    rows = [s for s in rows if can_see_student(conn, u, s)]
    if active:   # teacher: apply the selected year level / class set
        rows = [s for s in rows if assignment_allows(active, s['course_id'], s['year_level'], None, s['class_set'])]
    return rows


def visible_exams(u, active=None):
    conn = db()
    rows = [e for e in conn.execute('SELECT e.*,u.full_name teacher_name,c.name course_name FROM exams e JOIN users u ON u.id=e.teacher_id JOIN courses c ON c.id=e.course_id WHERE e.course_id=? ORDER BY e.id DESC', (u['course_id'],)) if can_see_exam(conn, u, e)]
    if active: rows = [e for e in rows if assignment_allows(active, e['course_id'], e['year_level'], e['subject'], e['class_set'])]
    return rows


@app.route('/dashboard')
@login_required
def dashboard():
    u = current_user(); a = active_assignment(); stats = {}
    if u['role'] not in ('admin', 'teacher'): abort(403)
    if u['role'] == 'teacher' and not a: return redirect(url_for('select_assignment'))
    if u['role'] == 'admin':
        stats = {'Teachers': _n("SELECT COUNT(*) n FROM users WHERE role='teacher' AND course_id=? AND status='approved'", u['course_id']), 'Students': len(visible_students(u)),
                 'Pending teacher requests': _n("SELECT COUNT(*) n FROM users WHERE status='pending' AND role='teacher' AND course_id=?", u['course_id']), 'Examinations': len(visible_exams(u))}
    elif u['role'] == 'teacher':
        stats = {'Students in this class': len(visible_students(u, active=a)), 'Examinations': len(visible_exams(u, a)),
                 'Draft grades': len(_records(u, a, status='draft'))}
    recent = visible_exams(u, a)[:6]
    return render_template('dashboard.html', stats=stats, recent=recent, summary=None)


# ---- approvals ---------------------------------------------------------------
@app.route('/requests')
@roles('admin')
def requests_page():
    u = current_user(); conn = db()
    role = 'teacher'
    rows = [t for t in conn.execute("SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE status='pending' AND role='teacher' AND course_id=?", (u['course_id'],))
            if admin_allows(conn, u, t['course_id'], 'ALL', 'ALL')]
    return render_template('requests.html', rows=rows, request_role=role)


@app.route('/requests/<int:uid>/<action>', methods=['POST'])
@roles('admin')
def decide_request(uid, action):
    u = current_user(); conn = db(); t = conn.execute("SELECT * FROM users WHERE id=? AND status='pending'", (uid,)).fetchone()
    ok = False
    if t:
        if u['role'] == 'admin': ok = t['role'] == 'teacher' and t['course_id'] == u['course_id'] and admin_allows(conn, u, t['course_id'], 'ALL', 'ALL')
    if not ok or action not in ('approve', 'reject'): abort(404)
    if action == 'approve':
        conn.execute("UPDATE users SET status='approved', approved_by=? WHERE id=?", (u['id'], uid))
        _add_assignments(conn, uid, t['course_id'], ['ALL'], ['ALL'], ['*'])
        flash('Account approved.', 'success')
    else:
        conn.execute("UPDATE users SET status='rejected' WHERE id=?", (uid,)); flash('Application rejected.', 'success')
    conn.commit()
    return redirect(url_for('requests_page'))


# ---- people management --------------------------------------------------------
def can_manage_user(u, t):
    if u['role'] == 'admin': return t['role'] == 'teacher' and t['course_id'] == u['course_id']
    return False


@app.route('/teachers')
@roles('admin')
def teachers():
    u = current_user(); conn = db()
    rows = conn.execute("SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE role='teacher' AND course_id=? ORDER BY full_name", (u['course_id'],)).fetchall()
    assigns = {r['id']: conn.execute('SELECT * FROM teacher_assignments WHERE teacher_id=? ORDER BY year_level,subject', (r['id'],)).fetchall() for r in rows}
    return render_template('teachers.html', rows=rows, assigns=assigns, courses=conn.execute('SELECT * FROM courses ORDER BY name').fetchall())


@app.route('/students')
@roles('admin', 'teacher')
def students():
    u = current_user(); a = active_assignment()
    rows = visible_students(u, a)
    cn = {c['id']: c['name'] for c in db().execute('SELECT * FROM courses')}
    counts = {r['student_id']: r['n'] for r in db().execute('SELECT student_id, COUNT(*) n FROM grade_records GROUP BY student_id')}
    return render_template('students.html', rows=rows, cn=cn, counts=counts, courses=db().execute('SELECT * FROM courses ORDER BY name').fetchall())


def _student_or_404(sid):
    """A student record the current Admin / Teacher is allowed to manage (same scope as the Students list)."""
    u = current_user(); conn = db()
    s = conn.execute('SELECT * FROM students WHERE id=?', (sid,)).fetchone()
    if not s or s['course_id'] != u['course_id'] or not can_see_student(conn, u, s): abort(404)
    if u['role'] == 'teacher':
        a = active_assignment()
        if not a or not assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']): abort(404)
    return s


@app.route('/students/<int:sid>/edit', methods=['POST'])
@roles('admin', 'teacher')
def edit_student(sid):
    u = current_user(); conn = db(); s = _student_or_404(sid); f = request.form
    name = f.get('full_name', '').strip(); code = f.get('student_id', '').strip().upper(); year = f.get('year_level', ''); cset = f.get('class_set', '')
    try:
        if not name: raise ValueError('Student name is required.')
        if not ID_RE.fullmatch(code): raise ValueError('Student ID must follow COL-00-0000.')
        if year not in YEARS or cset not in SETS: raise ValueError('Choose a valid year level and class set.')
        if conn.execute('SELECT 1 FROM students WHERE student_code=? AND id!=?', (code, sid)).fetchone(): raise ValueError('That Student ID is already registered.')
        if u['role'] == 'teacher' and not any(assignment_allows(x, s['course_id'], year, None, cset) for x in teacher_assignments(conn, u)): raise ValueError('That year level / class set is outside your assignment.')
        if u['role'] == 'admin' and not admin_allows(conn, u, s['course_id'], year, cset): raise ValueError('That year level / class set is outside your authorised scope.')
        conn.execute('UPDATE students SET full_name=?, student_code=?, year_level=?, class_set=? WHERE id=?', (name, code, year, cset, sid))
        conn.commit(); flash('Student record updated.', 'success')
    except ValueError as e: flash(str(e), 'error')
    except IntegrityError: flash('Duplicate Student ID.', 'error')
    return redirect(url_for('students'))


@app.route('/students/<int:sid>/delete', methods=['POST'])
@roles('admin', 'teacher')
def delete_student(sid):
    conn = db(); s = _student_or_404(sid)
    try:
        conn.execute('DELETE FROM grade_records WHERE student_id=?', (sid,))
        conn.execute('DELETE FROM results WHERE student_id=?', (sid,))
        conn.execute('UPDATE scan_drafts SET verified_student_id=NULL, verified_code=NULL, id_confirmed=0 WHERE verified_student_id=?', (sid,))
        conn.execute('DELETE FROM students WHERE id=?', (sid,))
        conn.commit(); flash(f"Student record deleted: {s['full_name']}.", 'success')
    except DBError:
        conn.rollback(); flash('Could not delete this student record.', 'error')
    return redirect(url_for('students'))


@app.route('/accounts/new/<role>', methods=['POST'])
@roles('admin', 'teacher')
def create_account(role):
    """Admin adds a teacher (a login account, active immediately). Teacher adds a student (a record only: no login, no password)."""
    u = current_user(); conn = db(); f = request.form
    allowed = {'admin': ('teacher',), 'teacher': ('student',)}[u['role']]
    if role not in allowed: abort(403)
    name = f.get('full_name', '').strip(); cid = u['course_id']
    back = {'teacher': 'teachers', 'student': 'students'}[role]
    try:
        if not name: raise ValueError('Student name is required.' if role == 'student' else 'Name is required.')
        if not cid or not conn.execute('SELECT 1 FROM courses WHERE id=?', (cid,)).fetchone(): raise ValueError('Choose a valid course.')
        if role == 'student':
            years = _clean_list(f.getlist('years'), YEARS); sets = _clean_list(f.getlist('sets'), SETS)
            a_ = active_assignment()   # the teacher is already inside a Year / Set: use it automatically
            if a_ and a_['year_level'] in YEARS and a_['class_set'] in SETS: years = [a_['year_level']]; sets = [a_['class_set']]
            if not years or not sets: raise ValueError('Choose year level(s) and class set(s).')
            code = f.get('student_id', '').strip().upper()
            if not ID_RE.fullmatch(code): raise ValueError('Student ID must follow COL-00-0000.')
            if len(years) != 1 or len(sets) != 1 or 'ALL' in years + sets: raise ValueError('A student has exactly one year level and one class set.')
            if not any(assignment_allows(x, cid, years[0], None, sets[0]) for x in teacher_assignments(conn, u)): raise ValueError('That year level / class set is outside your assignment.')
            err = _dup_error(conn, role, None, cid, code)
            if err: raise ValueError(err)
            conn.execute('INSERT INTO students(student_code,full_name,course_id,year_level,class_set,created_by,created_at) VALUES(?,?,?,?,?,?,?)',
                         (code, name, cid, years[0], sets[0], u['id'], datetime.now().isoformat()))
            conn.commit(); flash('Student record added.', 'success')
        else:
            email = (f.get('email', '').strip().lower()) or None; pw = f.get('password', '')
            if len(pw) < 8: raise ValueError('The password must be at least 8 characters.')
            err = _dup_error(conn, role, email, cid)
            if err: raise ValueError(err)
            cur = conn.execute('INSERT INTO users(full_name,email,password_hash,role,status,course_id,approved_by,created_at) VALUES(?,?,?,?,?,?,?,?)',
                               (name, email, generate_password_hash(pw), 'teacher', 'approved', cid, u['id'], datetime.now().isoformat()))
            _add_assignments(conn, cur.lastrowid, cid, ['ALL'], ['ALL'], ['*'])
            conn.commit(); flash(f'{ROLE_LABEL[role]} account created and active.', 'success')
    except ValueError as e: flash(str(e), 'error')
    except IntegrityError: flash('Duplicate email or Student ID.', 'error')
    return redirect(url_for(back))


@app.route('/teachers/<int:tid>/assign', methods=['POST'])
@roles('admin')
def add_assignment(tid):
    u = current_user(); conn = db(); t = conn.execute("SELECT * FROM users WHERE id=? AND role='teacher'", (tid,)).fetchone()
    if not t or not can_manage_user(u, t): abort(404)
    f = request.form; years = _clean_list(f.getlist('years'), YEARS); sets = _clean_list(f.getlist('sets'), SETS); subs = _subjects(f.get('subjects'))
    if not years or not sets or not subs: flash('Choose year level(s), class set(s) and subject(s).', 'error')
    elif u['role'] == 'admin' and not all(admin_allows(conn, u, t['course_id'], y, s) for y, s in _pairs(years, sets)): flash('Outside your authorised year levels / class sets.', 'error')
    else: _add_assignments(conn, tid, t['course_id'], years, sets, subs); conn.commit(); flash('Assignment added.', 'success')
    return redirect(url_for('teachers'))


@app.route('/assignments/<int:aid>/delete', methods=['POST'])
@roles('admin')
def delete_assignment(aid):
    u = current_user(); conn = db(); a = conn.execute('SELECT * FROM teacher_assignments WHERE id=?', (aid,)).fetchone()
    if not a or (u['role'] == 'admin' and not admin_allows(conn, u, a['course_id'], a['year_level'], a['class_set'])): abort(404)
    conn.execute('DELETE FROM teacher_assignments WHERE id=?', (aid,)); conn.commit(); flash('Assignment removed.', 'success')
    return redirect(url_for('teachers'))


@app.route('/users/<int:uid>/<action>', methods=['POST'])
@roles('admin', 'teacher')
def manage_user(uid, action):
    u = current_user(); conn = db(); t = conn.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    if not t or t['id'] == u['id'] or not can_manage_user(u, t): abort(404)
    if action == 'deactivate': conn.execute("UPDATE users SET status='disabled' WHERE id=?", (uid,))
    elif action == 'activate': conn.execute("UPDATE users SET status='approved' WHERE id=? AND status='disabled'", (uid,))
    elif action == 'reset-password':
        pw = request.form.get('new_password', '')
        if len(pw) < 8: flash('Password must be at least 8 characters.', 'error'); return redirect(request.referrer or url_for('dashboard'))
        conn.execute('UPDATE users SET password_hash=? WHERE id=?', (generate_password_hash(pw), uid))
    else: abort(404)
    conn.commit(); flash('Account updated.', 'success')
    return redirect(request.referrer or url_for('dashboard'))


# ---- examinations & answer keys ------------------------------------------------
def _answers_from_form(labels):
    """One valid answer per item: A-E (up to the item's choices) for multiple choice, T/F for true-or-false."""
    ans = [(request.form.get(f'answer_{i}') or '') for i in range(1, len(labels) + 1)]
    return ans if all(a and a in labels[i] for i, a in enumerate(ans)) else None


def _parse_sections(f, mx):
    """Read the 'Multiple Choice' / 'True or False' blocks of the exam form. Returns (sections, error)."""
    secs = []
    if f.get('use_mc'):
        n = f.get('mc_items', type=int); ch = f.get('mc_choices', type=int)
        if not n or not 1 <= n <= mx or ch not in (2, 3, 4, 5): return None, 'Check the number of items and choices of the Multiple Choice part.'
        secs.append({'type': 'MC', 'count': n, 'choices': ch})
    if f.get('use_tf'):
        n = f.get('tf_items', type=int)
        if not n or not 1 <= n <= mx: return None, 'Check the number of items of the True or False part.'
        secs.append({'type': 'TF', 'count': n})
    if not secs: return None, 'Choose Multiple Choice, True or False, or both.'
    if sum(s['count'] for s in secs) > mx: return None, f'The total number of items cannot be more than {mx}.'
    return secs, ''


def _form_sections(f):
    """Parts shown again on a form that failed validation (keeps what the teacher typed)."""
    out = []
    if f.get('use_mc'): out.append({'type': 'MC', 'count': f.get('mc_items', type=int) or 30, 'choices': f.get('mc_choices', type=int) or 4})
    if f.get('use_tf'): out.append({'type': 'TF', 'count': f.get('tf_items', type=int) or 10})
    return out


def _exam_kind_choices(secs): return max([s['choices'] for s in secs if s['type'] == 'MC'] or [2])


def _key_state(conn, rows):
    """{exam_id: (is_complete, saved_result_count)} for a list of exams."""
    done = {r['exam_id']: r['n'] for r in conn.execute("SELECT exam_id, COUNT(*) n FROM answer_keys WHERE correct_answer IS NOT NULL AND correct_answer!='' GROUP BY exam_id")}
    res = {r['exam_id']: r['n'] for r in conn.execute('SELECT exam_id, COUNT(*) n FROM results GROUP BY exam_id')}
    return {e['id']: (done.get(e['id'], 0) == e['item_count'], res.get(e['id'], 0)) for e in rows}


def _key_complete(conn, e):
    labs = LAYOUT.item_labels(e)
    rows = {r['item_no']: r['correct_answer'] for r in conn.execute('SELECT item_no,correct_answer FROM answer_keys WHERE exam_id=?', (e['id'],))}
    return len(rows) == len(labs) and all((rows.get(i + 1) or '') and rows.get(i + 1) in labs[i] for i in range(len(labs)))


def _groups(e, chosen=None):
    """Answer-key sections for the key grid: [{title, start, count, labels}] + the saved answers by item number."""
    secs = LAYOUT.get_sections(e); out = []; pos = 1; roman = ['I', 'II', 'III']
    for k, s in enumerate(secs):
        lab = LAYOUT.sec_labels(s)
        out.append({'title': ('Part ' + roman[k] + ' · ' if len(secs) > 1 else '') + LAYOUT.part_title(lab).title() + f" · items {pos}–{pos + s['count'] - 1}", 'start': pos, 'count': s['count'], 'labels': lab}); pos += s['count']
    return out


@app.route('/exams')
@roles('admin', 'teacher')
def exams():
    rows = visible_exams(current_user(), active_assignment())
    return render_template('exams.html', rows=rows, state=_key_state(db(), rows))


def _subject_value(a, f):
    """Subject for a new exam/record. A legacy assignment tied to one subject keeps it; otherwise the teacher types it."""
    s = (a['subject'] or '').strip()
    if s and s not in ('*', 'ALL'): return s
    s = (f.get('subject') or '').strip()
    if not s: raise ValueError('Enter the subject.')
    if len(s) > 80: raise ValueError('Subject must be 80 characters or fewer.')
    return s


@app.route('/exams/create', methods=['GET', 'POST'])
@roles('teacher')
def create_exam():
    u = current_user(); a = active_assignment(); conn = db(); mx = int(setting(conn, 'max_items', 300))
    f = request.form; secs = [{'type': 'MC', 'count': 30, 'choices': 4}]; chosen = {}
    if request.method == 'POST':
        secs, err = _parse_sections(f, mx)
        year = a['year_level'] if a['year_level'] != 'ALL' else f.get('year_level'); cset = a['class_set'] if a['class_set'] != 'ALL' else f.get('class_set')
        try: subject = _subject_value(a, f)
        except ValueError as ex_: subject = None; subj_err = str(ex_)
        ans = None
        if not err:
            labels = [lab for s in secs for lab in [LAYOUT.sec_labels(s)] * s['count']]
            ans = _answers_from_form(labels)
        if year not in YEARS or cset not in SETS: flash('Choose a valid year level and class set.', 'error')
        elif subject is None: flash(subj_err, 'error')
        elif err: flash(err, 'error')
        elif ans is None: flash('Select exactly one correct answer for every item. The key cannot be saved while any item is missing.', 'error')
        else:
            n = sum(s['count'] for s in secs)
            kind = f.get('exam_type', 'Quiz')
            cur = conn.execute('INSERT INTO exams(exam_type,subject,item_count,teacher_id,course_id,created_at,year_level,class_set,exam_date,sections) VALUES(?,?,?,?,?,?,?,?,?,?)',
                               (kind, subject, n, u['id'], a['course_id'], datetime.now().isoformat(), year, cset, f.get('exam_date') or datetime.now().strftime('%Y-%m-%d'), json.dumps(secs)))
            conn.executemany('INSERT INTO answer_keys(exam_id,item_no,correct_answer) VALUES(?,?,?)', [(cur.lastrowid, i + 1, x) for i, x in enumerate(ans)])
            conn.commit(); flash('Examination and answer key saved. You can now generate the answer sheet below.', 'success'); return redirect(url_for('edit_key', eid=cur.lastrowid) + '#generate')
        secs = _form_sections(f) or secs
        chosen = {k[7:]: v for k, v in f.items() if k.startswith('answer_')}
    return render_template('create_exam.html', max_items=mx, today=datetime.now().strftime('%Y-%m-%d'), secs=secs, chosen=chosen, form=f)


def _exam_or_404(eid, *roles_ok):
    u = current_user(); e = db().execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone()
    if not e or not can_see_exam(db(), u, e): abort(404)
    return e


@app.route('/exams/<int:eid>/answer-key', methods=['GET', 'POST'])
@roles('teacher')
def edit_key(eid):
    e = _exam_or_404(eid); conn = db()
    if request.method == 'POST':
        ans = _answers_from_form(LAYOUT.item_labels(e))
        if ans is None: flash('Select exactly one answer for every item. The key was not saved because some items are missing.', 'error'); return redirect(url_for('edit_key', eid=eid))
        for i, x in enumerate(ans, 1): conn.execute('UPDATE answer_keys SET correct_answer=? WHERE exam_id=? AND item_no=?', (x, eid, i))
        # re-grade saved OMR results; DRAFT grade records follow, PUBLISHED ones are left untouched for explicit re-publish
        c = cfg(conn); touched = 0
        for r in conn.execute('SELECT * FROM results WHERE exam_id=?', (eid,)).fetchall():
            sa = json.loads(r['answers_json'] or '[]'); sc = sum(1 for p, k in zip(sa, ans) if p and p == k); pct = round(sc / len(ans) * 100, 2)
            gr = grade_for(sc, len(ans), c)
            conn.execute('UPDATE results SET score=?,percentage=?,remarks=? WHERE id=?', (sc, pct, remarks_for(gr, c), r['id']))
            n = conn.execute("UPDATE grade_records SET earned=?,total=?,computed_grade=?,remarks=?,updated_at=? WHERE exam_id=? AND student_id=? AND status='draft'", (sc, len(ans), gr, remarks_for(gr, c), datetime.now().isoformat(), eid, r['student_id'])).rowcount
            touched += n
        conn.commit(); flash('Answer key updated; saved results were re-graded. Published grades were not changed — review and re-publish if needed.', 'success'); return redirect(url_for('edit_key', eid=eid) + '#generate')
    keys = conn.execute('SELECT * FROM answer_keys WHERE exam_id=? ORDER BY item_no', (eid,)).fetchall()
    chosen = {str(k['item_no']): (k['correct_answer'] or '') for k in keys}
    return render_template('answer_key.html', exam=e, groups=_groups(e), chosen=chosen, results=conn.execute('SELECT COUNT(*) n FROM results WHERE exam_id=?', (eid,)).fetchone()['n'], key_ok=_key_complete(conn, e))


def _owner_or_403(e):
    u = current_user()
    if e['teacher_id'] != u['id']: abort(403)
    return u


@app.route('/exams/<int:eid>/setup', methods=['GET', 'POST'])
@roles('teacher')
def edit_setup(eid):
    e = _exam_or_404(eid); _owner_or_403(e); conn = db(); mx = int(setting(conn, 'max_items', 300))
    n_res = conn.execute('SELECT COUNT(*) n FROM results WHERE exam_id=?', (eid,)).fetchone()['n']
    locked = n_res > 0                                  # items/choices cannot change once students have saved results
    f = request.form; secs = LAYOUT.get_sections(e)
    a_ = active_assignment(); fixed = ((a_['subject'] if a_ else '') or '').strip(); subject_locked = bool(fixed) and fixed not in ('*', 'ALL')
    if request.method == 'POST':
        subject = e['subject'] if subject_locked else (f.get('subject') or '').strip()
        new, err = (secs, '') if locked else _parse_sections(f, mx)
        if not subject: flash('Enter the subject.', 'error')
        elif len(subject) > 80: flash('Subject must be 80 characters or fewer.', 'error')
        elif err: flash(err, 'error')
        else:
            kind = f.get('exam_type') or e['exam_type']; date = f.get('exam_date') or e['exam_date']
            if locked or new == secs:
                conn.execute('UPDATE exams SET subject=?,exam_type=?,exam_date=? WHERE id=?', (subject, kind, date, eid)); conn.commit()
                flash('Examination details updated.', 'success'); return redirect(url_for('exams'))
            # structure changed: keep every answer that still fits, the rest must be answered again
            old = {r['item_no']: r['correct_answer'] for r in conn.execute('SELECT item_no,correct_answer FROM answer_keys WHERE exam_id=?', (eid,))}
            by, pos = {}, 1
            for s_ in secs: by.setdefault(s_['type'], [old.get(pos + k) for k in range(s_['count'])]); pos += s_['count']
            keep = []
            for s_ in new:
                valid = LAYOUT.sec_labels(s_); prev = by.get(s_['type'], [])
                for k in range(s_['count']):
                    v = prev[k] if k < len(prev) else None
                    keep.append(v if v and v in valid else None)
            conn.execute('UPDATE exams SET subject=?,exam_type=?,exam_date=?,item_count=?,sections=? WHERE id=?', (subject, kind, date, sum(s_['count'] for s_ in new), json.dumps(new), eid))
            conn.execute('DELETE FROM answer_keys WHERE exam_id=?', (eid,))
            conn.executemany('INSERT INTO answer_keys(exam_id,item_no,correct_answer) VALUES(?,?,?)', [(eid, i + 1, x) for i, x in enumerate(keep)])
            conn.commit(); flash('Setup updated. Complete the answers that are still empty, then print the answer sheet again.', 'success')
            return redirect(url_for('edit_key', eid=eid))
        secs = _form_sections(f) or secs
    return render_template('exam_setup.html', exam=e, secs=secs, locked=locked, n_res=n_res, max_items=mx, form=f, subject_locked=subject_locked)


@app.route('/exams/<int:eid>/delete', methods=['POST'])
@roles('teacher')
def delete_exam(eid):
    e = _exam_or_404(eid); _owner_or_403(e); conn = db()
    if conn.execute("SELECT COUNT(*) n FROM grade_records WHERE exam_id=? AND status='published'", (eid,)).fetchone()['n']:
        flash('This examination has PUBLISHED grades. Unpublish them first, then delete.', 'error'); return redirect(url_for('exams'))
    n_res = conn.execute('SELECT COUNT(*) n FROM results WHERE exam_id=?', (eid,)).fetchone()['n']
    if n_res and request.form.get('confirm_results') != '1':
        flash('Confirm that the saved results should be deleted too.', 'error'); return redirect(url_for('exams'))
    tokens = [r['token'] for r in conn.execute('SELECT token FROM scan_drafts WHERE exam_id=?', (eid,))]
    for sql in ('DELETE FROM grade_records WHERE exam_id=?', 'DELETE FROM results WHERE exam_id=?', 'DELETE FROM scan_drafts WHERE exam_id=?',
                'DELETE FROM scan_audit WHERE exam_id=?', 'DELETE FROM answer_keys WHERE exam_id=?', 'DELETE FROM exams WHERE id=?'):
        conn.execute(sql, (eid,))
    conn.commit()
    import shutil
    for t in tokens: shutil.rmtree(os.path.join(app.config['SCAN_FOLDER'], re.sub(r'[^a-f0-9-]', '', t)), ignore_errors=True)
    flash(f'Examination deleted{f" together with {n_res} saved result(s)" if n_res else ""}.', 'success'); return redirect(url_for('exams'))


def _sheet_info(e):
    course = db().execute('SELECT name FROM courses WHERE id=?', (e['course_id'],)).fetchone()['name']
    return {'course': course, 'year_set': f"{e['year_level'] or '-'} / {e['class_set'] or '-'}", 'subject': e['subject'], 'date': e['exam_date'] or (e['created_at'] or '')[:10]}


@app.route('/exams/<int:eid>/sheet')
@roles('teacher', 'admin')
def sheet_pdf(eid):
    e = _exam_or_404(eid)
    if not _key_complete(db(), e): abort(400, 'Answer key is incomplete; complete every answer before generating the sheet.')
    data = make_answer_sheet(e, _sheet_info(e))
    return send_file(io.BytesIO(data), mimetype='application/pdf', as_attachment=request.args.get('download') == '1', download_name=f'AnswerSheet_{re.sub(r"[^A-Za-z0-9]+", "_", e["subject"])}.pdf')


@app.route('/exams/<int:eid>/sheet-preview')
@roles('teacher', 'admin')
def sheet_preview(eid):
    e = _exam_or_404(eid)
    return render_template('sheet_preview.html', exam=e, pages=LAYOUT.page_count(e['item_count']))


# ---- academic records / grades ----------------------------------------------------
def _records(u, a=None, status=None, args=None):
    conn = db(); args = args or {}
    rows = [r for r in conn.execute('SELECT * FROM grade_records WHERE course_id=? ORDER BY id DESC', (u['course_id'],)) if can_see_record(conn, u, r)]
    if a: rows = [r for r in rows if assignment_allows(a, r['course_id'], r['year_level'], r['subject'], r['class_set'])]
    if status: rows = [r for r in rows if r['status'] == status]
    for k, col in (('year', 'year_level'), ('set', 'class_set'), ('subject', 'subject'), ('activity', 'activity_name'), ('type', 'activity_type')):
        v = args.get(k)
        if v: rows = [r for r in rows if (r[col] or '').lower() == v.lower()]
    if args.get('student'): rows = [r for r in rows if r['student_id'] == int(args['student'])] if str(args['student']).isdigit() else rows
    if args.get('exam') and str(args['exam']).isdigit(): rows = [r for r in rows if r['exam_id'] == int(args['exam'])]
    return rows


def _decorate(rows):
    conn = db(); st = {s['id']: s for s in conn.execute('SELECT id,full_name,student_code FROM students')}
    return [dict(r, student_name=st[r['student_id']]['full_name'], student_code=st[r['student_id']]['student_code']) for r in rows]


@app.route('/results')
@login_required
def results():
    u = current_user()
    a = active_assignment(); rows = _decorate(_records(u, a, args=request.args))
    return render_template('results.html', rows=rows, students=visible_students(u, active=a), c=cfg(db()), args=request.args)


def _form_record(f, a, u, rid=None):
    conn = db(); sid = f.get('student_id', type=int); s = conn.execute('SELECT * FROM students WHERE id=?', (sid,)).fetchone()
    if not s or not assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']): raise ValueError('Choose a student from your selected class.')
    name = f.get('activity_name', '').strip(); typ = f.get('activity_type')
    if not name or typ not in ACTIVITY_TYPES: raise ValueError('Enter the activity name and type.')
    try: earned = float(f.get('earned')); total = float(f.get('total'))
    except (TypeError, ValueError): raise ValueError('Earned and total points must be numbers.')
    if total <= 0 or earned < 0 or earned > total: raise ValueError('Earned points must be between 0 and the total possible points.')
    c = cfg(conn); gr = grade_for(earned, total, c)
    return dict(student_id=sid, course_id=s['course_id'], year_level=s['year_level'], class_set=s['class_set'], subject=_subject_value(a, f), activity_name=name, activity_type=typ,
                record_date=f.get('record_date') or datetime.now().strftime('%Y-%m-%d'), earned=earned, total=total, computed_grade=gr, remarks=f.get('remarks', '').strip() or remarks_for(gr, c))


@app.route('/records/new', methods=['GET', 'POST'])
@app.route('/records/<int:rid>/edit', methods=['GET', 'POST'])
@roles('teacher')
def record_form(rid=None):
    u = current_user(); a = active_assignment(); conn = db(); rec = None; preview = None
    if rid:
        rec = conn.execute('SELECT * FROM grade_records WHERE id=?', (rid,)).fetchone()
        if not rec or not can_see_record(conn, u, rec) or not assignment_allows(a, rec['course_id'], rec['year_level'], rec['subject'], rec['class_set']): abort(404)
    if request.method == 'POST':
        act = request.form.get('action', 'draft')
        try:
            d = _form_record(request.form, a, u); preview = d['computed_grade']
            if act == 'calculate': flash(f'Computed grade: {preview}', 'info'); return render_template('record_form.html', rec=dict(request.form), rid=rid, students=visible_students(u, active=a), c=cfg(conn), preview=preview)
            if act == 'publish' and request.form.get('confirm_publish') != 'yes': raise ValueError('Tick the confirmation box before publishing.')
            status = 'published' if act == 'publish' else 'draft'; now = datetime.now().isoformat()
            if rid:
                conn.execute('UPDATE grade_records SET student_id=?,course_id=?,year_level=?,class_set=?,subject=?,activity_name=?,activity_type=?,record_date=?,earned=?,total=?,computed_grade=?,remarks=?,status=?,updated_at=?,published_at=? WHERE id=?',
                             (d['student_id'], d['course_id'], d['year_level'], d['class_set'], d['subject'], d['activity_name'], d['activity_type'], d['record_date'], d['earned'], d['total'], d['computed_grade'], d['remarks'], status, now, now if status == 'published' else None, rid))
            else:
                conn.execute('INSERT INTO grade_records(student_id,teacher_id,course_id,year_level,class_set,subject,activity_name,activity_type,record_date,earned,total,computed_grade,remarks,status,created_at,updated_at,published_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             (d['student_id'], u['id'], d['course_id'], d['year_level'], d['class_set'], d['subject'], d['activity_name'], d['activity_type'], d['record_date'], d['earned'], d['total'], d['computed_grade'], d['remarks'], status, now, now, now if status == 'published' else None))
            conn.commit(); flash('Record published.' if status == 'published' else 'Saved as draft (private to teachers).', 'success'); return redirect(url_for('results'))
        except ValueError as e: flash(str(e), 'error'); rec = dict(request.form)
    return render_template('record_form.html', rec=rec, rid=rid, students=visible_students(u, active=a), c=cfg(conn), preview=preview)


@app.route('/records/publish', methods=['POST'])
@roles('teacher')
def publish_records():
    u = current_user(); a = active_assignment(); conn = db()
    if request.form.get('confirm_publish') != 'yes': flash('Tick the confirmation box to publish.', 'error'); return redirect(url_for('results'))
    ids = [int(i) for i in request.form.getlist('ids') if i.isdigit()]; n = 0; now = datetime.now().isoformat()
    for r in conn.execute('SELECT * FROM grade_records WHERE id IN (%s)' % ','.join('?' * len(ids)), ids).fetchall() if ids else []:
        if can_see_record(conn, u, r) and assignment_allows(a, r['course_id'], r['year_level'], r['subject'], r['class_set']):
            conn.execute("UPDATE grade_records SET status='published',published_at=?,updated_at=? WHERE id=?", (now, now, r['id'])); n += 1
    conn.commit(); flash(f'{n} record(s) published.', 'success'); return redirect(url_for('results'))


@app.route('/summary')
@roles('teacher', 'admin')
def subject_summary():
    u = current_user(); a = active_assignment(); c = cfg(db()); by = {}
    for r in _records(u, a, args=request.args): by.setdefault((r['student_id'], r['subject'], r['year_level']), []).append(dict(r))
    st = {s['id']: s for s in db().execute('SELECT id,full_name,student_code FROM students')}
    rows = [{'name': st[k[0]]['full_name'], 'code': st[k[0]]['student_code'], 'subject': k[1], 'year': k[2], 'n': len(v), 'drafts': sum(1 for x in v if x['status'] == 'draft'),
             'grade': subject_grade(v, c), 'result': remarks_for(subject_grade(v, c), c)} for k, v in by.items()]
    return render_template('summary.html', rows=sorted(rows, key=lambda r: (r['subject'], r['name'])), c=c)


EXPORT_KINDS = {'teachers': 'Teachers', 'students': 'Students', 'exams': 'Examinations', 'records': 'Academic Records', 'grades': 'Subject Grades'}


@app.route('/results/export')
@roles('admin', 'teacher')
def export_results():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    u = current_user(); a = active_assignment(); conn = db(); kind = request.args.get('what', '')
    if kind not in EXPORT_KINDS or (kind == 'teachers' and u['role'] != 'admin'):
        flash('Choose which record to export, then press Confirm.', 'error'); return redirect(url_for('results'))
    if kind == 'teachers':
        head = ['Teacher Name', 'Email', 'Course', 'Status', 'Assignments (year · set · subject)', 'Date Added']; widths = (26, 30, 24, 11, 40, 20)
        rows = []
        for t in conn.execute("SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE role='teacher' AND course_id=? ORDER BY full_name", (u['course_id'],)).fetchall():
            asg = '; '.join(f"{x['year_level']} · {x['class_set']} · {x['subject']}" for x in conn.execute('SELECT * FROM teacher_assignments WHERE teacher_id=? ORDER BY year_level,subject', (t['id'],)))
            rows.append([t['full_name'], t['email'], t['course_name'], t['status'], asg, t['created_at']])
    elif kind == 'students':
        head = ['Student ID', 'Full Name', 'Course', 'Year Level', 'Class Set']; widths = (16, 28, 24, 12, 12)
        cn = {c['id']: c['name'] for c in conn.execute('SELECT * FROM courses')}
        rows = [[s['student_code'], s['full_name'], cn.get(s['course_id'], ''), s['year_level'], s['class_set']] for s in visible_students(u, a)]
    elif kind == 'exams':
        head = ['Type', 'Subject', 'Year Level', 'Class Set', 'Exam Date', 'Items', 'Teacher', 'Course']; widths = (18, 20, 12, 12, 12, 8, 24, 24)
        rows = [[e['exam_type'], e['subject'], e['year_level'], e['class_set'], e['exam_date'], e['item_count'], e['teacher_name'], e['course_name']] for e in visible_exams(u, a)]
    elif kind == 'grades':
        head = ['Student Name', 'Student ID', 'Year Level', 'Subject', 'Records', 'Drafts', 'Subject Grade', 'Result']; widths = (26, 14, 12, 22, 10, 10, 14, 12)
        c = cfg(conn); by = {}
        for r in _records(u, a, args=request.args): by.setdefault((r['student_id'], r['subject'], r['year_level']), []).append(dict(r))
        st = {s['id']: s for s in conn.execute('SELECT id,full_name,student_code FROM students')}
        rows = []
        for k, v in by.items():
            g = subject_grade(v, c)
            rows.append([st[k[0]]['full_name'], st[k[0]]['student_code'], k[2], k[1], len(v), sum(1 for x in v if x['status'] == 'draft'), g, remarks_for(g, c)])
        rows.sort(key=lambda r: (r[3] or '', r[0] or ''))
    else:   # records
        head = ['Student Name', 'Student ID', 'Year Level', 'Class Set', 'Subject', 'Activity Name', 'Type', 'Date', 'Earned Points', 'Total Points', 'Computed Grade', 'Remarks', 'Status']; widths = (26, 14, 11, 10, 20, 26, 18, 12, 12, 12, 14, 24, 11)
        recs = _decorate(_records(u, a, args=request.args))
        rows = [[r['student_name'], r['student_code'], r['year_level'], r['class_set'], r['subject'], r['activity_name'], r['activity_type'], r['record_date'], r['earned'], r['total'], r['computed_grade'], r['remarks'], r['status']]
                for r in sorted(recs, key=lambda r: (r['subject'], r['student_name'], r['record_date'] or ''))]
    wb = Workbook(); ws = wb.active; ws.title = EXPORT_KINDS[kind]
    ws.append(head)
    for cell in ws[1]: cell.font = Font(bold=True, color='FFFFFF'); cell.fill = PatternFill('solid', fgColor='0B3D91')
    for r in rows: ws.append(r)
    for i, w in enumerate(widths): ws.column_dimensions[chr(65 + i)].width = w
    out = io.BytesIO(); wb.save(out); out.seek(0)
    return send_file(out, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', as_attachment=True, download_name='HFCFI_' + EXPORT_KINDS[kind].replace(' ', '_') + '.xlsx')


import scan_api
scan_api.register(app, dict(db=db, roles=roles, current_user=current_user, active_assignment=active_assignment, visible_exams=visible_exams, ID_RE=ID_RE, _exam_or_404=_exam_or_404))

if __name__ == '__main__':
    cert = os.environ.get('OMR_SSL_CERT')
    key = os.environ.get('OMR_SSL_KEY')
    ssl_context = (cert, key) if cert and key else None
    if os.environ.get('OMR_HTTPS') == '1' and not ssl_context:
        raise RuntimeError('OMR_HTTPS=1 but OMR_SSL_CERT / OMR_SSL_KEY are not configured. Run setup-https.bat first.')
    scheme = 'https' if ssl_context else 'http'
    print(f'HFCFI OMR running at {scheme}://127.0.0.1:{int(os.environ.get("OMR_PORT", 8000))}')
    if ssl_context:
        print('HTTPS enabled. Phones must trust the local CA certificate once; no Chrome Flags are needed.')
    app.run(host=os.environ.get('OMR_HOST', '0.0.0.0'), port=int(os.environ.get('OMR_PORT', 8000)),
            debug=os.environ.get('OMR_DEBUG') == '1', ssl_context=ssl_context, threaded=True)
