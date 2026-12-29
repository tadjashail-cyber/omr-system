import random, os, io, re, csv, json, secrets, time, hashlib, hmac
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file, abort, g, jsonify, Response
from markupsafe import Markup
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from models import init_db, get_db, IntegrityError, Error as DBError
from access import *
try: from models import backup_db as _backup_db
except ImportError: _backup_db = None
from omr.generator import make_answer_sheet
from final_cards import build_cards, final_scopes, split_by_sem, SEMESTERS, NO_SEM
from exporter import make_file
from omr.grading import cfg, grade_for, remarks_for, subject_grade, category_grades, course_grading, course_formula, individual_cats, class_scopes, CATEGORIES, SEPARATE, MOCK_YEAR, regrade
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
REMEMBER_DAYS = max(1, int(os.environ.get('OMR_REMEMBER_DAYS', '14')))      # "Keep me signed in": asked for email + password again after this many days WITHOUT opening the system
app.config.update(PERMANENT_SESSION_LIFETIME=timedelta(days=REMEMBER_DAYS), SESSION_REFRESH_EACH_REQUEST=True,
                  MAX_CONTENT_LENGTH=16 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  SESSION_COOKIE_SECURE=os.environ.get('OMR_HTTPS') == '1', SCAN_FOLDER=os.path.join(BASE, 'uploads', 'scans'))
os.makedirs(app.config['SCAN_FOLDER'], exist_ok=True)
init_db()


def _regrade_saved():
    """Records saved before percentages were used for separately graded categories are corrected at start."""
    conn = get_db()
    try:
        for c in conn.execute('SELECT id FROM courses').fetchall(): regrade(conn, c['id'])
        conn.commit()
    finally: conn.close()


_regrade_saved()
ID_RE = re.compile(r'^COL-\d{2}-\d{4}$')
EXAM_TYPES = ('Quiz', 'Unit Test', 'Mock Exam', 'Exam')
MAX_ITEMS_SAFETY = 1000   # NOT a setting and not shown anywhere: only stops a typo (e.g. 999999) from freezing the browser/server


def _normalize_exam_type(value):
    value = (value or '').strip().casefold()
    return next((choice for choice in EXAM_TYPES if choice.casefold() == value), None)
ROLE_LABEL = {'system_admin': 'System Admin', 'admin': 'Course Admin', 'teacher': 'Teacher'}
STAFF = ('system_admin', 'admin', 'teacher')
EMAIL_RE = re.compile(r'^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$')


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
        g._user = db().execute('SELECT users.*, courses.name AS course_name, courses.code AS course_code FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE users.id=? AND users.status=\'approved\'', (session['user_id'],)).fetchone()
    return g._user


def current_student():
    """The signed-in student (students have no password; they sign in with Email + Student ID)."""
    if 'student_id' not in session: return None
    if not hasattr(g, '_student'):
        g._student = db().execute('SELECT students.*, courses.name AS course_name, courses.code AS course_code FROM students JOIN courses ON courses.id=students.course_id WHERE students.id=?', (session['student_id'],)).fetchone()
    return g._student


def active_assignment():
    u = current_user()
    if not u or u['role'] != 'teacher' or not session.get('assignment_id'): return None
    return db().execute('SELECT * FROM teacher_assignments WHERE id=? AND teacher_id=?', (session['assignment_id'], u['id'])).fetchone()


def _teacher_assign_rows(conn, u):
    """[(assignment, semester-or-None)] of the teacher's real assignments. The semester comes from the Course Admin's subject list."""
    subs = conn.execute('SELECT name,code,semester FROM subjects WHERE course_id=?', (u['course_id'],)).fetchall()
    by_code = {(x['code'] or '').upper(): x['semester'] for x in subs}
    by_name = {(x['name'] or '').strip().lower(): x['semester'] for x in subs}
    out = []
    for a in teacher_assignments(conn, u):
        if a['year_level'] == 'ALL' or a['class_set'] == 'ALL': continue
        sem = by_code.get((a['subject_code'] or '').upper()) if a['subject_code'] else by_name.get((a['subject'] or '').strip().lower())
        out.append((a, sem if sem in SEMESTERS else None))
    return out


def teacher_sem_ctx(u):
    """Semesters this teacher has subjects in, the semester being worked in, and the assignments of that semester only.
    Old assignments whose subject has no semester are shown in every semester."""
    if hasattr(g, '_tsem'): return g._tsem
    rows = _teacher_assign_rows(db(), u)
    sems = [x for x in SEMESTERS if any(s_ == x for _a, s_ in rows)]
    chosen = session.get('sem')
    if chosen not in sems:
        cur = active_assignment()
        cur_sem = next((s_ for a, s_ in rows if cur and a['id'] == cur['id']), None)
        chosen = cur_sem if cur_sem in sems else (sems[0] if sems else None)
    g._tsem = {'sems': sems, 'sem': chosen, 'assigns': [a for a, s_ in rows if s_ is None or s_ == chosen]}
    return g._tsem


def login_required(fn):
    @wraps(fn)
    def w(*a, **kw):
        u = current_user()
        if not u or u['role'] not in STAFF:
            if 'student_id' not in session: session.clear()
            return redirect(url_for('login'))
        return fn(*a, **kw)
    return w


def student_required(fn):
    @wraps(fn)
    def w(*a, **kw):
        if not current_student():
            session.pop('student_id', None)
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
            if u['role'] not in STAFF or u['role'] not in allowed: abort(403)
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


PAGE_TITLES = {'login': 'Sign in', 'signup': 'Create account', 'dashboard': 'Dashboard', 'courses': 'Courses', 'course_detail': 'Course', 'course_admins': 'Course Admins',
               'teachers': 'Teachers', 'students': 'Students', 'requests_page': 'Applications', 'results': 'Academic Records', 'record_form': 'Academic Record',
               'final_grades': 'Final Grades', 'subject_summary': 'Subject Grades', 'grading_method': 'Grading Method', 'exams': 'Examinations', 'create_exam': 'Create Examination',
               'edit_key': 'Answer Key', 'edit_setup': 'Exam Setup', 'sheet_preview': 'Answer Sheet Preview', 'scan': 'Scan Answer Sheets', 'scanner': 'Scan Answer Sheets',
               'change_password': 'Account Settings', 'year_end': 'Year-end Cleanup', 'select_assignment': 'Select Assignment', 'my_records': 'My Records', 'setup': 'First-time Setup', 'blocked_logins': 'Blocked Logins',
               'subjects_page': 'Subjects', 'exam_records': 'Examination Records', 'exam_records_student': 'Examination Records', 'exam_item_analysis': 'Item Analysis',
               'grade_calculator': 'Grade Calculator', 'mock_records': 'Mock Exam Records', 'mock_student': 'Mock Exam Records', 'my_exam_analysis': 'Item Analysis'}


@app.context_processor
def inject():
    u = current_user(); st = current_student() if not u else None
    return {'me': u, 'student': st, 'is_sys': bool(u and u['role'] == 'system_admin'),
            'courses_all': db().execute('SELECT * FROM courses ORDER BY name').fetchall() if u and u['role'] == 'system_admin' else [],
            'sel_course': (sel_course() if u and u['role'] == 'system_admin' else None), 'now_year': datetime.now().year, 'csrf': csrf, 'csrf_token': lambda: session.setdefault('_csrf', secrets.token_hex(16)),
            'page_title': PAGE_TITLES.get(request.endpoint or ''), 'dev_name': os.environ.get('DEVELOPER_NAME', ''), 'contact_email': os.environ.get('CONTACT_EMAIL', 'tadjashail@gmail.com'),
            'gsc_token': os.environ.get('GOOGLE_SITE_VERIFICATION', ''), 'role_label': ROLE_LABEL, 'YEARS': YEARS, 'SETS': SETS, 'ACTIVITY_TYPES': ACTIVITY_TYPES, 'active': active_assignment() if u else None,
            'school_year': current_sy(db()) if (u or st) else None, 't_sem': teacher_sem_ctx(u) if (u and u['role'] == 'teacher') else None,
            'view_sy': view_sy() if (u or st) else None, 'year_options': year_options}


@app.after_request
def headers(r):
    r.headers['X-Content-Type-Options'] = 'nosniff'; r.headers['X-Frame-Options'] = 'SAMEORIGIN'
    r.headers['Permissions-Policy'] = 'camera=(self)'
    if request.path not in ('/', '/login'): r.headers['X-Robots-Tag'] = 'noindex, nofollow'     # only the home page and login page may appear in search; records stay out
    return r


@app.route('/sw.js')
def service_worker():   # must live at the site root so its scope covers the whole app
    r = send_file(os.path.join(BASE, 'static', 'sw.js'), mimetype='application/javascript')
    r.headers['Cache-Control'] = 'no-cache'; r.headers['Service-Worker-Allowed'] = '/'
    return r


@app.route('/healthz')
def healthz(): return Response('ok', mimetype='text/plain')   # for Render health check and UptimeRobot: no database query, so Neon can still sleep


@app.route('/robots.txt')
def robots(): return Response('User-agent: *\nAllow: /$\nAllow: /login$\nAllow: /static/\nAllow: /sitemap.xml\nDisallow: /\nSitemap:' + url_for('sitemap', _external=True) + '\n', mimetype='text/plain')


@app.route('/sitemap.xml')
def sitemap():
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://omr-system-fasq.onrender.com/</loc></url></urlset>\n', mimetype='application/xml')


@app.errorhandler(403)
def e403(e): return render_template('error.html', code=403, msg='You do not have access to this page.'), 403


@app.errorhandler(404)
def e404(e): return render_template('error.html', code=404, msg='Page or record not found.'), 404


@app.errorhandler(400)
def e400(e): return render_template('error.html', code=400, msg=getattr(e, 'description', 'Bad request.')), 400


# ---- auth ------------------------------------------------------------------
@app.route('/')
def home():     # signed-in users go to their pages; visitors (and Google) get the public landing page
    if current_user(): return redirect(url_for('dashboard'))
    if current_student(): return redirect(url_for('my_records'))
    return render_template('landing.html')


# Simple brute-force protection for every sign-in form (per IP + identity, and per IP overall).
STATUS_MSG = {'pending': 'Your application is still waiting for approval.', 'rejected': 'This application was not approved.',
              'disabled': 'This account has been deactivated. Contact your administrator.'}


def _system_admin_exists(): return bool(db().execute("SELECT 1 FROM users WHERE role='system_admin' LIMIT 1").fetchone())


def _guard(email):
    return db().execute('SELECT * FROM login_guard WHERE email=?', (email,)).fetchone()


def _set_guard(email, tries=0, banned=0, kind='', until=0):
    if tries or banned:     # one statement, so two sign-in requests at the same moment cannot collide
        db().execute('INSERT INTO login_guard(email,tries,banned,kind,until_ts) VALUES(?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET '
                     'tries=excluded.tries, banned=excluded.banned, kind=excluded.kind, until_ts=excluded.until_ts', (email, tries, banned, kind, until))
    else:
        db().execute('DELETE FROM login_guard WHERE email=?', (email,))
    db().commit()


def _captcha_digest(text):
    """The session cookie can be read by the visitor, so it only holds a keyed hash of the CAPTCHA answer."""
    return hmac.new(app.secret_key.encode(), text.strip().upper().encode(), hashlib.sha256).hexdigest()


def _new_captcha():
    a, b, c = random.sample(range(2, 20), 3)
    word = ''.join(random.sample('ABCDEFGHJKLMNPRSTUVWXYZ', 5))
    q, ans = random.choice([(f'What is {a} + {b}?', a + b), (f'Which is the largest: {a}, {b}, {c}?', max(a, b, c)),
                            (f'Type these letters backwards: {word}', word[::-1]), (f'Type the 2nd and 4th letters of {word}', word[1] + word[3])])
    session['captcha'] = _captcha_digest(str(ans))
    return q


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET' and (current_user() or current_student()):       # still signed in (Keep me signed in): go straight in
        return redirect(url_for('dashboard') if current_user() else url_for('my_records'))
    email = request.form.get('identity', '').strip().lower(); captcha = None
    remember = request.form.get('remember') == 'on'
    if request.method == 'POST' and email:
        pw = request.form.get('password', '')
        staff = db().execute('SELECT * FROM users WHERE lower(email)=?', (email,)).fetchall()
        studs = db().execute('SELECT * FROM students WHERE lower(email)=?', (email,)).fetchall()
        g_ = _guard(email)
        if g_ and ((g_['kind'] == 'unknown' and (studs or staff)) or (g_['until_ts'] and g_['until_ts'] < time.time())):
            _set_guard(email); g_ = None
        tries = g_['tries'] if g_ else 0
        answer = session.pop('captcha', None)
        if g_ and g_['banned']:
            flash('Too many wrong passwords. Try again after 15 minutes.' if g_['until_ts'] else 'This email is blocked from signing in. Please contact the System Admin.', 'error')
        elif not staff and not studs:
            tries += 1
            _set_guard(email, tries, int(tries >= 4), 'unknown')
            flash('This email is now blocked. Register or apply, or contact the System Admin.' if tries >= 4 else 'Email not found.', 'error')
        elif tries >= 3 and (not answer or _captcha_digest(request.form.get('captcha', '')) != answer):
            flash('Answer the CAPTCHA correctly to continue.', 'error'); captcha = _new_captcha()
        else:
            ok = sorted((u for u in staff if check_password_hash(u['password_hash'], pw)),
                        key=lambda u: (u['status'] != 'approved', ['system_admin', 'admin', 'teacher'].index(u['role'])))
            st = next((s for s in studs if s['student_code'].upper() == pw.strip().upper()), None)
            if ok and ok[0]['status'] != 'approved':
                flash(STATUS_MSG.get(ok[0]['status'], 'This account cannot sign in.'), 'error')
            elif not ok and st and is_pending(st):
                flash('Your registration is still waiting for approval by a teacher.', 'error')
            elif ok or st:
                _set_guard(email); session.clear(); session['_csrf'] = secrets.token_hex(16)
                session.permanent = remember          # ticked = stays signed in for REMEMBER_DAYS of not opening; unticked = signed out when the browser closes
                if ok:
                    session['user_id'] = ok[0]['id']; return redirect(url_for('dashboard'))
                session['student_id'] = st['id']; return redirect(url_for('my_records'))
            else:
                tries += 1
                if tries < 5:
                    _set_guard(email, tries, 0, 'password'); flash('Wrong password.', 'error')
                    if tries >= 3: captcha = _new_captcha()
                else:                   # temporary lock only: a stranger who knows the email cannot deactivate the account
                    _set_guard(email, tries, 1, 'locked', time.time() + 900)
                    flash('Too many wrong passwords. Try again after 15 minutes.', 'error')
    response = app.make_response(render_template('login.html', identity_value=email, captcha=captcha, remember=remember, remember_days=REMEMBER_DAYS, needs_setup=not _system_admin_exists()))
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/blocked', methods=['GET', 'POST'])
@roles('system_admin')
def blocked_logins():
    if request.method == 'POST':
        email = request.form.get('email', '')
        db().execute("UPDATE users SET status='approved' WHERE lower(email)=? AND status='disabled'", (email,))
        _set_guard(email); flash('Unblocked.', 'success')
        return redirect(url_for('blocked_logins'))
    rows = [dict(r) for r in db().execute('SELECT email,kind FROM login_guard WHERE banned=1 AND (COALESCE(until_ts,0)=0 OR until_ts>?)', (time.time(),)).fetchall()]
    seen = {r['email'] for r in rows}
    for r in db().execute("SELECT email FROM users WHERE status='disabled' AND email IS NOT NULL").fetchall():
        e = r['email'].lower()
        if e not in seen: seen.add(e); rows.append({'email': e, 'kind': 'deactivated'})
    return render_template('blocked.html', rows=rows)


@app.route('/setup', methods=['GET', 'POST'])
def first_setup():
    """One-time creation of the first System Admin. Closed for good as soon as a System Admin exists."""
    if _system_admin_exists(): abort(404)
    need_key = os.environ.get('OMR_SETUP_KEY')
    if request.method == 'POST':
        f = request.form; name = ' '.join(f.get('full_name', '').split()); email = f.get('email', '').strip().lower(); pw = f.get('password', '')
        try:
            if need_key and not secrets.compare_digest(f.get('setup_key', ''), need_key): raise ValueError('Incorrect setup key.')
            if not name or not EMAIL_RE.match(email): raise ValueError('Enter your full name and a valid email.')
            if len(pw) < 8: raise ValueError('Password must be at least 8 characters.')
            if pw != f.get('confirm_password'): raise ValueError('Passwords do not match.')
            db().execute("INSERT INTO users(full_name,email,password_hash,role,status,course_id,created_at) VALUES(?,?,?,'system_admin','approved',NULL,?)",
                         (name, email, generate_password_hash(pw), datetime.now().isoformat())); db().commit()
            flash('System Admin account created. You can sign in now.', 'success')
            return redirect(url_for('login'))
        except ValueError as e: flash(str(e), 'error')
    return render_template('setup.html', need_key=bool(need_key))


@app.route('/logout')
def logout(): session.clear(); return redirect(url_for('login'))


