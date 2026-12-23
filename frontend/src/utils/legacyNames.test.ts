import { afterEach, describe, expect, it } from 'vitest';
import { HEADERS, readStored, STORAGE_KEYS } from './legacyNames';

describe('legacyNames (TW-491)', () => {
  afterEach(() => localStorage.clear());

  it('liest den neuen Schlüssel zuerst', () => {
    localStorage.setItem('kikokon_current_user', '{"username":"neu"}');
    localStorage.setItem('threadweaver_current_user', '{"username":"alt"}');
    expect(readStored(STORAGE_KEYS.currentUser)).toBe('{"username":"neu"}');
  });

  it('übernimmt einen alten Eintrag und lässt ihn für den Rückweg liegen', () => {
    localStorage.setItem('threadweaver_api_token', 'tw_abc');
    expect(readStored(STORAGE_KEYS.apiToken)).toBe('tw_abc');
    expect(localStorage.getItem('kikokon_api_token')).toBe('tw_abc');
    expect(localStorage.getItem('threadweaver_api_token')).toBe('tw_abc');
  });

  it('liefert null ohne Eintrag und sendet nur neue Header', () => {
    expect(readStored(STORAGE_KEYS.aiGatewayToken)).toBeNull();
    expect(Object.values(HEADERS).every((name) => name.startsWith('X-KIKokon-'))).toBe(true);
  });
});
