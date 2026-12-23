import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const script = readFileSync('../scripts/preview-feedback.js', 'utf8');
const token = 'a'.repeat(43);
let request;

function start(scope = 'stage-test', apexAlias) {
  vi.spyOn(document, 'currentScript', 'get').mockReturnValue({ dataset: { scope, apexAlias } });
  const createElement = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((name) => {
    const element = createElement(name);
    if (name === 'dialog') {
      element.showModal = () => element.setAttribute('open', '');
      element.close = () => element.removeAttribute('open');
    }
    return element;
  });
  window.eval(script);
}

function button(name) {
  const found = [...document.querySelectorAll('button')].find((item) => item.textContent === name);
  expect(found, name).toBeDefined();
  return found;
}

beforeEach(() => {
  document.body.innerHTML = '<main data-tw-story="TW-12"><section data-tw-story="TW-34"><button>Ziel</button></section></main>';
  history.replaceState(null, '', '/orders#tw-feedback=' + token + '&tw-scope=stage-test');
  sessionStorage.clear();
  for (const element of document.querySelectorAll('[data-tw-story]')) {
    vi.spyOn(element, 'getBoundingClientRect').mockReturnValue(new DOMRect(10, 10, 100, 50));
  }
  request = vi.fn(async (_url, options) => options.method === 'POST'
    ? { status: 201 } : { ok: true, json: async () => ({ 'TW-12': 'Bestellungen', 'TW-34': 'Neue Bestellung' }) });
  vi.stubGlobal('fetch', request);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('sends the click context and a dragged area without triggering the target', async () => {
  start();
  button('Vorschau-Feedback').click();
  const targetAction = vi.fn();
  button('Ziel').addEventListener('click', targetAction);
  button('Ziel').click();
  expect(targetAction).not.toHaveBeenCalled();
  expect(location.hash).toBe('');
  button('Bereich markieren').click();
  document.dispatchEvent(new MouseEvent('pointerdown', { clientX: 20, clientY: 30, bubbles: true }));
  document.dispatchEvent(new MouseEvent('pointerup', { clientX: 120, clientY: 80, bubbles: true }));
  document.querySelector('textarea').value = 'Hier fehlt ein Feld';
  document.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true }));
  await vi.waitFor(() => expect(request.mock.calls.some(([, options]) => options.method === 'POST')).toBe(true));
  const [url, options] = request.mock.calls.find(([, options]) => options.method === 'POST');
  expect(url.pathname).toBe('/__tw/feedback');
  expect(options.headers.Authorization).toBe('Bearer ' + token);
  expect(JSON.parse(options.body)).toMatchObject({
    message: 'Hier fehlt ein Feld',
    page: '/orders',
    target: expect.stringContaining('button'),
    markers: ['TW-34', 'TW-12'],
    viewport: { width: innerWidth, height: innerHeight },
    area: { x: 20, y: 30, width: 100, height: 50 },
  });
});

it('shows manifest titles and submits a story recommendation', async () => {
  start();
  button('Storys hervorheben').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Neue Bestellung'));
  const recommendation = [...document.querySelectorAll('button')].find(
    (item) => item.textContent === 'Passt so' && item.getAttribute('aria-label')?.includes('TW-34'),
  );
  expect(recommendation).toBeDefined();
  recommendation.click();
  await vi.waitFor(() => expect(request.mock.calls.some(([, options]) => options.method === 'POST')).toBe(true));
  const [, options] = request.mock.calls.find(([, options]) => options.method === 'POST');
  expect(JSON.parse(options.body)).toMatchObject({ kind: 'recommendation', story: 'TW-34', page: '/orders' });
});

it('keeps the feedback controls hidden for a different scope', () => {
  start('stage-other');
  expect(document.body.textContent).toBe('Ziel');
  expect(request).not.toHaveBeenCalled();
});

it('uses the installed APEX alias for the feedback proxy and keeps the token in the header', async () => {
  const scope = 'twpr-' + 'b'.repeat(32) + '-' + 'c'.repeat(40);
  history.replaceState(null, '', '/ords/f?p=9100#tw-feedback=' + token + '&tw-scope=' + scope);
  start('stage-test', scope.toUpperCase());
  button('Storys hervorheben').click();
  await vi.waitFor(() => expect(request).toHaveBeenCalled());
  const [url, options] = request.mock.calls[0];
  expect(url.pathname).toBe('/__tw/apex/' + scope + '/tw-stories.json');
  expect(options.headers.Authorization).toBe('Bearer ' + token);
  expect(location.hash).toBe('');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Neue Bestellung'));
  document.querySelector('button[aria-label*="TW-34"]').click();
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  const [feedbackUrl, feedbackOptions] = request.mock.calls[1];
  expect(feedbackUrl.pathname).toBe('/__tw/apex/' + scope + '/feedback');
  expect(feedbackOptions.method).toBe('POST');
  expect(feedbackOptions.headers.Authorization).toBe('Bearer ' + token);
});

it('lists the APEX PR story for recommendation even when no marker is visible on the page', async () => {
  document.body.innerHTML = '<main><button>Startseite</button></main>';
  const scope = 'twpr-' + 'b'.repeat(32) + '-' + 'c'.repeat(40);
  history.replaceState(null, '', '/ords/f?p=9100#tw-feedback=' + token + '&tw-scope=' + scope);
  request = vi.fn(async (_url, options) => options.method === 'POST'
    ? { status: 201 } : { ok: true, json: async () => ({ 'TW-34': 'Neue Bestellung' }) });
  vi.stubGlobal('fetch', request);
  start('stage-test', scope.toUpperCase());
  button('Storys hervorheben').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Neue Bestellung'));
  document.querySelector('button[aria-label*="TW-34"]').click();
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(JSON.parse(request.mock.calls[1][1].body)).toMatchObject({ kind: 'recommendation', story: 'TW-34' });
});

it('sends the selected screenshot with the APEX page but omits the session ID', async () => {
  history.replaceState(null, '', '/ords/f?p=123:45:987654321#tw-feedback=' + token + '&tw-scope=stage-test');
  const screenshot = '/9j/2Q==';
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  const track = { getSettings: () => ({ displaySurface: 'browser' }), stop: vi.fn() };
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getDisplayMedia: vi.fn().mockResolvedValue(stream) },
  });
  try {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn() });
    vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue('data:image/jpeg;base64,' + screenshot);
    start();
    button('Vorschau-Feedback').click();
    button('Allgemeine Rückmeldung').click();
    button('Vorschau-Tab aufnehmen').click();
    await vi.waitFor(() => expect(track.stop).toHaveBeenCalled());
    document.querySelector('textarea').value = 'Screenshot zur Seite';
    document.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true }));
    await vi.waitFor(() => expect(request.mock.calls.some(([, options]) => options.method === 'POST')).toBe(true));
    const [, options] = request.mock.calls.find(([, options]) => options.method === 'POST');
    expect(JSON.parse(options.body)).toMatchObject({ page: '/ords/f?p=123:45', screenshot });
  } finally {
    delete navigator.mediaDevices;
  }
});
