import { describe, expect, it } from 'vitest';
import { formatBuildStamp } from './buildStamp';

describe('formatBuildStamp', () => {
  it('zeigt einen UTC-Zeitpunkt in Wiener Zeit (Winter: UTC+1)', () => {
    expect(formatBuildStamp(new Date('2026-12-01T15:59:00Z'))).toBe('01.12. 16:59');
  });

  it('berücksichtigt die Sommerzeit (UTC+2)', () => {
    expect(formatBuildStamp(new Date('2026-07-15T22:05:00Z'))).toBe('16.07. 00:05');
  });
});
