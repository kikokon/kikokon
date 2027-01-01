import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import type { InstallationEntry } from '../../types';
import { SettingsCard, useSettingsForm } from './settingsForm';

const LABEL = { display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' } as const;
const FIELDS: { key: keyof InstallationEntry; label: string; placeholder: string; maxLength: number }[] = [
  { key: 'name', label: 'Anzeigename', placeholder: 'z. B. Organisation Nord', maxLength: 80 },
  { key: 'organisations', label: 'Zusatz an der Rolle', placeholder: 'z. B. OKZ=TEST-02', maxLength: 1000 },
  { key: 'url', label: 'Adresse', placeholder: 'z. B. https://nord.example.org', maxLength: 300 },
];

/** Name der eigenen Organisation und Ziele für den Wechsel (TW-831). */
export function InstallationSettings() {
  const { form, setForm, canManage } = useSettingsForm();
  const entries = form.other_installations ?? [];
  const update = (change: (list: InstallationEntry[]) => InstallationEntry[]) =>
    setForm((prev) => ({ ...prev, other_installations: change(prev.other_installations ?? []) }));

  return (
    <SettingsCard title="Organisationen" subTitle="Wirkt nur bei Anmeldung über einen Proxy">
      <div>
        <label htmlFor="organisation_name" style={LABEL}>Name der Organisation dieser Installation</label>
        <InputText
          id="organisation_name"
          value={form.organisation_name ?? ''}
          onChange={(e) => setForm((prev) => ({ ...prev, organisation_name: e.target.value }))}
          placeholder="z. B. Organisation Mitte"
          maxLength={80}
          disabled={!canManage}
          style={{ width: '100%' }}
        />
        <small className="text-600">Steht in der Kopfzeile. Leer: der Wert aus KIKOKON_PROXY_ORGANISATIONS.</small>
      </div>
      <div>
        <div style={LABEL}>Weitere Installationen</div>
        <small className="text-600">
          Wer laut seinen Rollen auch für eine dieser Organisationen berechtigt ist, kann dorthin wechseln. Andere sehen den Eintrag
          nicht. Dafür muss KIKokon Rollen mit Zusatz auswerten (KIKOKON_PROXY_GROUP_FORMAT=parameters).
        </small>
      </div>
      {entries.map((entry, index) => (
        // Einträge haben keine eigene Kennung, und alle Felder sind gesteuert: Der Platz in der Liste genügt.
        <div
          key={index}
          role="group"
          aria-label={`Weitere Installation ${index + 1}`}
          className="flex flex-column gap-2 p-3 border-1 surface-border border-round"
        >
          {FIELDS.map(({ key, label, placeholder, maxLength }) => (
            <div key={key}>
              <label htmlFor={`installation-${index}-${key}`} style={LABEL}>{label}</label>
              <InputText
                id={`installation-${index}-${key}`}
                value={entry[key]}
                onChange={(e) => update((list) => list.map((item, i) => (i === index ? { ...item, [key]: e.target.value } : item)))}
                placeholder={placeholder}
                maxLength={maxLength}
                disabled={!canManage}
                style={{ width: '100%' }}
              />
            </div>
          ))}
          <Button
            type="button"
            text
            severity="danger"
            icon="pi pi-trash"
            label="Entfernen"
            aria-label={`Weitere Installation ${index + 1} entfernen`}
            className="align-self-start tw-touch-target"
            disabled={!canManage}
            onClick={() => update((list) => list.filter((_, i) => i !== index))}
          />
        </div>
      ))}
      <Button
        id="other_installations"
        type="button"
        outlined
        icon="pi pi-plus"
        label="Installation hinzufügen"
        className="align-self-start tw-touch-target"
        disabled={!canManage}
        onClick={() => update((list) => [...list, { organisations: '', name: '', url: '' }])}
      />
    </SettingsCard>
  );
}
