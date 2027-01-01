import React, { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Password } from 'primereact/password';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { ContainerJob, ContainerStageConfigIn, ContainerStageStatus } from '../types';
import { canCheckStageConnection, canManageCredentials, canRollback } from '../utils/permissions';

const POLL_MS = 3000;

const RUNTIME_OPTIONS = [
  { label: 'Docker', value: 'docker' },
  { label: 'Podman (rootless)', value: 'podman' },
];

const KIND_LABEL: Record<ContainerJob['kind'], string> = {
  CHECK: 'Verbindung prüfen',
  DEPLOY: 'Ausrollen',
  ROLLBACK: 'Vorheriger Stand',
};

const MIGRATION_LABEL: Record<string, string> = {
  DONE: 'ok',
  FAILED: 'fehlgeschlagen',
  BLOCKED: 'gestoppt (Vorprüfung)',
};

const STEP_SEVERITY: Record<string, 'success' | 'danger' | 'info' | 'secondary'> = {
  DONE: 'success',
  FAILED: 'danger',
  RUNNING: 'info',
  SKIPPED: 'secondary',
};

interface Form {
  runtime: 'docker' | 'podman';
  ssh_host: string;
  ssh_port: string;
  ssh_user: string;
  ssh_host_key: string;
  image_repository: string;
  platform: string;
  container_name: string;
  network: string;
  host_port: string;
  container_port: string;
  health_path: string;
  db_health_path: string;
  env_vars: string;
  db_jdbc_url: string;
  db_user: string;
  migrate_command: string;
  db_migration_user: string;
  db_expected_service: string;
  db_schema: string;
  db_required_privileges: string;
  db_tool_image: string;
  registry_base_url: string;
  registry_username: string;
  publish_localhost_only: boolean;
  smoke_rollback: boolean;
  smoke_routes: string;
}

type TextField = Exclude<keyof Form, 'publish_localhost_only' | 'smoke_rollback'>;

const formFromStatus = (s: ContainerStageStatus): Form => ({
  runtime: s.runtime,
  ssh_host: s.ssh_host,
  ssh_port: String(s.ssh_port || 22),
  ssh_user: s.ssh_user,
  ssh_host_key: s.ssh_host_key,
  image_repository: s.image_repository,
  platform: s.platform || 'linux/amd64',
  container_name: s.container_name,
  network: s.network,
  host_port: String(s.host_port || 8080),
  container_port: String(s.container_port || 8080),
  health_path: s.health_path,
  db_health_path: s.db_health_path,
  env_vars: Object.entries(s.env_vars ?? {}).map(([k, v]) => `${k}=${v}`).join('\n'),
  db_jdbc_url: s.db_jdbc_url,
  db_user: s.db_user,
  migrate_command: s.migrate_command,
  db_migration_user: s.db_migration_user ?? '',
  db_expected_service: s.db_expected_service ?? '',
  db_schema: s.db_schema ?? '',
  db_required_privileges: (s.db_required_privileges ?? []).join('\n'),
  db_tool_image: s.db_tool_image ?? '',
  registry_base_url: s.registry_base_url ?? '',
  registry_username: s.registry_username ?? '',
  publish_localhost_only: Boolean(s.publish_localhost_only),
  smoke_rollback: s.smoke_rollback !== false,
  smoke_routes: (s.smoke_routes ?? []).join('\n'),
});

/** „KEY=VALUE“ je Zeile → Objekt; wirft bei ungültigen Zeilen. */
export const parseEnvLines = (text: string): Record<string, string> => {
  const out: Record<string, string> = {};
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const idx = line.indexOf('=');
    if (idx <= 0) throw new Error(`Ungültige Zeile „${line.slice(0, 40)}“ (erwartet NAME=Wert).`);
    out[line.slice(0, idx).trim()] = line.slice(idx + 1);
  }
  return out;
};

