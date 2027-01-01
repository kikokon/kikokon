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
import type { AccountInfo, ApiTokenInfo, ApiTokenRole, AuthStatus } from '../types';

const MIN_PASSWORD = 8;

const ROLE_OPTIONS: Array<{ label: string; value: ApiTokenRole }> = [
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
 * Einstellungen zum Schreibschutz der API, zur Kontenverwaltung (nur ADMIN) und zu API-Tokens (7.1 / TW-566).
 */
export function WriteProtectionSettings({ profileLockedReason }: { profileLockedReason?: string } = {}) {
  const notify = useNotify();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [tokens, setTokens] = useState<ApiTokenInfo[]>([]);
  const [accounts, setAccounts] = useState<AccountInfo[]>([]);
  const [tokenName, setTokenName] = useState('');
  const [tokenRole, setTokenRole] = useState<ApiTokenRole>('DEVELOPER');
  const [created, setCreated] = useState<ApiTokenInfo | null>(null);
  const [newUsername, setNewUsername] = useState('');
  const [newDisplayName, setNewDisplayName] = useState('');
  const [newRole, setNewRole] = useState<ApiTokenRole>('DEVELOPER');
  const [newPassword, setNewPassword] = useState('');
  const [passwordTargetId, setPasswordTargetId] = useState<number | null>(null);
  const [resetPassword, setResetPassword] = useState('');
  const [subjectTargetId, setSubjectTargetId] = useState<number | null>(null);
  const [subject, setSubject] = useState('');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const nextStatus = await api.getAuthStatus();
      setStatus(nextStatus);
      if (nextStatus.authenticated && (nextStatus.role || '').toUpperCase() === 'ADMIN') {
        const nextTokens = await api.listApiTokens().catch(() => [] as ApiTokenInfo[]);
        setTokens(nextTokens);
        const nextAccounts = await api.listAccounts().catch(() => [] as AccountInfo[]);
        setAccounts(nextAccounts);
      } else {
        setTokens([]);
        setAccounts([]);
      }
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
  const isAdmin = Boolean(status.authenticated && (status.role || '').toUpperCase() === 'ADMIN');
  const canToggleProtection = isAdmin || (!status.password_set && !status.authenticated);
  const canManageTokens = isAdmin;
  const canCreateAccount =
    !busy && newUsername.trim().length >= 2 && newPassword.length >= MIN_PASSWORD;

  return (
    <div className="flex flex-column gap-3">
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
              <Button
                type="button"
                size="small"
                text
                label="Abmelden"
                disabled={busy}
                onClick={() => void run(() => api.logout(), 'Abgemeldet.')}
              />
            )}
          </div>
          <p className="m-0 text-600">
            {strictAuthLocked
              ? 'Im aktiven Betriebsprofil gilt Pflichtanmeldung über vertrauten Proxy oder festen API-Token. Der Heimnetz-Schreibschutz lässt sich hier nicht lockern.'
              : 'Zum Lesen brauchst du immer eine Anmeldung oder einen API-Token. Bei aktivem Schreibschutz gilt das auch für Änderungen. Health und die geschützten Webhooks der CI bleiben erreichbar.'}
          </p>
          {!strictAuthLocked && status.forced_off && (
            <Message
              severity="warn"
              text="Der Schutz ist über die Umgebung abgeschaltet (KIKOKON_WRITE_PROTECTION=off). Solange das gesetzt ist, wirkt der Schalter hier nicht."
            />
          )}

          {!strictAuthLocked && canToggleProtection && (
            <div className="flex flex-column gap-2">
              {!status.password_set && (
                <small className="text-600">
                  Zum Einschalten muss zuerst ein aktives Admin-Konto mit Passwort eingerichtet sein.
                </small>
              )}
              <div className="flex flex-wrap gap-2">
                {!enabled ? (
                  <Button
                    type="button"
                    size="small"
                    icon="pi pi-lock"
                    label="Schreibschutz einschalten"
                    disabled={busy || !status.password_set}
                    onClick={() =>
                      void run(
                        () => api.setWriteProtection({ enabled: true }),
                        'Schreibschutz eingeschaltet.',
                      )
                    }
                  />
                ) : (
                  <Button
                    type="button"
                    size="small"
                    outlined
                    severity="danger"
                    icon="pi pi-lock-open"
                    label="Schreibschutz ausschalten"
                    disabled={busy}
                    onClick={() =>
                      void run(() => api.setWriteProtection({ enabled: false }), 'Schreibschutz ausgeschaltet.')
                    }
                  />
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
                    {canManageTokens && (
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
                    )}
                  </li>
                ))}
              </ul>
            )}
            {canManageTokens ? (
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
                  options={ROLE_OPTIONS}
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
            ) : (
              <small className="text-600">
                API-Tokens anlegen oder widerrufen darf nur ein angemeldetes Administrator-Konto (ADMIN).
              </small>
            )}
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

      <Card title="Benutzerkonten" className="shadow-1" data-testid="account-management">
        <div className="flex flex-column gap-3 text-sm">
          {!isAdmin ? (
            <p className="m-0 text-600">
              Benutzerkonten können nur von einem angemeldeten Administrator (ADMIN) eingesehen, angelegt, geändert oder
              gesperrt werden.
            </p>
          ) : (
            <>
              <p className="m-0 text-600">
                Jedes Konto hat ein eigenes gehashtes Passwort und eine feste Rolle. Die Rolle kommt bei der Anmeldung
                ausschließlich aus dem Konto. Das letzte aktive Admin-Konto ist gegen Sperren und Herabstufen geschützt.
              </p>

              {accounts.length === 0 ? (
                <span className="text-600">Keine Benutzerkonten vorhanden.</span>
              ) : (
                <ul className="list-none p-0 m-0 flex flex-column gap-2" aria-label="Benutzerkonten">
                  {accounts.map((acc) => (
                    <li
                      key={acc.id}
                      className="flex flex-column gap-2 p-2 border-round border-1 surface-border"
                    >
                      <div className="flex flex-wrap align-items-center gap-2">
                        <div className="flex-1 flex flex-wrap align-items-center gap-2" style={{ minWidth: '180px' }}>
                          <span className="font-semibold">{acc.username}</span>
                          {acc.display_name && acc.display_name !== acc.username && (
                            <span className="text-600">({acc.display_name})</span>
                          )}
                          <Tag value={acc.is_active ? 'aktiv' : 'gesperrt'} severity={acc.is_active ? 'success' : 'danger'} />
                          {acc.email && <span className="text-600">{acc.email}</span>}
                          {acc.proxy_subject && <Tag value="mit Anmeldung verknüpft" severity="info" />}
                          {!acc.has_password && <Tag value="kein Passwort" severity="warning" />}
                        </div>
                        <Dropdown
                          value={acc.role}
                          options={ROLE_OPTIONS}
                          optionLabel="label"
                          optionValue="value"
                          disabled={busy}
                          aria-label={`Rolle für ${acc.username}`}
                          data-testid={`account-role-${acc.id}`}
                          onChange={(e) => {
                            const nextRole = e.value as ApiTokenRole;
                            if (nextRole !== acc.role) {
                              void run(
                                () => api.updateAccount(acc.id, { role: nextRole }),
                                `Rolle von „${acc.username}“ auf ${nextRole} geändert.`,
                              );
                            }
                          }}
                        />
                        <Button
                          type="button"
                          size="small"
                          text
                          label="Passwort"
                          aria-label={`Passwort für ${acc.username} setzen`}
                          disabled={busy}
                          onClick={() => {
                            setPasswordTargetId(passwordTargetId === acc.id ? null : acc.id);
                            setResetPassword('');
                          }}
                        />
                        {acc.proxy_subject !== undefined && (
                          <Button
                            type="button"
                            size="small"
                            text
                            label="Kennung"
                            aria-label={`Kennung für ${acc.username} ändern`}
                            disabled={busy}
                            onClick={() => {
                              setSubjectTargetId(subjectTargetId === acc.id ? null : acc.id);
                              setSubject(acc.proxy_subject || '');
                            }}
                          />
                        )}
                        <Button
                          type="button"
                          size="small"
                          outlined
                          severity={acc.is_active ? 'danger' : 'success'}
                          label={acc.is_active ? 'Sperren' : 'Entsperren'}
                          aria-label={acc.is_active ? `${acc.username} sperren` : `${acc.username} entsperren`}
                          disabled={busy}
                          onClick={() =>
                            void run(
                              () => api.updateAccount(acc.id, { is_active: !acc.is_active }),
                              acc.is_active ? `Konto „${acc.username}“ gesperrt.` : `Konto „${acc.username}“ entsperrt.`,
                            )
                          }
                        />
                      </div>
                      {subjectTargetId === acc.id && (
                        <div className="flex flex-column gap-1 pt-1">
                          <label htmlFor={`account-subject-${acc.id}`} className="text-xs font-semibold">
                            Kennung aus der Anmeldung über den Proxy
                          </label>
                          <div className="flex flex-wrap align-items-center gap-2">
                            <InputText
                              id={`account-subject-${acc.id}`}
                              value={subject}
                              onChange={(e) => setSubject(e.target.value)}
                              maxLength={255}
                              placeholder="z. B. die Benutzer-ID im Anmeldedienst"
                              className="flex-1"
                            />
                            <Button
                              type="button"
                              size="small"
                              label="Kennung speichern"
                              disabled={busy || subject.trim() === acc.proxy_subject}
                              onClick={() =>
                                void run(async () => {
                                  await api.updateAccount(acc.id, { proxy_subject: subject.trim() });
                                  setSubjectTargetId(null);
                                }, subject.trim() ? `Konto „${acc.username}“ verknüpft.` : `Verknüpfung von „${acc.username}“ gelöst.`)
                              }
                            />
                          </div>
                          <span className="text-600 text-xs">Nur wer sich mit dieser Kennung anmeldet, kommt in das Konto. Leer löst die Verknüpfung.</span>
                        </div>
                      )}
                      {passwordTargetId === acc.id && (
                        <div className="flex flex-wrap align-items-center gap-2 pt-1">
                          <Password
                            inputId={`account-reset-pw-${acc.id}`}
                            value={resetPassword}
                            onChange={(e) => setResetPassword(e.target.value)}
                            placeholder={`Neues Passwort (mind. ${MIN_PASSWORD} Zeichen)`}
                            feedback={false}
                            toggleMask
                            className="flex-1"
                            inputClassName="w-full"
                          />
                          <Button
                            type="button"
                            size="small"
                            label="Passwort speichern"
                            disabled={busy || resetPassword.length < MIN_PASSWORD}
                            onClick={() =>
                              void run(async () => {
                                await api.updateAccount(acc.id, { password: resetPassword });
                                setPasswordTargetId(null);
                                setResetPassword('');
                              }, `Passwort für „${acc.username}“ aktualisiert.`)
                            }
                          />
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              )}

              <div className="flex flex-column gap-2 pt-2 border-top-1 surface-border">
                <span className="font-semibold">Neues Konto anlegen</span>
                <div className="flex flex-wrap gap-2 align-items-end">
                  <div className="flex flex-column gap-1" style={{ minWidth: '150px', flex: '1 1 150px' }}>
                    <label htmlFor="new-account-username" className="text-xs font-semibold">
                      Benutzername
                    </label>
                    <InputText
                      id="new-account-username"
                      value={newUsername}
                      onChange={(e) => setNewUsername(e.target.value)}
                      maxLength={150}
                      placeholder="z. B. po-team"
                      disabled={busy}
                    />
                  </div>
                  <div className="flex flex-column gap-1" style={{ minWidth: '150px', flex: '1 1 150px' }}>
                    <label htmlFor="new-account-display-name" className="text-xs font-semibold">
                      Anzeigename (optional)
                    </label>
                    <InputText
                      id="new-account-display-name"
                      value={newDisplayName}
                      onChange={(e) => setNewDisplayName(e.target.value)}
                      maxLength={150}
                      placeholder="z. B. Product Owner"
                      disabled={busy}
                    />
                  </div>
                  <div className="flex flex-column gap-1" style={{ minWidth: '190px' }}>
                    <label htmlFor="new-account-role" className="text-xs font-semibold">
                      Rolle
                    </label>
                    <Dropdown
                      inputId="new-account-role"
                      value={newRole}
                      options={ROLE_OPTIONS}
                      optionLabel="label"
                      optionValue="value"
                      onChange={(e) => setNewRole(e.value as ApiTokenRole)}
                      data-testid="new-account-role"
                      disabled={busy}
                    />
                  </div>
                  <div className="flex flex-column gap-1" style={{ minWidth: '180px', flex: '1 1 180px' }}>
                    <label htmlFor="new-account-password" className="text-xs font-semibold">
                      Passwort (mind. {MIN_PASSWORD} Zeichen)
                    </label>
                    <Password
                      inputId="new-account-password"
                      value={newPassword}
                      onChange={(e) => setNewPassword(e.target.value)}
                      feedback={false}
                      toggleMask
                      inputClassName="w-full"
                      className="w-full"
                      disabled={busy}
                    />
                  </div>
                  <Button
                    type="button"
                    size="small"
                    icon="pi pi-user-plus"
                    label="Konto anlegen"
                    disabled={!canCreateAccount}
                    onClick={() =>
                      void run(async () => {
                        await api.createAccount({
                          username: newUsername.trim(),
                          display_name: newDisplayName.trim(),
                          role: newRole,
                          password: newPassword,
                        });
                        setNewUsername('');
                        setNewDisplayName('');
                        setNewRole('DEVELOPER');
                        setNewPassword('');
                      }, `Benutzerkonto „${newUsername.trim()}“ angelegt.`)
                    }
                  />
                </div>
              </div>
            </>
          )}
        </div>
      </Card>
    </div>
  );
}
