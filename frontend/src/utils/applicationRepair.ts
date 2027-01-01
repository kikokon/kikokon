import type { Task } from '../types';

export interface RepairInput {
  title: string;
  description: string;
}

/**
 * Task-Payload für „Reparatur“ direkt an einer Anwendung – ohne Projekt.
 * Das Repo der Anwendung wird bei der KI-Umsetzung verwendet.
 */
export function buildRepairTask(app: { id: string; name: string }, input: RepairInput): Partial<Task> {
  const title = input.title.trim();
  return {
    title: title.startsWith(`[${app.name}]`) ? title : `[${app.name}] ${title}`,
    description: input.description.trim(),
    application_id: app.id,
    project_id: null,
    category: 'BUGFIX',
    required_skill: 'systematic-debugging',
    status: 'TODO',
    priority: 'MEDIUM',
  };
}

/** Warum die KI-Umsetzung für diese Anwendung (noch) nicht geht – oder null. */
export function repairBlockReason(app: { repo_path?: string | null; git_url?: string | null }): string | null {
  if (!(app.repo_path || '').trim()) {
    return 'An der Anwendung ist kein „Lokaler Repo-Pfad (Worker)“ eingetragen – der Task wird angelegt, die KI-Umsetzung braucht aber den Repo-Pfad.';
  }
  return null;
}
