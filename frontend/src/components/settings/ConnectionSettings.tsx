import { Checkbox } from 'primereact/checkbox';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { Tag } from 'primereact/tag';
import { GitServerNotice } from './GitServerNotice';
import { InstallationSettings } from './InstallationSettings';
import { SettingsCard, useSettingsForm, WorkerLoadError } from './settingsForm';

export function ConnectionSettings() {
  const { form, setForm, lockReason, showInstallations, showWorkerHost, workers } = useSettingsForm();
  const workerHostLockReason = lockReason('worker_host');

  return (
    <>
      <SettingsCard title="Infrastruktur-URLs" subTitle="Zentrale Endpunkte für Worker, Git/Forgejo und LiteLLM-Proxy">
        {showWorkerHost && <div hidden={!workers}>
          <label htmlFor="worker_host" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.5rem', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            <span>Worker Host / IP</span>
            {workerHostLockReason && <Tag icon="pi pi-lock" value={workerHostLockReason} severity="warning" />}
          </label>
          <InputText
            id="worker_host"
            value={form.worker_host ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, worker_host: e.target.value }))}
            placeholder="z. B. worker.example.org"
            disabled={!workers || Boolean(workerHostLockReason)}
            style={{ width: '100%' }}
          />
        </div>}
        <WorkerLoadError />
        <GitServerNotice />
        <div>
          <label htmlFor="forgejo_base_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Forgejo Basis-URL
          </label>
          <InputText
            id="forgejo_base_url"
            value={form.forgejo_base_url ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, forgejo_base_url: e.target.value }))}
            placeholder="z. B. https://git.example.org"
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="litellm_base_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            LiteLLM Proxy Basis-URL
          </label>
          <InputText
            id="litellm_base_url"
            value={form.litellm_base_url ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, litellm_base_url: e.target.value }))}
            placeholder="z. B. https://litellm.example.org/v1"
            style={{ width: '100%' }}
          />
        </div>
        <div className="flex align-items-center gap-2">
          <Checkbox inputId="confirm_credential_targets" checked={Boolean(form.confirm_credential_targets)}
            onChange={(e) => setForm((prev) => ({ ...prev, confirm_credential_targets: Boolean(e.checked) }))} />
          <label htmlFor="confirm_credential_targets">
            {showWorkerHost ? 'Worker- und LiteLLM-Zieladressen' : 'LiteLLM-Zieladresse'} für gespeicherte Tokens bestätigen
          </label>
        </div>
        <small className="text-600">Zusätzliche Zieladressen müssen in der Betriebskonfiguration freigegeben sein.</small>
      </SettingsCard>

      {showInstallations && <InstallationSettings />}

      <SettingsCard title="APEX, Pi-Diagnose und SBOM">
        <div>
          <label htmlFor="apex_keepalive_days" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            APEX-Stages: Lebenszeichen alle … Tage
          </label>
          <InputNumber
            inputId="apex_keepalive_days"
            value={form.apex_keepalive_days ?? 6}
            onValueChange={(e) => setForm((prev) => ({ ...prev, apex_keepalive_days: e.value ?? 6 }))}
            min={0}
            max={6}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            Oracle Cloud Always Free stoppt eine Datenbank nach 7 Tagen ohne Verbindung. KIKokon testet die
            Verbindung jeder APEX-Stage, wenn es so lange keinen erfolgreichen Kontakt gab. 0 = aus.
          </small>
        </div>
        <div>
          <label htmlFor="pi_diagnose_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Prüfaufgaben: Umfang der Pi-Diagnose im Auftrag (Zeichen)
          </label>
          <InputNumber
            inputId="pi_diagnose_max_chars"
            value={form.pi_diagnose_max_chars ?? 6000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, pi_diagnose_max_chars: e.value ?? 6000 }))}
            min={0}
            max={40000}
            step={1000}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            Prüfaufgaben bekommen den Stand vom Pi (Container, Stacks, Ports, Platte, Speicher) als Tatsachen dazu, sofern
            der Diagnose-Dienst eingerichtet ist. 0 schaltet das ab.
          </small>
        </div>
        <div>
          <label htmlFor="sbom_max_upload_kb" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            SBOM aus der CI: Höchstgröße (KB)
          </label>
          <InputNumber
            inputId="sbom_max_upload_kb"
            value={form.sbom_max_upload_kb ?? 10240}
            onValueChange={(e) => setForm((prev) => ({ ...prev, sbom_max_upload_kb: e.value ?? 10240 }))}
            min={64}
            max={102400}
            step={1024}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            Größere Komponentenlisten oder SBOM-Dateien lehnt KIKokon mit HTTP 413 ab. Die Komponentenliste im
            Kennzahlen-Aufruf ist zusätzlich durch das Django-Limit für Anfragen (2,5 MB) begrenzt.
          </small>
        </div>
      </SettingsCard>
    </>
  );
}
