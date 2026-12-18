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

  if (!reduce) d.querySelectorAll('.stat strong').forEach(function (el) {   // numbers count up
    var t = el.textContent.trim(), n = +t, s = null;
    if (!/^\d{1,7}$/.test(t) || el.children.length || n < 2) return;
    el.textContent = '0';
    function f(ts) { if (s === null) s = ts; var p = Math.min((ts - s) / 900, 1); el.textContent = p < 1 ? Math.round(n * (1 - Math.pow(1 - p, 3))) : t; if (p < 1) requestAnimationFrame(f); }
    setTimeout(function () { requestAnimationFrame(f); }, 250);
  });
})();