@app.route('/select-assignment', methods=['GET', 'POST'])
@roles('teacher', need_assignment=False)
def select_assignment():
    """Teacher dashboard entry: ONLY the Year Level / Subject / Class Set of the chosen semester that are assigned to the teacher can be picked."""
    u = current_user(); conn = db()
    legacy = [a for a in teacher_assignments(conn, u) if a['year_level'] == 'ALL' or a['class_set'] == 'ALL']      # old accounts that were given every year / set
    if request.method == 'POST':
        aid = request.form.get('assignment_id', type=int)
        if aid:
            hit = next(((a, s_) for a, s_ in _teacher_assign_rows(conn, u) if a['id'] == aid), None)
            if not hit: abort(404)
            session['assignment_id'] = aid
            if hit[1]: session['sem'] = hit[1]
            return redirect(url_for('dashboard'))
        year = request.form.get('year_level', ''); class_set = request.form.get('class_set', '')       # old accounts only
        if not legacy or year not in YEARS or class_set not in SETS: flash('Choose one of your assigned classes.', 'error')
        else:
            src = next((a for a in legacy if (a['year_level'] in ('ALL', year)) and (a['class_set'] in ('ALL', class_set))), None)
            if not src: flash('That year level / class set is not assigned to you.', 'error')
            else:
                row = conn.execute("SELECT * FROM teacher_assignments WHERE teacher_id=? AND course_id=? AND year_level=? AND class_set=? AND subject='*'", (u['id'], u['course_id'], year, class_set)).fetchone()
                if not row:
                    conn.execute("INSERT OR IGNORE INTO teacher_assignments(teacher_id,course_id,year_level,subject,class_set) VALUES(?,?,?,'*',?)", (u['id'], u['course_id'], year, class_set)); conn.commit()
                    row = conn.execute("SELECT * FROM teacher_assignments WHERE teacher_id=? AND course_id=? AND year_level=? AND class_set=? AND subject='*'", (u['id'], u['course_id'], year, class_set)).fetchone()
                session['assignment_id'] = row['id']; return redirect(url_for('dashboard'))
    specific = teacher_sem_ctx(u)['assigns']
    if request.method == 'GET' and len(specific) == 1 and not legacy and request.args.get('switch') != '1':
        session['assignment_id'] = specific[0]['id']; return redirect(url_for('dashboard'))
    return render_template('select_assignment.html', mine=specific, legacy=bool(legacy), years=YEARS, sets=SETS)


@app.route('/switch-semester', methods=['POST'])
@roles('teacher', need_assignment=False)
def switch_semester():
    """Teacher: move between 1st / 2nd Semester. Only the subjects of that semester stay in the class switcher."""
    u = current_user(); sem = request.form.get('sem', ''); ctx = teacher_sem_ctx(u)
    if sem not in ctx['sems']:
        flash('You have no subject in that semester.', 'error'); return redirect(url_for('dashboard'))
    session['sem'] = sem; g.pop('_tsem', None); ctx = teacher_sem_ctx(u)
    ids = [x['id'] for x in ctx['assigns']]; cur = active_assignment()
    if cur and cur['id'] in ids:
        nxt = request.form.get('next', '')
        return redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') and '\\' not in nxt else url_for('dashboard'))
    session.pop('assignment_id', None)
    if len(ids) == 1:
        session['assignment_id'] = ids[0]; return redirect(url_for('dashboard'))
    return redirect(url_for('select_assignment', switch=1))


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
    elif db().execute('SELECT 1 FROM users WHERE role=? AND course_id IS ? AND lower(email)=? AND id<>?', (u['role'], u['course_id'], new, u['id'])).fetchone():
        flash('That email is already used for the same role and course.', 'error')
    else:
        try:
            db().execute('UPDATE users SET email=? WHERE id=?', (new, u['id'])); db().commit(); flash('Email updated.', 'success')
        except IntegrityError: flash('That email is already used for the same role and course.', 'error')
    return redirect(url_for('change_password'))


# ---- course scope helpers ----------------------------------------------------
def sel_course():
    """System Admin: the course chosen with ?course=<id> (None = all courses). Everyone else: None."""
    u = current_user()
    if not u or u['role'] != 'system_admin': return None
    cid = request.values.get('course', type=int)
    return db().execute('SELECT * FROM courses WHERE id=?', (cid,)).fetchone() if cid else None


def scope_cids(u):
    """Course ids the signed-in staff member may work with right now."""
    if u['role'] == 'system_admin':
        c = sel_course()
        return [c['id']] if c else [r['id'] for r in db().execute('SELECT id FROM courses')]
    return [u['course_id']] if u['course_id'] else []


def _in(ids): return 'IN (%s)' % (','.join('?' * len(ids)) if ids else 'NULL')


def _course_usage(conn, cid):
    q = lambda sql: conn.execute(sql, (cid,)).fetchone()['n']
    return {'teachers': q("SELECT COUNT(*) n FROM users WHERE role='teacher' AND course_id=? AND status='approved'"),
            'admins': q("SELECT COUNT(*) n FROM users WHERE role='admin' AND course_id=? AND status='approved'"),
            'pending': q("SELECT COUNT(*) n FROM users WHERE status='pending' AND course_id=?"),
            'students': q('SELECT COUNT(*) n FROM students WHERE course_id=?'),
            'exams': q('SELECT COUNT(*) n FROM exams WHERE course_id=?'),
            'records': q('SELECT COUNT(*) n FROM grade_records WHERE course_id=?'),
            'all_refs': conn.execute('SELECT (SELECT COUNT(*) FROM users WHERE course_id=:c)+(SELECT COUNT(*) FROM students WHERE course_id=:c)+(SELECT COUNT(*) FROM exams WHERE course_id=:c)+(SELECT COUNT(*) FROM grade_records WHERE course_id=:c)+(SELECT COUNT(*) FROM teacher_assignments WHERE course_id=:c) n', {'c': cid}).fetchone()['n']}


@app.route('/courses')
@roles('system_admin')
def courses():
    conn = db(); rows = []
    for c in conn.execute('SELECT * FROM courses ORDER BY name').fetchall():
        adm = conn.execute("SELECT full_name,status FROM users WHERE role='admin' AND course_id=? AND status IN ('approved','pending') ORDER BY status LIMIT 1", (c['id'],)).fetchone()
        rows.append(dict(c, admin=adm, **_course_usage(conn, c['id'])))
    return render_template('courses.html', rows=rows)


@app.route('/courses/new', methods=['POST'])
@roles('system_admin')
def add_course():
    name = ' '.join(request.form.get('course_name', '').split()); code = _clean_code(request.form.get('course_code')); conn = db()
    if not name: flash('Enter a course name.', 'error')
    elif not code: flash('Enter a course code.', 'error')
    elif not CODE_RE.match(code): flash('Course code: letters, numbers, space, dash or dot only (max 20 characters).', 'error')
    elif len(name) > 100: flash('Course name is too long (max 100 characters).', 'error')
    elif conn.execute('SELECT 1 FROM courses WHERE lower(trim(name))=lower(?)', (name,)).fetchone(): flash('That course already exists.', 'error')
    elif conn.execute('SELECT 1 FROM courses WHERE upper(code)=?', (code,)).fetchone(): flash('That course code is already used by another course.', 'error')
    else:
        cid = conn.execute('INSERT INTO courses(name,code) VALUES(?,?)', (name, code)).lastrowid; conn.commit()
        flash(f'Course \u201c{name}\u201d ({code}) added. It can now be chosen in the Course Admin, Teacher and Student sign-up forms.', 'success')
        return redirect(url_for('course_detail', cid=cid))
    return redirect(url_for('courses'))


@app.route('/courses/<int:cid>/code', methods=['POST'])
@roles('system_admin')
def set_course_code(cid):
    """Courses created before Course Codes existed get their code here (the course itself is not changed)."""
    conn = db(); code = _clean_code(request.form.get('course_code'))
    if not conn.execute('SELECT 1 FROM courses WHERE id=?', (cid,)).fetchone(): abort(404)
    if not code or not CODE_RE.match(code): flash('Enter a valid course code (letters, numbers, space, dash or dot).', 'error')
    elif conn.execute('SELECT 1 FROM courses WHERE upper(code)=? AND id<>?', (code, cid)).fetchone(): flash('That course code is already used by another course.', 'error')
    else: conn.execute('UPDATE courses SET code=? WHERE id=?', (code, cid)); conn.commit(); flash('Course code saved.', 'success')
    return redirect(request.referrer or url_for('courses'))


@app.route('/courses/<int:cid>')
@roles('system_admin')
def course_detail(cid):
    conn = db(); c = conn.execute('SELECT * FROM courses WHERE id=?', (cid,)).fetchone()
    if not c: abort(404)
    admin = conn.execute("SELECT * FROM users WHERE role='admin' AND course_id=? AND status IN ('approved','pending','disabled') ORDER BY status LIMIT 1", (cid,)).fetchone()
    teachers_ = conn.execute("SELECT * FROM users WHERE role='teacher' AND course_id=? ORDER BY full_name", (cid,)).fetchall()
    by_class = conn.execute("SELECT COALESCE(year_level,'Not placed') y, COALESCE(class_set,'') s, COUNT(*) n FROM students WHERE course_id=? AND COALESCE(reg_status,'approved')<>'pending' GROUP BY 1,2 ORDER BY 1,2", (cid,)).fetchall()
    return render_template('course_detail.html', c=c, admin=admin, teachers=teachers_, by_class=by_class, use=_course_usage(conn, cid),
                           unplaced=conn.execute("SELECT COUNT(*) n FROM students WHERE course_id=? AND COALESCE(reg_status,'approved')<>'pending' AND (year_level IS NULL OR year_level='' OR class_set IS NULL OR class_set='')", (cid,)).fetchone()['n'])


@app.route('/courses/<int:cid>/rename', methods=['POST'])
@roles('system_admin')
def rename_course(cid):
    """Everything references course_id, so the new name shows everywhere automatically."""
    u = current_user(); conn = db(); name = ' '.join(request.form.get('course_name', '').split())
    cur = conn.execute('SELECT name FROM courses WHERE id=?', (cid,)).fetchone()
    if not cur: abort(404)
    if not name: flash('Enter a course name.', 'error')
    elif len(name) > 100: flash('Course name is too long (max 100 characters).', 'error')
    elif name == cur['name']: flash('That is already the course name.', 'error')
    elif not check_password_hash(u['password_hash'], request.form.get('course_password', '')): flash('Password confirmation is incorrect.', 'error')
    elif conn.execute('SELECT 1 FROM courses WHERE lower(trim(name))=lower(?) AND id<>?', (name, cid)).fetchone(): flash('Another course already uses that name.', 'error')
    else:
        conn.execute('UPDATE courses SET name=? WHERE id=?', (name, cid)); conn.commit()
        flash(f'Course name changed to \u201c{name}\u201d. It is now updated everywhere.', 'success')
    return redirect(url_for('course_detail', cid=cid))


@app.route('/courses/<int:cid>/delete', methods=['POST'])
@roles('system_admin')
def delete_course(cid):
    """Only a course that nothing refers to (no accounts, students, exams or records) can be deleted."""
    u = current_user(); conn = db(); c = conn.execute('SELECT * FROM courses WHERE id=?', (cid,)).fetchone()
    if not c: abort(404)
    if not check_password_hash(u['password_hash'], request.form.get('course_password', '')): flash('Password confirmation is incorrect.', 'error')
    elif _course_usage(conn, cid)['all_refs']: flash('This course still has accounts, students, examinations or records, so it cannot be deleted.', 'error')
    else:
        conn.execute('DELETE FROM subjects WHERE course_id=?', (cid,))   # the course's own (unused) subject list goes with it
        conn.execute('DELETE FROM courses WHERE id=?', (cid,)); conn.commit(); flash(f'Course \u201c{c["name"]}\u201d deleted.', 'success'); return redirect(url_for('courses'))
    return redirect(url_for('course_detail', cid=cid))


# ---- account creation helpers -----------------------------------------------
_PW_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'   # no look-alike characters (0/O, 1/l/I)


def _generate_password(n=10): return ''.join(secrets.choice(_PW_CHARS) for _ in range(n))


def _dup_error(conn, role, email, course_id, student_id=None):
    if student_id and conn.execute('SELECT 1 FROM students WHERE student_code=?', (student_id,)).fetchone(): return 'That Student ID is already registered. Check the Students list: a self-registered student may be waiting to be placed in a class.'
    if email and conn.execute("SELECT 1 FROM users WHERE role=? AND course_id IS ? AND lower(email)=lower(?) AND status IN ('approved','pending')", (role, course_id, email)).fetchone():
        return 'An account or pending application with this email already exists for this role and course.'
    return None


def _pairs(years, sets):
    return [(y, s) for y in (years or ['ALL']) for s in (sets or ['ALL'])]


def _clean_list(vals, allowed):
    vals = [v for v in vals if v in allowed or v == 'ALL']
    return ['ALL'] if 'ALL' in vals else vals


def _add_scopes(conn, uid, years, sets):
    for y, s in _pairs(years, sets): conn.execute('INSERT OR IGNORE INTO admin_scopes(user_id,year_level,class_set) VALUES(?,?,?)', (uid, y, s))


# ---- course code / subject catalog / year-specific teacher assignments ---------------------------------
CODE_RE = re.compile(r'^[A-Z0-9][A-Z0-9 _.\-]{0,19}$')


def _clean_code(v): return re.sub(r'\s+', ' ', (v or '').strip()).upper()


def subj_label(row):
    """'Programming 1 (CS101)'. Old rows without a Subject Code simply show the name."""
    try: name = row['subject']; code = row['subject_code']
    except (KeyError, IndexError, TypeError): return ''
    return f'{name} ({code})' if code else (name or '')


app.jinja_env.filters['sl'] = subj_label


def taken_assignments():
    """{course_id: ['1st Year|Set A|CS101', ...]}: subject codes that already have a teacher in a class set (codes only, no names)."""
    out = {}
    for r in db().execute("SELECT course_id, year_level, class_set, upper(subject_code) code FROM teacher_assignments WHERE subject_code IS NOT NULL AND subject_code<>''").fetchall():
        out.setdefault(str(r['course_id']), []).append(f"{r['year_level']}|{r['class_set']}|{r['code']}")
    return out


def admin_taken_courses():
    """Ids of courses that already have a Course Admin (approved or waiting for approval)."""
    return [r['course_id'] for r in db().execute("SELECT DISTINCT course_id FROM users WHERE role='admin' AND status IN ('approved','pending') AND course_id IS NOT NULL").fetchall()]


app.jinja_env.globals.update(taken_assignments=taken_assignments, admin_taken_courses=admin_taken_courses)


def subjects_map(conn, cids=None):
    """{course_id: [{id, name, code}]} for the assignment picker."""
    out = {}
    q = 'SELECT * FROM subjects ' + ('WHERE course_id %s ' % _in(cids) if cids is not None else '') + 'ORDER BY code'
    for r in conn.execute(q, cids or []): out.setdefault(r['course_id'], []).append({'id': r['id'], 'name': r['name'], 'code': r['code'], 'year': r['year_level'] or '', 'sem': r['semester'] or ''})
    return out


def _parse_picks(conn, f, cid):
    """Read the Year Level -> Subject(s) + Class Set(s) picker. Returns [(year, subject_row, class_set)]. Nothing is auto-assigned."""
    years = [y for y in f.getlist('years') if y in YEARS]
    if not years: raise ValueError('Select at least one Year Level.')
    picks = []
    for y in years:
        i = YEARS.index(y)
        sids = [int(x) for x in f.getlist(f'subj_{i}') if x.isdigit()]; sets = [x for x in f.getlist(f'sets_{i}') if x in SETS]
        if not sids: raise ValueError(f'{y}: choose at least one subject (name and code).')
        if not sets: raise ValueError(f'{y}: choose at least one class set.')
        for sid in dict.fromkeys(sids):
            sub = conn.execute('SELECT * FROM subjects WHERE id=? AND course_id=?', (sid, cid)).fetchone()
            if not sub: raise ValueError('Choose subjects from the subject list of the selected course.')
            if sub['year_level'] and sub['year_level'] != y: raise ValueError(f"{sub['name']} ({sub['code']}) belongs to {sub['year_level']}, not {y}.")
            for st in dict.fromkeys(sets): picks.append((y, sub, st))
    return picks


def _pick_conflicts(conn, cid, picks, teacher_id=None):
    """One teacher per subject code in the same Course + Year Level + Class Set."""
    msgs = []
    for y, sub, st in picks:
        r = conn.execute('SELECT ta.teacher_id, u.full_name FROM teacher_assignments ta JOIN users u ON u.id=ta.teacher_id WHERE ta.course_id=? AND ta.year_level=? AND ta.class_set=? AND upper(ta.subject_code)=upper(?) AND ta.teacher_id IS NOT ?',
                         (cid, y, st, sub['code'], teacher_id)).fetchone()
        if r: msgs.append(f"{sub['name']} ({sub['code']}) · {y} · {st} is already assigned to {r['full_name']}")
    return msgs


def _save_picks(conn, tid, cid, picks):
    for y, sub, st in picks:
        conn.execute('INSERT OR IGNORE INTO teacher_assignments(teacher_id,course_id,year_level,subject,class_set,subject_code) VALUES(?,?,?,?,?,?)', (tid, cid, y, sub['name'], st, sub['code']))


def _save_requests(conn, uid, picks):
    for y, sub, st in picks: conn.execute('INSERT OR IGNORE INTO teacher_requests(user_id,year_level,subject_id,class_set) VALUES(?,?,?,?)', (uid, y, sub['id'], st))


_REG = []   # timestamps of recent student self-registrations (light spam guard)


def _norm_name(v): return re.sub(r'[^a-z0-9]', '', (v or '').casefold())


def _check_student_email(email, exclude_id=None):
    email = (email or '').strip().lower()
    if not EMAIL_RE.match(email): raise ValueError('Enter a valid email address.')
    if db().execute('SELECT 1 FROM students WHERE lower(email)=? AND id IS NOT ?', (email, exclude_id)).fetchone(): raise ValueError('That email is already registered to a student. Sign in instead.')
    return email


