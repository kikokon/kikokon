/**
 * TW-491: Technische Namen mit KIKokon-Präfix (Local Storage, HTTP-Header).
 *
 * TW-505: Der Übergang ist abgeschlossen. Einträge unter dem alten Präfix werden nicht mehr
 * gelesen; wer nur einen alten Eintrag hatte, meldet sich einmal neu an bzw. hinterlegt das
 * Token erneut.
 */
import { appLocalStorage } from './appStorage';

export const STORAGE_KEYS = {
  currentUser: 'kikokon_current_user',
  aiGatewayToken: 'kikokon_ai_gateway_token',
  apiToken: 'kikokon_api_token',
} as const;

export const HEADERS = {
  user: 'X-KIKokon-User',
  role: 'X-KIKokon-Role',
  aiToken: 'X-KIKokon-AI-Token',
} as const;

export function readStored(key: string): string | null {
  return appLocalStorage.getItem(key);
}
