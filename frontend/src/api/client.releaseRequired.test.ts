import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from './client';

afterEach(() => vi.unstubAllGlobals());

describe('API-Konflikte', () => {
  it('erhält release_required als maschinenlesbaren Code', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ code: 'release_required', detail: 'Ein offenes Release ist erforderlich.' }), { status: 409 })
    ));
    await expect(api.updateTask('task-1', { status: 'IN_PROGRESS' })).rejects.toMatchObject({
      name: 'ApiError', status: 409, code: 'release_required', detail: 'Ein offenes Release ist erforderlich.',
    });
  });
  it('behält Detail und Meldung bei einem herkömmlichen Konflikt bei', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: 'Überschneidung mit anderem Task.' }), { status: 409 })
    ));
    const result = await api.updateTask('task-1', { status: 'IN_PROGRESS' }).catch((error: unknown) => error);
    expect(result).toMatchObject({
      name: 'ApiError', status: 409, detail: 'Überschneidung mit anderem Task.',
      message: 'API Fehler (409): Überschneidung mit anderem Task.',
    });
    expect(result).not.toHaveProperty('code');
  });
});

describe('deployReleaseToStage close_tasks (TW-408)', () => {
  it('sendet close_tasks im JSON-Body für Prod-Promote', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ success: true, message: 'ok', release_version: '1.0', release_status: 'DEPLOYED_PROD', stage_name: 'prod' }), { status: 200 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    await api.deployReleaseToStage('p1', 'rel-1', 's-prod', true, { closeTasks: true });
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      stage_id: 's-prod',
      mark_tasks_done: true,
      close_tasks: true,
    });
  });

  it('bestätigt den Promote ohne Versionsnummer nur auf Wunsch, am Projekt und an der Anwendung (TW-895)', async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify({ success: true }), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    await api.deployReleaseToStage('p1', 'rel-1', 's-prod', true, { withoutVersion: true });
    await api.deployApplicationRelease('a1', 'rel-1', 's-prod', false, { withoutVersion: true });
    for (const [, init] of fetchMock.mock.calls) expect(JSON.parse(String(init?.body))).toMatchObject({ without_version: true });
    await api.assignReleaseVersion({ kind: 'application', id: 'a1' }, 'rel-1', { custom_version: 'v1.2.3' });
    await api.assignReleaseVersion({ kind: 'project', id: 'p1' }, 'rel-1', { custom_version: 'v1.2.3' });
    expect(fetchMock.mock.calls.slice(2).map(([url]) => url.split('/projects/')[1])).toEqual([
      'applications/a1/releases/rel-1/assign-version', 'p1/releases/rel-1/assign-version',
    ]);
  });
});
