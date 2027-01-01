import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { AppProviders } from '../AppProviders';
import { UserSwitcher } from './UserSwitcher';
import { WriteLoginGate } from './WriteLoginGate';

const leave = vi.hoisted(() => ({ leaveApp: vi.fn(), reloadApp: vi.fn(), openSignInTab: vi.fn() }));
vi.mock('../utils/leaveApp', () => leave);

const LOGOUT = 'https://anmeldung.example.org/oauth2/sign_out';
const guest = { authenticated: false, username: '', role: '', via: '', setup_required: false };
const proxy = {
  ...guest, authenticated: true, username: 'joerg', role: 'DEVELOPER', via: 'proxy',
  display_name: 'Jörg Müßig', email: 'jörg@example.org', logout_url: LOGOUT,
};
const json = (body: unknown, status = 200) => Response.json(body, { status });
const html = (status: number) => new Response('<!doctype html><p>Anmelden</p>', { status, headers: { 'Content-Type': 'text/html' } });
/** Ohne redirect: 'manual' folgt fetch der Weiterleitung auf die fremde Herkunft und scheitert wie bei einem Netzfehler. */
const redirected = (options?: RequestInit) => {
  if (options?.redirect !== 'manual') throw new TypeError('Failed to fetch');
  return { type: 'opaqueredirect', status: 0, ok: false, headers: new Headers() } as Response;
};

type Answer = (url: string, options?: RequestInit) => Response;
let answer: Answer;
const signedIn = (status: object = proxy): Answer => (url) => (url.endsWith('/auth/status') ? json(status) : json([]));
const fetchMock = vi.fn(async (url: string, options?: RequestInit) => answer(url, options));

