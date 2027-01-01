import type { OtherInstallation } from '../types';
import { leaveApp, replaceApp } from './leaveApp';
import { appSessionStorage } from './appStorage';

/**
 * Wechsel zu einer anderen Installation (TW-831). Das Ziel kommt immer vom Server, nie aus der eigenen Adresse.
 * Das Kennzeichen sagt nur, dass schon weitergeleitet wurde. Damit endet es nach einer Weiterleitung, auch wenn zwei
 * Installationen aufeinander verweisen. Verliert ein Anmelde-Proxy das Kennzeichen, bremst der Eintrag im Tab.
 */
export const FORWARDED_PARAM = 'weitergeleitet';
const FORWARDED_KEY = 'kikokon.weitergeleitet';
const FORWARDED_MS = 2 * 60_000;

/** Zieladresse mit Kennzeichen. Leer, wenn der Browser sie nicht lesen kann oder sie weder https noch http://localhost ist. */
const marked = (url: string): string => {
  try {
    const target = new URL(url);
    if (target.protocol !== 'https:' && !(target.protocol === 'http:' && target.hostname === 'localhost')) return '';
    target.searchParams.set(FORWARDED_PARAM, '1');
    return target.href;
  } catch {
    return '';
  }
};

export const usableInstallations = (installations: OtherInstallation[] = []) => installations.filter(({ url }) => marked(url));

/** „arrived“: Eine andere Installation hat hierher weitergeleitet. „sent“: Dieser Tab wurde vor Kurzem von hier weitergeleitet. */
export function forwardedState(): '' | 'arrived' | 'sent' {
  if (new URLSearchParams(window.location.search).has(FORWARDED_PARAM)) return 'arrived';
  try {
    const age = Date.now() - Number(appSessionStorage.getItem(FORWARDED_KEY) ?? 0);
    return age >= 0 && age < FORWARDED_MS ? 'sent' : '';
  } catch {
    return '';
  }
}

/** Nach erfolgreicher Anmeldung: Das Kennzeichen soll nicht in Lesezeichen oder kopierten Links landen. */
export function clearForwarded(): void {
  try {
    appSessionStorage.removeItem(FORWARDED_KEY);
  } catch {
    // Speicher gesperrt: Der Eintrag wurde dann auch nie geschrieben
  }
  const url = new URL(window.location.href);
  if (!url.searchParams.has(FORWARDED_PARAM)) return;
  url.searchParams.delete(FORWARDED_PARAM);
  window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
}

/** Selbst gewählter Wechsel. */
export function openInstallation(url: string): void {
  const target = marked(url);
  if (target) leaveApp(target);
}

/** Automatische Weiterleitung beim Einstieg, höchstens eine. */
export function forwardToInstallation(url: string): void {
  const target = marked(url);
  if (!target) return;
  try {
    appSessionStorage.setItem(FORWARDED_KEY, String(Date.now()));
  } catch {
    // Speicher gesperrt: Das Kennzeichen in der Adresse genügt
  }
  replaceApp(target);
}
