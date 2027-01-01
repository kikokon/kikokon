import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from './client';
import { reportClientLog, resetClientLogState } from '../utils/clientLog';

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = 'csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
  resetClientLogState();
});

const ok = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });
const token = crypto.randomUUID();
const csrfFailed = () =>
  new Response(JSON.stringify({ code: 'csrf_failed', detail: 'CSRF-Token fehlt oder ist ungültig.', app: 'kikokon' }), {
    status: 403,
    headers: { 'Content-Type': 'application/json' },
  });

describe('CSRF-Schutz im Frontend-API-Client (TW-569)', () => {
  it('sendet X-CSRFToken aus dem csrftoken-Cookie bei schreibenden Aufrufen, nicht bei GET', async () => {
    document.cookie = `csrftoken=${token}; path=/`;
    const fetchMock = vi.fn().mockImplementation(async () => ok({ id: 'task-1' }));
    vi.stubGlobal('fetch', fetchMock);

    await api.getTask('task-1');
    const getHeaders = fetchMock.mock.calls[0][1]?.headers as Record<string, string>;
    expect(getHeaders['X-CSRFToken']).toBeUndefined();

    await api.updateTask('task-1', { title: 'Geändert' });
    const putHeaders = fetchMock.mock.calls[1][1]?.headers as Record<string, string>;
    expect(putHeaders['X-CSRFToken']).toBe(token);
    expect(putHeaders['Content-Type']).toBe('application/json');
  });

  it('sendet X-CSRFToken auch bei Datei-Uploads und Client-Log', async () => {
    document.cookie = `csrftoken=${token}; path=/`;
    const fetchMock = vi.fn().mockImplementation(async () => ok({ id: 'att-1' }));
    vi.stubGlobal('fetch', fetchMock);

    const png = new File([new Uint8Array([137, 80, 78, 71])], 'shot.png', { type: 'image/png' });
    await api.uploadAttachment(png, { task_id: 'task-1' });
    const uploadHeaders = fetchMock.mock.calls[0][1]?.headers as Record<string, string>;
    expect(uploadHeaders['X-CSRFToken']).toBe(token);

    await api.extractDocumentText(new File(['Hallo'], 'doc.txt', { type: 'text/plain' }));
    const extractHeaders = fetchMock.mock.calls[1][1]?.headers as Record<string, string>;
    expect(extractHeaders['X-CSRFToken']).toBe(token);

    await api.uploadDesignMockupImage('mockup-1', png);
    const mockupHeaders = fetchMock.mock.calls[2][1]?.headers as Record<string, string>;
    expect(mockupHeaders['X-CSRFToken']).toBe(token);

    reportClientLog('ERROR', 'Testfehler');
    const logHeaders = fetchMock.mock.calls[3][1]?.headers as Record<string, string>;
    expect(logHeaders['X-CSRFToken']).toBe(token);
  });

  it('holt bei 403 csrf_failed einmalig /auth/status nach und wiederholt den Schreibaufruf mit frischem Token', async () => {
    const freshToken = crypto.randomUUID();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(csrfFailed())
      .mockImplementationOnce(async () => {
        document.cookie = `csrftoken=${freshToken}; path=/`;
        return ok({ authenticated: true });
      })
      .mockResolvedValueOnce(ok({ id: 'task-1', title: 'Neu' }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(api.updateTask('task-1', { title: 'Neu' })).resolves.toMatchObject({ title: 'Neu' });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/auth/status');
    const retryHeaders = fetchMock.mock.calls[2][1]?.headers as Record<string, string>;
    expect(retryHeaders['X-CSRFToken']).toBe(freshToken);
  });

  it('wiederholt bei normalem 403 (z. B. fehlende Rolle) nicht', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: 'Nur ADMIN erlaubt.', app: 'kikokon' }), { status: 403 }),
    );
    vi.stubGlobal('fetch', fetchMock);

    await expect(api.updateTask('task-1', { title: 'x' })).rejects.toMatchObject({ status: 403 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
