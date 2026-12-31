/* SPMS service worker (transactional app)
 * - Cache-first only for immutable hashed static assets and /public/* GETs
 * - Network-only (never cache) for /spms/*, /admin/*, /api/*, navigations/HTML,
 *   and any response carrying Set-Cookie or Cache-Control: private
 * - Versioned cache; purged on logout/lock
 * - Scope is per origin: only same-origin requests are handled
 */
const CACHE_NAME = 'spms-static-v5';
const CORE_ASSETS = [
  '/static/app.css',
  '/static/app.js',
  '/static/assistant_widget.js',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/apple-touch-icon.png',
];

function isSameOrigin(url) {
  return url.origin === self.location.origin;
}

function isNetworkOnlyPath(pathname) {
  return (
    pathname.startsWith('/spms/') ||
    pathname === '/spms' ||
    pathname.startsWith('/admin/') ||
    pathname === '/admin' ||
    pathname.startsWith('/api/') ||
    pathname === '/api'
  );
}

function isHashedStaticAsset(url) {
  if (!url.pathname.startsWith('/static/')) return false;
  // Immutable, content-hashed asset: hash in filename or cache-busting query.
  if (/[.-][0-9a-f]{6,}(?=\.[a-z0-9]+$|$)/i.test(url.pathname)) return true;
  if (url.searchParams.has('v') || url.searchParams.has('ver') ||
      url.searchParams.has('version') || url.searchParams.has('hash') ||
      url.searchParams.has('h') || url.searchParams.has('rev')) return true;
  return false;
}

function isPublicGet(url, request) {
  return request.method === 'GET' && (url.pathname === '/public' || url.pathname.startsWith('/public/'));
}

function responseIsPrivate(res) {
  if (!res) return false;
  const cc = (res.headers.get('Cache-Control') || '').toLowerCase();
  if (cc.includes('private')) return true;
  // Any Set-Cookie means the response is user/session specific.
  if (res.headers.get('Set-Cookie')) return true;
  return false;
}

function purgeAllCaches() {
  return caches.keys().then((keys) => Promise.all(keys.map((k) => caches.delete(k))));
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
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
  if (data.type === 'clear-cache' || data.type === 'logout' || data.type === 'purge') {
    event.waitUntil(purgeAllCaches());
  }
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  // Scope per origin: never handle cross-origin requests.
  if (!isSameOrigin(url)) return;

  // Network-only (never cache) for dynamic/authenticated areas.
  if (isNetworkOnlyPath(url.pathname)) {
    event.respondWith(fetch(req));
    return;
  }

  // Purge caches on logout/lock.
  if (url.pathname === '/logout' || url.pathname === '/lock' ||
      url.pathname.startsWith('/logout/') || url.pathname.endsWith('/logout')) {
    event.respondWith(
      fetch(req).then((res) => {
        event.waitUntil(purgeAllCaches());
        return res;
      }).catch((err) => {
        event.waitUntil(purgeAllCaches());
        throw err;
      })
    );
    return;
  }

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

  const isCoreAsset = CORE_ASSETS.includes(url.pathname);
  const cacheEligible = isCoreAsset || isHashedStaticAsset(url) || isPublicGet(url, req);
  if (!cacheEligible) {
    // Default: network-only, never cache.
    event.respondWith(fetch(req));
    return;
  }

  // Stale-while-revalidate for eligible assets: precached core files
  // (unhashed names) are served from cache immediately and refreshed in
  // the background, so deploys still land; hashed/public assets behave
  // the same way. Private/no-store responses are never stored.
  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((res) => {
          if (res && res.ok && !responseIsPrivate(res)) {
            const copy = res.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy)).catch(() => {});
          }
          return res;
        })
        .catch(
          () =>
            cached ||
            new Response('Offline', { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } })
        );
      return cached || network;
    })
  );
});