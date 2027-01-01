import { useId, useState } from 'react';
import { AutoComplete } from 'primereact/autocomplete';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { Concept, ConceptJob } from '../types';

interface Props {
  concept: Concept;
  working: boolean;
  onConcept: (c: Concept) => void;
}

/** Der Worker liest höchstens 8 Dateien je Runde. */
const MAX_PATHS = 8;

/** Dateien und Ordner im Projekt-Repo suchen, die in jeder KI-Runde mit Vorrang mitgehen. */
export function ConceptFilePicker({ concept, working, onConcept }: Props) {
  const notify = useNotify();
  const inputId = useId();
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [message, setMessage] = useState('');
  const [saving, setSaving] = useState(false);
  const selected = concept.context_paths ?? [];

  const search = async (query: string) => {
    try {
      const res = await api.searchConceptFiles(concept.id, query);
      setSuggestions(res.items.filter((path) => !selected.includes(path)));
      setMessage(res.message);
    } catch (err: any) {
      setSuggestions([]);
      setMessage(err.message || 'Die Dateisuche ist fehlgeschlagen.');
    }
  };

  const save = async (paths: string[]) => {
    if (paths.length > MAX_PATHS) {
      notify.warn(`Höchstens ${MAX_PATHS} Dateien oder Ordner. Bitte zuerst einen Eintrag entfernen.`);
      return;
    }
    setSaving(true);
    try {
      onConcept(await api.setConceptContextPaths(concept.id, paths));
    } catch (err: any) {
      notify.error(err.message || 'Die Auswahl konnte nicht gespeichert werden.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="flex flex-wrap align-items-center gap-2" style={{ maxWidth: '100%' }}>
      <label htmlFor={inputId} className="text-600">
        Dateien und Ordner mitgeben (max. {MAX_PATHS}):
      </label>
      <AutoComplete
        inputId={inputId}
        multiple
        value={selected}
        suggestions={suggestions}
        completeMethod={(e) => void search(e.query)}
        onChange={(e) => void save((e.value as string[] | null) ?? [])}
        minLength={2}
        delay={300}
        showEmptyMessage
        emptyMessage={message || 'Keine passende Datei gefunden.'}
        placeholder={selected.length ? undefined : 'z. B. docs/ oder settings.py'}
        disabled={working || saving}
        className="p-inputtext-sm"
        style={{ minWidth: '16rem', maxWidth: '100%' }}
      />
    </div>
  );
}

/** Welche Dateien des Projekt-Repos in der letzten Runde wirklich im Prompt standen. */
export function ConceptFilesRead({ job }: { job?: ConceptJob }) {
  const files = job?.repo_files ?? [];
  const missing = job?.repo_missing ?? [];
  const requested = job?.repo_requested ?? [];
  if (files.length === 0 && missing.length === 0 && requested.length === 0) return null;
  return (
    <details className="w-full text-600" open={missing.length > 0}>
      <summary className="cursor-pointer">
        {`Letzte Runde: ${files.length} ${files.length === 1 ? 'Datei' : 'Dateien'} aus dem Projekt-Repo gelesen`}
      </summary>
      {requested.length > 0 && (
        <div className="mt-1" style={{ overflowWrap: 'anywhere' }}>{`Von der KI nachgefordert: ${requested.join(', ')}`}</div>
      )}
      <ul className="m-0 mt-1 pl-3">
        {files.map(({ path, cut }) => (
          <li key={path} style={{ overflowWrap: 'anywhere' }}>{cut ? `${path} (nur der Anfang)` : path}</li>
        ))}
        {missing.map((path) => (
          <li key={path} style={{ overflowWrap: 'anywhere' }}>{`${path} (gewählt, aber nicht gelesen)`}</li>
        ))}
      </ul>
    </details>
  );
}
