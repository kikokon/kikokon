import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from './client';

afterEach(() => vi.unstubAllGlobals());

async function messageFor(body: unknown, status = 422): Promise<string> {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status })));
  const error = await api.createProject({ name: 'Test' }).catch((e: unknown) => e);
  return (error as Error).message;
}

describe('Fehlertexte der API', () => {
  it('macht aus der Validierungsliste Feldname und Meldung', async () => {
    expect(await messageFor({
      detail: [
        { type: 'literal_error', loc: ['body', 'payload', 'status'], msg: "Input should be 'ACTIVE'" },
        { type: 'missing', loc: ['body', 'payload', 'stages', 0, 'name'], msg: 'Field required' },
        { type: 'uuid_parsing', loc: ['path', 'project_id'], msg: 'Input should be a valid UUID' },
      ],
    })).toBe(
      "API Fehler (422): status: Input should be 'ACTIVE'; stages[0].name: Field required; project_id: Input should be a valid UUID"
    );
  });

  it('lässt Text unverändert', async () => {
    expect(await messageFor({ detail: 'Kürzel ist vergeben.' }, 409)).toBe('API Fehler (409): Kürzel ist vergeben.');
  });

  it('zeigt Objekte nie als [object Object]', async () => {
    expect(await messageFor({ detail: { message: 'Nicht möglich.' } })).toBe('API Fehler (422): Nicht möglich.');
    expect(await messageFor({ detail: { grund: 'x' } })).toBe('API Fehler (422): {"grund":"x"}');
    expect(await messageFor({ detail: [{ grund: 'x' }] })).toBe('API Fehler (422): {"grund":"x"}');
    expect(await messageFor({ detail: [], message: { msg: 'Ersatztext' } })).toBe('API Fehler (422): Ersatztext');
  });
});
