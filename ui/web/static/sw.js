/* SPMS service worker (minimal, safe for transactional app)
 * - Precaches only static assets for installability/app-shell resilience
 * - Network-first for navigations/HTML (fresh data, auth/session correctness)
 * - Never caches authenticated HTML (no "/" precache, no HTML runtime cache)
 * - Bypasses non-GET requests and dynamic API responses
 */
const CACHE_NAME = 'spms-static-v2';
const CORE_ASSETS = [
  '/static/app.css',
  '/static/app.js',
  '/static/assistant_widget.js',
  '/static/manifest.webmanifest',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      // A single missing asset must not block activation: the previous worker
      // could otherwise stay active with its precached "/" HTML forever.
      .then((cache) => Promise.all(CORE_ASSETS.map((url) => cache.add(url).catch(() => {}))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

// Pages that lose the session can ask the worker to drop cached assets so a
// lock/logout never leaves stale authenticated UI behind.
self.addEventListener('message', (event) => {
  const data = event.data || {};
  if (data.type === 'clear-cache') {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k)))));
  }
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache dynamic/transactional content; prefer fresh HTML navigations.
  const isNavigation = req.mode === 'navigate' || (req.headers.get('accept') || '').includes('text/html');
  if (isNavigation) {
    event.respondWith(
      fetch(req).catch(
        () =>
          new Response('Offline: reconnect to load this page.', {
            status: 503,
            headers: { 'Content-Type': 'text/plain; charset=utf-8' },
          })
      )
    );
    return;
  }

  // Cache-first for known static assets only.
  if (url.pathname.startsWith('/static/')) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return res;
        });
      })
    );
  }
});
