(() => {
const $ = id => document.getElementById(id), CSRF = document.querySelector('meta[name=csrf-token]').content;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let token = null, S = null, stream = null, blob = null, target = 1, cur = {}, ack = new Set();

async function api(url, body, form) {
  const opt = {method: body || form ? 'POST' : 'GET', headers: {'X-CSRF-Token': CSRF}};
  if (form) opt.body = form; else if (body) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt); let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) { const err = new Error(j.error || 'Request failed (' + r.status + ')'); err.data = j; err.status = r.status; throw err; }
  return j;
}
const note = (msg, cls = 'error') => { $('alerts').innerHTML = msg ? `<div class="alert ${cls}">${esc(msg)}</div>` : ''; if (msg) window.scrollTo({top: 0, behavior: 'smooth'}); };

// ---------- camera ----------
let track = null, torchOn = false;
function setLive(on) {
  $('cam').classList.toggle('live', on); document.body.style.overflow = on ? 'hidden' : '';
}
async function openCamera() {
  note(''); $('camMsg').innerHTML = ''; stopCamera();
  if (!navigator.mediaDevices?.getUserMedia) { $('camMsg').innerHTML = '<div class="alert error">Camera access is blocked because this page is not using a secure HTTPS address. Do not change Chrome Flags. Ask the system administrator to finish the one-time HTTPS certificate setup, then reopen the secure school link. You may use the gallery backup below for now.</div>'; return; }
  try {
    const hi = {facingMode: {ideal: 'environment'}, width: {ideal: 3264}, height: {ideal: 2448}};
    const pref = ($('camSel') && $('camSel').value) || savedCam();
    if (pref) { try { stream = await navigator.mediaDevices.getUserMedia({video: {deviceId: {exact: pref}, width: {ideal: 3264}, height: {ideal: 2448}}, audio: false}); } catch (e) { stream = null; } }
    if (!stream) try { stream = await navigator.mediaDevices.getUserMedia({video: hi, audio: false}); }
    catch (e) { if (e.name === 'OverconstrainedError') stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}}, audio: false}); else throw e; }
    track = stream.getVideoTracks()[0];
    const v = $('video'); v.srcObject = stream; await v.play();
    $('shot').classList.add('hide'); v.classList.remove('hide'); $('guide').classList.remove('hide'); $('camTip').classList.remove('hide');
    ['btnOpen', 'btnRetakeShot', 'btnContinue'].forEach(i => $(i).classList.add('hide')); $('btnShot').classList.remove('hide');
    setLive(true); tuneCamera(); fillCamList();
  } catch (e) {
    stopCamera(); setLive(false);
    const m = {NotAllowedError: 'Camera permission was not allowed. Allow Camera once for this secure school website, then tap Start Scan again.', NotFoundError: 'No camera was found on this device.', NotReadableError: 'The camera is busy in another app. Close it and try again.', OverconstrainedError: 'The requested camera mode is not supported.'}[e.name] || ('Could not open the camera: ' + e.message);
    $('camMsg').innerHTML = `<div class="alert error">${esc(m)}</div>`;
    $('btnOpen').classList.remove('hide');
  }
}
// continuous autofocus + flashlight button (only where the phone/browser supports them)
async function tuneCamera() {
  torchOn = false; $('btnTorch').classList.add('hide'); $('btnTorch').classList.remove('on');
  try {
    const cap = track?.getCapabilities?.() || {};
    if (cap.focusMode?.includes('continuous')) await track.applyConstraints({advanced: [{focusMode: 'continuous'}]});
    if (cap.torch) $('btnTorch').classList.remove('hide');
  } catch (e) {}
}
async function toggleTorch() {
  try { torchOn = !torchOn; await track.applyConstraints({advanced: [{torch: torchOn}]}); $('btnTorch').classList.toggle('on', torchOn); }
  catch (e) { torchOn = false; $('btnTorch').classList.remove('on'); }
}
async function tapFocus() {
  try {
    const cap = track?.getCapabilities?.() || {};
    if (cap.focusMode?.includes('single-shot')) { await track.applyConstraints({advanced: [{focusMode: 'single-shot'}]}); setTimeout(() => { if (cap.focusMode.includes('continuous')) track?.applyConstraints({advanced: [{focusMode: 'continuous'}]}).catch(() => {}); }, 1500); }
  } catch (e) {}
}
// camera picker (laptop/desktop only, shown when more than one camera is found)
const savedCam = () => { try { return localStorage.getItem('omrCam') || ''; } catch (e) { return ''; } };
async function fillCamList() {
  const sel = $('camSel'); if (!sel) return;
  try {
    const cams = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
    const mobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    if (mobile || cams.length < 2) { sel.classList.add('hide'); return; }
    const now = track?.getSettings?.().deviceId;
    sel.innerHTML = cams.map((d, i) => `<option value="${esc(d.deviceId)}">${esc(d.label || 'Camera ' + (i + 1))}</option>`).join('');
    if (now) sel.value = now;
    sel.classList.remove('hide');
  } catch (e) {}
}
function stopCamera() { stream?.getTracks().forEach(t => t.stop()); stream = null; track = null; torchOn = false; }
function closeCamera() {
  stopCamera(); setLive(false);
  $('video').classList.add('hide'); $('guide').classList.add('hide'); $('camTip').classList.add('hide'); $('btnShot').classList.add('hide'); $('btnOpen').classList.remove('hide');
}
if ($('camSel')) $('camSel').onchange = () => { try { localStorage.setItem('omrCam', $('camSel').value); } catch (e) {} openCamera(); };
navigator.mediaDevices?.addEventListener?.('devicechange', () => { if (stream) fillCamList(); });
// Capture: try a full-resolution still (ImageCapture) and fall back to the video frame.
async function grabStill(v) {
  const c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight; c.getContext('2d').drawImage(v, 0, 0);
  const frame = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.95));
  if (!track || typeof ImageCapture === 'undefined') return frame;
  try {
    const still = await new ImageCapture(track).takePhoto();
    const bmp = await createImageBitmap(still), bw = bmp.width, bh = bmp.height; bmp.close?.(); const ar = bw / bh, vr = v.videoWidth / v.videoHeight;
    // use the still only if it is sharper in size AND frames the scene like the preview did
    if (still.size < 12 * 1024 * 1024 && Math.abs(ar - vr) / vr < 0.04 && Math.max(bw, bh) > Math.max(v.videoWidth, v.videoHeight)) return still;
  } catch (e) {}
  return frame;
}
let capturing = false;
async function capture() {
  const v = $('video'); if (!v.videoWidth || capturing) return;
  capturing = true; $('btnShot').disabled = true;
  try {
    const b = await grabStill(v); if (!b) throw new Error('empty');
    blob = b; $('shot').src = URL.createObjectURL(b); $('shot').classList.remove('hide'); v.classList.add('hide'); $('guide').classList.add('hide'); $('camTip').classList.add('hide');
    stopCamera(); setLive(false);
    $('btnShot').classList.add('hide'); $('btnRetakeShot').classList.remove('hide'); $('btnContinue').classList.remove('hide');
    $('cam').scrollIntoView({behavior: 'smooth', block: 'center'});
  } catch (e) { $('camMsg').innerHTML = '<div class="alert error">Could not take the picture. Try again.</div>'; }
  finally { capturing = false; $('btnShot').disabled = false; }
}
async function upload() {
  if (!blob) return; $('btnContinue').disabled = true;
  $('camMsg').innerHTML = '<div class="alert info"><span class="spin"></span> Cleaning and scanning the picture…</div>';
  try {
    if (!token) { S = await api('/scan/api/start', {exam_id: OMR.examId}); token = S.token; }
    const f = new FormData(); f.append('image', blob, 'sheet.jpg');
    S = await api(`/scan/api/${token}/page`, null, f); $('camMsg').innerHTML = ''; blob = null; cur = {page: S.captured_page, warnings: S.warnings || []};
    render(); 
  } catch (e) {
    $('camMsg').innerHTML = `<div class="alert error"><b>Could not use this picture.</b> ${esc(e.message)}<br>Tap <b>Retake</b> and capture again.</div>`;
  } finally { $('btnContinue').disabled = false; }
}
$('btnOpen').onclick = openCamera; $('btnShot').onclick = capture; $('btnClose').onclick = closeCamera; $('btnTorch').onclick = toggleTorch; $('video').addEventListener('click', tapFocus); document.addEventListener('keydown', e => { if (e.key === 'Escape' && $('cam').classList.contains('live')) closeCamera(); }); document.addEventListener('visibilitychange', () => { if (document.hidden && stream) closeCamera(); }); $('btnRetakeShot').onclick = () => { blob = null; $('camMsg').innerHTML = ''; openCamera(); }; $('btnContinue').onclick = upload;
$('gallery').onchange = e => { const f = e.target.files[0]; if (!f) return; blob = f; $('camMsg').innerHTML = '<div class="alert info">Gallery photo selected (backup method).</div>'; $('shot').src = URL.createObjectURL(f); $('shot').classList.remove('hide'); $('video').classList.add('hide'); $('guide').classList.add('hide'); $('camTip').classList.add('hide'); $('btnOpen').classList.add('hide'); $('btnContinue').classList.remove('hide'); $('btnRetakeShot').classList.remove('hide'); };

