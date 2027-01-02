import { useEffect, useState } from 'react';
import { InputSwitch } from 'primereact/inputswitch';
import { Button } from 'primereact/button';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { MultiSelect } from 'primereact/multiselect';
import { api } from '../../api/client';
import { useActiveProject } from '../../context/ProjectContext';
import { useNotify } from '../../context/ToastContext';
import type { ManagedWorker, Project, WorkerOperatingState, WorkerRepoSetup, WorkerSettingsInput } from '../../types';
import { formatDateTime } from '../../utils/dateTime';
import { SettingsCard, useSettingsForm, WorkerLoadError } from './settingsForm';

const emptyWorker: WorkerSettingsInput = {
  auto_ensure_repo: false, always_on: false,
  name: '', address: '', max_parallel: 1, repo_root: '', wol_mac: '', wol_broadcast: null, project_ids: [],
};

/** Weicht eine Eingabe vom gespeicherten Stand ab? Die Reihenfolge der Projekte zählt nicht. */
function hasChanges(changes: Partial<WorkerSettingsInput>, saved: Partial<WorkerSettingsInput>) {
  const text = (value: unknown) => JSON.stringify(Array.isArray(value) ? [...value].sort() : value ?? '');
  return Object.entries(changes).some(([key, value]) => text(value) !== text(saved[key as keyof WorkerSettingsInput]));
}

