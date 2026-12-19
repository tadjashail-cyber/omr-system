"""End-to-end checks (PostgreSQL). WIPES every table of the database in DATABASE_URL first: point it at an EMPTY TEST database, never your live Neon database."""
import os, re, sys, json
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT); os.chdir(ROOT)
import models
if not os.environ.get('DATABASE_URL') or os.environ.get('OMR_TEST_WIPE') != 'yes':
    sys.exit('Set DATABASE_URL to an EMPTY TEST database and OMR_TEST_WIPE=yes (this test deletes every table in it).')
models.wipe_all()
import app as A
models.init_db()
app=A.app; app.config['TESTING']=True; app.config['PROPAGATE_EXCEPTIONS']=False
from werkzeug.security import generate_password_hash
OK=FAIL=0
def check(n,c,x=''):
    global OK,FAIL
    if c: OK+=1; print('PASS',n)
    else: FAIL+=1; print('FAIL',n,str(x)[:300])
def Q(sql,*a):
    c=models.get_db(); r=c.execute(sql,a).fetchall(); c.commit(); c.close(); return r
def X(sql,*a):
    c=models.get_db(); cur=c.execute(sql,a); c.commit(); i=cur.lastrowid; c.close(); return i
tok=lambda c,p: re.search(r'name="_csrf" value="([0-9a-f]+)"',c.get(p).get_data(as_text=True)).group(1)
H=lambda r:r.get_data(as_text=True)
PW=generate_password_hash('Passw0rd!x')
def post(c,path,data,page): d=dict(data); d['_csrf']=tok(c,page); return c.post(path,data=d,follow_redirects=True)
def login(e,p='Passw0rd!x'):
    c=app.test_client(); r=c.post('/login',data={'identity':e,'password':p,'_csrf':tok(c,'/login')}); return c,r
X("INSERT INTO courses(name,code) VALUES('BSCS','BSCS')"); cid=Q('select id from courses')[0]['id']
X("INSERT INTO users(full_name,email,password_hash,role,status,course_id,created_at) VALUES('Ad','ad@x.com',?,'admin','approved',?,'2026-01-01')",PW,cid)
X("INSERT OR IGNORE INTO admin_scopes(user_id,year_level,class_set) VALUES((SELECT id FROM users WHERE email='ad@x.com'),'ALL','ALL')")
ad,_=login('ad@x.com')
post(ad,'/subjects/new',{'subject_name':'Math','subject_code':'MATH1','year_level':'1st Year','semester':'1st Semester'},'/subjects')
sid=Q('select id from subjects')[0]['id']
r=post(ad,'/accounts/new/teacher',{'full_name':'Tea Cher','email':'tc@x.com','years':['1st Year'],'subj_0':[sid],'sets_0':['Set A']},'/teachers')
check('admin creates teacher',Q("select count(*) n from users where email='tc@x.com'")[0]['n']==1,H(r)[:200])
r=post(ad,'/accounts/new/teacher',{'full_name':'No Mail','email':'','years':['1st Year'],'subj_0':[sid],'sets_0':['Set A']},'/teachers'); check('admin add teacher blank email rejected','valid email' in H(r) or 'required' in H(r).lower())
X("UPDATE users SET password_hash=? WHERE email='tc@x.com'",PW)
t,_=login('tc@x.com'); aid=Q('select id from teacher_assignments')[0]['id']
post(t,'/select-assignment',{'assignment_id':aid},'/select-assignment?switch=1')
for pth in ('/dashboard','/students','/exams','/results','/exam-records','/grade-calculator','/scan'):
    r=t.get(pth,follow_redirects=True); check('teacher page '+pth,r.status_code==200,r.status_code)

