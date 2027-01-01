import { appFetch } from './basePath';

export const PROXY_LOGIN_EXPIRED = 'proxy_login_expired';
export const PROXY_LOGIN_EXPIRED_TEXT = 'Deine Anmeldung ist abgelaufen. Bitte neu anmelden und den Vorgang wiederholen.';

/** active = angemeldet, signed-out = KIKokon kennt niemanden, intercepted = der Proxy antwortet statt KIKokon. */
export type ProxyLoginState = 'active' | 'signed-out' | 'intercepted' | 'unknown';

let pending: Promise<ProxyLoginState> | null = null;

async function probe(): Promise<ProxyLoginState> {
  try {
    // Einer Weiterleitung zur Anmeldeseite auf fremder Herkunft kann fetch nicht folgen, das sähe aus wie ein Netzfehler.
    // Deshalb nicht folgen: KIKokon selbst leitet diese Adresse nie weiter.
    const response = await appFetch('/api/v1/auth/status', { redirect: 'manual', cache: 'no-store' });
    if (response.type === 'opaqueredirect' || (response.status >= 300 && response.status < 400)) return 'intercepted';
    // Andere Fehler, z. B. 404 oder 429, sagen nichts über die Anmeldung und kommen auch ohne Proxy vor.
    if (!response.ok) return response.status === 401 || response.status === 403 ? 'intercepted' : 'unknown';
    const body: unknown = await response.json().catch(() => null);
    if (!body || typeof body !== 'object' || !('authenticated' in body)) return 'intercepted';
    const status = body as { authenticated: boolean; via?: string; access_denied?: string };
    return (status.authenticated && status.via === 'proxy') || status.access_denied ? 'active' : 'signed-out';
  } catch {
    return 'unknown'; // kein Netz: Das ist keine abgelaufene Anmeldung
  }
}

/** Prüft, ob die Anmeldung am Proxy noch gilt. Gleichzeitige Aufrufe teilen sich eine Abfrage. */
export function proxyLoginState(): Promise<ProxyLoginState> {
  pending ??= probe().finally(() => {
    pending = null;
  });
  return pending;
}
