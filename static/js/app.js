// Show/hide password, mobile menu, confirm dialogs.
const IS_PHONE = !!((navigator.userAgentData && navigator.userAgentData.mobile) || /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent));   // phone: PDF, laptop: Excel
document.addEventListener('click', e => {
  const t = e.target.closest('[data-pw]');
  if (t) { const i = t.parentElement.querySelector('input'); const show = i.type === 'password'; i.type = show ? 'text' : 'password'; t.textContent = show ? 'Hide' : 'Show'; }
  if (e.target.closest('.burger')) document.querySelector('.sidebar').classList.toggle('open');
  else if (!e.target.closest('.sidebar')) document.querySelector('.sidebar')?.classList.remove('open');
});
document.addEventListener('submit', e => { const m = e.target.dataset.confirm; if (m && !confirm(m)) e.preventDefault(); });
// Export Excel: choose the record first, then Confirm / Cancel. Nothing downloads until Confirm.
(function () {
  const box = document.getElementById('xmodal'); if (!box) return;
  const ok = document.getElementById('xok'), conf = document.getElementById('xconfirm'), pick = document.getElementById('xpick');
  let kind = '';
  const reset = () => { kind = ''; conf.classList.add('hide'); box.querySelectorAll('.xopt').forEach(b => b.classList.remove('on')); };
  const open = () => { reset(); document.querySelector('.sidebar')?.classList.remove('open'); box.classList.remove('hide'); document.documentElement.classList.add('xlock'); };
  const close = () => { box.classList.add('hide'); document.documentElement.classList.remove('xlock'); reset(); };
  document.addEventListener('click', e => {
    if (e.target.closest('[data-export]')) { e.preventDefault(); open(); return; }
    const o = e.target.closest('.xopt');
    if (o && box.contains(o)) { reset(); kind = o.dataset.kind; o.classList.add('on'); pick.textContent = o.textContent.trim(); conf.classList.remove('hide'); conf.scrollIntoView({ block: 'nearest' }); return; }
    if (e.target.closest('#xno, #xclose') || e.target === box) close();
  });
  ok.addEventListener('click', () => {
    if (!kind) return;
    const extra = (box.dataset.args || '').replace(/(^|&)what=[^&]*/g, '').replace(/^&/, '');
    const url = box.dataset.url + '?what=' + encodeURIComponent(kind) + '&fmt=' + (IS_PHONE ? 'pdf' : 'xlsx') + (extra ? '&' + extra : '');
    close(); window.location.href = url;
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !box.classList.contains('hide')) close(); });
})();

// Dismiss flash messages.
document.addEventListener('click', e => { const x = e.target.closest('.alert-x'); if (x) x.closest('.alert')?.remove(); });

// Select-all checkbox in a table header; confirm before a button that says data-confirm-click.
document.addEventListener('change', e => { const a = e.target.closest('[data-check-all]'); if (a) a.closest('table').querySelectorAll('tbody input[type=checkbox][name=ids]').forEach(c => c.checked = a.checked && !c.closest('tr').hidden); });
// In-page confirmation dialog (the browser's confirm() is often hidden or skipped in mobile apps / PWAs).
function askConfirm(title, message, okLabel, onOk) {
  const wrap = document.createElement('div');
  wrap.setAttribute('role', 'dialog'); wrap.setAttribute('aria-modal', 'true');
  wrap.style.cssText = 'position:fixed;inset:0;z-index:9999;background:rgba(15,23,42,.55);display:flex;align-items:center;justify-content:center;padding:16px';
  const box = document.createElement('div');
  box.style.cssText = 'background:#fff;color:#0f172a;border-radius:16px;max-width:420px;width:100%;padding:20px;box-shadow:0 20px 50px rgba(0,0,0,.3)';
  const h = document.createElement('h3'); h.textContent = title; h.style.cssText = 'margin:0 0 8px;color:#b91c1c;font-size:1.15rem';
  const m = document.createElement('p'); m.textContent = message; m.style.cssText = 'margin:0 0 16px;line-height:1.5';
  const row = document.createElement('div'); row.style.cssText = 'display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap';
  const cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'btn'; cancel.textContent = 'Cancel';
  const ok = document.createElement('button'); ok.type = 'button'; ok.className = 'btn danger'; ok.textContent = okLabel;
  const close = () => wrap.remove();
  cancel.onclick = close; wrap.onclick = ev => { if (ev.target === wrap) close(); };
  ok.onclick = () => { close(); onOk(); };
  row.append(cancel, ok); box.append(h, m, row); wrap.append(box); document.body.append(wrap); cancel.focus();
}
document.addEventListener('click', e => {
  const b = e.target.closest('[data-confirm-click]'); if (!b || b.dataset.confirmed) return;
  e.preventDefault();
  const form = b.form; let msg = b.dataset.confirmClick;
  if (form && b.value === 'delete') {
    const n = form.querySelectorAll('input[name="ids"]:checked').length;
    if (!n) { askConfirm('Nothing selected', 'Check at least one student first.', 'OK', () => {}); return; }
    msg = n + ' student(s) selected. ' + msg;
  }
  askConfirm('Are you sure?', msg, 'Yes, delete', () => {
    if (!form) return;
    b.dataset.confirmed = '1';
    if (form.requestSubmit) form.requestSubmit(b); else b.click();
    delete b.dataset.confirmed;
  });
});

