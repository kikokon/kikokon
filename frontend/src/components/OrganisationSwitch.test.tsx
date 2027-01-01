import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { AppProviders } from '../AppProviders';
import { OrganisationSwitcher } from './OrganisationSwitcher';

const leave = vi.hoisted(() => ({ leaveApp: vi.fn(), replaceApp: vi.fn(), reloadApp: vi.fn(), openSignInTab: vi.fn() }));
vi.mock('../utils/leaveApp', () => leave);

const NORD = { name: 'Amt Nord', url: 'https://nord.example.org' };
const SUED = { name: 'Amt Süd', url: 'https://sued.example.org/kikokon' };
const guest = { authenticated: false, username: '', role: '', via: '', setup_required: false };
const proxy = { ...guest, authenticated: true, username: 'zoe', role: 'DEVELOPER', via: 'proxy', organisation: 'Amt Mitte' };
const denied = { ...guest, access_denied: 'Für dein Konto ist kein Zugang freigegeben.' };
const json = (body: unknown, status = 200) => Response.json(body, { status });

let status: object;
const open = async (first: object) => {
  status = first;
  render(
    <AppProviders>
      <OrganisationSwitcher />
      <input aria-label="Entwurf" />
    </AppProviders>,
  );
  await waitFor(() => expect(screen.queryByText(/wird geprüft/)).toBeNull());
};
const openMenu = async () => {
  fireEvent.click(await screen.findByRole('button', { name: 'Organisation wechseln, aktuell: Amt Mitte' }));
  return screen.findByRole('menu');
};
const typeDraft = () => {
  const draft = screen.getByLabelText('Entwurf');
  fireEvent.focusIn(draft);
  fireEvent.change(draft, { target: { value: 'ungespeichert' } });
};

beforeEach(() => {
  vi.clearAllMocks();
  // jsdom kennt kein Layout: Ohne offsetParent hält PrimeReact das offene Menü für verborgen und setzt display: none.
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockImplementation(() => document.body);
  sessionStorage.clear();
  window.history.replaceState(null, '', '/tasks');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => (url.endsWith('/auth/status') ? json(status) : json([]))));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

it('zeigt genau die erlaubten Organisationen und kennzeichnet die aktuelle', async () => {
  await open({ ...proxy, other_installations: [NORD] });
  const items = within(await openMenu()).getAllByRole('menuitem');
  expect(items.map((item) => item.textContent)).toEqual(['Amt Mitte (aktuell)', 'Amt Nord']);
});

it('öffnet die andere Installation ohne Angaben zur Person in der Adresse', async () => {
  await open({ ...proxy, other_installations: [SUED] });
  fireEvent.click(within(await openMenu()).getByText('Amt Süd'));
  expect(leave.leaveApp).toHaveBeenCalledExactlyOnceWith('https://sued.example.org/kikokon?weitergeleitet=1');
});

it('lässt sich mit der Tastatur bedienen', async () => {
  await open({ ...proxy, other_installations: [NORD] });
  const button = await screen.findByRole('button', { name: /Organisation wechseln/ });
  expect(button.tagName).toBe('BUTTON'); // Enter und Leertaste lösen beim echten Knopf einen Klick aus
  const list = await openMenu();
  fireEvent.focus(list);
  fireEvent.keyDown(list, { code: 'ArrowDown', key: 'ArrowDown' });
  fireEvent.keyDown(list, { code: 'End', key: 'End' });
  fireEvent.keyDown(list, { code: 'Enter', key: 'Enter' });
  await waitFor(() => expect(leave.leaveApp).toHaveBeenCalledExactlyOnceWith('https://nord.example.org/?weitergeleitet=1'));
});

it('zeigt ohne weitere Berechtigung nur den Namen', async () => {
  await open(proxy);
  expect(await screen.findByText('Amt Mitte')).toBeVisible();
  expect(screen.queryByRole('button', { name: /Organisation wechseln/ })).toBeNull();
});

it('zeigt ohne Proxy-Anmeldung nichts und lässt die Adresse unverändert', async () => {
  window.history.replaceState(null, '', '/tasks?weitergeleitet=1');
  await open({ ...proxy, via: 'session', other_installations: [NORD] });
  expect(await screen.findByLabelText('Entwurf')).toBeVisible();
  expect(screen.queryByText('Amt Mitte')).toBeNull();
  expect(window.location.search).toBe('?weitergeleitet=1');
});

it('fragt bei ungespeicherten Eingaben vor dem Wechsel nach', async () => {
  await open({ ...proxy, other_installations: [NORD] });
  typeDraft();
  fireEvent.click(within(await openMenu()).getByText('Amt Nord'));
  let dialog = await screen.findByRole('dialog', { name: /Zu „Amt Nord“ wechseln/ });
  expect(leave.leaveApp).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Hier bleiben' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.getByLabelText('Entwurf')).toHaveValue('ungespeichert');
  expect(leave.leaveApp).not.toHaveBeenCalled();
  fireEvent.click(within(await openMenu()).getByText('Amt Nord'));
  dialog = await screen.findByRole('dialog', { name: /Zu „Amt Nord“ wechseln/ });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Verwerfen und wechseln' }));
  await waitFor(() => expect(leave.leaveApp).toHaveBeenCalledOnce());
});

