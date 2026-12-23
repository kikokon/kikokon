import { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Password } from 'primereact/password';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { ApiTokenInfo, ApiTokenRole, AuthStatus } from '../types';

const MIN_PASSWORD = 8;

const TOKEN_ROLE_OPTIONS: Array<{ label: string; value: ApiTokenRole }> = [
  { label: 'Entwickler (DEVELOPER)', value: 'DEVELOPER' },
  { label: 'Product Owner (PRODUCT_OWNER)', value: 'PRODUCT_OWNER' },
  { label: 'Architekt (ARCHITECT)', value: 'ARCHITECT' },
  { label: 'Betrieb (OPERATOR)', value: 'OPERATOR' },
  { label: 'Security (SECURITY)', value: 'SECURITY' },
  { label: 'Administrator (ADMIN)', value: 'ADMIN' },
];

const roleTagSeverity = (role?: string): 'danger' | 'warning' | 'info' | 'secondary' => {
  switch ((role || '').toUpperCase()) {
    case 'ADMIN':
      return 'danger';
    case 'ARCHITECT':
      return 'warning';
    case 'PRODUCT_OWNER':
      return 'info';
    default:
      return 'secondary';
  }
};

/**
 * Einstellungen zum Schreibschutz der API (7.1): ein- und ausschalten, Schreib-Passwort setzen,
 * Tokens für Skripte und KI-Sitzungen erzeugen und widerrufen.
 */
