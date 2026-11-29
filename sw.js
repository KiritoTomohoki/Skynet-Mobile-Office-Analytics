const SHELL = 'skynet-shell-v8';
const shell = [
  './index.html',
  './styles.css',
  './skynet-logo.svg',
  './skynet-favicon.webp',
  './app.js',
  './ui.js',
  './client.js',
  './case-demo.js',
  './settings.js',
  './seller.js',
  './recorder.js',
  './meter.js',
  './detail.js',
  './report.js',
  './report.css',
  './fonts/inter-cyrillic-wght-normal.woff2',
  './fonts/inter-latin-wght-normal.woff2',
  './fonts/roboto-condensed-cyrillic-wght-normal.woff2',
  './fonts/roboto-condensed-latin-wght-normal.woff2',
  './examples/visit-request.json',
  './examples/visit-accepted.json',
  './examples/visit-processing.json',
  './examples/visit-duplicate.json',
  './examples/analysis-ready.json',
  './examples/error-conflict.json',
  './examples/mobile-office-shift.json',
];
const staticUrls = new Set(shell.map((path) => new URL(path, self.registration.scope).href));
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(SHELL)
      .then((cache) => cache.addAll(shell))
      .then(() => self.skipWaiting()),
  );
});
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names
            .filter((name) => name.startsWith('skynet-shell-') && name !== SHELL)
            .map((name) => caches.delete(name)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});
self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET' || request.headers.has('authorization')) return;
  const url = new URL(request.url);
  const home = new URL(self.registration.scope);
  const isHome =
    request.mode === 'navigate' &&
    url.origin === home.origin &&
    [home.pathname, home.pathname + 'index.html'].includes(url.pathname);
  if (isHome || staticUrls.has(request.url)) {
    const key = isHome ? new URL('./index.html', home).href : request.url;
    event.respondWith(
      caches
        .open(SHELL)
        .then((cache) => cache.match(key))
        .then((result) => result || fetch(request)),
    );
  }
});
