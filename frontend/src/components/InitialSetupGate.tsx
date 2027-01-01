import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Password } from 'primereact/password';
import { api } from '../api/client';
import { useUser } from '../context/UserContext';
import { useTheme } from '../context/ThemeContext';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { brandLogoUrl, brandProductName, DEFAULT_BRAND } from '../utils/branding';
import type { AuthStatus } from '../types';

const MIN_PASSWORD = 8;

/**
 * Ersteinrichtung beim ersten Start (TW-565): Solange noch kein Admin-Konto eingerichtet ist,
 * führt dieser Dialog durch das Festlegen von Admin-Name und Passwort (über Proxy/Netz zusätzlich
 * mit dem einmaligen Einrichtungscode aus dem Container-Log). Danach ist der Schreibschutz aktiv.
 */
export function InitialSetupGate({ initialStatus, onAuthenticated }: {
  initialStatus?: AuthStatus;
  onAuthenticated?: (status: AuthStatus) => void;
} = {}) {
  const { setCurrentUser, refreshUsers } = useUser();
  const { theme } = useTheme();
  const { settings } = useSettings();
  const notify = useNotify();
  const [status, setStatus] = useState<AuthStatus | null>(initialStatus ?? null);
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [setupCode, setSetupCode] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (initialStatus) return;
    let active = true;
    api
      .getAuthStatus()
      .then((res) => {
        if (active) setStatus(res);
      })
      .catch(() => null);
    return () => {
      active = false;
    };
  }, [initialStatus]);

  const open = Boolean(status?.setup_required && !status.strict_auth && !status.forced_off);
  const needsCode = Boolean(status?.setup_code_required);
  const cleanUser = username.trim();
  const passwordMismatch = confirmPassword.length > 0 && password !== confirmPassword;
  const canSubmit =
    !busy &&
    cleanUser.length >= 2 &&
    password.length >= MIN_PASSWORD &&
    password === confirmPassword &&
    (!needsCode || setupCode.trim().length > 0);

  const submit = async () => {
    if (!canSubmit) return;
    setBusy(true);
    setError('');
    try {
      const payload: { username: string; password: string; setup_code?: string } = {
        username: cleanUser,
        password,
      };
      if (needsCode) {
        payload.setup_code = setupCode.trim();
      }
      const next = await api.completeInitialSetup(payload);
      if (onAuthenticated) {
        onAuthenticated(next);
        return;
      }
      setStatus(next);
      setPassword('');
      setConfirmPassword('');
      setSetupCode('');
      setCurrentUser({
        id: 0,
        username: next.username || cleanUser,
        display_name: next.username || cleanUser,
        role: 'ADMIN',
        avatar_color: '#4b5563',
      });
      refreshUsers();
      notify.success('Admin-Konto angelegt und Schreibschutz aktiviert.');
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Ersteinrichtung fehlgeschlagen.');
    } finally {
      setBusy(false);
    }
  };

  if (!open) return null;

  return (
    <Dialog
      header="Ersteinrichtung: Admin-Konto anlegen"
      visible={open}
      style={{ width: '460px', maxWidth: '94vw' }}
      modal
      closable={false}
      closeOnEscape={false}
      onHide={() => {}}
      footer={
        <div className="flex justify-content-end gap-2">
          <Button
            type="button"
            icon="pi pi-shield"
            label="Admin-Konto anlegen & Schreibschutz aktivieren"
            disabled={!canSubmit}
            loading={busy}
            onClick={() => void submit()}
          />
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
            src={brandLogoUrl(initialStatus ?? settings, theme)}
            alt={brandProductName(initialStatus ?? settings)}
            style={{ width: '210px', maxWidth: '100%' }}
          />
          <span className="text-600">{DEFAULT_BRAND.claim}</span>
        </div>
        <p className="m-0">
          Willkommen bei KIKokon. Lege für den ersten Start ein Admin-Konto mit Passwort fest. Danach ist der
          Schreibschutz automatisch eingeschaltet; alle Änderungen erfordern eine Anmeldung oder einen API-Token.
        </p>
        {error && <Message severity="error" text={error} />}

        {needsCode && (
          <>
            <label htmlFor="initial-setup-code" className="font-semibold mt-1">
              Einrichtungscode
            </label>
            <InputText
              id="initial-setup-code"
              value={setupCode}
              onChange={(e) => setSetupCode(e.target.value)}
              placeholder="Einmaliger Code aus docker logs kikokon-backend"
              autoComplete="one-time-code"
              className="w-full"
            />
            <small className="text-600">
              Da der Aufruf über Proxy oder Netzwerk erfolgt, wird der einmalige Einrichtungscode aus dem
              Backend-Container-Log benötigt (<code>docker logs kikokon-backend</code>).
            </small>
          </>
        )}

        <label htmlFor="initial-setup-username" className="font-semibold mt-1">
          Admin-Benutzername
        </label>
        <InputText
          id="initial-setup-username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          maxLength={150}
          autoComplete="username"
          className="w-full"
        />

        <label htmlFor="initial-setup-password" className="font-semibold mt-1">
          Admin-Passwort
        </label>
        <Password
          inputId="initial-setup-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          feedback={false}
          toggleMask
          inputClassName="w-full"
          className="w-full"
        />
        <small className="text-600">Mindestens {MIN_PASSWORD} Zeichen.</small>

        <label htmlFor="initial-setup-password-confirm" className="font-semibold mt-1">
          Passwort wiederholen
        </label>
        <Password
          inputId="initial-setup-password-confirm"
          value={confirmPassword}
          onChange={(e) => setConfirmPassword(e.target.value)}
          feedback={false}
          toggleMask
          inputClassName="w-full"
          className="w-full"
        />
        {passwordMismatch && (
          <small className="p-error">Die beiden Passwörter stimmen nicht überein.</small>
        )}
      </form>
    </Dialog>
  );
}
