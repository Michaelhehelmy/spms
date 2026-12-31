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
    // Track focus trigger for modals
    document.addEventListener('click', function (e) {
      var trigger = e.target && e.target.closest ? e.target.closest('[data-modal-trigger]') : null;
      if (trigger) trigger._modalTrigger = true;
    }, true);
    document.addEventListener('keydown', function (e) {
      var modal = document.querySelector('[role="dialog"]:not([hidden])');
      if (!modal || e.key !== 'Tab') return;
      var focusable = modal.querySelectorAll('a,button,input,select,textarea,[tabindex]:not([tabindex="-1"])');
      if (!focusable.length) return;
      var first = focusable[0], last = focusable[focusable.length-1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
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
    var t = e.target;
    if (t && t.id === 'assistant-messages') {
      t.setAttribute('tabindex', '-1');
      try { t.focus(); } catch (err) {}
    }
  });
  document.body.addEventListener('htmx:afterRequest', function () { markLoading(false); });
  document.body.addEventListener('htmx:responseError', function () { markLoading(false); });
  window.addEventListener('pageshow', setActiveNav);

  // Plain (non-HTMX) forms: disable submit controls on first submit to
  // prevent double-POSTs (checkout/booking double-taps) and show progress.
  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (!form || !form.getAttribute) return;
    if (form.getAttribute('hx-post') || form.getAttribute('hx-get')) return; // HTMX path handles its own state
    if (form.getAttribute('data-no-submit') === '1') return;
    if (form.classList.contains('is-submitting')) { e.preventDefault(); return; }
    form.classList.add('is-submitting');
    form.querySelectorAll('button[type=submit],input[type=submit]').forEach(function (b) { b.disabled = true; });
    markLoading(true);
  }, true);
  // Back/forward cache restore: clear the submitting state so the form is usable again.
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('form.is-submitting').forEach(function (form) {
      form.classList.remove('is-submitting');
      form.querySelectorAll('button[type=submit],input[type=submit]').forEach(function (b) { b.disabled = false; });
    });
    markLoading(false);
  });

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

  // Delegated confirm dialogs (CSP-friendly: no inline onsubmit/onclick handlers).
  document.addEventListener('submit', function (e) {
    const form = e.target;
    if (!form || !form.getAttribute) return;
    const msg = form.getAttribute('data-confirm');
    if (msg && !window.confirm(msg)) e.preventDefault();
  }, true);
  document.addEventListener('click', function (e) {
    const el = e.target && e.target.closest ? e.target.closest('[data-confirm-click]') : null;
    if (!el) return;
    if (!window.confirm(el.getAttribute('data-confirm-click'))) e.preventDefault();
  }, true);

  // Setup wizard attribution name updater (moved from inline script).
  document.addEventListener('DOMContentLoaded', function () {
    var n = document.querySelector('input[name="display_name"]');
    var t = document.getElementById('setup_attr_name');
    if (!n || !t) return;
    function u() { var v = (n.value || '').trim(); t.textContent = v || 'your property name'; }
    n.addEventListener('input', u); u();
  });

  // Delegated handlers for former inline onclick (CSP-friendly).
  document.addEventListener('click', function (e) {
    var el = e.target && e.target.closest ? e.target.closest('[data-pay-full],[data-action="reload-page"],[data-step]') : null;
    if (!el) return;
    if (el.hasAttribute('data-pay-full')) {
      var inp = document.getElementById('pay_amount');
      if (inp) { inp.value = el.getAttribute('data-pay-full'); inp.focus(); }
      return;
    }
    if (el.getAttribute('data-action') === 'reload-page') { location.reload(); return; }
    if (el.hasAttribute('data-step')) {
      var i = el.parentNode && el.parentNode.querySelector ? el.parentNode.querySelector('input') : null;
      if (i) { if (el.getAttribute('data-step') === 'down') i.stepDown(); else i.stepUp(); }
      return;
    }
  }, true);

  // Delegated handlers for remaining former inline handlers.
  document.addEventListener('change', function (e) {
    var t = e.target;
    if (t && t.getAttribute && t.getAttribute('data-auto-submit')) {
      if (t.form) t.form.submit();
    }
  }, true);
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (!f || !f.getAttribute) return;
    if (f.getAttribute('data-no-submit') === '1') { e.preventDefault(); return; }
    var tmpl = f.getAttribute('data-action-template');
    if (tmpl && f.group_id && f.group_id.value) {
      f.action = tmpl.replace('{group_id}', f.group_id.value);
    }
  }, true);
})();