// Copy button (e.g. generated password): data-copy="#selector" copies that input's value.
document.addEventListener('click', e => {
  const b = e.target.closest('[data-copy]'); if (!b) return;
  const i = document.querySelector(b.dataset.copy); if (!i) return;
  const done = () => { const o = b.textContent; b.textContent = 'Copied'; setTimeout(() => { b.textContent = o; }, 1500); };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(i.value).then(done, () => { i.select(); document.execCommand('copy'); done(); });
  else { i.select(); document.execCommand('copy'); done(); }
});

// phone cards: copy each column heading onto its cells (used by style.css on small screens only)
document.querySelectorAll('table[data-phone-cards]').forEach(t => {
  const heads = [...t.querySelectorAll('thead th')].map(th => th.textContent.trim());
  t.querySelectorAll('tbody tr').forEach(tr => [...tr.children].forEach((td, i) => { if (heads[i] && !td.hasAttribute('colspan')) td.dataset.label = heads[i]; }));
  t.classList.add('cards');
});

// Device-aware wording: say "phone" only when the page is actually opened on a phone/tablet (laptops see neutral text).
(() => {
  if (IS_PHONE) document.querySelectorAll('[data-phone-text]').forEach(el => { el.textContent = el.dataset.phoneText; });
})();

// phone: no sideways scrolling. Wide tables (5+ columns) become cards; narrow ones are squeezed to fit (style.css uses these classes on phones only).
document.querySelectorAll('table').forEach(t => {
  if (t.classList.contains('cards') || t.classList.contains('stack')) return;
  const heads = [...t.querySelectorAll('thead th')].map(th => th.textContent.trim());
  const longWord = [...t.querySelectorAll('td')].some(td => td.textContent.split(/\s+/).some(w => w.length > 18));   // e.g. a long email
  if ((heads.length >= 5 || (longWord && heads.length)) && !t.matches('.quick-grid ~ .panel table')) {
    t.querySelectorAll('tbody tr').forEach(tr => [...tr.children].forEach((td, i) => { if (heads[i] && !td.hasAttribute('colspan')) td.dataset.label = heads[i]; }));
    t.classList.add('cards');
  } else if (!t.matches('.quick-grid ~ .panel table')) {
    t.classList.add('compact');
  }
});

// Send new login details by email: data-mail="gmail" opens a Gmail compose window, data-mail="app" opens the device's mail app.
document.addEventListener('click', e => {
  const b = e.target.closest('[data-mail]'); if (!b) return;
  const pw = document.querySelector(b.dataset.pw)?.value || '';
  const subject = 'Your HFCFI OMR account login details';
  const body = 'Hello,\n\nYour ' + b.dataset.role + ' account for the HFCFI OMR Examination Checking System is ready.\n\n' +
    'Login page: ' + b.dataset.login + '\nEmail: ' + b.dataset.to + '\nPassword: ' + pw +
    '\n\nPlease sign in, then change your password in Account Settings.\n\nThank you.';
  const q = (k, v) => k + '=' + encodeURIComponent(v);
  if (b.dataset.mail === 'gmail') window.open('https://mail.google.com/mail/?view=cm&fs=1&' + [q('to', b.dataset.to), q('su', subject), q('body', body)].join('&'), '_blank', 'noopener');
  else location.href = 'mailto:' + encodeURIComponent(b.dataset.to) + '?' + [q('subject', subject), q('body', body)].join('&');
});

