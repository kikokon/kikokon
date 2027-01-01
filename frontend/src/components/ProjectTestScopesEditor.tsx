import React from 'react';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import type { ProjectTestScopes, TestScopeRule } from '../types';

interface ProjectTestScopesEditorProps {
  value: ProjectTestScopes;
  disabled: boolean;
  onChange: (next: ProjectTestScopes) => void;
}

const linesToList = (text: string): string[] => (text === '' ? [] : text.split('\n'));

const listToLines = (items?: string[]): string => (items ?? []).join('\n');

const slugifyId = (label: string): string =>
  label
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 40);

export function normalizeScopesForPayload(value?: ProjectTestScopes): ProjectTestScopes {
  const scopes = (value?.scopes ?? [])
    .map((s) => ({
      id: (s.id || slugifyId(s.label)).trim().toLowerCase(),
      label: s.label.trim(),
      paths: (s.paths ?? []).map((p) => p.trim()).filter(Boolean),
      commands: (s.commands ?? []).map((c) => c.trim()).filter(Boolean),
      notes: (s.notes ?? '').trim(),
    }))
    .filter((s) => s.id || s.label || s.paths.length > 0 || s.commands.length > 0);

  const neutral_paths = (value?.neutral_paths ?? []).map((p) => p.trim()).filter(Boolean);
  const cross_reference_paths = (value?.cross_reference_paths ?? []).map((p) => p.trim()).filter(Boolean);

  if (scopes.length === 0 && neutral_paths.length === 0 && cross_reference_paths.length === 0) {
    return {};
  }
  return { scopes, neutral_paths, cross_reference_paths };
}

