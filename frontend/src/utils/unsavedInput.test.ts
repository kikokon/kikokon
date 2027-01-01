import { afterEach, expect, it, vi } from 'vitest';
import { hasUnsavedInput, skipBrowserQuestion } from './unsavedInput';

const add = (html: string) => {
  document.body.innerHTML = html;
  return document.querySelector('input, textarea') as HTMLInputElement;
};
const edit = (field: HTMLInputElement, value: string) => {
  field.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
  field.value = value;
};

afterEach(() => { document.body.innerHTML = ''; });

it('erkennt geänderte Textfelder, bis sie geleert oder entfernt sind', () => {
  const field = add('<textarea></textarea>');
  edit(field, '');
  expect(hasUnsavedInput()).toBe(false);
  edit(field, 'Entwurf');
  expect(hasUnsavedInput()).toBe(true);
  field.value = '';
  expect(hasUnsavedInput()).toBe(false);
  field.value = 'Entwurf';
  field.remove();
  expect(hasUnsavedInput()).toBe(false);
});

it.each([['date', '2026-12-31'], ['datetime-local', '2026-12-31T10:00'], ['time', '10:00'], ['tel', '123']])(
  'erkennt geänderte Felder vom Typ %s', (type, value) => {
    edit(add(`<input type="${type}">`), value);
    expect(hasUnsavedInput()).toBe(true);
  },
);

it.each([
  '<span class="p-icon-field"><input type="text"></span>',
  '<form id="settings-form-ki"><input type="text"></form>',
  '<input type="search">',
])('zählt Suchfelder und das Formular der Einstellungen nicht: %s', (html) => {
  edit(add(html), 'neu');
  expect(hasUnsavedInput()).toBe(false);
});

it('fragt Seiten mit eigener Rückfrage und unterdrückt danach nur die nächste Frage des Browsers', () => {
  const page = vi.fn((event: Event) => event.preventDefault());
  window.addEventListener('beforeunload', page);
  const close = () => {
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  expect(hasUnsavedInput()).toBe(true);
  skipBrowserQuestion();
  expect(close()).toBe(false);
  expect(close()).toBe(true);
  window.removeEventListener('beforeunload', page);
});
