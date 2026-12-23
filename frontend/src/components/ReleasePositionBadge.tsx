import type { Task } from '../types';

/** TW-341: Position des Tasks in der Release-Reihenfolge (z. B. „R#3“); nichts ohne Position. */
export function ReleasePositionBadge({
  task,
  className = '',
}: {
  task: Pick<Task, 'release_position' | 'release_version'>;
  className?: string;
}) {
  if (typeof task.release_position !== 'number') return null;
  return (
    <span
      className={`font-mono text-xs font-bold text-blue-800 bg-blue-50 border-1 border-blue-200 px-1 border-round flex-shrink-0 ${className}`}
      title={`Position im Release${task.release_version ? ` ${task.release_version}` : ''} (Releaseplan)`}
    >
      R#{task.release_position}
    </span>
  );
}
