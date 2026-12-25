import { getInstanceTimeZone } from './timeZone';

/**
 * Formatiert einen (UTC-)Zeitstempel als „TT.MM.JJJJ HH:MM“ in der Zeitzone der Instanz
 * (TIME_ZONE im Backend, TW-223) – inkl.
 * Sommer-/Winterzeit und unabhängig von der Zeitzone des Browsers.
 * Leere oder ungültige Werte ergeben „–“.
 */
export function formatDateTime(
  value: string | number | Date | null | undefined,
  timeZone: string = getInstanceTimeZone(),
): string {
  if (value === null || value === undefined || value === '') return '–';
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return '–';
  const parts = new Intl.DateTimeFormat('de-DE', {
    timeZone,
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  const get = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value ?? '';
  return `${get('day')}.${get('month')}.${get('year')} ${get('hour')}:${get('minute')}`;
}