function WorkerEditor({ worker, busy, onSave, onCancel }: {
  worker: ManagedWorker | null;
  busy: boolean;
  onSave: (data: Partial<WorkerSettingsInput>) => void;
  onCancel: () => void;
}) {
  const { projects } = useActiveProject();
  const [changes, setChanges] = useState<Partial<WorkerSettingsInput>>({});
  const { setWorkerDirty } = useSettingsForm();
  const values = { ...emptyWorker, ...worker, ...changes };
  const dirty = hasChanges(changes, { ...emptyWorker, ...worker });
  useEffect(() => {
    setWorkerDirty(dirty);
    return () => setWorkerDirty(false);
  }, [dirty, setWorkerDirty]);
  const addressChanged = worker && worker.address !== values.address.trim();
  const needsToken = addressChanged && worker.token_set;
  const update = (patch: Partial<WorkerSettingsInput>) => setChanges((prev) => ({ ...prev, ...patch }));
  const save = () => {
    const data = worker ? { ...changes } : { ...emptyWorker, ...changes };
    if (data.name !== undefined) data.name = data.name.trim();
    if (data.address !== undefined) data.address = data.address.trim();
    if (!data.token) delete data.token;
    onSave(data);
  };

  return (
    <fieldset disabled={busy} className="border-1 surface-border border-round p-3 m-0">
      <legend>{worker ? 'Worker bearbeiten' : 'Worker hinzufügen'}</legend>
      <div className="grid">
        <div className="col-12 md:col-6">
          <label htmlFor="managed-worker-name" className="block mb-1">Name</label>
          <InputText id="managed-worker-name" className="w-full" value={values.name}
            onChange={(e) => update({ name: e.target.value })} />
        </div>
        <div className="col-12 md:col-6">
          <label htmlFor="managed-worker-address" className="block mb-1">Adresse</label>
          <InputText id="managed-worker-address" className="w-full" value={values.address}
            onChange={(e) => update({ address: e.target.value })} />
        </div>
        <div className="col-12 md:col-6">
          <label htmlFor="managed-worker-token" className="block mb-1">Token</label>
          <InputText id="managed-worker-token" type="password" autoComplete="new-password" className="w-full"
            value={changes.token ?? ''} onChange={(e) => update({ token: e.target.value })} />
          {addressChanged ? (
            <Message severity="warn" text="Adresse geändert. Bitte Token neu eingeben." />
          ) : worker?.token_set && (
            <small className="block mt-1">gesetzt{worker.token_set_at && ` am ${formatDateTime(worker.token_set_at)}`}</small>
          )}
        </div>
        <div className="col-12 md:col-6">
          <label htmlFor="managed-worker-limit" className="block mb-1">Höchstzahl paralleler Läufe</label>
          <InputNumber inputId="managed-worker-limit" min={1} useGrouping={false} className="w-full"
            inputClassName="w-full" value={values.max_parallel}
            onValueChange={(e) => update({ max_parallel: e.value ?? 1 })} />
        </div>
        <div className="col-12">
          <label htmlFor="managed-worker-root" className="block mb-1">Repo-Wurzel</label>
          <InputText id="managed-worker-root" className="w-full" value={values.repo_root}
            onChange={(e) => update({ repo_root: e.target.value })} />
        </div>
        <div className="col-12">
          <div className="flex align-items-center gap-2">
            <InputSwitch inputId="managed-worker-auto-repo" checked={values.auto_ensure_repo}
              onChange={(e) => update({ auto_ensure_repo: e.value })} />
            <label htmlFor="managed-worker-auto-repo">Fehlende Repos automatisch anlegen</label>
          </div>
          <small>Der Worker klont fehlende Repos beim Start in seine Repo-Wurzel. Ausgeschaltet richtet ein ADMIN das Repo vorab ein.</small>
        </div>
        <div className="col-12">
          <div className="flex align-items-center gap-2">
            <InputSwitch inputId="managed-worker-always-on" checked={values.always_on}
              onChange={(e) => update({ always_on: e.value })} />
            <label htmlFor="managed-worker-always-on">Läuft dauerhaft</label>
          </div>
          <small>Für Worker ohne Ruhezustand, zum Beispiel im Cluster. KIKokon fragt sie regelmäßig ab, weckt sie nie und behandelt jeden Ausfall als Fehler.</small>
        </div>
        {!values.always_on && (
          <>
            <div className="col-12 md:col-6">
              <label htmlFor="managed-worker-mac" className="block mb-1">Wake-on-LAN MAC-Adresse</label>
              <InputText id="managed-worker-mac" className="w-full" value={values.wol_mac}
                onChange={(e) => update({ wol_mac: e.target.value })} />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="managed-worker-broadcast" className="block mb-1">Wake-on-LAN Broadcast-Adresse</label>
              <InputText id="managed-worker-broadcast" className="w-full" value={values.wol_broadcast ?? ''}
                onChange={(e) => update({ wol_broadcast: e.target.value || null })} />
            </div>
          </>
        )}
        <div className="col-12">
          <label htmlFor="managed-worker-projects" className="block mb-1">Projekte</label>
          <MultiSelect inputId="managed-worker-projects" className="w-full" options={projects}
            optionLabel="name" optionValue="id" value={values.project_ids} display="chip" filter
            placeholder="Projekte auswählen" onChange={(e) => update({ project_ids: e.value })} />
        </div>
      </div>
      <div className="flex flex-wrap gap-2 mt-3">
        <Button type="button" label="Worker speichern" loading={busy} onClick={save}
          disabled={!values.name.trim() || !values.address.trim() || Boolean(needsToken && !changes.token)} />
        <Button type="button" label="Abbrechen" text onClick={onCancel} />
      </div>
    </fieldset>
  );
}

function RepoSetupButton({ worker, project }: { worker: ManagedWorker; project: Project }) {
  const [setup, setSetup] = useState<WorkerRepoSetup | undefined>(worker.repo_setups?.[project.id]);
  const running = setup?.status === 'RUNNING';
  const fail = (err: unknown) => setSetup({
    status: 'FAILED', message: err instanceof Error ? err.message : 'Repo konnte nicht angelegt werden.',
  });

  useEffect(() => {
    if (!running) return;
    let active = true;
    const timer = setTimeout(() => {
      api.getWorkerRepoSetup(worker.id, project.id).then(
        (result) => { if (active) setSetup(result); },
        (err) => { if (active) fail(err); },
      );
    }, 2000);
    return () => { active = false; clearTimeout(timer); };
  }, [setup, running, worker.id, project.id]);

  const start = () => {
    setSetup({ status: 'RUNNING', message: 'Repo wird angelegt …' });
    api.setupWorkerRepo(worker.id, project.id).then(setSetup, fail);
  };
  return (
    <div className="flex flex-wrap align-items-center gap-2">
      <span>{project.name}</span>
      <Button type="button" label="Repo auf Worker anlegen" size="small" outlined loading={running} onClick={start} />
      {setup?.message && <small role="status" className={setup.status === 'FAILED' ? 'text-red-600' : ''}>{setup.message}</small>}
    </div>
  );
}

