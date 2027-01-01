import { describe, expect, it } from 'vitest';
import { taskCreatedMessage } from './taskCreated';

describe('taskCreatedMessage', () => {
  it('nennt die Task-Nummer und den Titel', () => {
    expect(taskCreatedMessage({ task_key: 'TW-170', title: 'Filter bauen' })).toBe('TW-170 „Filter bauen“ wurde angelegt.');
  });

  it('kürzt lange Titel und kommt ohne Nummer oder Titel aus', () => {
    const long = taskCreatedMessage({ task_key: 'TW-1', title: 'x'.repeat(200) });
    expect(long.length).toBeLessThan(110);
    expect(long).toContain('…');
    expect(taskCreatedMessage({ task_key: undefined, title: 'Ohne Nummer' })).toBe('Task „Ohne Nummer“ wurde angelegt.');
    expect(taskCreatedMessage({ task_key: 'TW-2', title: '  ' })).toBe('TW-2 wurde angelegt.');
  });
});