// ---------- review ----------
function chips() {
  $('pageChips').innerHTML = (S?.pages || Array.from({length: OMR.pages}, (_, i) => ({page: i + 1}))).map(p => `<span class="chip ${p.scanned ? 'ok' : ''}">Page ${p.page}${p.scanned ? ' ✓' : ''}</span>`).join('');
}
function initAnswers() {
  cur.vals = S.items.map(it => !it ? '' : (it.status === 'ok' ? it.ans : (it.status === 'blank' ? '' : '?')));
  ack = new Set(); cur.edit = false;
}
function render() {
  chips(); const R = $('review'); R.classList.remove('hide');
  if (!cur.vals || cur.vals.length !== S.items.length || cur.sig !== JSON.stringify(S.items.map(i => i && i.status + i.ans))) { initAnswers(); cur.sig = JSON.stringify(S.items.map(i => i && i.status + i.ans)); }
  const missing = S.pages.filter(p => !p.scanned).map(p => p.page);
  const rowTxt = {ok: '✓', blank: 'blank', multi: 'multiple', faint: 'faint'};
  const idCells = (S.id_digits || []).map((d, i) => `<span class="idbox ${d === null ? 'bad' : ''}">${d === null ? '?' : d}<small>${rowTxt[S.id_rows?.[i]?.status] || ''}</small></span>`);
  const idBoxes = idCells.length === 6 ? idCells.slice(0, 2).join('') + ' - ' + idCells.slice(2).join('') : idCells.join('');
  const badRows = (S.id_rows || []).map((r, i) => r.status === 'ok' ? null : `row ${i + 1} (${r.status === 'blank' ? 'nothing shaded' : r.status === 'multi' ? 'more than one bubble shaded' : 'shading too light'})`).filter(Boolean);
  const st = S.student, ds = S.detected_student;
  let idHtml = '';
  if (st) idHtml = `<div class="alert success"><b>Identity verified${S.id_corrected ? ' (ID corrected by teacher)' : (S.id_auto ? ' from the shaded ID bubbles' : '')}:</b> ${esc(st.name)} · ${esc(st.code)} · ${esc(st.year)} / ${esc(st.set)}</div>`;
  else if (S.id_state === 'matched') idHtml = `<div class="alert info"><b>Detected:</b> ${esc(S.detected_id)} → <b>${esc(ds.name)}</b> (${esc(ds.year)} / ${esc(ds.set)})<div class="actions" style="margin-top:8px"><button class="btn success small" id="btnConfirmId">Yes, this is the student</button><button class="btn small" id="btnEditId">Edit Student ID</button></div></div>`;
  else idHtml = `<div class="alert error"><b>${S.id_grid_ok === false ? 'This sheet has no Student-ID bubbles (old sheet format).' : (S.detected_id ? 'Student ID ' + esc(S.detected_id) + ' is not a student of this class.' : 'The Student ID bubbles were not shaded clearly.')}</b> ${badRows.length && S.id_grid_ok !== false ? 'Please check ' + esc(badRows.join(', ')) + '. ' : ''}Unclear rows are shown as “?” and are never guessed.<div class="actions" style="margin-top:8px"><button class="btn primary small" id="btnEditId">EDIT STUDENT ID</button></div></div>`;
  if (S.id_how === 'class-list' && S.id_state === 'matched') idHtml += '<div class="alert info">Some ID rows were unclear (' + esc(badRows.join(', ')) + '), but only one student in this class fits the other rows. <b>Confirm only if the name is correct.</b></div>';
  if (!st && S.id_state !== 'matched' && (S.id_candidates || []).length) idHtml += `<div class="alert info"><b>Closest students in this class:</b><div class="actions" style="margin-top:8px;flex-wrap:wrap">${S.id_candidates.map(c => `<button class="btn small cand" data-code="${esc(c.code)}">${esc(c.name)} · ${esc(c.code)}</button>`).join('')}</div><small class="muted">These students fit the clearly shaded rows. Tap the correct name.</small></div>`;
  if (S.id_conflict) idHtml += '<div class="alert error">Pages show different Student IDs. Make sure all pages belong to the same student.</div>';
  const pagesHtml = S.pages.filter(p => p.scanned).map(p => `<figure><img src="${p.orig}?t=${Date.now()}" alt=""><figcaption>Page ${p.page}: original capture</figcaption></figure><figure><img src="${p.clean}?t=${Date.now()}" alt=""><figcaption>Page ${p.page}: cleaned & aligned · sharpness ${p.quality?.sharpness}, brightness ${p.quality?.brightness} · 4/4 alignment marks ✓</figcaption></figure>`).join('');
  const warns = [...(cur.warnings || []), ...S.pages.flatMap(p => p.warnings || [])].map(w => `<div class="alert info">${esc(w)}</div>`).join('');
  const headerImgs = S.pages.filter(p => p.scanned && p.page === 1).map(p => `<figure><img src="${p.header}?t=${Date.now()}" alt=""><figcaption>Printed header — confirm it shows this examination (EX-${String(S.exam.id).padStart(6, '0')})</figcaption></figure>`).join('');
  R.innerHTML = `
  ${missing.length ? `<div class="alert error"><b>Incomplete scan.</b> Page(s) ${missing.join(', ')} still need to be scanned. Results cannot be saved until every page is scanned. <div class="actions" style="margin-top:8px"><button class="btn primary small" id="btnNext">📷 Scan page ${missing[0]}</button></div></div>` : ''}
  <div class="panel"><h2>1 · Images</h2>${warns}<div class="imgs">${pagesHtml}${headerImgs}</div></div>
  <div class="panel"><h2>2 · Student</h2>${S.pages.filter(p => p.scanned && p.page === 1).map(p => `<figure style="margin:0 0 10px"><img src="${p.idimg}?t=${Date.now()}" alt="Written ID" style="max-width:340px;width:100%;border:1px solid #c4d0e4;border-radius:8px"><figcaption class="muted">Student ID bubbles as read by the scanner (green = digit read, red = unclear).</figcaption></figure>`).join('')}<div class="idrow">COL - ${idBoxes}</div><p class="muted">Detected: <b>${esc(S.detected_id || 'not readable')}</b></p>${idHtml}
    <div id="editId" class="hide panel" style="background:#f7faff"><label>Correct Student ID<input id="idInput" maxlength="11" placeholder="COL-00-0000" autocapitalize="characters" autocomplete="off" inputmode="text"></label><div class="actions"><button class="btn primary small" id="btnCheckId">Check ID</button><button class="btn small" id="btnCancelId">Cancel</button></div><div id="idResult"></div></div></div>
  <div class="panel"><h2>3 · Examination</h2><div class="form-grid"><p>${esc(S.exam.subject)}<br><small>Subject</small></p><p>${S.exam.items}<br><small>Items</small></p><p>${esc(S.exam.type || '')}<br><small>Type</small></p></div></div>
  <div class="panel"><h2>4 · Detected answers</h2><p class="muted" id="ansSummary"></p><div class="ans-grid" id="ansGrid"></div></div>
  <div class="panel"><h2>5 · Results</h2><div class="stats" id="gradeBox"></div>${S.existing ? `<div class="alert error"><b>A result already exists</b> for this student: ${S.existing.score}/${S.existing.total} (${S.existing.percentage}%) saved ${esc(S.existing.date)}. Saving requires replacing it.${S.existing.published ? ' <b>Its grade is already PUBLISHED; replacing it will return the grade to Draft until you publish it again.</b>' : ''}</div>` : ''}
    <div class="bar"><button class="btn" id="btnRetake">Retake picture</button><button class="btn" id="btnEditId2">Edit Student ID</button><button class="btn" id="btnCorrect">Correct detected answers</button><button class="btn" id="btnAgain">Review again</button><button class="btn success" id="btnSave">Confirm and save</button></div><div id="saveMsg"></div></div>`;
  drawAnswers(); regrade(); bind();
}
function drawAnswers() {
  const g = $('ansGrid'); if (!g) return;
  g.innerHTML = S.items.map((it, i) => {
    if (!it) return `<div class="ans blank"><b>${i + 1}.</b><small>not scanned</small></div>`;
    const v = cur.vals[i], flag = it.status === 'multi' || it.status === 'uncertain', done = ack.has(it.n);
    return `<div class="ans ${flag ? 'flag' + (done ? ' done' : '') : ''} ${v === '' ? 'blank' : ''}"><b>${it.n}.</b><select data-i="${i}" aria-label="Item ${it.n}">${flag ? `<option value="?" ${v === '?' ? 'selected' : ''}>${it.status === 'multi' ? 'MULTI ' + esc(it.marks) : 'UNSURE'}</option>` : ''}<option value="" ${v === '' ? 'selected' : ''}>Blank</option>${(it.letters || 'ABCDE').split('').map(a => `<option ${v === a ? 'selected' : ''}>${a}</option>`).join('')}</select></div>`;
  }).join('');
  g.querySelectorAll('select').forEach(s => s.onchange = () => { const i = +s.dataset.i; cur.vals[i] = s.value; if (s.value !== '?') ack.add(S.items[i].n); else ack.delete(S.items[i].n); drawAnswers(); regrade(); });
  const n = S.items.filter(Boolean); const blank = cur.vals.filter(v => v === '').length, flagged = n.filter(it => (it.status === 'multi' || it.status === 'uncertain') && !ack.has(it.n)).length;
  $('ansSummary').innerHTML = `Unanswered: <b>${blank}</b> · Multiple/uncertain still to review: <b style="color:${flagged ? '#b42318' : '#14804a'}">${flagged}</b>. Unclear marks are never counted automatically — choose the answer or Blank.`;
}
let gt; function regrade() { clearTimeout(gt); gt = setTimeout(async () => {
  try { const g = await api(`/scan/api/${token}/grade`, {answers: cur.vals.map(v => v === '?' ? '' : v)});
    $('gradeBox').innerHTML = [['Correct', g.correct], ['Incorrect', g.incorrect], ['Unanswered', g.unanswered], ['Score', `${g.score}/${g.total}`], ['Percentage', g.percentage + '%'], ['Grade', g.grade ?? '—'], ['Remarks', g.remarks ?? '—']].map(([k, v]) => `<div class="stat"><span>${k}</span><strong class="small-strong" style="font-size:22px">${esc(v)}</strong></div>`).join('');
  } catch (e) {} }, 150); }
