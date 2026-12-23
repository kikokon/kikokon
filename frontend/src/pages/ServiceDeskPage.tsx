import React, { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Card } from 'primereact/card';
import { DataTable } from 'primereact/datatable';
import { Column } from 'primereact/column';
import { Tag } from 'primereact/tag';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Dropdown } from 'primereact/dropdown';
import { Checkbox } from 'primereact/checkbox';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { api } from '../api/client';
import { MarkdownViewer } from '../components/MarkdownViewer';
import { TaskDialog } from '../components/TaskDialog';
import { AttachmentPanel } from '../components/AttachmentPanel';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { useReleaseGate } from '../context/ReleaseGateContext';
import { useNotify } from '../context/ToastContext';
import { taskCreatedMessage } from '../utils/taskCreated';
import { ServiceDeskTicket, TicketAdapterInfo, Project, Task, TaskCategory } from '../types';

export function getExternalTicketId(ticket: { external_ticket_id?: string; helix_ticket_id?: string }): string {
  return ticket.external_ticket_id || ticket.helix_ticket_id || '';
}

const FALLBACK_ADAPTERS: TicketAdapterInfo[] = [
  {
    id: 'generic',
    name: 'Generisches JSON',
    description: 'Allgemeiner JSON-Webhook-Adapter',
    aliases: ['generic-json', 'json'],
    webhook_path: '/api/v1/servicedesk/webhook/generic',
    example_payload: {},
  },
  {
    id: 'helix',
    name: 'BMC Helix ITSM',
    description: 'Adapter für BMC Helix ITSM Webhooks',
    aliases: ['bmc-helix'],
    webhook_path: '/api/v1/servicedesk/webhook/helix',
    example_payload: {},
  },
];

/** Auswahl des Modells für die KI-Aufbereitung eines Tickets (TW-75): Standard zuerst, dann die aktiven CLI-Profile. */
export function buildTicketAiProfileOptions(
  profiles: Array<{ id: string; name: string; kind: string; enabled: boolean }> | undefined,
  routedProfileId: string | undefined,
): Array<{ label: string; value: string }> {
  const list = profiles ?? [];
  const routedName = list.find((p) => p.id === routedProfileId && p.kind === 'CLI' && p.enabled)?.name;
  return [
    {
      label: routedName
        ? `Standard aus den Einstellungen (${routedName})`
        : 'Standard (Google Antigravity CLI, bei Fehlschlag Claude)',
      value: '',
    },
    ...list.filter((p) => p.kind === 'CLI' && p.enabled).map((p) => ({ label: p.name, value: p.id })),
  ];
}

/** Was das Ticket zur KI-Aufbereitung mitschickt: aus = keine Analyse, ohne Auswahl entscheidet das Backend. */
export function ticketAiPayload(enabled: boolean, profileId: string): { auto_reproduce_with_ai: boolean; ai_profile_id?: string } {
  return enabled && profileId
    ? { auto_reproduce_with_ai: true, ai_profile_id: profileId }
    : { auto_reproduce_with_ai: enabled };
}

export function buildTaskDeepLinkUrl(taskId: string): string {
  return `/tasks?task=${encodeURIComponent(taskId)}&returnTo=${encodeURIComponent('/servicedesk')}&returnLabel=${encodeURIComponent('Service Desk')}`;
}

export function getTicketStatusMeta(status: string): {
  label: string;
  severity: 'success' | 'info' | 'warning' | 'danger' | 'secondary';
} {
  switch (status) {
    case 'TASK_CREATED':
      return { label: 'In Entwicklung', severity: 'success' };
    case 'RESOLVED':
      return { label: 'Gelöst', severity: 'info' };
    case 'CLOSED':
      return { label: 'Geschlossen', severity: 'secondary' };
    case 'IN_ANALYSIS':
      return { label: 'KI-Analyse', severity: 'warning' };
    case 'NEW':
      return { label: 'Neu', severity: 'secondary' };
    default:
      return { label: status, severity: 'secondary' };
  }
}

