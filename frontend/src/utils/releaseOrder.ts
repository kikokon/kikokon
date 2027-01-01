import type { Task } from '../types';

/** Release-Reihenfolge wie im Releaseplan: Position, dann Planschritt; sonst Serverreihenfolge (stabil). */
export function sortByReleaseOrder<T extends Pick<Task, 'release_position' | 'plan_step'>>(tasks: T[]): T[] {
  const key = (value: number | null | undefined) => (typeof value === 'number' ? value : Number.MAX_SAFE_INTEGER);
  return [...tasks].sort(
    (a, b) => key(a.release_position) - key(b.release_position) || key(a.plan_step) - key(b.plan_step),
  );
}
