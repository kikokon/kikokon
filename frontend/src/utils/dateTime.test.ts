import { describe, expect, it } from 'vitest';
import { formatDateTime } from './dateTime';

describe('formatDateTime (TW-217)', () => {
  it('rechnet UTC im Winter in MEZ (+1) um', () => {
    expect(formatDateTime('2026-12-12T08:05:00Z')).toBe('12.12.2026 09:05');
  });

  it('rechnet UTC im Sommer in MESZ (+2) um', () => {
    expect(formatDateTime('2026-07-01T08:05:00Z')).toBe('01.07.2026 10:05');
  });

  it('wechselt rund um die Zeitumstellung korrekt', () => {
    // Umstellung auf Sommerzeit am 29.03.2026 um 01:00 UTC
    expect(formatDateTime('2026-03-29T00:59:00Z')).toBe('29.03.2026 01:59');
    expect(formatDateTime('2026-03-29T01:00:00Z')).toBe('29.03.2026 03:00');
    // Umstellung auf Winterzeit am 25.10.2026 um 01:00 UTC
    expect(formatDateTime('2026-10-25T00:30:00Z')).toBe('25.10.2026 02:30');
    expect(formatDateTime('2026-10-25T01:30:00Z')).toBe('25.10.2026 02:30');
  });

  it('nutzt das 24-Stunden-Format und verschiebt das Datum über Mitternacht', () => {
    expect(formatDateTime('2026-12-31T23:30:00Z')).toBe('01.01.2027 00:30');
  });

  it('akzeptiert Offsets aus dem Backend und Date-Objekte', () => {
    expect(formatDateTime('2026-12-12T10:05:00+01:00')).toBe('12.12.2026 10:05');
    expect(formatDateTime(new Date(Date.UTC(2026, 5, 15, 12, 0)))).toBe('15.06.2026 14:00');
  });

  it('liefert für leere oder ungültige Werte einen Strich', () => {
    expect(formatDateTime(null)).toBe('–');
    expect(formatDateTime(undefined)).toBe('–');
    expect(formatDateTime('')).toBe('–');
    expect(formatDateTime('kein Datum')).toBe('–');
  });
});
