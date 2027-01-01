import { Card } from 'primereact/card';
import { Checkbox } from 'primereact/checkbox';
import { Dropdown } from 'primereact/dropdown';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { Tag } from 'primereact/tag';
import type { OperatingProfileName, OperatingStageName } from '../../types';
import { SettingsCard, useSettingsForm } from './settingsForm';

const CATEGORY_OPTIONS = [
  { label: 'Home Assistant / IoT', value: 'HOME_ASSISTANT' },
  { label: 'Backend-Service / API', value: 'BACKEND_SERVICE' },
  { label: 'Frontend / UI', value: 'FRONTEND_UI' },
  { label: 'DevOps / CI-CD', value: 'DEVOPS_CICD' },
  { label: 'Dokumentation / Specs', value: 'DOCUMENTATION' },
  { label: 'Testing / QA', value: 'TESTING' },
];

const profileSeverity = (profile: OperatingProfileName): 'info' | 'success' | 'warning' => {
  if (profile === 'organisation') return 'warning';
  if (profile === 'heimserver') return 'success';
  return 'info';
};

const stageSeverity = (stage: OperatingStageName): 'info' | 'secondary' | 'warning' => {
  if (stage === 'produktion') return 'info';
  if (stage === 'staging') return 'secondary';
  return 'warning';
};