def _register_student(conn, f, cid, name):
    """Student self-registration: course + full name + Email + Student ID. No password; the account is active at once."""
    now = time.time(); _REG[:] = [t for t in _REG if now - t < 3600]
    if len(_REG) >= 60: raise ValueError('Too many registrations right now. Please try again later.')
    code = f.get('student_id', '').strip().upper()
    if not (f.get('email') or '').strip(): raise ValueError('Email is required.')
    if not EMAIL_RE.match((f.get('email') or '').strip()): raise ValueError('Enter a valid email address.')
    if not code: raise ValueError('Student ID is required.')
    if not ID_RE.fullmatch(code): raise ValueError('Student ID must follow COL-00-0000.')
    year = f.get('year_level', ''); cset = f.get('class_set', '')
    if not year: raise ValueError('Year level is required.')
    if not cset: raise ValueError('Class set is required.')
    if year not in YEARS or cset not in SETS: raise ValueError('Choose your year level and class set.')
    row = conn.execute('SELECT * FROM students WHERE student_code=?', (code,)).fetchone()
    sy = current_sy(conn)
    wait_msg = f'Registration submitted. A teacher of {year} \u00b7 {cset} must approve it before you can sign in.'
    raw_email = (f.get('email') or '').strip().lower()
    if row and row['email'] and row['email'].strip().lower() == raw_email and row['course_id'] == cid and _norm_name(row['full_name']) == _norm_name(name):
        # the SAME student registering again (next year / another set): update the existing record, never create a second one
        if is_pending(row): raise ValueError('Your registration is still waiting for approval by a teacher.')
        if row['year_level'] == year and row['class_set'] == cset and not row['req_year'] and not is_stale(row, sy):
            raise ValueError(f'You are already registered in {year} \u00b7 {cset} for School Year {sy}.')
        conn.execute('UPDATE students SET req_year=?, req_set=? WHERE id=?', (year, cset, row['id']))
        conn.commit(); _REG.append(now)
        flash(f'Registration for School Year {sy} sent. You stay in your current class until a teacher of {year} \u00b7 {cset} approves it. Your grades are kept.', 'success')
        return redirect(url_for('login'))
    email = _check_student_email(f.get('email'))
    if row:
        if row['email']: raise ValueError('That Student ID is already registered. If it is yours, register again with exactly the same name, course and email you used before, or ask your teacher.')
        # a record the teacher already created: it can be claimed only by the matching name in the matching course
        if row['course_id'] != cid or _norm_name(row['full_name']) != _norm_name(name):
            raise ValueError('A record with this Student ID already exists, but the name or course does not match. Check your entries or ask your teacher.')
        if is_unplaced(row):      # an older record that never got a class: same approval step as a new registration
            conn.execute("UPDATE students SET email=?, reg_status='pending', req_year=?, req_set=? WHERE id=?", (email, year, cset, row['id']))
            msg = wait_msg
        else:                     # the teacher already put this student in a class: it must be the class the student chose
            if is_stale(row, sy):   # record from an earlier school year: link the email and send the new class for approval
                conn.execute('UPDATE students SET email=?, req_year=?, req_set=? WHERE id=?', (email, year, cset, row['id']))
                msg = f'Your existing student record was found and linked to your email. Your registration for School Year {sy} ({year} \u00b7 {cset}) is waiting for a teacher\'s approval.'
            else:
                if row['year_level'] != year or row['class_set'] != cset:
                    raise ValueError(f"Your teacher recorded you in {row['year_level']} \u00b7 {row['class_set']}. Choose the same year level and class set, or ask your teacher.")
                conn.execute('UPDATE students SET email=? WHERE id=?', (email, row['id']))
                msg = 'Your existing student record was found and linked to your email. You can sign in now.'
    else:
        conn.execute("INSERT INTO students(student_code,full_name,course_id,year_level,class_set,created_by,created_at,email,self_registered,reg_status,req_year,req_set) VALUES(?,?,?,NULL,NULL,NULL,?,?,1,'pending',?,?)",
                     (code, name, cid, datetime.now().isoformat(), email, year, cset))
        msg = wait_msg
    conn.commit(); _REG.append(now); flash(msg, 'success')
    return redirect(url_for('login'))


@app.route('/signup/<role>', methods=['GET', 'POST'])
def signup(role):
    if role not in ('admin', 'teacher', 'student'): abort(404)
    conn = db(); courses_ = conn.execute('SELECT * FROM courses ORDER BY name').fetchall()
    if request.method == 'POST':
        f = request.form; name = ' '.join(f.get('full_name', '').split()); cid = f.get('course_id', type=int)
        try:
            if not courses_: raise ValueError('No courses are available yet. Ask the System Admin to add your course first.')
            if not cid or not conn.execute('SELECT 1 FROM courses WHERE id=?', (cid,)).fetchone(): raise ValueError('Select your course.')
            if not name: raise ValueError('Full name is required.')
            if len(name) < 2 or len(name) > 100: raise ValueError('Enter your full name.')
            if role == 'student': return _register_student(conn, f, cid, name)
            email = f.get('email', '').strip().lower(); pw = f.get('password', '')
            if not email: raise ValueError('Email is required.')
            if not EMAIL_RE.match(email): raise ValueError('Enter a valid email address.')
            if not pw: raise ValueError('Password is required.')
            if len(pw) < 8: raise ValueError('Password must be at least 8 characters.')
            if role == 'admin':
                if conn.execute("SELECT 1 FROM users WHERE role='admin' AND course_id=? AND status IN ('approved','pending')", (cid,)).fetchone(): raise ValueError('This course already has a Course Admin (or one waiting for approval).')
                if conn.execute("SELECT 1 FROM users WHERE role='admin' AND lower(email)=lower(?) AND status IN ('approved','pending')", (email,)).fetchone(): raise ValueError('This email already has a Course Admin account or application.')
            elif conn.execute("SELECT 1 FROM users WHERE role='teacher' AND lower(email)=lower(?) AND status IN ('approved','pending')", (email,)).fetchone(): raise ValueError('This email already has a Teacher account or pending application.')
            err = _dup_error(conn, role, email, cid)
            if err: raise ValueError(err)
            picks = _parse_picks(conn, f, cid) if role == 'teacher' else []
            if role == 'teacher':
                bad = _pick_conflicts(conn, cid, picks)
                if bad: raise ValueError('Not available: ' + '; '.join(bad) + '. Choose another subject or class set.')
            cur = conn.execute("INSERT INTO users(full_name,email,password_hash,role,status,course_id,created_at) VALUES(?,?,?,?, 'pending',?,?)", (name, email, generate_password_hash(pw), role, cid, datetime.now().isoformat()))
            _save_requests(conn, cur.lastrowid, picks)
            conn.commit()
            flash('Course Admin application submitted. The System Admin must approve it before you can sign in.' if role == 'admin' else 'Teacher application submitted. The Admin of the selected course must approve it.', 'success')
            return redirect(url_for('login'))
        except ValueError as e: flash(str(e), 'error')
        except IntegrityError: flash('Email or Student ID is already registered.', 'error')
    return render_template('signup.html', role=role, courses=courses_, form=request.form, subj_map=subjects_map(conn))


# ---- dashboards --------------------------------------------------------------
def _n(sql, *a): return db().execute(sql, a).fetchone()['n']


def visible_students(u, active=None):
    conn = db(); ids = scope_cids(u)
    rows = conn.execute(f'SELECT * FROM students WHERE course_id {_in(ids)} ORDER BY full_name', ids).fetchall()
    rows = [s for s in rows if can_see_student(conn, u, s)]
    if active:   # teacher: apply the selected year level / class set
        rows = [s for s in rows if in_active_class(conn, s, active)]      # regular members + irregular students added to this subject
    return rows


def pending_students(u):
    """Self-registered students waiting for approval that this person may review.
    A teacher only sees the applicants who chose a year level + class set the teacher is assigned to."""
    conn = db()
    if u['role'] == 'system_admin': rows = conn.execute("SELECT * FROM students WHERE (reg_status='pending' OR req_year IS NOT NULL) ORDER BY created_at").fetchall()
    else: rows = conn.execute("SELECT * FROM students WHERE (reg_status='pending' OR req_year IS NOT NULL) AND course_id=? ORDER BY created_at", (u['course_id'],)).fetchall()
    return [s for s in rows if can_review_student(conn, u, s)]


def unplaced_students(u):
    """Teacher: students of their course (usually self-registered) that still have no year level / class set."""
    conn = db()
    return [s for s in conn.execute('SELECT * FROM students WHERE course_id=? ORDER BY full_name', (u['course_id'],)) if is_unplaced(s) and can_see_student(conn, u, s)]


def visible_exams(u, active=None):
    conn = db(); ids = scope_cids(u)
    rows = [e for e in conn.execute(f'SELECT e.*,u.full_name teacher_name,c.name course_name FROM exams e JOIN users u ON u.id=e.teacher_id JOIN courses c ON c.id=e.course_id WHERE e.course_id {_in(ids)} ORDER BY e.id DESC', ids) if can_see_exam(conn, u, e)]
    if active: rows = [e for e in rows if assignment_allows(active, e['course_id'], e['year_level'], e['subject'], e['class_set'])]
    return in_view(rows)


def _dash_results(u, a):
    """Read-only numbers for the dashboard charts. Uses the same records the Results page shows this user."""
    rows = _records(u, a)
    scored = [r for r in rows if r['total']]
    if not scored: return None
    avg = sum((r['earned'] or 0) / r['total'] * 100.0 for r in scored) / len(scored)
    pub = [r for r in rows if r['status'] == 'published']
    passed = sum(1 for r in pub if (r['remarks'] or '').strip().lower().startswith('pass'))
    failed = sum(1 for r in pub if (r['remarks'] or '').strip().lower().startswith('fail'))
    draft = sum(1 for r in rows if r['status'] == 'draft')
    total = len(rows); circ = 238.76; segs = []; used = 0.0
    for label, n, color in (('Passed', passed, '#14804a'), ('Failed', failed, '#b42318'), ('Draft', draft, '#e8a317')):
        if not n: continue
        segs.append({'label': label, 'count': n, 'pct': round(n * 100.0 / total), 'color': color, 'dash': round(circ * n / total, 2), 'off': round(-used, 2)})
        used += circ * n / total
    def mean(rs): return sum((r['earned'] or 0) / r['total'] * 100.0 for r in rs) / len(rs)
    bars = []
    if u['role'] == 'teacher':
        title = 'Average score per exam'; groups = {}
        for r in rows:                                   # newest first; keep the 6 most recent exams, shown oldest to newest
            if r['total']: groups.setdefault(r['activity_name'], []).append(r)
        for name, rs in list(groups.items())[:6][::-1]: bars.append((name, mean(rs)))
    elif u['role'] == 'admin':
        title = 'Average score per year level'; groups = {}
        for r in scored: groups.setdefault(r['year_level'] or 'Other', []).append(r)
        for name in sorted(groups, key=lambda k: YEARS.index(k) if k in YEARS else 99): bars.append((name, mean(groups[name])))
    else:
        title = 'Average score per course'; groups = {}
        names = {c['id']: (c['code'] or c['name']) for c in db().execute('SELECT id,name,code FROM courses').fetchall()}
        for r in scored: groups.setdefault(names.get(r['course_id'], 'Course'), []).append(r)
        for name in sorted(groups)[:8]: bars.append((name, mean(groups[name])))
    return {'avg': round(avg), 'total': total, 'passed': passed, 'failed': failed, 'draft': draft,
            'pass_rate': round(passed * 100.0 / (passed + failed)) if (passed + failed) else None, 'segs': segs,
            'bar_title': title, 'bars': [{'label': (n if len(n) <= 9 else n[:8] + '…'), 'full': n, 'value': round(v)} for n, v in bars]}


@app.route('/dashboard')
@login_required
def dashboard():
    u = current_user(); a = active_assignment(); stats = {}; recent = []; course_rows = []
    if u['role'] == 'teacher' and not a: return redirect(url_for('select_assignment'))
    if u['role'] == 'system_admin':
        conn = db()
        stats = {'Courses': _n('SELECT COUNT(*) n FROM courses'), 'Course Admins': _n("SELECT COUNT(*) n FROM users WHERE role='admin' AND status='approved'"),
                 'Teachers': _n("SELECT COUNT(*) n FROM users WHERE role='teacher' AND status='approved'"), 'Students': _n("SELECT COUNT(*) n FROM students WHERE COALESCE(reg_status,'approved')<>'pending'"),
                 'Pending applications': _n("SELECT COUNT(*) n FROM users WHERE status='pending' AND role IN ('teacher','admin')")}
        for c in conn.execute('SELECT * FROM courses ORDER BY name').fetchall():
            adm = conn.execute("SELECT full_name,status FROM users WHERE role='admin' AND course_id=? AND status IN ('approved','pending') ORDER BY status LIMIT 1", (c['id'],)).fetchone()
            course_rows.append(dict(c, admin=adm, **_course_usage(conn, c['id'])))
    elif u['role'] == 'admin':
        stats = {'Teachers': _n('SELECT COUNT(*) n FROM users WHERE role=\'teacher\' AND course_id=? AND status=\'approved\'', u['course_id']), 'Students': len(visible_students(u)),
                 'Pending teacher requests': _n('SELECT COUNT(*) n FROM users WHERE status=\'pending\' AND role=\'teacher\' AND course_id=?', u['course_id']),
                 'Academic records': len(_records(u))}
        _p = len(pending_students(u))
        if _p: stats['Pending student approvals'] = _p
    if u['role'] in ('admin', 'system_admin'):
        pass
    else:
        stats = {'Students in this class': len(visible_students(u, active=a)), 'Examinations': len(visible_exams(u, a)),
                 'Draft grades': len(_records(u, a, status='draft'))}
        recent = visible_exams(u, a)[:6]
        stats['Pending student approvals'] = len(pending_students(u))
        if not stats['Pending student approvals']: del stats['Pending student approvals']
        stats['Waiting for a class'] = len(unplaced_students(u))
        if not stats['Waiting for a class']: del stats['Waiting for a class']
    return render_template('dashboard.html', stats=stats, recent=recent, course_rows=course_rows, res=_dash_results(u, a))


# ---- approvals ---------------------------------------------------------------
@app.route('/requests')
@roles('admin', 'system_admin')
def requests_page():
    u = current_user(); conn = db(); ids = scope_cids(u); kinds = ('teacher', 'admin') if u['role'] == 'system_admin' else ('teacher',)
    rows = conn.execute(f"SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE status='pending' AND role IN ({','.join('?' * len(kinds))}) AND course_id {_in(ids)} ORDER BY role DESC, users.id",
                        (*kinds, *ids)).fetchall()
    reqs = {r['id']: conn.execute('SELECT q.year_level,q.class_set,s.name,s.code FROM teacher_requests q JOIN subjects s ON s.id=q.subject_id WHERE q.user_id=? ORDER BY q.year_level,q.class_set,s.code', (r['id'],)).fetchall() for r in rows}
    return render_template('requests.html', rows=rows, kinds=kinds, reqs=reqs)


@app.route('/requests/<int:uid>/<action>', methods=['POST'])
@roles('admin', 'system_admin')
def decide_request(uid, action):
    u = current_user(); conn = db(); t = conn.execute('SELECT * FROM users WHERE id=? AND status=\'pending\'', (uid,)).fetchone()
    if not t or action not in ('approve', 'reject'): abort(404)
    if u['role'] == 'system_admin': ok = t['role'] in ('teacher', 'admin')
    else: ok = t['role'] == 'teacher' and t['course_id'] == u['course_id'] and admin_allows(conn, u, t['course_id'], 'ALL', 'ALL')
    if not ok: abort(404)
    if action == 'approve':
        if t['role'] == 'admin' and conn.execute("SELECT 1 FROM users WHERE role='admin' AND course_id=? AND status='approved' AND id<>?", (t['course_id'], uid)).fetchone():
            flash('This course already has an approved Course Admin.', 'error'); return redirect(url_for('requests_page'))
        picks = []
        if t['role'] == 'teacher':
            for r in conn.execute('SELECT r.year_level,r.class_set,r.subject_id FROM teacher_requests r WHERE r.user_id=?', (uid,)).fetchall():
                sub = conn.execute('SELECT * FROM subjects WHERE id=?', (r['subject_id'],)).fetchone()
                if sub: picks.append((r['year_level'], sub, r['class_set']))
            bad = _pick_conflicts(conn, t['course_id'], picks, uid)
            if bad:
                flash('Cannot approve yet: ' + '; '.join(bad) + '. Remove that assignment from the other teacher first.', 'error'); return redirect(url_for('requests_page'))
        conn.execute('UPDATE users SET status=\'approved\', approved_by=? WHERE id=?', (u['id'], uid))
        if t['role'] == 'admin': _add_scopes(conn, uid, ['ALL'], ['ALL'])
        else: _save_picks(conn, uid, t['course_id'], picks)
        flash('Account approved.' + (f' {len(picks)} assignment(s) created from the application.' if t['role'] == 'teacher' else ''), 'success')
    else:
        conn.execute('UPDATE users SET status=\'rejected\' WHERE id=?', (uid,)); flash('Application rejected.', 'success')
    conn.commit()
    return redirect(url_for('requests_page'))


# ---- people management --------------------------------------------------------
def can_manage_user(u, t):
    if u['role'] == 'system_admin': return t['role'] in ('teacher', 'admin')
    if u['role'] == 'admin': return t['role'] == 'teacher' and t['course_id'] == u['course_id']
    return False


@app.route('/teachers')
@roles('admin', 'system_admin')
def teachers():
    u = current_user(); conn = db(); ids = scope_cids(u)
    rows = conn.execute(f'SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE role=\'teacher\' AND course_id {_in(ids)} ORDER BY courses.name, full_name', ids).fetchall()
    assigns = {r['id']: conn.execute('SELECT * FROM teacher_assignments WHERE teacher_id=? ORDER BY year_level,subject', (r['id'],)).fetchall() for r in rows}
    return render_template('teachers.html', rows=rows, assigns=assigns, new_cred=session.pop('new_cred', None), subj_map=subjects_map(conn))


