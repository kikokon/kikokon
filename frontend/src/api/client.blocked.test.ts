import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError } from './client';
import { looksLikeRestart } from '../utils/deployFeedback';

/** TW-848: Antworten eines Servers vor KIKokon (Filter, Portal) sind an ihrer Form erkennbar. */
const NGINX = (title: string, server = 'nginx/1.29.4') =>
  `<html>\r\n<head><title>${title}</title></head>\r\n<body>\r\n<center><h1>${title}</h1></center>\r\n<hr><center>${server}</center>\r\n</body>\r\n</html>\r\n`;
const DJANGO = (title: string, details = '') =>
  `\n<!doctype html>\n<html lang="en">\n<head>\n  <title>${title}</title>\n</head>\n<body>\n  <h1>${title}</h1><p>${details}</p>\n</body>\n</html>\n`;
const GUNICORN = (title: string) =>
  `<html>\n  <head>\n    <title>${title}</title>\n  </head>\n  <body>\n    <h1><p>${title}</p></h1>\n    \n  </body>\n</html>\n`;
const FILTER = '<html><head><title>Request Rejected</title></head><body>The requested URL was rejected. Support ID: 4711</body></html>';

const answer = (body: string, status: number, type = 'text/html') =>
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status, headers: { 'Content-Type': type } })));
const failure = async (action: Promise<unknown>) => {
  const error: unknown = await action.then(() => null, (reason: unknown) => reason);
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
};
const save = () => failure(api.createTask({ title: 'Neu' }));

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-12-31T13:05:00Z'), toFake: ['Date'] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('Anfrage vor KIKokon blockiert', () => {
  it.each([
    ['HTML-Seite eines Filters', FILTER, 403, 'text/html'],
    ['HTML ohne passenden Content-Type', `<!-- Filter -->${FILTER}`, 403, 'application/octet-stream'],
    ['403 im Aussehen von nginx: KIKokon liefert so keine', NGINX('403 Forbidden'), 403, 'text/html'],
    ['Text', 'Forbidden', 403, 'text/plain'],
    ['leer', '', 403, 'text/plain'],
    ['JSON in fremder Form', '{"message":"Forbidden"}', 403, 'application/json'],
    ['JSON-Liste', '["Forbidden"]', 403, 'application/json'],
    ['JSON mit `detail`, aber ohne Kennzeichen von KIKokon (TW-863)', '{"detail":"Forbidden"}', 403, 'application/json'],
    ['gesperrte Methode', NGINX('405 Not Allowed'), 405, 'text/html'],
    ['andere Fehlerseite', FILTER, 406, 'text/html'],
    ['Sperrseite mit HTTP 200', FILTER, 200, 'text/html'],
  ])('%s', async (_name, body, status, type) => {
    answer(body, status, type);
    const error = await save();
    expect(error).toMatchObject({ status, code: 'request_blocked' });
    expect(error.message).toContain('blockiert, bevor sie KIKokon erreicht hat');
    expect(error.message).toMatch(new RegExp(`HTTP ${status}, 31\\.12\\.2026 \\d\\d:05`));
    expect(error.message).not.toMatch(/[<>{]|Rejected|4711/);
  });

  it.each([[500, FILTER], [502, FILTER], [503, '<h1>Application is not available</h1>'], [504, FILTER]])(
    'Fehlerseite eines anderen Servers mit HTTP %i, auch beim Neustart erkannt', async (status, body) => {
      answer(body, status);
      const error = await save();
      expect(error).toMatchObject({ status, code: 'request_blocked' });
      expect(error.message).toContain('Server davor');
      expect(error.message).toContain('schon gespeichert');
      expect(error.message).not.toContain('<');
      expect(looksLikeRestart(error)).toBe(status !== 500);
      expect((await failure(api.getTask('t1'))).message).not.toContain('gespeichert');
    });

  it('gilt auch für Uploads, mit vollständigem Text', async () => {
    answer(FILTER, 403);
    const error = await failure(api.uploadAttachment(new File(['x'], 'a.png'), { task_id: 't1' }));
    expect(error.message).toContain('Uhrzeit');
    expect(error.message).toContain('blockiert, bevor');
  });

  it('nennt einen zu großen Anhang beim Namen, egal wer ihn ablehnt', async () => {
    answer(FILTER, 413);
    const error: unknown = await api.uploadAttachment(new File(['x'], 'a.png'), { task_id: 't1' }).catch((reason: unknown) => reason);
    expect((error as Error).message).toContain('zu groß');
  });
});

