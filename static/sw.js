// Minimal service worker: it makes the app installable ("Add to Home Screen") and nothing else.
// It never caches anything, so logins, student records and scans are always live from the server.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