const open = async (first: Answer) => {
  answer = first;
  render(
    <AppProviders>
      <WriteLoginGate />
      <UserSwitcher />
      <input aria-label="Entwurf" />
    </AppProviders>,
  );
  const draft = await screen.findByLabelText('Entwurf');
  // Die Benutzerliste lädt erst nach dem Zeichnen. Ohne Warten zählt sie unter Last als Anfrage des Tests.
  await waitFor(() => expect(fetchMock.mock.calls.map(([url]) => url)).toContain('/api/v1/collaboration/users'));
  fireEvent.change(draft, { target: { value: 'ungespeichert' } });
  return draft;
};
const back = () => act(async () => { fireEvent(window, new Event('focus')); });
const save = () => api.createTask({ title: 'Neu' } as Parameters<typeof api.createTask>[0]);

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal('fetch', fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

it('zeigt Name und E-Mail mit Umlauten und weder Benutzerwechsel noch Passwort-Anmeldung', async () => {
  await open((url) => {
    if (url.endsWith('/collaboration/users')) return json([{ id: 7, username: 'joerg', display_name: 'alt', role: 'ADMIN', avatar_color: '#000' }]);
    return signedIn()(url);
  });
  fireEvent.click(await screen.findByRole('button', { name: /Jörg Müßig/ }));
  expect(await screen.findByText('jörg@example.org')).toBeInTheDocument();
  expect(screen.getByText('Abmelden')).toBeInTheDocument();
  expect(screen.queryByText(/Product Owner/)).toBeNull();
  answer = (url) => (url.endsWith('/auth/status') ? json(proxy) : json({ detail: 'Anmeldung nötig' }, 401));
  await act(async () => { await expect(save()).rejects.toMatchObject({ status: 401 }); });
  expect(screen.queryByLabelText('Passwort')).toBeNull();
});

it('beendet beim Abmelden erst die Sitzung und führt dann zur Adresse des Proxys', async () => {
  await open(signedIn());
  answer = (url) => (url.endsWith('/auth/logout') ? json(proxy) : signedIn()(url));
  leave.leaveApp.mockImplementation(() => {
    expect(fetchMock.mock.calls.some(([url]) => url.endsWith('/auth/logout'))).toBe(true);
  });
  fireEvent.click(screen.getByRole('button', { name: /Jörg/ }));
  fireEvent.click(await screen.findByText('Abmelden'));
  await waitFor(() => expect(leave.leaveApp).toHaveBeenCalledExactlyOnceWith(LOGOUT));
});

it('verlässt die Anwendung nicht, wenn die Sitzung nicht beendet werden konnte', async () => {
  await open(signedIn());
  answer = (url) => (url.endsWith('/auth/logout') ? json({ detail: 'Gerade nicht möglich' }, 500) : signedIn()(url));
  fireEvent.click(screen.getByRole('button', { name: /Jörg/ }));
  fireEvent.click(await screen.findByText('Abmelden'));
  expect(await screen.findByText(/Gerade nicht möglich/)).toBeVisible();
  expect(leave.leaveApp).not.toHaveBeenCalled();
});

it('bietet ohne eingetragene Adresse kein Abmelden an', async () => {
  await open(signedIn({ ...proxy, logout_url: undefined }));
  fireEvent.click(screen.getByRole('button', { name: /Jörg/ }));
  expect(await screen.findByText('DEVELOPER')).toBeInTheDocument();
  expect(screen.queryByText('Abmelden')).toBeNull();
});

it.each<[string, Answer]>([
  ['Weiterleitung zur fremden Anmeldeseite', (_url, options) => redirected(options)],
  ['401 mit HTML', () => html(401)],
  ['403 mit HTML', () => html(403)],
  ['Anmeldeseite mit HTTP 200', () => html(200)],
  ['401 von KIKokon ohne Benutzer', (url) => (url.endsWith('/auth/status') ? json(guest) : json({}, 401))],
])('meldet die abgelaufene Anmeldung und behält Eingaben: %s', async (_name, expired) => {
  const draft = await open(signedIn());
  answer = expired;
  await act(async () => {
    await expect(save()).rejects.toMatchObject({ code: 'proxy_login_expired' });
    await expect(api.getTask('task-test')).rejects.toMatchObject({ code: 'proxy_login_expired' });
  });
  expect(screen.getByRole('alert')).toHaveTextContent('Deine Anmeldung ist abgelaufen');
  expect(screen.queryByLabelText('Passwort')).toBeNull();
  expect(screen.getByLabelText('Entwurf')).toBe(draft);
  fireEvent.click(screen.getByRole('button', { name: 'In neuem Tab anmelden' }));
  expect(leave.openSignInTab).toHaveBeenCalledOnce();
  // Nach der Anmeldung im anderen Tab
  answer = signedIn();
  await back();
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  expect(screen.getByLabelText('Entwurf')).toBe(draft);
  expect(draft).toHaveValue('ungespeichert');
});

it('meldet eine vor KIKokon blockierte Anfrage, ohne die Anmeldung für abgelaufen zu halten', async () => {
  const draft = await open(signedIn());
  answer = (url, options) => (options?.method === 'POST' ? html(403) : signedIn()(url));
  await act(async () => { await expect(save()).rejects.toMatchObject({ status: 403, code: 'request_blocked' }); });
  expect(screen.queryByText(/abgelaufen/)).toBeNull();
  expect(screen.getByLabelText('Entwurf')).toBe(draft);
  expect(draft).toHaveValue('ungespeichert');
});

it.each([[403, 'Neu anmelden'], [503, 'Anmeldestatus erneut abfragen']])(
  'nennt beim ersten Aufruf eine fremde Fehlerseite mit HTTP %i beim Namen', async (status, button) => {
    answer = () => html(status);
    render(<AppProviders>Projekte</AppProviders>);
    expect(await screen.findByRole('button', { name: button })).toBeVisible();
    expect(screen.getByText(new RegExp(`HTTP ${status}, `))).toBeVisible();
    expect(screen.queryByText(/abgelaufen/)).toBeNull();
  });

it('nennt beim ersten Aufruf den Grund, aus dem die Brücke ablehnt', async () => {
  const reason = 'Kein Zugang: unbekannte Absenderadresse.';
  answer = () => new Response(`${reason}\n`, { status: 403, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText(reason)).toBeVisible();
  expect(await screen.findByRole('button', { name: 'Neu anmelden' })).toBeVisible();
  expect(screen.queryByText(/abgelaufen/)).toBeNull();
});

it.each([200, 401])('hält eine Seite mit HTTP %i beim ersten Aufruf für die Anmeldeseite des Portals', async (status) => {
  answer = () => html(status);
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByRole('button', { name: 'Neu anmelden' })).toBeVisible();
  expect(screen.getByText('Deine Anmeldung ist abgelaufen.')).toBeVisible();
});

it('bemerkt den Ablauf auch ohne Eingabe beim Zurückkehren', async () => {
  await open(signedIn());
  answer = (_url, options) => redirected(options);
  await back();
  expect(await screen.findByRole('alert')).toHaveTextContent('abgelaufen');
});

it('hält Netzfehler und Serverfehler nicht für eine abgelaufene Anmeldung', async () => {
  await open(signedIn());
  answer = () => { throw new TypeError('Failed to fetch'); };
  await act(async () => { await expect(save()).rejects.toThrow('Failed to fetch'); });
  answer = () => html(502);
  await act(async () => { await expect(save()).rejects.toMatchObject({ status: 502 }); });
  expect(screen.queryByText(/abgelaufen/)).toBeNull();
});

it('wechselt nach neuer Anmeldung als andere Person erst nach Bestätigung', async () => {
  const draft = await open(signedIn());
  answer = signedIn({ ...proxy, username: 'eva', display_name: 'Eva Beispiel' });
  await back();
  expect(await screen.findByText(/Jetzt: Eva Beispiel/)).toBeVisible();
  expect(draft).toHaveValue('ungespeichert');
  fireEvent.click(screen.getByRole('button', { name: 'Eingaben verwerfen und weiter' }));
  expect(await screen.findByRole('button', { name: /Eva Beispiel/ })).toBeVisible();
  expect(screen.getByLabelText('Entwurf')).toHaveValue('');
});

it('führt beim ersten Aufruf mit abgelaufener Anmeldung zur neuen Anmeldung', async () => {
  answer = (_url, options) => redirected(options);
  render(<AppProviders>Projekte</AppProviders>);
  fireEvent.click(await screen.findByRole('button', { name: 'Neu anmelden' }));
  expect(leave.reloadApp).toHaveBeenCalledOnce();
});

it.each([400, 404, 429, 500])('hält HTTP %i beim Status ohne Proxy nicht für eine abgelaufene Anmeldung', async (status) => {
  answer = () => json({ detail: 'Fehler' }, status);
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByRole('button', { name: 'Anmeldestatus erneut abfragen' })).toBeVisible();
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  expect(screen.queryByText(/abgelaufen/)).toBeNull();
});

it('fragt nach einer leeren Antwort mit HTTP 204 den Status nicht ab', async () => {
  await open(signedIn());
  answer = (url) => (url.endsWith('/auth/status') ? json(proxy) : new Response(null, { status: 204 }));
  fetchMock.mockClear();
  await act(async () => { await api.getTask('task-test').catch(() => undefined); });
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/v1/tasks/task-test']);
});

it('stellt ohne Proxy-Anmeldung keine zusätzlichen Anfragen und zeigt das bisherige Menü', async () => {
  await open(signedIn({ ...guest, authenticated: true, username: 'dev-test', role: 'DEVELOPER', via: 'session' }));
  fetchMock.mockClear();
  await back();
  answer = () => { throw new TypeError('Failed to fetch'); };
  await expect(api.getTask('task-test')).rejects.toThrow('Failed to fetch');
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/v1/tasks/task-test']);
  answer = (url) => (url.endsWith('/auth/logout') ? json(guest) : json([]));
  fireEvent.click(screen.getByRole('button', { name: /dev-test/ }));
  fireEvent.click(await screen.findByText('Abmelden'));
  expect(await screen.findByLabelText('Passwort')).toBeInTheDocument();
  expect(leave.leaveApp).not.toHaveBeenCalled();
});
