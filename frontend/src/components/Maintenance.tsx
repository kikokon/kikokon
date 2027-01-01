import { useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { useMaintenance } from '../context/MaintenanceContext';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import type { MaintenanceStatus } from '../types';
import { canSwitchMaintenance } from '../utils/permissions';
import { formatDuration } from '../utils/runDisplay';

const CONFIRM = 'maintenance';
const errorText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/** Was „bereit“ noch aufhält: laufende Arbeit, sonst Worker ohne Bestätigung. */
export function maintenanceBlockers(status: MaintenanceStatus): string[] {
  const running = status.running.map((item) => (item.worker ? `${item.label} (${item.worker})` : item.label));
  const workers = status.workers
    .filter((worker) => worker.state !== 'READY' && (running.length === 0 || worker.state === 'UNREACHABLE'))
    .map((worker) => `${worker.name}: ${worker.text}`);
  return [...running, ...workers];
}

function useEndMaintenance() {
  const { status, end } = useMaintenance();
  const notify = useNotify();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      await end();
      notify.success('Die Wartung ist beendet. Wartende Aufträge laufen weiter.');
    } catch (err: unknown) {
      notify.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const ask = () => {
    if (status?.suggest_end) return void run();
    confirmDialog({
      tagKey: CONFIRM,
      header: 'Wartung beenden',
      message: 'Wartende Aufträge beginnen dann sofort. Wartung jetzt beenden?',
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Wartung beenden',
      rejectLabel: 'Abbrechen',
      accept: () => void run(),
    });
  };
  return { busy, ask };
}

/** Hinweis über jeder Seite, solange die Wartung an ist. */
export function MaintenanceBanner() {
  const { status } = useMaintenance();
  const { currentUser } = useUser();
  const { busy, ask } = useEndMaintenance();
  const [now, setNow] = useState(() => Date.now());
  const active = Boolean(status?.active);
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, [active]);

  if (!status?.active) return null;
  const facts = [
    status.reason,
    status.started_at && `seit ${formatDuration((now - new Date(status.started_at).getTime()) / 1000)}`,
    status.actor,
  ].filter(Boolean);
  const blockers = maintenanceBlockers(status);
  return (
    <div className="tw-maintenance-banner flex flex-wrap align-items-center justify-content-between gap-2 px-3 py-2 text-sm" role="status" data-testid="maintenance-banner">
      <ConfirmDialog tagKey={CONFIRM} />
      <div className="flex-1 min-w-0" style={{ flexBasis: '16rem', overflowWrap: 'anywhere' }}>
        <div>
          <i className="pi pi-wrench mr-2" aria-hidden="true" />
          <strong>Wartung</strong>
          {facts.map((fact) => <span key={fact}> · {fact}</span>)}
        </div>
        <div className="text-xs mt-1">
          {status.suggest_end
            ? 'Der Promote ist durch. Die Wartung kann beendet werden.'
            : status.promote_state === 'FAILED'
              ? 'Der letzte Promote ist fehlgeschlagen. Neues wartet weiter.'
              : status.ready
                ? 'Bereit für den Promote. Es läuft nichts mehr.'
                : `Neues wartet. Noch offen: ${blockers.slice(0, 3).join(', ') || 'Antwort der Worker'}${blockers.length > 3 ? ` und ${blockers.length - 3} weitere` : ''}`}
          {status.waiting > 0 && ` · ${status.waiting} in der Warteschlange`}
          {status.overdue && !status.suggest_end && <strong> · Die Wartung läuft schon lange.</strong>}
        </div>
      </div>
      {canSwitchMaintenance(currentUser.role) && (
        <Button type="button" size="small" outlined severity="secondary" className="tw-touch-target flex-shrink-0" label="Wartung beenden" loading={busy} onClick={ask} />
      )}
    </div>
  );
}

