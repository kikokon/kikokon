import React, { useEffect, useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { Password } from 'primereact/password';
import { Button } from 'primereact/button';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { ApexJobPanel } from './ApexJobPanel';
import { ContainerStagePanel } from './ContainerStagePanel';
import { ApexStageStatus, DeployKind, ProjectStage, ProjectStageIn } from '../types';
import { canManageCredentials, canManageWorkerCommands, isSteeringRole } from '../utils/permissions';

const DEPLOY_KIND_OPTIONS: Array<{ label: string; value: DeployKind }> = [
  { label: 'Docker-Image (bisheriger Weg)', value: 'docker' },
  { label: 'Oracle APEX (SQLcl über den Worker)', value: 'apex' },
  { label: 'Container per Digest (Docker/Podman über SSH)', value: 'container' },
];

interface ApexForm {
  deploy_kind: DeployKind;
  apex_tns_alias: string;
  apex_db_user: string;
  apex_workspace: string;
  apex_app_id: string;
  apex_parsing_schema: string;
  apex_source_dir: string;
}

const formFromStage = (stage: ProjectStage): ApexForm => ({
  deploy_kind: stage.deploy_kind ?? 'docker',
  apex_tns_alias: stage.apex_tns_alias ?? '',
  apex_db_user: stage.apex_db_user ?? '',
  apex_workspace: stage.apex_workspace ?? '',
  apex_app_id: stage.apex_app_id ? String(stage.apex_app_id) : '',
  apex_parsing_schema: stage.apex_parsing_schema ?? '',
  apex_source_dir: stage.apex_source_dir || 'apex',
});

interface Props {
  stage: ProjectStage | null;
  onClose: () => void;
  /** Speichert die Stage über den passenden Endpunkt (Projekt- oder Anwendungs-Stage). */
  onSave: (stage: ProjectStage, payload: ProjectStageIn) => Promise<unknown>;
  onSaved: () => void;
}

/** Deploy-Art einer Stage und – für APEX bzw. Container (TW-205) – Verbindungsangaben samt verschlüsselter Zugangsdaten (TW-177). */
export const StageDeployKindDialog: React.FC<Props> = ({ stage, onClose, onSave, onSaved }) => {
  const notify = useNotify();
  const { currentUser } = useUser();
  const allowEditStage = isSteeringRole(currentUser.role);
  const allowCredentials = canManageCredentials(currentUser.role);
  const allowWorkerCommands = canManageWorkerCommands(currentUser.role);
  const [form, setForm] = useState<ApexForm | null>(null);
  const [status, setStatus] = useState<ApexStageStatus | null>(null);
  const [dbPassword, setDbPassword] = useState('');
  const [walletPassword, setWalletPassword] = useState('');
  const [testUser, setTestUser] = useState('');
  const [testPassword, setTestPassword] = useState('');
  const [wallet, setWallet] = useState<File | null>(null);
  const [fileInputKey, setFileInputKey] = useState(0);
  const [saving, setSaving] = useState(false);
  const [savingCredentials, setSavingCredentials] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    if (!stage) return;
    setForm(formFromStage(stage));
    setDbPassword('');
    setWalletPassword('');
    setWallet(null);
    setStatus(null);
    setConfirmDelete(false);
    api.getApexStage(stage.id).then(setStatus).catch(() => setStatus(null));
  }, [stage]);

  if (!stage || !form) return null;
  const isApex = form.deploy_kind === 'apex';
  const set = (patch: Partial<ApexForm>) => setForm({ ...form, ...patch });

  const handleSave = async () => {
    const appId = form.apex_app_id.trim();
    if (appId && !/^\d+$/.test(appId)) {
      notify.warn('Die App-ID ist eine Zahl (z. B. 100).', 'APEX');
      return;
    }
    setSaving(true);
    try {
      await onSave(stage, {
        name: stage.name,
        ...(allowWorkerCommands
          ? {
              deploy_kind: form.deploy_kind,
              apex_source_dir: form.apex_source_dir.trim() || 'apex',
            }
          : {}),
        apex_tns_alias: form.apex_tns_alias.trim(),
        apex_db_user: form.apex_db_user.trim(),
        apex_workspace: form.apex_workspace.trim(),
        apex_app_id: appId ? Number(appId) : 0,
        apex_parsing_schema: form.apex_parsing_schema.trim(),
      });
      notify.success(`Stage „${stage.name}“ gespeichert.`, 'Deploy-Art');
      onSaved();
      onClose();
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Speichern fehlgeschlagen.', 'Deploy-Art');
    } finally {
      setSaving(false);
    }
  };

  const handleSaveCredentials = async () => {
    if (!dbPassword && !walletPassword && !wallet && !testUser.trim() && !testPassword) {
      notify.warn('Bitte Passwort und/oder Wallet-ZIP angeben.', 'Zugangsdaten');
      return;
    }
    setSavingCredentials(true);
    try {
      const res = await api.setApexCredentials(stage.id, {
        dbPassword, walletPassword, wallet, testUser: testUser.trim(), testPassword,
      });
      setStatus(res);
      setDbPassword('');
      setWalletPassword('');
      setTestUser('');
      setTestPassword('');
      setWallet(null);
      setFileInputKey((k) => k + 1);
      if (res.wallet_aliases.length && !res.wallet_aliases.includes(form.apex_tns_alias)) {
        const preferred = res.wallet_aliases.find((a) => a.endsWith('_low')) ?? res.wallet_aliases[0];
        set({ apex_tns_alias: preferred });
      }
      notify.success('Zugangsdaten verschlüsselt gespeichert.', 'Zugangsdaten');
      onSaved();
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Zugangsdaten konnten nicht gespeichert werden.', 'Zugangsdaten');
    } finally {
      setSavingCredentials(false);
    }
  };

  const handleDeleteCredentials = async () => {
    setConfirmDelete(false);
    try {
      setStatus(await api.deleteApexCredentials(stage.id));
      notify.success('Zugangsdaten gelöscht.', 'Zugangsdaten');
      onSaved();
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Löschen fehlgeschlagen.', 'Zugangsdaten');
    }
  };

  const aliasOptions = (status?.wallet_aliases ?? []).map((a) => ({ label: a, value: a }));
  const flag = (ok: boolean | undefined, label: string) => (
    <Tag value={`${label} ${ok ? '✓' : '–'}`} severity={ok ? 'success' : 'secondary'} className="text-xs" />
  );

  return (
    <Dialog
      header={`Deploy-Art: ${stage.name}`}
      visible
      onHide={onClose}
      style={{ width: form.deploy_kind === 'container' ? '760px' : '560px', maxWidth: '95vw' }}
      footer={
        <div className="flex justify-content-end gap-2">
          <Button label="Abbrechen" icon="pi pi-times" text onClick={onClose} />
          {allowEditStage && (
            <Button label="Speichern" icon="pi pi-check" loading={saving} onClick={() => void handleSave()} />
          )}
        </div>
      }
    >
      <div className="flex flex-column gap-3">
        <div>
          <label htmlFor="deploy-kind" className="block text-sm font-semibold mb-1">Deploy-Art</label>
          <Dropdown
            inputId="deploy-kind"
            className="w-full"
            options={DEPLOY_KIND_OPTIONS}
            optionValue="value"
            disabled={!allowWorkerCommands}
            value={form.deploy_kind}
            onChange={(e) => set({ deploy_kind: e.value })}
          />
          {!allowWorkerCommands && (
            <small className="text-500 block mt-1">Nur Administratoren (ADMIN) dürfen Deploy-Art und APEX-Prüfpfad ändern.</small>
          )}
        </div>

        {form.deploy_kind === 'container' && (
          stage.deploy_kind === 'container' ? (
            <ContainerStagePanel stageId={stage.id} />
          ) : (
            <Message severity="info" text="Erst „Speichern“, dann den Dialog erneut öffnen: danach lassen sich Host, Laufzeit, Health und Secrets der Container-Stage einstellen." />
          )
        )}

        {isApex && (
          <>
            <div className="grid">
              <div className="col-12 md:col-6">
                <label htmlFor="apex-tns" className="block text-sm font-semibold mb-1">TNS-Alias oder host:port/service</label>
                {aliasOptions.length > 0 ? (
                  <Dropdown inputId="apex-tns" className="w-full" options={aliasOptions} optionValue="value" editable
                    value={form.apex_tns_alias} onChange={(e) => set({ apex_tns_alias: e.value ?? '' })} />
                ) : (
                  <InputText id="apex-tns" className="w-full" placeholder="z. B. apextest_low" value={form.apex_tns_alias}
                    onChange={(e) => set({ apex_tns_alias: e.target.value })} />
                )}
                <small className="text-500">Ohne Wallet (z. B. lokale Oracle Free): host:port/service, etwa 127.0.0.1:1522/FREEPDB1.</small>
              </div>
              <div className="col-12 md:col-6">
                <label htmlFor="apex-user" className="block text-sm font-semibold mb-1">DB-Benutzer</label>
                <InputText id="apex-user" className="w-full" placeholder="z. B. ADMIN" value={form.apex_db_user}
                  onChange={(e) => set({ apex_db_user: e.target.value })} />
              </div>
              <div className="col-12 md:col-6">
                <label htmlFor="apex-ws" className="block text-sm font-semibold mb-1">Workspace</label>
                <InputText id="apex-ws" className="w-full" placeholder="z. B. KUNDEN" value={form.apex_workspace}
                  onChange={(e) => set({ apex_workspace: e.target.value })} />
              </div>
              <div className="col-12 md:col-6">
                <label htmlFor="apex-app" className="block text-sm font-semibold mb-1">App-ID</label>
                <InputText id="apex-app" className="w-full" inputMode="numeric" placeholder="z. B. 100" value={form.apex_app_id}
                  onChange={(e) => set({ apex_app_id: e.target.value })} />
              </div>
              <div className="col-12 md:col-6">
                <label htmlFor="apex-schema" className="block text-sm font-semibold mb-1">Parsing-Schema</label>
                <InputText id="apex-schema" className="w-full" placeholder="z. B. KUNDEN" value={form.apex_parsing_schema}
                  onChange={(e) => set({ apex_parsing_schema: e.target.value })} />
              </div>
              <div className="col-12 md:col-6">
                <label htmlFor="apex-dir" className="block text-sm font-semibold mb-1">APEXlang-Ordner im Repo</label>
                <InputText id="apex-dir" className="w-full" placeholder="z. B. apex" value={form.apex_source_dir}
                  disabled={!allowWorkerCommands}
                  onChange={(e) => set({ apex_source_dir: e.target.value })} />
              </div>
            </div>

            <div className="p-3 border-round surface-50 border-1 surface-border flex flex-column gap-2">
              <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                <span className="text-sm font-bold">Zugangsdaten (verschlüsselt)</span>
                <div className="flex flex-wrap gap-1">
                  {flag(status?.password_set, 'Passwort')}
                  {flag(status?.wallet_set, status?.wallet_filename || 'Wallet')}
                  {flag(status?.wallet_password_set, 'Wallet-Passwort')}
                </div>
              </div>
              {status && !status.secrets_key_configured && (
                <Message
                  severity="warn"
                  text="Im Backend fehlt KIKOKON_SECRETS_KEY (mind. 32 Zeichen). Ohne Schlüssel speichert KIKokon keine Zugangsdaten."
                />
              )}
              {allowCredentials ? (
                <>
                  <div>
                    <label htmlFor="apex-pw" className="block text-xs font-semibold mb-1">DB-Passwort</label>
                    <Password inputId="apex-pw" className="w-full" inputClassName="w-full" feedback={false} toggleMask
                      autoComplete="new-password" placeholder={status?.password_set ? 'gesetzt – leer lassen zum Behalten' : ''}
                      value={dbPassword} onChange={(e) => setDbPassword(e.target.value)} />
                  </div>
                  <div>
                    <label htmlFor="apex-wallet" className="block text-xs font-semibold mb-1">
                      Wallet-ZIP (Instance Wallet aus der Oracle Cloud){status?.without_wallet ? ' – nicht nötig bei host:port/service' : ''}
                    </label>
                    <input key={fileInputKey} id="apex-wallet" type="file" accept=".zip,application/zip"
                      onChange={(e) => setWallet(e.target.files?.[0] ?? null)} />
                  </div>
                  <div>
                    <label htmlFor="apex-wpw" className="block text-xs font-semibold mb-1">Wallet-Passwort (optional)</label>
                    <Password inputId="apex-wpw" className="w-full" inputClassName="w-full" feedback={false} toggleMask
                      autoComplete="new-password" value={walletPassword} onChange={(e) => setWalletPassword(e.target.value)} />
                  </div>
                  <div>
                    <label htmlFor="apex-test-user" className="block text-xs font-semibold mb-1">Testbenutzer der App (für den Smoke-Test)</label>
                    <InputText id="apex-test-user" className="w-full" placeholder={status?.test_user ? `gesetzt: ${status.test_user}` : 'z. B. TESTER'}
                      value={testUser} onChange={(e) => setTestUser(e.target.value)} />
                  </div>
                  <div>
                    <label htmlFor="apex-test-pw" className="block text-xs font-semibold mb-1">Test-Passwort</label>
                    <Password inputId="apex-test-pw" className="w-full" inputClassName="w-full" feedback={false} toggleMask
                      autoComplete="new-password" placeholder={status?.test_password_set ? 'gesetzt – leer lassen zum Behalten' : ''}
                      value={testPassword} onChange={(e) => setTestPassword(e.target.value)} />
                  </div>
                  <div className="flex flex-wrap gap-2 justify-content-end">
                    {(status?.password_set || status?.wallet_set) && !confirmDelete && (
                      <Button type="button" size="small" text severity="danger" icon="pi pi-trash" label="Zugangsdaten löschen"
                        onClick={() => setConfirmDelete(true)} />
                    )}
                    {confirmDelete && (
                      <>
                        <span className="text-xs align-self-center">Passwort und Wallet wirklich löschen?</span>
                        <Button type="button" size="small" text label="Nein" onClick={() => setConfirmDelete(false)} />
                        <Button type="button" size="small" severity="danger" label="Ja, löschen" onClick={() => void handleDeleteCredentials()} />
                      </>
                    )}
                    <Button type="button" size="small" icon="pi pi-lock" label="Zugangsdaten speichern"
                      loading={savingCredentials} disabled={status ? !status.secrets_key_configured : false}
                      onClick={() => void handleSaveCredentials()} />
                  </div>
                </>
              ) : (
                <small className="text-600">
                  APEX-Zugangsdaten (Passwörter &amp; Wallet) darf nur ein Administrator (ADMIN) speichern oder löschen.
                </small>
              )}
              {status && status.missing.length > 0 && (
                <small className="text-500">Für Deploys fehlt noch: {status.missing.join(', ')} (Angaben oben zuerst speichern).</small>
              )}
            </div>

            <div className="p-3 border-round surface-50 border-1 surface-border">
              <ApexJobPanel
                stageId={stage.id}
                stageActive={stage.is_active}
                lastPing={status?.jobs?.ping}
                lastImport={status?.jobs?.import}
                lastExport={status?.jobs?.export}
                lastDbScripts={status?.jobs?.dbscripts}
                lastPrepare={status?.jobs?.prepare}
                lastSmoke={status?.jobs?.smoke}
                smokeReady={Boolean(status?.smoke_ready)}
                canExport={stage.role !== 'PROD'}
                disabled={!status || status.missing.some((m) => m !== 'App-ID')}
              />
            </div>
          </>
        )}
      </div>
    </Dialog>
  );
};
