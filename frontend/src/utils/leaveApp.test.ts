import { afterEach, expect, it, vi } from 'vitest';
import { setBasePath } from './basePath.testutil';
import { leaveApp } from './leaveApp';

afterEach(() => {
  vi.unstubAllGlobals();
  setBasePath('');
});

it('eine Adresse ohne Host, z. B. zum Abmelden, liegt unter dem Unterpfad (TW-846)', () => {
  const assign = vi.fn();
  vi.stubGlobal('window', { location: { assign } });
  leaveApp('/portal-abmelden');
  setBasePath('/org.example.kikokon-t');
  leaveApp('/portal-abmelden');
  leaveApp('https://portal.example.org/abmelden');
  expect(assign.mock.calls.flat()).toEqual([
    '/portal-abmelden', '/org.example.kikokon-t/portal-abmelden', 'https://portal.example.org/abmelden',
  ]);
});
