import type { ProjectRelease } from '../types';
import { formatDateTime } from './dateTime';

const promotedAt = (release: Pick<ProjectRelease, 'deployed_prod_at'>): number =>
  Date.parse(release.deployed_prod_at ?? '') || 0;

/** Zuletzt ausgerolltes Release zuerst. Releases ohne Datum stehen am Ende, das zuletzt angelegte zuerst (TW-851). */
export function sortByPromote<T extends Pick<ProjectRelease, 'id' | 'created_at' | 'deployed_prod_at'>>(releases: T[]): T[] {
  return [...releases].sort((a, b) =>
    promotedAt(b) - promotedAt(a) || b.created_at.localeCompare(a.created_at) || a.id.localeCompare(b.id));
}

/** Zeitpunkt des Promotes in Ortszeit der Installation. */
export function promoteDate(release: Pick<ProjectRelease, 'deployed_prod_at'>): string {
  return promotedAt(release) ? formatDateTime(release.deployed_prod_at) : 'Datum unbekannt';
}
