/** Größenlimit für Anhänge – muss zum Backend (tasks/router.py: upload_attachment) passen. */
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;

const formatMb = (bytes: number) => `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} MB`;

/** Meldung, wenn eine Datei vorab zu groß ist – sonst null. */
export function attachmentTooLargeMessage(sizeBytes: number | undefined | null): string | null {
  if (!sizeBytes || sizeBytes <= MAX_ATTACHMENT_BYTES) return null;
  return `Anhang ist ${formatMb(sizeBytes)} groß – erlaubt sind höchstens 10 MB. Bitte den Screenshot verkleinern oder als JPG speichern.`;
}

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
    detail = body.trim().startsWith('<') ? 'Antwort des Servers war keine gültige API-Antwort.' : body.trim().slice(0, 200);
  }
  return `Upload fehlgeschlagen (HTTP ${status})${detail ? `: ${detail}` : ''}`;
}
