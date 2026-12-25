import { afterEach, describe, expect, it } from 'vitest';
import { HEADERS, readStored, STORAGE_KEYS } from './legacyNames';

describe('legacyNames (TW-491/TW-505)', () => {
  afterEach(() => localStorage.clear());

  it('liest den KIKokon-Schlüssel', () => {
    localStorage.setItem('kikokon_current_user', '{"username":"neu"}');
    expect(readStored(STORAGE_KEYS.currentUser)).toBe('{"username":"neu"}');
  });

  it('übernimmt keine Einträge unter dem alten Präfix mehr', () => {
    const oldKey = STORAGE_KEYS.apiToken.replace(/^kikokon_/, 'tw-alt_');
    localStorage.setItem(oldKey, 'tw_abc');
    expect(readStored(STORAGE_KEYS.apiToken)).toBeNull();
    expect(Object.values(STORAGE_KEYS).every((key) => key.startsWith('kikokon_'))).toBe(true);
  });

  it('liefert null ohne Eintrag und sendet nur neue Header', () => {
    expect(readStored(STORAGE_KEYS.aiGatewayToken)).toBeNull();
    expect(Object.values(HEADERS).every((name) => name.startsWith('X-KIKokon-'))).toBe(true);
  });
});
