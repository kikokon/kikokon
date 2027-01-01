import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { AppProviders } from '../AppProviders';

const guest = { authenticated: false, setup_required: false, brand_product_name: 'Testportal' };
const session = { ...guest, authenticated: true, username: 'dev-test', role: 'DEVELOPER', via: 'session' };
const json = (body: unknown, status = 200) => Response.json(body, { status });

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

it('lädt vor der Anmeldung nur den Status und öffnet die Anwendung erst nach dem Login', async () => {
  const fetchMock = vi.fn().mockResolvedValueOnce(json(guest)).mockResolvedValueOnce(json(session))
    .mockResolvedValue(json([]));
  vi.stubGlobal('fetch', fetchMock);
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByRole('img', { name: 'Testportal' })).toBeVisible();
  expect(screen.queryByText('Projekte')).toBeNull();
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/v1/auth/status']);
  fireEvent.change(screen.getByLabelText('Benutzername'), { target: { value: 'dev-test' } });
  fireEvent.change(screen.getByLabelText('Passwort'), { target: { value: crypto.randomUUID() } });
  fireEvent.click(screen.getByRole('button', { name: 'Anmelden' }));
  expect(await screen.findByText('Projekte')).toBeVisible();
});

it('entfernt die Fachseite nach einem 401 beim Lesen und zeigt wieder die Anmeldung', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/auth/status')) return json(session);
    if (url.endsWith('/tasks/task-test')) return json({}, 401);
    return json([]);
  }));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Projekte')).toBeVisible();
  await act(async () => {
    await expect(api.getTask('task-test')).rejects.toMatchObject({ status: 401 });
  });
  expect(screen.queryByText('Projekte')).toBeNull();
  expect(await screen.findByLabelText('Benutzername')).toBeVisible();
});

it('bietet im Profil organisation keine Passwort-Anmeldung an', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...guest, strict_auth: true })));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText(/Anmeldedienst deiner Organisation/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Erneut prüfen' })).toBeVisible();
  expect(screen.queryByLabelText('Passwort')).toBeNull();
  expect(screen.queryByText('Projekte')).toBeNull();
});

it('prüft beim Zurückkehren in den Tab die Sitzung und blendet abgelaufene Inhalte aus', async () => {
  let status = session;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/auth/status') ? json(status) : json([])));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Projekte')).toBeVisible();
  status = { ...session, authenticated: false };
  fireEvent(document, new Event('visibilitychange'));
  expect(await screen.findByLabelText('Benutzername')).toBeVisible();
  expect(screen.queryByText('Projekte')).toBeNull();
});

it('zeigt zur Ersteinrichtung ausschließlich den Einrichtungsdialog', async () => {
  const fetchMock = vi.fn(async () => json({ ...guest, setup_required: true }));
  vi.stubGlobal('fetch', fetchMock);
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByLabelText('Admin-Benutzername')).toBeVisible();
  expect(screen.queryByText('Projekte')).toBeNull();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it('beendet beim Abmelden die Sitzung und entfernt die Fachseite', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/auth/status')) return json(session);
    if (url.endsWith('/auth/logout')) return json(guest);
    return json([]);
  }));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Projekte')).toBeVisible();
  await act(async () => { await api.logout(); });
  expect(screen.queryByText('Projekte')).toBeNull();
  expect(await screen.findByLabelText('Benutzername')).toBeVisible();
});

it('nennt bei abgewiesener Proxy-Anmeldung den Grund statt der Passwort-Anmeldung und prüft erneut', async () => {
  let status: object = { ...guest, access_denied: 'Dein Konto ist gesperrt.' };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/auth/status') ? json(status) : json([])));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Dein Konto ist gesperrt.')).toBeVisible();
  expect(screen.queryByLabelText('Passwort')).toBeNull();
  expect(screen.queryByText('Projekte')).toBeNull();
  status = { ...session, via: 'proxy' };
  fireEvent.click(screen.getByRole('button', { name: 'Erneut prüfen' }));
  expect(await screen.findByText('Projekte')).toBeVisible();
});

it('blendet die Fachseite aus, wenn der Zugang während der Arbeit entzogen wird', async () => {
  let denial: object = { detail: 'Nur ADMIN erlaubt.', app: 'kikokon' };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/auth/status')) return json({ ...session, via: 'proxy' });
    if (url.endsWith('/tasks/task-test')) return json(denial, 403);
    return json([]);
  }));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Projekte')).toBeVisible();
  const read = () => act(async () => {
    await expect(api.getTask('task-test')).rejects.toMatchObject({ status: 403 });
  });
  await read();
  expect(screen.getByText('Projekte')).toBeVisible();
  denial = { code: 'proxy_access_denied', detail: 'Kein Zugang freigegeben.', app: 'kikokon' };
  await read();
  expect(screen.queryByText('Projekte')).toBeNull();
  expect(await screen.findByText('Kein Zugang freigegeben.')).toBeVisible();
});

it('behält die Fachseite, wenn der Zugang vorübergehend nicht prüfbar ist', async () => {
  const unavailable = { code: 'proxy_access_denied', detail: 'Gerade nicht prüfbar.' };
  let down = false;
  const fetchMock = vi.fn(async (url: string) => {
    if (down) return json(unavailable, 503);
    return url.endsWith('/auth/status') ? json({ ...session, via: 'proxy' }) : json([]);
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<AppProviders><input aria-label="Entwurf" /></AppProviders>);
  const draft = await screen.findByLabelText('Entwurf');
  fireEvent.change(draft, { target: { value: 'ungespeichert' } });
  down = true;
  fetchMock.mockClear();
  await act(async () => {
    fireEvent(document, new Event('visibilitychange'));
    await expect(api.getTask('task-test')).rejects.toMatchObject({ status: 503 });
  });
  expect(fetchMock.mock.calls.map(([url]) => url)).toContain('/api/v1/auth/status');
  expect(screen.getByLabelText('Entwurf')).toBe(draft);
  expect(draft).toHaveValue('ungespeichert');
});

it('nennt beim ersten Aufruf den Grund, wenn der Zugang nicht prüfbar ist', async () => {
  let down = true;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (!url.endsWith('/auth/status')) return json([]);
    return down ? json({ code: 'proxy_access_denied', detail: 'Gerade nicht prüfbar.' }, 503) : json({ ...session, via: 'proxy' });
  }));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Gerade nicht prüfbar.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Erneut prüfen' }));
  await act(async () => { await Promise.resolve(); });
  expect(screen.getByText('Gerade nicht prüfbar.')).toBeVisible();
  down = false;
  fireEvent.click(screen.getByRole('button', { name: 'Erneut prüfen' }));
  expect(await screen.findByText('Projekte')).toBeVisible();
});

it('zeigt den Grund auch dann, wenn die Ersteinrichtung noch offen ist', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...guest, setup_required: true, access_denied: 'Kein Zugang freigegeben.' })));
  render(<AppProviders>Projekte</AppProviders>);
  expect(await screen.findByText('Kein Zugang freigegeben.')).toBeVisible();
  expect(screen.queryByLabelText('Admin-Benutzername')).toBeNull();
});
