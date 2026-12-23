import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { RecordTimestamps } from './RecordTimestamps';

describe('RecordTimestamps', () => {
  it('zeigt Erzeugt und Geändert in Berliner Zeit', () => {
    render(<RecordTimestamps createdAt="2026-12-01T07:00:00Z" updatedAt="2026-07-01T07:00:00Z" />);
    expect(screen.getByText('01.12.2026 08:00')).toBeInTheDocument();
    expect(screen.getByText('01.07.2026 09:00')).toBeInTheDocument();
  });

  it('rendert nichts ohne Zeitstempel', () => {
    const { container } = render(<RecordTimestamps />);
    expect(container).toBeEmptyDOMElement();
  });
});
