import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

const state = vi.hoisted(() => ({ getGitServerStatus: vi.fn() }));
vi.mock('../../api/client', () => ({ api: { getGitServerStatus: state.getGitServerStatus } }));

import { GitServerNotice } from './GitServerNotice';

const values = [{ name: 'FORGEJO_BASE_URL', is_set: true }, { name: 'FORGEJO_API_TOKEN', is_set: false }];

describe('GitServerNotice', () => {
  beforeEach(() => vi.clearAllMocks());

  it('nennt bei einem Konfigurationsfehler Grund und gesetzte Werte', async () => {
    state.getGitServerStatus.mockResolvedValue({ server: 'forgejo', error: 'FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.', values });
    render(<GitServerNotice />);
    expect((await screen.findByRole('alert')).textContent).toContain('FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.');
    expect(screen.getByText('Git-Server: Forgejo')).toBeTruthy();
    expect(screen.getByText('FORGEJO_BASE_URL: gesetzt')).toBeTruthy();
    expect(screen.getByText('FORGEJO_API_TOKEN: fehlt')).toBeTruthy();
  });

  it('zeigt ohne Fehler keinen Hinweis', async () => {
    state.getGitServerStatus.mockResolvedValue({ server: 'github', error: '', values: [] });
    render(<GitServerNotice />);
    expect(await screen.findByText('Git-Server: GitHub')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('meldet einen unbekannten Server und einen Ladefehler', async () => {
    state.getGitServerStatus.mockResolvedValueOnce({ server: '', error: 'GIT_SERVER hat einen unbekannten Wert.', values: [] });
    const { unmount } = render(<GitServerNotice />);
    expect(await screen.findByText('Git-Server: unbekannt')).toBeTruthy();
    unmount();
    state.getGitServerStatus.mockRejectedValueOnce(new Error('weg'));
    render(<GitServerNotice />);
    expect(await screen.findByText('Der Stand des Git-Servers konnte nicht geladen werden.')).toBeTruthy();
  });
});