export function WriteProtectionSettings({ profileLockedReason }: { profileLockedReason?: string } = {}) {
  const notify = useNotify();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [tokens, setTokens] = useState<ApiTokenInfo[]>([]);
  const [password, setPassword] = useState('');
  const [tokenName, setTokenName] = useState('');
  const [tokenRole, setTokenRole] = useState<ApiTokenRole>('DEVELOPER');
  const [created, setCreated] = useState<ApiTokenInfo | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setStatus(await api.getAuthStatus());
      setTokens(await api.listApiTokens());
    } catch {
      // ohne Antwort bleibt der Bereich leer; die übrigen Einstellungen funktionieren weiter
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const run = async (action: () => Promise<unknown>, success: string) => {
    setBusy(true);
    try {
      await action();
      notify.success(success);
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Aktion fehlgeschlagen.');
    } finally {
      setBusy(false);
      void load();
    }
  };

  if (!status) return null;
  const enabled = status.write_protection;
  const strictAuthLocked = Boolean(status.strict_auth || profileLockedReason);
  const lockReasonText = profileLockedReason || 'durch Profil festgelegt';
  const passwordOk = password.length >= MIN_PASSWORD;

  return (
    <Card title="Schreibschutz der API" className="shadow-1" data-testid="write-protection">
      <div className="flex flex-column gap-3 text-sm">
        <div className="flex flex-wrap align-items-center gap-2">
          {strictAuthLocked ? (
            <>
              <Tag value="Pflichtanmeldung aktiv" severity="success" />
              <Tag icon="pi pi-lock" value={lockReasonText} severity="warning" />
            </>
          ) : (
            <Tag value={enabled ? 'eingeschaltet' : 'ausgeschaltet'} severity={enabled ? 'success' : 'secondary'} />
          )}
          {status.authenticated && <Tag value={`angemeldet als ${status.username || 'unbekannt'}`} severity="info" />}
          {status.authenticated && status.role && <Tag value={status.role} severity={roleTagSeverity(status.role)} />}
          {status.authenticated && status.via === 'session' && !strictAuthLocked && (
            <Button type="button" size="small" text label="Abmelden" disabled={busy} onClick={() => void run(() => api.logout(), 'Abgemeldet.')} />
          )}
        </div>
        <p className="m-0 text-600">
          {strictAuthLocked
            ? 'Im aktiven Betriebsprofil gilt Pflichtanmeldung über vertrauten Proxy oder festen API-Token. Der Heimnetz-Schreibschutz lässt sich hier nicht lockern.'
            : 'Ansehen bleibt im Heimnetz ohne Anmeldung möglich. Ist der Schutz eingeschaltet, braucht jede Änderung eine Anmeldung mit dem Schreib-Passwort oder einen Token. Health und die Webhooks der CI bleiben erreichbar.'}
        </p>
        {!strictAuthLocked && status.forced_off && (
          <Message severity="warn" text="Der Schutz ist über die Umgebung abgeschaltet (KIKOKON_WRITE_PROTECTION=off). Solange das gesetzt ist, wirkt der Schalter hier nicht." />
        )}

        {!strictAuthLocked && (
          <div className="flex flex-column gap-2">
            <label htmlFor="write-password" className="font-semibold">
              {status.password_set ? 'Neues Schreib-Passwort (leer = unverändert)' : 'Schreib-Passwort festlegen'}
            </label>
            <Password inputId="write-password" value={password} onChange={(e) => setPassword(e.target.value)} feedback={false} toggleMask inputClassName="w-full" className="w-full" />
            <small className="text-600">Mindestens {MIN_PASSWORD} Zeichen. Ein Passwort für alle; angemeldet wird der im Umschalter gewählte Benutzer.</small>
            <div className="flex flex-wrap gap-2">
              {!enabled ? (
                <Button
                  type="button"
                  size="small"
                  icon="pi pi-lock"
                  label="Schreibschutz einschalten"
                  disabled={busy || (!status.password_set && !passwordOk) || (password.length > 0 && !passwordOk)}
                  onClick={() =>
                    void run(async () => {
                      await api.setWriteProtection({ enabled: true, password: password || undefined });
                      setPassword('');
                    }, 'Schreibschutz eingeschaltet. Du bist in diesem Browser angemeldet.')
                  }
                />
              ) : (
                <>
                  <Button
                    type="button"
                    size="small"
                    outlined
                    label="Passwort ändern"
                    disabled={busy || !passwordOk}
                    onClick={() =>
                      void run(async () => {
                        await api.setWriteProtection({ enabled: true, password });
                        setPassword('');
                      }, 'Schreib-Passwort geändert.')
                    }
                  />
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="danger"
                    icon="pi pi-lock-open"
                    label="Schreibschutz ausschalten"
                    disabled={busy}
                    onClick={() => void run(() => api.setWriteProtection({ enabled: false }), 'Schreibschutz ausgeschaltet.')}
                  />
                </>
              )}
            </div>
          </div>
        )}

        <div className="flex flex-column gap-2">
          <span className="font-semibold">Tokens für Skripte und KI-Sitzungen</span>
          {tokens.length === 0 ? (
            <span className="text-600">Noch keine Tokens.</span>
          ) : (
            <ul className="list-none p-0 m-0 flex flex-column gap-1" aria-label="API-Tokens">
              {tokens.map((t) => (
                <li key={t.id} className="flex flex-wrap align-items-center gap-2">
                  <span className="flex-1 flex flex-wrap align-items-center gap-2">
                    <span>{t.name}</span>
                    <Tag value={t.role || 'ARCHITECT'} severity={roleTagSeverity(t.role || 'ARCHITECT')} />
                    <span className="text-600"> · {t.created_by || 'unbekannt'} · {t.created_at.slice(0, 10)}</span>
                  </span>
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="danger"
                    label="Widerrufen"
                    aria-label={`${t.name} widerrufen`}
                    disabled={busy || strictAuthLocked}
                    onClick={() => void run(() => api.revokeApiToken(t.id), `Token „${t.name}“ widerrufen.`)}
                  />
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap gap-2 align-items-center">
            <InputText
              value={tokenName}
              onChange={(e) => setTokenName(e.target.value)}
              placeholder="Name, z. B. „Claude am Worker“"
              maxLength={80}
              aria-label="Name des neuen Tokens"
              className="flex-1"
              disabled={busy || strictAuthLocked}
            />
            <Dropdown
              value={tokenRole}
              options={TOKEN_ROLE_OPTIONS}
              optionLabel="label"
              optionValue="value"
              onChange={(e) => setTokenRole(e.value as ApiTokenRole)}
              aria-label="Rolle des neuen Tokens"
              data-testid="new-token-role"
              disabled={busy || strictAuthLocked}
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-key"
              label="Token erzeugen"
              disabled={busy || strictAuthLocked || !tokenName.trim()}
              onClick={() =>
                void run(async () => {
                  setCreated(await api.createApiToken(tokenName.trim(), tokenRole));
                  setTokenName('');
                  setTokenRole('DEVELOPER');
                }, 'Token erzeugt.')
              }
            />
          </div>
          {created?.token && (
            <div className="p-2 border-round bg-yellow-50 border-1 border-yellow-200" data-testid="new-token">
              <div className="font-semibold mb-1">
                Token „{created.name}“ ({created.role || 'DEVELOPER'}) – wird nur jetzt angezeigt
              </div>
              <code style={{ wordBreak: 'break-all' }}>{created.token}</code>
              <div className="text-600 mt-1">
                Verwendung: Kopfzeile <code>Authorization: Bearer …</code>. Die Rolle ist fest an den Token gebunden; gespeichert ist nur eine Prüfsumme.
              </div>
              <Button type="button" size="small" text label="Ausblenden" onClick={() => setCreated(null)} />
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}