const toPayload = (form: Form): ContainerStageConfigIn => ({
  runtime: form.runtime,
  ssh_host: form.ssh_host.trim(),
  ssh_port: Number(form.ssh_port) || 22,
  ssh_user: form.ssh_user.trim(),
  ssh_host_key: form.ssh_host_key.trim(),
  image_repository: form.image_repository.trim(),
  platform: form.platform.trim() || 'linux/amd64',
  container_name: form.container_name.trim(),
  network: form.network.trim(),
  host_port: Number(form.host_port) || 8080,
  container_port: Number(form.container_port) || 8080,
  health_path: form.health_path.trim(),
  db_health_path: form.db_health_path.trim(),
  env_vars: parseEnvLines(form.env_vars),
  db_jdbc_url: form.db_jdbc_url.trim(),
  db_user: form.db_user.trim(),
  migrate_command: form.migrate_command.trim(),
  db_migration_user: form.db_migration_user.trim(),
  db_expected_service: form.db_expected_service.trim(),
  db_schema: form.db_schema.trim(),
  db_required_privileges: form.db_required_privileges.split('\n').map((r) => r.trim()).filter(Boolean),
  db_tool_image: form.db_tool_image.trim(),
  registry_base_url: form.registry_base_url.trim(),
  registry_username: form.registry_username.trim(),
  publish_localhost_only: form.publish_localhost_only,
  smoke_rollback: form.smoke_rollback,
  smoke_routes: form.smoke_routes.split('\n').map((r) => r.trim()).filter(Boolean),
});