# --- teacher add student
base={'full_name':'Ana Santos','student_id':'COL-26-0001','email':'ana@x.com'}
r=post(t,'/accounts/new/student',{**base,'email':''},'/students'); check('add student blank email rejected','Email is required' in H(r))
r=post(t,'/accounts/new/student',{**base,'email':'notanemail'},'/students'); check('add student bad email rejected','valid email' in H(r))
r=post(t,'/accounts/new/student',{**base,'full_name':''},'/students'); check('add student blank name rejected','name is required' in H(r))
r=post(t,'/accounts/new/student',{**base,'student_id':''},'/students'); check('add student blank id rejected','COL-00-0000' in H(r))
check('nothing saved by bad attempts',Q('select count(*) n from students')[0]['n']==0)
r=post(t,'/accounts/new/student',base,'/students'); s1=Q("select * from students where student_code='COL-26-0001'")
check('add student OK + email saved',len(s1)==1 and s1[0]['email']=='ana@x.com' and s1[0]['reg_status']=='approved',H(r)[:200])
r=post(t,'/accounts/new/student',{**base,'student_id':'COL-26-0002'},'/students'); check('duplicate email rejected','already registered' in H(r))
r=post(t,'/accounts/new/student',{**base,'email':'x2@x.com'},'/students'); check('duplicate Student ID rejected',Q('select count(*) n from students')[0]['n']==1)
r=post(t,'/accounts/new/student',{'full_name':'Ben Reyes','student_id':'COL-26-0002','email':'BEN@X.com '},'/students'); check('email lower-cased/trimmed',Q("select email from students where student_code='COL-26-0002'")[0]['email']=='ben@x.com')
H_=H(t.get('/students')); check('students page has required email in add form', re.search(r'<input type="email" name="email"[^>]*required',H_) is not None)

# --- edit student
s1id=s1[0]['id']
ed={'full_name':'Ana Santos','student_id':'COL-26-0001','year_level':'1st Year','class_set':'Set A'}
r=post(t,f'/students/{s1id}/edit',{**ed,'email':''},'/students'); check('edit blank email rejected','Email is required' in H(r) and Q('select email from students where id=?',s1id)[0]['email']=='ana@x.com')
r=post(t,f'/students/{s1id}/edit',{**ed,'email':'ben@x.com'},'/students'); check('edit to another student\'s email rejected',Q('select email from students where id=?',s1id)[0]['email']=='ana@x.com')
r=post(t,f'/students/{s1id}/edit',{**ed,'email':'ana2@x.com'},'/students'); check('edit email OK',Q('select email from students where id=?',s1id)[0]['email']=='ana2@x.com')

# --- student login
sc,r=login('ana2@x.com','COL-26-0001'); check('teacher-added student logs in (email + ID)',sc.get('/my-records').status_code==200,H(r)[:200])
bad,r=login('ana2@x.com','COL-26-9999'); check('wrong ID rejected','/my-records' not in (r.headers.get('Location') or ''))
bad,r=login('','COL-26-0001'); check('blank email login rejected','/my-records' not in (r.headers.get('Location') or ''))

# --- self registration -> pending -> approve
pub=app.test_client()
r=post(pub,'/signup/student',{'course_id':cid,'full_name':'Carl Dy','email':'carl@x.com','student_id':'COL-26-0003','year_level':'1st Year','class_set':'Set A'},'/signup/student')
st=Q("select * from students where student_code='COL-26-0003'"); check('self-register creates pending',len(st)==1 and st[0]['reg_status']=='pending',H(r)[:200])
c3,r=login('carl@x.com','COL-26-0003'); check('pending student cannot sign in',c3.get('/my-records').status_code!=200 or 'login' in c3.get('/my-records',follow_redirects=True).request.path)
r=post(pub,'/signup/student',{'course_id':cid,'full_name':'Carl Dy','email':'carl@x.com','student_id':'COL-26-0003','year_level':'1st Year','class_set':'Set A'},'/signup/student'); check('pending re-register blocked','waiting' in H(r).lower())
r=post(pub,'/signup/student',{'course_id':cid,'full_name':'Dup Mail','email':'carl@x.com','student_id':'COL-26-0004','year_level':'1st Year','class_set':'Set A'},'/signup/student'); check('self-register duplicate email rejected',Q("select count(*) n from students where student_code='COL-26-0004'")[0]['n']==0)
for k in ('full_name','email','student_id','year_level','class_set','course_id'):
    d={'course_id':cid,'full_name':'Eve Lim','email':'eve@x.com','student_id':'COL-26-0005','year_level':'1st Year','class_set':'Set A'}; d[k]=''
    post(pub,'/signup/student',d,'/signup/student')
