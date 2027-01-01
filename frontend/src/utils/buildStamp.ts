import { getInstanceTimeZone } from './timeZone';

/**
 * Formatiert den Build-Zeitpunkt als „TT.MM. HH:MM“ in der Zeitzone der Instanz (TIME_ZONE im
 * Backend, TW-223) – unabhängig davon, in welcher Zeitzone der Build läuft (CI-Container laufen in UTC).
 */
export function formatBuildStamp(date: Date, timeZone: string = getInstanceTimeZone()): string {
  const parts = new Intl.DateTimeFormat('de-AT', {
    timeZone,
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  const get = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value ?? '';
  return `${get('day')}.${get('month')}. ${get('hour')}:${get('minute')}`;
}

/**
 * Vollständige Build-Anzeige „v1.2.3 · abc1234 (01.12. 16:59)“. Der Zeitpunkt wird beim Build nur als
 * ISO-Wert eingebettet und erst zur Laufzeit in der Zeitzone der Instanz formatiert.
 */
export function formatBuildLabel(baseLabel: string, builtAtIso: string | undefined, timeZone?: string): string {
  const builtAt = builtAtIso ? new Date(builtAtIso) : null;
  if (!builtAt || Number.isNaN(builtAt.getTime())) return baseLabel;
  return `${baseLabel} (${formatBuildStamp(builtAt, timeZone)})`;
}
