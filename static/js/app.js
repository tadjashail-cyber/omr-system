// Show/hide password, mobile menu, confirm dialogs.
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
    const url = box.dataset.url + '?what=' + encodeURIComponent(kind) + (extra ? '&' + extra : '');
    close(); window.location.href = url;
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !box.classList.contains('hide')) close(); });
})();

// Dismiss flash messages.
document.addEventListener('click', e => { const x = e.target.closest('.alert-x'); if (x) x.closest('.alert')?.remove(); });