check('each blank required field blocks registration',Q("select count(*) n from students where student_code='COL-26-0005'")[0]['n']==0)
r=post(pub,'/signup/student',{'course_id':cid,'full_name':'Eve Lim','email':'eve@x.com','student_id':'bad-id','year_level':'1st Year','class_set':'Set A'},'/signup/student'); check('bad ID format rejected',Q("select count(*) n from students where student_code='COL-26-0005'")[0]['n']==0)
r=post(t,f"/students/{st[0]['id']}/approve",{},'/students'); c3,r=login('carl@x.com','COL-26-0003'); check('approved student signs in',c3.get('/my-records').status_code==200)
# staff signups
for role in ('teacher','admin'):
    r=post(pub,f'/signup/{role}',{'course_id':cid,'full_name':'Zed','email':'','password':'longenough1'},f'/signup/{role}'); check(f'{role} signup blank email rejected','Email is required' in H(r))
    r=post(pub,f'/signup/{role}',{'course_id':cid,'full_name':'Zed','email':'z@x.com','password':''},f'/signup/{role}'); check(f'{role} signup blank password rejected','Password is required' in H(r))
    r=post(pub,f'/signup/{role}',{'course_id':cid,'full_name':'','email':'z@x.com','password':'longenough1'},f'/signup/{role}'); check(f'{role} signup blank name rejected','Full name is required' in H(r))

# --- records: scan drafts -> publish
exam=X("INSERT INTO exams(exam_name,exam_type,subject,item_count,teacher_id,course_id,created_at,year_level,class_set,exam_date,sections,subject_code) VALUES('Quiz 1','Quiz','Math',10,?,?,'2026-11-01T00:00:00','1st Year','Set A','2026-11-02',?,'MATH1')",Q('select id from users where email=?', 'tc@x.com')[0]['id'],cid,json.dumps([{'type':'MC','count':10,'choices':4}]))
tid=Q("select id from users where email='tc@x.com'")[0]['id']
gids=[]
for s,e in ((s1id,8),(Q("select id from students where student_code='COL-26-0002'")[0]['id'],6),(st[0]['id'],9)):
    gids.append(X("INSERT INTO grade_records(student_id,teacher_id,course_id,year_level,class_set,subject,subject_code,activity_name,activity_type,record_date,earned,total,computed_grade,remarks,status,exam_id,created_at,updated_at) VALUES(?,?,?,'1st Year','Set A','Math','MATH1','Quiz 1','Quiz','2026-11-02',?,10,?, 'x','draft',?,'2026-11-02','2026-11-02')",s,tid,cid,e,e*10,exam))
h=H(t.get('/results')); check('results: no Add record, has Edit + publish controls','Add record' not in h and 'Publish selected' in h and 'Publish all 3 drafts' in h)
r=post(t,'/records/publish',{'ids':[gids[0]]},'/results'); check('publish selected without confirm blocked',Q('select status from grade_records where id=?',gids[0])[0]['status']=='draft')
r=post(t,'/records/publish',{'ids':[gids[0]],'confirm_publish':'yes'},'/results'); check('publish selected works',[Q('select status from grade_records where id=?',g)[0]['status'] for g in gids]==['published','draft','draft'])
check('student sees only own published record', 'Quiz 1' in H(sc.get('/my-records')))
c2,_=login('ben@x.com','COL-26-0002'); check('student with draft sees nothing',c2.get('/my-records').status_code==200 and 'Quiz 1' not in H(c2.get('/my-records')))
r=post(t,'/records/publish-all',{'confirm_publish':'yes'},'/results'); check('publish all works',all(Q('select status from grade_records where id=?',g)[0]['status']=='published' for g in gids))
check('student now sees record','Quiz 1' in H(c2.get('/my-records')))
r=post(t,'/records/unpublish',{'ids':[gids[1]]},'/results'); check('unpublish works',Q('select status from grade_records where id=?',gids[1])[0]['status']=='draft' and 'Quiz 1' not in H(c2.get('/my-records')))
r=t.get('/records/new',follow_redirects=True); check('/records/new redirects, no new record',r.request.path=='/results' and Q('select count(*) n from grade_records')[0]['n']==3)
r=t.post('/records/new',data={'_csrf':tok(t,'/results')},follow_redirects=True); check('POST /records/new blocked',Q('select count(*) n from grade_records')[0]['n']==3)
r=t.get(f'/records/{gids[0]}/edit'); check('edit existing record page opens',r.status_code==200)
r=post(t,f'/records/{gids[0]}/edit',{'student_id':s1id,'activity_name':'Quiz 1','activity_type':'Quiz','record_date':'2026-11-02','earned':'9','total':'10','action':'draft'},f'/records/{gids[0]}/edit'); check('edit existing record saves',Q('select earned from grade_records where id=?',gids[0])[0]['earned']==9,H(r)[:300])