def _subject_course(u):
    """Course Admin: own course. System Admin: the course picked with ?course= (needed to add)."""
    if u['role'] == 'admin': return u['course_id']
    c = sel_course(); return c['id'] if c else None


@app.route('/subjects')
@roles('admin', 'system_admin')
def subjects_page():
    u = current_user(); conn = db(); ids = scope_cids(u)
    rows = conn.execute(f'SELECT s.*, c.name course_name, c.code course_code, (SELECT COUNT(*) FROM teacher_assignments ta WHERE ta.course_id=s.course_id AND upper(ta.subject_code)=upper(s.code)) used FROM subjects s JOIN courses c ON c.id=s.course_id WHERE s.course_id {_in(ids)} ORDER BY c.name, s.code', ids).fetchall()
    rows = sorted(rows, key=lambda r: (r['course_name'], YEARS.index(r['year_level']) if r['year_level'] in YEARS else 99, SEMESTERS.index(r['semester']) if r['semester'] in SEMESTERS else 99, r['code']))   # grouped by year level; no-year (old) subjects last
    return render_template('subjects.html', rows=rows, add_cid=_subject_course(u))


@app.route('/subjects/new', methods=['POST'])
@roles('admin', 'system_admin')
def add_subject():
    u = current_user(); conn = db(); cid = _subject_course(u) if u['role'] == 'admin' else request.form.get('course_id', type=int)
    name = ' '.join(request.form.get('subject_name', '').split()); code = _clean_code(request.form.get('subject_code')); year = request.form.get('year_level', ''); sem = request.form.get('semester', '')
    if not cid or not conn.execute('SELECT 1 FROM courses WHERE id=?', (cid,)).fetchone(): flash('Choose a course first.', 'error')
    elif year not in YEARS: flash('Choose the Year Level of the subject.', 'error')
    elif sem not in SEMESTERS: flash('Choose the Semester of the subject.', 'error')
    elif not name: flash('Enter the Subject Name.', 'error')
    elif not code: flash('Enter the Subject Code.', 'error')
    elif len(name) > 80 or not CODE_RE.match(code): flash('Subject Name max 80 characters. Subject Code: letters, numbers, space, dash or dot (max 20).', 'error')
    elif conn.execute('SELECT 1 FROM subjects WHERE course_id=? AND upper(code)=?', (cid, code)).fetchone(): flash('That Subject Code already exists in this course.', 'error')
    else:
        conn.execute('INSERT INTO subjects(course_id,name,code,year_level,semester,created_at) VALUES(?,?,?,?,?,?)', (cid, name, code, year, sem, datetime.now().isoformat())); conn.commit()
        flash(f'Subject {name} ({code}) added to {year}.', 'success')
    return redirect(url_for('subjects_page', course=cid) if u['role'] == 'system_admin' else url_for('subjects_page'))


def _rename_in_settings(conn, cid, old, new):
    """Published-grade switches remember the subject NAME: keep them pointing at the renamed subject."""
    for key in [f'grades_scopes:{cid}'] + [r['key'] for r in conn.execute("SELECT key FROM settings WHERE key LIKE ?", (f'final_scopes:{cid}:%',)).fetchall()]:
        r = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        try: sc = json.loads(r['value']) if r else None
        except ValueError: sc = None
        if not sc: continue
        sc = [[new if (x[0] or '').strip().lower() == old.strip().lower() else x[0], x[1], x[2]] for x in sc]
        conn.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(sc), key))


@app.route('/subjects/<int:sid>/edit', methods=['POST'])
@roles('admin', 'system_admin')
def edit_subject(sid):
    """Change a subject's name, code, year level or semester. Teacher assignments, examinations and records that use it follow the change.
    Once a teacher is assigned or has applied, an already-set Year Level cannot change (assignments would end up under the wrong year)."""
    u = current_user(); conn = db(); s_ = conn.execute('SELECT * FROM subjects WHERE id=?', (sid,)).fetchone()
    if not s_ or (u['role'] == 'admin' and s_['course_id'] != u['course_id']): abort(404)
    f = request.form; name = ' '.join(f.get('subject_name', '').split()); code = _clean_code(f.get('subject_code')); year = f.get('year_level', ''); sem = f.get('semester', ''); cid = s_['course_id']
    used = conn.execute('SELECT (SELECT COUNT(*) FROM teacher_assignments WHERE course_id=? AND upper(subject_code)=upper(?))+(SELECT COUNT(*) FROM teacher_requests WHERE subject_id=?) n', (cid, s_['code'], sid)).fetchone()['n']
    if year not in YEARS: flash('Choose the Year Level of the subject.', 'error')
    elif sem not in SEMESTERS: flash('Choose the Semester of the subject.', 'error')
    elif not name: flash('Enter the Subject Name.', 'error')
    elif not code: flash('Enter the Subject Code.', 'error')
    elif len(name) > 80 or not CODE_RE.match(code): flash('Subject Name max 80 characters. Subject Code: letters, numbers, space, dash or dot (max 20).', 'error')
    elif conn.execute('SELECT 1 FROM subjects WHERE course_id=? AND upper(code)=? AND id<>?', (cid, code, sid)).fetchone(): flash('That Subject Code already exists in this course.', 'error')
    elif s_['year_level'] and s_['year_level'] != year and used: flash('This subject is already assigned or requested under its current Year Level, so the Year Level cannot be changed.', 'error')
    else:
        old_name, old_code = s_['name'], s_['code']
        try:
            conn.execute('UPDATE subjects SET name=?, code=?, year_level=?, semester=? WHERE id=?', (name, code, year, sem, sid))
            if (name, code) != (old_name, old_code):
                for tb in ('teacher_assignments', 'exams', 'grade_records', 'calc_grades'):
                    conn.execute(f'UPDATE {tb} SET subject=?, subject_code=? WHERE course_id=? AND upper(subject_code)=upper(?)', (name, code, cid, old_code))
                if name != old_name: _rename_in_settings(conn, cid, old_name, name)
            conn.commit(); flash(f'Subject updated: {name} ({code}) · {year} · {sem}.', 'success')
        except IntegrityError:
            conn.rollback(); flash('That Subject Code is already in use.', 'error')
    return redirect(request.referrer or url_for('subjects_page'))


@app.route('/subjects/<int:sid>/delete', methods=['POST'])
@roles('admin', 'system_admin')
def delete_subject(sid):
    """Only an UNUSED subject can be removed (no assignment, exam or record uses its code)."""
    u = current_user(); conn = db(); s_ = conn.execute('SELECT * FROM subjects WHERE id=?', (sid,)).fetchone()
    if not s_ or (u['role'] == 'admin' and s_['course_id'] != u['course_id']): abort(404)
    used = conn.execute('SELECT (SELECT COUNT(*) FROM teacher_assignments WHERE course_id=? AND upper(subject_code)=upper(?))+(SELECT COUNT(*) FROM exams WHERE course_id=? AND upper(subject_code)=upper(?))+(SELECT COUNT(*) FROM teacher_requests WHERE subject_id=?) n', (s_['course_id'], s_['code'], s_['course_id'], s_['code'], sid)).fetchone()['n']
    if used: flash('This subject is already used by a teacher assignment, application or examination, so it cannot be removed.', 'error')
    else: conn.execute('DELETE FROM subjects WHERE id=?', (sid,)); conn.commit(); flash('Subject removed.', 'success')
    return redirect(request.referrer or url_for('subjects_page'))


@app.route('/course-admins')
@roles('system_admin')
def course_admins():
    conn = db(); ids = scope_cids(current_user())
    rows = conn.execute(f"SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE role='admin' AND course_id {_in(ids)} ORDER BY courses.name", ids).fetchall()
    return render_template('admins.html', rows=rows, new_cred=session.pop('new_cred', None))


_YEAR_WORDS = {'1': 0, '1st': 0, 'first': 0, '2': 1, '2nd': 1, 'second': 1, '3': 2, '3rd': 2, 'third': 2, '4': 3, '4th': 3, 'fourth': 3}
_YW = '(1st|2nd|3rd|4th|first|second|third|fourth|[1-4])'


def parse_student_search(text):
    """Split one search box text into (year level, class set, irregular, summer, not placed, name / ID words).
    Examples: "1st year", "2nd year set b", "3rd year irregular", "summer", "juan cruz", "COL-23-0001"."""
    t = ' '.join((text or '').lower().replace(',', ' ').split())
    year = cset = None

    def take(pattern):
        nonlocal t
        m = re.search(pattern, t)
        if m: t = t[:m.start()] + ' ' + t[m.end():]
        return m

    irregular = bool(take(r'\birreg(ular)?\b'))
    summer = bool(take(r'\bsummer\b'))
    unplaced = bool(take(r'\bnot placed\b'))
    m = take(r'\b' + _YW + r'[ -]*(?:year|yr)\b') or take(r'\b(?:year|yr)[ -]*([1-4])\b')
    if m: year = YEARS[_YEAR_WORDS[m.group(1)]]
    # "set a" always means the set; a lone letter counts only right after a year, so middle initials in names stay names
    m = take(r'\bset[ -]*([a-e])\b') or (year and take(r'^\s*([a-e])\b'))
    if m: cset = 'Set ' + m.group(1).upper()
    return year, cset, irregular, summer, unplaced, t.split()


def student_matches_words(s, words):
    """Every word must be in the name, Student ID or email, in any order. "col 23 0001" also finds COL-23-0001."""
    if not words: return True
    hay = ' '.join((s[k] or '').lower() for k in ('full_name', 'student_code', 'email'))
    if all(w in hay for w in words): return True
    squash = lambda v: re.sub(r'[^a-z0-9]', '', v.lower())
    typed = squash(''.join(words))
    return typed.startswith('col') and typed in squash(s['student_code'] or '')


@app.route('/students')
@roles('admin', 'system_admin', 'teacher')
def students():
    u = current_user(); a = active_assignment(); conn = db(); args = request.args
    rows = visible_students(u, a)
    cn = {c['id']: c['name'] for c in conn.execute('SELECT * FROM courses')}
    extras = {}
    sem_by = {(r['course_id'], (r['code'] or '').upper()): r['semester'] for r in conn.execute('SELECT course_id, code, semester FROM subjects')}
    for x in conn.execute('SELECT * FROM student_extra_subjects ORDER BY year_level, subject').fetchall():
        d = dict(x); d['sem'] = sem_by.get((x['course_id'], (x['subject_code'] or '').upper())) or ''; extras.setdefault(x['student_id'], []).append(d)      # sem = semester of that subject
    year, cset, irregular, summer, unplaced, words = parse_student_search(args.get('q'))
    if args.get('set') in SETS: cset = args['set']
    irregular = irregular or args.get('type') == 'irregular'
    summer = summer or args.get('type') == 'summer'
    if year: rows = [s for s in rows if s['year_level'] == year]
    if cset: rows = [s for s in rows if s['class_set'] == cset]
    if unplaced: rows = [s for s in rows if is_unplaced(s)]
    # same rules as the Irregular / Summer badges in the list
    if irregular: rows = [s for s in rows if any(x['sem'] != 'Summer' for x in extras.get(s['id'], []))]
    if summer: rows = [s for s in rows if any(x['sem'] == 'Summer' and x['mode'] == 'add' for x in extras.get(s['id'], []))]
    rows = [s for s in rows if student_matches_words(s, words)]
    return render_template('students.html', rows=rows, cn=cn, args=args, pending=pending_students(u), unplaced=unplaced_students(u) if u['role'] == 'teacher' else [],
                           extras=extras, subj_map=subjects_map(conn))


def _student_or_404(sid):
    """A student record the current staff member is allowed to manage (same scope as the Students list)."""
    u = current_user(); conn = db()
    s = conn.execute('SELECT * FROM students WHERE id=?', (sid,)).fetchone()
    if not s: abort(404)
    if u['role'] == 'system_admin': return s
    if s['course_id'] != u['course_id'] or not can_see_student(conn, u, s): abort(404)
    if u['role'] == 'teacher' and not is_unplaced(s):
        a = active_assignment()
        if not a or not assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']): abort(404)
    return s


@app.route('/students/<int:sid>/edit', methods=['POST'])
@roles('admin', 'system_admin', 'teacher')
def edit_student(sid):
    u = current_user(); conn = db(); s = _student_or_404(sid); f = request.form
    name = ' '.join(f.get('full_name', '').split()); code = f.get('student_id', '').strip().upper(); year = f.get('year_level', ''); cset = f.get('class_set', '')
    try:
        if not name: raise ValueError('Student name is required.')
        if not ID_RE.fullmatch(code): raise ValueError('Student ID must follow COL-00-0000.')
        if year not in YEARS or cset not in SETS: raise ValueError('Choose a valid year level and class set.')
        if conn.execute('SELECT 1 FROM students WHERE student_code=? AND id!=?', (code, sid)).fetchone(): raise ValueError('That Student ID is already registered.')
        if not f.get('email', '').strip(): raise ValueError('Email is required.')
        email = _check_student_email(f.get('email'), sid)
        cid = s['course_id']
        if u['role'] == 'system_admin' and f.get('course_id', type=int) and f.get('course_id', type=int) != cid:
            new_c = f.get('course_id', type=int)
            if not conn.execute('SELECT 1 FROM courses WHERE id=?', (new_c,)).fetchone(): raise ValueError('Choose a valid course.')
            if conn.execute('SELECT 1 FROM grade_records WHERE student_id=? UNION SELECT 1 FROM results WHERE student_id=?', (sid, sid)).fetchone():
                raise ValueError('This student already has grades or scanned results in the current course, so the course cannot be changed.')
            cid = new_c
        if u['role'] == 'teacher' and not any(assignment_allows(x, s['course_id'], year, None, cset) for x in teacher_assignments(conn, u)): raise ValueError('That year level / class set is outside your assignment.')
        if u['role'] == 'admin' and not admin_allows(conn, u, s['course_id'], year, cset): raise ValueError('That year level / class set is outside your authorised scope.')
        sy_ = current_sy(conn) if (year, cset) != (s['year_level'], s['class_set']) else s['school_year']
        conn.execute('UPDATE students SET full_name=?, student_code=?, year_level=?, class_set=?, email=?, course_id=?, school_year=? WHERE id=?', (name, code, year, cset, email, cid, sy_, sid))
        conn.commit(); flash('Student record updated.', 'success')
    except ValueError as e: flash(str(e), 'error')
    except IntegrityError: flash('Duplicate Student ID or email.', 'error')
    return redirect(request.referrer or url_for('students'))


@app.route('/students/<int:sid>/extra-subject', methods=['POST'])
@roles('admin', 'system_admin')
def add_extra_subject(sid):
    """Irregular student (Course Admin only): add a subject from ANOTHER year level / set, or mark a home-class subject as not taken.
    The 'add' stays on the student after promotion, so the student keeps appearing in that subject until the Course Admin removes it."""
    conn = db(); s = _student_or_404(sid); f = request.form
    try:
        sub = conn.execute('SELECT * FROM subjects WHERE id=? AND course_id=?', (f.get('subject_id', type=int), s['course_id'])).fetchone()
        if not sub: raise ValueError('Choose a subject.')
        mode = 'skip' if f.get('mode') == 'skip' else 'add'
        if mode == 'skip':
            if is_unplaced(s): raise ValueError('Place the student in a year level and class set first.')
            if sub['year_level'] and sub['year_level'] != s['year_level']: raise ValueError(f"{sub['code']} is a {sub['year_level']} subject. A 'not taking' subject must belong to the student's own year level ({s['year_level']}).")
            year, cset = s['year_level'], s['class_set']
        else:
            year = sub['year_level'] if sub['year_level'] in YEARS else f.get('year_level', '')      # the subject decides its own year level
            cset = f.get('class_set', '')
            if year not in YEARS or cset not in SETS: raise ValueError('Choose the year level and class set of that subject.')
            if f.get('year_level') and sub['year_level'] in YEARS and f.get('year_level') != sub['year_level']: raise ValueError(f"{sub['code']} belongs to {sub['year_level']}, not {f.get('year_level')}.")
            if (year, cset) == (s['year_level'], s['class_set']): raise ValueError('That is already the student\'s own class. Use it only for a subject of another year level / class set.')
        conn.execute('INSERT OR IGNORE INTO student_extra_subjects(student_id,course_id,year_level,class_set,subject_code,subject,mode,created_at) VALUES(?,?,?,?,?,?,?,?)',
                     (sid, s['course_id'], year, cset, sub['code'], sub['name'], mode, datetime.now().isoformat())); conn.commit()
        flash(f"{s['full_name']} {'will also appear in' if mode == 'add' else 'is no longer listed in'} {sub['code']} \u00b7 {sub['name']} ({year} \u00b7 {cset}{', ' + sub['semester'] if sub['semester'] else ''}).", 'success')
        if mode == 'add' and not conn.execute('SELECT 1 FROM teacher_assignments WHERE course_id=? AND year_level=? AND class_set=? AND upper(subject_code)=upper(?)', (s['course_id'], year, cset, sub['code'])).fetchone():
            flash(f"Note: no teacher is assigned to {sub['code']} ({year} \u00b7 {cset}) yet. The student will show in that subject once a teacher is assigned.", 'info')
    except ValueError as e: flash(str(e), 'error')
    return redirect(request.referrer or url_for('students'))


@app.route('/students/<int:sid>/extra-subject/<int:xid>/remove', methods=['POST'])
@roles('admin', 'system_admin')
def remove_extra_subject(sid, xid):
    conn = db(); _student_or_404(sid)
    conn.execute('DELETE FROM student_extra_subjects WHERE id=? AND student_id=?', (xid, sid)); conn.commit(); flash('Removed.', 'success')
    return redirect(request.referrer or url_for('students'))


