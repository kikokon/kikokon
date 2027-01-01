/* KIKokon Service Worker (TW-417): zeigt Web-Push-Meldungen bei Halts an.
 *
 * Nutzlast = JSON der Benachrichtigungen (v=1): titel, text, link, art, lauf.id …
 * - tag = lauf.id: eine neue Meldung zum selben Lauf ersetzt die alte.
 * - art "halt_ende": stille Ersetzung (kein Ton/keine Vibration).
 * - Klick öffnet den Link (immer auf dieser Herkunft), ein offenes Fenster von KIKokon wird wiederverwendet.
 * Kein Caching, keine Offline-Funktion: der Service Worker ist nur für Push da. Im Cache steht nur, welche Fenster KIKokon gehören.
 */
'use strict';

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

// Adresse dieser Installation samt Unterpfad (TW-846), z. B. https://portal.example.org/org.example.kikokon-t
const HOME = new URL('.', self.location.href).href.replace(/\/$/, '');
const BASE = new URL(HOME).pathname.replace(/\/$/, '');

// Nur Ziele dieser App öffnen: fremde Herkunft (z. B. abweichende Basis-URL) -> gleicher Pfad hier.
// Die Basis-URL in den Einstellungen kann den Unterpfad schon enthalten.
function safeLink(link) {
  try {
    const url = new URL(link || '/', self.location.origin);
    const inside = url.pathname === BASE || url.pathname.startsWith(`${BASE}/`);
    const path = inside ? url.pathname.slice(BASE.length) || '/' : url.pathname;
    return HOME + path + url.search + url.hash;
  } catch {
    return `${HOME}/`;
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
      icon: `${BASE}/brand/pwa-192.png`,
      badge: `${BASE}/brand/favicon-64x64.png`,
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

// Der Service Worker sieht und steuert auch die Fenster anderer Anwendungen unterhalb seines Pfads, an der Wurzel also alle, unter /a
// auch die einer zweiten Installation unter /a/b (TW-863). Die Adresse genügt deshalb nicht als Erkennung. Stattdessen meldet
// sich jede Seite von KIKokon beim Laden (announceWindow in src/utils/webPush.ts). Der Browser vergibt die Kennung je geladener Seite:
// Wechselt der Tab zu einer anderen Anwendung, passt sie nicht mehr. Im Cache, weil der Browser den Service Worker jederzeit beendet.
// Je Installation ein eigener Speicher, sonst löschte das Aufräumen die Fenster der anderen.
const OWN_WINDOWS = `kikokon-windows${BASE}`;
const windowKey = (id) => `${HOME}/?kikokon-window=${encodeURIComponent(id)}`;

async function rememberWindow(id) {
  const cache = await self.caches.open(OWN_WINDOWS);
  await cache.put(windowKey(id), new Response(''));
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const open = new Set([id, ...windows.map((client) => client.id)].map(windowKey));
  const closed = (await cache.keys()).filter((request) => !open.has(request.url));
  await Promise.all(closed.map((request) => cache.delete(request)));
}

/** Im Zweifel nein, dann öffnet sich ein neues Fenster. */
async function isOwnWindow(client) {
  if (!client.url.startsWith(`${HOME}/`)) return false;
  try {
    const cache = await self.caches.open(OWN_WINDOWS);
    return Boolean(await cache.match(windowKey(client.id)));
  } catch {
    return false;
  }
}

self.addEventListener('message', (event) => {
  const id = event.source && event.source.id;
  if (!id || !event.data || event.data.type !== 'kikokon-window') return;
  event.waitUntil(rememberWindow(id));
});

async function openLink(link) {
  const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  for (const client of windows) {
    if ('focus' in client && (await isOwnWindow(client))) {
      const focused = await client.focus();
      return focused && 'navigate' in focused ? focused.navigate(link) : focused;
    }
  }
  return self.clients.openWindow(link);
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const link = safeLink(event.notification.data && event.notification.data.link);
  event.waitUntil(openLink(link));
});
