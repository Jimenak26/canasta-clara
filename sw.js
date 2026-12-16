// Permite abrir la app sin internet con la última copia guardada.
// Siempre intenta primero internet, así los cambios y precios nuevos se ven al instante.
const CACHE = 'ahorrito-v1';
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  const clave = url.origin + url.pathname;
  e.respondWith(
    fetch(e.request).then(r => {
      if (r.ok) { const c = r.clone(); caches.open(CACHE).then(x => x.put(clave, c)); }
      return r;
    }).catch(() => caches.match(clave))
  );
});
