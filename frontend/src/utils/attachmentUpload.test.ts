import { describe, expect, it } from 'vitest';
import { MAX_ATTACHMENT_BYTES, attachmentTooLargeMessage, attachmentUploadErrorMessage } from './attachmentUpload';

describe('attachmentTooLargeMessage', () => {
  it('lässt Dateien bis 10 MB durch', () => {
    expect(attachmentTooLargeMessage(1_500_000)).toBeNull();
    expect(attachmentTooLargeMessage(MAX_ATTACHMENT_BYTES)).toBeNull();
  });

  it('meldet zu große Dateien mit Größe', () => {
    expect(attachmentTooLargeMessage(12 * 1024 * 1024)).toContain('12,0 MB');
  });
});

describe('attachmentUploadErrorMessage', () => {
  it('übersetzt 413 vom Proxy statt die HTML-Seite anzuzeigen', () => {
    const msg = attachmentUploadErrorMessage(413, '<html><body>413 Request Entity Too Large</body></html>');
    expect(msg).toContain('zu groß');
    expect(msg).not.toContain('<html>');
  });

  it('zeigt die Detail-Meldung des Backends', () => {
    expect(attachmentUploadErrorMessage(400, '{"detail":"Es werden aktuell nur Bilddateien unterstützt."}')).toBe(
      'Upload fehlgeschlagen (HTTP 400): Es werden aktuell nur Bilddateien unterstützt.'
    );
  });

  it('verschluckt HTML-Fehlerseiten anderer Statuscodes', () => {
    expect(attachmentUploadErrorMessage(502, '<html>Bad Gateway</html>')).toBe(
      'Upload fehlgeschlagen (HTTP 502): Antwort des Servers war keine gültige API-Antwort.'
    );
  });
});