const WORKER_DIALOG = 'worker-management';

const STATE_LABELS: Record<WorkerOperatingState, string> = {
  ACTIVE: 'Normalbetrieb',
  DRAINING: 'Wird geleert · nimmt keine neuen Läufe an',
  OFF: 'Absichtlich aus · keine neuen Läufe, keine Ausfallmeldung',
};

const AUTOMATIC_LABELS: Partial<Record<WorkerOperatingState, string>> = {
  DRAINING: 'Wird automatisch geleert · nimmt keine neuen Läufe an',
  OFF: 'Automatisch aus · startet bei Bedarf',
};

const stateLabel = (worker: ManagedWorker) =>
  (worker.state_automatic && AUTOMATIC_LABELS[worker.operating_state]) || STATE_LABELS[worker.operating_state];

/** Ein automatisch ausgeschalteter Worker lässt sich auch dauerhaft, also von Hand, ausschalten. */
const stateActions = (worker: ManagedWorker) => STATE_ACTIONS.filter((action) =>
  action.from.includes(worker.operating_state)
  || (action.state === 'OFF' && worker.operating_state === 'OFF' && worker.state_automatic));

const STATE_ACTIONS: { state: WorkerOperatingState; label: string; from: WorkerOperatingState[]; question?: string }[] = [
  {
    state: 'DRAINING', label: 'Leeren', from: ['ACTIVE'],
    question: 'Der Worker nimmt keine neuen Läufe mehr an. Laufende und an ihn gebundene Läufe werden zu Ende geführt.',
  },
  {
    state: 'OFF', label: 'Ausschalten', from: ['ACTIVE', 'DRAINING'],
    question: 'KIKokon startet dort nichts mehr, weckt den Worker nicht und meldet keinen Ausfall. '
      + 'Das geht nur, wenn kein Lauf mehr offen ist. Den Rechner oder Pod schaltet KIKokon nicht ab.',
  },
  { state: 'ACTIVE', label: 'Normalbetrieb', from: ['DRAINING', 'OFF'] },
];

const agentsText = ({ agents = [] }: ManagedWorker) => {
  const names = (installed: boolean | null) => agents.filter((agent) => agent.installed === installed)
    .map((agent) => agent.label).join(', ');
  const [present, missing, unknown] = [names(true), names(false), names(null)];
  if (!present && !missing) return 'unbekannt';
  return [present, missing && `Nicht installiert: ${missing}`, unknown && `Unbekannt: ${unknown}`].filter(Boolean).join(' · ');
};

function HoldReasons({ worker }: { worker: ManagedWorker }) {
  if (!worker.hold_reasons.length) return <small>Wird gerade nicht gebraucht</small>;
  return (
    <small>
      Wird noch gebraucht:
      <ul className="m-0 pl-3" aria-label={`${worker.name} wird noch gebraucht`}>
        {worker.hold_reasons.map((reason) => <li key={reason.text}>{reason.text}</li>)}
      </ul>
    </small>
  );
}

/** Ausschalten löscht nichts. Was auf dem Worker liegt, ist bis zum Einschalten aber nicht erreichbar. */
function questionFor(worker: ManagedWorker, state: WorkerOperatingState, question: string) {
  const remaining = worker.hold_reasons.filter((reason) => !reason.blocks_off);
  if (state !== 'OFF' || !remaining.length) return question;
  return (
    <div>
      <p className="mt-0">{question}</p>
      Bleibt auf dem Worker liegen:
      <ul className="mb-0">{remaining.map((reason) => <li key={reason.text}>{reason.text}</li>)}</ul>
    </div>
  );
}

