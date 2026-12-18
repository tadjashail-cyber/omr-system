// Animated sign-in: wrong password -> red, shakes, the dots fall off. Correct -> green, dots hop, check mark pops in.
(function () {
  const form = document.querySelector('.login-form'); if (!form) return;
  const btn = form.querySelector('button.btn.primary');
  const pwWrap = form.querySelector('.pw');
  const pwInput = pwWrap && pwWrap.querySelector('input'); if (!btn || !pwInput) return;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const wait = ms => new Promise(r => setTimeout(r, reduce ? Math.min(ms, 250) : ms));
  const label = btn.textContent; let busy = false;
  const CHECK = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path class="lg-tick" d="M5 12.5l4.5 4.5L19 7.5"/></svg>';

  // Draw the typed characters on top of the input so each one can move on its own.
  function makeDots(state) {
    const cs = getComputedStyle(pwInput), masked = pwInput.type === 'password';
    const layer = document.createElement('div'); layer.className = 'pw-dots ' + state; layer.setAttribute('aria-hidden', 'true');
    Object.assign(layer.style, {
      top: pwInput.offsetTop + 'px', left: pwInput.offsetLeft + 'px', width: pwInput.offsetWidth + 'px', height: pwInput.offsetHeight + 'px',
      paddingLeft: (parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth)) + 'px',
      fontFamily: cs.fontFamily, fontSize: cs.fontSize, fontWeight: cs.fontWeight, letterSpacing: cs.letterSpacing
    });
    [...pwInput.value].slice(0, 24).forEach((ch, i) => {
      const s = document.createElement('span'); s.textContent = masked ? '\u2022' : ch;
      s.style.setProperty('--i', i); s.style.setProperty('--r', (Math.random() * 120 - 60).toFixed(0) + 'deg'); s.style.setProperty('--x', (Math.random() * 40 - 20).toFixed(0) + 'px');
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
    sync(doc); btn.textContent = label;
    pwWrap.classList.add('is-bad'); form.classList.remove('shake'); void form.offsetWidth; form.classList.add('shake');
    const layer = makeDots('bad'); const n = layer.children.length;
    await wait(550);
    layer.classList.add('fall');
    await wait(800 + n * 35 + 100);
    layer.remove(); pwInput.value = ''; pwInput.classList.remove('pw-ghost'); pwInput.readOnly = false;
    pwWrap.classList.remove('is-bad'); form.classList.remove('shake');
    btn.disabled = false; btn.textContent = label; busy = false;
    (form.querySelector('#captcha-slot input') || pwInput).focus();
  }

  async function succeed(url) {
    document.getElementById('login-alerts').innerHTML = '';
    pwWrap.classList.add('is-ok'); makeDots('ok');
    if (!pwWrap.querySelector('.pw-check')) {
      const c = document.createElement('span'); c.className = 'pw-check'; c.innerHTML = CHECK; pwWrap.appendChild(c);
    }
    btn.classList.remove('is-loading'); btn.classList.add('is-ok'); btn.innerHTML = CHECK + '<span>Signed in</span>';
    await wait(1300);
    try { sessionStorage.setItem('hf-in', '1'); } catch (_) {}
    document.body.classList.add('lg-leave'); await wait(420);   // fade the login screen out before opening the dashboard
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
})();
