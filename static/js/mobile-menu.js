// Phone menu: icon rail (default) + expand arrow for the full menu. The choice is remembered (hf-m). Laptop is not affected.
(function () {
  var d = document, sb = d.querySelector('.sidebar'); if (!sb) return;
  var m860 = matchMedia('(max-width: 860px)'), KEY = 'hf-m', busy = false, chip = null;
  var wide = false; try { wide = localStorage.getItem(KEY) === 'wide'; } catch (_) {}
  sb.classList.toggle('wide', wide);

  var ex = d.createElement('button'); ex.type = 'button'; ex.className = 'm-exp';
  ex.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
  sb.insertBefore(ex, sb.firstChild);
  function label() { var w = sb.classList.contains('wide'); ex.setAttribute('aria-label', w ? 'Show icons only' : 'Show full menu'); ex.setAttribute('aria-expanded', String(w)); }
  function replay() { sb.classList.remove('m-go'); void sb.offsetWidth; if (sb.classList.contains('open')) sb.classList.add('m-go'); }
  label();
  ex.addEventListener('click', function () {
    var w = !sb.classList.contains('wide'); sb.classList.toggle('wide', w);
    try { localStorage.setItem(KEY, w ? 'wide' : 'rail'); } catch (_) {}
    label(); replay();
  });

  [].slice.call(sb.querySelectorAll('nav a')).forEach(function (a) { var t = a.textContent.trim(); if (t) { a.setAttribute('aria-label', t); a.title = t; } });

  var was = false;
  new MutationObserver(function () {
    var o = sb.classList.contains('open'); if (o === was) return; was = o;
    sb.classList.toggle('m-go', o);
    if (!o) { busy = false; if (chip) { chip.remove(); chip = null; } [].forEach.call(sb.querySelectorAll('.m-tap'), function (a) { a.classList.remove('m-tap'); }); }
  }).observe(sb, { attributes: true, attributeFilter: ['class'] });

  // Icon rail: show the name of the pressed icon, then open the page.
  sb.addEventListener('click', function (e) {
    var a = e.target.closest('nav a'); if (!a || !m860.matches || sb.classList.contains('wide')) return;
    if (a.dataset.go) { delete a.dataset.go; return; }
    var href = a.getAttribute('href'); if (!href || href === '#' || a.hasAttribute('data-export')) return;
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault(); if (busy) return; busy = true;
    var r = a.getBoundingClientRect();
    a.classList.add('m-tap');
    chip = d.createElement('div'); chip.className = 'm-chip'; chip.textContent = a.getAttribute('aria-label') || a.textContent.trim();
    chip.style.left = (r.right + 8) + 'px'; chip.style.top = (r.top + r.height / 2) + 'px';
    d.body.appendChild(chip); void chip.offsetWidth; chip.classList.add('on');
    try { if (navigator.vibrate) navigator.vibrate(8); } catch (_) {}
    setTimeout(function () { if (chip) chip.classList.remove('on'); a.classList.remove('m-tap'); }, 560);
    setTimeout(function () { a.dataset.go = '1'; a.click(); }, 620);
  });

  // Subject in the assignment card and dropdown: show the name if it fits, otherwise only the code (never both).
  function fit() {
    var sub = sb.querySelector('.assign .sub'), sel = sb.querySelector('.assign select'), phone = m860.matches;
    if (sub) { sub.classList.remove('use-code'); if (phone && sub.clientWidth && sub.scrollWidth > sub.clientWidth && sub.querySelector('.sc').textContent.trim()) sub.classList.add('use-code'); }
    if (sel) {
      var opts = [].slice.call(sel.options), key = 'full';
      if (phone && sel.clientWidth) {
        var cs = getComputedStyle(sel), c = d.createElement('canvas').getContext('2d'); c.font = cs.font;
        var room = sel.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 28;
        key = opts.every(function (o) { return c.measureText(o.dataset.name || o.text).width <= room; }) ? 'name' : 'code';
      } else if (phone) return;
      opts.forEach(function (o) { if (o.dataset[key]) o.text = phone ? o.dataset[key].replace(/ · /g, ' • ') : o.dataset[key]; });
    }
  }
  fit(); if (d.fonts && d.fonts.ready) d.fonts.ready.then(fit);
  addEventListener('resize', fit); addEventListener('orientationchange', function () { setTimeout(fit, 250); });
  new MutationObserver(function () { setTimeout(fit, 360); }).observe(sb, { attributes: true, attributeFilter: ['class'] });

  addEventListener('keydown', function (e) { if (e.key === 'Escape') sb.classList.remove('open'); });
  addEventListener('pageshow', function (e) { if (e.persisted) { sb.classList.remove('open'); busy = false; if (chip) { chip.remove(); chip = null; } } });
})();
