/**
 * TW-491: Technische Namen mit KIKokon-Präfix (Local Storage, HTTP-Header).
 *
 * TW-491-Übergang (entfernen ab 2027-03-31): Gespeicherte Werte unter dem alten Präfix
 * `threadweaver_` werden weiter gelesen und beim ersten Lesen unter dem neuen Namen abgelegt.
 * Der alte Eintrag bleibt für einen Rückweg auf eine ältere Version liegen.
 */
export const STORAGE_KEYS = {
  currentUser: 'kikokon_current_user',
  aiGatewayToken: 'kikokon_ai_gateway_token',
  apiToken: 'kikokon_api_token',
} as const;

export const LEGACY_STORAGE_PREFIX = 'threadweaver_';

export const HEADERS = {
  user: 'X-KIKokon-User',
  role: 'X-KIKokon-Role',
  aiToken: 'X-KIKokon-AI-Token',
} as const;

export function readStored(key: string): string | null {
  const value = localStorage.getItem(key);
  if (value !== null) return value;
  const legacy = localStorage.getItem(key.replace(/^kikokon_/, LEGACY_STORAGE_PREFIX));
  if (legacy !== null) {
    try {
      localStorage.setItem(key, legacy);
    } catch {
      // Speicher voll oder gesperrt: alter Wert gilt trotzdem
    }
  }
  return legacy;
}
