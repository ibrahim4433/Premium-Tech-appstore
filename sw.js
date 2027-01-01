const CACHE_NAME = 'premium-techs-cache-v22';
const ASSETS_TO_CACHE = [
  './',
  './index.html',
  './css/style.css',
  './js/pwa-init.js',
  './js/app.js',
  './manifest.json',
  './favicon.ico',
  './assets/logo-192.png',
  './assets/logo-512.png'
];

// Install Event: Cache essential static assets
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(ASSETS_TO_CACHE);
    })
  );
  self.skipWaiting();
});

// Activate Event: Cleanup old caches if any
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.map((cache) => {
          if (cache !== CACHE_NAME) {
            return caches.delete(cache);
          }
        })
      );
    })
  );
  self.clients.claim();
});

// Fetch Event: Stale-While-Revalidate Strategy (Excluding large binary downloads)
self.addEventListener('fetch', (event) => {
  // We only want to handle GET requests
  if (event.request.method !== 'GET') return;

  const url = new URL(event.request.url);
  // Only cache same-origin static/data requests; bypass cross-origin & binary downloads (F-09)
  if (url.origin !== self.location.origin) {
    return;
  }
  if (url.searchParams.get('action') === 'download' ||
      url.pathname.endsWith('.apk')) {
    return;
  }

  event.respondWith(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.match(event.request).then((cachedResponse) => {
        // Fetch fresh data in the background (Revalidate)
        const fetchPromise = fetch(event.request).then((networkResponse) => {
          // If the fetch was successful, update the cache
          if (networkResponse && networkResponse.status === 200) {
            cache.put(event.request, networkResponse.clone());
          }
          return networkResponse;
        }).catch((err) => {
          // Ignore network errors in background fetch
          console.warn('Background fetch failed:', err);
        });

        // Return the cached response immediately if it exists (Stale),
        // otherwise wait for the network response.
        return cachedResponse || fetchPromise;
      });
    })
  );
});