@app.route('/students/<int:sid>/approve', methods=['POST'])
@roles('admin', 'system_admin', 'teacher')
def approve_student(sid):
    """Approve a self-registered student: the student moves into the year level + class set they chose."""
    u = current_user(); conn = db(); s = conn.execute('SELECT * FROM students WHERE id=?', (sid,)).fetchone()
    if not s: abort(404)
    if not has_request(s): flash('This registration was already handled.', 'success'); return redirect(url_for('students'))
    if not can_review_student(conn, u, s): abort(404)
    sy = current_sy(conn)
    conn.execute("UPDATE students SET year_level=req_year, class_set=req_set, reg_status='approved', req_year=NULL, req_set=NULL, school_year=? WHERE id=? AND req_year IS NOT NULL", (sy, sid))
    conn.commit(); flash(f"{s['full_name']} was approved and added to {s['req_year']} \u00b7 {s['req_set']}.", 'success')
    return redirect(url_for('students'))


@app.route('/students/<int:sid>/reject', methods=['POST'])
@roles('admin', 'system_admin', 'teacher')
def reject_student(sid):
    """Reject a registration. The student can register again with the correct details."""
    u = current_user(); conn = db(); s = conn.execute('SELECT * FROM students WHERE id=?', (sid,)).fetchone()
    if not s: abort(404)
    if not has_request(s): flash('This registration was already handled.', 'success'); return redirect(url_for('students'))
    if not can_review_student(conn, u, s): abort(404)
    if not is_pending(s):      # a request to move to another year / set: the student simply stays where they are
        conn.execute('UPDATE students SET req_year=NULL, req_set=NULL WHERE id=?', (sid,))
        msg = f"Request rejected. {s['full_name']} stays in {s['year_level']} \u00b7 {s['class_set']}."
    elif s['self_registered']:
        conn.execute("DELETE FROM students WHERE id=? AND reg_status='pending'", (sid,)); msg = f"Registration of {s['full_name']} was rejected. The student can register again with the correct details."
    else:                      # a record a teacher created: keep it
        conn.execute("UPDATE students SET email=NULL, reg_status='approved', req_year=NULL, req_set=NULL WHERE id=? AND reg_status='pending'", (sid,)); msg = f"Registration of {s['full_name']} was rejected. The student can register again with the correct details."
    conn.commit(); flash(msg, 'success')
    return redirect(url_for('students'))


@app.route('/students/<int:sid>/place', methods=['POST'])
@roles('teacher')
def place_student(sid):
    """Teacher puts a self-registered student (no class yet) into the class they are working in."""
    conn = db(); s = _student_or_404(sid); a = active_assignment()
    if not is_unplaced(s): flash('This student is already in a class.', 'error')
    elif a['year_level'] not in YEARS or a['class_set'] not in SETS: flash('Select a year level and class set first.', 'error')
    else:
        conn.execute('UPDATE students SET year_level=?, class_set=?, school_year=? WHERE id=?', (a['year_level'], a['class_set'], current_sy(conn), sid)); conn.commit()
        flash(f"{s['full_name']} was added to {a['year_level']} \u00b7 {a['class_set']}.", 'success')
    return redirect(url_for('students'))


# ---- shared by promote / delete: which students may this person change, and the "save a copy first" file -------
NEXT_YEAR = {'1st Year': '2nd Year', '2nd Year': '3rd Year', '3rd Year': '4th Year'}
SAVE_WHY = {'promote': 'Students promoted to the next year', 'delete': 'Students deleted', 'graduate': 'Graduating students (4th Year)', 'year': 'School year cleared'}


def _manageable_students(u, ids):
    """The students out of `ids` that this staff member may manage (same scope rules as the Students list)."""
    conn = db(); out = []
    for i in dict.fromkeys(ids):
        s_ = conn.execute('SELECT * FROM students WHERE id=?', (i,)).fetchone()
        if not s_: continue
        if u['role'] != 'system_admin':
            if s_['course_id'] != u['course_id'] or not can_see_student(conn, u, s_): continue
            if u['role'] == 'teacher' and not is_unplaced(s_):
                a = active_assignment()
                if not a or not assignment_allows(a, s_['course_id'], s_['year_level'], None, s_['class_set']): continue
        out.append(s_)
    return out


def _students_sheets(conn, studs):
    """Excel / PDF content of the "save a copy" file: the students and every grade record they have."""
    ids = [x['id'] for x in studs]; by = {x['id']: x for x in studs}
    cn = {c['id']: c['name'] for c in conn.execute('SELECT id,name FROM courses')}
    rows1 = [[x['student_code'], x['full_name'], x['email'] or '', cn.get(x['course_id'], ''), x['year_level'] or '', x['class_set'] or '', x['school_year'] or ''] for x in studs]
    recs = conn.execute(f'SELECT * FROM grade_records WHERE student_id {_in(ids)} ORDER BY student_id, school_year, subject, COALESCE(record_date, created_at), id', ids).fetchall() if ids else []
    rows2 = [[by[r['student_id']]['student_code'], by[r['student_id']]['full_name'], r['school_year'] or '', r['year_level'] or '', r['class_set'] or '', r['subject'], r['subject_code'] or '', r['activity_name'], r['activity_type'],
              r['record_date'] or '', r['earned'], r['total'], r['computed_grade'], r['remarks'] or '', r['status']] for r in recs]
    return [('Students', ['Student ID', 'Full Name', 'Email', 'Course', 'Year Level', 'Class Set', 'School Year'], rows1, (14, 28, 30, 22, 11, 10, 12)),
            ('Records', ['Student ID', 'Full Name', 'School Year', 'Year', 'Set', 'Subject', 'Code', 'Activity', 'Type', 'Date', 'Earned', 'Total', 'Grade', 'Remarks', 'Status'], rows2, (13, 24, 11, 9, 8, 20, 9, 22, 11, 11, 7, 7, 7, 16, 10))]


@app.route('/students/backup-export', methods=['POST'])
@roles('admin', 'system_admin', 'teacher')
def students_backup_export():
    """The "Save to Excel / PDF" button shown before a delete or promote: laptop = Excel, phone = PDF."""
    u = current_user(); ids = [int(x) for x in request.form.getlist('ids') if x.isdigit()]
    studs = _manageable_students(u, ids)
    if not studs: abort(404)
    title = SAVE_WHY.get(request.form.get('why'), 'Saved copy')
    data, mt, name = make_file(request, title, _students_sheets(db(), studs), 'HFCFI_Saved_Copy_' + datetime.now().strftime('%Y-%m-%d'))
    return send_file(io.BytesIO(data), mimetype=mt, as_attachment=True, download_name=name)


@app.route('/students/<int:sid>/delete', methods=['GET', 'POST'])
@roles('admin', 'system_admin', 'teacher')
def delete_student(sid):
    """GET: "save a copy first" screen.  POST: delete, only after the copy was saved."""
    conn = db(); s = _student_or_404(sid)
    if request.method == 'POST':
        if request.form.get('saved') != '1':
            flash('Save a copy of the records first, then delete.', 'error'); return redirect(url_for('delete_student', sid=sid))
        try:
            if _backup_db: _backup_db('pre-delete-student')
            _purge_student(conn, sid)
            conn.commit(); flash(f"Student record deleted: {s['full_name']}.", 'success')
        except DBError:
            conn.rollback(); flash('Could not delete this student record.', 'error')
        return redirect(url_for('students'))
    return render_template('save_confirm.html', studs=[s], why='delete', title='Delete student', eyebrow='DELETE',
                           lead='This permanently deletes the student together with their grades and scanned results. Save a copy first.',
                           action_url=url_for('delete_student', sid=sid), action_label='Delete student', hidden={}, cancel_url=url_for('students'), danger=True, sets=None)


def _purge_student(conn, sid):
    """Delete a student together with their grades and scanned results (no commit)."""
    conn.execute('DELETE FROM calc_grades WHERE student_id=?', (sid,))   # saved Grade Calculator drafts
    conn.execute('DELETE FROM grade_records WHERE student_id=?', (sid,))
    conn.execute('DELETE FROM results WHERE student_id=?', (sid,))
    conn.execute('UPDATE scan_drafts SET verified_student_id=NULL, verified_code=NULL, id_confirmed=0 WHERE verified_student_id=?', (sid,))
    conn.execute('DELETE FROM students WHERE id=?', (sid,))


# ---- end-of-year cleanup (Course Admin only): promote, keep, delete / graduate ----------------------------
@app.route('/students/year-end')
@roles('admin')
def year_end():
    u = current_user(); conn = db(); sy = current_sy(conn)
    year = request.args.get('year') if request.args.get('year') in YEARS else YEARS[0]
    q = (request.args.get('q') or '').strip().lower()
    allv = [x for x in visible_students(u) if x['year_level'] in YEARS]
    studs = [x for x in allv if x['year_level'] == year and (not q or q in (x['full_name'] or '').lower() or q in (x['student_code'] or '').lower())]
    return render_template('year_end.html', sy=sy, next_sy=next_school_year(sy), started=setting(conn, 'school_year_started'),
                           deletable=[y for y in year_options() if y < sy or (y == sy and previous_year(conn, sy))],
                           year=year, studs=studs, q=q, next_year=NEXT_YEAR.get(year), year_counts={y: sum(1 for x in allv if x['year_level'] == y) for y in YEARS},
                           stale_n=sum(1 for x in studs if is_stale(x, sy)), cur_sy=sy,
                           irregular={r['student_id']: r['n'] for r in conn.execute("SELECT student_id, COUNT(*) n FROM student_extra_subjects x WHERE x.mode='add' AND NOT EXISTS (SELECT 1 FROM subjects b WHERE b.course_id=x.course_id AND b.code=x.subject_code AND b.semester='Summer') GROUP BY student_id")})


@app.route('/students/year-end/action', methods=['POST'])
@roles('admin')
def year_end_action():
    """promote: 1st -> 2nd -> 3rd -> 4th Year.  keep: same year again.  delete: remove (4th Year = graduate: save a copy, then delete).
    Promote and delete first show the "save a copy" screen (Excel on a laptop, PDF on a phone) and run only after it."""
    u = current_user(); conn = db(); f = request.form; sy = current_sy(conn)
    action = f.get('action', ''); year = f.get('year', '')
    if action not in ('promote', 'keep', 'delete'): abort(400)
    back = redirect(url_for('year_end', year=year if year in YEARS else None))
    ids = [int(x) for x in f.getlist('ids') if x.isdigit()]
    studs = _manageable_students(u, ids)
    if not studs: flash('Select at least one student first.', 'error'); return back
    new_set = f.get('new_set', '')
    if new_set and new_set not in SETS: flash('Choose a valid class set.', 'error'); return back
    ok, skipped = [], []
    for s_ in studs:
        if action == 'delete': ok.append(s_); continue
        if is_unplaced(s_): skipped.append((s_, 'not placed in a class yet')); continue
        if has_request(s_): skipped.append((s_, 'has a waiting registration: approve or reject it in Students first')); continue
        if action == 'promote' and s_['year_level'] not in NEXT_YEAR: skipped.append((s_, 'is in 4th Year: use Graduate (save a copy, then delete)')); continue
        if not is_stale(s_, sy): skipped.append((s_, f'is already registered for School Year {sy}: start the new school year first (below)')); continue
        ok.append(s_)
    names = lambda rows: '; '.join(f"{x['full_name'] if x else '?'} ({why})" for x, why in rows)
    if action != 'keep' and f.get('stage') != 'apply':
        if not ok or (skipped and action == 'promote'):
            flash(('Nothing selected can be promoted: ' if not ok else 'Remove these from your selection first: ') + names(skipped), 'error'); return back
        grad = action == 'delete' and all(x['year_level'] == '4th Year' for x in ok)
        label = {'promote': 'Promote to next year', 'delete': 'Graduate and delete' if grad else 'Delete'}[action]
        return render_template('save_confirm.html', studs=ok, why='graduate' if grad else action, title=label, eyebrow='YEAR-END CLEANUP',
                               lead={'promote': 'Each student moves ONE year up (1st to 2nd, 2nd to 3rd, 3rd to 4th). Student ID, account and all records are kept. They count as registered for School Year %s, so they do not register again.' % sy,
                                     'delete': 'These students and all their grades and scanned results will be permanently deleted. Save the copy first: it is the only copy you will have.'}[action],
                               action_url=url_for('year_end_action'), action_label=label, hidden={'action': action, 'year': year, 'stage': 'apply'},
                               cancel_url=url_for('year_end', year=year if year in YEARS else None), danger=action == 'delete', sets=SETS if action == 'promote' else None, new_set=new_set,
                               promote_to=NEXT_YEAR if action == 'promote' else None, skipped=skipped)
    if action == 'keep':
        if not ok: flash('Nobody to keep: ' + (names(skipped) or 'select students first.'), 'error'); return back
        conn.execute(f'UPDATE students SET school_year=? WHERE id {_in([x["id"] for x in ok])}', (sy, *[x['id'] for x in ok])); conn.commit()
        flash(f'{len(ok)} student(s) kept in the same year and registered for School Year {sy}.' + (f' Not included: {names(skipped)}.' if skipped else ''), 'success'); return back
    if skipped: flash('Nothing was changed. ' + names(skipped), 'error'); return back
    if f.get('saved') != '1': flash('Save a copy of the records first (Excel / PDF), then confirm.', 'error'); return back
    try:
        if _backup_db: _backup_db('pre-promote' if action == 'promote' else 'pre-delete-students')
        if action == 'promote':
            now = datetime.now().isoformat()
            for s_ in ok:
                ty = NEXT_YEAR[s_['year_level']]; ts = new_set or s_['class_set']
                cur = conn.execute('UPDATE students SET year_level=?, class_set=?, school_year=? WHERE id=? AND year_level=?', (ty, ts, sy, s_['id'], s_['year_level']))
                if cur.rowcount != 1: raise RuntimeError('A student record changed while promoting.')
                conn.execute('INSERT INTO promotion_log(student_id,teacher_id,from_year,from_set,to_year,to_set,created_at) VALUES(?,?,?,?,?,?,?)', (s_['id'], u['id'], s_['year_level'], s_['class_set'], ty, ts, now))
            msg = f'{len(ok)} student(s) promoted. They now appear in their new year level (same class set unless you changed it) and in the subjects of that year.'
        else:
            for s_ in ok: _purge_student(conn, s_['id'])
            msg = f'{len(ok)} student(s) deleted.'
        conn.commit(); flash(msg, 'success')
    except Exception:
        conn.rollback(); flash('This failed and no student was changed.', 'error')
    return back


@app.route('/students/year-end/save-year', methods=['POST'])
@roles('admin')
def save_school_year():
    """"Save a copy" of a school year's examinations and scores before the Course Admin deletes that year."""
    u = current_user(); conn = db(); t = (request.form.get('school_year') or '').strip()
    if not valid_school_year(t): abort(400)
    ex = 'SELECT id FROM exams WHERE school_year=? AND course_id=?'
    recs = conn.execute(f'SELECT g.*, s.full_name, s.student_code FROM grade_records g JOIN students s ON s.id=g.student_id WHERE (g.school_year=? AND g.course_id=?) OR g.exam_id IN ({ex}) ORDER BY g.subject, s.full_name, COALESCE(g.record_date, g.created_at)', (t, u['course_id'], t, u['course_id'])).fetchall()
    exams_ = conn.execute('SELECT e.*, us.full_name teacher_name FROM exams e JOIN users us ON us.id=e.teacher_id WHERE e.school_year=? AND e.course_id=? ORDER BY e.subject, COALESCE(e.exam_date, e.created_at)', (t, u['course_id'])).fetchall()
    sheets = [('Examinations', ['Subject', 'Code', 'Examination', 'Type', 'Year', 'Set', 'Date', 'Items', 'Teacher'],
               [[e['subject'], e['subject_code'] or '', e['exam_name'], e['exam_type'] or '', e['year_level'] or '', e['class_set'] or '', e['exam_date'] or '', e['item_count'], e['teacher_name']] for e in exams_], (22, 10, 26, 12, 9, 8, 11, 7, 22)),
              ('Scores', ['Student ID', 'Student Name', 'Year', 'Set', 'Subject', 'Activity', 'Type', 'Date', 'Earned', 'Total', 'Grade', 'Remarks', 'Status'],
               [[r['student_code'], r['full_name'], r['year_level'] or '', r['class_set'] or '', r['subject'], r['activity_name'], r['activity_type'], r['record_date'] or '', r['earned'], r['total'], r['computed_grade'], r['remarks'] or '', r['status']] for r in recs], (13, 24, 9, 8, 20, 22, 11, 11, 7, 7, 7, 16, 10))]
    data, mt, name = make_file(request, f'School Year {t}: examinations and scores', sheets, f'HFCFI_SchoolYear_{t}')
    return send_file(io.BytesIO(data), mimetype=mt, as_attachment=True, download_name=name)


@app.route('/students/year-end/start', methods=['POST'])
@roles('admin')
def start_school_year():
    """Begin a new school year. Nothing is deleted: every student simply counts as 'not re-registered' until they register again."""
    conn = db(); new = (request.form.get('school_year') or '').strip(); old = current_sy(conn)
    if not valid_school_year(new): flash('Enter the school year like 2027-2028.', 'error')
    elif new == old: flash(f'School Year {new} is already the current school year.', 'error')
    elif request.form.get('confirm') != '1': flash('Tick the confirmation box first.', 'error')
    else:
        for k, v in (('school_year_prev', old), ('school_year', new), ('school_year_started', datetime.now().strftime('%Y-%m-%d'))):
            conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (k, v))
        for pat in ('grades_released:%', 'grades_scopes:%'):        # grades are hidden again: students see points only until released
            conn.execute('DELETE FROM settings WHERE key LIKE ?', (pat,))
        conn.commit()
        flash(f'School Year {new} started. Students register again (or a teacher approves / adds them). Nothing was deleted. Grade releases were reset: students see points only until the teacher releases grades again.', 'success')
    return redirect(url_for('year_end'))


