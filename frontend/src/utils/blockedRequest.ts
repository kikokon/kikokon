import { formatDateTime } from './dateTime';

/**
 * Antworten, die nicht von KIKokon stammen, sondern von einem Server davor, z. B. dem Filter eines Portals (TW-848).
 *
 * Erkannt wird das nur am Inhalt, denn eine eigene Kopfzeile könnte ein Portal entfernen:
 * - 403: KIKokon antwortet immer mit JSON und kennzeichnet es mit `"app": "kikokon"` (backend/config/middleware.py, TW-863), denn `detail`
 *   senden auch andere. Die Brücke (docker/portal-bridge.sh) antwortet mit „Kein Zugang: …“.
 * - HTML: KIKokon hat keine eigenen Fehlerseiten. Möglich sind nur die Standardseiten in OWN_PAGES.
 * Eine Fehlerseite in fremdem Aussehen gilt als fremd. Die Standardseite von nginx kann vom eigenen kommen, z. B. ein 502 beim Neustart
 * des Backends, oder von einem davor. Unterscheiden lässt sich das nicht, deshalb nennt `unclearServerText` beides.
 */
export const REQUEST_BLOCKED = 'request_blocked';

const NGINX_PAGE = /<center>nginx(\/[\d.]+)?<\/center>/i;

/** Fehlerseiten von nginx, Django und Gunicorn. backend/config/tests_error_pages.py prüft, dass die Titel von Django noch stimmen. */
const OWN_PAGES: [RegExp, number[]][] = [
  [NGINX_PAGE, [400, 408, 413, 414, 500, 502, 503, 504]],
  [/<title>Bad Request \(400\)<\/title>/, [400]],
  [/<title>Not Found<\/title>/, [404]],
  [/<title>Server Error \(500\)<\/title>/, [500]],
  [/<code>DEBUG = True<\/code>/, [400, 404, 500]],
  [/<h1><p>[^<]*<\/p><\/h1>/, [400, 414, 417, 431, 500, 501]],
];

export const isHtmlPage = (body: string): boolean => /^\s*</.test(body);

/** Grund, aus dem docker/portal-bridge.sh eine Anfrage ablehnt */
export const isBridgeDenial = (body: string): boolean => body.startsWith('Kein Zugang: ');

function isOwn403(body: string): boolean {
  if (isBridgeDenial(body)) return true;
  try {
    const parsed: unknown = JSON.parse(body);
    return typeof parsed === 'object' && parsed !== null && 'detail' in parsed && 'app' in parsed && parsed.app === 'kikokon';
  } catch {
    return false;
  }
}

export function isForeignAnswer(status: number, body: string): boolean {
  if (status === 403) return !isOwn403(body);
  return isHtmlPage(body) && !OWN_PAGES.some(([page, codes]) => codes.includes(status) && page.test(body));
}

export const isNginxPage = (body: string): boolean => isHtmlPage(body) && NGINX_PAGE.test(body);

const statusAndTime = (status: number) => `(HTTP ${status}, ${formatDateTime(new Date())})`;
const CHECK_BEFORE_RETRY = ' Prüfe vor dem Wiederholen, ob die Änderung schon gespeichert ist.';

/** Für die Standardseite von nginx: Welcher Server geantwortet hat, ist nicht zu erkennen. */
export function unclearServerText(status: number, write: boolean): string {
  return `Ein Webserver hat mit einer Fehlerseite geantwortet ${statusAndTime(status)}. Er gehört zu KIKokon selbst oder zu einem Server davor.`
    + (status >= 500 ? ' Beim Neustart von KIKokon ist das kurz normal.' : '')
    + (status >= 500 && write ? CHECK_BEFORE_RETRY : '');
}

export function blockedRequestText(status: number, write: boolean): string {
  const when = statusAndTime(status);
  if (status >= 500) {
    return `Statt KIKokon hat ein Server davor geantwortet ${when}. Er hat die Anfrage blockiert oder KIKokon nicht erreicht.`
      + (write ? CHECK_BEFORE_RETRY : '');
  }
  return `Die Anfrage wurde blockiert, bevor sie KIKokon erreicht hat ${when}. `
    + 'Nenne diese Uhrzeit dem Betreiber des Portals oder Filters davor.';
}
