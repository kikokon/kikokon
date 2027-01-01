/**
 * Unterpfad der Installation (TW-846), z. B. „/org.example.kikokon-t“; leer an der Wurzel der Adresse.
 *
 * KIKOKON_BASE_PATH wirkt beim Start des Containers, nicht beim Bau: nginx setzt den Pfad beim Ausliefern in index.html ein.
 * Alles, was die Oberfläche selbst abruft oder öffnet, läuft über die Funktionen hier und in appStorage.ts.
 * Gespeicherte Adressen (`/api/v1/…`, `/tasks?…`) bleiben ohne Pfad, er kommt erst bei der Anzeige dazu.
 * Links und navigate() des Routers bekommen ihn über `basename` (App.tsx).
 */
export function basePath(): string {
  const meta = document.querySelector<HTMLMetaElement>('meta[name="kikokon-base-path"]');
  return (meta?.content ?? '').replace(/\/+$/, '');
}

const isInside = (path: string, base: string) =>
  path.startsWith(base) && (path.length === base.length || '/?#'.includes(path[base.length]));

/** Setzt den Unterpfad vor eine Adresse dieser App. Fremde und schon vollständige Adressen, data: und blob: bleiben gleich. */
export function withBase(url: string): string {
  const base = basePath();
  if (!base || !url.startsWith('/') || url.startsWith('//') || isInside(url, base)) return url;
  return base + url;
}

/** Gegenstück zu `withBase`, für Adressen, die gespeichert oder verglichen werden. */
export function withoutBase(url: string): string {
  const base = basePath();
  if (!base || !isInside(url, base)) return url;
  const rest = url.slice(base.length);
  return rest.startsWith('/') ? rest : `/${rest}`;
}

export function appFetch(path: string, init?: RequestInit): Promise<Response> {
  return fetch(withBase(path), init);
}

/** Öffnet eine Adresse am Router vorbei. Benannte Fenster gehören zur Installation, nicht zur ganzen Adresse. */
export function openAppWindow(path: string, target: string, features?: string): Window | null {
  return window.open(withBase(path), target.startsWith('_') ? target : target + basePath(), features);
}