def previous_year(conn, sy):
    """The year to go back to when the current school year is removed (None if there is no earlier one)."""
    p = setting(conn, 'school_year_prev')
    if valid_school_year(p) and p < sy: return p
    rows = conn.execute('SELECT school_year FROM students UNION SELECT school_year FROM exams UNION SELECT school_year FROM grade_records')
    return max((r['school_year'] for r in rows if valid_school_year(r['school_year']) and r['school_year'] < sy), default=None)


@app.route('/students/year-end/delete-year', methods=['POST'])
@roles('admin')
def delete_school_year():
    """Remove a school year. Students are never deleted."""
    u = current_user(); conn = db(); sy = current_sy(conn); t = (request.form.get('school_year') or '').strip()
    back = redirect(url_for('year_end'))
    if (request.form.get('confirm') or '').strip() != 'DELETE': flash('Type DELETE to confirm.', 'error'); return back
    if not valid_school_year(t) or t > sy: flash('Choose a school year to delete.', 'error'); return back
    prev = previous_year(conn, sy)
    if t == sy and not prev: flash('This is the only school year, so it cannot be deleted.', 'error'); return back
    if t != sy and request.form.get('saved') != '1': flash('Save a copy of that school year first (Excel / PDF), then delete it.', 'error'); return back
    if _backup_db: _backup_db('pre-delete-school-year')
    if t == sy:      # undo the current year: nothing is lost, everything in it goes back to the previous year
        for tb in ('students', 'exams', 'grade_records'):
            conn.execute(f'UPDATE {tb} SET school_year=? WHERE school_year=?', (prev, t))
        conn.execute("UPDATE settings SET value=? WHERE key='school_year'", (prev,))
        conn.execute("DELETE FROM settings WHERE key IN ('school_year_prev','school_year_started')")
        msg = f'School Year {t} removed. The current school year is {prev} again. No student or record was deleted.'
    else:            # an old year: its exams and scores in this course are deleted, students stay
        a = (t, u['course_id'])
        ex = 'SELECT id FROM exams WHERE school_year=? AND course_id=?'
        conn.execute(f'DELETE FROM grade_records WHERE (school_year=? AND course_id=?) OR exam_id IN ({ex})', a + a)
        conn.execute(f'DELETE FROM results WHERE exam_id IN ({ex})', a)
        conn.execute('DELETE FROM exams WHERE school_year=? AND course_id=?', a)
        conn.execute("UPDATE students SET school_year='' WHERE school_year=? AND course_id=?", a)
        msg = f'School Year {t} deleted with its examinations and scores. No student was deleted.'
    conn.commit(); session.pop('view_sy', None); flash(msg, 'success')
    return back


@app.route('/accounts/new/<role>', methods=['POST'])
@roles('admin', 'system_admin', 'teacher')
def create_account(role):
    """System Admin adds Course Admins only; a Course Admin adds Teachers of their course (all active immediately).
    A Teacher adds student records (no login needed)."""
    u = current_user(); conn = db(); f = request.form
    allowed = {'system_admin': ('admin',), 'admin': ('teacher',), 'teacher': ('student',)}[u['role']]
    if role not in allowed: abort(403)
    name = ' '.join(f.get('full_name', '').split())
    cid = f.get('course_id', type=int) if u['role'] == 'system_admin' else u['course_id']
    back = {'teacher': 'teachers', 'student': 'students', 'admin': 'course_admins'}[role]
    try:
        if not name: raise ValueError('Student name is required.' if role == 'student' else 'Full name is required.')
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
            if not (f.get('email') or '').strip(): raise ValueError('Email is required.')
            email = _check_student_email(f.get('email'))
            err = _dup_error(conn, role, None, cid, code)
            if err: raise ValueError(err)
            conn.execute('INSERT INTO students(student_code,full_name,course_id,year_level,class_set,created_by,created_at,school_year,email) VALUES(?,?,?,?,?,?,?,?,?)',
                         (code, name, cid, years[0], sets[0], u['id'], datetime.now().isoformat(), current_sy(conn), email))
            conn.commit(); flash('Student record added. The student can sign in with this email and the Student ID to see published grades.', 'success')
        else:
            email = (f.get('email', '').strip().lower()) or None; pw = _generate_password()
            if not email or not EMAIL_RE.match(email): raise ValueError('Enter a valid email address.')
            if role == 'admin':
                if conn.execute("SELECT 1 FROM users WHERE role='admin' AND course_id=? AND status IN ('approved','pending')", (cid,)).fetchone(): raise ValueError('This course already has a Course Admin (or one waiting for approval).')
                if conn.execute("SELECT 1 FROM users WHERE role='admin' AND lower(email)=lower(?) AND status IN ('approved','pending')", (email,)).fetchone(): raise ValueError('This email already has a Course Admin account.')
            elif conn.execute("SELECT 1 FROM users WHERE role='teacher' AND lower(email)=lower(?) AND status IN ('approved','pending')", (email,)).fetchone(): raise ValueError('This email already has a Teacher account or pending application.')
            err = _dup_error(conn, role, email, cid)
            if err: raise ValueError(err)
            picks = _parse_picks(conn, f, cid) if role == 'teacher' else []
            if role == 'teacher':
                bad = _pick_conflicts(conn, cid, picks)
                if bad: raise ValueError('Not available: ' + '; '.join(bad) + '.')
                if u['role'] == 'admin' and not all(admin_allows(conn, u, cid, y, st) for y, _s, st in picks): raise ValueError('Outside your authorised year levels / class sets.')
            cur = conn.execute('INSERT INTO users(full_name,email,password_hash,role,status,course_id,approved_by,created_at) VALUES(?,?,?,?,?,?,?,?)',
                               (name, email, generate_password_hash(pw), role, 'approved', cid, u['id'], datetime.now().isoformat()))
            if role == 'admin': _add_scopes(conn, cur.lastrowid, ['ALL'], ['ALL'])
            else: _save_picks(conn, cur.lastrowid, cid, picks)
            conn.commit(); session['new_cred'] = {'role': role, 'email': email, 'password': pw}; flash(f'{ROLE_LABEL[role]} account created and active. Copy the password below and give it to the user.', 'success')
    except ValueError as e: flash(str(e), 'error')
    except IntegrityError: flash('Duplicate email or Student ID.', 'error')
    return redirect(url_for(back))


@app.route('/teachers/<int:tid>/assign', methods=['POST'])
@roles('admin', 'system_admin')
def add_assignment(tid):
    u = current_user(); conn = db(); t = conn.execute('SELECT * FROM users WHERE id=? AND role=\'teacher\'', (tid,)).fetchone()
    if not t or not can_manage_user(u, t): abort(404)
    try:
        picks = _parse_picks(conn, request.form, t['course_id'])
        if u['role'] == 'admin' and not all(admin_allows(conn, u, t['course_id'], y, st) for y, _s, st in picks): raise ValueError('Outside your authorised year levels / class sets.')
        bad = _pick_conflicts(conn, t['course_id'], picks, tid)
        if bad: raise ValueError('Not available: ' + '; '.join(bad) + '.')
        _save_picks(conn, tid, t['course_id'], picks); conn.commit(); flash('Assignment added.', 'success')
    except ValueError as e: flash(str(e), 'error')
    return redirect(request.referrer or url_for('teachers'))


@app.route('/assignments/<int:aid>/delete', methods=['POST'])
@roles('admin', 'system_admin')
def delete_assignment(aid):
    u = current_user(); conn = db(); a = conn.execute('SELECT * FROM teacher_assignments WHERE id=?', (aid,)).fetchone()
    if not a or (u['role'] == 'admin' and not admin_allows(conn, u, a['course_id'], a['year_level'], a['class_set'])): abort(404)
    conn.execute('DELETE FROM teacher_assignments WHERE id=?', (aid,)); conn.commit(); flash('Assignment removed.', 'success')
    return redirect(request.referrer or url_for('teachers'))


@app.route('/users/<int:uid>/<action>', methods=['POST'])
@roles('admin', 'system_admin')
def manage_user(uid, action):
    u = current_user(); conn = db(); t = conn.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    if not t or t['id'] == u['id'] or not can_manage_user(u, t): abort(404)
    if action == 'deactivate': conn.execute('UPDATE users SET status=\'disabled\' WHERE id=?', (uid,))
    elif action == 'activate': conn.execute('UPDATE users SET status=\'approved\' WHERE id=? AND status=\'disabled\'', (uid,))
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
    if f.get('use_mt'):
        n = f.get('mt_items', type=int); ch = f.get('mt_choices', type=int)
        if not n or not 1 <= n <= mx or ch not in range(2, 11): return None, 'Check the number of items and choices of the Matching Type part.'
        secs.append({'type': 'MT', 'count': n, 'choices': ch})
    if not secs: return None, 'Choose Multiple Choice, True or False, Matching Type, or a combination.'
    if sum(s['count'] for s in secs) > mx: return None, f'The total number of items cannot be more than {mx}.'
    return secs, ''


def _form_sections(f):
    """Parts shown again on a form that failed validation (keeps what the teacher typed)."""
    out = []
    if f.get('use_mc'): out.append({'type': 'MC', 'count': f.get('mc_items', type=int) or 30, 'choices': f.get('mc_choices', type=int) or 4})
    if f.get('use_tf'): out.append({'type': 'TF', 'count': f.get('tf_items', type=int) or 10})
    if f.get('use_mt'): out.append({'type': 'MT', 'count': f.get('mt_items', type=int) or 10, 'choices': f.get('mt_choices', type=int) or 5})
    return out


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
        out.append({'title': ('Part ' + roman[k] + ' · ' if len(secs) > 1 else '') + LAYOUT.part_title(lab).title() + f" · items {pos}–{pos + s['count'] - 1}", 'start': pos, 'count': s['count'], 'labels': str(lab), 'type': s['type']}); pos += s['count']
    return out


