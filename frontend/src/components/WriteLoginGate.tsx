import { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { Message } from 'primereact/message';
import { Password } from 'primereact/password';
import { api, setAuthHandler } from '../api/client';
import { useUser } from '../context/UserContext';
import { useTheme } from '../context/ThemeContext';
import { useSettings } from '../context/SettingsContext';
import { brandLogoUrl, brandProductName, DEFAULT_BRAND } from '../utils/branding';

/**
 * Anmeldung für schreibende Aufrufe (7.1): Lehnt der Server eine Änderung mit 401 ab, fragt dieser
 * Dialog nach dem Schreib-Passwort, meldet den gewählten Benutzer an und lässt die Aktion wiederholen.
 */
export function WriteLoginGate() {
  const { currentUser } = useUser();
  const { theme } = useTheme();
  const { settings } = useSettings();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const waiting = useRef<Array<(ok: boolean) => void>>([]);

  useEffect(() => {
    setAuthHandler(
      () =>
        new Promise<boolean>((resolve) => {
          // Mehrere abgelehnte Aufrufe teilen sich einen Dialog
          waiting.current.push(resolve);
          setOpen(true);
        }),
    );
    return () => setAuthHandler(null);
  }, []);

  const finish = (ok: boolean) => {
    const pending = waiting.current;
    waiting.current = [];
    setOpen(false);
    setPassword('');
    setError('');
    pending.forEach((resolve) => resolve(ok));
  };

  const submit = async () => {
    if (!password) return;
    setBusy(true);
    setError('');
    try {
      await api.login({ username: currentUser.username, role: currentUser.role, password });
      finish(true);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Anmeldung fehlgeschlagen.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      header="Anmelden zum Ändern"
      visible={open}
      style={{ width: '420px', maxWidth: '94vw' }}
      modal
      onHide={() => finish(false)}
      footer={
        <div className="flex justify-content-end gap-2">
          <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => finish(false)} />
          <Button type="button" label="Anmelden" disabled={busy || !password} loading={busy} onClick={() => void submit()} />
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
          <img src={brandLogoUrl(settings, theme)} alt={brandProductName(settings)} style={{ width: "210px", maxWidth: "100%" }} />
          <span className="text-600">{DEFAULT_BRAND.claim}</span>
        </div>
        <p className="m-0">
          Ansehen geht ohne Anmeldung. Für Änderungen ist der Schreibschutz eingeschaltet. Du meldest dich als{' '}
          <strong>{currentUser.display_name || currentUser.username}</strong> an; danach wird deine Aktion ausgeführt.
        </p>
        {error && <Message severity="error" text={error} />}
        <label htmlFor="write-login-password" className="font-semibold">
          Schreib-Passwort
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
