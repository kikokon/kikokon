type Field = HTMLInputElement | HTMLTextAreaElement;

const FIELDS = ['textarea', 'input:not([type])', ...[
  'text', 'number', 'email', 'url', 'password', 'tel', 'date', 'datetime-local', 'time',
].map((type) => `input[type="${type}"]`)].join(', ');
/** Suchfelder enthalten keine Arbeit. Das Formular der Einstellungen meldet ungespeicherte Änderungen selbst (useLeaveGuard). */
const IGNORED = '.p-icon-field, [role="search"], form[id^="settings-form-"]';

// Wert beim ersten Betreten eines Felds. Nur so fallen auch Entwürfe auf Seiten ohne eigene Rückfrage auf.
// Auswahllisten und Kontrollkästchen zählen nicht: Sie sind oft Filter oder speichern sofort.
const initialValues = new Map<Field, string>();
document.addEventListener('focusin', ({ target }) => {
  for (const field of initialValues.keys()) if (!field.isConnected) initialValues.delete(field);
  if (!(target instanceof HTMLElement) || !target.matches(FIELDS) || target.closest(IGNORED)) return;
  const field = target as Field;
  if (!initialValues.has(field)) initialValues.set(field, field.value);
});

/** Gibt es Eingaben, die beim Verlassen der Anwendung verloren gehen könnten? Bei Text, Zahl und Datum im Zweifel ja. */
export function hasUnsavedInput(): boolean {
  // Seiten mit eigener Rückfrage (Einstellungen, Whiteboard) melden sich wie beim Schließen des Tabs.
  const question = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(question);
  if (question.defaultPrevented) return true;
  return [...initialValues].some(([field, value]) => field.isConnected && field.value !== value);
}

/** Nach der eigenen Rückfrage soll der Browser nicht noch einmal fragen. Gilt nur für das nächste Verlassen. */
export function skipBrowserQuestion(): void {
  window.addEventListener('beforeunload', (event) => event.stopImmediatePropagation(), { capture: true, once: true });
}
