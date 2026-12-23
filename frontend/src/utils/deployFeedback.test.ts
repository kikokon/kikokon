import { describe, expect, it, vi } from 'vitest';
import { looksLikeRestart, outcomeIcon, waitUntilBack } from './deployFeedback';

describe('deployFeedback (TW-174)', () => {
  it('unterscheidet bestätigt, ohne Nachweis und fehlgeschlagen', () => {
    expect(outcomeIcon({ success: true, outcome: 'CONFIRMED' })).toBe('✅');
    expect(outcomeIcon({ success: false, outcome: 'UNVERIFIED' })).toBe('⚠️');
    expect(outcomeIcon({ success: false, outcome: 'FAILED' })).toBe('❌');
    expect(outcomeIcon({ success: true })).toBe('✅');
    expect(outcomeIcon({ success: false })).toBe('❌');
  });

  it('erkennt einen Neustart an Netzfehlern und Gateway-Antworten, nicht an fachlichen Fehlern', () => {
    expect(looksLikeRestart(new TypeError('Failed to fetch'))).toBe(true);
    expect(looksLikeRestart(Object.assign(new Error('API Fehler (502): Interner Server- oder Proxy-Fehler'), { status: 502 }))).toBe(true);
    expect(looksLikeRestart(Object.assign(new Error('x'), { status: 504 }))).toBe(true);
    expect(looksLikeRestart(Object.assign(new Error('API Fehler (409): gesperrt'), { status: 409 }))).toBe(false);
    expect(looksLikeRestart(new Error('Release-Gate blockiert'))).toBe(false);
  });

  it('fragt nach, bis das Backend wieder antwortet, und gibt nach der Frist auf', async () => {
    vi.useFakeTimers();
    try {
      const probe = vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({});
      const result = waitUntilBack(probe, 1000, 10000);
      await vi.advanceTimersByTimeAsync(2500);
      await expect(result).resolves.toBe(true);
      expect(probe).toHaveBeenCalledTimes(2);

      const never = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
      const gaveUp = waitUntilBack(never, 1000, 3000);
      await vi.advanceTimersByTimeAsync(5000);
      await expect(gaveUp).resolves.toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});
