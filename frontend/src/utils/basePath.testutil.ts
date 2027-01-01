/** Testhilfe (TW-846): stellt den Unterpfad ein, wie ihn nginx in index.html einsetzt. Leer = Wurzel. */
export function setBasePath(path: string): void {
  document.head.querySelector('meta[name="kikokon-base-path"]')?.remove();
  if (!path) return;
  const meta = document.createElement('meta');
  meta.name = 'kikokon-base-path';
  meta.content = `${path}/`;
  document.head.append(meta);
}
