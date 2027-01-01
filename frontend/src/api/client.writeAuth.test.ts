import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, setAuthHandler } from './client';

afterEach(() => {
  vi.unstubAllGlobals();
  setAuthHandler(null);
});

const unauthorized = () => new Response(JSON.stringify({ detail: 'Unauthorized' }), { status: 401 });
const ok = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });

describe('Schreibschutz im API-Client (7.1)', () => {
  it('meldet bei Anmeldung und Einrichtung die Wartezeit aus Retry-After', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Zu viele Versuche.' }), {
      status: 429, headers: { 'Retry-After': '12' },
    })));
    const data = { username: 'po-test', password: 'po-test' };
    await expect(api.login(data)).rejects.toThrow(/12 Sekunden/);
    await expect(api.completeInitialSetup(data)).rejects.toThrow(/12 Sekunden/);
  });

  it('fragt bei einem abgelehnten schreibenden Aufruf nach der Anmeldung und wiederholt ihn genau einmal', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(unauthorized()).mockResolvedValueOnce(ok({ id: 'task-1', title: 'Neu' }));
    vi.stubGlobal('fetch', fetchMock);
    const handler = vi.fn().mockResolvedValue(true);
    setAuthHandler(handler);

    await expect(api.updateTask('task-1', { title: 'Neu' })).resolves.toMatchObject({ title: 'Neu' });
    expect(handler).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('gibt den 401 weiter, wenn die Anmeldung abgebrochen wird oder der zweite Versuch scheitert', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => unauthorized()));
    setAuthHandler(vi.fn().mockResolvedValue(false));
    await expect(api.updateTask('task-1', { title: 'x' })).rejects.toMatchObject({ status: 401 });

    const fetchMock = vi.fn().mockImplementation(async () => unauthorized());
    vi.stubGlobal('fetch', fetchMock);
    const handler = vi.fn().mockResolvedValue(true);
    setAuthHandler(handler);
    await expect(api.updateTask('task-1', { title: 'x' })).rejects.toMatchObject({ status: 401 });
    expect(handler).toHaveBeenCalledTimes(1); // keine Schleife
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('fragt bei lesenden Aufrufen und bei der Anmeldung selbst nicht nach', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => unauthorized()));
    const handler = vi.fn().mockResolvedValue(true);
    setAuthHandler(handler);
    await expect(api.getTask('task-1')).rejects.toMatchObject({ status: 401 });
    await expect(api.login({ username: 'morgan', password: 'falsch' })).rejects.toMatchObject({ status: 401 });
    expect(handler).not.toHaveBeenCalled();
  });

  it('sendet beim Anlegen eines API-Tokens die Rolle mit (Standard: DEVELOPER)', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => ok({ id: 't1', name: 'CI', role: 'DEVELOPER', created_at: '', created_by: '' }));
    vi.stubGlobal('fetch', fetchMock);

    await api.createApiToken('CI');
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ name: 'CI', role: 'DEVELOPER' });

    await api.createApiToken('Architekt', 'ARCHITECT');
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({ name: 'Architekt', role: 'ARCHITECT' });
  });
});
