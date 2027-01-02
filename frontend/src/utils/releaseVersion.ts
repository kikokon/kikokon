const parse = (version: string) => /^v?(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$/i.exec(version.trim())?.slice(1).map(Number).join('.');

/** Fehlt noch eine Versionsnummer wie v1.2.3? Gilt für DRAFT-… und alles andere, was das Backend nicht als Nummer liest. */
export const lacksVersionNumber = (version: string) => !parse(version);

/** War das Release schon auf Prod? Ältere Einträge haben nur den Status, keinen Zeitpunkt. */
export const wasOnProd = (release: { status?: string; deployed_prod_at?: string | null }) =>
  Boolean(release.deployed_prod_at) || release.status === 'DEPLOYED_PROD';

/** Hinweis, wenn die Nummer des Releases nicht zur Version im Code passt; leer ohne Versionsdatei oder ohne Nummer. */
export function codeVersionWarning(version: string, codeVersion?: string): string {
  const number = parse(version);
  if (!number || !codeVersion || number === parse(codeVersion)) return '';
  return `Im Code des Zielstands steht Version ${codeVersion}, das Release heißt ${version.trim()}. Bitte prüfe, ob das so gewollt ist.`;
}

/** Wofür der Vergleich mit dem Code vor dem Promote gilt. Eine neue Nummer oder ein anderes Ziel braucht einen neuen. */
export function promoteCheckKey(release: { id: string; version: string }, stageId: string): string {
  return [release.id, release.version, stageId].join('|');
}
