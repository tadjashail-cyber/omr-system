// Motion layer: top progress bar, fade fallback for browsers without view transitions, stat count-up.
(function () {
  var d = document, h = d.documentElement, bar = null;
  var reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  var native = 'onpageswap' in window;                       // browser animates page changes by itself
  function start() { if (reduce) return; if (!bar) { bar = d.createElement('div'); bar.className = 'hf-bar'; h.appendChild(bar); void bar.offsetWidth; } bar.classList.add('go'); }
  function stop() { if (bar) { bar.remove(); bar = null; } h.classList.remove('hf-leaving'); }
  addEventListener('pageshow', stop);

  d.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest('a[href]'); if (!a || typeof a.href !== 'string') return;
    if ((a.target && a.target !== '_self') || a.hasAttribute('download') || a.hasAttribute('data-export') || a.hasAttribute('data-mail') || a.hasAttribute('data-copy')) return;
    var u; try { u = new URL(a.href, location.href); } catch (_) { return; }
    if (u.origin !== location.origin || !/^https?:$/.test(u.protocol)) return;
    if (u.pathname === location.pathname && u.search === location.search) return;
    if (/export|download|\.(pdf|xlsx|csv|zip)$/i.test(u.pathname)) return;
    start(); setTimeout(stop, 12000);
    if (!native && !reduce) { e.preventDefault(); h.classList.add('hf-leaving'); setTimeout(function () { location.assign(u.href); }, 170); setTimeout(function () { h.classList.remove('hf-leaving'); }, 2500); }
  });

  d.addEventListener('submit', function (e) {
    if (e.defaultPrevented) return; var f = e.target;
    if ((f.target && f.target !== '_self') || /export|download/i.test(f.getAttribute('action') || '')) return;
    start(); setTimeout(stop, 12000);
  });

  // numbers count up (whole numbers, decimals, %, commas, $ ...) and the donut total too
  if (!reduce) d.querySelectorAll('.stat strong, .rs-donut text').forEach(function (el) {
    if (el.children.length) return;
    var t = el.textContent.trim(), m = t.match(/^([^\d\-]*)(-?\d[\d,]*(?:\.\d+)?)([^\d]*)$/); if (!m) return;
    var raw = m[2], digits = raw.replace(/\D/g, '');
    var n = parseFloat(raw.replace(/,/g, '')), dec = (raw.split('.')[1] || '').length, commas = raw.indexOf(',') > -1;
    if (!isFinite(n) || Math.abs(n) < 2 || digits.length > 9) return;
    function fmt(v) { var s = v.toFixed(dec); if (commas) { var p = s.split('.'); p[0] = p[0].replace(/\B(?=(\d{3})+(?!\d))/g, ','); s = p.join('.'); } return m[1] + s + m[3]; }
    var s0 = null; el.textContent = fmt(0);
    function f(ts) { if (s0 === null) s0 = ts; var p = Math.min((ts - s0) / 900, 1); el.textContent = p < 1 ? fmt(n * (1 - Math.pow(1 - p, 3))) : t; if (p < 1) requestAnimationFrame(f); }
    setTimeout(function () { requestAnimationFrame(f); }, 250);
  });

  // ---- menu (laptop): collapse button, sliding highlight, tooltips when collapsed ----
  (function () {
    var sb = d.querySelector('.sidebar'), nav = sb && sb.querySelector('nav'); if (!nav) return;
    var mq = matchMedia('(min-width: 861px)'), links = [].slice.call(nav.querySelectorAll('a'));

    var btn = d.createElement('button'); btn.type = 'button'; btn.className = 'sb-toggle';
    btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg>';
    function label() { var min = h.classList.contains('sb-min'); btn.setAttribute('aria-expanded', String(!min)); btn.setAttribute('aria-label', min ? 'Expand menu' : 'Collapse menu'); btn.title = min ? 'Expand menu' : 'Collapse menu'; }
    d.body.appendChild(btn); label();

    var g = d.createElement('span'); g.className = 'nav-glider'; g.setAttribute('aria-hidden', 'true'); nav.insertBefore(g, nav.firstChild);
    function pos(a) { g.style.height = a.offsetHeight + 'px'; g.style.transform = 'translateY(' + a.offsetTop + 'px)'; }
    function place(slideFrom) {
      var on = nav.querySelector('a.on'); if (!on || !mq.matches) { nav.classList.remove('has-glider'); return; }
      nav.classList.add('has-glider'); g.style.transition = 'none';
      if (slideFrom && slideFrom !== on && !reduce) { pos(slideFrom); void g.offsetWidth; g.style.transition = ''; pos(on); }
      else { pos(on); void g.offsetWidth; g.style.transition = ''; }
    }
    var from = null;
    try { var i = sessionStorage.getItem('hf-nav'); sessionStorage.removeItem('hf-nav'); if (i !== null) from = links[+i] || null; } catch (_) {}
    place(from);
    if (d.fonts && d.fonts.ready) d.fonts.ready.then(function () { place(null); });
    var rz; addEventListener('resize', function () { clearTimeout(rz); rz = setTimeout(function () { place(null); }, 120); });

    btn.addEventListener('click', function () {
      var min = h.classList.toggle('sb-min'); try { localStorage.setItem('hf-sb', min ? '1' : '0'); } catch (_) {}
      label(); tip.classList.remove('show');
      nav.classList.remove('has-glider');                                   // while the menu changes size the normal highlight is shown
      setTimeout(function () { place(null); }, reduce ? 20 : 380);
    });

    nav.addEventListener('click', function (e) {                            // highlight glides to the link you pressed
      var a = e.target.closest('a'); if (!a || !nav.contains(a) || a.hasAttribute('data-export') || a.getAttribute('href') === '#') return;
      try { sessionStorage.setItem('hf-nav', String(links.indexOf(a))); } catch (_) {}
      if (nav.classList.contains('has-glider') && !reduce) pos(a);
    });

    var tip = d.createElement('div'); tip.className = 'sb-tip'; tip.setAttribute('role', 'tooltip'); d.body.appendChild(tip);
    function showTip(e) {
      if (!h.classList.contains('sb-min') || !mq.matches) return;
      var a = e.target.closest && e.target.closest('a'); if (!a || !nav.contains(a)) return;
      var r = a.getBoundingClientRect(); tip.textContent = a.textContent.replace(/\s+/g, ' ').trim();
      tip.style.top = (r.top + r.height / 2) + 'px'; tip.style.left = (r.right + 10) + 'px'; tip.classList.add('show');
    }
    function hideTip() { tip.classList.remove('show'); }
    nav.addEventListener('mouseover', showTip); nav.addEventListener('mouseout', hideTip);
    nav.addEventListener('focusin', showTip); nav.addEventListener('focusout', hideTip); sb.addEventListener('scroll', hideTip);
  })();
})();

