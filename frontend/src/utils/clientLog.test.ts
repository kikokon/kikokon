import { beforeEach, describe, expect, it, vi } from 'vitest';
import { reportClientLog, resetClientLogState } from './clientLog';

describe('reportClientLog', () => {
  beforeEach(() => {
    resetClientLogState();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }));
  });

  it('meldet Fehler einmal und unterdrückt Wiederholungen kurz danach', () => {
    reportClientLog('ERROR', 'Freigabe fehlgeschlagen');
    reportClientLog('ERROR', 'Freigabe fehlgeschlagen');
    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, init] = (fetch as any).mock.calls[0];
    expect(url).toBe('/api/v1/settings/logs/client');
    expect(JSON.parse(init.body)).toMatchObject({ level: 'ERROR', message: 'Freigabe fehlgeschlagen', source: 'toast' });
  });

  it('ignoriert leere Meldungen und verschluckt Netzfehler', async () => {
    (fetch as any).mockRejectedValueOnce(new Error('offline'));
    reportClientLog('WARNING', '   ');
    expect(fetch).not.toHaveBeenCalled();
    expect(() => reportClientLog('WARNING', 'Hinweis')).not.toThrow();
  });
});
