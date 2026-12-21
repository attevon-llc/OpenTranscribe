// Reload the page once when the SPA's own start-up code failed to download (D-069).
//
// SvelteKit starts the app from an inline `import(...)` with no `catch`. When the browser cancels
// one of those module requests (a Wi-Fi or VPN switch makes Chromium fail it with
// net::ERR_NETWORK_CHANGED) the rejection goes unhandled and the page stays blank for good: the
// browser keeps the failed fetch in the document's module map, so only a new document recovers,
// and the app's own handleError recovery ($lib/navigation/moduleLoadRecovery) is part of the code
// that failed to load. This classic script runs before that import, so it is in place when it fails.
//
// It acts only while #app holds nothing but SvelteKit's start-up <script>: once the app has
// rendered, a failed lazy import is the app's business. It shares moduleLoadRecovery's
// sessionStorage guard (one reload per page per 30 s), so the two can never reload in a loop.
// Kept external, not inline, so the CSP needs no script-src 'unsafe-inline'; app.html busts the
// cache with a ?v= digest (PUBLIC_BOOT_RECOVERY_VERSION, vite.config.ts).
(function () {
  var GUARD_KEY = 'ot:module-load-reload';
  var GUARD_WINDOW_MS = 30000;
  var FAILED_IMPORT = /dynamically imported module|Importing a module script failed/i;

  function appHasRendered() {
    var root = document.getElementById('app');
    if (!root) return true;
    for (var el = root.firstElementChild; el; el = el.nextElementSibling) {
      if (el.tagName !== 'SCRIPT') return true;
    }
    return false;
  }

  window.addEventListener('unhandledrejection', function (event) {
    var reason = event.reason;
    if (!(reason instanceof Error) || !FAILED_IMPORT.test(reason.message)) return;
    if (appHasRendered()) return;
    var href = location.href;
    var now = Date.now();
    try {
      var guard = (sessionStorage.getItem(GUARD_KEY) || '').split(' ');
      if (guard.slice(1).join(' ') === href && now - Number(guard[0]) < GUARD_WINDOW_MS) return;
      sessionStorage.setItem(GUARD_KEY, now + ' ' + href);
    } catch (e) {
      return;
    }
    location.reload();
  });
})();
