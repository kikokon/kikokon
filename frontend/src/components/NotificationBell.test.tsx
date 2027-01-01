import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';

const apiMock = vi.hoisted(() => ({
  getNotifications: vi.fn(() => Promise.resolve([])),
  markNotificationRead: vi.fn(),
  markAllNotificationsRead: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: { id: 1, username: 'po', display_name: 'PO', role: 'PRODUCT_OWNER' } }),
}));

import { NotificationBell } from './NotificationBell';

describe('NotificationBell (TW-561)', () => {
  it('der Glocken-Knopf hat einen zugänglichen Namen', async () => {
    render(
      <PrimeReactProvider>
        <NotificationBell />
      </PrimeReactProvider>,
    );
    const bell = await screen.findByRole('button', { name: 'Benachrichtigungen' });
    expect(bell).toHaveClass('p-button-icon-only');
  });

  it('der Glocken-Knopf bekommt mobil eine 44×44-px-Trefferfläche (TW-562)', async () => {
    render(
      <PrimeReactProvider>
        <NotificationBell />
      </PrimeReactProvider>,
    );
    const bell = await screen.findByRole('button', { name: 'Benachrichtigungen' });
    expect(bell).toHaveClass('tw-icon-btn', 'tw-touch-target');
  });
});