/** Schalter mit Grund, für PRODUCT_OWNER und ADMIN. */
export function MaintenanceButton() {
  const { status, begin } = useMaintenance();
  const { currentUser } = useUser();
  const { busy, ask } = useEndMaintenance();
  const notify = useNotify();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [starting, setStarting] = useState(false);
  if (!status || !canSwitchMaintenance(currentUser.role)) return null;
  if (status.active) {
    return <Button type="button" size="small" icon="pi pi-play" severity="success" label="Wartung beenden" loading={busy} onClick={ask} />;
  }

  const start = async () => {
    setStarting(true);
    try {
      await begin(reason);
      setOpen(false);
      setReason('');
    } catch (err: unknown) {
      notify.error(errorText(err));
    } finally {
      setStarting(false);
    }
  };
  return (
    <>
      <Button type="button" size="small" icon="pi pi-wrench" severity="warning" outlined label="Wartung einschalten" onClick={() => setOpen(true)} />
      <Dialog
        header="Wartung einschalten"
        visible={open}
        style={{ width: '460px', maxWidth: '94vw' }}
        modal
        onHide={() => setOpen(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => setOpen(false)} />
            <Button type="button" label="Einschalten" disabled={!reason.trim()} loading={starting} onClick={() => void start()} />
          </div>
        }
      >
        <div className="flex flex-column gap-3 text-sm">
          <p className="m-0">In ganz KIKokon beginnt nichts Neues. Laufendes arbeitet zu Ende, neue Aufträge warten. Die Wartung endet nur von Hand.</p>
          <div className="flex flex-column gap-1">
            <label htmlFor="maintenance-reason" className="font-semibold">Grund</label>
            <InputText id="maintenance-reason" value={reason} maxLength={300} placeholder="z. B. Update auf eine neue Version" onChange={(e) => setReason(e.target.value)} />
          </div>
        </div>
      </Dialog>
    </>
  );
}

/** Karte in den Einstellungen neben dem Not-Aus. */
export function MaintenanceCard() {
  const { status } = useMaintenance();
  if (!status) return null;
  return (
    <Card style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}>
      <div className="flex flex-wrap align-items-center justify-content-between gap-3">
        <div className="flex flex-column gap-1" style={{ maxWidth: '720px' }}>
          <div className="flex flex-wrap align-items-center gap-2">
            <i className="pi pi-wrench text-orange-500" style={{ fontSize: '1.1rem' }} aria-hidden="true" />
            <span className="font-bold text-900">Wartung für ganz KIKokon</span>
            <Tag value={status.active ? 'AN' : 'AUS'} severity={status.active ? 'warning' : 'success'} />
          </div>
          <span className="text-xs text-700 line-height-3">
            Hält alle Projekte an, zum Beispiel vor einem Promote: Nichts Neues beginnt, Laufendes arbeitet zu Ende, Aufträge warten.
          </span>
        </div>
        <MaintenanceButton />
      </div>
    </Card>
  );
}

/** Ein Promote von KIKokon startet den Server neu. Das trifft alles, was dann noch läuft. */
export const promoteIsRisky = (status: MaintenanceStatus | null) =>
  Boolean(status && (status.running.length > 0 || (status.active && !status.ready)));

export function MaintenancePromoteHint({ version }: { version: string }) {
  const { status, refresh, begin } = useMaintenance();
  const notify = useNotify();
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void refresh(true);
  }, [refresh]);
  if (!status) return null;

  const start = async () => {
    setBusy(true);
    try {
      await begin(`Promote von Release ${version}`);
    } catch (err: unknown) {
      notify.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const blockers = maintenanceBlockers(status);
  if (status.active) {
    return status.ready ? (
      <Message severity="success" className="justify-content-start" text="Bereit für den Promote. Es läuft nichts mehr." />
    ) : (
      <div className="flex flex-column gap-2" role="status">
        <Message severity="warn" className="justify-content-start" text="Wartung ist an. KIKokon wartet, bis alles steht." />
        <ul className="m-0 pl-4 text-sm" aria-label="Noch offen" style={{ overflowWrap: 'anywhere' }}>
          {(blockers.length ? blockers : ['Antwort der Worker']).map((text, index) => <li key={`${index}-${text}`}>{text}</li>)}
        </ul>
      </div>
    );
  }
  return (
    <div className="flex flex-column gap-2">
      <Message
        severity={blockers.length ? 'warn' : 'info'}
        className="justify-content-start"
        text={blockers.length
          ? `Es läuft noch: ${blockers.slice(0, 3).join(', ')}${blockers.length > 3 ? ` und ${blockers.length - 3} weitere` : ''}. Der Neustart kann das abbrechen.`
          : 'KIKokon startet dabei neu. Mit der Wartung beginnt bis dahin nichts Neues.'}
      />
      <Button type="button" outlined icon="pi pi-wrench" label="Wartung einschalten und warten, bis alles steht" loading={busy} onClick={() => void start()} />
    </div>
  );
}
