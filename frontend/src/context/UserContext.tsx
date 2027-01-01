import { readStored, STORAGE_KEYS } from '../utils/legacyNames';
import React, { createContext, useContext, useState, useEffect } from 'react';
import { AuthStatus, TeamUser } from '../types';
import { api } from '../api/client';
import { appLocalStorage } from '../utils/appStorage';

interface UserContextType {
  session?: AuthStatus;
  currentUser: TeamUser;
  users: TeamUser[];
  setCurrentUser: (user: TeamUser) => void;
  refreshUsers: () => void;
}

export const DEFAULT_USERS: TeamUser[] = [
  {
    id: 1,
    username: 'product_owner',
    display_name: 'Product Owner',
    role: 'PRODUCT_OWNER',
    avatar_color: '#0d9488',
  },
  {
    id: 2,
    username: 'architekt',
    display_name: 'Architektur',
    role: 'ARCHITECT',
    avatar_color: '#dc2626',
  },
  {
    id: 3,
    username: 'lead_dev',
    display_name: 'Entwicklung',
    role: 'DEVELOPER',
    avatar_color: '#16a34a',
  },
  {
    id: 4,
    username: 'admin',
    display_name: 'Administrator',
    role: 'ADMIN',
    avatar_color: '#4b5563',
  },
  {
    id: 5,
    username: 'operator',
    display_name: 'Infrastruktur / Betrieb',
    role: 'OPERATOR',
    avatar_color: '#d97706',
  },
  {
    id: 6,
    username: 'security',
    display_name: 'Security / Schwachstellen',
    role: 'SECURITY',
    avatar_color: '#9333ea',
  },
];

const DEFAULT_USER: TeamUser = DEFAULT_USERS[0];

const UserContext = createContext<UserContextType>({
  currentUser: DEFAULT_USER,
  users: DEFAULT_USERS,
  setCurrentUser: () => {},
  refreshUsers: () => {},
});

export const UserProvider: React.FC<{ children: React.ReactNode; session?: AuthStatus }> = ({ children, session }) => {
  const [currentUser, setCurrentUserState] = useState<TeamUser>(() => {
    if (session) {
      return {
        id: 0,
        username: session.username,
        display_name: session.display_name || session.username,
        role: (session.role || 'DEVELOPER') as TeamUser['role'],
        avatar_color: '#4b5563',
      };
    }
    const saved = readStored(STORAGE_KEYS.currentUser);
    return saved ? JSON.parse(saved) : DEFAULT_USER;
  });
  const [users, setUsers] = useState<TeamUser[]>(DEFAULT_USERS);

  const refreshUsers = () => {
    api
      .getTeamUsers()
      .then((data) => {
        if (data && data.length > 0) {
          // Merge API-Users mit neutralen Demo-Rollen (DB-Profile überschreiben gleichnamige Standardrollen)
          const merged = [...DEFAULT_USERS];
          data.forEach((u) => {
            const idx = merged.findIndex((m) => m.username === u.username);
            if (idx >= 0) {
              merged[idx] = u;
            } else {
              merged.push(u);
            }
          });
          setUsers(merged);
          const found = merged.find((u) => u.username === currentUser.username);
          if (found) setCurrentUserState(session ? { ...found, role: currentUser.role, display_name: session.display_name || found.display_name } : found);
        }
      })
      .catch(() => null);
  };

  useEffect(() => {
    refreshUsers();
  }, []);

  const setCurrentUser = (user: TeamUser) => {
    setCurrentUserState(user);
    appLocalStorage.setItem(STORAGE_KEYS.currentUser, JSON.stringify(user));
  };

  return (
    <UserContext.Provider value={{ currentUser, users, setCurrentUser, refreshUsers, session }}>
      {children}
    </UserContext.Provider>
  );
};

export const useUser = () => useContext(UserContext);
