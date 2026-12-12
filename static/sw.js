// Minimal service worker so the app is installable. Network-first, no caching of API calls.
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => { /* pass through */ });
