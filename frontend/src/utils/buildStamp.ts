/** Zeitzone aller Zeitstempel in der Versions-/Pipeline-Anzeige (wie TIME_ZONE im Backend). */
export const BUILD_STAMP_TIME_ZONE = 'Europe/Vienna';

/**
 * Formatiert den Build-Zeitpunkt als „TT.MM. HH:MM“ in Europe/Vienna – unabhängig davon,
 * in welcher Zeitzone der Build läuft (CI-Container laufen in UTC).
 */
export function formatBuildStamp(date: Date, timeZone: string = BUILD_STAMP_TIME_ZONE): string {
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