it('führt beim Einstieg mit einer anderen Berechtigung direkt weiter, auch mit fremder Adresse in der Anfrage', async () => {
  window.history.replaceState(null, '', '/?next=https://boese.example.org&url=https://boese.example.org');
  await open({ ...denied, other_installations: [NORD] });
  expect(leave.replaceApp).toHaveBeenCalledExactlyOnceWith('https://nord.example.org/?weitergeleitet=1');
  expect(screen.getByRole('status')).toHaveTextContent('Du wirst zu „Amt Nord“ weitergeleitet');
  expect(screen.queryByLabelText('Entwurf')).toBeNull();
});

it('zeigt beim Einstieg mit mehreren anderen Berechtigungen die Auswahl', async () => {
  await open({ ...denied, other_installations: [NORD, SUED] });
  const list = await screen.findByRole('list', { name: 'Deine Organisationen' });
  expect(within(list).getAllByRole('button').map((button) => button.textContent)).toEqual(['Amt Nord', 'Amt Süd']);
  expect(leave.replaceApp).not.toHaveBeenCalled();
  fireEvent.click(within(list).getByRole('button', { name: 'Amt Süd' }));
  expect(leave.leaveApp).toHaveBeenCalledExactlyOnceWith('https://sued.example.org/kikokon?weitergeleitet=1');
});

it('zeigt ohne andere Berechtigung die Absage', async () => {
  await open(denied);
  expect(await screen.findByText(denied.access_denied)).toBeVisible();
  expect(screen.queryByRole('list')).toBeNull();
  expect(leave.replaceApp).not.toHaveBeenCalled();
});

it('endet nach einer Weiterleitung hierher mit einer Meldung', async () => {
  window.history.replaceState(null, '', '/?weitergeleitet=1');
  sessionStorage.setItem('kikokon.weitergeleitet', String(Date.now() - 1000));
  await open({ ...denied, other_installations: [NORD] });
  expect(await screen.findByText(/schon einmal weitergeleitet/)).toBeVisible();
  expect(leave.replaceApp).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Amt Nord' })).toBeVisible();
});

it('leitet nach der Rückkehr im selben Tab nicht erneut weiter, sondern bietet das Ziel an', async () => {
  sessionStorage.setItem('kikokon.weitergeleitet', String(Date.now() - 1000));
  await open({ ...denied, other_installations: [NORD] });
  expect(await screen.findByText(/vor Kurzem schon zu „Amt Nord“ weitergeleitet/)).toBeVisible();
  expect(screen.queryByText(/auch hier keinen Zugang/)).toBeNull();
  expect(leave.replaceApp).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Weiter zu „Amt Nord“' }));
  expect(leave.leaveApp).toHaveBeenCalledExactlyOnceWith('https://nord.example.org/?weitergeleitet=1');
});

it('zeigt nach der Rückkehr mit mehreren Berechtigungen wieder die Auswahl', async () => {
  sessionStorage.setItem('kikokon.weitergeleitet', String(Date.now() - 1000));
  await open({ ...denied, other_installations: [NORD, SUED] });
  expect(await screen.findByRole('heading', { name: 'Organisation auswählen' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Amt Süd' })).toBeVisible();
});

const UNUSABLE = ['https://a<b', 'https://999.999.999.999', 'javascript:alert(1)', 'http://nord.example.org', '/pfad', ''];
it.each(UNUSABLE)('öffnet nie eine unbrauchbare Adresse und bleibt bedienbar: %s', async (url) => {
  await open({ ...denied, other_installations: [{ name: 'Kaputt', url }] });
  expect(await screen.findByText(denied.access_denied)).toBeVisible();
  expect(screen.queryByText(/Kaputt/)).toBeNull();
  expect(leave.replaceApp).not.toHaveBeenCalled();
});

it('lässt unbrauchbare Adressen in der Auswahl der Kopfzeile weg', async () => {
  await open({ ...proxy, other_installations: [NORD, ...UNUSABLE.map((url) => ({ name: 'Kaputt', url }))] });
  expect(within(await openMenu()).getAllByRole('menuitem')).toHaveLength(2);
});

it('erlaubt http nur für localhost', async () => {
  await open({ ...denied, other_installations: [{ name: 'Test', url: 'http://localhost:3001' }] });
  expect(leave.replaceApp).toHaveBeenCalledExactlyOnceWith('http://localhost:3001/?weitergeleitet=1');
});

it('leitet nach Ablauf der Sperre im Tab wieder weiter', async () => {
  sessionStorage.setItem('kikokon.weitergeleitet', String(Date.now() - 10 * 60_000));
  await open({ ...denied, other_installations: [NORD] });
  expect(leave.replaceApp).toHaveBeenCalledOnce();
});

it('entfernt das Kennzeichen nach der Anmeldung aus der Adresse', async () => {
  window.history.replaceState(null, '', '/tasks?project=1&weitergeleitet=1#a');
  await open(proxy);
  await waitFor(() => expect(window.location.href).toMatch(/\/tasks\?project=1#a$/));
});

it('leitet nicht weiter, wenn der Zugang während der Arbeit entzogen wird', async () => {
  await open({ ...proxy, other_installations: [NORD] });
  await screen.findByLabelText('Entwurf');
  status = { ...denied, other_installations: [NORD] };
  vi.mocked(fetch).mockImplementationOnce(async () => json({ code: 'proxy_access_denied', detail: 'Kein Zugang.', app: 'kikokon' }, 403));
  await act(async () => { await expect(api.getTask('task-test')).rejects.toMatchObject({ status: 403 }); });
  expect(await screen.findByText('Kein Zugang.')).toBeVisible();
  expect(screen.queryByText('Amt Nord')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Erneut prüfen' }));
  expect(await screen.findByRole('button', { name: 'Amt Nord' })).toBeVisible();
  expect(leave.replaceApp).not.toHaveBeenCalled();
});
