import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Checkbox } from 'primereact/checkbox';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type { ManagedSkill, SkillPhase } from '../types';

const PHASE_OPTIONS: Array<{ label: string; value: SkillPhase }> = [
  { label: 'Schärfung', value: 'REFINEMENT' },
  { label: 'Umsetzung', value: 'IMPLEMENTATION' },
  { label: 'Prüfung', value: 'REVIEW' },
  { label: 'Jede Phase', value: 'ANY' },
];
const phaseLabel = (phase?: string) => PHASE_OPTIONS.find((o) => o.value === phase)?.label ?? 'Jede Phase';

type Editor =
  | { mode: 'create'; id: string; name: string; phase: SkillPhase; instruction: string }
  | { mode: 'edit'; skill: ManagedSkill; name: string; phase: SkillPhase; instruction: string }
  | { mode: 'import'; markdown: string; filename: string; phase: SkillPhase; overwrite: boolean };

/**
 * Verwaltung der KI-Skills (TW-11). Eingebaute Skills lassen sich im Text anpassen und zurücksetzen,
 * aber nicht löschen; eigene lassen sich anlegen, ändern, abschalten, löschen und aus einer SKILL.md importieren.
 */
export function SkillsManager() {
  const notify = useNotify();
  const [skills, setSkills] = useState<ManagedSkill[]>([]);
  const [limit, setLimit] = useState(6000);
  const [loading, setLoading] = useState(true);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    try {
      const [list, limits] = await Promise.all([api.listManagedSkills(), api.getSkillLimits()]);
      setSkills(list);
      setLimit(limits.max_instruction_chars);
    } catch (err: any) {
      notify.error(err.message || 'Skills konnten nicht geladen werden.');
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const open = (next: Editor) => {
    setError('');
    setEditor(next);
  };

  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setError('');
    try {
      await action();
      notify.success(done);
      setEditor(null);
      await load();
    } catch (err: any) {
      setError(err.message || 'Das hat nicht geklappt.');
    } finally {
      setBusy(false);
    }
  };

  const save = () => {
    if (!editor) return;
    if (editor.mode === 'create') {
      void run(
        () => api.createSkill({ id: editor.id.trim().toLowerCase(), name: editor.name.trim(), phase: editor.phase, instruction: editor.instruction }),
        `Skill „${editor.name.trim()}“ wurde angelegt.`,
      );
    } else if (editor.mode === 'edit') {
      const body = editor.skill.builtin
        ? { name: editor.name.trim(), instruction: editor.instruction }
        : { name: editor.name.trim(), phase: editor.phase, instruction: editor.instruction };
      void run(() => api.updateSkill(editor.skill.id, body), `Skill „${editor.name.trim()}“ wurde gespeichert.`);
    } else {
      void run(
        () => api.importSkill({ markdown: editor.markdown, filename: editor.filename, phase: editor.phase, overwrite: editor.overwrite }),
        'Skill wurde importiert.',
      );
    }
  };

  const act = async (action: () => Promise<unknown>, done: string) => {
    try {
      await action();
      notify.success(done);
      await load();
    } catch (err: any) {
      notify.error(err.message || 'Das hat nicht geklappt.');
    }
  };

  const confirmDelete = (skill: ManagedSkill) =>
    confirmDialog({
      header: 'Skill löschen?',
      message: `„${skill.name}“ wird gelöscht. Tasks, die diesen Skill nutzen, fallen auf „Kein spezifischer Skill“ zurück.`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: () =>
        void act(async () => {
          const res = await api.deleteSkill(skill.id);
          if (res.tasks_reset > 0) notify.info(`${res.tasks_reset} Task(s) nutzen jetzt keinen spezifischen Skill mehr.`);
        }, `Skill „${skill.name}“ wurde gelöscht.`),
    });

  const confirmReset = (skill: ManagedSkill) =>
    confirmDialog({
      header: 'Auf den ausgelieferten Text zurücksetzen?',
      message: `Die Anpassung an „${skill.name}“ geht verloren.`,
      icon: 'pi pi-undo',
      acceptLabel: 'Zurücksetzen',
      rejectLabel: 'Abbrechen',
      accept: () => void act(() => api.resetSkill(skill.id), `„${skill.name}“ ist wieder im Auslieferungszustand.`),
    });

  const readFile = async (file: File | undefined) => {
    if (!file || editor?.mode !== 'import') return;
    const text = await file.text();
    setEditor({ ...editor, markdown: text, filename: file.name });
  };

  const text = editor ? (editor.mode === 'import' ? editor.markdown : editor.instruction) : '';
  const tooLong = editor?.mode !== 'import' && text.length > limit;

  return (
    <div className="flex flex-column gap-3" data-testid="skills-manager">
      <ConfirmDialog />
      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
        <p className="m-0 text-sm text-700 line-height-3" style={{ maxWidth: '52rem' }}>
          Ein Skill ist eine Arbeitsanweisung, die KIKokon dem KI-Auftrag voranstellt. Die eingebauten Skills
          bleiben immer vorhanden, weil Automatiklauf und Ableitung sich auf sie verlassen; ihren Text können Sie
          anpassen und wieder zurücksetzen. Eigene Skills legen Sie an oder importieren sie aus einer SKILL.md.
        </p>
        <div className="flex gap-2">
          <Button
            type="button"
            size="small"
            outlined
            icon="pi pi-file-import"
            label="SKILL.md importieren"
            onClick={() => open({ mode: 'import', markdown: '', filename: '', phase: 'ANY', overwrite: false })}
          />
          <Button
            type="button"
            size="small"
            icon="pi pi-plus"
            label="Eigener Skill"
            onClick={() => open({ mode: 'create', id: '', name: '', phase: 'ANY', instruction: '' })}
          />
        </div>
      </div>

      {loading ? (
        <span className="text-sm text-600">Lade…</span>
      ) : (
        <ul className="list-none p-0 m-0 flex flex-column gap-2" aria-label="KI-Skills">
          {skills.map((skill) => (
            <li key={skill.id} className="p-2 border-1 surface-border border-round bg-white flex flex-wrap align-items-center justify-content-between gap-2" data-testid={`skill-${skill.id}`}>
              <div className="flex flex-column gap-1 min-w-0">
                <div className="flex flex-wrap align-items-center gap-2">
                  <span className="font-semibold">{skill.name}</span>
                  <code className="text-xs text-600" style={{ overflowWrap: 'anywhere' }}>{skill.id}</code>
                  <Tag value={phaseLabel(skill.phase)} severity="info" />
                  {skill.builtin ? <Tag value="eingebaut" severity="secondary" /> : <Tag value="eigener Skill" severity="success" />}
                  {skill.customized && <Tag value="Text angepasst" severity="warning" />}
                  {!skill.builtin && skill.is_enabled === false && <Tag value="abgeschaltet" severity="danger" />}
                  {skill.is_implementation_default && <Tag value="Standard für Umsetzung" severity="secondary" />}
                </div>
                <span className="text-xs text-600" style={{ overflowWrap: 'anywhere' }}>
                  {skill.token_weight}
                  {skill.source ? ` · ${skill.source}` : ''}
                  {skill.updated_by ? ` · zuletzt geändert von ${skill.updated_by}` : ''}
                </span>
              </div>
              <div className="flex gap-1">
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-pencil"
                  label="Bearbeiten"
                  onClick={() =>
                    open({ mode: 'edit', skill, name: skill.name, phase: (skill.phase ?? 'ANY') as SkillPhase, instruction: skill.instruction })
                  }
                />
                {skill.builtin && skill.customized && (
                  <Button type="button" size="small" text severity="secondary" icon="pi pi-undo" label="Zurücksetzen" onClick={() => confirmReset(skill)} />
                )}
                {!skill.builtin && (
                  <>
                    <Button
                      type="button"
                      size="small"
                      text
                      severity="secondary"
                      label={skill.is_enabled === false ? 'Einschalten' : 'Abschalten'}
                      onClick={() =>
                        void act(
                          () => api.updateSkill(skill.id, { is_enabled: skill.is_enabled === false }),
                          skill.is_enabled === false ? `„${skill.name}“ ist wieder wählbar.` : `„${skill.name}“ ist abgeschaltet.`,
                        )
                      }
                    />
                    <Button type="button" size="small" text severity="danger" icon="pi pi-trash" aria-label={`${skill.name} löschen`} onClick={() => confirmDelete(skill)} />
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      <Dialog
        header={
          editor?.mode === 'create'
            ? 'Eigenen Skill anlegen'
            : editor?.mode === 'import'
            ? 'SKILL.md importieren'
            : `Skill bearbeiten: ${editor?.mode === 'edit' ? editor.skill.name : ''}`
        }
        visible={Boolean(editor)}
        style={{ width: '760px', maxWidth: '96vw' }}
        onHide={() => setEditor(null)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" label="Abbrechen" text onClick={() => setEditor(null)} />
            <Button
              type="button"
              icon="pi pi-check"
              label={editor?.mode === 'import' ? 'Importieren' : 'Speichern'}
              loading={busy}
              disabled={tooLong}
              onClick={save}
            />
          </div>
        }
      >
        {editor && (
          <div className="flex flex-column gap-3 text-sm">
            {error && <Message severity="error" text={error} className="w-full justify-content-start" />}
            {editor.mode === 'edit' && editor.skill.builtin && (
              <Message
                severity="info"
                className="w-full justify-content-start"
                text="Eingebauter Skill: Kennung und Phase sind fest. Sie ändern nur Name und Text."
              />
            )}
            {editor.mode === 'create' && (
              <div>
                <label htmlFor="skill-id" className="font-semibold block mb-1">Kennung *</label>
                <InputText
                  id="skill-id"
                  value={editor.id}
                  onChange={(e) => setEditor({ ...editor, id: e.target.value })}
                  placeholder="z. B. land-musterland-standard"
                  className="w-full"
                />
                <small className="text-600">Kleinbuchstaben, Ziffern und Bindestriche, 3 bis 40 Zeichen. Lässt sich später nicht ändern.</small>
              </div>
            )}
            {editor.mode !== 'import' && (
              <div>
                <label htmlFor="skill-name" className="font-semibold block mb-1">Name *</label>
                <InputText
                  id="skill-name"
                  value={editor.name}
                  onChange={(e) => setEditor({ ...editor, name: e.target.value })}
                  placeholder="z. B. Standards des Landes Musterland"
                  className="w-full"
                />
              </div>
            )}
            {!(editor.mode === 'edit' && editor.skill.builtin) && (
              <div>
                <label htmlFor="skill-phase" className="font-semibold block mb-1">Phase</label>
                <Dropdown
                  inputId="skill-phase"
                  value={editor.phase}
                  options={PHASE_OPTIONS}
                  optionLabel="label"
                  optionValue="value"
                  onChange={(e) => setEditor({ ...editor, phase: e.value })}
                  className="w-full"
                />
                <small className="text-600">
                  Ein Skill der Phase „Schärfung“ plant nur. KIKokon stellt ihn beim Start der Umsetzung auf den Standard-Skill um.
                </small>
              </div>
            )}
            {editor.mode === 'import' && (
              <div className="flex flex-wrap align-items-center gap-2">
                <input
                  ref={fileInput}
                  type="file"
                  accept=".md,.markdown,.txt"
                  className="hidden"
                  aria-label="SKILL.md auswählen"
                  onChange={(e) => {
                    void readFile(e.target.files?.[0]);
                    e.target.value = '';
                  }}
                />
                <Button type="button" size="small" outlined icon="pi pi-upload" label="Datei wählen" onClick={() => fileInput.current?.click()} />
                {editor.filename && <Tag value={editor.filename} icon="pi pi-file" severity="info" />}
                <div className="flex align-items-center gap-2">
                  <Checkbox inputId="skill-overwrite" checked={editor.overwrite} onChange={(e) => setEditor({ ...editor, overwrite: Boolean(e.checked) })} />
                  <label htmlFor="skill-overwrite">Gleichnamigen eigenen Skill überschreiben</label>
                </div>
              </div>
            )}
            <div>
              <label htmlFor="skill-text" className="font-semibold block mb-1">
                {editor.mode === 'import' ? 'Inhalt der SKILL.md *' : 'Anweisung an die KI *'}
              </label>
              <InputTextarea
                id="skill-text"
                value={text}
                onChange={(e) =>
                  setEditor(editor.mode === 'import' ? { ...editor, markdown: e.target.value } : { ...editor, instruction: e.target.value })
                }
                rows={12}
                className={`w-full font-mono text-xs${tooLong ? ' p-invalid' : ''}`}
                placeholder={
                  editor.mode === 'import'
                    ? '---\nname: Mein Skill\ndescription: Wofür er da ist\n---\n# Mein Skill\n\n1. Erster Schritt …'
                    : 'z. B. SKILL: CODE REVIEW\n1. Lies den Diff vollständig.\n2. Nenne Risiken und fehlende Tests.'
                }
              />
              <small className={tooLong ? 'p-error' : 'text-600'}>
                {text.length} von höchstens {limit} Zeichen{editor.mode === 'import' ? ' (gezählt wird die fertige Anweisung)' : ''}. Der Text geht in jeden KI-Auftrag, der diesen Skill nutzt.
              </small>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
}
