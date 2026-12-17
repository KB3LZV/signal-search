// Minimal service worker: caches the app shell so the UI loads instantly (and offline on the LAN).
const CACHE = 'signal-search-v4';
const SHELL = ['/', '/static/css/app.css', '/static/js/app.js', '/static/js/util.js', '/static/js/audio.js',
  '/static/js/spectrum.js', '/static/js/smeter.js', '/static/js/finder.js', '/static/js/panels.js',
  '/static/js/knob.js', '/static/js/datamodes.js', '/static/js/airsea.js',
  '/static/img/badge-180.png', '/static/img/badge-480.png', '/static/vendor/leaflet/leaflet.js',
  '/static/vendor/leaflet/leaflet.css'];
self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (u.pathname.startsWith('/api') || u.pathname.startsWith('/ws') || u.pathname.startsWith('/recordings') || e.request.method !== 'GET') return;
  // network first, cache fallback (so updates on the Pi show up immediately)
  e.respondWith(fetch(e.request).then(r => { const c = r.clone(); caches.open(CACHE).then(cc => cc.put(e.request, c)); return r; })
    .catch(() => caches.match(e.request)));
});