export const ServiceDeskPage: React.FC = () => {
  const navigate = useNavigate();
  const { activeProjectId, activeProject, setActiveProjectId } = useActiveProject();
  const { settings } = useSettings();
  const notify = useNotify();
  const runWithRelease = useReleaseGate();
  const [tickets, setTickets] = useState<ServiceDeskTicket[]>([]);
  const [adapters, setAdapters] = useState<TicketAdapterInfo[]>(FALLBACK_ADAPTERS);
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [includeArchived, setIncludeArchived] = useState(false);
  const [creatingTaskIds, setCreatingTaskIds] = useState<Record<string, boolean>>({});
  const [archivingTicketIds, setArchivingTicketIds] = useState<Record<string, boolean>>({});
  const [backfillLoading, setBackfillLoading] = useState(false);
  const [crInitialValues, setCrInitialValues] = useState<Partial<Task> | null>(null);
  const [crDialogVisible, setCrDialogVisible] = useState(false);
  const [crCreatedNotice, setCrCreatedNotice] = useState<string | null>(null);

  // Simulator Dialog State
  const [simulatorVisible, setSimulatorVisible] = useState(false);
  const [simAdapterId, setSimAdapterId] = useState('generic');
  const [simTicketId, setSimTicketId] = useState(`TICKET-${Math.floor(100000 + Math.random() * 900000)}`);
  const [simTitle, setSimTitle] = useState('');
  const [simDescription, setSimDescription] = useState('');
  const [simEmail, setSimEmail] = useState('');
  const [simSeverity, setSimSeverity] = useState('2_HIGH');
  const [simProjectId, setSimProjectId] = useState<string | null>(null);
  const [simRoute, setSimRoute] = useState('');
  const [simPendingImages, setSimPendingImages] = useState<File[]>([]);
  // TW-75: KI-Aufbereitung abschaltbar, Modell wählbar ('' = Route aus den Einstellungen)
  const [simAiEnabled, setSimAiEnabled] = useState(true);
  const [simAiProfileId, setSimAiProfileId] = useState('');
  const [sending, setSending] = useState(false);

  // Detail Modal State
  const [selectedTicket, setSelectedTicket] = useState<ServiceDeskTicket | null>(null);
  const [detailVisible, setDetailVisible] = useState(false);

  const missingTaskCount = useMemo(
    () => tickets.filter((t) => !t.created_task_id && !t.is_archived).length,
    [tickets]
  );

  const loadData = async () => {
    setLoading(true);
    try {
      const [ticketList, projectList, adapterList] = await Promise.all([
        api.getServiceDeskTickets({
          project_id: activeProjectId || undefined,
          include_archived: includeArchived || undefined,
        }),
        api.getProjects(),
        api.getServiceDeskAdapters().catch(() => FALLBACK_ADAPTERS),
      ]);
      setTickets(ticketList);
      setProjects(projectList);
      if (adapterList.length > 0) {
        setAdapters(adapterList);
      }
      setSelectedTicket((prev) => (prev ? ticketList.find((t) => t.id === prev.id) || prev : null));
      if (activeProjectId) {
        setSimProjectId(activeProjectId);
      } else if (projectList.length > 0 && !simProjectId) {
        setSimProjectId(projectList[0].id);
      }
    } catch (err) {
      console.error('Failed to load tickets', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, [activeProjectId, includeArchived]);

  const aiProfileOptions = useMemo(
    () => buildTicketAiProfileOptions(settings.ai_worker_profiles, settings.ai_worker_routes?.SERVICEDESK),
    [settings.ai_worker_profiles, settings.ai_worker_routes]
  );

  const handleSendWebhook = async () => {
    if (!simTitle.trim() || !simTicketId.trim()) return;
    setSending(true);
    try {
      const commonPayload = {
        title: simTitle,
        description: simDescription,
        submitter_email: simEmail,
        severity: simSeverity,
        project_id: simProjectId,
        target_route: simRoute,
        prefilled_state: {
          category: 'HARDWARE',
          priority: simSeverity === '1_CRITICAL' ? 'CRITICAL' : 'HIGH',
          search_term: simTicketId,
        },
        ...ticketAiPayload(simAiEnabled, simAiProfileId),
      };
      const createdTicket =
        simAdapterId === 'helix'
          ? await api.sendHelixWebhook({
              helix_ticket_id: simTicketId,
              ...commonPayload,
            })
          : await api.sendTicketWebhook(simAdapterId, {
              external_ticket_id: simTicketId,
              ...commonPayload,
            });
      if (simPendingImages.length > 0) {
        for (const img of simPendingImages) {
          await api.uploadAttachment(img, {
            ticket_id: createdTicket.id,
            task_id: createdTicket.created_task_id || undefined,
          });
        }
      }
      setSimulatorVisible(false);
      // Reset fields for next simulation
      setSimTicketId(
        simAdapterId === 'helix'
          ? `INC000${Math.floor(100000 + Math.random() * 900000)}`
          : `TICKET-${Math.floor(100000 + Math.random() * 900000)}`
      );
      setSimTitle('');
      setSimDescription('');
      setSimEmail('');
      setSimRoute('');
      setSimPendingImages([]);
      if (activeProjectId && simProjectId && activeProjectId !== simProjectId) {
        setActiveProjectId(simProjectId);
      } else {
        await loadData();
      }
    } catch (err: any) {
      notify.error(`Webhook-Fehler: ${err.message}`);
    } finally {
      setSending(false);
    }
  };

  const handleJumpToTask = (ticket: ServiceDeskTicket) => {
    if (!ticket.created_task_id) return;
    setDetailVisible(false);
    navigate(buildTaskDeepLinkUrl(ticket.created_task_id), {
      state: {
        highlight_task_id: ticket.created_task_id,
        origin_ticket_id: getExternalTicketId(ticket),
      },
    });
  };

  const handleDeepLinkJump = (ticket: ServiceDeskTicket) => {
    const target = (ticket.deep_link_target_route || '').trim();
    if (!target) {
      if (ticket.created_task_id) handleJumpToTask(ticket);
      return;
    }
    if (/^https?:\/\//i.test(target)) {
      window.open(target, '_blank', 'noopener,noreferrer');
      return;
    }
    if (target === '/tasks' && ticket.created_task_id) {
      handleJumpToTask(ticket);
      return;
    }
    // F-18: Bidirektionaler Sprung innerhalb von KIKokon mit vorbefülltem State
    navigate(target, {
      state: {
        prefilled: ticket.deep_link_prefilled_state,
        highlight_task_id: ticket.created_task_id,
        origin_ticket_id: getExternalTicketId(ticket),
      },
    });
  };

  const handleCreateTaskForTicket = async (ticket: ServiceDeskTicket) => {
    setCreatingTaskIds((prev) => ({ ...prev, [ticket.id]: true }));
    try {
      const res = await api.createTaskForServiceDeskTicket(ticket.id);
      const ticketKey = getExternalTicketId(ticket);
      if (res.created) {
        notify.success(`Task ${res.task_key || ''} für ${ticketKey} wurde angelegt.`);
      } else {
        notify.info(`Ticket ${ticketKey} ist bereits mit Task ${res.task_key || ''} verknüpft.`);
      }
      if (selectedTicket?.id === ticket.id) {
        setSelectedTicket(res.ticket);
      }
      await loadData();
    } catch (err: any) {
      notify.error(`Task-Anlage fehlgeschlagen: ${err.message}`);
    } finally {
      setCreatingTaskIds((prev) => ({ ...prev, [ticket.id]: false }));
    }
  };

  const handleToggleArchive = async (ticket: ServiceDeskTicket) => {
    const nextArchived = !ticket.is_archived;
    setArchivingTicketIds((prev) => ({ ...prev, [ticket.id]: true }));
    try {
      const res = await api.archiveServiceDeskTicket(ticket.id, nextArchived);
      const ticketKey = getExternalTicketId(ticket);
      notify.success(
        nextArchived
          ? `Ticket ${ticketKey} wurde archiviert.`
          : `Ticket ${ticketKey} wurde wiederhergestellt.`
      );
      if (selectedTicket?.id === ticket.id) {
        if (nextArchived && !includeArchived) {
          setDetailVisible(false);
          setSelectedTicket(null);
        } else {
          setSelectedTicket({
            ...selectedTicket,
            is_archived: res.is_archived,
            archived_at: res.archived_at,
          });
        }
      }
      await loadData();
    } catch (err: any) {
      notify.error(`Archivierung fehlgeschlagen: ${err.message}`);
    } finally {
      setArchivingTicketIds((prev) => ({ ...prev, [ticket.id]: false }));
    }
  };

  const handleBackfillMissingTasks = async () => {
    setBackfillLoading(true);
    try {
      const preview = await api.backfillMissingServiceDeskTasks({
        dry_run: true,
        project_id: activeProjectId || undefined,
      });
      if (preview.missing_count === 0) {
        notify.info('Alle aktiven Service-Desk-Tickets haben bereits einen verknüpften Task.');
        return;
      }
      const listedIds = preview.items
        .slice(0, 8)
        .map((item) => getExternalTicketId(item))
        .join(', ');
      const suffix = preview.missing_count > 8 ? ` (+ ${preview.missing_count - 8} weitere)` : '';
      confirmDialog({
        header: 'Fehlende Tasks nacherstellen',
        icon: 'pi pi-exclamation-triangle',
        message: `Für ${preview.missing_count} aktive(s) Ticket(s) existiert noch kein Task (${listedIds}${suffix}). Jetzt idempotent nacherstellen?`,
        acceptLabel: `${preview.missing_count} Task(s) anlegen`,
        rejectLabel: 'Abbrechen',
        accept: async () => {
          setBackfillLoading(true);
          try {
            const res = await api.backfillMissingServiceDeskTasks({
              dry_run: false,
              project_id: activeProjectId || undefined,
            });
            notify.success(`${res.created_count} fehlende(r) Task(s) wurden nacherstellt.`);
            await loadData();
          } catch (err: any) {
            notify.error(`Backfill fehlgeschlagen: ${err.message}`);
          } finally {
            setBackfillLoading(false);
          }
        },
      });
    } catch (err: any) {
      notify.error(`Vorschau fehlgeschlagen: ${err.message}`);
    } finally {
      setBackfillLoading(false);
    }
  };

  const handleOpenChangeRequestDialog = (ticket: ServiceDeskTicket) => {
    const mappedPriority = ticket.severity.includes('1_CRITICAL')
      ? 'CRITICAL'
      : ticket.severity.includes('2_HIGH')
      ? 'HIGH'
      : 'MEDIUM';
    const ticketKey = getExternalTicketId(ticket);
    const descParts = [
      `Change Request aus Service-Desk-Ticket ${ticketKey}`,
      ticket.description ? `### Ausgangsmeldung\n${ticket.description}` : '',
      ticket.ai_reproduction_analysis
        ? `### KI-Analyse & Lösungsvorschlag\n${ticket.ai_reproduction_analysis}`
        : '',
    ].filter(Boolean);

    setCrInitialValues({
      title: `CR aus ${ticketKey}: ${ticket.title}`,
      description: descParts.join('\n\n'),
      status: 'TODO',
      priority: mappedPriority,
      category: (settings.default_task_category as TaskCategory) || 'GENERAL',
      project_id: ticket.project_id || activeProjectId || null,
      tags: ['change-request', ticketKey.toLowerCase()],
      story_points: 3,
    });
    setDetailVisible(false);
    setCrDialogVisible(true);
  };

  const handleSaveChangeRequestTask = async (taskData: Partial<Task>) => {
    try {
      const created = await runWithRelease({ draft: taskData }, (releaseId) =>
        api.createTask(releaseId ? { ...taskData, release_id: releaseId } : taskData)
      );
      if (!created) return false;
      setCrCreatedNotice(`Change-Request-Task ${created.task_key ? `${created.task_key} ` : ''}„${created.title}“ wurde auf dem Aufgabenboard angelegt.`);
      notify.success(taskCreatedMessage(created));
      await loadData();
      return true;
    } catch (err: any) {
      notify.error(`Task-Anlage fehlgeschlagen, deine Eingaben sind noch im Dialog: ${err.message}`);
      return false;
    }
  };

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3">
      <ConfirmDialog />
      {/* Header */}
      <div className="surface-card p-3 sm:p-4 border-round shadow-1 border-1 surface-border flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <span className="text-purple-600 font-semibold text-xs uppercase tracking-wider">
            ARBEIT
          </span>
          <h2 className="text-xl sm:text-2xl font-bold text-900 m-0 mt-1">
            Service Desk
          </h2>
          <p className="text-600 m-0 mt-1 text-xs sm:text-sm">
            Eingehende Störungstickets aus angebundenen Ticketsystemen, KI-Fehleranalyse und Übernahme in Tasks oder Change Requests.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {missingTaskCount > 0 && (
            <Button
              label={`Fehlende Tasks nacherstellen (${missingTaskCount})`}
              icon="pi pi-wrench"
              className="p-button-outlined p-button-warning p-button-sm"
              loading={backfillLoading}
              onClick={handleBackfillMissingTasks}
            />
          )}
          <Button
            label="Neues Ticket simulieren"
            icon="pi pi-send"
            className="p-button-outlined p-button-sm"
            onClick={() => setSimulatorVisible(true)}
          />
          <Button
            icon="pi pi-refresh"
            className="p-button-text p-button-sm"
            tooltip="Aktualisieren"
            onClick={loadData}
          />
        </div>
      </div>

      {crCreatedNotice && (
        <div className="surface-card px-3 py-2 border-round border-1 border-green-300 bg-green-50 flex flex-wrap justify-content-between align-items-center gap-2 text-xs text-green-900">
          <span>
            <i className="pi pi-check-circle mr-2" />
            {crCreatedNotice}
          </span>
          <div className="flex gap-2">
            <Button
              label="Zum Aufgabenboard"
              icon="pi pi-arrow-right"
              className="p-button-text p-button-sm"
              onClick={() => navigate('/tasks')}
            />
            <Button
              icon="pi pi-times"
              className="p-button-text p-button-sm"
              onClick={() => setCrCreatedNotice(null)}
            />
          </div>
        </div>
      )}

      {/* Filter-Leiste */}
      <div className="surface-card px-3 py-2 border-round border-1 surface-border flex flex-wrap justify-content-between align-items-center gap-3 text-xs">
        <div className="flex flex-wrap align-items-center gap-3">
          <div className="flex align-items-center gap-2">
            <Checkbox
              inputId="sd-include-archived"
              checked={includeArchived}
              onChange={(e) => setIncludeArchived(Boolean(e.checked))}
            />
            <label htmlFor="sd-include-archived" className="cursor-pointer text-700 font-medium">
              Archivierte anzeigen
            </label>
          </div>
          {activeProjectId && (
            <span className="text-700">
              <i className="pi pi-filter mr-1 text-purple-600" />
              Projekt: <strong>{activeProject?.name || activeProjectId}</strong>
            </span>
          )}
          {missingTaskCount > 0 && (
            <Tag
              value={`${missingTaskCount} Ticket(s) ohne Task`}
              severity="warning"
              icon="pi pi-exclamation-triangle"
            />
          )}
        </div>
        {activeProjectId && (
          <Button
            label="Alle Projekte anzeigen"
            icon="pi pi-globe"
            className="p-button-text p-button-sm"
            onClick={() => setActiveProjectId(null)}
          />
        )}
      </div>

      <Card className="shadow-1 border-1 surface-border p-0">
        <DataTable
          value={tickets}
          loading={loading}
          removableSort
          emptyMessage="Noch keine Service-Desk-Tickets eingegangen. Klicke auf 'Neues Ticket simulieren'!"
          responsiveLayout="scroll"
          className="p-datatable-sm"
        >
          <Column
            field="external_ticket_id"
            header="Ticket-ID"
            sortable
            body={(row: ServiceDeskTicket) => (
              <div className="flex flex-column gap-1 align-items-start">
                <span className="font-mono text-xs font-bold text-purple-800 bg-purple-50 px-2 py-1 border-round border-1 border-purple-200">
                  {getExternalTicketId(row)}
                </span>
                {row.is_archived && (
                  <Tag value="Archiviert" severity="secondary" icon="pi pi-inbox" className="text-xs" />
                )}
              </div>
            )}
            style={{ width: '155px' }}
          />
          <Column
            field="title"
            header="Titel & Melder"
            sortable
            body={(row: ServiceDeskTicket) => (
              <div className={row.is_archived ? 'opacity-70' : undefined}>
                <span className="font-semibold text-sm text-900 block">{row.title}</span>
                <span className="text-xs text-500">
                  {row.submitter_email || '—'} • {row.project_name || 'Global'}
                </span>
              </div>
            )}
          />
          <Column
            field="created_task_key"
            header="Task"
            sortable
            body={(row: ServiceDeskTicket) =>
              row.created_task_id ? (
                <Button
                  label={row.created_task_key || 'Task öffnen'}
                  icon="pi pi-list-check"
                  size="small"
                  className="p-button-outlined p-button-sm text-xs py-1 px-2 text-purple-700"
                  tooltip={
                    row.created_task_title
                      ? `${row.created_task_title}${row.created_task_status ? ` (${row.created_task_status})` : ''}`
                      : 'Verknüpften Task im Aufgabenboard öffnen'
                  }
                  tooltipOptions={{ position: 'top' }}
                  onClick={() => handleJumpToTask(row)}
                />
              ) : (
                <div className="flex align-items-center gap-1 flex-wrap">
                  <Tag value="Kein Task" severity="warning" />
                  <Button
                    label="Task anlegen"
                    icon="pi pi-plus"
                    size="small"
                    className="p-button-outlined p-button-warning p-button-sm text-xs py-1 px-2"
                    loading={Boolean(creatingTaskIds[row.id])}
                    onClick={() => handleCreateTaskForTicket(row)}
                  />
                </div>
              )
            }
            style={{ width: '215px' }}
          />
          <Column
            field="severity"
            header="Schweregrad"
            sortable
            body={(row: ServiceDeskTicket) => (
              <Tag
                value={row.severity}
                severity={
                  row.severity.includes('1_CRITICAL') ? 'danger' :
                  row.severity.includes('2_HIGH') ? 'warning' : 'info'
                }
              />
            )}
            style={{ width: '130px' }}
          />
          <Column
            field="status"
            header="Status"
            sortable
            body={(row: ServiceDeskTicket) => {
              const meta = getTicketStatusMeta(row.status);
              return <Tag value={meta.label} severity={meta.severity} />;
            }}
            style={{ width: '130px' }}
          />
          <Column
            header="Aktionen"
            body={(row: ServiceDeskTicket) => (
              <div className="flex align-items-center gap-1 justify-content-end">
                <Button
                  icon="pi pi-eye"
                  tooltip="KI-Support Analyse & Details"
                  tooltipOptions={{ position: 'top' }}
                  className="p-button-rounded p-button-text p-button-sm p-button-secondary"
                  onClick={() => {
                    setSelectedTicket(row);
                    setDetailVisible(true);
                  }}
                />
                {row.deep_link_target_route &&
                  row.deep_link_target_route.trim() !== '' &&
                  row.deep_link_target_route.trim() !== '/tasks' && (
                    <Button
                      icon="pi pi-external-link"
                      tooltip={`Zielmaske öffnen: ${row.deep_link_target_route}`}
                      tooltipOptions={{ position: 'top' }}
                      className="p-button-rounded p-button-text p-button-sm text-purple-700"
                      onClick={() => handleDeepLinkJump(row)}
                    />
                  )}
                <Button
                  icon={row.is_archived ? 'pi pi-replay' : 'pi pi-inbox'}
                  tooltip={row.is_archived ? 'Ticket wiederherstellen' : 'Ticket archivieren'}
                  tooltipOptions={{ position: 'top' }}
                  className="p-button-rounded p-button-text p-button-sm p-button-secondary"
                  loading={Boolean(archivingTicketIds[row.id])}
                  onClick={() => handleToggleArchive(row)}
                />
              </div>
            )}
            style={{ width: '140px' }}
          />
        </DataTable>
      </Card>

      {/* Simulator Modal */}
      <Dialog
        header={
          <div className="flex align-items-center gap-2">
            <i className="pi pi-send text-purple-600" />
            <span>Service-Desk-Ticket eröffnen (Webhook-Simulator)</span>
          </div>
        }
        visible={simulatorVisible}
        style={{ width: '92vw', maxWidth: '1500px' }}
        maximizable
        modal
        onHide={() => setSimulatorVisible(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" className="p-button-text" onClick={() => setSimulatorVisible(false)} />
            <Button
              label={simAiEnabled ? 'Ticket absenden & KI-Analyse starten' : 'Ticket absenden (ohne KI-Analyse)'}
              icon="pi pi-check"
              loading={sending}
              disabled={!simTitle.trim() || !simTicketId.trim()}
              onClick={handleSendWebhook}
            />
          </div>
        }
      >
        <div className="grid mt-1">
          {/* Linke Hauptspalte: Titel & große Fehlerbeschreibung (Jira-Stil) */}
          <div className="col-12 lg:col-8 p-fluid flex flex-column gap-3">
            <div className="field m-0">
              <label className="block text-xs font-bold text-600 uppercase mb-1">Störungstitel *</label>
              <InputText
                className="w-full text-base font-semibold"
                value={simTitle}
                onChange={(e) => setSimTitle(e.target.value)}
                placeholder="z. B. ESP32 Flur-Sensor meldet Timeouts"
                autoFocus
              />
            </div>

            <div className="field m-0">
              <label className="block text-xs font-bold text-600 uppercase mb-1">Fehlerbeschreibung *</label>
              <InputTextarea
                rows={9}
                autoResize
                className="w-full text-sm"
                value={simDescription}
                onChange={(e) => setSimDescription(e.target.value)}
                placeholder="z. B. Seit ca. 04:30 Uhr bricht die MQTT-Verbindung ab..."
              />
            </div>

            <AttachmentPanel
              pendingFiles={simPendingImages}
              onPendingFilesChange={setSimPendingImages}
              listenGlobalPaste={simulatorVisible}
            />
          </div>

          {/* Rechte Jira-Sidebar: Metadaten */}
          <div className="col-12 lg:col-4">
            <div className="bg-gray-50 border-1 surface-border border-round p-3 p-fluid flex flex-column gap-2 text-xs">
              <div className="font-bold text-500 uppercase">Ticket-Details</div>

              <div className="field m-0">
                <label className="font-semibold">Ticketsystem-Adapter</label>
                <Dropdown
                  className="w-full p-inputtext-sm"
                  value={simAdapterId}
                  options={adapters.map((a) => ({ label: a.name, value: a.id }))}
                  optionLabel="label"
                  optionValue="value"
                  onChange={(e) => setSimAdapterId(e.value ?? 'generic')}
                />
              </div>

              <div className="field m-0">
                <label className="font-semibold">Externe Ticket-ID *</label>
                <InputText
                  className="w-full font-mono p-inputtext-sm"
                  value={simTicketId}
                  onChange={(e) => setSimTicketId(e.target.value)}
                />
              </div>

              <div className="field m-0">
                <label className="font-semibold">Schweregrad</label>
                <Dropdown
                  className="w-full p-inputtext-sm"
                  value={simSeverity}
                  options={[
                    { label: '1 - Kritisch (Ausfall)', value: '1_CRITICAL' },
                    { label: '2 - Hoch', value: '2_HIGH' },
                    { label: '3 - Mittel', value: '3_MEDIUM' },
                    { label: '4 - Gering', value: '4_LOW' },
                  ]}
                  onChange={(e) => setSimSeverity(e.value)}
                />
              </div>

              <div className="field m-0">
                <label className="font-semibold">Zugeordnetes Projekt</label>
                <Dropdown
                  className="w-full p-inputtext-sm"
                  value={simProjectId}
                  options={projects.map((p) => ({ label: p.name, value: p.id }))}
                  onChange={(e) => setSimProjectId(e.value)}
                  placeholder="Projekt wählen..."
                />
              </div>

              <div className="field m-0">
                <label className="font-semibold">Ziel-URL oder interne Route (Deep-Link)</label>
                <InputText
                  className="w-full p-inputtext-sm"
                  value={simRoute}
                  onChange={(e) => setSimRoute(e.target.value)}
                  placeholder="z. B. https://app.example.org/maske oder /tasks"
                />
                <small className="text-500 block mt-1">
                  Volle URL (https://…) öffnet extern, interner Pfad (/tasks) springt direkt in die KIKokon-Maske.
                </small>
              </div>

              <div className="field m-0" data-testid="ticket-ai-options">
                <div className="flex align-items-center gap-2 mb-2">
                  <Checkbox
                    inputId="sim-ai-enabled"
                    checked={simAiEnabled}
                    onChange={(e) => setSimAiEnabled(Boolean(e.checked))}
                  />
                  <label htmlFor="sim-ai-enabled" className="font-semibold cursor-pointer">
                    Ticket nach der Anlage von der KI aufbereiten lassen
                  </label>
                </div>
                <label htmlFor="sim-ai-profile" className="font-semibold">Modell für die KI-Analyse</label>
                <Dropdown
                  inputId="sim-ai-profile"
                  className="w-full p-inputtext-sm"
                  value={simAiProfileId}
                  options={aiProfileOptions}
                  optionLabel="label"
                  optionValue="value"
                  disabled={!simAiEnabled}
                  onChange={(e) => setSimAiProfileId(e.value ?? '')}
                />
                <small className="text-500 block mt-1">
                  {simAiEnabled
                    ? 'Die Analyse läuft im Hintergrund auf dem Worker und ergänzt danach Ticket und Task.'
                    : 'Ohne KI-Analyse entstehen Ticket und Task sofort mit Ihrer Beschreibung.'}
                </small>
              </div>

              <div className="field m-0">
                <label className="font-semibold">Melder E-Mail</label>
                <InputText
                  className="w-full p-inputtext-sm"
                  value={simEmail}
                  onChange={(e) => setSimEmail(e.target.value)}
                  placeholder="z. B. operator@example.org"
                />
              </div>
            </div>
          </div>
        </div>
      </Dialog>

      {/* Ticket Details & KI Analysis Modal (Jira 2-Column) */}
      {selectedTicket && (
        <Dialog
          header={`Ticket: ${getExternalTicketId(selectedTicket)}`}
          visible={detailVisible}
          style={{ width: '92vw', maxWidth: '1500px' }}
          maximizable
          modal
          onHide={() => setDetailVisible(false)}
          footer={
            <div className="flex flex-wrap justify-content-between align-items-center gap-2 w-full">
              <div className="flex flex-wrap gap-2">
                {selectedTicket.created_task_id ? (
                  <Button
                    label={`Zum Task${selectedTicket.created_task_key ? ` (${selectedTicket.created_task_key})` : ''}`}
                    icon="pi pi-list-check"
                    className="p-button-outlined p-button-sm"
                    onClick={() => handleJumpToTask(selectedTicket)}
                  />
                ) : (
                  <Button
                    label="Task anlegen"
                    icon="pi pi-plus"
                    className="p-button-outlined p-button-warning p-button-sm"
                    loading={Boolean(creatingTaskIds[selectedTicket.id])}
                    onClick={() => handleCreateTaskForTicket(selectedTicket)}
                  />
                )}
                {selectedTicket.deep_link_target_route &&
                  selectedTicket.deep_link_target_route.trim() !== '' &&
                  selectedTicket.deep_link_target_route.trim() !== '/tasks' && (
                    <Button
                      label="Direkt in Zielmaske springen"
                      icon="pi pi-external-link"
                      className="p-button-outlined p-button-sm"
                      onClick={() => {
                        setDetailVisible(false);
                        handleDeepLinkJump(selectedTicket);
                      }}
                    />
                  )}
                <Button
                  label={selectedTicket.is_archived ? 'Wiederherstellen' : 'Archivieren'}
                  icon={selectedTicket.is_archived ? 'pi pi-replay' : 'pi pi-inbox'}
                  className="p-button-outlined p-button-secondary p-button-sm"
                  loading={Boolean(archivingTicketIds[selectedTicket.id])}
                  onClick={() => handleToggleArchive(selectedTicket)}
                />
                <Button
                  label="Change Request als Task anlegen"
                  icon="pi pi-plus-circle"
                  className="p-button-sm"
                  onClick={() => handleOpenChangeRequestDialog(selectedTicket)}
                />
              </div>
              <Button label="Schließen" className="p-button-text p-button-sm" onClick={() => setDetailVisible(false)} />
            </div>
          }
        >
          <div className="grid mt-1 text-sm">
            <div className="col-12 lg:col-8 flex flex-column gap-3">
              <div>
                <h3 className="m-0 text-900">{selectedTicket.title}</h3>
              </div>

              <div className="p-3 border-round surface-50 border-1 surface-border">
                <span className="text-xs font-bold text-500 uppercase tracking-wider block mb-1">Original-Meldung:</span>
                <p className="m-0 text-700 white-space-pre-wrap line-height-3">{selectedTicket.description}</p>
              </div>

              <AttachmentPanel
                ticketId={selectedTicket.id}
                listenGlobalPaste={detailVisible}
              />

              {selectedTicket.ai_reproduction_analysis && (
                <div className="p-3 border-round bg-blue-50 border-1 border-blue-200 text-blue-900">
                  <span className="text-xs font-bold uppercase tracking-wider block mb-1">
                    🤖 KI-Support-Engineer Fehlerreplikation &amp; Diagnose:
                  </span>
                  <MarkdownViewer content={selectedTicket.ai_reproduction_analysis} maxHeight="18rem" />
                </div>
              )}

              {selectedTicket.faq_solution_proposal && (
                <div className="p-3 border-round bg-green-50 border-1 border-green-200 text-green-900">
                  <span className="text-xs font-bold uppercase tracking-wider block mb-1">
                    💡 Vorgeschlagene FAQ-Lösung (1st-Level Support):
                  </span>
                  <p className="m-0 text-xs">{selectedTicket.faq_solution_proposal}</p>
                </div>
              )}
            </div>

            <div className="col-12 lg:col-4">
              <div className="bg-gray-50 border-1 surface-border border-round p-3 flex flex-column gap-2 text-xs">
                <div className="font-bold text-500 uppercase">Ticket-Details</div>
                <div className="flex justify-content-between align-items-center py-1 border-bottom-1 surface-border">
                  <span className="text-500">Status</span>
                  <Tag
                    value={getTicketStatusMeta(selectedTicket.status).label}
                    severity={getTicketStatusMeta(selectedTicket.status).severity}
                  />
                </div>
                <div className="flex justify-content-between align-items-center py-1 border-bottom-1 surface-border">
                  <span className="text-500">Verknüpfter Task</span>
                  {selectedTicket.created_task_id ? (
                    <Button
                      label={selectedTicket.created_task_key || 'Task öffnen'}
                      icon="pi pi-list-check"
                      className="p-button-text p-button-sm text-xs p-0 text-purple-700"
                      onClick={() => handleJumpToTask(selectedTicket)}
                    />
                  ) : (
                    <Tag value="Kein Task" severity="warning" />
                  )}
                </div>
                {selectedTicket.is_archived && (
                  <div className="flex justify-content-between align-items-center py-1 border-bottom-1 surface-border">
                    <span className="text-500">Archiv</span>
                    <Tag value="Archiviert" severity="secondary" icon="pi pi-inbox" />
                  </div>
                )}
                <div className="flex justify-content-between align-items-center py-1 border-bottom-1 surface-border">
                  <span className="text-500">Schweregrad</span>
                  <Tag
                    value={selectedTicket.severity}
                    severity={
                      selectedTicket.severity.includes('1_CRITICAL')
                        ? 'danger'
                        : selectedTicket.severity.includes('2_HIGH')
                        ? 'warning'
                        : 'info'
                    }
                  />
                </div>
                <div className="flex justify-content-between align-items-center py-1 border-bottom-1 surface-border">
                  <span className="text-500">Projekt</span>
                  <span className="font-semibold text-800">{selectedTicket.project_name || 'Global'}</span>
                </div>
                <div className="flex justify-content-between align-items-center py-1 border-bottom-1 surface-border">
                  <span className="text-500">Zielmaske</span>
                  <span className="font-mono text-800">{selectedTicket.deep_link_target_route || '/tasks'}</span>
                </div>
                <div className="flex justify-content-between align-items-center py-1">
                  <span className="text-500">Melder</span>
                  <span className="text-800">{selectedTicket.submitter_email || '—'}</span>
                </div>
              </div>
            </div>
          </div>
        </Dialog>
      )}

      <TaskDialog
        visible={crDialogVisible}
        onHide={() => setCrDialogVisible(false)}
        onSave={handleSaveChangeRequestTask}
        initialValues={crInitialValues}
      />
    </div>
  );
};