describe('Antwort von KIKokon', () => {
  it.each([
    ['Rolle fehlt', '{"detail":"Dafür fehlt dir die Rolle.","app":"kikokon"}', 'Dafür fehlt dir die Rolle.', 'application/json'],
    ['Proxy-Anmeldung', '{"code":"proxy_access_denied","detail":"Kein Zugang.","app":"kikokon"}', 'Kein Zugang.', 'application/json'],
    ['Brücke', 'Kein Zugang: unbekannte Absenderadresse.\n', 'Kein Zugang: unbekannte Absenderadresse.', 'text/plain'],
  ])('403 behält den eigenen Text: %s', async (_name, body, text, type) => {
    answer(body, 403, type);
    const error = await save();
    expect(error.detail).toBe(text);
    expect(error.code).not.toBe('request_blocked');
  });

  it.each([
    ['Django 500', DJANGO('Server Error (500)'), 500],
    ['Django 400', DJANGO('Bad Request (400)'), 400],
    ['Django 404', DJANGO('Not Found', 'The requested resource was not found on this server.'), 404],
    ['Django mit DEBUG', '<!DOCTYPE html><title>DisallowedHost</title><p>You’re seeing this error because you have <code>DEBUG = True</code></p>', 400],
    ['Gunicorn', GUNICORN('Internal Server Error'), 500],
    ['Gunicorn, Kopfzeilen zu groß', GUNICORN('Request Header Fields Too Large'), 431],
    ['Gunicorn, Methode unbekannt', GUNICORN('Not Implemented'), 501],
  ])('Fehlerseite wie bisher: %s', async (_name, body, status) => {
    answer(body, status);
    const error = await save();
    expect(error.code).toBeUndefined();
    expect(error.detail).toBe('Interner Server- oder Proxy-Fehler. Details siehe Einstellungen → Fehler- & System-Logs.');
  });

  it.each([
    ['502 beim Neustart des Backends oder von einem Server davor', NGINX('502 Bad Gateway'), 502],
    ['502 ohne Versionsangabe', NGINX('502 Bad Gateway', 'nginx'), 502],
    ['503', NGINX('503 Service Temporarily Unavailable'), 503],
    ['504', NGINX('504 Gateway Time-out'), 504],
    ['413', NGINX('413 Request Entity Too Large'), 413],
    ['408', NGINX('408 Request Time-out'), 408],
    ['414', NGINX('414 Request-URI Too Large'), 414],
  ])('Standardseite von nginx, neutral mit Status und Uhrzeit (TW-863): %s', async (_name, body, status) => {
    answer(body, status);
    const error = await save();
    expect(error.code).toBeUndefined();
    expect(error.detail).toMatch(new RegExp(`HTTP ${status}, 31\\.12\\.2026 \\d\\d:05`));
    expect(error.detail).toContain('KIKokon selbst oder zu einem Server davor');
    expect(error.detail).not.toMatch(/Interner|blockiert|[<>]/);
    expect(error.detail.includes('schon gespeichert')).toBe(status >= 500);
    expect(looksLikeRestart(error)).toBe(status > 500);
    expect((await failure(api.getTask('t1'))).message).not.toContain('gespeichert');
  });

  it('ein gescheiterter Upload zeigt diese Meldung vollständig', async () => {
    answer(NGINX('502 Bad Gateway'), 502);
    const error: unknown = await api.uploadAttachment(new File(['x'], 'a.png'), { task_id: 't1' }).catch((reason: unknown) => reason);
    expect((error as Error).message).toMatch(/HTTP 502, 31\.12\.2026.*schon gespeichert ist\.$/);
  });

  it('andere Texte bleiben, wie sie sind', async () => {
    answer('Die Angaben zu deiner Anmeldung sind zu groß.\n', 431, 'text/plain; charset=utf-8');
    expect((await save()).detail).toBe('Die Angaben zu deiner Anmeldung sind zu groß.');
  });
});
