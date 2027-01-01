import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./leaveApp', () => ({ leaveApp: vi.fn(), replaceApp: vi.fn() }));

import { setBasePath } from './basePath.testutil';
import { csrfHeaders } from './csrf';
import { forwardToInstallation, openInstallation } from './installations';
import { leaveApp, replaceApp } from './leaveApp';

/** TW-847: zwei Installationen unter derselben Adresse. Die Cookies setzt hier der Test so, wie nginx sie ausliefert. */
const PATH = '/org.example.kikokon-t';
const cookie = (value: string, path: string, more = '') => {
  document.cookie = `csrftoken=${value}; path=${path}${more}`;
};

beforeEach(() => {
  setBasePath(PATH);
  window.history.replaceState(null, '', `${PATH}/tasks`);
});
afterEach(() => {
  for (const path of ['/', `${PATH}/`, '/org.example.kikokon-u/']) cookie('', path, '; expires=Thu, 01 Jan 1970 00:00:00 GMT');
  setBasePath('');
  window.history.replaceState(null, '', '/');
  vi.clearAllMocks();
});

describe('Cookies je Unterpfad', () => {
  it('liest csrftoken des eigenen Pfads, auch neben einem für die ganze Adresse', () => {
    cookie('ganze-adresse', '/');
    cookie('eigenes', `${PATH}/`);
    cookie('andere', '/org.example.kikokon-u/');
    expect(csrfHeaders()).toEqual({ 'X-CSRFToken': 'eigenes' });
  });

  it('sieht das Cookie einer anderen Installation nicht', () => {
    cookie('andere', '/org.example.kikokon-u/');
    expect(csrfHeaders()).toEqual({});
  });
});

describe('Wechsel zu einer anderen Installation', () => {
  it('behält deren Pfad und setzt den eigenen nicht davor', () => {
    const target = 'https://portal.example.org/org.example.kikokon-u/';
    openInstallation(target);
    expect(leaveApp).toHaveBeenCalledWith(`${target}?weitergeleitet=1`);
    forwardToInstallation(target);
    expect(replaceApp).toHaveBeenCalledWith(`${target}?weitergeleitet=1`);
  });
});
