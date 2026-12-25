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
let track = null, torchOn = false, forceCam = '', openSeq = 0;
const MOBILE = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);   // phones keep the original simple camera behavior
function setLive(on) {
  $('cam').classList.toggle('desk', !MOBILE); $('cam').classList.toggle('live', on); document.body.style.overflow = on ? 'hidden' : '';
  placeGuide();
}
// the visible picture inside the <video> element (it may be letterboxed or cropped by object-fit)
function pictureRect(v) {
  const r = v.getBoundingClientRect(), f = getComputedStyle(v).objectFit === 'contain' ? Math.min : Math.max;
  const sc = f(r.width / v.videoWidth, r.height / v.videoHeight), w = v.videoWidth * sc, h = v.videoHeight * sc;
  return {left: r.left + (r.width - w) / 2, top: r.top + (r.height - h) / 2, width: w, height: h, sc};
}
// laptop view: keep the box on top of the picture itself, whatever shape the camera sends
const deskView = matchMedia('(min-width:861px)');
function placeGuide() {
  const cam = $('cam'), v = $('video'), g = $('guide');
  g.style.left = g.style.top = g.style.width = g.style.height = '';
  if (MOBILE || !deskView.matches || !cam.classList.contains('live') || !v.videoWidth) return;
  const p = pictureRect(v), c = cam.getBoundingClientRect(), h = Math.min(p.height * 0.90, p.width * 0.92 * 297 / 210);
  g.style.height = h + 'px'; g.style.width = h * 210 / 297 + 'px';
  g.style.left = p.left - c.left + p.width / 2 + 'px'; g.style.top = p.top - c.top + p.height / 2 + 'px';
}
addEventListener('resize', placeGuide);
$('video').addEventListener('resize', placeGuide);
// part of the camera frame to keep: the box plus a small margin so the corner marks are never shaved off
function guideCrop(v) {
  const g = $('guide').getBoundingClientRect(); if (!v.videoWidth || !g.width) return null;
  const p = pictureRect(v), m = 0.06;
  const x0 = Math.max(0, (g.left - g.width * m - p.left) / p.width), x1 = Math.min(1, (g.right + g.width * m - p.left) / p.width);
  const y0 = Math.max(0, (g.top - g.height * m - p.top) / p.height), y1 = Math.min(1, (g.bottom + g.height * 0.12 - p.top) / p.height);
  return x1 > x0 && y1 > y0 ? {x: x0, y: y0, w: x1 - x0, h: y1 - y0} : null;
}
async function cropTo(blobIn, c) {
  if (!c) return blobIn;
  const bmp = await createImageBitmap(blobIn), cv = document.createElement('canvas');
  cv.width = Math.round(bmp.width * c.w); cv.height = Math.round(bmp.height * c.h);
  cv.getContext('2d').drawImage(bmp, bmp.width * c.x, bmp.height * c.y, bmp.width * c.w, bmp.height * c.h, 0, 0, cv.width, cv.height);
  bmp.close?.();
  return new Promise(r => cv.toBlob(r, 'image/jpeg', 0.95));
}
const savedCam = () => { try { return localStorage.getItem('omrCam') || ''; } catch (e) { return ''; } };
const saveCam = id => { try { id ? localStorage.setItem('omrCam', id) : localStorage.removeItem('omrCam'); } catch (e) {} };
// getUserMedia with a timeout, so a dead/virtual camera can never leave the scanner hanging
function gum(video, ms = 8000) {
  return new Promise((res, rej) => {
    let done = false;
    const t = setTimeout(() => { done = true; rej(Object.assign(new Error('timeout'), {name: 'TimeoutError'})); }, ms);
    navigator.mediaDevices.getUserMedia({video, audio: false}).then(s => {
      if (done) { s.getTracks().forEach(x => x.stop()); return; }
      done = true; clearTimeout(t); res(s);
    }, e => { if (done) return; done = true; clearTimeout(t); rej(e); });
  });
}
const waitFrames = (v, ms = 4000) => new Promise((res, rej) => {
  const t0 = Date.now();
  (function chk() { if (v.videoWidth > 0 && v.readyState >= 2) return res(); if (Date.now() - t0 > ms) return rej(Object.assign(new Error('no frames'), {name: 'TimeoutError'})); setTimeout(chk, 150); })();
});
async function openCameraDesktop() {
  const my = ++openSeq;
  note(''); $('camMsg').innerHTML = ''; stopCamera(); closeCamList();
  if (!navigator.mediaDevices?.getUserMedia) { $('camMsg').innerHTML = '<div class="alert error">Camera access is blocked because this page is not using a secure HTTPS address. Do not change Chrome Flags. Ask the system administrator to finish the one-time HTTPS certificate setup, then reopen the secure school link. You may use the gallery backup below for now.</div>'; return; }
  let st = null;
  try {
    const size = {width: {ideal: 3264}, height: {ideal: 2448}};
    const pref = forceCam || savedCam();
    if (pref) {
      try { st = await gum({deviceId: {exact: pref}, ...size}); }
      catch (e) { st = null; if (forceCam) throw e; }   // a camera the user picked is never silently replaced
    }
    if (!st) {
      try { st = await gum({facingMode: {ideal: 'environment'}, ...size}); }
      catch (e) { if (e.name === 'OverconstrainedError') st = await gum({facingMode: {ideal: 'environment'}}); else throw e; }
    }
    if (my !== openSeq) { st.getTracks().forEach(t => t.stop()); return; }   // a newer choice was made meanwhile
    stream = st; track = st.getVideoTracks()[0];
    const v = $('video'); v.srcObject = st; await Promise.race([v.play(), new Promise(r => setTimeout(r, 3000))]); await waitFrames(v);
    if (my !== openSeq) return;
    $('shot').classList.add('hide'); v.classList.remove('hide'); $('guide').classList.remove('hide'); $('camTip').classList.remove('hide');
    ['btnOpen', 'btnRetakeShot', 'btnContinue'].forEach(i => $(i).classList.add('hide')); $('btnShot').classList.remove('hide');
    setLive(true); tuneCamera(); startDetect();
    checkBlack(v, my);
  } catch (e) {
    if (my !== openSeq) { st?.getTracks().forEach(t => t.stop()); return; }
    stopCamera(); setLive(false);
    const m = ({NotAllowedError: 'Camera permission was not allowed. Allow Camera once for this secure school website, then tap Start Scan again.', NotFoundError: 'No camera was found on this device. Choose another camera below.', NotReadableError: 'This camera is busy or not available. Choose another camera below.', TimeoutError: 'This camera is not responding (no picture). Choose another camera below.', OverconstrainedError: 'The requested camera mode is not supported. Choose another camera below.'})[e.name] || ('Could not open the camera: ' + e.message);
    $('camMsg').innerHTML = `<div class="alert error">${esc(m)}</div>`;
    $('btnOpen').classList.remove('hide');
    if (e.name !== 'NotAllowedError') openCamList();
  }
}
// phones: the original, unchanged way of opening the camera
let mOpening = false;
async function openCameraMobile() {
  if (mOpening) return;   // ignore double taps: two calls at once stop each other's stream and play() gets interrupted
  mOpening = true;
  try {
    note(''); $('camMsg').innerHTML = ''; stopCamera();
    if (!navigator.mediaDevices?.getUserMedia) { $('camMsg').innerHTML = '<div class="alert error">Camera access is blocked because this page is not using a secure HTTPS address. Do not change Chrome Flags. Ask the system administrator to finish the one-time HTTPS certificate setup, then reopen the secure school link. You may use the gallery backup below for now.</div>'; return; }
    const v = $('video'); v.srcObject = null;   // drop the old, stopped stream before loading a new one
    const hi = {facingMode: {ideal: 'environment'}, width: {ideal: 3264}, height: {ideal: 2448}};
    const pref = ($('camSel') && $('camSel').value) || savedCam();
    if (pref) { try { stream = await navigator.mediaDevices.getUserMedia({video: {deviceId: {exact: pref}, width: {ideal: 3264}, height: {ideal: 2448}}, audio: false}); } catch (e) { stream = null; } }
    if (!stream) try { stream = await navigator.mediaDevices.getUserMedia({video: hi, audio: false}); }
    catch (e) { if (e.name === 'OverconstrainedError') stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}}, audio: false}); else throw e; }
    track = stream.getVideoTracks()[0];
    v.srcObject = stream;
    // "play() was interrupted by a new load request" (AbortError) is harmless: wait a moment and play again
    try { await v.play(); }
    catch (e) { if (e.name !== 'AbortError') throw e; await wait(300); await v.play().catch(() => {}); }
    $('shot').classList.add('hide'); v.classList.remove('hide'); $('guide').classList.remove('hide'); $('camTip').classList.remove('hide');
    ['btnOpen', 'btnRetakeShot', 'btnContinue'].forEach(i => $(i).classList.add('hide')); $('btnShot').classList.remove('hide');
    setLive(true); tuneCamera(); startDetect();
  } catch (e) {
    stopCamera(); setLive(false);
    const m = {NotAllowedError: 'Camera permission was not allowed. Allow Camera once for this secure school website, then tap Start Scan again.', NotFoundError: 'No camera was found on this device.', NotReadableError: 'The camera is busy in another app. Close it and try again.', OverconstrainedError: 'The requested camera mode is not supported.'}[e.name] || ('Could not open the camera: ' + e.message);
    $('camMsg').innerHTML = `<div class="alert error">${esc(m)}</div>`;
    $('btnOpen').classList.remove('hide');
  } finally { mOpening = false; }
}
const openCamera = () => MOBILE ? openCameraMobile() : openCameraDesktop();
// if the picture stays completely black, tell the person and open the camera list
function checkBlack(v, my) {
  setTimeout(() => {
    if (my !== openSeq || !stream) return;
    try {
      const c = document.createElement('canvas'); c.width = 32; c.height = 24; const x = c.getContext('2d');
      x.drawImage(v, 0, 0, 32, 24); const d = x.getImageData(0, 0, 32, 24).data; let sum = 0;
      for (let i = 0; i < d.length; i += 4) sum += d[i] + d[i + 1] + d[i + 2];
      if (sum / (d.length / 4) / 3 < 2) { $('camTip').textContent = 'Black screen? Tap the flip-camera button to choose another camera.'; }
    } catch (e) {}
  }, 2500);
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
// ---- camera list: always available (live view 🔄 button, "Change camera" button, and after any camera error) ----
function closeCamList() { $('camListModal')?.remove(); }
async function openCamList() {
  closeCamList();
  const m = document.createElement('div'); m.id = 'camListModal';
  m.style.cssText = 'position:fixed;inset:0;z-index:400;background:#000a;display:flex;align-items:center;justify-content:center;padding:16px';
  m.innerHTML = '<div style="background:#fff;color:#111;border-radius:14px;max-width:460px;width:100%;max-height:85vh;overflow:auto;padding:16px"><h3 style="margin:0 0 4px">Choose a camera</h3><div class="muted" style="margin-bottom:10px">Tap a camera to use it. You can change it again any time.</div><div id="camListBody">Looking for cameras…</div></div>';
  m.addEventListener('click', e => { if (e.target === m) closeCamList(); });
  document.body.appendChild(m);
  await fillCamList();
}
async function fillCamList() {
  const body = $('camListBody'); if (!body) return;
  let cams = [];
  try {
    cams = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
    if (cams.length && cams.every(d => !d.label) && !stream) {   // names stay hidden until a camera was allowed once
      try { (await gum({}, 4000)).getTracks().forEach(t => t.stop()); cams = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput'); } catch (e) {}
    }
  } catch (e) {}
  if (!$('camListBody')) return;
  const cur = track?.getSettings?.().deviceId || forceCam || savedCam();
  const btn = 'display:block;width:100%;text-align:left;margin:6px 0;padding:12px;border:1px solid #cfd8e6;border-radius:10px;background:#f6f9ff;font-size:15px;cursor:pointer';
  body.innerHTML = (cams.length
    ? cams.map((d, i) => `<button type="button" data-id="${esc(d.deviceId)}" style="${btn}${d.deviceId === cur ? ';border-color:#0b5cab;background:#e3f0ff' : ''}">📷 ${esc(d.label || 'Camera ' + (i + 1))}${d.deviceId === cur ? ' <small>(current)</small>' : ''}</button>`).join('')
    : '<div class="alert error">No camera was found. Plug in or enable a camera, then tap Refresh.</div>')
    + `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px"><button type="button" class="btn" id="camListRefresh">Refresh list</button><button type="button" class="btn" id="camListReset">Reset saved camera</button><button type="button" class="btn" id="camListClose">Cancel</button></div>`;
  body.querySelectorAll('button[data-id]').forEach(b => b.onclick = () => { forceCam = b.dataset.id; saveCam(forceCam); openCamera(); });
  $('camListRefresh').onclick = fillCamList;
  $('camListReset').onclick = () => { forceCam = ''; saveCam(''); openCamera(); };
  $('camListClose').onclick = closeCamList;
}
// ---- live corner check: the guide frame turns green when all 4 black corner marks are inside it (a helper only; the server still checks the photo) ----
let detTimer = null, detCv = null, detPrev = -2, detHold = 0, detShown = -2;
const DET_W = 320;
function findMark(d, cw, x0, y0, x1, y1, gw) {
  const w = x1 - x0, h = y1 - y0; if (w < 12 || h < 12) return false;
  const gray = new Uint8Array(w * h), hist = new Uint16Array(256);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { const i = ((y0 + y) * cw + x0 + x) * 4, l = (d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29) >> 8; gray[y * w + x] = l; hist[l]++; }
  let acc = 0, p90 = 255; for (let t = 0; t < 256; t++) { acc += hist[t]; if (acc >= w * h * 0.9) { p90 = t; break; } }
  if (p90 < 80) return false;                         // too dark to judge
  const th = p90 * 0.5, seen = new Uint8Array(w * h), maxS = Math.max(5, gw * 0.14), minS = Math.max(3, gw * 0.015);
  for (let s = 0; s < w * h; s++) {
    if (seen[s] || gray[s] >= th) continue;
    const st = [s]; seen[s] = 1; let area = 0, minx = w, maxx = 0, miny = h, maxy = 0, edge = false;
    while (st.length) {
      const p = st.pop(), x = p % w, y = (p / w) | 0; area++;
      if (x < minx) minx = x; if (x > maxx) maxx = x; if (y < miny) miny = y; if (y > maxy) maxy = y;
      if (x === 0 || y === 0 || x === w - 1 || y === h - 1) edge = true;
      if (x > 0 && !seen[p - 1] && gray[p - 1] < th) { seen[p - 1] = 1; st.push(p - 1); }
      if (x < w - 1 && !seen[p + 1] && gray[p + 1] < th) { seen[p + 1] = 1; st.push(p + 1); }
      if (y > 0 && !seen[p - w] && gray[p - w] < th) { seen[p - w] = 1; st.push(p - w); }
      if (y < h - 1 && !seen[p + w] && gray[p + w] < th) { seen[p + w] = 1; st.push(p + w); }
    }
    if (edge) continue;                               // touches the border: a shadow or the table, not a mark
    const bw = maxx - minx + 1, bh = maxy - miny + 1, r = bw / bh;
    if (bw >= minS && bh >= minS && bw <= maxS && bh <= maxS && r > 0.7 && r < 1.43 && area / (bw * bh) >= 0.7) return true;
  }
  return false;
}
function cornerCount() {
  const v = $('video'), g = $('guide'); if (!v.videoWidth || !v.videoHeight) return -1;
  const vr = v.getBoundingClientRect(), gr = g.getBoundingClientRect(); if (!vr.width || !gr.width) return -1;
  const sc = getComputedStyle(v).objectFit === 'contain' ? Math.min(vr.width / v.videoWidth, vr.height / v.videoHeight) : Math.max(vr.width / v.videoWidth, vr.height / v.videoHeight);
  const ox = vr.left + (vr.width - v.videoWidth * sc) / 2, oy = vr.top + (vr.height - v.videoHeight * sc) / 2;
  const k = Math.min(1, Math.max(DET_W / v.videoWidth, 260 / (gr.width / sc)));   // keep the box at least 260px wide so small marks survive
  const gx = (gr.left - ox) / sc * k, gy = (gr.top - oy) / sc * k, gw = gr.width / sc * k, gh = gr.height / sc * k;
  const cw = Math.round(v.videoWidth * k), ch = Math.round(v.videoHeight * k);
  if (!detCv) { detCv = document.createElement('canvas'); }
  detCv.width = cw; detCv.height = ch; const cx = detCv.getContext('2d', {willReadFrequently: true}); cx.drawImage(v, 0, 0, cw, ch);
  const d = cx.getImageData(0, 0, cw, ch).data; let n = 0;
  for (const [sx, sy] of [[0, 0], [1, 0], [0, 1], [1, 1]]) {
    const x0 = Math.max(0, Math.round(sx ? gx + gw * 0.74 : gx - gw * 0.04)), x1 = Math.min(cw, Math.round(sx ? gx + gw * 1.04 : gx + gw * 0.26));
    const y0 = Math.max(0, Math.round(sy ? gy + gh * 0.80 : gy - gh * 0.03)), y1 = Math.min(ch, Math.round(sy ? gy + gh * 1.03 : gy + gh * 0.20));
    if (findMark(d, cw, x0, y0, x1, y1, gw)) n++;
  }
  return n;
}
function showDetect(n) {
  const g = $('guide'), cam = $('cam'); let pill = $('camStat');
  if (!pill) { pill = document.createElement('div'); pill.id = 'camStat'; pill.className = 'cam-stat'; pill.setAttribute('aria-live', 'polite'); cam.appendChild(pill); }
  g.classList.toggle('g-ok', n === 4); g.classList.toggle('g-part', n >= 2 && n < 4);
  pill.className = 'cam-stat ' + (n === 4 ? 'ok' : n >= 2 ? 'part' : '');
  pill.textContent = n === 4 ? '✓ Sheet detected. Hold steady, then tap the shutter.' : n >= 2 ? `Corner marks found: ${n}/4. Fit the whole sheet inside the frame.` : 'Looking for the 4 black corner marks…';
  if (n === 4 && detShown !== 4) buzz(12);
  detShown = n;
}
function startDetect() {
  stopDetect(); detPrev = -2; detHold = 0; detShown = -2;
  detTimer = setInterval(() => {
    if (document.hidden || !stream || $('video').classList.contains('hide')) return;
    let n; try { n = cornerCount(); } catch (e) { return; }
    if (n < 0) return;
    if (n === detPrev) detHold++; else { detPrev = n; detHold = 0; }
    if (detHold >= 1 && n !== detShown) showDetect(n);   // same result twice in a row, so the frame does not flicker
  }, 220);
}
function stopDetect() {
  clearInterval(detTimer); detTimer = null; detShown = -2;
  $('camStat')?.remove(); $('guide')?.classList.remove('g-ok', 'g-part');
}
function stopCamera() { stopDetect(); stream?.getTracks().forEach(t => t.stop()); stream = null; track = null; torchOn = false; if (!MOBILE) { try { $('video').srcObject = null; } catch (e) {} } }
function closeCamera() {
  if (!MOBILE) openSeq++; stopCamera(); setLive(false);
  $('video').classList.add('hide'); $('guide').classList.add('hide'); $('camTip').classList.add('hide'); $('btnShot').classList.add('hide'); $('btnOpen').classList.remove('hide');
}
['btnCams', 'btnChangeCam'].forEach(id => { const b = $(id); if (!b) return; if (MOBILE) b.classList.add('hide'); else b.onclick = openCamList; });
navigator.mediaDevices?.addEventListener?.('devicechange', () => { if ($('camListBody')) fillCamList(); });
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
const REDUCE = matchMedia('(prefers-reduced-motion: reduce)').matches;
const wait = ms => new Promise(r => setTimeout(r, ms));
const buzz = p => { try { navigator.vibrate && navigator.vibrate(p); } catch (e) {} };
// shutter feedback: white flash + "Captured" chip, shown on the frozen photo
function shutterFx() {
  const cam = $('cam'); cam.querySelectorAll('.flash,.cap-chip').forEach(x => x.remove());
  const f = document.createElement('div'); f.className = 'flash'; cam.appendChild(f);
  const c = document.createElement('div'); c.className = 'cap-chip'; c.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>Captured'; cam.appendChild(c);
  setTimeout(() => f.remove(), 450);
  return c;
}
async function capture() {
  const v = $('video'); if (!v.videoWidth || capturing) return;
  capturing = true; $('btnShot').disabled = true;
  try {
    const crop = guideCrop(v);   // read the box before anything moves or hides
    const b = await cropTo(await grabStill(v), crop); if (!b) throw new Error('empty');
    blob = b; buzz(15);
    // freeze: the photo replaces the live picture at once (still full-screen) while the flash and chip play
    $('shot').src = URL.createObjectURL(b); $('shot').classList.remove('hide'); v.classList.add('hide'); $('guide').classList.add('hide'); $('camTip').classList.add('hide');
    const chip = shutterFx();
    await wait(REDUCE ? 250 : 750);
    chip.remove();
    stopCamera(); setLive(false);
    $('btnShot').classList.add('hide'); $('btnRetakeShot').classList.remove('hide'); $('btnContinue').classList.remove('hide');
    $('cam').scrollIntoView({behavior: 'smooth', block: 'center'});
  } catch (e) { $('camMsg').innerHTML = '<div class="alert error">Could not take the picture. Try again.</div>'; }
  finally { capturing = false; $('btnShot').disabled = false; }
}
// Continue: a laser line sweeps over the photo while it uploads and is processed
function laser(on) {
  const cam = $('cam'); cam.querySelectorAll('.laser').forEach(x => x.remove()); cam.classList.toggle('scanning', on);
  if (on) { const l = document.createElement('div'); l.className = 'laser'; l.setAttribute('aria-hidden', 'true'); l.innerHTML = '<i></i><span class="laser-tx" id="laserTx"></span>'; cam.appendChild(l); }
}
// the steps are estimated from the usual time each part takes; the bar waits at 92% until the server answers
const STAGES = [[0, 'Uploading the picture…', 12], [1200, 'Straightening and aligning the sheet…', 35], [2600, 'Reading the Student ID bubbles…', 60], [4200, 'Reading the answers…', 80], [7000, 'Almost done…', 92]];
let stageTimers = [];
function stageSet(txt, pct) { const a = $('progTx'), b = $('progBar'), c = $('laserTx'); if (a) a.textContent = txt; if (b) b.style.width = pct + '%'; if (c) c.textContent = txt; }
function stageStart() {
  stageStop(); $('camMsg').innerHTML = '<div class="alert info prog"><div class="prog-row"><span class="spin"></span><span id="progTx"></span></div><div class="pbar"><i id="progBar"></i></div></div>';
  STAGES.forEach(([ms, t, p]) => stageTimers.push(setTimeout(() => stageSet(t, p), ms)));
}
function stageStop() { stageTimers.forEach(clearTimeout); stageTimers = []; }
async function upload() {
  if (!blob) return; $('btnContinue').disabled = true; $('btnRetakeShot').disabled = true; laser(true);
  stageStart();
  try {
    if (!token) { S = await api('/scan/api/start', {exam_id: OMR.examId}); token = S.token; }
    const f = new FormData(); f.append('image', blob, 'sheet.jpg');
    S = await api(`/scan/api/${token}/page`, null, f); stageStop(); stageSet('Done ✓', 100); if (!REDUCE) await wait(300); $('camMsg').innerHTML = ''; blob = null; cur = {page: S.captured_page, warnings: S.warnings || []};
    render(); 
  } catch (e) {
    stageStop();
    $('camMsg').innerHTML = `<div class="alert error"><b>Could not use this picture.</b> ${esc(e.message)}<br>Tap <b>Retake</b> and capture again.</div>`;
  } finally { laser(false); $('btnContinue').disabled = false; $('btnRetakeShot').disabled = false; }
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
  const pagesHtml = S.pages.filter(p => p.scanned).map(p => `<figure><img src="${p.orig}?t=${Date.now()}" alt=""><figcaption>Page ${p.page}: original capture</figcaption></figure><figure><div class="fig-wrap"><img class="clean-img" data-page="${p.page}" src="${p.clean}?t=${Date.now()}" alt="">${(p.marks ?? 4) >= 4 ? `<span class="mark-chip">${p.marks ?? 4}/4 alignment marks ✓</span>` : ""}${(p.warnings || []).some(w => /blurry/i.test(w)) ? `<span class="mark-chip warn">Slightly blurry</span>` : ""}</div><figcaption>Page ${p.page}: cleaned & aligned · <span class="legend"><i class="g"></i>correct <i class="r"></i>wrong</span> · sharpness ${p.quality?.sharpness}, brightness ${p.quality?.brightness}</figcaption></figure>`).join('');
  const warns = [...(cur.warnings || []), ...S.pages.flatMap(p => p.warnings || [])].map(w => `<div class="alert info">${esc(w)}</div>`).join('');
  const headerImgs = S.pages.filter(p => p.scanned && p.page === 1).map(p => `<figure><img src="${p.header}?t=${Date.now()}" alt=""><figcaption>Printed header — confirm it shows this examination (EX-${String(S.exam.id).padStart(6, '0')})</figcaption></figure>`).join('');
  R.innerHTML = `
  ${missing.length ? `<div class="alert error"><b>Incomplete scan.</b> Page(s) ${missing.join(', ')} still need to be scanned. Results cannot be saved until every page is scanned. <div class="actions" style="margin-top:8px"><button class="btn primary small" id="btnNext">Scan page ${missing[0]}</button></div></div>` : ''}
  <div class="panel"><h2>1 · Images</h2>${warns}<div class="imgs">${pagesHtml}${headerImgs}</div></div>
  <div class="panel"><h2>2 · Student</h2>${S.pages.filter(p => p.scanned && p.page === 1).map(p => `<figure style="margin:0 0 10px"><img src="${p.idimg}?t=${Date.now()}" alt="Written ID" style="max-width:340px;width:100%;border:1px solid #c4d0e4;border-radius:8px"><figcaption class="muted">Student ID bubbles as read by the scanner (green = digit read, red = unclear).</figcaption></figure>`).join('')}<div class="idrow">COL - ${idBoxes}</div><p class="muted">Detected: <b>${esc(S.detected_id || 'not readable')}</b></p>${idHtml}
    <div id="editId" class="hide panel" style="background:#f7faff"><label>Correct Student ID<input id="idInput" maxlength="11" placeholder="COL-00-0000" autocapitalize="characters" autocomplete="off" inputmode="text"></label><div class="actions"><button class="btn primary small" id="btnCheckId">Check ID</button><button class="btn small" id="btnCancelId">Cancel</button></div><div id="idResult"></div></div></div>
  <div class="panel"><h2>3 · Examination</h2><div class="form-grid"><p>${esc(S.exam.subject)}<br><small>Subject</small></p><p>${S.exam.items}<br><small>Items</small></p><p>${esc(S.exam.type || '')}<br><small>Type</small></p></div></div>
  <div class="panel"><h2>4 · Detected answers</h2><p class="muted" id="ansSummary"></p><div class="ans-grid" id="ansGrid"></div></div>
  <div class="panel"><h2>5 · Results</h2><div class="stats" id="gradeBox"></div>${S.existing ? `<div class="alert error"><b>A result already exists</b> for this student: ${S.existing.score}/${S.existing.total} (${S.existing.percentage}%) saved ${esc(S.existing.date)}. Saving requires replacing it.${S.existing.published ? ' <b>Its grade is already PUBLISHED; replacing it will return the grade to Draft until you publish it again.</b>' : ''}</div>` : ''}
    <div class="bar"><button class="btn" id="btnRetake">Retake picture</button><button class="btn" id="btnEditId2">Edit Student ID</button><button class="btn" id="btnCorrect">Correct detected answers</button><button class="btn" id="btnAgain">Review again</button><button class="btn success" id="btnSave">Confirm and save</button></div><div id="saveMsg"></div></div>`;
  cur.reveal = true; drawAnswers(); regrade(); bind();
}
function drawAnswers() {
  const g = $('ansGrid'); if (!g) return;
  g.innerHTML = S.items.map((it, i) => {
    if (!it) return `<div class="ans blank"><b>${i + 1}.</b><small>not scanned</small></div>`;
    const v = cur.vals[i], flag = it.status === 'multi' || it.status === 'uncertain', done = ack.has(it.n);
    return `<div class="ans ${flag ? 'flag' + (done ? ' done' : '') : ''} ${v === '' ? 'blank' : ''}"><b>${it.n}.</b><select data-i="${i}" aria-label="Item ${it.n}">${flag ? `<option value="?" ${v === '?' ? 'selected' : ''}>${it.status === 'multi' ? 'MULTI ' + esc(it.marks) : 'UNSURE'}</option>` : ''}<option value="" ${v === '' ? 'selected' : ''}>Blank</option>${(it.letters || 'ABCDE').split('').map(a => `<option ${v === a ? 'selected' : ''}>${a}</option>`).join('')}</select></div>`;
  }).join('');
  g.querySelectorAll('select').forEach(s => s.onchange = () => { const i = +s.dataset.i; cur.vals[i] = s.value; if (s.value !== '?') ack.add(S.items[i].n); else ack.delete(S.items[i].n); drawAnswers(); regrade(); });
  paintAns();
  const n = S.items.filter(Boolean); const blank = cur.vals.filter(v => v === '').length, flagged = n.filter(it => (it.status === 'multi' || it.status === 'uncertain') && !ack.has(it.n)).length;
  $('ansSummary').innerHTML = `Unanswered: <b>${blank}</b> · Multiple/uncertain still to review: <b style="color:${flagged ? '#b42318' : '#14804a'}">${flagged}</b>. Unclear marks are never counted automatically — choose the answer or Blank.`;
}
// green = correct, red = wrong on the answer cells, and on the bubbles of the sheet picture
function paintAns() {
  document.querySelectorAll('#ansGrid .ans').forEach((c, i) => { c.classList.toggle('right', cur.res?.[i] === 'right'); c.classList.toggle('wrong', cur.res?.[i] === 'wrong'); });
}
let markSeq = 0;
async function markImages() {
  const seq = ++markSeq;
  for (const img of document.querySelectorAll('img.clean-img')) {
    try {
      const r = await fetch(`/scan/api/${token}/marked/${img.dataset.page}`, {method: 'POST', headers: {'X-CSRF-Token': CSRF, 'Content-Type': 'application/json'}, body: JSON.stringify({answers: cur.vals.map(v => v === '?' ? '' : v)})});
      if (!r.ok || seq !== markSeq) continue;
      const u = URL.createObjectURL(await r.blob()), old = img.dataset.blobUrl; img.src = u; img.dataset.blobUrl = u; if (old) URL.revokeObjectURL(old);
    } catch (e) {}
  }
}
let gt, lastRem = null;
// numbers count up from 0, only when the result first appears (not on every answer edit)
function countUp(el, to, dec) {
  if (REDUCE || !isFinite(to)) { el.textContent = to.toFixed(dec); return; }
  const t0 = performance.now(), D = 900;
  const f = ts => { const p = Math.min((ts - t0) / D, 1); el.textContent = (to * (1 - Math.pow(1 - p, 3))).toFixed(dec); if (p < 1) requestAnimationFrame(f); };
  el.textContent = (0).toFixed(dec); requestAnimationFrame(f);
}
function regrade() { clearTimeout(gt); gt = setTimeout(async () => {
  try { const g = await api(`/scan/api/${token}/grade`, {answers: cur.vals.map(v => v === '?' ? '' : v)});
    const first = !!cur.reveal; cur.reveal = false;
    const rem = g.remarks === 'Passed' || g.remarks === 'Failed' ? g.remarks : null;
    const popRem = !!rem && (first || rem !== lastRem); lastRem = rem;
    const cell = (k, v) => `<div class="stat"><span>${k}</span><strong class="small-strong" style="font-size:22px">${v}</strong></div>`;
    const num = v => `<span data-cu>${esc(v)}</span>`;
    $('gradeBox').innerHTML = [
      cell('Correct', num(g.correct)), cell('Incorrect', num(g.incorrect)), cell('Unanswered', num(g.unanswered)),
      cell('Score', `${num(g.score)}/${esc(g.total)}`), cell('Percentage', `${num(g.percentage)}%`),
      cell('Grade', esc(g.grade ?? '—')),
      cell('Remarks', rem ? `<span class="pill ${rem} rem-pill${popRem ? ' pop' : ''}">${rem}</span>` : esc(g.remarks ?? '—'))
    ].join('');
    if (first) $('gradeBox').querySelectorAll('[data-cu]').forEach(el => {
      const raw = el.textContent.trim(), n = parseFloat(raw); if (!isFinite(n)) return;
      countUp(el, n, (raw.split('.')[1] || '').length);
    });
    if (popRem) buzz(rem === 'Passed' ? [10, 40, 18] : 20);
    cur.res = g.result || []; paintAns(); markImages();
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
