import type { QuotaWindow } from '../types';
import { formatDateTime } from './dateTime';
import { formatDuration } from './runDisplay';

function windowLabel(minutes: number | null): string {
  if (minutes === null) return 'Kontingent';
  if (minutes === 10080) return 'Woche';
  if (minutes % 1440 === 0) return minutes === 1440 ? '1 Tag' : `${minutes / 1440} Tage`;
  if (minutes % 60 === 0) return minutes === 60 ? '1 Stunde' : `${minutes / 60} Stunden`;
  return `${minutes} Minuten`;
}

/** Nach der Rücksetzzeit gilt ein gemeldeter Wert nicht mehr als aktuell. */
export function currentQuota<T extends QuotaWindow>(quota: T[] | undefined, nowMs: number = Date.now()): T[] {
  return (quota ?? []).filter((row) => new Date(row.resets_at).getTime() > nowMs);
}

/** „Codex CLI · 5 Stunden: 16 % verbraucht, Rücksetzung … · Stand vor 3 Min.“ */
export function quotaText(row: QuotaWindow, nowMs: number = Date.now()): string {
  const reset = formatDateTime(row.resets_at);
  const used = row.used_percent === null ? '' : `${row.used_percent} % verbraucht, `;
  const state = row.status === 'exhausted'
    ? `${used}erschöpft bis ${reset}`
    : `${used || 'verfügbar, '}Rücksetzung ${reset}`;
  const age = formatDuration((nowMs - new Date(row.reported_at).getTime()) / 1000);
  return `${row.label} · ${windowLabel(row.window_minutes)}: ${state} · Stand vor ${age}`;
}
