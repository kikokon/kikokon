// Private Prüfbegriffe für Neutralitätstests (TW-439). Nur für Tests gedacht.
// Landes-, Personen- und Heimnetz-Begriffe stehen ausschließlich in
// scripts/public-private-patterns.txt; vite.config.ts reicht sie den Tests als
// KIKOKON_PRIVATE_PATTERNS durch. Im öffentlichen Export fehlt die Datei, dann prüfen
// die Tests nur ihre neutralen Begriffe.
const RAW = String(import.meta.env.KIKOKON_PRIVATE_PATTERNS ?? '');

export const PRIVATE_PATTERNS: RegExp[] = RAW.split(/\r?\n/)
  .map((line) => line.trim())
  .filter((line) => line && !line.startsWith('#'))
  // Die Muster (\b, (?:…)) verstehen Python und JavaScript gleich.
  .map((line) => new RegExp(line, 'i'));

export function findPrivate(text: string): string[] {
  return PRIVATE_PATTERNS.filter((pattern) => pattern.test(text)).map((pattern) => pattern.source);
}
