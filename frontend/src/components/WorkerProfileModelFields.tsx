import React, { useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import type { AIWorkerProfile, WorkerModels } from '../types';

const REASONING_EFFORT_OPTIONS = [
  { label: 'Standard der CLI', value: '' },
  { label: 'minimal', value: 'minimal' },
  { label: 'niedrig (low)', value: 'low' },
  { label: 'mittel (medium)', value: 'medium' },
  { label: 'hoch (high)', value: 'high' },
  { label: 'sehr hoch (xhigh)', value: 'xhigh' },
];

const TEST_POLL_MS = 2500;
const TEST_MAX_MS = 5 * 60 * 1000;

type TestState =
  | { phase: 'idle' }
  | { phase: 'running' }
  | { phase: 'done'; ok: boolean; text: string };

interface Props {
  profile: AIWorkerProfile;
  /** Modellliste der CLI dieses Profils; undefined, solange sie lädt oder nicht abrufbar ist. */
  models?: WorkerModels;
  /** Das Profil weicht vom gespeicherten Stand ab: Der Test liefe mit dem alten Stand. */
  unsaved: boolean;
  disabled?: boolean;
  onChange: (patch: Partial<AIWorkerProfile>) => void;
}

const modelItem = (option: { id: string; label: string }) => (
  <span>
    {option.id}
    {option.label && option.label !== option.id && <small className="text-600 ml-2">{option.label}</small>}
  </span>
);

/** Modell, Ausweichmodell und Denkaufwand eines Worker-Profils samt „Profil testen“. */
export const WorkerProfileModelFields: React.FC<Props> = ({ profile, models, unsaved, disabled = false, onChange }) => {
  const [test, setTest] = useState<TestState>({ phase: 'idle' });
  const cancelled = useRef(false);

  useEffect(() => {
    cancelled.current = false;
    return () => {
      cancelled.current = true;
    };
  }, []);

  const options = models?.models ?? [];
  const model = profile.model ?? '';
  const fallback = profile.fallback_model ?? '';
  const configDefault = models?.default ? `leer = Config der CLI (${models.default})` : 'leer = Standard der CLI';
  const isKnown = (value: string) => !value || options.length === 0 || options.some((o) => o.id === value);

  const runTest = async () => {
    setTest({ phase: 'running' });
    try {
      const started = await api.testWorkerProfile(profile.id);
      if (!started.success || !started.run_id) {
        setTest({ phase: 'done', ok: false, text: started.error || 'Der Test konnte nicht gestartet werden.' });
        return;
      }
      const deadline = Date.now() + TEST_MAX_MS;
      let run = await api.getExecutionRun(started.run_id);
      while (run.status === 'PENDING' && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, TEST_POLL_MS));
        if (cancelled.current) return;
        run = await api.getExecutionRun(started.run_id);
      }
      if (cancelled.current) return;
      if (run.status === 'PENDING') {
        setTest({ phase: 'done', ok: false, text: 'Der Test läuft noch. Das Ergebnis steht unter KI-Läufe.' });
      } else if (run.status === 'FAILED') {
        setTest({ phase: 'done', ok: false, text: (run.summary || 'Der Test ist fehlgeschlagen.').slice(0, 400) });
      } else {
        setTest({
          phase: 'done',
          ok: true,
          text: `Antwort erhalten nach ${Math.max(1, Math.round(run.total_duration_ms / 1000))} s. Verwendetes Modell: ${run.model_name}`,
        });
      }
    } catch (err) {
      if (!cancelled.current) {
        setTest({ phase: 'done', ok: false, text: (err as Error)?.message || 'Der Test ist fehlgeschlagen.' });
      }
    }
  };

  return (
    <div style={{ gridColumn: '1 / -1', minWidth: 0 }} data-testid={`worker-model-${profile.id}`}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 12rem), 1fr))', alignItems: 'end', gap: '0.75rem' }}>
        <div style={{ minWidth: 0 }}>
          <label className="block font-semibold text-sm mb-1" htmlFor={`worker-model-input-${profile.id}`}>
            Modell
            {!isKnown(model) && (
              <Tag value="nicht in der Liste" severity="warning" className="ml-2 text-xs" data-testid="model-unknown" />
            )}
          </label>
          <Dropdown
            inputId={`worker-model-input-${profile.id}`}
            value={model}
            options={options}
            optionLabel="id"
            optionValue="id"
            itemTemplate={modelItem}
            editable
            disabled={disabled}
            placeholder={configDefault}
            emptyMessage="Keine Modellliste geladen – Modell frei eintragen"
            onChange={(e) => onChange({ model: String(e.value ?? '').trim() })}
            style={{ width: '100%', minWidth: 0 }}
          />
        </div>
        {profile.adapter === 'claude' && (
          <div style={{ minWidth: 0 }}>
            <label className="block font-semibold text-sm mb-1" htmlFor={`worker-fallback-input-${profile.id}`}>
              Ausweichmodell
              {!isKnown(fallback) && <Tag value="nicht in der Liste" severity="warning" className="ml-2 text-xs" />}
            </label>
            <Dropdown
              inputId={`worker-fallback-input-${profile.id}`}
              value={fallback}
              options={options}
              optionLabel="id"
              optionValue="id"
              itemTemplate={modelItem}
              editable
              disabled={disabled}
              placeholder="leer = kein Ausweichen"
              emptyMessage="Keine Modellliste geladen – Modell frei eintragen"
              onChange={(e) => onChange({ fallback_model: String(e.value ?? '').trim() })}
              style={{ width: '100%', minWidth: 0 }}
            />
          </div>
        )}
        {profile.adapter === 'codex' && (
          <div style={{ minWidth: 0 }}>
            <label className="block font-semibold text-sm mb-1" htmlFor={`worker-effort-input-${profile.id}`}>Denkaufwand</label>
            <Dropdown
              inputId={`worker-effort-input-${profile.id}`}
              value={profile.reasoning_effort ?? ''}
              options={REASONING_EFFORT_OPTIONS}
              optionLabel="label"
              optionValue="value"
              disabled={disabled}
              onChange={(e) => onChange({ reasoning_effort: e.value ?? '' })}
              style={{ width: '100%', minWidth: 0 }}
            />
          </div>
        )}
        <div style={{ minWidth: 0 }}>
          <Button
            type="button"
            label="Profil testen"
            icon="pi pi-play"
            outlined
            size="small"
            loading={test.phase === 'running'}
            disabled={disabled || unsaved || !profile.enabled || test.phase === 'running'}
            onClick={runTest}
          />
        </div>
      </div>
      {unsaved && (
        <small className="text-600 block mt-1">Geändert. Zum Testen zuerst speichern, der Test nutzt den gespeicherten Stand.</small>
      )}
      {test.phase === 'running' && (
        <small className="text-600 block mt-1">Mini-Lauf „Antworte nur mit ok“ läuft auf dem Worker. Er erscheint auch unter KI-Läufe.</small>
      )}
      {test.phase === 'done' && (
        <Message severity={test.ok ? 'success' : 'error'} text={test.text} className="mt-2 w-full justify-content-start" data-testid="profile-test-result" />
      )}
    </div>
  );
};