export function GeneralSettings() {
  const { form, setForm, settings, operatingProfile } = useSettingsForm();

  return (
    <>
      <Card
        data-testid="operating-profile-card"
        style={{
          borderRadius: '10px',
          border: '1px solid var(--surface-border)',
          background: 'var(--surface-card)',
        }}
      >
        <div className="flex flex-column gap-3">
          <div className="flex flex-wrap align-items-center justify-content-between gap-3">
            <div className="flex flex-column gap-1">
              <div className="flex flex-wrap align-items-center gap-2">
                <i className="pi pi-sliders-h text-primary" style={{ fontSize: '1.05rem' }} />
                <span className="font-bold text-900">Betriebsprofil &amp; Stufe</span>
                <Tag
                  value={`${operatingProfile.profile_label} (${operatingProfile.profile})`}
                  severity={profileSeverity(operatingProfile.profile)}
                />
                <Tag
                  value={`${operatingProfile.stage_label} (${operatingProfile.stage})`}
                  severity={stageSeverity(operatingProfile.stage)}
                />
              </div>
              <span className="text-xs text-600 line-height-3">
                Profil (<code>KIKOKON_PROFILE</code>) und Stufe (<code>KIKOKON_STAGE</code>) werden beim Start über Konfiguration oder Umgebungsvariablen festgelegt und sind hier nur lesbar.
              </span>
              {settings.runbook_url ? (
                <a href={settings.runbook_url} target="_blank" rel="noopener noreferrer">
                  Runbook „KIKokon reagiert nicht“
                </a>
              ) : (
                <span className="text-sm text-600">Für das Runbook ist keine URL konfiguriert.</span>
              )}
            </div>
          </div>

          {operatingProfile.locked_settings.length > 0 && (
            <div
              data-testid="profile-locked-settings"
              className="flex flex-column gap-2 pt-2 border-top-1 surface-border"
            >
              <div className="flex flex-wrap align-items-center gap-2">
                <i className="pi pi-lock text-yellow-700" style={{ fontSize: '0.95rem' }} />
                <span className="font-semibold text-sm text-900">
                  Verbindliche Profilvorgaben (nicht lockerbar)
                </span>
              </div>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))',
                  gap: '0.6rem',
                }}
              >
                {operatingProfile.locked_settings.map((item) => (
                  <div
                    key={item.key}
                    className="flex align-items-start justify-content-between gap-2 p-2 border-round border-1 surface-border surface-50"
                  >
                    <div className="flex flex-column gap-1" style={{ minWidth: 0 }}>
                      <span className="font-semibold text-sm text-900">{item.label}</span>
                      <span className="text-xs text-700">{item.value}</span>
                    </div>
                    <Tag
                      icon="pi pi-lock"
                      value={item.reason}
                      severity="warning"
                      style={{ flexShrink: 0 }}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </Card>

      <SettingsCard title="Fachliche Defaults" subTitle="Vorauswahl für neue Tasks und Handbücher">
        <div>
          <label htmlFor="default_task_category" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Standard-Task-Kategorie
          </label>
          <Dropdown
            inputId="default_task_category"
            value={form.default_task_category ?? 'HOME_ASSISTANT'}
            options={CATEGORY_OPTIONS}
            onChange={(e) => setForm((prev) => ({ ...prev, default_task_category: e.value }))}
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="default_username" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Standard-Benutzer / Freigeber
          </label>
          <InputText
            id="default_username"
            value={form.default_username ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, default_username: e.target.value }))}
            placeholder="z. B. Product Owner"
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="default_training_audience" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Standard-Zielgruppe für Schulungsunterlagen
          </label>
          <InputText
            id="default_training_audience"
            value={form.default_training_audience ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, default_training_audience: e.target.value }))}
            placeholder="z. B. Endanwender & Support"
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="default_budget_sp" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Standard-Budget für neue Projekte (Story Points)
          </label>
          <InputNumber
            inputId="default_budget_sp"
            value={form.default_budget_sp ?? 25}
            onValueChange={(e) => setForm((prev) => ({ ...prev, default_budget_sp: e.value ?? 25 }))}
            min={1}
            max={1000}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
      </SettingsCard>

      <SettingsCard title="Freigaben">
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="solo_mode_enabled"
            checked={form.solo_mode_enabled ?? false}
            onChange={(e) => setForm((prev) => ({ ...prev, solo_mode_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="solo_mode_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Einzelbetrieb</strong>
            <br />
            Wer die Architektur eines Threads freigegeben hat, darf auch dessen Peer-Review freigeben. Dann prüft kein zweiter Mensch
            den Thread. Schalten Sie das nur ein, wenn Sie allein arbeiten. Jede solche Freigabe steht mit Name und Zeit im Verlauf
            des Threads, auch Ein- und Ausschalten wird mit Name festgehalten. Alle anderen Prüfungen und Sperren bleiben.
          </label>
        </div>
      </SettingsCard>

      <SettingsCard title="Anzeige und Protokoll">
        <div>
          <label htmlFor="ui_polling_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            UI-Aktualisierungsintervall (Sekunden)
          </label>
          <InputNumber
            inputId="ui_polling_seconds"
            value={form.ui_polling_seconds ?? 30}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ui_polling_seconds: e.value ?? 30 }))}
            min={5}
            max={3600}
            step={5}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="log_level" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Backend Log-Level (kikokon.log)
          </label>
          <Dropdown
            inputId="log_level"
            value={form.log_level ?? 'WARNING'}
            options={[
              { label: 'WARNING (4xx / Warnungen & Fehler)', value: 'WARNING' },
              { label: 'ERROR (Nur kritische Fehler / 5xx)', value: 'ERROR' },
              { label: 'INFO (Alle Infos, Warnungen & Fehler)', value: 'INFO' },
            ]}
            onChange={(e) => setForm((prev) => ({ ...prev, log_level: e.value }))}
            style={{ width: '100%' }}
          />
        </div>
        {settings.updated_at && (
          <div style={{ fontSize: '0.8rem', color: 'var(--text-color-secondary)', marginTop: '0.25rem' }}>
            Zuletzt aktualisiert: {new Date(settings.updated_at).toLocaleString('de-AT')}
          </div>
        )}
      </SettingsCard>

      <SettingsCard title="Mikrofoneingabe">
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="speech_input_enabled"
            checked={form.speech_input_enabled ?? false}
            onChange={(e) => setForm((prev) => ({ ...prev, speech_input_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="speech_input_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Mikrofoneingabe an großen Textfeldern</strong>
            <br />
            Zeigt einen Mikrofon-Knopf an Beschreibungen, Kommentaren und KI-Eingaben. Die Sprache erkennt der Browser:
            Chrome und Edge schicken die Aufnahme dafür an Google bzw. Microsoft, Safari an Apple. Firefox kann es nicht.
            Schalten Sie das nur ein, wenn Sie nichts diktieren, was das Haus nicht verlassen darf (etwa Kundendaten).
          </label>
        </div>
        <div>
          <label htmlFor="speech_input_language" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Mikrofoneingabe: Sprache
          </label>
          <Dropdown
            inputId="speech_input_language"
            value={form.speech_input_language ?? 'de-DE'}
            options={[
              { label: 'Deutsch (Deutschland)', value: 'de-DE' },
              { label: 'Deutsch (Österreich)', value: 'de-AT' },
              { label: 'Deutsch (Schweiz)', value: 'de-CH' },
              { label: 'Englisch (USA)', value: 'en-US' },
              { label: 'Englisch (Großbritannien)', value: 'en-GB' },
            ]}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => setForm((prev) => ({ ...prev, speech_input_language: e.value }))}
            disabled={!(form.speech_input_enabled ?? false)}
            style={{ width: '100%' }}
          />
        </div>
      </SettingsCard>
    </>
  );
}