@app.route('/exams')
@roles('teacher')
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
    u = current_user(); a = active_assignment(); conn = db(); mx = MAX_ITEMS_SAFETY
    f = request.form; secs = [{'type': 'MC', 'count': 30, 'choices': 4}]; chosen = {}
    if request.method == 'POST':
        secs, err = _parse_sections(f, mx)
        year = a['year_level'] if a['year_level'] != 'ALL' else f.get('year_level'); cset = a['class_set'] if a['class_set'] != 'ALL' else f.get('class_set')
        try: subject = _subject_value(a, f)
        except ValueError as ex_: subject = None; subj_err = str(ex_)
        exam_name = (f.get('exam_name') or '').strip()
        kind = _normalize_exam_type(f.get('exam_type'))
        ans = None
        if not err:
            labels = [lab for s in secs for lab in [LAYOUT.sec_labels(s)] * s['count']]
            ans = _answers_from_form(labels)
        if year not in YEARS or cset not in SETS: flash('Choose a valid year level and class set.', 'error')
        elif subject is None: flash(subj_err, 'error')
        elif not exam_name: flash('Enter the examination name.', 'error')
        elif len(exam_name) > 120: flash('Examination name must be 120 characters or fewer.', 'error')
        elif kind is None: flash('Choose a valid examination type.', 'error')
        elif kind in SEPARATE and year != MOCK_YEAR: flash('Mock Exam (pre-board) is for 4th Year only.', 'error')
        elif err: flash(err, 'error')
        elif ans is None: flash('Select exactly one correct answer for every item. The key cannot be saved while any item is missing.', 'error')
        else:
            n = sum(s['count'] for s in secs)
            cur = conn.execute('INSERT INTO exams(exam_name,exam_type,subject,item_count,teacher_id,course_id,created_at,year_level,class_set,exam_date,sections,subject_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                               (exam_name, kind, subject, n, u['id'], a['course_id'], datetime.now().isoformat(), year, cset, f.get('exam_date') or datetime.now().strftime('%Y-%m-%d'), json.dumps(secs), a['subject_code']))
            conn.executemany('INSERT INTO answer_keys(exam_id,item_no,correct_answer) VALUES(?,?,?)', [(cur.lastrowid, i + 1, x) for i, x in enumerate(ans)])
            conn.commit(); flash('Examination and answer key saved. You can now generate the answer sheet below.', 'success'); return redirect(url_for('edit_key', eid=cur.lastrowid) + '#generate')
        secs = _form_sections(f) or secs
        chosen = {k[7:]: v for k, v in f.items() if k.startswith('answer_')}
    return render_template('create_exam.html', max_items=mx, today=datetime.now().strftime('%Y-%m-%d'), secs=secs, chosen=chosen, form=f)


def _exam_or_404(eid, *roles_ok):
    u = current_user(); e = db().execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone()
    if not e or not can_see_exam(db(), u, e): abort(404)
    if u['role'] == 'teacher':      # a teacher only works with exams of the class they selected (even their own exams elsewhere)
        a = active_assignment()
        if not a or not assignment_allows(a, e['course_id'], e['year_level'], e['subject'], e['class_set']): abort(404)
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
        c = cfg(conn, e['course_id'])
        for r in conn.execute('SELECT * FROM results WHERE exam_id=?', (eid,)).fetchall():
            sa = json.loads(r['answers_json'] or '[]'); sc = sum(1 for p, k in zip(sa, ans) if p and p == k); pct = round(sc / len(ans) * 100, 2)
            kind = e['exam_type'] or 'Quiz'; gr = grade_for(sc, len(ans), c, kind)
            conn.execute('UPDATE results SET score=?,percentage=?,remarks=? WHERE id=?', (sc, pct, remarks_for(gr, c, kind), r['id']))
            conn.execute("UPDATE grade_records SET earned=?,total=?,computed_grade=?,remarks=?,updated_at=? WHERE exam_id=? AND student_id=? AND status='draft'", (sc, len(ans), gr, remarks_for(gr, c, kind), datetime.now().isoformat(), eid, r['student_id'])).rowcount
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
    e = _exam_or_404(eid); _owner_or_403(e); conn = db(); mx = MAX_ITEMS_SAFETY
    n_res = conn.execute('SELECT COUNT(*) n FROM results WHERE exam_id=?', (eid,)).fetchone()['n']
    locked = n_res > 0                                  # items/choices cannot change once students have saved results
    f = request.form; secs = LAYOUT.get_sections(e)
    a_ = active_assignment(); fixed = ((a_['subject'] if a_ else '') or '').strip(); subject_locked = (bool(fixed) and fixed not in ('*', 'ALL')) or bool(e['subject_code'])
    if request.method == 'POST':
        subject = e['subject'] if subject_locked else (f.get('subject') or '').strip()
        new, err = (secs, '') if locked else _parse_sections(f, mx)
        exam_name = (f.get('exam_name') or '').strip()
        kind = _normalize_exam_type(f.get('exam_type'))
        if not subject: flash('Enter the subject.', 'error')
        elif not exam_name: flash('Enter the examination name.', 'error')
        elif len(exam_name) > 120: flash('Examination name must be 120 characters or fewer.', 'error')
        elif kind is None: flash('Choose a valid examination type.', 'error')
        elif kind in SEPARATE and e['year_level'] != MOCK_YEAR: flash('Mock Exam (pre-board) is for 4th Year only.', 'error')
        elif len(subject) > 80: flash('Subject must be 80 characters or fewer.', 'error')
        elif err: flash(err, 'error')
        else:
            date = f.get('exam_date') or e['exam_date']
            if locked or new == secs:
                conn.execute('UPDATE exams SET exam_name=?,subject=?,exam_type=?,exam_date=? WHERE id=?', (exam_name, subject, kind, date, eid))
                conn.execute('UPDATE grade_records SET activity_type=? WHERE exam_id=?', (kind, eid)); conn.commit()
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
            conn.execute('UPDATE exams SET exam_name=?,subject=?,exam_type=?,exam_date=?,item_count=?,sections=? WHERE id=?', (exam_name, subject, kind, date, sum(s_['count'] for s_ in new), json.dumps(new), eid))
            conn.execute('UPDATE grade_records SET activity_type=? WHERE exam_id=?', (kind, eid))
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
    c = db().execute('SELECT name, code FROM courses WHERE id=?', (e['course_id'],)).fetchone()
    course = c['name']
    return {'course': course, 'course_code': c['code'] or '', 'year_set': f"{e['year_level'] or '-'} / {e['class_set'] or '-'}", 'subject': subj_label(e), 'date': e['exam_date'] or (e['created_at'] or '')[:10]}


@app.route('/exams/<int:eid>/sheet')
@roles('teacher')
def sheet_pdf(eid):
    e = _exam_or_404(eid)
    if not _key_complete(db(), e): abort(400, 'Answer key is incomplete; complete every answer before generating the sheet.')
    data = make_answer_sheet(e, _sheet_info(e))
    return send_file(io.BytesIO(data), mimetype='application/pdf', as_attachment=request.args.get('download') == '1', download_name=f'AnswerSheet_{re.sub(r"[^A-Za-z0-9]+", "_", e["subject"])}.pdf')


@app.route('/exams/<int:eid>/sheet-preview')
@roles('teacher')
def sheet_preview(eid):
    e = _exam_or_404(eid)
    return render_template('sheet_preview.html', exam=e, pages=LAYOUT.page_count(e['item_count']))


# ---- academic records / grades ----------------------------------------------------
def view_sy():
    """School year being viewed. Staff and students follow the current year unless they switch; System Admin sees all."""
    v = session.get('view_sy')
    if v == 'all' or (v and v in year_options()): return v    # a deleted year falls back to the default
    u = current_user()
    return 'all' if u and u['role'] == 'system_admin' else current_sy(db())


def in_view(rows):
    v = view_sy()
    return list(rows) if v == 'all' else [r for r in rows if r['school_year'] == v]


def year_options():
    conn = db(); u = current_user(); st = None if u else current_student()
    if st:   # only years in which this student has a released record
        rows = conn.execute("SELECT DISTINCT school_year FROM grade_records WHERE student_id=? AND status='published'", (st['id'],))
    elif u:
        rows = conn.execute('SELECT school_year FROM exams UNION SELECT school_year FROM grade_records')
    else: return []
    return sorted({current_sy(conn)} | {r['school_year'] for r in rows if r['school_year']}, reverse=True)


@app.route('/view-year')
def switch_year():
    v = request.args.get('sy', '')
    if v == current_sy(db()) and not (current_user() or {'role': ''})['role'] == 'system_admin': session.pop('view_sy', None)
    elif v == 'all' or valid_school_year(v): session['view_sy'] = v
    nxt = request.args.get('next', '')
    return redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') and '\\' not in nxt else url_for('login'))


def _records(u, a=None, status=None, args=None):
    conn = db(); args = args or {}; ids = scope_cids(u)
    rows = [r for r in conn.execute(f'SELECT * FROM grade_records WHERE course_id {_in(ids)} ORDER BY id DESC', ids) if can_see_record(conn, u, r)]
    rows = in_view(rows)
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
    cn = {c['id']: c['name'] for c in conn.execute('SELECT id,name FROM courses')}
    return [dict(r, student_name=st[r['student_id']]['full_name'], student_code=st[r['student_id']]['student_code'], course_name=cn.get(r['course_id'], '')) for r in rows]


def group_scores(rows, year_key='year_level', set_key='class_set'):
    """One block per Year Level + Class Set + Subject, so scores and grades of different classes are never mixed."""
    groups = {}
    for r in rows:
        groups.setdefault((r.get(year_key) or '', r.get(set_key) or '', r.get('subject') or ''), []).append(r)
    order = lambda k: (YEARS.index(k[0]) if k[0] in YEARS else 99, k[2].lower(), k[1])
    return [{'year': k[0], 'set': k[1], 'subject': k[2], 'rows': groups[k]} for k in sorted(groups, key=order)]


def sort_records(rows):
    """Inside a block: Quiz, Unit Test, Exam, Mock Exam; then each activity; then student name."""
    order = {'Quiz': 0, 'Unit Test': 1, 'Exam': 2, 'Mock Exam': 3}
    return sorted(rows, key=lambda r: (order.get(r['activity_type'], 9), r['record_date'] or '', (r['activity_name'] or '').lower(), r['student_name'].lower()))


app.jinja_env.globals.update(group_scores=group_scores, sort_records=sort_records)


@app.route('/results')
@login_required
def results():
    u = current_user()
    if u['role'] == 'system_admin': return redirect(url_for('dashboard'))   # Academics: Course Admin and Teacher only
    a = active_assignment(); rows = _decorate(_records(u, a, args=request.args))
    rel = bool(a) and [a['subject'], a['year_level'], a['class_set']] in class_scopes(db(), a['course_id'])
    s_ = db().execute('SELECT semester FROM subjects WHERE course_id=? AND lower(name)=lower(?)', (a['course_id'], (a['subject'] or '').strip())).fetchone() if a else None
    return render_template('results.html', semester=s_['semester'] if s_ else None, rows=rows, students=visible_students(u, active=a), c=cfg(db(), a['course_id'] if a else None), args=request.args, class_released=rel,
                           final_on=bool(a) and [a['subject'], a['year_level'], a['class_set']] in final_scopes(db(), a['course_id'], current_sy(db())))


def _record_class(conn, s, a):
    """(year level, class set) a grade record belongs to. Regular student: own class. Irregular student added to a subject of
    another year / set: the class of that subject, so the teacher of that subject sees the record (and it survives promotion)."""
    if assignment_allows(a, s['course_id'], s['year_level'], None, s['class_set']): return s['year_level'], s['class_set']
    for r in extra_rows(conn, s['id']):
        if r['mode'] == 'add' and assignment_allows(a, s['course_id'], r['year_level'], r['subject'], r['class_set']): return r['year_level'], r['class_set']
    return s['year_level'], s['class_set']


def _form_record(f, a, u, rid=None):
    conn = db(); sid = f.get('student_id', type=int); s = conn.execute('SELECT * FROM students WHERE id=?', (sid,)).fetchone()
    if not s or not in_active_class(conn, s, a): raise ValueError('Choose a student from your selected class.')
    ry, rs = _record_class(conn, s, a)      # home class, or the class of the subject an irregular student was added to
    name = f.get('activity_name', '').strip(); typ = f.get('activity_type')
    if not name or typ not in ACTIVITY_TYPES: raise ValueError('Enter the activity name and type.')
    if typ in SEPARATE and ry != MOCK_YEAR: raise ValueError('Mock Exam (pre-board) is for 4th Year only.')
    try: earned = float(f.get('earned')); total = float(f.get('total'))
    except (TypeError, ValueError): raise ValueError('Earned and total points must be numbers.')
    if total <= 0 or earned < 0 or earned > total: raise ValueError('Earned points must be between 0 and the total possible points.')
    c = cfg(conn, s['course_id']); gr = grade_for(earned, total, c, typ)
    return dict(student_id=sid, course_id=s['course_id'], year_level=ry, class_set=rs, subject=_subject_value(a, f), subject_code=(a['subject_code'] if (a['subject'] or '') not in ('*', 'ALL') else None), activity_name=name, activity_type=typ,
                record_date=f.get('record_date') or datetime.now().strftime('%Y-%m-%d'), earned=earned, total=total, computed_grade=gr, remarks=f.get('remarks', '').strip() or remarks_for(gr, c, typ))


@app.route('/records/new', methods=['GET', 'POST'])
@app.route('/records/<int:rid>/edit', methods=['GET', 'POST'])
@roles('teacher')
def record_form(rid=None):
    u = current_user(); a = active_assignment(); conn = db(); rec = None; preview = None
    if not rid:   # records are created by scanning only; manual adding was removed
        flash('Scores are added automatically when you scan answer sheets. Publish them from Academic Records.', 'info'); return redirect(url_for('results'))
    if rid:
        rec = conn.execute('SELECT * FROM grade_records WHERE id=?', (rid,)).fetchone()
        if not rec or not can_see_record(conn, u, rec) or not assignment_allows(a, rec['course_id'], rec['year_level'], rec['subject'], rec['class_set']): abort(404)
    if request.method == 'POST':
        act = request.form.get('action', 'draft')
        try:
            d = _form_record(request.form, a, u); preview = d['computed_grade']
            if act == 'calculate': flash(f'Computed grade: {preview}', 'info'); return render_template('record_form.html', rec=dict(request.form), rid=rid, students=visible_students(u, active=a), c=cfg(conn, a['course_id'] if a else None), preview=preview)
            if act == 'publish' and request.form.get('confirm_publish') != 'yes': raise ValueError('Tick the confirmation box before publishing.')
            status = 'published' if act == 'publish' else 'draft'; now = datetime.now().isoformat()
            if rid:
                conn.execute('UPDATE grade_records SET student_id=?,course_id=?,year_level=?,class_set=?,subject=?,subject_code=?,activity_name=?,activity_type=?,record_date=?,earned=?,total=?,computed_grade=?,remarks=?,status=?,updated_at=?,published_at=? WHERE id=?',
                             (d['student_id'], d['course_id'], d['year_level'], d['class_set'], d['subject'], d['subject_code'], d['activity_name'], d['activity_type'], d['record_date'], d['earned'], d['total'], d['computed_grade'], d['remarks'], status, now, now if status == 'published' else None, rid))
            else:
                conn.execute('INSERT INTO grade_records(student_id,teacher_id,course_id,year_level,class_set,subject,subject_code,activity_name,activity_type,record_date,earned,total,computed_grade,remarks,status,created_at,updated_at,published_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             (d['student_id'], u['id'], d['course_id'], d['year_level'], d['class_set'], d['subject'], d['subject_code'], d['activity_name'], d['activity_type'], d['record_date'], d['earned'], d['total'], d['computed_grade'], d['remarks'], status, now, now, now if status == 'published' else None))
            conn.commit(); flash('Record published.' if status == 'published' else 'Saved as draft (private to teachers).', 'success'); return redirect(url_for('results'))
        except ValueError as e: flash(str(e), 'error'); rec = dict(request.form)
    return render_template('record_form.html', rec=rec, rid=rid, students=visible_students(u, active=a), c=cfg(conn, a['course_id'] if a else None), preview=preview)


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


@app.route('/records/publish-all', methods=['POST'])
@roles('teacher')
def publish_all_records():
    """Publish every draft in the teacher's current class (and current filters) in one step: all students see them at once."""
    u = current_user(); a = active_assignment(); conn = db()
    if request.form.get('confirm_publish') != 'yes': flash('Tick the confirmation box to publish.', 'error'); return redirect(url_for('results'))
    now = datetime.now().isoformat(); rows = _records(u, a, status='draft', args=request.form)
    for r in rows: conn.execute("UPDATE grade_records SET status='published',published_at=?,updated_at=? WHERE id=?", (now, now, r['id']))
    conn.commit(); flash(f'{len(rows)} record(s) published. Students can now see them.' if rows else 'There are no draft records to publish.', 'success' if rows else 'info')
    return redirect(url_for('results') + ('?' + request.form.get('return_query') if request.form.get('return_query') else ''))


@app.route('/records/unpublish', methods=['POST'])
@roles('teacher')
def unpublish_records():
    """Hide published records from students again (they go back to Draft)."""
    u = current_user(); a = active_assignment(); conn = db(); n = 0; now = datetime.now().isoformat()
    ids = [int(i) for i in request.form.getlist('ids') if i.isdigit()]
    for r in conn.execute('SELECT * FROM grade_records WHERE id IN (%s)' % ','.join('?' * len(ids)), ids).fetchall() if ids else []:
        if r['status'] == 'published' and can_see_record(conn, u, r) and assignment_allows(a, r['course_id'], r['year_level'], r['subject'], r['class_set']):
            conn.execute("UPDATE grade_records SET status='draft',published_at=NULL,updated_at=? WHERE id=?", (now, r['id'])); n += 1
    conn.commit(); flash(f'{n} record(s) moved back to draft. Students can no longer see them.' if n else 'Select published records to unpublish.', 'success' if n else 'error')
    return redirect(url_for('results'))


def _summary_rows(u, a, args):
    """One row per student + subject. Each row is graded with the Grading Method of ITS course:
    Categories with a weight -> one combined subject grade; the other categories -> their own grade each."""
    conn = db(); by = {}; cfgs = {}
    for r in _records(u, a, args=args): by.setdefault((r['student_id'], r['subject'], r['year_level']), []).append(dict(r))
    st = {x['id']: x for x in conn.execute('SELECT id,full_name,student_code FROM students')}
    rows = []
    for k, v in by.items():
        c = cfgs.setdefault(v[0]['course_id'], cfg(conn, v[0]['course_id']))
        ic = individual_cats(c); g = subject_grade(v, c) if (c['weights'] or not c['saved']) else None
        rows.append({'name': st[k[0]]['full_name'], 'code': st[k[0]]['student_code'], 'subject': k[1], 'year': k[2], 'set': v[0]['class_set'], 'n': len(v), 'drafts': sum(1 for x in v if x['status'] == 'draft'),
                     'individual': bool(ic), 'cats': category_grades(v, c, ic) if ic else None, 'grade': g, 'result': remarks_for(g, c)})
    return sorted(rows, key=lambda r: (r['subject'], r['name']))


@app.route('/summary')
@roles('teacher', 'admin', 'system_admin')
def subject_summary():
    u = current_user()
    if u['role'] == 'system_admin': return redirect(url_for('dashboard'))   # Academics: Course Admin and Teacher only
    a = active_assignment(); ids = scope_cids(u)
    c = cfg(db(), ids[0] if len(ids) == 1 else None)       # header text: the method of the course being viewed
    rows = _summary_rows(u, a, request.args)
    ind_cols = [k for k in CATEGORIES if any(r['cats'] and k in r['cats'] for r in rows)]
    return render_template('summary.html', rows=rows, c=c, ind_cols=ind_cols)


@app.route('/final-grades')
@roles('system_admin')
def final_grades():
    conn = db()
    cards = build_cards(conn, scope_cids(current_user()), current_sy(conn))
    return render_template('final_grades.html', by_sem=split_by_sem(cards, always=True), sy=current_sy(conn))


@app.route('/final-grade-publish', methods=['POST'])
@roles('teacher')
def publish_final_grade():
    """Teacher: publish (or hide) the FINAL grade of the current class. Separate from publishing exam / quiz scores."""
    a = active_assignment(); conn = db(); on = request.form.get('release') == '1'
    if on:
        mine = [r for r in conn.execute('SELECT * FROM grade_records WHERE course_id=? AND school_year=?', (a['course_id'], current_sy(conn))).fetchall()
                if assignment_allows(a, r['course_id'], r['year_level'], r['subject'], r['class_set'])]
        if not mine or any(r['status'] != 'published' for r in mine):
            flash('Publish all draft scores first. There must be at least one score.', 'error'); return redirect(url_for('results'))
    scope = [a['subject'], a['year_level'], a['class_set']]; sc = [x for x in final_scopes(conn, a['course_id'], current_sy(conn)) if x != scope] + ([scope] if on else [])
    conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (f"final_scopes:{a['course_id']}:{current_sy(conn)}", json.dumps(sc)))
    conn.commit()
    flash('Final grade published.' if on else 'Final grade hidden.', 'success')
    return redirect(url_for('results'))


@app.route('/grades-release-class', methods=['POST'])
@roles('teacher')
def grades_release_class():
    """Teacher: release (or hide again) the grades of the class they are working in. Until then students see points only."""
    a = active_assignment(); conn = db()
    if not a: flash('Select your class first.', 'error'); return redirect(url_for('results'))
    scope = [a['subject'], a['year_level'], a['class_set']]; sc = class_scopes(conn, a['course_id']); on = request.form.get('release') == '1'
    sc = [x for x in sc if x != scope] + ([scope] if on else [])
    conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (f"grades_scopes:{a['course_id']}", json.dumps(sc)))
    conn.commit()
    flash('Grades released for this class. Students now see their grade for each exam.' if on else 'Grades hidden again for this class. Students see points only.', 'success')
    return redirect(url_for('results'))


@app.route('/grading-method', methods=['GET', 'POST'])
@roles('admin')
def grading_method():
    """Course Admin only. For each category (Quiz, Unit Test, Mock Exam, Exam) fill EITHER a weight (%) -> it joins the
    combined subject grade, OR a passing grade -> it is graded on its own. Not both for the same category."""
    u = current_user(); conn = db(); cur = course_grading(conn, u['course_id']) or {}
    if cur:   # which radio was saved (kept inside the same setting; older saves are worked out from the values)
        _r = conn.execute('SELECT value FROM settings WHERE key=?', (f"course_grading:{u['course_id']}",)).fetchone()
        try: cur['method'] = (json.loads(_r['value']).get('method') if _r else None) or ('weighted' if cur['weights'] else 'individual')
        except (ValueError, AttributeError): cur['method'] = 'weighted' if cur['weights'] else 'individual'
    pass_pct = '%g' % passing_settings(conn, u['course_id'])['default']       # passing % for examination results (PASSED / FAILED)
    fm1, fm2 = (('%g' % v) for v in course_formula(conn, u['course_id']))
    if request.method == 'POST':
        f = request.form; weights = {}; passing = {}

        def val(name, label):
            raw = (f.get(name) or '').strip()
            if not raw: return None
            try: v = float(raw)
            except ValueError: raise ValueError(f'{label} must be a number.')
            if not 0 <= v <= 100: raise ValueError(f'{label} must be between 0 and 100.')
            return v
        try:
            mode = (f.get('gm_mode') or '').strip()
            if mode not in ('', 'weighted', 'individual'): raise ValueError('Choose Weighted / Multiply or Individual / Per-Category.')
            if mode == 'weighted':
                for cat in CATEGORIES:
                    if cat in SEPARATE: continue
                    w = val('w_' + cat, f'Weight for {cat}')
                    if w: weights[cat] = w
                if not weights: raise ValueError('Weighted / Multiply: fill the weight of at least one category.')
                if abs(sum(weights.values()) - 100) > 0.001: raise ValueError(f'The weights must add up to 100% (now {sum(weights.values()):g}%).')
            elif mode == 'individual':
                for cat in CATEGORIES:
                    p_ = val('p_' + cat, f'Passing grade for {cat}')
                    if p_ is not None: passing[cat] = p_
            if mode:       # Mock Exam has its own passing grade with either method
                for cat in SEPARATE:
                    p_ = val('p_' + cat, f'Passing grade for {cat}')
                    if p_ is not None: passing[cat] = p_
            ep_new = None
            if 'ep_default' in f:          # passing percentage (all categories) for examination results
                raw = (f.get('ep_default') or '').strip()
                if not raw: raise ValueError('Passing percentage is required.')
                try: ep_new = float(raw)
                except ValueError: raise ValueError('Passing percentage must be a number.')
                if not 0 <= ep_new <= 100: raise ValueError('Passing percentage must be between 0 and 100.')
            fnew = None
            if 'f_mult' in f:              # grade formula: score / items x Value 1 + Value 2
                try: m_, b_ = float((f.get('f_mult') or '').strip()), float((f.get('f_base') or '').strip())
                except ValueError: raise ValueError('Value 1 and Value 2 must be numbers.')
                if m_ < 0 or b_ < 0: raise ValueError('Value 1 and Value 2 cannot be negative.')
                if abs(m_ + b_ - 100) > 0.001: raise ValueError(f'Value 1 + Value 2 must be 100 so that a perfect score gives 100 (now {m_ + b_:g}).')
                fnew = {'mult': m_, 'base': b_}
            old_cats = individual_cats(cfg(conn, u['course_id']))
            if mode:       # a method was picked (radio); saving only the passing % must not touch the grading method
                conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                             (f"course_grading:{u['course_id']}", json.dumps({'method': mode, 'weights': weights, 'passing': passing})))
            if ep_new is not None:
                conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                             (f"exam_passing:{u['course_id']}", json.dumps({'default': ep_new, **{k: passing[k] for k in SEPARATE if k in passing}})))
            if fnew is not None:
                conn.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                             (f"course_formula:{u['course_id']}", json.dumps(fnew)))
            regrade(conn, u['course_id'], set(old_cats) | set(individual_cats(cfg(conn, u['course_id']))))
            conn.commit(); flash('Grading method saved.', 'success')
            return redirect(url_for('subject_summary'))
        except ValueError as e: flash(str(e), 'error'); cur = {'method': f.get('gm_mode', ''), 'weights': {k: f.get('w_' + k, '') for k in CATEGORIES}, 'passing': {k: f.get('p_' + k, '') for k in CATEGORIES}}; pass_pct = f.get('ep_default', pass_pct); fm1, fm2 = f.get('f_mult', fm1), f.get('f_base', fm2)
    return render_template('grading_method.html', cur=cur, categories=CATEGORIES, pass_pct=pass_pct, fm1=fm1, fm2=fm2)


