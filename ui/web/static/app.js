(function () {
  function typewrite(el) {
    if (!el || el.dataset.typed === '1') return;
    const full = el.getAttribute('data-fulltext');
    if (full == null) return;
    el.dataset.typed = '1';
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduce || full.length === 0) {
      el.textContent = full;
      el.classList.remove('typing');
      return;
    }
    let i = 0;
    const speed = full.length > 600 ? 2 : (full.length > 200 ? 4 : 12);
    const step = full.length > 600 ? 4 : (full.length > 200 ? 2 : 1);
    el.textContent = '';
    el.classList.add('typing');
    function tick() {
      if (!el.isConnected) return;
      i = Math.min(full.length, i + step);
      el.textContent = full.slice(0, i);
      const container = document.getElementById('assistant-messages');
      if (container) container.scrollTop = container.scrollHeight;
      if (i < full.length) {
        setTimeout(tick, speed);
      } else {
        el.classList.remove('typing');
      }
    }
    tick();
  }

  function runTypewriter(root) {
    const scope = root || document;
    if (!scope.querySelectorAll) return;
    const nodes = scope.querySelectorAll(
      '.assistant-content[data-animate="1"][data-fulltext], [data-animate="1"] .assistant-content[data-fulltext], .assistant-content[data-animate-self="1"][data-fulltext]'
    );
    nodes.forEach(typewrite);
  }

  function setActiveNav() {
    const path = window.location.pathname.replace(/\/$/, '') || '/';
    document.querySelectorAll('nav a.nav-link').forEach(a => {
      const href = (a.getAttribute('href') || '').replace(/\/$/, '') || '/';
      const active = href === '/' ? path === '/' : (path === href || path.startsWith(href + '/'));
      a.classList.toggle('active', active);
      if (active) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
  }

  function setupNavDrawer() {
    const btn = document.getElementById('nav-toggle');
    const sidebar = document.getElementById('sidebar');
    const overlay = document.getElementById('sidebar-overlay');
    if (!btn || !sidebar) return;
    function closeNav() {
      document.body.classList.remove('nav-open');
      btn.setAttribute('aria-expanded', 'false');
    }
    function openNav() {
      document.body.classList.add('nav-open');
      btn.setAttribute('aria-expanded', 'true');
    }
    btn.addEventListener('click', function () {
      document.body.classList.contains('nav-open') ? closeNav() : openNav();
    });
    if (overlay) overlay.addEventListener('click', closeNav);
    sidebar.querySelectorAll('a.nav-link').forEach(a => a.addEventListener('click', closeNav));
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeNav();
    });
    window.addEventListener('resize', function () {
      if (window.innerWidth > 900) closeNav();
    });
  }

  function markLoading(on) {
    document.body.classList.toggle('htmx-loading', !!on);
    const bar = document.getElementById('top-progress');
    if (bar) bar.classList.toggle('active', !!on);
  }

  document.addEventListener('DOMContentLoaded', function () {
    setActiveNav();
    setupNavDrawer();
    runTypewriter(document);
  });

  document.body.addEventListener('htmx:beforeRequest', function () { markLoading(true); });
  document.body.addEventListener('htmx:afterSwap', function (e) {
    markLoading(false);
    runTypewriter(e.target);
  });
  document.body.addEventListener('htmx:afterRequest', function () { markLoading(false); });
  document.body.addEventListener('htmx:responseError', function () { markLoading(false); });
  window.addEventListener('pageshow', setActiveNav);

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('/static/sw.js', { scope: '/' }).catch(function () {
        // Ignore registration failures (e.g. non-HTTPS contexts where SW is unsupported)
      });
    });
    // After lock/logout there must be no stale app shell: drop cached assets.
    if (window.location.pathname === '/unlock') {
      navigator.serviceWorker.ready.then(function (reg) {
        if (reg.active) reg.active.postMessage({ type: 'clear-cache' });
      }).catch(function () {});
    }
    // Purge caches when a logout/lock form is submitted.
    document.addEventListener('submit', function (e) {
      try {
        var form = e.target;
        var action = (form && form.getAttribute && form.getAttribute('action')) || '';
        if (action.indexOf('/lock') >= 0 || action.indexOf('logout') >= 0) {
          navigator.serviceWorker.ready.then(function (reg) {
            if (reg.active) reg.active.postMessage({ type: 'logout' });
          }).catch(function () {});
        }
      } catch (err) {}
    }, true);
  }

  // Theme: system default (prefers-color-scheme) with light/dark override, persisted locally.
  (function setupThemeToggle() {
    const btn = document.getElementById('theme-toggle');
    const label = document.getElementById('theme-toggle-label');
    const rootEl = document.documentElement;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    function pref() {
      try {
        const p = localStorage.getItem('spms-theme');
        return ['light', 'dark', 'system'].indexOf(p) >= 0 ? p : 'system';
      } catch (e) { return 'system'; }
    }
    function resolve(p) { return p === 'system' ? (mq.matches ? 'dark' : 'light') : p; }
    function apply() {
      const p = pref();
      rootEl.dataset.themePref = p;
      rootEl.dataset.theme = resolve(p);
      if (label) label.textContent = p === 'system' ? 'Auto (system)' : (p === 'dark' ? 'Dark' : 'Light');
      if (btn) btn.title = 'Theme: ' + (p === 'system' ? 'Auto (system)' : p) + ' — click to cycle system / light / dark';
    }
    if (btn) btn.addEventListener('click', function () {
      const order = ['system', 'light', 'dark'];
      const next = order[(order.indexOf(pref()) + 1) % order.length];
      try { localStorage.setItem('spms-theme', next); } catch (e) {}
      apply();
    });
    if (mq.addEventListener) mq.addEventListener('change', function () { if (pref() === 'system') apply(); });
    apply();
  })();
})();
