import { basePath } from './basePath';

/**
 * Browser-Speicher dieser Installation (TW-846). Der Browser trennt ihn nur nach Adresse, nicht nach Pfad: Unter einem Unterpfad
 * steht er deshalb vor jedem Schlüssel. An der Wurzel bleiben die Schlüssel, wie sie immer waren.
 * index.html liest `tw_theme` nach derselben Regel.
 */
export function storageKey(name: string): string {
  const base = basePath();
  return base ? `${base}:${name}` : name;
}

const scoped = (storage: () => Storage) => ({
  getItem: (name: string): string | null => storage().getItem(storageKey(name)),
  setItem: (name: string, value: string): void => storage().setItem(storageKey(name), value),
  removeItem: (name: string): void => storage().removeItem(storageKey(name)),
});

export const appLocalStorage = scoped(() => window.localStorage);
export const appSessionStorage = scoped(() => window.sessionStorage);

/** Kanal zwischen den Fenstern dieser Installation; null, wenn der Browser das nicht kann. */
export function openAppChannel(name: string): BroadcastChannel | null {
  return typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel(storageKey(name));
}
