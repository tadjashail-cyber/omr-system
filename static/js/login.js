// Animated sign-in.
// PHONE:  wrong password -> red, shakes, the dots fall off. Correct -> green, dots hop, check mark pops in.
// LAPTOP: wrong password -> lock badge shakes, the dots burst outward, the banner flashes red. Correct -> green sweep + wave, check, the banner glows and the page slides away.
// Also: "Keep me signed in" reminder text and a Caps Lock warning.
(function () {
  const form = document.querySelector('.login-form'); if (!form) return;
  const btn = form.querySelector('button.btn.primary');
  const pwWrap = form.querySelector('.pw');
  const pwInput = pwWrap && pwWrap.querySelector('input'); if (!btn || !pwInput) return;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const wait = ms => new Promise(r => setTimeout(r, reduce ? Math.min(ms, 250) : ms));
  const label = btn.textContent; let busy = false;
  const isDesk = () => matchMedia('(min-width: 861px) and (hover: hover) and (pointer: fine)').matches;
  const box = form.closest('.login') || document.body;
  const CHECK = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path class="lg-tick" d="M5 12.5l4.5 4.5L19 7.5"/></svg>';

  // Draw the typed characters on top of the input so each one can move on its own.
  function makeDots(state) {
    const cs = getComputedStyle(pwInput), masked = pwInput.type === 'password';
    const desk = document.body.classList.contains('lg-desk');
    const layer = document.createElement('div'); layer.className = 'pw-dots ' + state + (desk ? (state === 'bad' ? ' burst' : ' wave') : ''); layer.setAttribute('aria-hidden', 'true');
    const wr = pwWrap.getBoundingClientRect(), ir = pwInput.getBoundingClientRect();     // measured on screen, so it lines up on any browser / zoom level
    Object.assign(layer.style, {
      top: (ir.top - wr.top) + 'px', left: (ir.left - wr.left) + 'px', width: ir.width + 'px', height: ir.height + 'px',
      paddingLeft: (parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth)) + 'px',
      fontFamily: cs.fontFamily, fontSize: cs.fontSize, fontWeight: cs.fontWeight, letterSpacing: cs.letterSpacing
    });
    [...pwInput.value].slice(0, 24).forEach((ch, i) => {
      const s = document.createElement('span'); s.textContent = masked ? '\u2022' : ch;
      s.style.setProperty('--i', i); s.style.setProperty('--r', (Math.random() * 120 - 60).toFixed(0) + 'deg'); s.style.setProperty('--x', (Math.random() * 40 - 20).toFixed(0) + 'px');
      s.style.setProperty('--x2', (Math.random() * 260 - 130).toFixed(0) + 'px'); s.style.setProperty('--y2', (-30 - Math.random() * 90).toFixed(0) + 'px');
      layer.appendChild(s);
    });
    pwWrap.appendChild(layer); pwInput.classList.add('pw-ghost'); return layer;
  }

  function sync(doc) {                       // take the new message / CAPTCHA / token from the server's reply
    [['login-alerts'], ['captcha-slot'], ['csrf-slot']].forEach(([id]) => {
      const a = document.getElementById(id), b = doc.getElementById(id); if (a && b) a.innerHTML = b.innerHTML;
    });
  }

  async function fail(doc) {
    const desk = isDesk(); document.body.classList.toggle('lg-desk', desk);
    sync(doc); btn.textContent = label;
    pwWrap.classList.add('is-bad');
    const shaker = desk ? pwWrap : form; shaker.classList.remove('shake'); void shaker.offsetWidth; shaker.classList.add('shake');
    let lock = null;
    if (desk) {
      box.classList.remove('denied'); void box.offsetWidth; box.classList.add('denied');
      lock = document.createElement('span'); lock.className = 'pw-lock'; lock.setAttribute('aria-hidden', 'true');
      lock.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg>';
      pwWrap.appendChild(lock);
    }
    const layer = makeDots('bad'); const n = layer.children.length;
    if (desk) { await wait(450 + n * 28 + 750); }
    else { await wait(550); layer.classList.add('fall'); await wait(800 + n * 35 + 100); }
    layer.remove(); if (lock) lock.remove(); box.classList.remove('denied');
    pwInput.value = ''; pwInput.classList.remove('pw-ghost'); pwInput.readOnly = false;
    pwWrap.classList.remove('is-bad'); form.classList.remove('shake'); pwWrap.classList.remove('shake');
    btn.disabled = false; btn.textContent = label; busy = false;
    (form.querySelector('#captcha-slot input') || pwInput).focus();
  }

  async function succeed(url) {
    document.getElementById('login-alerts').innerHTML = '';
    const desk = isDesk(); document.body.classList.toggle('lg-desk', desk);
    pwWrap.classList.add('is-ok'); makeDots('ok');
    if (desk) { const sw = document.createElement('span'); sw.className = 'pw-sweep'; sw.setAttribute('aria-hidden', 'true'); pwWrap.appendChild(sw); }
    if (!pwWrap.querySelector('.pw-check')) {
      const c = document.createElement('span'); c.className = 'pw-check'; c.innerHTML = CHECK; pwWrap.appendChild(c);
    }
    btn.classList.remove('is-loading'); btn.classList.add('is-ok'); btn.innerHTML = CHECK + '<span>Signed in</span>';
    await wait(1300);
    try { sessionStorage.setItem('hf-in', '1'); } catch (_) {}
    document.body.classList.add('lg-leave'); await wait(desk ? 560 : 420);   // fade the login screen out before opening the dashboard
    location.assign(url);
  }

  form.addEventListener('submit', async e => {
    e.preventDefault(); if (busy) return; busy = true;
    pwInput.readOnly = true; btn.disabled = true; btn.classList.add('is-loading'); btn.innerHTML = '<span class="btn-spin"></span><span>Signing in…</span>';
    try {
      const res = await fetch(form.getAttribute('action') || location.href, { method: 'POST', body: new FormData(form), credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' } });
      btn.classList.remove('is-loading');
      if (res.redirected && new URL(res.url).pathname !== location.pathname) {          // server sent us to the dashboard = correct
        try { if (window.PasswordCredential && navigator.credentials) navigator.credentials.store(new PasswordCredential(form)); } catch (_) {}
        return succeed(res.url);
      }
      const doc = new DOMParser().parseFromString(await res.text(), 'text/html');
      if (!res.ok || !doc.querySelector('.login-form')) throw new Error('unexpected reply');
      return fail(doc);
    } catch (err) { form.submit(); }                                                     // no network / odd reply: do the normal sign-in
  });

  // ---- reminder under "Keep me signed in" ----
  const keep = document.getElementById('remember'), hint = document.getElementById('keep-hint');
  function showHint() {
    if (!keep || !hint) return;
    const d = hint.dataset.days || '14';
    hint.innerHTML = keep.checked
      ? 'You will stay signed in on this device. If you do not open the system for <b>' + d + ' days</b>, you will need to enter your email and password again. Use this only on your own phone or laptop.'
      : 'Tip: tick this on your own phone or laptop so you do not have to sign in every time. Leave it unticked on a shared computer.';
    hint.classList.remove('swap'); void hint.offsetWidth; hint.classList.add('swap');
  }
  if (keep) { keep.addEventListener('change', showHint); showHint(); }

  // ---- Caps Lock warning (keyboards only) ----
  const caps = document.getElementById('caps-warn');
  if (caps) {
    const chk = e => { if (e.getModifierState) caps.hidden = !e.getModifierState('CapsLock'); };
    pwInput.addEventListener('keydown', chk); pwInput.addEventListener('keyup', chk); pwInput.addEventListener('blur', () => { caps.hidden = true; });
  }
})();
