import type { Task } from '../types';

/** Einheitlicher Hinweis nach dem Anlegen eines Tasks: immer mit der Task-Nummer, damit man ihn wiederfindet. */
export function taskCreatedMessage(task: Pick<Task, 'task_key' | 'title'>): string {
  const title = (task.title || '').trim();
  const shortTitle = title.length > 80 ? `${title.slice(0, 77)}…` : title;
  if (task.task_key) return shortTitle ? `${task.task_key} „${shortTitle}“ wurde angelegt.` : `${task.task_key} wurde angelegt.`;
  return shortTitle ? `Task „${shortTitle}“ wurde angelegt.` : 'Task wurde angelegt.';
}
