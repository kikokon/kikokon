import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { MultiSelect } from 'primereact/multiselect';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { Application, Concept } from '../types';

interface Props {
  concept: Concept;
  working: boolean;
  onConcept: (c: Concept) => void;
}

/**
 * Was die KI im Konzept zusätzlich prüfen darf: verwandte Anwendungen aus dem Inventar (Repos lesend)
 * und ein Prüfauftrag für die offenen „nicht geprüft“-Punkte der letzten Antwort.
 */
export function ConceptContextControls({ concept, working, onConcept }: Props) {
  const notify = useNotify();
  const [apps, setApps] = useState<Application[]>([]);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api
      .getApplications()
      .then(setApps)
      .catch(() => setApps([]));
  }, []);

  const options = apps.map((a) => ({
    label: a.git_url ? a.name : `${a.name} (ohne Repo)`,
    value: a.id,
  }));
  const openPoints = concept.open_check_points ?? [];

  const saveRelated = async (ids: string[]) => {
    setSaving(true);
    try {
      onConcept(await api.setConceptRelated(concept.id, ids.slice(0, 3)));
    } catch (err: any) {
      notify.error(err.message || 'Verwandte Anwendungen konnten nicht gespeichert werden.');
    } finally {
      setSaving(false);
    }
  };

  const verify = async () => {
    try {
      onConcept(await api.verifyConceptOpenPoints(concept.id));
      notify.info('Prüfauftrag gestartet. Das Ergebnis erscheint als neue Antwort im Verlauf.');
    } catch (err: any) {
      notify.error(err.message || 'Prüfauftrag konnte nicht gestartet werden.');
    }
  };

  return (
    <div className="flex flex-wrap align-items-center gap-2 text-xs">
      <label htmlFor="concept-related" className="text-600">
        Verwandte Anwendungen (Repos lesend, max. 3):
      </label>
      <MultiSelect
        inputId="concept-related"
        value={concept.related_application_ids ?? []}
        options={options}
        optionLabel="label"
        optionValue="value"
        onChange={(e) => void saveRelated(e.value as string[])}
        selectionLimit={3}
        filter
        display="chip"
        placeholder="z. B. Heizungs-App"
        disabled={working || saving}
        className="p-inputtext-sm"
        style={{ minWidth: '16rem', maxWidth: '100%' }}
      />
      {openPoints.length > 0 && (
        <Button
          type="button"
          size="small"
          outlined
          icon="pi pi-check-square"
          label={`Offene Prüfpunkte prüfen (${openPoints.length})`}
          title={openPoints.join('\n')}
          disabled={working}
          onClick={() => void verify()}
        />
      )}
    </div>
  );
}
