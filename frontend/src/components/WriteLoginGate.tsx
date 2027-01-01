import { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Password } from 'primereact/password';
import { api, setAuthHandler } from '../api/client';
import { useUser } from '../context/UserContext';
import { useTheme } from '../context/ThemeContext';
import { useSettings } from '../context/SettingsContext';
import { brandLogoUrl, brandProductName, DEFAULT_BRAND } from '../utils/branding';
import type { AuthStatus, TeamUser } from '../types';

/**
 * Anmeldung für schreibende Aufrufe (7.1 / TW-566): Lehnt der Server eine Änderung mit 401 ab,
 * fragt dieser Dialog nach Benutzername und eigenem Passwort. Die Rolle kommt fest aus dem Konto
 * auf dem Server, nicht aus der Anmeldemaske.
 */
export function WriteLoginGate({ guest, onAuthenticated }: {
  guest?: AuthStatus;
  onAuthenticated?: (status: AuthStatus) => void;
} = {}) {
  const { currentUser, setCurrentUser, refreshUsers, session } = useUser();
  // Bei Anmeldung über den Proxy bestimmt er den Benutzer, ein Passwort hilft dann nicht (TW-797).
  const viaProxy = !guest && session?.via === 'proxy';
  const { theme } = useTheme();
  const { settings } = useSettings();
  const [open, setOpen] = useState(false);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const waiting = useRef<Array<(ok: boolean) => void>>([]);
  const defaultUsernameRef = useRef(currentUser.username);
  defaultUsernameRef.current = currentUser.username;

  useEffect(() => {
    if (guest || viaProxy) return;
    setAuthHandler(
      () =>
        new Promise<boolean>((resolve) => {
          // Mehrere abgelehnte Aufrufe teilen sich einen Dialog
          waiting.current.push(resolve);
          setUsername((prev) => prev || defaultUsernameRef.current || '');
          setOpen(true);
        }),
    );
    return () => {
      setAuthHandler(null);
      waiting.current.forEach((resolve) => resolve(false));
      waiting.current = [];
    };
  }, [guest, viaProxy]);

  const finish = (ok: boolean) => {
    const pending = waiting.current;
    waiting.current = [];
    setOpen(false);
    setPassword('');
    setError('');
    pending.forEach((resolve) => resolve(ok));
  };

  const cleanUsername = username.trim();
  const canSubmit = Boolean(cleanUsername && password && !busy);

  const submit = async () => {
    if (!canSubmit) return;
    setBusy(true);
    setError('');
    try {
      const next = await api.login({ username: cleanUsername, password });
      if (onAuthenticated) {
        onAuthenticated(next);
        return;
      }
      const resolvedUsername = next.username || cleanUsername;
      const resolvedRole = (next.role || 'DEVELOPER') as TeamUser['role'];
      setCurrentUser({
        id: 0,
        username: resolvedUsername,
        display_name: resolvedUsername,
        role: resolvedRole,
        avatar_color: currentUser.avatar_color || '#4b5563',
      });
      refreshUsers();
      finish(true);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Anmeldung fehlgeschlagen.');
    } finally {
      setBusy(false);
    }
  };

  if (viaProxy) return null;
  return (
    <Dialog
      header={guest ? 'Anmeldung' : 'Anmelden zum Ändern'}
      visible={Boolean(guest) || open}
      closable={!guest}
      closeOnEscape={!guest}
      style={{ width: '420px', maxWidth: '94vw' }}
      modal
      onHide={() => finish(false)}
      footer={
        <div className="flex justify-content-end gap-2">
          {!guest && <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => finish(false)} />}
          <Button type="button" label="Anmelden" disabled={!canSubmit} loading={busy} onClick={() => void submit()} />
        </div>
      }
    >
      <form
        className="flex flex-column gap-2 text-sm"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="flex flex-column align-items-center gap-1 mb-2">
          <img
            src={brandLogoUrl(guest ?? settings, theme)}
            alt={brandProductName(guest ?? settings)}
            style={{ width: '210px', maxWidth: '100%' }}
          />
          <span className="text-600">{DEFAULT_BRAND.claim}</span>
        </div>
        <p className="m-0">
          Melde dich mit deinem eigenen Konto an.
        </p>
        {error && <Message severity="error" text={error} />}
        <label htmlFor="write-login-username" className="font-semibold">
          Benutzername
        </label>
        <InputText
          id="write-login-username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          maxLength={150}
          autoComplete="username"
          className="w-full"
        />
        <label htmlFor="write-login-password" className="font-semibold">
          Passwort
        </label>
        <Password
          inputId="write-login-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          feedback={false}
          toggleMask
          autoFocus
          inputClassName="w-full"
          className="w-full"
        />
      </form>
    </Dialog>
  );
}