// ===== PHONE set: slide-in menu with dim backdrop + swipe to close, bottom-tab pill that glides, tap pop + tiny vibration =====
(function () {
  var d = document, h = d.documentElement, reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  var m860 = matchMedia('(max-width: 860px)'), m600 = matchMedia('(max-width: 600px)');

  var sb = d.querySelector('.sidebar'), bur = d.querySelector('.burger');
  if (sb) {
    [].slice.call(sb.children).forEach(function (el, i) { el.style.setProperty('--n', Math.min(i, 5)); });          // menu rows come in one after another
    [].slice.call(sb.querySelectorAll('nav>*')).forEach(function (el, i) { el.style.setProperty('--n', Math.min(i + 3, 14)); });
    var scrim = d.createElement('div'); scrim.className = 'm-scrim'; scrim.setAttribute('aria-hidden', 'true'); d.body.appendChild(scrim);
    var sync = function () { var o = sb.classList.contains('open'); scrim.classList.toggle('on', o); if (bur) { bur.classList.toggle('is-open', o); bur.setAttribute('aria-expanded', String(o)); } };
    new MutationObserver(sync).observe(sb, { attributes: true, attributeFilter: ['class'] });
    scrim.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); sb.classList.remove('open'); });   // tap outside = close, without pressing what is underneath
    var x0 = null, y0 = 0;
    sb.addEventListener('touchstart', function (e) { var t = e.touches[0]; x0 = t.clientX; y0 = t.clientY; }, { passive: true });
    sb.addEventListener('touchend', function (e) { if (x0 === null) return; var t = e.changedTouches[0], dx = t.clientX - x0, dy = Math.abs(t.clientY - y0); x0 = null; if (dx < -60 && dy < 45) sb.classList.remove('open'); }, { passive: true });
  }

  var tb = d.querySelector('.tabbar');
  if (tb) {
    var tabs = [].slice.call(tb.children).filter(function (a) { return a.tagName === 'A'; });
    var g = d.createElement('span'); g.className = 'tab-glider'; g.setAttribute('aria-hidden', 'true'); tb.insertBefore(g, tb.firstChild);
    var pos = function (a) { g.style.width = a.offsetWidth + 'px'; g.style.height = a.offsetHeight + 'px'; g.style.transform = 'translate(' + a.offsetLeft + 'px,' + a.offsetTop + 'px)'; };
    var place = function (from) {
      var on = tb.querySelector('a.on'); if (!on || !m600.matches) { tb.classList.remove('has-glider'); return; }
      tb.classList.add('has-glider'); g.style.transition = 'none';
      if (from && from !== on && !reduce) { pos(from); void g.offsetWidth; g.style.transition = ''; pos(on); } else { pos(on); void g.offsetWidth; g.style.transition = ''; }
      var ic = on.querySelector('svg.i'); if (ic && from !== on && !reduce) { ic.classList.add('pop'); setTimeout(function () { ic.classList.remove('pop'); }, 700); }
    };
    var from = null;
    try { var i = sessionStorage.getItem('hf-tab'); sessionStorage.removeItem('hf-tab'); if (i !== null) from = tabs[+i] || null; } catch (_) {}
    place(from);
    if (d.fonts && d.fonts.ready) d.fonts.ready.then(function () { place(null); });
    addEventListener('resize', function () { place(null); }); addEventListener('orientationchange', function () { setTimeout(function () { place(null); }, 200); });
    tb.addEventListener('click', function (e) {
      var a = e.target.closest('a'); if (!a || !tb.contains(a)) return;
      try { sessionStorage.setItem('hf-tab', String(tabs.indexOf(a))); } catch (_) {}
      if (reduce) return;
      a.classList.remove('tap'); void a.offsetWidth; a.classList.add('tap');
      if (tb.classList.contains('has-glider')) pos(a);
      try { if (navigator.vibrate) navigator.vibrate(8); } catch (_) {}
    });
  }
})();
