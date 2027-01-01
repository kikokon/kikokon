import { describe, expect, it } from 'vitest';
import { sortByReleaseOrder } from './releaseOrder';

describe('sortByReleaseOrder (TW-341)', () => {
  it('sortiert nach Release-Position, dann Planschritt, ohne Position hinten und sonst stabil', () => {
    const tasks = [
      { id: 'x', release_position: null, plan_step: null },
      { id: 'c', release_position: 3, plan_step: 1 },
      { id: 'y', release_position: null, plan_step: 2 },
      { id: 'a', release_position: 1, plan_step: 9 },
      { id: 'z', release_position: null, plan_step: null },
    ];
    expect(sortByReleaseOrder(tasks).map((t) => t.id)).toEqual(['a', 'c', 'y', 'x', 'z']);
    expect(tasks[0].id).toBe('x');
  });
});
