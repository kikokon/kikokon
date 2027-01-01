import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

vi.mock('../components/RunIncidentNotice', () => ({
  TaskIncidentNotices: () => <div data-testid="incident-notices" />,
}));

import { IncidentsPage } from './IncidentsPage';

describe('IncidentsPage Touch-Ziele (TW-586)', () => {
  it('versieht den Posteingang-Link mit tw-touch-target und inline-flex', () => {
    render(
      <MemoryRouter>
        <IncidentsPage />
      </MemoryRouter>
    );

    const link = screen.getByRole('link', { name: 'Posteingang' });
    expect(link).toHaveAttribute('href', '/inbox');
    expect(link).toHaveClass('tw-touch-target', 'inline-flex');
  });
});
