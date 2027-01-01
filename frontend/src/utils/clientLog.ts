/**
 * Schreibt im Frontend angezeigte Fehler/Hinweise ins System-Log des Backends (/settings/logs/client),
 * damit sie unter „System-Logs“ nachlesbar sind und nicht nur kurz als Toast aufpoppen.
 * Bewusst mit fetch statt api-Client: ein Fehler beim Melden darf nie selbst einen Toast auslösen.
 */
import { appFetch, withoutBase } from './basePath';
import { csrfHeaders } from './csrf';

const DEDUPE_MS = 10_000;
const MAX_PER_MINUTE = 30;
const recent = new Map<string, number>();
let windowStart = 0;
let sentInWindow = 0;

export type ClientLogLevel = 'ERROR' | 'WARNING';

export function reportClientLog(level: ClientLogLevel, message: string, source = 'toast'): void {
  const text = String(message || '').trim();
  if (!text) return;
  const now = Date.now();
  const key = `${level}|${source}|${text}`;
  const last = recent.get(key);
  if (last !== undefined && now - last < DEDUPE_MS) return;
  recent.set(key, now);
  if (recent.size > 200) recent.clear();
  if (now - windowStart > 60_000) {
    windowStart = now;
    sentInWindow = 0;
  }
  if (sentInWindow >= MAX_PER_MINUTE) return;
  sentInWindow += 1;
  try {
    const page = typeof window === 'undefined' ? '' : withoutBase(`${window.location.pathname}${window.location.search}`);
    void appFetch('/api/v1/settings/logs/client', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...csrfHeaders() },
      body: JSON.stringify({ level, message: text.slice(0, 4000), page: page.slice(0, 300), source }),
      keepalive: true,
    }).catch(() => undefined);
  } catch {
    // Melden ist best effort
  }
}

/** Nur für Tests: Zustand zurücksetzen. */
export function resetClientLogState(): void {
  recent.clear();
  windowStart = 0;
  sentInWindow = 0;
}