// "Save a copy first": the file button picks PDF on a phone / Excel on a laptop; the delete / promote button stays off until it was pressed.
document.querySelectorAll('[data-fmt-btn]').forEach(b => { b.value = IS_PHONE ? 'pdf' : 'xlsx'; });
document.addEventListener('click', e => {
  const b = e.target.closest('[data-save-first]'); if (!b) return;
  const f = document.querySelector(b.dataset.target); if (!f) return;
  const h = f.querySelector('[name=saved]'); if (h) h.value = '1';
  f.querySelectorAll('[data-needs-save]').forEach(x => { x.disabled = false; });
});
document.addEventListener('change', e => {
  if (e.target.closest('[data-reset-save]')) { const f = e.target.form; f.querySelector('[name=saved]').value = '0'; f.querySelectorAll('[data-needs-save]').forEach(x => { x.disabled = true; }); }
  const a = e.target.closest('[data-check-all-ids]'); if (a) a.closest('form').querySelectorAll('input[name=ids]').forEach(c => { c.checked = a.checked && !c.closest('[hidden]'); });
});

// Instant search for long lists: <div data-live-search="hint"></div> filters the page's table rows (and [data-search-item] cards) while typing.
(() => {
  const spot = document.querySelector('[data-live-search]'); if (!spot) return;
  const norm = v => v.toLowerCase().replace(/[·,\/]/g, ' ').replace(/\s+/g, ' ').trim();
  const squash = v => v.toLowerCase().replace(/[^a-z0-9]/g, '');
  const textOf = el => { const c = el.cloneNode(true); c.querySelectorAll('details,form,button,select,script,.btn').forEach(x => x.remove()); c.querySelectorAll('td,small,br,div,b').forEach(x => x.after(' ')); return c.textContent; };
  const main = spot.closest('main') || document.body;
  const items = [...main.querySelectorAll('table > tbody > tr, [data-search-item]')]
    .filter(el => !el.matches('.grp') && !el.querySelector(':scope > td[colspan]') && !el.parentElement.closest('[data-search-item]'))
    .map(el => { const head = el.closest('section')?.querySelectorAll(':scope > h2, :scope > p') || []; return { el, text: norm([...head].map(textOf).join(' ') + ' ' + textOf(el)) }; });
  if (!items.length) return;
  const form = spot.closest('form');
  if (form) { spot.style.flex = '1 1 100%'; form.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.type === 'search') e.preventDefault(); }); } else spot.className = 'panel';
  spot.innerHTML = '<label style="margin:0">Search<input type="search" autocomplete="off"></label><p class="muted" role="status" style="margin:6px 0 0"></p>';
  const input = spot.querySelector('input'), status = spot.querySelector('p');
  input.placeholder = spot.dataset.liveSearch;
  const matcher = q => {
    let t = norm(q); const need = [];
    let year = false;
    t = t.replace(/\b(1st|2nd|3rd|4th) ?(?:year|yr)\b/, (m, y) => { year = true; need.push(new RegExp('\\b' + y + ' year\\b')); return ' '; });
    t = t.replace(/\bset ?([a-e])\b/, (m, x) => { need.push(new RegExp('\\bset ' + x + '\\b')); return ' '; });
    if (year) t = t.replace(/^\s*([a-e])\b/, (m, x) => { need.push(new RegExp('\\bset ' + x + '\\b')); return ' '; });
    const words = t.split(' ').filter(Boolean), code = squash(t);
    return text => need.every(r => r.test(text)) && (words.every(w => text.includes(w)) || (code.startsWith('col') && squash(text).includes(code)));
  };
  input.addEventListener('input', () => {
    const match = matcher(input.value); let shown = 0;
    items.forEach(({ el, text }) => {
      const ok = match(text); el.hidden = !ok; if (ok) shown++;
      if (!ok && spot.hasAttribute('data-uncheck-hidden')) el.querySelectorAll('input[type=checkbox]').forEach(c => { c.checked = false; });
    });
    // hide activity headings and whole sections that have nothing left to show
    main.querySelectorAll('tr.grp').forEach(g => { let r = g.nextElementSibling, any = false; while (r && !r.matches('.grp')) { any = any || !r.hidden; r = r.nextElementSibling; } g.hidden = !any; });
    new Set(items.map(i => i.el.closest('section:not([data-search-item])')).filter(Boolean)).forEach(sec => { sec.hidden = !items.some(i => sec.contains(i.el) && !i.el.hidden); });
    status.textContent = input.value.trim() ? (shown ? shown + ' found' : 'Nothing found. Check the spelling or clear the search.') : '';
  });
  // Enter in this box must not submit anything
  input.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });
})();
