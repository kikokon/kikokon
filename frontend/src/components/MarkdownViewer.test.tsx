import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { MarkdownViewer } from './MarkdownViewer';

describe('MarkdownViewer – Bildquellen', () => {
  it.each([
    'https://example.org/tracking.png',
    'http://example.org/tracking.png',
    '//example.org/tracking.png',
    `${window.location.origin}@example.org/tracking.png`,
    `${window.location.protocol}//${window.location.hostname}:9999/tracking.png`,
  ])('bindet das externe Bild %s nur als Link ein', (url) => {
    const { container } = render(<MarkdownViewer content={`![Screenshot](${url})`} />);

    // Ein img-Element (auch mit loading="lazy") könnte ohne Nutzeraktion einen Request auslösen.
    expect(container.querySelector('img')).toBeNull();
    const link = screen.getByRole('link', { name: /externes Bild laden/i });
    expect(link).toHaveAttribute('href', new URL(url, window.location.href).href);
    expect(link).toHaveTextContent('Screenshot');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it.each([
    '/api/v1/tasks/attachments/123/file',
    '/api/v1/design-mockups/123/image',
    `${window.location.origin}/api/v1/tasks/attachments/123/file`,
  ])('zeigt das eigene Bild %s direkt an', (url) => {
    render(<MarkdownViewer content={`![Screenshot](${url})`} />);

    expect(screen.getByRole('img', { name: 'Screenshot' })).toHaveAttribute('src', url);
    expect(screen.queryByRole('link')).toBeNull();
  });

  it.each(['javascript:alert', 'data:text/html;base64,QQ==', 'https://[invalid'])(
    'lässt die ungültige oder nicht unterstützte URL %s als Text stehen', (url) => {
      render(<MarkdownViewer content={`![Screenshot](${url})`} />);
      expect(screen.queryByRole('img')).toBeNull();
      expect(screen.queryByRole('link')).toBeNull();
    },
  );
});

describe('MarkdownViewer – Umbruch und Tabellen', () => {
  it('nutzt break-word am äußeren Kasten und am Inline-Code in Tabellenzellen', () => {
    const content = [
      '| Feld | Pfad |',
      '| --- | --- |',
      '| Beschreibung | `frontend/src/components/sehr_langer_dateipfad.tsx` |',
    ].join('\n');

    const { container, rerender } = render(<MarkdownViewer content={content} />);

    expect(container.firstElementChild).toHaveStyle({ overflowWrap: 'break-word' });

    const table = screen.getByRole('table');
    expect(table.parentElement).toHaveClass('overflow-x-auto');

    const cell = screen.getByText('frontend/src/components/sehr_langer_dateipfad.tsx').closest('td');
    expect(cell).not.toBeNull();
    const inlineCode = cell!.querySelector('code');
    expect(inlineCode).not.toBeNull();
    expect(inlineCode).toHaveStyle({ overflowWrap: 'break-word' });

    rerender(<MarkdownViewer content={content} maxHeight="320px" />);
    expect(container.firstElementChild).toHaveStyle({ overflowWrap: 'break-word', maxHeight: '320px' });
  });
});
