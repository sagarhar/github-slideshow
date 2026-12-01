/* AI CA Office service worker — app shell cache + network-first API. */
const VERSION = 'ca-office-v1';
const SHELL_CACHE = `${VERSION}-shell`;
const API_CACHE = `${VERSION}-api`;
const SHELL = [
  '/', '/index.html', '/offline.html', '/styles.css', '/manifest.webmanifest',
  '/app.js', '/api.js', '/ui.js', '/pwa.js',
  '/views/dashboard.js', '/views/entries.js', '/views/chat.js', '/views/upload.js',
  '/views/clients.js', '/views/compliance.js', '/views/reports.js', '/views/log.js', '/views/settings.js',
  '/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-512.png', '/icons/apple-touch-icon.png',
  '/icons/favicon-32.png', '/favicon.ico',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE)
      .then((c) => Promise.all(SHELL.map((u) => c.add(new Request(u, { cache: 'reload' })).catch(() => null))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => !k.startsWith(VERSION)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('message', (event) => {
  if (event.data === 'skipWaiting') self.skipWaiting();
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Never touch webhooks or non-GET (POST/PUT/DELETE to /api are never cached).
  if (req.method !== 'GET') return;
  if (url.pathname.startsWith('/webhook')) return;

  if (url.pathname.startsWith('/api/')) {
    // File downloads and exports: straight to network.
    if (url.pathname.startsWith('/api/files') || url.pathname.startsWith('/api/log/export')) return;
    event.respondWith(networkFirstApi(req));
    return;
  }

  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok) caches.open(SHELL_CACHE).then((c) => c.put('/index.html', res.clone()));
          return res;
        })
        .catch(async () => (await caches.match('/index.html')) || (await caches.match('/offline.html')))
    );
    return;
  }

  // Static assets: stale-while-revalidate.
  event.respondWith(
    caches.open(SHELL_CACHE).then(async (cache) => {
      const cached = await cache.match(req, { ignoreSearch: true });
      const fresh = fetch(req)
        .then((res) => { if (res.ok) cache.put(req, res.clone()); return res; })
        .catch(() => cached || Response.error());
      return cached || fresh;
    })
  );
});

async function networkFirstApi(req) {
  const cache = await caches.open(API_CACHE);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put(req, res.clone());
    return res;
  } catch (e) {
    const cached = await cache.match(req);
    if (cached) {
      const headers = new Headers(cached.headers);
      headers.set('X-From-Cache', '1');
      return new Response(await cached.blob(), { status: 200, headers });
    }
    return new Response(JSON.stringify({ ok: false, detail: 'offline', text: 'Server se connect nahi ho pa raha (offline).' }), {
      status: 503, headers: { 'Content-Type': 'application/json', 'X-Offline': '1' },
    });
  }
}
