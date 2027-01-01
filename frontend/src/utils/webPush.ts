/**
 * Web-Push dieses Geräts (TW-417): Service Worker registrieren, beim Push-Dienst an- und abmelden.
 *
 * Der Service Worker liegt unter /sw.js (Scope /), mit Unterpfad unter diesem (TW-846). Der öffentliche VAPID-Schlüssel kommt vom Backend
 * (/settings/notifications/webpush/config). Das Backend speichert nur Endpoint und Schlüssel des Abos.
 */

import { withBase } from './basePath';

export const SERVICE_WORKER_URL = '/sw.js';

/** Die Anmeldung dieser Installation. Der Browser liefert für einen Unterpfad auch die einer Installation an der Wurzel. */
async function ownRegistration(): Promise<ServiceWorkerRegistration | undefined> {
  const scope = withBase('/');
  const registration = await navigator.serviceWorker.getRegistration(scope);
  return registration && new URL(registration.scope).pathname === scope ? registration : undefined;
}

/**
 * Meldet dieses Fenster beim Service Worker dieser Installation (TW-863). Unter seinem Pfad können auch andere Anwendungen liegen. Nur an
 * der Meldung erkennt er, welches Fenster er beim Klick auf eine Mitteilung verwenden darf.
 */
export function announceWindow(): void {
  if (!navigator.serviceWorker) return;
  const announce = () => {
    ownRegistration().then((registration) => registration?.active?.postMessage({ type: 'kikokon-window' })).catch(() => undefined);
  };
  announce();
  // Neu eingerichtet oder ersetzt: Der bisherige Service Worker kannte die Meldung vielleicht noch nicht
  navigator.serviceWorker.addEventListener('controllerchange', announce);
  // Mit der Zurück-Taste aus dem Speicher geholt: Inzwischen kann die Kennung gelöscht sein
  window.addEventListener('pageshow', (event) => { if (event.persisted) announce(); });
}

export type WebPushSupport = 'ok' | 'unsupported' | 'ios-home-screen' | 'insecure';

export interface PushSubscriptionData {
  endpoint: string;
  keys: { p256dh: string; auth: string };
}

/** base64url (VAPID-Schlüssel) -> Bytes für applicationServerKey. */
export function urlBase64ToUint8Array(value: string): Uint8Array<ArrayBuffer> {
  const padded = (value + '='.repeat((4 - (value.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(padded);
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
  return out;
}

export function isIos(): boolean {
  const ua = navigator.userAgent || '';
  // iPadOS meldet sich als Mac, hat aber Touch
  return /iPad|iPhone|iPod/.test(ua) || (/Macintosh/.test(ua) && (navigator.maxTouchPoints ?? 0) > 1);
}

export function isStandalone(): boolean {
  const nav = navigator as Navigator & { standalone?: boolean };
  return Boolean(nav.standalone) || Boolean(window.matchMedia?.('(display-mode: standalone)').matches);
}

/** Kann dieses Gerät Web-Push? iPhone/iPad nur als Home-Bildschirm-App (iOS 16.4+). */
export function webPushSupport(): WebPushSupport {
  if (typeof window === 'undefined') return 'unsupported';
  if (window.isSecureContext === false) return 'insecure';
  const hasApis = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  if (isIos() && !isStandalone()) return 'ios-home-screen';
  return hasApis ? 'ok' : 'unsupported';
}

export async function getRegistration(): Promise<ServiceWorkerRegistration> {
  const existing = await ownRegistration();
  if (existing) return existing;
  // Nicht `serviceWorker.ready`: Das kann die Anmeldung einer anderen Installation an der Wurzel derselben Adresse sein
  const registration = await navigator.serviceWorker.register(withBase(SERVICE_WORKER_URL), { scope: withBase('/') });
  await activated(registration);
  return registration;
}

/** Erst mit aktivem Service Worker nimmt der Browser ein Abo an. */
async function activated(registration: ServiceWorkerRegistration): Promise<void> {
  const worker = registration.installing ?? registration.waiting;
  if (registration.active || !worker) return;
  await new Promise<void>((resolve, reject) => {
    const check = () => {
      if (worker.state === 'activated') resolve();
      else if (worker.state === 'redundant') reject(new Error('Der Browser konnte die Mitteilungen nicht einrichten. Bitte Seite neu laden und noch einmal versuchen.'));
    };
    worker.addEventListener('statechange', check);
    check();
  });
}

function toData(subscription: PushSubscription): PushSubscriptionData {
  const json = subscription.toJSON();
  const p256dh = json.keys?.p256dh ?? '';
  const auth = json.keys?.auth ?? '';
  if (!json.endpoint || !p256dh || !auth) throw new Error('Der Browser hat kein vollständiges Push-Abo geliefert.');
  return { endpoint: json.endpoint, keys: { p256dh, auth } };
}

/** Aktuelles Abo dieses Browsers (ohne Nachfrage, ohne Anlegen). */
export async function currentSubscription(): Promise<PushSubscriptionData | null> {
  if (webPushSupport() !== 'ok') return null;
  const registration = await ownRegistration();
  const subscription = registration ? await registration.pushManager.getSubscription() : null;
  return subscription ? toData(subscription) : null;
}

/**
 * Fragt nach der Erlaubnis und meldet den Browser beim Push-Dienst an. Ein Abo mit anderem
 * Schlüssel (z. B. nach neuem VAPID-Paar) wird vorher abgemeldet.
 */
export async function subscribeThisDevice(publicKey: string): Promise<PushSubscriptionData> {
  if (!publicKey) throw new Error('Web-Push ist in dieser Installation noch nicht eingerichtet.');
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') {
    throw new Error('Mitteilungen sind für diese Seite nicht erlaubt. Bitte in den Browser- bzw. Handy-Einstellungen erlauben.');
  }
  const registration = await getRegistration();
  const key = urlBase64ToUint8Array(publicKey);
  let subscription = await registration.pushManager.getSubscription();
  const current = subscription?.options?.applicationServerKey;
  if (subscription && current && !sameKey(new Uint8Array(current), key)) {
    await subscription.unsubscribe();
    subscription = null;
  }
  if (!subscription) {
    subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
  }
  return toData(subscription);
}

/** Meldet den Browser beim Push-Dienst ab. Rückgabe: Endpoint des bisherigen Abos (oder null). */
export async function unsubscribeThisDevice(): Promise<string | null> {
  const registration = await ownRegistration();
  const subscription = registration ? await registration.pushManager.getSubscription() : null;
  if (!subscription) return null;
  const endpoint = subscription.endpoint;
  await subscription.unsubscribe();
  return endpoint;
}

function sameKey(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  return a.every((value, i) => value === b[i]);
}

/** Vorschlag für den Gerätenamen aus dem Browser (änderbar). */
export function suggestDeviceName(): string {
  const ua = navigator.userAgent || '';
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android'
    : /Windows/.test(ua) ? 'Windows' : /Mac/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : 'Gerät';
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
    : /Safari\//.test(ua) ? 'Safari' : '';
  return browser ? `${os} (${browser})` : os;
}
