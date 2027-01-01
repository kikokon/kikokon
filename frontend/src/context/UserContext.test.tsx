import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_USERS, UserProvider, useUser } from './UserContext';
import { api } from '../api/client';
import { findPrivate } from '../utils/privatePatterns';

vi.mock('../api/client', () => ({
  api: {
    getTeamUsers: vi.fn(),
  },
}));

// Landes- und Personennamen prüft zusätzlich findPrivate (TW-439).
const FORBIDDEN_USER_PATTERN = /leitner|steiner|kerschbaumer/i;

function UserProbe() {
  const { currentUser, users } = useUser();
  return (
    <div>
      <span data-testid="current">{currentUser.username}</span>
      <ul>
        {users.map((u) => (
          <li key={u.username}>
            {u.username}:{u.display_name}:{u.role}
          </li>
        ))}
      </ul>
    </div>
  );
}

describe('UserContext (TW-428)', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
  });

  it('enthält in DEFAULT_USERS ausschließlich neutrale Demo-Rollen ohne Landes- oder Personennamen', () => {
    const roles = new Set(DEFAULT_USERS.map((u) => u.role));
    expect(roles).toEqual(
      new Set(['PRODUCT_OWNER', 'ARCHITECT', 'DEVELOPER', 'ADMIN', 'OPERATOR', 'SECURITY']),
    );

    for (const user of DEFAULT_USERS) {
      expect(user.username).not.toMatch(FORBIDDEN_USER_PATTERN);
      expect(user.display_name).not.toMatch(FORBIDDEN_USER_PATTERN);
      expect(findPrivate(`${user.username} ${user.display_name}`)).toEqual([]);
    }
  });

  it('übernimmt Benutzerprofile aus der API und ergänzt bzw. aktualisiert Standardrollen', async () => {
    vi.mocked(api.getTeamUsers).mockResolvedValue([
      {
        id: 10,
        username: 'architekt',
        display_name: 'Architektur-Team',
        role: 'ARCHITECT',
        avatar_color: '#111111',
      },
      {
        id: 11,
        username: 'team_po',
        display_name: 'Fachbereichs-PO',
        role: 'PRODUCT_OWNER',
        avatar_color: '#222222',
      },
    ]);

    render(
      <UserProvider>
        <UserProbe />
      </UserProvider>,
    );

    expect(screen.getByTestId('current')).toHaveTextContent('product_owner');
    await waitFor(() => {
      expect(screen.getByText('architekt:Architektur-Team:ARCHITECT')).toBeInTheDocument();
      expect(screen.getByText('team_po:Fachbereichs-PO:PRODUCT_OWNER')).toBeInTheDocument();
    });
  });
});
