const LOC_SOURCES = new Set(['body', 'query', 'path', 'form', 'header', 'cookie', 'file']);

/** Feldname aus dem Ninja-Pfad, z. B. ["body", "payload", "stages", 0, "name"] → "stages[0].name". */
function fieldName(loc: unknown): string {
  if (!Array.isArray(loc)) return '';
  let parts = loc.filter((p): p is string | number => typeof p === 'string' || typeof p === 'number');
  if (typeof parts[0] === 'string' && LOC_SOURCES.has(parts[0])) {
    // Bei JSON-Bodys folgt der Name des Python-Parameters ("payload"), der Nutzern nichts sagt
    parts = parts.slice(parts[0] === 'body' && parts.length > 2 ? 2 : 1);
  }
  return parts.reduce<string>(
    (name, part) => (typeof part === 'number' ? `${name}[${part}]` : name ? `${name}.${part}` : part),
    ''
  );
}

/**
 * Macht aus dem `detail` einer API-Fehlerantwort lesbaren Text. Text bleibt unverändert; die Liste
 * [{loc, msg, type}] von Django Ninja (422) wird zu „Feld: Meldung“. Ohne Inhalt kommt '' zurück.
 */
export function apiErrorDetailText(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (detail === null || detail === undefined) return '';
  if (Array.isArray(detail)) return detail.map(apiErrorDetailText).filter(Boolean).join('; ');
  if (typeof detail === 'object') {
    const { loc, msg, message, detail: nested } = detail as Record<string, unknown>;
    const text = apiErrorDetailText(msg) || apiErrorDetailText(message) || apiErrorDetailText(nested);
    if (!text) return Object.keys(detail).length > 0 ? JSON.stringify(detail) : '';
    const field = fieldName(loc);
    return field ? `${field}: ${text}` : text;
  }
  return String(detail);
}
