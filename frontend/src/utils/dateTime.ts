/** Zeitzone für Erzeugt-/Geändert-Zeitpunkte in der Oberfläche (TW-217). */
export const DISPLAY_TIME_ZONE = 'Europe/Berlin';

/**
 * Formatiert einen (UTC-)Zeitstempel als „TT.MM.JJJJ HH:MM“ in Europe/Berlin – inkl.
 * Sommer-/Winterzeit und unabhängig von der Zeitzone des Browsers.
 * Leere oder ungültige Werte ergeben „–“.
 */
export function formatDateTime(
  value: string | number | Date | null | undefined,
  timeZone: string = DISPLAY_TIME_ZONE,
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
