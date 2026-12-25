import { useSyncExternalStore } from 'react';

/**
 * Zeitzone der Instanz (TW-223) – einzige Quelle im Frontend für Tagesgrenzen (TQL),
 * Build-Stempel und Erzeugt-/Geändert-Zeitpunkte.
 *
 * Der Wert kommt aus TIME_ZONE im Backend (`/api/v1/health` → `time_zone`) und wird beim Start
 * der Oberfläche über {@link setInstanceTimeZone} gesetzt. Bis dahin gilt der Standard des
 * Backends (config/profiles.py), damit die Anzeige vor der ersten Antwort nicht springt.
 */
export const DEFAULT_INSTANCE_TIME_ZONE = 'Europe/Vienna';

let current = DEFAULT_INSTANCE_TIME_ZONE;
const listeners = new Set<() => void>();

/** Gültige IANA-Zeitzone (z. B. „Europe/Vienna“, „UTC“)? */
export function isValidTimeZone(value: unknown): value is string {
  if (typeof value !== 'string' || !value.trim()) return false;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: value.trim() });
    return true;
  } catch {
    return false;
  }
}

export function getInstanceTimeZone(): string {
  return current;
}

/**
 * Übernimmt die Zeitzone aus dem Backend. Leere oder ungültige Werte werden ignoriert,
 * damit eine fehlerhafte Konfiguration die Oberfläche nicht lahmlegt.
 * Liefert true, wenn der Wert übernommen wurde.
 */
export function setInstanceTimeZone(value: unknown): boolean {
  if (!isValidTimeZone(value)) return false;
  const next = value.trim();
  if (next !== current) {
    current = next;
    listeners.forEach((listener) => listener());
  }
  return true;
}

/** Nur für Tests: Zeitzone auf den Standard zurücksetzen. */
export function resetInstanceTimeZone(): void {
  setInstanceTimeZone(DEFAULT_INSTANCE_TIME_ZONE);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** React-Hook: rendert neu, sobald die Zeitzone der Instanz aus dem Backend geladen ist. */
export function useInstanceTimeZone(): string {
  return useSyncExternalStore(subscribe, getInstanceTimeZone, getInstanceTimeZone);
}
