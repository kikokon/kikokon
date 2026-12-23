import { describe, expect, it } from 'vitest';
import { resolveThreadDeepLink, toggleSelectedThread } from './threadNavigation';
import type { Project } from '../types';

describe('resolveThreadDeepLink', () => {
  it('resolves a valid thread and removes only the thread parameter', () => {
    const projects = [{ id: 'p1', threads: [{ id: 'th1' }] }] as Project[];
    const result = resolveThreadDeepLink('/tasks?task=t1&thread=th1&returnTo=%2Fprojects&status=TODO', projects);
    expect(result).toEqual({ thread: { id: 'th1' }, pathname: '/tasks', search: '?task=t1&returnTo=%2Fprojects&status=TODO' });
  });

  it('reports an unknown thread while preserving the other URL parameters', () => {
    expect(resolveThreadDeepLink('/tasks?thread=missing&task=t1', [{ id: 'p1', threads: [] }] as unknown as Project[])).toEqual({
      thread: null, pathname: '/tasks', search: '?task=t1', notFound: true,
    });
  });
});

describe('toggleSelectedThread', () => {
  it('toggles the chip filter without coupling it to edit actions', () => {
    expect(toggleSelectedThread(null, 'th1')).toBe('th1');
    expect(toggleSelectedThread('th1', 'th1')).toBeNull();
    expect(toggleSelectedThread('th2', 'th1')).toBe('th1');
  });
});
