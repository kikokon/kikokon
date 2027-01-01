import { render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { setBasePath } from '../utils/basePath.testutil';
import { MarkdownViewer } from './MarkdownViewer';

afterEach(() => setBasePath(''));

it('zeigt gespeicherte Bilder ohne Pfad im Text mit dem Unterpfad an (TW-846)', () => {
  const url = '/api/v1/tasks/attachments/1/file';
  const { unmount } = render(<MarkdownViewer content={`![Bild](${url})`} />);
  expect(screen.getByAltText('Bild')).toHaveAttribute('src', url);
  unmount();
  setBasePath('/org.example.kikokon-t');
  render(<MarkdownViewer content={`![Bild](${url})`} />);
  expect(screen.getByAltText('Bild')).toHaveAttribute('src', `/org.example.kikokon-t${url}`);
});

it('ergänzt den Unterpfad auch bei vollständigen eigenen Adressen, nicht bei Bildern anderer Anwendungen', () => {
  setBasePath('/org.example.kikokon-t');
  const { origin } = window.location;
  for (const [given, shown] of [
    [`${origin}/api/v1/tasks/attachments/1/file?a=1`, '/org.example.kikokon-t/api/v1/tasks/attachments/1/file?a=1'],
    [`${origin}/media/x.svg#teil`, '/org.example.kikokon-t/media/x.svg#teil'],
    [`${origin}/media/x.png`, '/org.example.kikokon-t/media/x.png'],
    [`${origin}/org.example.kikokon-t/media/x.png`, `${origin}/org.example.kikokon-t/media/x.png`],
    [`${origin}/andere/bild.png`, `${origin}/andere/bild.png`],
  ]) {
    const { unmount } = render(<MarkdownViewer content={`![Bild](${given})`} />);
    expect(screen.getByAltText('Bild')).toHaveAttribute('src', shown);
    unmount();
  }
});