export const ProjectTestScopesEditor: React.FC<ProjectTestScopesEditorProps> = ({
  value,
  disabled,
  onChange,
}) => {
  const scopes = value.scopes ?? [];

  const updateScope = (index: number, patch: Partial<TestScopeRule>) => {
    const nextScopes = scopes.map((scope, idx) => (idx === index ? { ...scope, ...patch } : scope));
    onChange({ ...value, scopes: nextScopes });
  };

  const addScope = () => {
    onChange({
      ...value,
      scopes: [...scopes, { id: '', label: '', paths: [], commands: [], notes: '' }],
    });
  };

  const removeScope = (index: number) => {
    const nextScopes = scopes.filter((_, idx) => idx !== index);
    onChange(nextScopes.length === 0 ? {} : { ...value, scopes: nextScopes });
  };

  return (
    <div className="border-1 surface-border border-round p-3 flex flex-column gap-3" data-testid="project-test-scopes-editor">
      <div className="flex justify-content-between align-items-center gap-2 flex-wrap">
        <div>
          <div className="text-xs font-bold text-purple-700 uppercase">
            <i className="pi pi-sitemap mr-1" />
            Prüfbereiche nach geänderten Pfaden (optional)
          </div>
          <small className="text-500 block mt-1">
            Im KI-Lauf laufen dann nur die Prüfbefehle der betroffenen Teile. Ohne Konfiguration laufen immer alle Prüfbefehle.
          </small>
        </div>
        <Button
          type="button"
          size="small"
          outlined
          icon="pi pi-plus"
          label="Prüfbereich hinzufügen"
          disabled={disabled}
          onClick={addScope}
        />
      </div>

      {disabled && (
        <small className="text-500">Nur Administratoren (ADMIN) dürfen Prüfbereiche ändern.</small>
      )}

      {scopes.map((scope, index) => (
        <div key={index} className="surface-ground border-1 surface-border border-round p-2 flex flex-column gap-2">
          <div className="flex justify-content-between align-items-center gap-2">
            <span className="text-xs font-semibold text-700">Prüfbereich #{index + 1}</span>
            <Button
              type="button"
              icon="pi pi-trash"
              severity="danger"
              text
              size="small"
              aria-label={`Prüfbereich ${scope.label || index + 1} entfernen`}
              disabled={disabled}
              onClick={() => removeScope(index)}
            />
          </div>
          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor={`scope_label_${index}`} className="block text-xs font-semibold mb-1">
                Name
              </label>
              <InputText
                id={`scope_label_${index}`}
                className="w-full p-inputtext-sm"
                placeholder="z. B. Backend"
                value={scope.label}
                disabled={disabled}
                onChange={(e) => {
                  const label = e.target.value;
                  const patch: Partial<TestScopeRule> = { label };
                  if (!scope.id || scope.id === slugifyId(scope.label)) {
                    patch.id = slugifyId(label);
                  }
                  updateScope(index, patch);
                }}
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor={`scope_id_${index}`} className="block text-xs font-semibold mb-1">
                Kennung (für TW_SCOPE[...])
              </label>
              <InputText
                id={`scope_id_${index}`}
                className="w-full p-inputtext-sm font-mono"
                placeholder="z. B. backend"
                value={scope.id}
                disabled={disabled}
                onChange={(e) => updateScope(index, { id: e.target.value.toLowerCase() })}
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor={`scope_paths_${index}`} className="block text-xs font-semibold mb-1">
                Pfadmuster (eins je Zeile)
              </label>
              <InputTextarea
                id={`scope_paths_${index}`}
                className="w-full text-xs font-mono"
                rows={2}
                autoResize
                placeholder="z. B. backend/**"
                value={listToLines(scope.paths)}
                disabled={disabled}
                onChange={(e) => updateScope(index, { paths: linesToList(e.target.value) })}
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor={`scope_commands_${index}`} className="block text-xs font-semibold mb-1">
                Prüfbefehle (einer je Zeile)
              </label>
              <InputTextarea
                id={`scope_commands_${index}`}
                className="w-full text-xs font-mono"
                rows={2}
                autoResize
                placeholder="z. B. cd backend && python manage.py test --parallel auto"
                value={listToLines(scope.commands)}
                disabled={disabled}
                onChange={(e) => updateScope(index, { commands: linesToList(e.target.value) })}
              />
            </div>
            <div className="col-12">
              <label htmlFor={`scope_notes_${index}`} className="block text-xs font-semibold mb-1">
                Zusatzhinweis für diesen Teil (optional)
              </label>
              <InputTextarea
                id={`scope_notes_${index}`}
                className="w-full text-xs"
                rows={2}
                autoResize
                placeholder="z. B. Ersatzregeln bei parallelen Tests"
                value={scope.notes ?? ''}
                disabled={disabled}
                onChange={(e) => updateScope(index, { notes: e.target.value })}
              />
            </div>
          </div>
        </div>
      ))}

      {scopes.length > 0 && (
        <div className="grid">
          <div className="col-12 md:col-6">
            <label htmlFor="project_neutral_paths" className="block text-xs font-semibold mb-1">
              Neutrale Dateien (eins je Zeile)
            </label>
            <InputTextarea
              id="project_neutral_paths"
              className="w-full text-xs font-mono"
              rows={2}
              autoResize
              placeholder="z. B. CHANGELOG.md"
              value={listToLines(value.neutral_paths)}
              disabled={disabled}
              onChange={(e) => onChange({ ...value, neutral_paths: linesToList(e.target.value) })}
            />
            <small className="text-500 block mt-1">
              Ändern neben Dateien eines Teils die Zuordnung nicht. Sind nur neutrale Dateien geändert, laufen alle Teile.
            </small>
          </div>
          <div className="col-12 md:col-6">
            <label htmlFor="project_cross_ref_paths" className="block text-xs font-semibold mb-1">
              Querbezüge (eins je Zeile)
            </label>
            <InputTextarea
              id="project_cross_ref_paths"
              className="w-full text-xs font-mono"
              rows={2}
              autoResize
              placeholder="z. B. backend/VERSION"
              value={listToLines(value.cross_reference_paths)}
              disabled={disabled}
              onChange={(e) => onChange({ ...value, cross_reference_paths: linesToList(e.target.value) })}
            />
            <small className="text-500 block mt-1">
              Dateien, die ein anderer Teil beim Build oder in Tests liest – lösen immer alle Teile aus.
            </small>
          </div>
        </div>
      )}
    </div>
  );
};