# --- grading method
def gm(d): return post(ad,'/grading-method',d,'/grading-method')
def stored(): 
    r=Q("select value from settings where key like 'course_grading:%'"); return json.loads(r[0]['value']) if r else None
r=gm({'ep_default':'75','gm_mode':'weighted','w_Quiz':'40','w_Unit Test':'30','w_Exam':'30'}); check('3 categories (no Mock) weighted saved',stored() and stored()['weights']=={'Quiz':40.0,'Unit Test':30.0,'Exam':30.0})
for pth in ('/subject-summary','/subject_summary','/summary','/grade-calculator'):
    pass
r=ad.get('/grading-method'); check('page shows weighted checked',re.search(r'value="weighted" checked',H(r)) is not None)
for ep in A.app.url_map.iter_rules():
    pass
for name in ('subject_summary','grade_calculator','exam_records'):
    try:
        with app.test_request_context(): url=A.url_for(name)
    except Exception: continue
    for cl,lab in ((ad,'admin'),(t,'teacher')):
        r=cl.get(url,follow_redirects=True); check(f'{name} loads as {lab} (weighted 3 cats)',r.status_code in (200,403),r.status_code)
r=gm({'ep_default':'75','gm_mode':'weighted','w_Quiz':'50','w_Exam':'30'}); check('weights != 100 rejected, old kept',stored()['weights'].get('Quiz')==40.0)
r=gm({'ep_default':'75','gm_mode':'weighted'}); check('weighted with no weights rejected','at least one' in H(r))
r=gm({'ep_default':'75','gm_mode':'weighted','w_Quiz':'abc'}); check('non-number rejected','must be a number' in H(r))
r=gm({'ep_default':'75','gm_mode':'weighted','w_Quiz':'-5','w_Exam':'105'}); check('out-of-range rejected','between 0 and 100' in H(r))
r=gm({'ep_default':'','gm_mode':'weighted','w_Quiz':'100'}); check('blank passing % rejected','required' in H(r))
r=gm({'ep_default':'75','gm_mode':'hack','w_Quiz':'100'}); check('tampered mode rejected','Choose Weighted' in H(r))
r=gm({'ep_default':'75','gm_mode':'weighted','w_Quiz':'100','p_Exam':'50'}); check('weighted ignores passing fields',stored()['passing']=={})
r=gm({'ep_default':'80','gm_mode':'individual','p_Quiz':'70','w_Exam':'50'}); check('individual ignores weights, saves passing',stored()['weights']=={} and stored()['passing']=={'Quiz':70.0},stored())
r=gm({'ep_default':'80','gm_mode':'individual'}); check('individual all blank saves (system default)',stored()['method']=='individual' and stored()['passing']=={})
for name in ('subject_summary','grade_calculator','exam_records'):
    try:
        with app.test_request_context(): url=A.url_for(name)
    except Exception: continue
    for cl,lab in ((ad,'admin'),(t,'teacher')):
        r=cl.get(url,follow_redirects=True); check(f'{name} loads as {lab} (individual)',r.status_code in (200,403),r.status_code)
before=stored(); r=gm({'ep_default':'65'}); check('only passing % keeps method',stored()==before and 'saved' in H(r).lower())
r=ad.get('/grading-method'); check('page loads after',r.status_code==200 and 'value="65"' in H(r))
print(f'\n{OK} passed, {FAIL} failed')
