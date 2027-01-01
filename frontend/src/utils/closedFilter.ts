/** Was im Aufgabenboard als „Abgeschlossen“ gilt und ohne die Checkbox nicht zur Auswahl steht. */

export function isClosedRelease(release: { status: string }): boolean {
  return release.status === 'DEPLOYED_PROD';
}

export function isClosedThread(thread: { status: string; task_count?: number; closed_task_count?: number }): boolean {
  if (thread.status === 'COMPLETED' || thread.status === 'ARCHIVED') return true;
  const total = thread.task_count ?? 0;
  return total > 0 && (thread.closed_task_count ?? 0) >= total;
}

/** Sortiert „TH-7 · …“ vor „TH-69 · …“. */
export function compareThreadLabels(a: string, b: string): number {
  return a.localeCompare(b, 'de', { numeric: true, sensitivity: 'base' });
}
