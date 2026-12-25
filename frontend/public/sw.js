/* KIKokon Service Worker (TW-417): zeigt Web-Push-Meldungen bei Halts an.
 *
 * Nutzlast = JSON der Benachrichtigungen (v=1): titel, text, link, art, lauf.id …
 * - tag = lauf.id: eine neue Meldung zum selben Lauf ersetzt die alte.
 * - art "halt_ende": stille Ersetzung (kein Ton/keine Vibration).
 * - Klick öffnet den Link (immer auf dieser Herkunft), ein offenes Fenster wird wiederverwendet.
 * Kein Caching, keine Offline-Funktion: der Service Worker ist nur für Push da.
 */
'use strict';

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

// Nur Ziele dieser App öffnen: fremde Herkunft (z. B. abweichende Basis-URL) -> gleicher Pfad hier
function safeLink(link) {
  try {
    const url = new URL(link || '/', self.location.origin);
    return new URL(url.pathname + url.search + url.hash, self.location.origin).href;
  } catch {
    return new URL('/', self.location.origin).href;
  }
}

function buildNotification(data) {
  const lauf = data && data.lauf && data.lauf.id ? String(data.lauf.id) : '';
  const silent = data && data.art === 'halt_ende';
  const title = (data && data.titel) || 'KIKokon';
  const body = [data && data.text, data && data.instanz].filter(Boolean).join('\n');
  return {
    title,
    options: {
      body,
      tag: lauf || (data && data.id) || 'kikokon',
      renotify: !silent && Boolean(lauf),
      silent,
      icon: '/brand/pwa-192.png',
      badge: '/brand/favicon-64x64.png',
      data: { link: safeLink(data && data.link) },
    },
  };
}

self.addEventListener('push', (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { titel: 'KIKokon', text: event.data ? event.data.text() : '' };
  }
  const { title, options } = buildNotification(data);
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const link = safeLink(event.notification.data && event.notification.data.link);
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windows) => {
      for (const client of windows) {
        if (client.url.startsWith(self.location.origin) && 'focus' in client) {
          return client.focus().then((c) => (c && 'navigate' in c ? c.navigate(link) : c));
        }
      }
      return self.clients.openWindow(link);
    }),
  );
});
