import React, { useEffect, useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Timeline } from 'primereact/timeline';
import { Tag } from 'primereact/tag';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Message } from 'primereact/message';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { CancelRunConfirmDialog } from './CancelRunConfirmDialog';
import { MarkdownViewer } from './MarkdownViewer';
import { RunResultTransfer } from './RunResultTransfer';
import { RunIncidentNotice } from './RunIncidentNotice';
import { RunUsageSummary } from './RunUsageSummary';
import { AgentExecutionRun, ExecutionStep } from '../types';
import {
  currentRunActivity,
  isTimeoutRun,
  runFacts,
  runPhaseLabel,
  runStatusLabel,
  runStatusSeverity,
  runTimeoutMessage,
} from '../utils/runDisplay';

const RUN_REFRESH_MS = 5000;

interface AgentRunLogModalProps {
  visible: boolean;
  onHide: () => void;
  taskId?: string | null;
  taskTitle?: string;
}

export const AgentRunLogModal: React.FC<AgentRunLogModalProps> = ({
  visible,
  onHide,
  taskId,
  taskTitle,
}) => {
  const notify = useNotify();
  const { currentUser } = useUser();
  const canCancelRun = currentUser?.role === 'PRODUCT_OWNER' || currentUser?.role === 'ADMIN';
  const [runs, setRuns] = useState<AgentExecutionRun[]>([]);
  const [selectedRun, setSelectedRun] = useState<AgentExecutionRun | null>(null);
  const [loading, setLoading] = useState(false);
  const [cancelConfirmOpen, setCancelConfirmOpen] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [cancelNotice, setCancelNotice] = useState<{ severity: 'info' | 'warn' | 'error'; text: string } | null>(null);

  useEffect(() => {
    if (visible) {
      setLoading(true);
      setCancelNotice(null);
      setCancelConfirmOpen(false);
      api
        .getExecutionRuns(taskId || undefined)
        .then((data) => {
          setRuns(data);
          setSelectedRun(data.length > 0 ? data[0] : null);
        })
        .catch(() => {
          setRuns([]);
          setSelectedRun(null);
        })
        .finally(() => setLoading(false));
    }
  }, [visible, taskId]);

  const handleConfirmCancel = async () => {
    if (!selectedRun) return;
    setCancelling(true);
    setCancelNotice(null);
    try {
      const res = await api.cancelExecutionRun(selectedRun.id);
      if (res.run) {
        setRuns((prev) => prev.map((r) => (r.id === res.run.id ? res.run : r)));
        setSelectedRun(res.run);
      }
      if (res.cancelled) {
        notify.info(res.message);
        setCancelNotice({ severity: 'info', text: res.message });
      } else {
        notify.warn(res.message);
        setCancelNotice({ severity: 'warn', text: res.message });
      }
    } catch (err: any) {
      const msg = err?.message || 'Der KI-Lauf konnte nicht abgebrochen werden.';
      notify.error(msg);
      setCancelNotice({ severity: 'error', text: msg });
    } finally {
      setCancelling(false);
      setCancelConfirmOpen(false);
    }
  };

  // Solange ein Lauf wartet oder läuft, Phase und Zwischenstände nachladen.
  const hasPendingRun = runs.some((r) => r.status === 'PENDING');
  useEffect(() => {
    if (!visible || !hasPendingRun) return undefined;
    const timer = setInterval(() => {
      api
        .getExecutionRuns(taskId || undefined)
        .then((data) => {
          setRuns(data);
          setSelectedRun((prev) => data.find((r) => r.id === prev?.id) || data[0] || null);
        })
        .catch(() => undefined);
    }, RUN_REFRESH_MS);
    return () => clearInterval(timer);
  }, [visible, taskId, hasPendingRun]);

  const getStepIcon = (type: string) => {
    switch (type) {
      case 'CONTEXT_LOAD':
        return 'pi pi-compass text-purple-600';
      case 'ANALYSIS':
        return 'pi pi-search text-blue-600';
      case 'CODE_GEN':
        return 'pi pi-code text-indigo-600';
      case 'VALIDATION':
        return 'pi pi-check-circle text-green-600';
      case 'AUDIT':
        return 'pi pi-shield text-purple-600';
      case 'QUEUED':
        return 'pi pi-hourglass text-gray-600';
      case 'STARTED':
      case 'RESUMED':
        return 'pi pi-play text-blue-600';
      case 'PROGRESS':
        return 'pi pi-clock text-blue-600';
      case 'COMPLETED':
        return 'pi pi-check-circle text-green-600';
      case 'WARNING':
        return 'pi pi-exclamation-triangle text-orange-600';
      case 'CANCELLED':
        return 'pi pi-stop-circle text-600';
      case 'ERROR':
        return 'pi pi-times-circle text-red-600';
      default:
        return 'pi pi-cog text-gray-600';
    }
  };

  const getStatusSeverity = (status: string) => runStatusSeverity(status);

  const customizedMarker = (step: ExecutionStep) => {
    return (
      <span className="flex w-2rem h-2rem align-items-center justify-content-center bg-white border-circle border-1 surface-border shadow-1">
        <i className={getStepIcon(step.step_type || step.type || '')}></i>
      </span>
    );
  };

  const customizedContent = (step: ExecutionStep) => {
    return (
      <Card className="mb-3 border-1 surface-border shadow-none">
        <div className="flex justify-content-between align-items-center mb-1">
          <span className="font-semibold text-sm text-900">{step.title}</span>
          {step.status && <Tag value={step.status} severity={getStatusSeverity(step.status)} className="text-xs" />}
        </div>
        {step.detail && <p className="text-xs text-700 m-0 mb-2" style={{ overflowWrap: 'anywhere' }}>{step.detail}</p>}
        {step.code_snippet && (
          <div className="surface-900 text-gray-100 p-2 border-round text-xs font-mono overflow-x-auto max-h-12rem">
            <pre className="m-0">{step.code_snippet}</pre>
          </div>
        )}
      </Card>
    );
  };

  return (
    <Dialog
      header={
        <div className="flex align-items-center gap-2">
          <i className="pi pi-history text-purple-600 text-lg"></i>
          <div>
            <span className="font-bold text-lg">KI-Ausführungsprotokoll & Audit Trail</span>
            {taskTitle && <span className="text-xs text-500 block">Task: {taskTitle}</span>}
          </div>
        </div>
      }
      visible={visible}
      style={{ width: '850px', maxWidth: '95vw' }}
      modal
      onHide={onHide}
      footer={
        <div className="flex justify-content-end">
          <Button label="Schließen" icon="pi pi-times" className="p-button-text" onClick={onHide} />
        </div>
      }
    >
      {loading ? (
        <div className="text-center py-6 text-500">
          <i className="pi pi-spin pi-spinner text-3xl mb-2"></i>
          <p className="m-0 text-sm">Lade Ausführungsprotokolle...</p>
        </div>
      ) : runs.length === 0 ? (
        <div className="text-center py-6 surface-50 border-round text-500 border-1 surface-border">
          <i className="pi pi-inbox text-4xl mb-2 text-400"></i>
          <p className="m-0 font-medium text-sm">Noch keine KI-Ausführungen für diesen Task protokolliert.</p>
          <span className="text-xs text-400 block mt-1">
            Sobald du im AI Studio oder per Button Code generierst oder ein Claude-Audit ausführst, erscheint hier der chronologische Ablauf.
          </span>
        </div>
      ) : (
        <div className="flex flex-column gap-3">
          {/* Run Selector (Tabs / Pills) */}
          <div className="flex flex-wrap gap-2 pb-2 border-bottom-1 surface-border">
            {runs.map((r, idx) => (
              <Button
                key={r.id}
                size="small"
                className={`p-button-sm text-xs ${
                  selectedRun?.id === r.id ? 'p-button-primary' : 'p-button-outlined p-button-secondary'
                }`}
                onClick={() => {
                  setSelectedRun(r);
                  setCancelNotice(null);
                }}
              >
                <i className={r.has_open_incidents ? 'pi pi-shield mr-1 text-red-600' : 'pi pi-bolt mr-1'} aria-label={r.has_open_incidents ? 'Zwischenfall' : undefined}></i>
                Run #{runs.length - idx}: {r.title.slice(0, 24)}...
                <Tag
                  value={runStatusLabel(r.status)}
                  severity={getStatusSeverity(r.status)}
                  className="ml-2 text-xs"
                />
              </Button>
            ))}
          </div>

          {/* Selected Run Details Header */}
          {selectedRun && (
            <div className="surface-50 p-3 border-round border-1 surface-border flex flex-wrap justify-content-between align-items-center gap-2">
              <div>
                <span className="font-semibold text-sm text-900 block">{selectedRun.title}</span>
                <span className="text-xs text-500">
                  Ausführung: <strong className="text-700">{selectedRun.model_name}</strong> • Skill:{' '}
                  <strong className="text-700">{selectedRun.skill_used}</strong>
                </span>
                {selectedRun.status !== 'PENDING' && (
                  <RunUsageSummary info={selectedRun} className="mt-2" />
                )}
                {selectedRun.status === 'PENDING' && currentRunActivity(selectedRun) && (
                  <div
                    className="mt-2 text-xs text-blue-700 flex align-items-center gap-1"
                    data-testid="run-current-activity"
                  >
                    <i className="pi pi-bolt text-xs" />
                    <span>
                      Aktuell: <strong>{currentRunActivity(selectedRun)}</strong>
                    </span>
                  </div>
                )}
                {runFacts(selectedRun).length > 0 && (
                  <div className="flex flex-wrap gap-3 mt-2 text-xs text-600" data-testid="run-facts" style={{ overflowWrap: 'anywhere' }}>
                    {runFacts(selectedRun).map((fact) => (
                      <span key={fact.label}>
                        {fact.label}: <strong className="text-800">{fact.value}</strong>
                      </span>
                    ))}
                  </div>
                )}
              </div>
              <div className="flex flex-wrap align-items-center gap-2">
                {selectedRun.status === 'PENDING' ? (
                  <>
                    <Tag value={runPhaseLabel(selectedRun)} severity="info" icon="pi pi-spin pi-spinner" data-testid="run-phase" />
                    {canCancelRun && (
                      <Button
                        type="button"
                        size="small"
                        outlined
                        severity="danger"
                        icon="pi pi-stop-circle"
                        label="Lauf abbrechen"
                        disabled={cancelling}
                        data-testid="runlog-cancel-run-btn"
                        onClick={() => setCancelConfirmOpen(true)}
                      />
                    )}
                  </>
                ) : (
                  <Tag
                    value={runStatusLabel(selectedRun.status)}
                    severity={getStatusSeverity(selectedRun.status)}
                    data-testid="run-status-tag"
                  />
                )}
              </div>
            </div>
          )}

          {selectedRun && isTimeoutRun(selectedRun) && (
            <Message
              severity={selectedRun.worktree_has_changes === false ? 'error' : 'warn'}
              text={runTimeoutMessage(selectedRun)}
              className="w-full justify-content-start text-xs"
              data-testid="run-timeout-notice"
            />
          )}

          {cancelNotice && (
            <Message
              severity={cancelNotice.severity}
              text={cancelNotice.text}
              className="w-full justify-content-start text-xs"
              data-testid="runlog-cancel-notice"
            />
          )}

          {/* TW-507: Zwischenfälle des Laufs (Warnung, Folgetask, Bestätigung) */}
          {selectedRun && (selectedRun.incidents ?? []).length > 0 && (
            <RunIncidentNotice
              run={selectedRun}
              onChanged={(next) => {
                setRuns((prev) => prev.map((r) => (r.id === next.id ? next : r)));
                setSelectedRun(next);
              }}
            />
          )}

          {/* Vollständiges Ergebnis: die Schritte zeigen nur einen Auszug */}
          {selectedRun && (selectedRun.summary || '').trim() && (
            <div data-testid="run-result">
              <span className="text-xs text-500 font-semibold uppercase tracking-wider mb-2 block">
                Ergebnis des Laufs (vollständig)
              </span>
              <div className="p-3 border-round border-1 surface-border">
                <MarkdownViewer content={selectedRun.summary} maxHeight="28rem" />
              </div>
              <div className="mt-2">
                <RunResultTransfer key={selectedRun.id} run={selectedRun} taskId={taskId} />
              </div>
            </div>
          )}

          {/* Chronologische Timeline der Einzelschritte */}
          {selectedRun && (
            <div className="mt-2">
              <span className="text-xs text-500 font-semibold uppercase tracking-wider mb-3 block">
                Chronologische Ablauf-Kette ({selectedRun.steps.length} Schritte)
              </span>
              <Timeline
                value={selectedRun.steps}
                marker={customizedMarker}
                content={customizedContent}
                className="p-timeline-vertical"
                pt={{ opposite: { style: { display: 'none' } } }}
              />
            </div>
          )}
        </div>
      )}
      <CancelRunConfirmDialog
        visible={cancelConfirmOpen}
        loading={cancelling}
        runTitle={selectedRun?.title}
        onCancel={() => setCancelConfirmOpen(false)}
        onConfirm={handleConfirmCancel}
      />
    </Dialog>
  );
};
