/** Größenlimit für Anhänge – muss zum Backend (tasks/router.py: upload_attachment) passen. */
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;

const formatMb = (bytes: number) => `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} MB`;

/** Meldung, wenn eine Datei vorab zu groß ist – sonst null. */
export function attachmentTooLargeMessage(sizeBytes: number | undefined | null): string | null {
  if (!sizeBytes || sizeBytes <= MAX_ATTACHMENT_BYTES) return null;
  return `Anhang ist ${formatMb(sizeBytes)} groß – erlaubt sind höchstens 10 MB. Bitte den Screenshot verkleinern oder als JPG speichern.`;
}

const unclearErrors = new WeakSet<object>();

/**
 * Merkt sich an einem Fehler, dass der Server das Bild trotzdem gespeichert haben kann: keine Antwort, eine unlesbare oder eine ab 500.
 * Eine Absage mit 4xx kommt vor dem Speichern.
 */
export function noteUploadStatus(error: unknown, status: number | undefined): void {
  if (typeof error === 'object' && error !== null && (status === undefined || status < 400 || status >= 500)) unclearErrors.add(error);
}

export const isUnclearUpload = (error: unknown): boolean => typeof error === 'object' && error !== null && unclearErrors.has(error);

/** Verständliche Fehlermeldung für einen fehlgeschlagenen Upload (statt roher HTML-Seite). */
export function attachmentUploadErrorMessage(status: number, body: string): string {
  if (status === 413) {
    return 'Anhang zu groß für den Server (HTTP 413). Erlaubt sind höchstens 10 MB.';
  }
  let detail = '';
  try {
    const parsed = JSON.parse(body);
    detail = typeof parsed?.detail === 'string' ? parsed.detail : '';
  } catch {
    // keine JSON-Antwort (z. B. HTML-Fehlerseite eines Proxys)
  }
  if (!detail) {
    detail = body.trim().startsWith('<') ? 'Antwort des Servers war keine gültige API-Antwort.' : body.trim().slice(0, 400);
  }
  return `Upload fehlgeschlagen (HTTP ${status})${detail ? `: ${detail}` : ''}`;
}