EXPORT_KINDS = {'teachers': 'Teachers', 'students': 'Students', 'exams': 'Examinations', 'records': 'Academic Records', 'grades': 'Subject Grades'}


@app.route('/results/export')
@roles('admin', 'system_admin', 'teacher')
def export_results():
    u = current_user(); a = active_assignment(); conn = db(); kind = request.args.get('what', '')
    if kind not in EXPORT_KINDS or (kind in ('records', 'grades') and u['role'] == 'system_admin') or (kind == 'teachers' and u['role'] not in ('admin', 'system_admin')) or (kind == 'exams' and u['role'] != 'teacher'):
        flash('Choose which record to export, then press Confirm.', 'error'); return redirect(url_for('dashboard' if u['role'] == 'system_admin' else 'results'))
    if kind == 'teachers':
        head = ['Teacher Name', 'Email', 'Course', 'Status', 'Assignments (year · set · subject)', 'Date Added']; widths = (26, 30, 24, 11, 40, 20)
        rows = []
        ids = scope_cids(u)
        for t in conn.execute(f'SELECT users.*,courses.name course_name FROM users LEFT JOIN courses ON courses.id=users.course_id WHERE role=\'teacher\' AND course_id {_in(ids)} ORDER BY courses.name, full_name', ids).fetchall():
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
        srows = _summary_rows(u, a, request.args); ind = [k for k in CATEGORIES if any(r['cats'] and k in r['cats'] for r in srows)]
        head = ['Student Name', 'Student ID', 'Year Level', 'Subject', 'Records', 'Drafts', 'Subject Grade', 'Result'] + ind; widths = (26, 14, 12, 22, 10, 10, 14, 12) + (10,) * len(ind)
        rows = [[r['name'], r['code'], r['year'], r['subject'], r['n'], r['drafts'], r['grade'], r['result']] + ([((r['cats'] or {}).get(k) or {}).get('grade') for k in ind]) for r in srows]
    else:   # records
        head = ['Student Name', 'Student ID', 'Year Level', 'Class Set', 'Subject', 'Activity Name', 'Type', 'Date', 'Earned Points', 'Total Points', 'Computed Grade', 'Remarks', 'Status']; widths = (26, 14, 11, 10, 20, 26, 18, 12, 12, 12, 14, 24, 11)
        recs = _decorate(_records(u, a, args=request.args))
        rows = [[r['student_name'], r['student_code'], r['year_level'], r['class_set'], r['subject'], r['activity_name'], r['activity_type'], r['record_date'], r['earned'], r['total'], r['computed_grade'], r['remarks'], r['status']]
                for r in sorted(recs, key=lambda r: (r['subject'], r['student_name'], r['record_date'] or ''))]
    data, mt, name = make_file(request, EXPORT_KINDS[kind], [(EXPORT_KINDS[kind], head, rows, widths)], 'HFCFI_' + EXPORT_KINDS[kind].replace(' ', '_'))
    return send_file(io.BytesIO(data), mimetype=mt, as_attachment=True, download_name=name)


# ---- student portal ------------------------------------------------------------
@app.route('/my-records')
@student_required
def my_records():
    """Students see ONLY the examination records their teacher released: four boxes (Quiz / Unit Test / Mock Exam / Exam).
    These are examination scores, not official subject grades."""
    st = current_student(); conn = db()
    from exam_records import boxes_for as _boxes
    boxes = _boxes(conn, st['id'], st['course_id'], released_only=True, sy=view_sy())
    total = sum(len(b['rows']) for bx in boxes.values() for b in bx.values())
    sy = current_sy(conn)
    vs = view_sy(); card = next((k for k in build_cards(conn, [st['course_id']], sy if vs == 'all' else vs) if k['code'] == st['student_code']), None)
    sem_of = {(x['name'] or '').strip().lower(): x['semester'] for x in conn.execute('SELECT name,semester FROM subjects WHERE course_id=?', (st['course_id'],)).fetchall()}
    boxes_sem = {}
    for key, bx in boxes.items(): boxes_sem.setdefault(sem_of.get((key[0] or '').strip().lower()) if sem_of.get((key[0] or '').strip().lower()) in SEMESTERS else NO_SEM, {})[key] = bx
    boxes_sem = [(lab, boxes_sem[lab]) for lab in SEMESTERS + [NO_SEM] if lab in boxes_sem]
    resp = app.make_response(render_template('my_records.html', card_sems=split_by_sem([card])  if card else [], st=st, boxes_sem=boxes_sem, cats=EXAM_CATS, total=total, sy=sy,
                                             not_reg=is_stale(st, sy) and not is_pending(st) and not st['req_year'], req_wait=bool(st['req_year']) and not is_pending(st)))
    resp.headers['Cache-Control'] = 'no-store'
    return resp


from mock_records import mock_students, get_weights, save_weights
from exam_records import CATS as EXAM_CATS, sync_missed, boxes_for, item_analysis, class_exams, final_grade, passing_settings


def _class_ctx(u):
    """Teacher's selected class: (assignment, subject-or-None). Missed exams are recorded as zero first."""
    a = active_assignment(); conn = db()
    subj = a['subject'] if (a['subject'] or '') not in ('*', 'ALL') else None
    sync_missed(conn, a['course_id'], a['year_level'], a['class_set'], subject=subj)
    return a, subj


@app.route('/exam-records')
@roles('teacher')
def exam_records():
    u = current_user(); conn = db(); a, subj = _class_ctx(u)
    exams_ = class_exams(conn, a['course_id'], a['year_level'], a['class_set'], subj, sy=view_sy())
    return render_template('exam_records.html', exams=exams_, studs=visible_students(u, a), cats=EXAM_CATS, subj=subj)


@app.route('/exam-records/release', methods=['POST'])
@roles('teacher')
def exam_release():
    """Teacher decides which EXAMINATION score records students can see (all of a category, or selected ones). Not official grades."""
    u = current_user(); conn = db(); a, subj = _class_ctx(u)
    mine = {e['id'] for e in class_exams(conn, a['course_id'], a['year_level'], a['class_set'], subj, sy=view_sy())}
    ids = [i for i in {int(x) for x in request.form.getlist('exam_ids') if x.isdigit()} if i in mine]
    on = request.form.get('action') == 'release'
    if not ids: flash('Select at least one examination.', 'error'); return redirect(url_for('exam_records'))
    now = datetime.now().isoformat()
    for i in ids: conn.execute('UPDATE grade_records SET status=?, published_at=?, updated_at=? WHERE exam_id=?', ('published' if on else 'draft', now if on else None, now, i))
    conn.commit()
    flash(f'{len(ids)} examination(s) {"released to" if on else "hidden from"} students.', 'success')
    return redirect(url_for('exam_records'))


def _class_student(u, a, sid):
    s_ = next((x for x in visible_students(u, a) if x['id'] == sid), None)
    if not s_: abort(404)
    return s_


@app.route('/exam-records/student/<int:sid>')
@roles('teacher')
def exam_records_student(sid):
    u = current_user(); conn = db(); a, subj = _class_ctx(u); s_ = _class_student(u, a, sid)
    return render_template('exam_records_student.html', s=s_, boxes=boxes_for(conn, sid, s_['course_id'], subj, sy=view_sy()), cats=EXAM_CATS, teacher=True)


@app.route('/exam-records/student/<int:sid>/exam/<int:eid>')
@roles('teacher')
def exam_item_analysis(sid, eid):
    u = current_user(); conn = db(); a, subj = _class_ctx(u); s_ = _class_student(u, a, sid)
    if eid not in {e['id'] for e in class_exams(conn, a['course_id'], a['year_level'], a['class_set'], subj, sy=view_sy())}: abort(404)
    e = conn.execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone()
    return render_template('item_analysis.html', s=s_, e=e, ia=item_analysis(conn, eid, sid), back=url_for('exam_records_student', sid=sid))


@app.route('/my-records/exam/<int:eid>')
@student_required
def my_exam_analysis(eid):
    st = current_student(); conn = db()
    if not conn.execute("SELECT 1 FROM grade_records WHERE exam_id=? AND student_id=? AND status='published'", (eid, st['id'])).fetchone(): abort(404)
    e = conn.execute('SELECT * FROM exams WHERE id=?', (eid,)).fetchone()
    return render_template('item_analysis.html', s=st, e=e, ia=item_analysis(conn, eid, st['id']), back=url_for('my_records'))


CALC_CATS = [c for c in EXAM_CATS if c not in SEPARATE]     # Mock Exam belongs to the Course Admin, not to the teacher's calculator


def _calc_extras(f, sid):
    out = []
    for j in range(5):
        nm = (f.get(f'x_{sid}_{j}_name') or '').strip(); er = (f.get(f'x_{sid}_{j}_earned') or '').strip(); tt = (f.get(f'x_{sid}_{j}_total') or '').strip(); wt = (f.get(f'x_{sid}_{j}_weight') or '').strip()
        if not (nm or er or tt or wt): continue
        try: e_, t_, w_ = float(er), float(tt), float(wt)
        except ValueError: raise ValueError('Other points: earned, total and weight must be numbers.')
        if not nm: raise ValueError('Give every additional score a name.')
        if t_ <= 0 or e_ < 0 or e_ > t_: raise ValueError(f'{nm}: earned must be between 0 and the total.')
        if not 0 < w_ <= 100: raise ValueError(f'{nm}: weight must be between 0 and 100.')
        out.append((nm, e_, t_, w_))
    if sum(x[3] for x in out) >= 100: raise ValueError('Weights of the additional scores must total less than 100%.')
    return out


@app.route('/grade-calculator', methods=['GET', 'POST'])
@roles('teacher')
def grade_calculator():
    """SEPARATE from examination records: the teacher selects students, sees their exam scores as reference, adds other points,
    and calculates the subject grade with the weights the Course Admin configured. Saved as DRAFT; never released automatically."""
    u = current_user(); conn = db(); a, subj = _class_ctx(u); f = request.form
    if not subj:
        subjs = sorted({r['subject'] for r in conn.execute('SELECT DISTINCT subject FROM grade_records WHERE course_id=? AND year_level=? AND class_set=?', (a['course_id'], a['year_level'], a['class_set']))})
        subj = (f.get('subject') or request.args.get('subject') or '').strip() or None
        if subj not in subjs: subj = None
    else: subjs = []
    cg = course_grading(conn, a['course_id']); weights = cg['weights'] if cg else {}
    studs = visible_students(u, a); by = {x['id']: x for x in studs}
    ids = [i for i in dict.fromkeys(int(x) for x in f.getlist('ids') if x.isdigit()) if i in by]
    stage = f.get('stage', 'pick'); rows = []; err = None
    gcfg = cfg(conn, a['course_id']); passing = float(gcfg['passing'])
    if not weights: err = 'The Course Admin has not set the grading method (category weights) yet. Ask your Course Admin to save it under Subject Grades → Grading Method.'
    elif not subj: err = 'Choose the subject first.' if subjs else None
    if stage in ('calculate', 'save') and ids and not err:
        for sid in ids:
            bx = boxes_for(conn, sid, a['course_id'], subj, sy=view_sy()); cat_pct = {}
            tot = {c: [0.0, 0.0] for c in CALC_CATS}
            for _k, box in bx.items():
                for c in CALC_CATS: tot[c][0] += box[c]['earned']; tot[c][1] += box[c]['total']
            for c in CALC_CATS: cat_pct[c] = round(tot[c][0] / tot[c][1] * 100, 2) if tot[c][1] else None
            try: ex = _calc_extras(f, sid)
            except ValueError as e: err = f'{by[sid]["full_name"]}: {e}'; rows = []; break
            g, notes = final_grade(cat_pct, weights, [(e_, t_, w_) for _n, e_, t_, w_ in ex])
            g = grade_for(g, 100, gcfg)      # same conversion as every other grade (Value 1 and Value 2 of the course)
            rows.append({'s': by[sid], 'cat': cat_pct, 'extras': ex, 'grade': g, 'notes': notes, 'result': 'PASSED' if g >= passing else 'FAILED'})
        if stage == 'save' and rows and not err:
            now = datetime.now().isoformat(); code = a['subject_code'] if (a['subject'] or '') not in ('*', 'ALL') else None
            for r in rows:
                old = conn.execute('SELECT id FROM calc_grades WHERE teacher_id=? AND student_id=? AND course_id=? AND lower(subject)=lower(?)', (u['id'], r['s']['id'], a['course_id'], subj)).fetchone()
                vals = (json.dumps(r['cat']), json.dumps(r['extras']), r['grade'], r['result'], now)
                if old: conn.execute("UPDATE calc_grades SET cat_json=?,extras_json=?,computed_grade=?,result=?,updated_at=?,year_level=?,class_set=? WHERE id=?", vals + (a['year_level'], a['class_set'], old['id']))
                else: conn.execute("INSERT INTO calc_grades(cat_json,extras_json,computed_grade,result,created_at,updated_at,teacher_id,student_id,course_id,year_level,class_set,subject,subject_code,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'draft')",
                                   vals + (now, u['id'], r['s']['id'], a['course_id'], a['year_level'], a['class_set'], subj, code))
            conn.commit(); flash(f'{len(rows)} calculated grade(s) saved as draft. They are NOT released to students.', 'success')
            return redirect(url_for('grade_calculator', subject=subj if subjs else None))
    elif stage == 'pick' and ids and not err:     # show the reference scores of the chosen students
        for sid in ids:
            bx = boxes_for(conn, sid, a['course_id'], subj, sy=view_sy()); tot = {c: [0.0, 0.0] for c in CALC_CATS}
            for box in bx.values():
                for c in CALC_CATS: tot[c][0] += box[c]['earned']; tot[c][1] += box[c]['total']
            rows.append({'s': by[sid], 'cat': {c: (round(tot[c][0] / tot[c][1] * 100, 2) if tot[c][1] else None) for c in CALC_CATS}, 'raw': tot, 'extras': [], 'grade': None})
    if stage == 'calculate':
        for r in rows: r['raw'] = None
    saved = conn.execute('SELECT c.*, s.full_name, s.student_code FROM calc_grades c JOIN students s ON s.id=c.student_id WHERE c.teacher_id=? AND c.course_id=? AND c.year_level=? AND c.class_set=? ORDER BY s.full_name', (u['id'], a['course_id'], a['year_level'], a['class_set'])).fetchall()
    return render_template('grade_calculator.html', studs=studs, ids=ids, rows=rows, weights=weights, err=err, subj=subj, subjs=subjs, saved=saved, passing=passing, cats=CALC_CATS, stage=stage, gf=gcfg)


@app.route('/grade-calculator/<int:cid>/delete', methods=['POST'])
@roles('teacher')
def grade_calc_delete(cid):
    u = current_user(); conn = db()
    if conn.execute('DELETE FROM calc_grades WHERE id=? AND teacher_id=?', (cid, u['id'])).rowcount: conn.commit(); flash('Calculated grade removed.', 'success')
    return redirect(url_for('grade_calculator'))


import scan_api
scan_api.register(app, dict(db=db, roles=roles, current_user=current_user, active_assignment=active_assignment, visible_exams=visible_exams, ID_RE=ID_RE, _exam_or_404=_exam_or_404))



# ---- Mock Exam records and calculator (Course Admin) ---------------------------
@app.route('/mock-records', methods=['GET', 'POST'], endpoint='mock_records')
@roles('admin')
def mock_records_page():
    u = current_user(); conn = db()
    if request.method == 'POST':
        w = {}
        try:
            if request.form.get('action') != 'clear':
                for k, raw in zip(request.form.getlist('subject'), request.form.getlist('weight')):
                    if not raw.strip(): continue
                    v = float(raw)
                    if not 0 <= v <= 100: raise ValueError
                    if v: w[k] = v
            if w and not abs(sum(w.values()) - 100) <= 0.001: flash(f'The weights must add up to 100% (now {sum(w.values()):g}%).', 'error')
            else: save_weights(conn, u['course_id'], w); flash('Mock Exam calculation saved.', 'success')
        except ValueError: flash('Each weight must be a number from 0 to 100.', 'error')
        return redirect(url_for('mock_records'))
    studs, subjects, passing = mock_students(conn, u, sy=view_sy()); weights = get_weights(conn, u['course_id'])
    return render_template('mock_records.html', studs=studs, subjects=subjects, passing=passing, weights=weights,
                           unweighted=[n for k, n in subjects.items() if k not in weights])


@app.route('/mock-records/student/<int:sid>')
@roles('admin')
def mock_student(sid):
    u = current_user(); conn = db()
    studs, _subjects, passing = mock_students(conn, u, sy=view_sy())
    s_ = next((x for x in studs if x['id'] == sid), None)
    if not s_: abort(404)
    return render_template('mock_student.html', s=s_, passing=passing, weights=get_weights(conn, u['course_id']))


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
