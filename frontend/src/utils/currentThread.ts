import type { Project, ProjectThread } from '../types';

/**
 * Zuletzt geladener Stand eines gemerkten Threads. Dialoge merken sich beim Öffnen eine Kopie; nach dem Speichern und
 * Neuladen wäre sie veraltet. Steht der Thread nicht in der Liste (z. B. gefiltert), gilt weiter die Kopie.
 */
export function currentThread(projects: Project[], remembered: ProjectThread | null): ProjectThread | null {
  if (!remembered) return null;
  for (const project of projects) {
    const found = project.threads?.find((thread) => thread.id === remembered.id);
    if (found) return found;
  }
  return remembered;
}
