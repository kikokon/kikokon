import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AttachmentPanel } from './AttachmentPanel';

describe('AttachmentPanel – Vorschau vor dem Upload', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('zeigt lokale Dateien mit CSP-kompatiblen data-URLs an', async () => {
    // jsdom stellt die Blob-URL-Methoden des Browsers nicht bereit.
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL() { return 'blob:preview'; }
      static revokeObjectURL() {}
    });
    const file = new File(['image'], 'screenshot.png', { type: 'image/png' });
    render(<AttachmentPanel pendingFiles={[file]} />);

    expect(await screen.findByRole('img', { name: 'screenshot.png' }))
      .toHaveAttribute('src', 'data:image/png;base64,aW1hZ2U=');
  });
});