export function WorkerManagement() {
  const notify = useNotify();
  const { projects } = useActiveProject();
  const { workers, setWorkers, editingWorker: editing, setEditingWorker: setEditing } = useSettingsForm();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [deleteError, setDeleteError] = useState<{ id: number; text: string }>();
  const [orderGap, setOrderGap] = useState(false);

  const persist = async (request: () => Promise<ManagedWorker[]>) => {
    setBusy(true);
    setError('');
    try {
      setWorkers(await request());
      setEditing(undefined);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Worker konnte nicht gespeichert werden.');
    } finally {
      setBusy(false);
    }
  };

  const move = (index: number, direction: number) => {
    if (!workers) return;
    const ids = workers.map((worker) => worker.id);
    const target = index + direction;
    [ids[index], ids[target]] = [ids[target], ids[index]];
    void persist(async () => {
      const ordered = await api.orderWorkers(ids);
      setOrderGap(false);
      return ordered;
    });
  };

  const changeState = async (worker: ManagedWorker, state: WorkerOperatingState) => {
    if (!workers) return;
    setBusy(true);
    try {
      const saved = await api.setWorkerState(worker.id, state);
      setWorkers(workers.map((item) => item.id === saved.id ? saved : item));
      notify.success(`${saved.name}: ${stateLabel(saved)}`);
    } catch (err) {
      notify.error(err instanceof Error ? err.message : 'Der Betriebszustand konnte nicht geändert werden.');
    } finally {
      setBusy(false);
    }
  };

  const requestState = (worker: ManagedWorker, { state, label, question }: typeof STATE_ACTIONS[number]) => {
    if (!question) {
      void changeState(worker, state);
      return;
    }
    confirmDialog({
      tagKey: WORKER_DIALOG, header: `${worker.name}: ${label}?`, message: questionFor(worker, state, question),
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: label, rejectLabel: 'Abbrechen', accept: () => void changeState(worker, state),
    });
  };

  /** Schließt Lücken nach dem Löschen. Es zählt die Reihenfolge auf dem Server, nicht die vielleicht veraltete Ansicht. */
  const closeOrderGap = async () => {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        const current = await api.listWorkers();
        setWorkers(current);
        if (current.some((item, index) => item.position !== index + 1)) {
          setWorkers(await api.orderWorkers(current.map((item) => item.id)));
        }
        setOrderGap(false);
        return;
      } catch {
        // Einmal mit frisch geladener Liste wiederholen, danach entscheidet der Mensch.
      }
    }
    setOrderGap(true);
  };

  const retryOrder = async () => {
    setBusy(true);
    await closeOrderGap();
    setBusy(false);
  };

  const remove = async (worker: ManagedWorker) => {
    setBusy(true);
    setDeleteError(undefined);
    try {
      await api.deleteWorker(worker.id);
      setWorkers((prev) => prev?.filter((item) => item.id !== worker.id) ?? prev);
      notify.success(`Worker „${worker.name}“ gelöscht.`);
      await closeOrderGap();
    } catch (err) {
      // `detail` ist der Text von KIKokon ohne „API Fehler (409)“ davor.
      const { detail, message } = err as { detail?: string; message?: string };
      setDeleteError({ id: worker.id, text: `„${worker.name}“ wurde nicht gelöscht: ${detail || message || 'Unbekannter Fehler.'}` });
    } finally {
      setBusy(false);
    }
  };

  const requestRemove = (worker: ManagedWorker) => confirmDialog({
    tagKey: WORKER_DIALOG, header: `Worker „${worker.name}“ löschen?`,
    message: `KIKokon löscht die Angaben zu „${worker.name}“ samt Token. Auf dem Rechner selbst ändert sich nichts.`,
    icon: 'pi pi-exclamation-triangle', acceptLabel: 'Löschen', rejectLabel: 'Abbrechen', acceptClassName: 'p-button-danger',
    accept: () => void remove(worker),
  });

  const save = (data: Partial<WorkerSettingsInput>) => {
    if (!workers) return;
    void persist(async () => {
      const saved = await api.saveWorker(editing?.id ?? null, data);
      return editing ? workers.map((worker) => worker.id === saved.id ? saved : worker) : [...workers, saved];
    });
  };

  return (
    <SettingsCard title="Worker-Verwaltung" subTitle="Die Reihenfolge und die Einstellungen jedes Workers werden direkt gespeichert.">
      <ConfirmDialog tagKey={WORKER_DIALOG} />
      <WorkerLoadError />
      {error && <Message severity="error" text={error} />}
      {orderGap && (
        <div className="flex flex-wrap align-items-center gap-2">
          <Message severity="warn" text="Der Worker ist gelöscht. Die Reihenfolge der übrigen Worker hat vielleicht noch eine Lücke, weil sie sich nicht neu speichern ließ." />
          <Button type="button" label="Reihenfolge erneut speichern" icon="pi pi-refresh" size="small" outlined loading={busy}
            onClick={() => void retryOrder()} />
        </div>
      )}
      {workers && (
        <>
          {workers.length === 0 && <span>Keine Worker eingerichtet.</span>}
          {workers.map((worker, index) => (
            <div key={worker.id} className="flex flex-wrap align-items-center justify-content-between gap-2 border-bottom-1 surface-border pb-2">
              <div className="flex flex-column gap-1" style={{ overflowWrap: 'anywhere' }}>
                <strong>{worker.name}</strong>
                <span>{worker.address}</span>
                <small>Fehlende Repos automatisch anlegen · {worker.auto_ensure_repo ? 'Ein' : 'Aus'}</small>
                <small className={worker.operating_state === 'ACTIVE' ? '' : 'font-semibold text-orange-700'}>
                  Betrieb · {stateLabel(worker)}
                </small>
                {worker.always_on && worker.operating_state !== 'OFF' && (
                  <small className={worker.reachable === false ? 'text-red-600' : ''}>
                    {`Läuft dauerhaft · ${worker.reachable === null ? 'noch nicht geprüft' : worker.reachable ? 'erreichbar' : 'nicht erreichbar'}`}
                  </small>
                )}
                {worker.access_refusal && <Message severity="error" text={worker.access_refusal} />}
                {worker.token_rejected && worker.operating_state !== 'OFF' && (
                  <Message severity="error"
                    text="Token passt nicht. Der Worker antwortet, führt aber nichts aus. Bitte hier das Token des Workers eintragen." />
                )}
                <HoldReasons worker={worker} />
                <small>Agenten · {agentsText(worker)}</small>
                <small>Fähigkeiten · {worker.capabilities.join(', ') || 'Keine gemeldet'}</small>
                {Object.entries(worker.cached_models).map(([cli, models]) => (
                  <small key={cli}>Modelle ({cli}) · {models.map((model) => model.label).join(', ')}</small>
                ))}
              </div>
              <div className="flex flex-wrap gap-1">
                {stateActions(worker).map((action) => (
                  <Button key={action.state} type="button" size="small" outlined label={action.label}
                    aria-label={`${worker.name}: ${action.label}`} disabled={busy || editing !== undefined}
                    onClick={() => requestState(worker, action)} />
                ))}
                <Button type="button" icon="pi pi-arrow-up" text aria-label={`${worker.name} nach oben`}
                  disabled={busy || editing !== undefined || index === 0} onClick={() => move(index, -1)} />
                <Button type="button" icon="pi pi-arrow-down" text aria-label={`${worker.name} nach unten`}
                  disabled={busy || editing !== undefined || index === workers.length - 1} onClick={() => move(index, 1)} />
                <Button type="button" icon="pi pi-pencil" text aria-label={`${worker.name} bearbeiten`}
                  disabled={busy || editing !== undefined} onClick={() => setEditing(worker)} />
                <Button type="button" icon="pi pi-trash" text severity="danger" aria-label={`${worker.name} löschen`}
                  disabled={busy || editing?.id === worker.id} onClick={() => requestRemove(worker)} />
              </div>
              {deleteError?.id === worker.id && <Message severity="error" className="w-full" text={deleteError.text} />}
              <div className="w-full flex flex-column gap-2">
                {projects.filter((project) => project.git_url && (
                  worker.project_ids.includes(project.id) || !workers.some((item) => item.project_ids.includes(project.id))
                )).map((project) => <RepoSetupButton key={project.id} project={project} worker={worker} />)}
              </div>
            </div>
          ))}
          {editing === undefined ? (
            <Button type="button" label="Worker hinzufügen" icon="pi pi-plus" outlined disabled={busy}
              onClick={() => { setError(''); setEditing(null); }} />
          ) : (
            <WorkerEditor worker={editing} busy={busy} onSave={save}
              onCancel={() => { setError(''); setEditing(undefined); }} />
          )}
        </>
      )}
    </SettingsCard>
  );
}
