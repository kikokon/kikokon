import { describe, expect, it } from 'vitest';
import { lifecycleLabel, lifecycleSeverity } from './applications';

describe('applications utilities (TW-39)', () => {
  it('mappt alle fünf Lifecycle-Werte auf deutsche Labels', () => {
    expect(lifecycleLabel('IN_DEVELOPMENT')).toBe('In Entwicklung');
    expect(lifecycleLabel('ON_TEST')).toBe('Im Test');
    expect(lifecycleLabel('IN_OPERATION')).toBe('In Betrieb');
    expect(lifecycleLabel('PHASE_OUT')).toBe('Auslaufend');
    expect(lifecycleLabel('RETIRED')).toBe('Außer Betrieb');
    expect(lifecycleLabel('UNKNOWN_CUSTOM')).toBe('UNKNOWN_CUSTOM');
  });

  it('mappt alle fünf Lifecycle-Werte auf PrimeReact-Tag-Severities', () => {
    expect(lifecycleSeverity('IN_DEVELOPMENT')).toBe('info');
    expect(lifecycleSeverity('ON_TEST')).toBe('warning');
    expect(lifecycleSeverity('IN_OPERATION')).toBe('success');
    expect(lifecycleSeverity('PHASE_OUT')).toBe('danger');
    expect(lifecycleSeverity('RETIRED')).toBe('secondary');
    expect(lifecycleSeverity('UNKNOWN_CUSTOM')).toBe('secondary');
  });
});
