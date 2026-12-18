// "Add to Home Screen" reminder (phones only) + service worker registration.
(function () {
  if ('serviceWorker' in navigator) addEventListener('load', function () { navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {}); });

  var d = document, ua = navigator.userAgent, KEY = 'hf-a2hs', SNOOZE = 14 * 864e5;
  var standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  var ios = /iPhone|iPad|iPod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var android = /Android/i.test(ua);
  if (standalone || !(ios || android)) return;                       // already installed, or not a phone/tablet
  function snoozed() { try { var v = localStorage.getItem(KEY); return v === 'done' || (v && Date.now() - +v < SNOOZE); } catch (e) { return false; } }
  function remember(v) { try { localStorage.setItem(KEY, v); } catch (e) {} }
  if (snoozed()) return;

  var deferred = null, shown = false;
  addEventListener('beforeinstallprompt', function (e) { e.preventDefault(); deferred = e; });
  addEventListener('appinstalled', function () { remember('done'); hide(); });

  var box = null;
  function hide() { if (box) { box.remove(); box = null; } }
  var SHARE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15V3M8 7l4-4 4 4M6 11H5a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-8a1 1 0 0 0-1-1h-1"/></svg>';
  function show() {
    if (shown || window.OMR || d.querySelector('.cam.live') || !d.querySelector('.tabbar, .stu-bar')) return;   // signed-in pages only; never over the camera
    shown = true;
    var icon = d.querySelector('link[rel="apple-touch-icon"]');
    var canInstall = !!deferred;
    var how = canInstall ? 'Open it like a real app: full screen, one tap from your home screen.'
      : ios ? 'Tap ' + SHARE + ' <b>Share</b>, then choose <b>Add to Home Screen</b>.'
      : 'Tap the <b>⋮</b> menu, then choose <b>Add to Home screen</b> (or <b>Install app</b>).';
    box = d.createElement('div'); box.className = 'a2hs'; box.setAttribute('role', 'dialog'); box.setAttribute('aria-label', 'Add to Home Screen');
    box.innerHTML = (icon ? '<img src="' + icon.href + '" alt="">' : '') +
      '<div class="a2hs-body"><b>Add HFCFI OMR to your Home Screen</b><p>' + how + '</p><div class="a2hs-act">' +
      (canInstall ? '<button type="button" class="btn primary" data-a="add">Add</button>' : '') +
      '<button type="button" class="btn" data-a="later">' + (canInstall ? 'Not now' : 'Got it') + '</button></div></div>' +
      '<button type="button" class="a2hs-x" data-a="later" aria-label="Close">×</button>';
    box.addEventListener('click', function (e) {
      var b = e.target.closest('[data-a]'); if (!b) return;
      if (b.dataset.a === 'add' && deferred) { deferred.prompt(); deferred.userChoice.then(function (r) { remember(r.outcome === 'accepted' ? 'done' : String(Date.now())); }).catch(function () {}); deferred = null; }
      else remember(String(Date.now()));
      hide();
    });
    d.body.appendChild(box);
  }
  // wait a few seconds so it never gets in the way of the first tap; Android gets a little longer for Chrome's install event
  addEventListener('load', function () { setTimeout(show, ios ? 4000 : 6000); });
})();
