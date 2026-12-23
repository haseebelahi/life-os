// Life OS service worker.
// - /api: network-first, with a cached copy as offline fallback.
// - static app shell: stale-while-revalidate (serve cache immediately, refresh
//   in the background) so deploys show up on the next load.
// Bump CACHE_VERSION whenever any shell file changes (and make sure every SHELL
// entry actually exists in web/).

const CACHE_VERSION = 'lifeos-shell-v5';
const API_CACHE = 'lifeos-api-v1';

const SHELL = [
  './',
  './index.html',
  './styles.css',
  './app.js',
  './js/api.js',
  './js/auth.js',
  './js/calendar.js',
  './js/dates.js',
  './js/icons.js',
  './js/insights.js',
  './js/status.js',
  './js/today.js',
  './js/util.js',
  './manifest.webmanifest',
  './icon.svg',
  './icon-192.png',
  './icon-512.png',
  './icon-maskable-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE_VERSION)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key.startsWith('lifeos-shell-') && key !== CACHE_VERSION)
          .map((key) => caches.delete(key)),
      );
      await self.clients.claim();
    })(),
  );
});

async function networkFirst(request) {
  // Multi-user safety: never read, serve, or write cached API data for
  // authenticated requests. The app's own per-user localStorage cache
  // (namespaced by user id) covers offline opening.
  if (request.headers.get('Authorization')) {
    return fetch(request);
  }
  const cache = await caches.open(API_CACHE);
  try {
    const response = await fetch(request);
    if (response && response.ok) {
      // Store under the URL string: the app's fetch uses cache: 'no-store',
      // which Cache.put() rejects when passed the original Request object.
      cache.put(request.url, response.clone()).catch(() => {});
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request.url);
    if (cached) return cached;
    return new Response(JSON.stringify({ detail: 'offline' }), {
      status: 503,
      headers: { 'Content-Type': 'application/json' },
    });
  }
}

async function staleWhileRevalidate(event) {
  const request = event.request;
  const cache = await caches.open(CACHE_VERSION);
  const cached = await cache.match(request.url);

  const refresh = fetch(request)
    .then((response) => {
      if (response && response.ok) {
        cache.put(request.url, response.clone()).catch(() => {});
      }
      return response;
    });

  if (cached) {
    // Serve cached right away; refresh in the background (next load gets it).
    event.waitUntil(refresh.catch(() => {}));
    return cached;
  }

  try {
    return await refresh;
  } catch (err) {
    if (request.mode === 'navigate') {
      const shell = await cache.match(new URL('./index.html', self.location.href).href);
      if (shell) return shell;
    }
    throw err;
  }
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith('/api/')) {
    event.respondWith(networkFirst(request));
  } else {
    event.respondWith(staleWhileRevalidate(event));
  }
});