export const ContainerJobLine: React.FC<{ job: ContainerJob }> = ({ job }) => {
  const [open, setOpen] = useState(job.status === 'FAILED');
  const severity = job.status === 'DONE' ? 'success' : job.status === 'FAILED' ? 'danger' : 'info';
  const label = job.status === 'RUNNING' ? 'läuft …' : job.status === 'DONE' ? 'ok' : 'fehlgeschlagen';
  return (
    <div className="flex flex-column gap-1 text-xs" data-testid="container-job">
      <div className="flex flex-wrap align-items-center gap-2">
        <Tag value={`${KIND_LABEL[job.kind]}: ${label}`} severity={severity} className="text-xs" />
        {job.image_ref && <span className="font-mono text-500">{job.image_ref.split('@')[1]?.slice(0, 19)}…</span>}
        {job.commit_sha && <span className="font-mono text-500">{job.commit_sha.slice(0, 12)}</span>}
        {job.smoke_status && <Tag value={`Smoke ${job.smoke_status}`} severity={job.smoke_status === 'PASSED' ? 'success' : job.smoke_status === 'PENDING' ? 'info' : 'warning'} className="text-xs" />}
        {job.restored_previous && <Tag value="vorheriger Stand wiederhergestellt" severity="warning" className="text-xs" />}
        {job.migration_status && job.migration_status !== 'SKIPPED' && (
          <Tag value={`Migration ${MIGRATION_LABEL[job.migration_status] ?? job.migration_status}${job.schema_version ? ` · Schema v${job.schema_version}` : ''}`}
            severity={job.migration_status === 'DONE' ? 'success' : 'danger'} className="text-xs" data-testid="container-migration" />
        )}
        <Button type="button" text size="small" label={open ? 'Schritte ausblenden' : 'Schritte'} onClick={() => setOpen(!open)} />
      </div>
      <span className="text-600">{job.message}</span>
      {open && (
        <div className="flex flex-column gap-1 pl-2">
          {typeof job.diagnosis?.feedback_note === 'string' && (
            <div className="flex flex-column" data-testid="container-feedback-note">
              <span className="text-600">Kein Task zum Commit gefunden – Rückmeldung am Auftrag:</span>
              <pre className="m-0 p-2 surface-100 border-round text-xs overflow-auto" style={{ maxHeight: 160 }}>{job.diagnosis.feedback_note}</pre>
            </div>
          )}
          {job.steps.map((s) => (
            <div key={`${s.step}-${s.started_at}`} className="flex flex-column">
              <div className="flex align-items-center gap-2">
                <Tag value={`${s.label}: ${s.status}`} severity={STEP_SEVERITY[s.status] ?? 'info'} className="text-xs" />
                <span className="text-600">{s.message}</span>
              </div>
              {s.log && <pre className="m-0 p-2 surface-100 border-round text-xs overflow-auto" style={{ maxHeight: 160 }}>{s.log}</pre>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

interface Props {
  stageId: string;
}

/** Container-Stage (TW-205): Host, Laufzeit, Port, Health, Umgebung, verschlüsselte Secrets und letzte Läufe. */
export const ContainerStagePanel: React.FC<Props> = ({ stageId }) => {
  const notify = useNotify();
  const { currentUser } = useUser();
  const allowManageSecrets = canManageCredentials(currentUser.role);
  const allowRollback = canRollback(currentUser.role);
  const allowCheck = canCheckStageConnection(currentUser.role);
  const [status, setStatus] = useState<ContainerStageStatus | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmTargets, setConfirmTargets] = useState(false);
  const [privateKey, setPrivateKey] = useState('');
  const [dbPassword, setDbPassword] = useState('');
  const [migrationPassword, setMigrationPassword] = useState('');
  const [registryToken, setRegistryToken] = useState('');
  const [smokeUser, setSmokeUser] = useState('');
  const [smokePassword, setSmokePassword] = useState('');
  const [secretName, setSecretName] = useState('');
  const [secretValue, setSecretValue] = useState('');
  const [wallet, setWallet] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const load = useCallback(async (resetForm: boolean) => {
    try {
      const next = await api.getContainerStage(stageId);
      setStatus(next);
      if (resetForm) setForm(formFromStatus(next));
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Container-Stage nicht ladbar.', 'Container');
    }
  }, [stageId, notify]);

  useEffect(() => { void load(true); }, [load]);

  const running = status?.jobs.some((j) => j.status === 'RUNNING');
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setTimeout(() => void load(false), POLL_MS);
    return () => window.clearTimeout(timer);
  }, [running, status, load]);

  if (!status || !form) return <small className="text-500">Container-Angaben werden geladen …</small>;
  const set = (patch: Partial<Form>) => setForm({ ...form, ...patch });

  const handleSave = async () => {
    let payload: ContainerStageConfigIn;
    try {
      payload = toPayload(form);
      if (confirmTargets) payload.confirm_credential_targets = true;
    } catch (err) {
      notify.warn(err instanceof Error ? err.message : 'Ungültige Umgebungsvariablen.', 'Container');
      return;
    }
    setSaving(true);
    try {
      const next = await api.updateContainerStage(stageId, payload);
      setStatus(next);
      setForm(formFromStatus(next));
      setConfirmTargets(false);
      notify.success('Container-Angaben gespeichert.', 'Container');
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Speichern fehlgeschlagen.', 'Container');
    } finally {
      setSaving(false);
    }
  };

  const handleSecrets = async () => {
    if (!privateKey && !dbPassword && !migrationPassword && !registryToken && !smokeUser.trim() && !smokePassword && !secretName.trim() && !wallet) {
      notify.warn('Bitte mindestens ein Secret angeben.', 'Secrets');
      return;
    }
    try {
      const next = await api.setContainerSecrets(stageId, {
        privateKey, dbPassword, migrationPassword, secretEnvName: secretName.trim(), secretEnvValue: secretValue, wallet, registryToken,
        smokeUser: smokeUser.trim(), smokePassword,
      });
      setStatus(next);
      setPrivateKey('');
      setDbPassword('');
      setMigrationPassword('');
      setRegistryToken('');
      setSmokeUser('');
      setSmokePassword('');
      setSecretName('');
      setSecretValue('');
      setWallet(null);
      setFileKey((k) => k + 1);
      notify.success('Secrets verschlüsselt gespeichert.', 'Secrets');
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Secrets konnten nicht gespeichert werden.', 'Secrets');
    }
  };

  const handleRemoveSmoke = async () => {
    try {
      setStatus(await api.setContainerSecrets(stageId, { smokeClear: true }));
      notify.success('Smoke-Zugang entfernt – der Smoke-Test läuft wieder ohne Anmeldung.', 'Secrets');
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Entfernen fehlgeschlagen.', 'Secrets');
    }
  };

  const handleDeleteSecrets = async () => {
    setConfirmDelete(false);
    try {
      setStatus(await api.deleteContainerSecrets(stageId));
      notify.success('Secrets gelöscht.', 'Secrets');
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Löschen fehlgeschlagen.', 'Secrets');
    }
  };

  const startJob = async (fn: (id: string) => Promise<ContainerJob>, label: string) => {
    try {
      await fn(stageId);
      notify.info(`${label} gestartet – der Stand erscheint unten.`, 'Container');
      await load(false);
    } catch (err) {
      notify.error(err instanceof Error ? err.message : `${label} nicht gestartet.`, 'Container');
    }
  };

  const field = (id: TextField, label: string, placeholder: string, cls = 'col-12 md:col-6') => (
    <div className={cls}>
      <label htmlFor={`ct-${id}`} className="block text-sm font-semibold mb-1">{label}</label>
      <InputText id={`ct-${id}`} className="w-full" placeholder={placeholder} value={form[id]}
        onChange={(e) => set({ [id]: e.target.value } as Partial<Form>)} />
    </div>
  );
  const area = (id: TextField, label: string, placeholder: string) => (
    <div className="col-12">
      <label htmlFor={`ct-${id}`} className="block text-sm font-semibold mb-1">{label}</label>
      <InputTextarea id={`ct-${id}`} className="w-full font-mono text-xs" rows={3} autoResize placeholder={placeholder}
        value={form[id]} onChange={(e) => set({ [id]: e.target.value } as Partial<Form>)} />
    </div>
  );
  const flag = (ok: boolean, label: string) => (
    <Tag value={`${label} ${ok ? '✓' : '–'}`} severity={ok ? 'success' : 'secondary'} className="text-xs" />
  );

  return (
    <div className="flex flex-column gap-3" data-testid="container-stage-panel">
      <div className="flex flex-wrap gap-2 align-items-center">
        <Tag value={status.ready ? 'bereit' : 'unvollständig'} severity={status.ready ? 'success' : 'warning'} className="text-xs" />
        {status.health_status && <Tag value={`Health ${status.health_status}`} severity={status.health_status === 'UP' ? 'success' : 'danger'} className="text-xs" />}
        {status.current_image_ref && (
          <span className="text-xs font-mono text-600" data-testid="container-current-digest">läuft: {status.current_image_ref.split('@')[1]?.slice(0, 19)}…</span>
        )}
      </div>

      <div className="grid">
        <div className="col-12 md:col-6">
          <label htmlFor="ct-runtime" className="block text-sm font-semibold mb-1">Laufzeit</label>
          <Dropdown inputId="ct-runtime" className="w-full" options={RUNTIME_OPTIONS} optionValue="value" value={form.runtime}
            onChange={(e) => set({ runtime: e.value })} />
        </div>
        {field('container_name', 'Container-Name', 'z. B. jakarta-test')}
        {field('ssh_host', 'SSH-Host', 'z. B. stage.example.org')}
        {field('ssh_user', 'SSH-Benutzer', 'z. B. runner', 'col-6 md:col-3')}
        {field('ssh_port', 'SSH-Port', 'z. B. 22', 'col-6 md:col-3')}
        {area('ssh_host_key', 'Hostschlüssel (known_hosts-Zeile)', 'z. B. stage.example.org ssh-ed25519 AAAA…')}
        {field('image_repository', 'Image-Repository', 'z. B. example-org/beispiel-app')}
        {field('platform', 'Plattform', 'z. B. linux/amd64')}
        {field('registry_base_url', 'Registry-Basis der Stage (optional)', 'leer = globale Registry, z. B. https://registry.example.org')}
        {form.registry_base_url.trim()
          ? field('registry_username', 'Registry-Benutzer (nur Lesezugriff)', 'z. B. <namespace>/twdeploy')
          : <div className="col-12 md:col-6 flex align-items-end"><small className="text-500" data-testid="container-registry-effective">Registry: {status.registry_effective || '–'}</small></div>}
        {field('host_port', 'Host-Port', 'z. B. 8090', 'col-6 md:col-3')}
        {field('container_port', 'Container-Port', 'z. B. 8080', 'col-6 md:col-3')}
        <div className="col-12 md:col-6 flex align-items-center gap-2">
          <Checkbox inputId="ct-localhost" checked={form.publish_localhost_only}
            onChange={(e) => set({ publish_localhost_only: Boolean(e.checked) })} />
          <label htmlFor="ct-localhost" className="text-sm">Port nur auf 127.0.0.1 veröffentlichen (Reverse-Proxy wie Caddy davor)</label>
        </div>
        {field('network', 'Internes Testnetz', 'z. B. tw-test')}
        {field('health_path', 'Health-Pfad', 'z. B. /api/health')}
        {field('db_health_path', 'DB-Health-Pfad', 'z. B. /api/health/db')}
        {field('db_jdbc_url', 'JDBC-URL', 'z. B. jdbc:oracle:thin:@//oracle-test:1521/FREEPDB1 oder jdbc:oracle:thin:@<db>_low?TNS_ADMIN=/opt/tw-wallet', 'col-12')}
        {field('db_user', 'DB-Benutzer', 'z. B. PILOT_APP')}
        {field('migrate_command', 'Flyway-Aufruf (optional)', 'z. B. /opt/flyway/flyway migrate')}
        {form.migrate_command.trim() && (
          <>
            <div className="col-12">
              <small className="text-600">
                Flyway (TW-207): Vor jeder Migration prüft KIKokon per JDBC im internen Testnetz Ziel-Service, Migrationsbenutzer,
                effektives Schema, Rechte und Quota gegen diese Sollwerte – Abweichungen stoppen den Deploy vor Flyway.
                Bei einem TNS-Alias (ATP) bindet die Prüfung das Wallet der Stage read-only unter /opt/tw-wallet ein.
                {status.db_schema_version && <> Aktuelle Schema-Version: <b>{status.db_schema_version}</b>.</>}
              </small>
            </div>
            {field('db_migration_user', 'Migrationsbenutzer (≠ DB-Benutzer)', 'z. B. PILOT_MIG')}
            {field('db_schema', 'Erwartetes Schema', 'z. B. PILOT')}
            {field('db_expected_service', 'Erwarteter DB-Service / PDB', 'z. B. FREEPDB1')}
            {field('db_tool_image', 'DB-Prüfwerkzeug (SQLcl-Image mit Digest)', 'Freigegebene Registry, z. B. registry.example.org/database/sqlcl@sha256:…')}
            {area('db_required_privileges', 'Benötigte Rechte (eins je Zeile, leer = Standard)',
              `Standard: ${(status.db_required_privileges_effective ?? []).join(', ')}`)}
            {status.db_check_missing && (
              <div className="col-12"><Message severity="warn" text={status.db_check_missing} data-testid="container-db-missing" /></div>
            )}
          </>
        )}
        {area('env_vars', 'Umgebungsvariablen (NAME=Wert je Zeile, keine Secrets)', 'z. B. APP_MODE=test')}
        {area('smoke_routes', 'Smoke-Routen (eine je Zeile)', 'z. B. /')}
        {status.role === 'TEST' && (
          <div className="col-12 flex align-items-center gap-2">
            <Checkbox inputId="ct-smoke-rollback" checked={form.smoke_rollback}
              onChange={(e) => set({ smoke_rollback: Boolean(e.checked) })} />
            <label htmlFor="ct-smoke-rollback" className="text-sm">Nach rotem Smoke-Test auf den vorherigen Stand zurückrollen</label>
          </div>
        )}
      </div>
      {allowManageSecrets && (
        <div className="flex justify-content-end">
          <div className="flex align-items-center gap-2">
            <Checkbox inputId={`confirm-targets-${stageId}`} checked={confirmTargets} onChange={(e) => setConfirmTargets(Boolean(e.checked))} />
            <label htmlFor={`confirm-targets-${stageId}`}>SSH-, Registry- und Smoke-Ziele für gespeicherte Zugangsdaten bestätigen</label>
          </div>
          <Button type="button" size="small" icon="pi pi-save" label="Container-Angaben speichern" loading={saving} onClick={() => void handleSave()} />
        </div>
      )}

      <div className="p-3 border-round surface-50 border-1 surface-border flex flex-column gap-2">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <span className="text-sm font-bold">Secrets (verschlüsselt)</span>
          <div className="flex flex-wrap gap-1">
            {flag(status.private_key_set, 'SSH-Schlüssel')}
            {flag(status.db_password_set, 'DB-Passwort')}
            {(status.migrate_command || status.db_migration_password_set) && flag(status.db_migration_password_set, 'Migrationspasswort')}
            {flag(status.db_wallet_set, status.db_wallet_filename || 'Wallet (optional)')}
            {(status.registry_base_url || status.registry_token_set) && flag(status.registry_token_set, 'Registry-Token')}
            {status.role === 'TEST' && flag(status.smoke_password_set, `Smoke-Zugang${status.smoke_user ? ` ${status.smoke_user}` : ''}`)}
            {status.secret_env_keys.map((k) => <Tag key={k} value={k} severity="info" className="text-xs font-mono" />)}
          </div>
        </div>
        {!status.secrets_key_configured && (
          <Message severity="warn" text="Im Backend fehlt KIKOKON_SECRETS_KEY (mind. 32 Zeichen). Ohne Schlüssel speichert KIKokon keine Secrets." />
        )}
        {allowManageSecrets ? (
          <>
            <div>
              <label htmlFor="ct-key" className="block text-xs font-semibold mb-1">Privater SSH-Deploy-Schlüssel (ohne Passphrase)</label>
              <InputTextarea id="ct-key" className="w-full font-mono text-xs" rows={2} autoComplete="off"
                placeholder={status.private_key_set ? 'gesetzt – leer lassen zum Behalten' : '-----BEGIN OPENSSH PRIVATE KEY----- …'}
                value={privateKey} onChange={(e) => setPrivateKey(e.target.value)} />
            </div>
            <div>
              <label htmlFor="ct-dbpw" className="block text-xs font-semibold mb-1">DB-Passwort</label>
              <Password inputId="ct-dbpw" className="w-full" inputClassName="w-full" feedback={false} toggleMask autoComplete="new-password"
                placeholder={status.db_password_set ? 'gesetzt – leer lassen zum Behalten' : ''} value={dbPassword}
                onChange={(e) => setDbPassword(e.target.value)} />
            </div>
            {(status.migrate_command || form.migrate_command.trim()) && (
              <div>
                <label htmlFor="ct-migpw" className="block text-xs font-semibold mb-1">Passwort des Migrationsbenutzers</label>
                <Password inputId="ct-migpw" className="w-full" inputClassName="w-full" feedback={false} toggleMask autoComplete="new-password"
                  placeholder={status.db_migration_password_set ? 'gesetzt – leer lassen zum Behalten' : ''} value={migrationPassword}
                  onChange={(e) => setMigrationPassword(e.target.value)} />
              </div>
            )}
            {(status.registry_base_url || form.registry_base_url.trim()) && (
              <div>
                <label htmlFor="ct-regtoken" className="block text-xs font-semibold mb-1">Registry-Token der Stage (nur Lesezugriff)</label>
                <Password inputId="ct-regtoken" className="w-full" inputClassName="w-full" feedback={false} toggleMask autoComplete="new-password"
                  placeholder={status.registry_token_set ? 'gesetzt – leer lassen zum Behalten' : ''} value={registryToken}
                  onChange={(e) => setRegistryToken(e.target.value)} />
              </div>
            )}
            <div className="grid">
              <div className="col-12 md:col-5">
                <label htmlFor="ct-sname" className="block text-xs font-semibold mb-1">Secret-Variable</label>
                <InputText id="ct-sname" className="w-full" placeholder="z. B. API_SECRET" value={secretName} onChange={(e) => setSecretName(e.target.value)} />
              </div>
              <div className="col-12 md:col-7">
                <label htmlFor="ct-svalue" className="block text-xs font-semibold mb-1">Wert (leer = Variable löschen)</label>
                <Password inputId="ct-svalue" className="w-full" inputClassName="w-full" feedback={false} toggleMask autoComplete="new-password"
                  value={secretValue} onChange={(e) => setSecretValue(e.target.value)} />
              </div>
            </div>
            {status.role === 'TEST' && (
              <div className="grid" data-testid="container-smoke-access">
                <div className="col-12 md:col-5">
                  <label htmlFor="ct-smokeuser" className="block text-xs font-semibold mb-1">Smoke-Benutzer</label>
                  <InputText id="ct-smokeuser" className="w-full" autoComplete="off" placeholder={status.smoke_user || 'z. B. smoke'} value={smokeUser}
                    onChange={(e) => setSmokeUser(e.target.value)} />
                </div>
                <div className="col-12 md:col-7">
                  <label htmlFor="ct-smokepw" className="block text-xs font-semibold mb-1">Smoke-Passwort</label>
                  <Password inputId="ct-smokepw" className="w-full" inputClassName="w-full" feedback={false} toggleMask autoComplete="new-password"
                    placeholder={status.smoke_password_set ? 'gesetzt – leer lassen zum Behalten' : ''} value={smokePassword}
                    onChange={(e) => setSmokePassword(e.target.value)} />
                </div>
                <div className="col-12 flex flex-wrap align-items-center justify-content-between gap-2 pt-0">
                  <small className="text-500">
                    Testbenutzer der Anwendung. Mit Zugang läuft bei jedem Deploy zusätzlich <code>e2e/smoke.sh</code> aus dem Repo der Anwendung mit Anmeldung.
                  </small>
                  {status.smoke_password_set && (
                    <Button type="button" size="small" text severity="danger" label="Smoke-Zugang entfernen" onClick={() => void handleRemoveSmoke()} />
                  )}
                </div>
              </div>
            )}
            <div>
              <label htmlFor="ct-wallet" className="block text-xs font-semibold mb-1">Wallet-ZIP (optional, nur für ATP/mTLS)</label>
              <input key={fileKey} id="ct-wallet" type="file" accept=".zip,application/zip" onChange={(e) => setWallet(e.target.files?.[0] ?? null)} />
            </div>
            <div className="flex flex-wrap gap-2 justify-content-end">
              {!confirmDelete && (status.private_key_set || status.db_password_set || status.db_migration_password_set || status.registry_token_set || status.smoke_password_set || status.secret_env_keys.length > 0) && (
                <Button type="button" size="small" text severity="danger" icon="pi pi-trash" label="Secrets löschen" onClick={() => setConfirmDelete(true)} />
              )}
              {confirmDelete && (
                <>
                  <span className="text-xs align-self-center">Alle Secrets dieser Stage wirklich löschen?</span>
                  <Button type="button" size="small" text label="Nein" onClick={() => setConfirmDelete(false)} />
                  <Button type="button" size="small" severity="danger" label="Ja, löschen" onClick={() => void handleDeleteSecrets()} />
                </>
              )}
              <Button type="button" size="small" icon="pi pi-lock" label="Secrets speichern" disabled={!status.secrets_key_configured}
                onClick={() => void handleSecrets()} />
            </div>
          </>
        ) : (
          <small className="text-600">
            Container-Konfiguration und Secrets darf nur ein Administrator (ADMIN) speichern oder löschen.
          </small>
        )}
      </div>

      {status.missing.length > 0 && (
        <small className="text-500" data-testid="container-missing">Für Deploys fehlt noch: {status.missing.join(', ')}.</small>
      )}
      {(allowCheck || allowRollback) && (
        <div className="flex flex-wrap gap-2">
          {allowCheck && (
            <Button type="button" size="small" outlined icon="pi pi-link" label="Verbindung prüfen" disabled={!status.ready || running}
              onClick={() => void startJob(api.checkContainerStage, 'Verbindungsprüfung')} />
          )}
          {allowRollback && (
            <Button type="button" size="small" outlined severity="warning" icon="pi pi-replay" label="Vorherigen Stand wiederherstellen"
              disabled={!status.ready || running || !status.previous_image_ref}
              onClick={() => void startJob(api.rollbackContainerStage, 'Wiederherstellen')} />
          )}
        </div>
      )}
      <small className="text-500">Ausrollen über „Deploy“ an der Stage bzw. über den Releaseplan (Prod nur mit dem auf Test grün geprüften Digest).</small>
      <div className="flex flex-column gap-2">
        {status.jobs.map((job) => <ContainerJobLine key={job.id} job={job} />)}
      </div>
    </div>
  );
};
