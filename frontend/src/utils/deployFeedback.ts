/**
 * Rückmeldungen beim Ausrollen (TW-174).
 *
 * - ⚠ statt ❌, wenn ausgerollt wurde, aber ohne Digest-Nachweis (Übergangsweg).
 * - Beim Promote nach Prod startet Watchtower das Backend neu; die Antwort auf den Klick geht dabei
 *   oft verloren. Das ist kein Fehler: Die Seite wartet, bis das Backend wieder antwortet.
 */

export function outcomeIcon(res: { success: boolean; outcome?: string }): string {
  if (res.outcome === 'WAITING_FOR_BUILD') return '⏳';
  if (res.outcome === 'UNVERIFIED') return '⚠️';
  if (res.outcome === 'CONFIRMED' || (!res.outcome && res.success)) return '✅';
  return '❌';
}

export function looksLikeRestart(err: unknown): boolean {
  const status = (err as { status?: number })?.status;
  if (status === 502 || status === 503 || status === 504) return true;
  const text = err instanceof Error ? err.message : String(err);
  return err instanceof TypeError || /Failed to fetch|NetworkError|Load failed|Proxy-Fehler|ERR_/i.test(text);
}

export const RESTART_POLL_MS = 5000;
export const RESTART_WAIT_MS = 4 * 60 * 1000;

/** Fragt `probe` nach, bis es klappt (true) oder die Frist um ist (false). */
export async function waitUntilBack(probe: () => Promise<unknown>, pollMs = RESTART_POLL_MS, maxMs = RESTART_WAIT_MS): Promise<boolean> {
  const until = Date.now() + maxMs;
  while (Date.now() < until) {
    await new Promise((resolve) => window.setTimeout(resolve, pollMs));
    try {
      await probe();
      return true;
    } catch {
      // noch nicht wieder da
    }
  }
  return false;
}