async function refresh() { S = await api(`/scan/api/${token}`); render(); }
function showEdit() { $('editId').classList.remove('hide'); $('idInput').value = S.detected_id || 'COL-'; $('idInput').focus(); $('editId').scrollIntoView({behavior: 'smooth', block: 'center'}); }
function bind() {
  $('btnNext')?.addEventListener('click', () => { newCapture(); });
  $('btnConfirmId')?.addEventListener('click', async () => { try { S = await api(`/scan/api/${token}/confirm-id`, {}); render(); } catch (e) { note(e.message); } });
  ['btnEditId', 'btnEditId2'].forEach(i => $(i)?.addEventListener('click', showEdit));
  document.querySelectorAll('.cand').forEach(b => b.onclick = () => { showEdit(); $('idInput').value = b.dataset.code; $('btnCheckId').click(); });
  $('btnCancelId').onclick = () => $('editId').classList.add('hide');
  $('idInput').oninput = e => { e.target.value = e.target.value.toUpperCase().replace(/[^COL0-9-]/g, ''); };
  $('btnCheckId').onclick = async () => {
    const code = $('idInput').value.trim().toUpperCase(); $('idResult').innerHTML = '';
    try { const r = await api(`/scan/api/${token}/id`, {student_id: code});
      $('idResult').innerHTML = `<div class="alert info"><b>${esc(r.candidate.name)}</b><br>${esc(r.candidate.code)} · ${esc(r.candidate.year)} / ${esc(r.candidate.set)}<div class="actions" style="margin-top:8px"><button class="btn success small" id="btnYes">Yes, this is the correct student</button></div></div>`;
      $('btnYes').onclick = async () => { try { S = await api(`/scan/api/${token}/confirm-id`, {}); render(); } catch (e) { note(e.message); } };
    } catch (e) { $('idResult').innerHTML = `<div class="alert error">${esc(e.message)}</div>`; }
  };
  $('btnRetake').onclick = async () => { const p = cur.page || S.pages.filter(x => x.scanned).pop()?.page; if (!p) return newCapture();
    if (!confirm(`Remove page ${p} and capture it again?`)) return; S = await api(`/scan/api/${token}/retake`, {page: p}); cur = {}; render(); newCapture(); };
  $('btnCorrect').onclick = () => { const f = document.querySelector('.ans.flag:not(.done) select') || document.querySelector('#ansGrid select'); $('ansGrid').scrollIntoView({behavior: 'smooth'}); f?.focus(); };
  $('btnAgain').onclick = async () => { cur.vals = null; await refresh(); note('Review refreshed from the scanned data.', 'info'); };
  $('btnSave').onclick = () => save(false);
}
function newCapture() { blob = null; $('shot').classList.add('hide'); $('video').classList.remove('hide'); $('guide').classList.remove('hide'); ['btnRetakeShot', 'btnContinue'].forEach(i => $(i).classList.add('hide')); $('btnOpen').classList.remove('hide'); $('camMsg').innerHTML = ''; $('camPanel').scrollIntoView({behavior: 'smooth'}); openCamera(); }
async function save(replace, ackPublished) {
  const m = $('saveMsg'); m.innerHTML = '';
  if (!S.complete) return m.innerHTML = '<div class="alert error">Scan all pages first.</div>';
  if (!S.student) return m.innerHTML = '<div class="alert error">Verify the student identity first (confirm the detected student or use Edit Student ID).</div>';
  if (cur.vals.includes('?')) return m.innerHTML = '<div class="alert error">Review every multiple/uncertain item (choose an answer or Blank).</div>';
  if (!replace && !confirm(`Save result for ${S.student.name}?`)) return;
  try { const r = await api(`/scan/api/${token}/save`, {answers: cur.vals, ack: [...ack], confirm: true, replace, ack_published: !!ackPublished});
    $('review').innerHTML = `<div class="panel"><div class="alert success"><b>Saved.</b> ${esc(r.student)}: ${r.score}/${r.total} (${r.percentage}%). The grade is saved as a <b>draft</b>; publish it from Grades & records when ready.</div><div class="actions"><a class="btn primary" href="#" id="again">Scan next student</a><a class="btn" href="/results">Grades & records</a></div></div>`; $('camPanel').classList.add('hide'); $('again').href = location.pathname;
  } catch (e) {
    if (e.status === 409 && e.data.duplicate) { const d = e.data.duplicate; const pub = !!d.published; m.innerHTML = `<div class="alert error"><b>Duplicate result.</b> Existing: ${d.score}/${d.total} (${d.percentage}%) on ${esc(d.date)}.${pub ? '<br><b>Warning: this grade is already PUBLISHED.</b> Replacing it will change the score and turn the grade back to Draft, so it will no longer be published until you publish it again.' : ''}<div class="actions" style="margin-top:8px"><button class="btn danger" id="btnReplace">Replace existing result with this scan</button></div></div>`; $('btnReplace').onclick = () => { if (confirm(pub ? 'This grade is PUBLISHED. Replacing it changes the score and returns it to Draft until you publish it again. Continue?' : 'Replace the existing result? The grade returns to Draft.')) save(true, pub); }; }
    else m.innerHTML = `<div class="alert error">${esc(e.message)}</div>`;
  }
}
chips();
})();
