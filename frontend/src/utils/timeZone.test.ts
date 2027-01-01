import { afterEach, describe, expect, it } from 'vitest';
import { formatBuildLabel, formatBuildStamp } from './buildStamp';
import { formatDateTime } from './dateTime';
import { parseTqlDate } from './tql';
import {
  DEFAULT_INSTANCE_TIME_ZONE,
  getInstanceTimeZone,
  isValidTimeZone,
  resetInstanceTimeZone,
  setInstanceTimeZone,
} from './timeZone';

describe('Zeitzone der Instanz (TW-223)', () => {
  afterEach(() => resetInstanceTimeZone());

  it('startet mit dem Standard des Backends', () => {
    expect(getInstanceTimeZone()).toBe(DEFAULT_INSTANCE_TIME_ZONE);
  });

  it('übernimmt gültige IANA-Zeitzonen und ignoriert leere oder ungültige Werte', () => {
    expect(setInstanceTimeZone('America/New_York')).toBe(true);
    expect(getInstanceTimeZone()).toBe('America/New_York');
    expect(setInstanceTimeZone('')).toBe(false);
    expect(setInstanceTimeZone(undefined)).toBe(false);
    expect(setInstanceTimeZone('Mars/Olympus')).toBe(false);
    expect(getInstanceTimeZone()).toBe('America/New_York');
    expect(isValidTimeZone(' UTC ')).toBe(true);
  });

  it('gilt gemeinsam für Datumsanzeige, Build-Stempel und TQL-Tagesgrenzen', () => {
    setInstanceTimeZone('UTC');
    expect(formatDateTime('2026-12-12T08:05:00Z')).toBe('12.12.2026 08:05');
    expect(formatBuildStamp(new Date('2026-12-01T15:59:00Z'))).toBe('01.12. 15:59');
    expect(parseTqlDate('2026-12-01')?.start.toISOString()).toBe('2026-12-01T00:00:00.000Z');

    setInstanceTimeZone('Europe/Vienna');
    expect(formatDateTime('2026-12-12T08:05:00Z')).toBe('12.12.2026 09:05');
    expect(parseTqlDate('2026-12-01')?.start.toISOString()).toBe('2026-11-30T23:00:00.000Z');
  });

  it('formatiert das Build-Label erst zur Laufzeit in der Zeitzone der Instanz', () => {
    expect(formatBuildLabel('v1.2.3 · abc1234', '2026-12-01T15:59:00.000Z')).toBe('v1.2.3 · abc1234 (01.12. 16:59)');
    expect(formatBuildLabel('v1.2.3', '2026-12-01T15:59:00.000Z', 'UTC')).toBe('v1.2.3 (01.12. 15:59)');
    expect(formatBuildLabel('v1.2.3', undefined)).toBe('v1.2.3');
    expect(formatBuildLabel('v1.2.3', 'kaputt')).toBe('v1.2.3');
  });
});
