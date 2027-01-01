import { Checkbox } from 'primereact/checkbox';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { MultiSelect } from 'primereact/multiselect';
import { SettingsCard, useSettingsForm } from './settingsForm';

const SITUATION_ACTION_ROLE_OPTIONS = [
  { label: 'Product Owner (PRODUCT_OWNER)', value: 'PRODUCT_OWNER' },
  { label: 'Architekt (ARCHITECT)', value: 'ARCHITECT' },
  { label: 'Lead-Architekt (LEAD_ARCHITECT)', value: 'LEAD_ARCHITECT' },
  { label: 'Entwickler (DEVELOPER)', value: 'DEVELOPER' },
  { label: 'DevOps / Operator (OPERATOR)', value: 'OPERATOR' },
  { label: 'Security (SECURITY)', value: 'SECURITY' },
  { label: 'Admin (ADMIN)', value: 'ADMIN' },
];

export function PlanningSettings() {
  const { form, setForm } = useSettingsForm();

  return (
    <>
      <SettingsCard title="Konzept-Threads">
        <div>
          <label htmlFor="concept_summary_trigger_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: Zusammenfassen ab (Zeichen im Verlauf)
          </label>
          <InputNumber
            inputId="concept_summary_trigger_chars"
            value={form.concept_summary_trigger_chars ?? 30000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, concept_summary_trigger_chars: e.value ?? 30000 }))}
            min={2000}
            max={500000}
            step={5000}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="concept_recent_messages" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: letzte Nachrichten immer wörtlich
          </label>
          <InputNumber
            inputId="concept_recent_messages"
            value={form.concept_recent_messages ?? 8}
            onValueChange={(e) => setForm((prev) => ({ ...prev, concept_recent_messages: e.value ?? 8 }))}
            min={2}
            max={50}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="concept_doc_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: Konzeptdokument höchstens (Zeichen im Prompt)
          </label>
          <InputNumber
            inputId="concept_doc_max_chars"
            value={form.concept_doc_max_chars ?? 120000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, concept_doc_max_chars: e.value ?? 120000 }))}
            min={5000}
            max={400000}
            step={10000}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="concept_cli_prompt_max_bytes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: Prompt für claude/agy-CLI höchstens (Bytes; Linux erlaubt max. 128 KiB, Repo-Kontext und Inventar werden sonst gekürzt)
          </label>
          <InputNumber
            inputId="concept_cli_prompt_max_bytes"
            value={form.concept_cli_prompt_max_bytes ?? 100000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, concept_cli_prompt_max_bytes: e.value ?? 100000 }))}
            min={20000}
            max={125000}
            step={5000}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="concept_file_requests_max" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: So oft darf die KI je Nachricht fehlende Dateien nachfordern (0 = aus; jede Wiederholung ist ein eigener KI-Lauf)
          </label>
          <InputNumber
            inputId="concept_file_requests_max"
            value={form.concept_file_requests_max ?? 2}
            onValueChange={(e) => setForm((prev) => ({ ...prev, concept_file_requests_max: e.value ?? 2 }))}
            min={0}
            max={2}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
      </SettingsCard>

      <SettingsCard title="Inventar">
        <div className="flex align-items-start gap-2">
          <Checkbox
            inputId="concept_inventory_enabled"
            checked={form.concept_inventory_enabled ?? true}
            onChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_enabled: Boolean(e.checked) }))}
          />
          <label htmlFor="concept_inventory_enabled" style={{ fontSize: '0.85rem' }}>
            <strong>Konzept-Threads: Inventar mitsenden</strong>
            <br />
            Anwendungen aus dem KIKokon-Inventar, die Inventar-Datei unten und die je Konzept gewählten verwandten
            Anwendungen (deren Repos lesend über Forgejo) gehen bei jeder KI-Runde mit.
          </label>
        </div>
        <div>
          <label htmlFor="concept_inventory_git_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: Inventar-Repo (Git-URL auf Forgejo)
          </label>
          <InputText
            id="concept_inventory_git_url"
            value={form.concept_inventory_git_url ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_git_url: e.target.value }))}
            placeholder="z. B. https://git.example.org/org/inventar.git"
            disabled={!(form.concept_inventory_enabled ?? true)}
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="concept_inventory_file" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: Inventar-Datei im Repo
          </label>
          <InputText
            id="concept_inventory_file"
            value={form.concept_inventory_file ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_file: e.target.value }))}
            placeholder="z. B. INVENTAR.md"
            disabled={!(form.concept_inventory_enabled ?? true)}
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="concept_inventory_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Konzept-Threads: Inventar höchstens (Zeichen im Prompt, sonst passende Abschnitte)
          </label>
          <InputNumber
            inputId="concept_inventory_max_chars"
            value={form.concept_inventory_max_chars ?? 24000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_max_chars: e.value ?? 24000 }))}
            min={2000}
            max={120000}
            step={2000}
            disabled={!(form.concept_inventory_enabled ?? true)}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
      </SettingsCard>

      <SettingsCard title="Lagebild">
        <div>
          <label htmlFor="situation_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Lage-Thread: Lagebild höchstens (Zeichen im Prompt)
          </label>
          <InputNumber
            inputId="situation_max_chars"
            value={form.situation_max_chars ?? 12000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, situation_max_chars: e.value ?? 12000 }))}
            min={2000}
            max={60000}
            step={1000}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="situation_action_roles" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Lage-Thread: Aktions-Knöpfe ausführen dürfen
          </label>
          <MultiSelect
            inputId="situation_action_roles"
            value={form.situation_action_roles ?? []}
            options={SITUATION_ACTION_ROLE_OPTIONS}
            optionLabel="label"
            optionValue="value"
            onChange={(e) => setForm((prev) => ({ ...prev, situation_action_roles: Array.isArray(e.value) ? e.value : [] }))}
            display="chip"
            placeholder="Rollen wählen (Admin darf immer)"
            style={{ width: '100%' }}
          />
          <small className="text-600">Admin darf immer ausführen – auch wenn die Auswahl leer ist.</small>
        </div>
      </SettingsCard>

      <SettingsCard title="Brainstorming, Diagramme und Whiteboard">
        <div>
          <label htmlFor="brainstorm_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Brainstorming: Zeitlimit einer KI-Runde (Minuten)
          </label>
          <InputNumber
            inputId="brainstorm_timeout_minutes"
            value={form.brainstorm_timeout_minutes ?? 10}
            onValueChange={(e) => setForm((prev) => ({ ...prev, brainstorm_timeout_minutes: e.value ?? 10 }))}
            min={2}
            max={60}
            step={1}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            So lange darf eine Runde im „Mehrstufigen Brainstorming für Tasks“ laufen. Die Runde läuft im Hintergrund;
            ohne Abschluss gilt sie danach als fehlgeschlagen und lässt sich erneut senden.
          </small>
        </div>
        <div>
          <label htmlFor="diagram_suggestion_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Prozessdiagramm: Zeitlimit für den Vorschlag der KI (Minuten)
          </label>
          <InputNumber
            inputId="diagram_suggestion_timeout_minutes"
            value={form.diagram_suggestion_timeout_minutes ?? 10}
            onValueChange={(e) => setForm((prev) => ({ ...prev, diagram_suggestion_timeout_minutes: e.value ?? 10 }))}
            min={2}
            max={60}
            style={{ width: '100%' }}
          />
          <small style={{ color: 'var(--text-muted)' }}>
            Gilt für „Von der KI vorschlagen lassen“ am Release. Das Modell bestimmt das Worker-Profil der Route „Analyse“.
          </small>
        </div>
        <div>
          <label htmlFor="whiteboard_max_mb" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Whiteboard: Größe einer Zeichnung (MB, höchstens)
          </label>
          <InputNumber
            inputId="whiteboard_max_mb"
            value={form.whiteboard_max_mb ?? 8}
            onValueChange={(e) => setForm((prev) => ({ ...prev, whiteboard_max_mb: e.value ?? 8 }))}
            min={1}
            max={10}
            style={{ width: '100%' }}
          />
          <small style={{ color: 'var(--text-muted)' }}>
            Eingefügte Bilder zählen mit. Größere Zeichnungen lehnt der Server beim Speichern ab.
          </small>
        </div>
      </SettingsCard>

      <SettingsCard title="Grooming und Folgetasks">
        <div>
          <label htmlFor="grooming_max_tasks" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Backlog-Grooming: Tasks je Sitzung (höchstens)
          </label>
          <InputNumber
            inputId="grooming_max_tasks"
            value={form.grooming_max_tasks ?? 80}
            onValueChange={(e) => setForm((prev) => ({ ...prev, grooming_max_tasks: e.value ?? 80 }))}
            min={5}
            max={300}
            step={10}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Hat der offene Backlog mehr Tasks, betrachtet eine Sitzung die ersten nach Nummer.</small>
        </div>
        <div>
          <label htmlFor="grooming_description_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Backlog-Grooming: Zeichen der Beschreibung je Task
          </label>
          <InputNumber
            inputId="grooming_description_chars"
            value={form.grooming_description_chars ?? 400}
            onValueChange={(e) => setForm((prev) => ({ ...prev, grooming_description_chars: e.value ?? 400 }))}
            min={0}
            max={4000}
            step={100}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">So viel von jeder Beschreibung sieht die KI. Mehr hilft beim Erkennen von Dubletten, kostet aber Kontext.</small>
        </div>
        <div>
          <label htmlFor="followup_tasks_max_per_run" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Umsetzung: Folgetasks höchstens pro Lauf (0 = aus)
          </label>
          <InputNumber
            inputId="followup_tasks_max_per_run"
            value={form.followup_tasks_max_per_run ?? 3}
            onValueChange={(e) => setForm((prev) => ({ ...prev, followup_tasks_max_per_run: e.value ?? 3 }))}
            min={0}
            max={10}
            step={1}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
      </SettingsCard>
    </>
  );
}
