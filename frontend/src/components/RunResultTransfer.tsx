import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import type { AgentExecutionRun, Task } from '../types';

interface Props {
  run: AgentExecutionRun;
  /** Task, zu dem der Lauf gehört – Vorauswahl und Herkunftsangabe im Kommentar */
  taskId?: string | null;
}

/** „Ergebnis übernehmen“: hängt das vollständige Laufergebnis als Kommentar an einen gewählten Task. */
export function RunResultTransfer({ run, taskId }: Props) {
  const notify = useNotify();
  const { currentUser } = useUser();
  const [open, setOpen] = useState(false);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [targetId, setTargetId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open || tasks.length > 0) return;
    api
      .getTasks({ limit: 1000 })
      .then((list) => setTasks(list.filter((t) => t.status !== 'WONT_DO')))
      .catch((err: any) => notify.error(err.message || 'Tasks konnten nicht geladen werden.'));
  }, [open, tasks.length, notify]);

  const source = tasks.find((t) => t.id === taskId);
  const options = tasks
    .filter((t) => t.id !== taskId)
    .map((t) => ({ label: `${t.task_key ? `${t.task_key} · ` : ''}${t.title}`, value: t.id }));

  const transfer = async () => {
    if (!targetId) return;
    setBusy(true);
    try {
      const origin = source?.task_key ? `${source.task_key}, ` : '';
      const date = run.created_at ? new Date(run.created_at).toLocaleDateString('de-DE') : '';
      await api.postComment({
        task_id: targetId,
        author_name: currentUser.display_name,
        // Ergebnis eines KI-Laufs: Kontext für die Umsetzung des Ziel-Tasks, kein Auftrag
        kind: 'VORPRUEFUNG',
        content: `**Ergebnis übernommen** (${origin}KI-Lauf „${run.title}“, ${run.model_name}${date ? `, ${date}` : ''})\n\n${run.summary}`,
      });
      const target = tasks.find((t) => t.id === targetId);
      notify.success(`Ergebnis als Kommentar an ${target?.task_key || 'den Task'} gehängt.`);
      setOpen(false);
      setTargetId(null);
    } catch (err: any) {
      notify.error(err.message || 'Übernehmen fehlgeschlagen.');
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <Button
        type="button"
        size="small"
        outlined
        icon="pi pi-share-alt"
        label="Ergebnis übernehmen"
        tooltip="Hängt das vollständige Ergebnis als Kommentar an einen anderen Task (z. B. die übergeordnete Story)."
        onClick={() => setOpen(true)}
      />
    );
  }
  return (
    <div className="flex flex-wrap align-items-center gap-2" data-testid="run-transfer">
      <Dropdown
        value={targetId}
        options={options}
        optionValue="value"
        onChange={(e) => setTargetId(e.value ?? null)}
        placeholder="Ziel-Task wählen"
        filter
        className="p-inputtext-sm"
        style={{ minWidth: '18rem' }}
        aria-label="Ziel-Task"
      />
      <Button type="button" size="small" icon="pi pi-check" label="Als Kommentar anhängen" disabled={!targetId} loading={busy} onClick={() => void transfer()} />
      <Button type="button" size="small" text label="Abbrechen" onClick={() => setOpen(false)} />
    </div>
  );
}
