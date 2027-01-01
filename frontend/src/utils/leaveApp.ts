import { withBase } from './basePath';

/**
 * Verlässt die Anwendung. Eigene Datei, weil sich `window.location` in Tests nicht ersetzen lässt.
 * Eine Adresse ohne Host, z. B. zum Abmelden, liegt unter dem Unterpfad. Soll sie außerhalb liegen, braucht sie den Host.
 */
export function leaveApp(url: string): void {
  window.location.assign(withBase(url));
}

export function reloadApp(): void {
  window.location.reload();
}

/** Öffnet die aktuelle Adresse in einem neuen Tab. Der Anmelde-Proxy leitet dort zur Anmeldung und danach zurück. */
export function openSignInTab(): void {
  window.open(window.location.href, '_blank', 'noopener');
}

/** Wie `leaveApp`, aber ohne Eintrag im Verlauf: „Zurück“ führt nicht wieder in die Weiterleitung. */
export function replaceApp(url: string): void {
  window.location.replace(url);
}
