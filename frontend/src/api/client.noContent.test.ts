import { afterEach, expect, it, vi } from 'vitest';
import { api } from './client';

afterEach(() => vi.unstubAllGlobals());

it('kommt mit der leeren Antwort 204 beim Löschen eines Workers zurecht (TW-773)', async () => {
  const fetchMock = vi.fn(async () => new Response(null, { status: 204 }));
  vi.stubGlobal('fetch', fetchMock);
  await expect(api.deleteWorker(7)).resolves.toBeUndefined();
  expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining('/workers/7'), expect.objectContaining({ method: 'DELETE' }));
});
