import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Checkbox } from 'primereact/checkbox';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useReleaseGate } from '../context/ReleaseGateContext';
import { useNotify } from '../context/ToastContext';
import { MicButton } from './MicButton';
import { useSettings } from '../context/SettingsContext';
import { useUser } from '../context/UserContext';
import { canDeleteConcept } from '../utils/permissions';
import { Concept, ConceptAction, ConceptCreatedThread, ConceptMessage, ConceptProvider, ConceptSummary, PlanDraft, Project, ProjectRelease } from '../types';
import { RepoHealthBanner } from './RepoHealthBanner';
import { AttachmentPanel } from './AttachmentPanel';
import { ConceptAutomationPanel } from './ConceptAutomationPanel';
import { ConceptPlanTasks } from './ConceptPlanTasks';
import { ConceptContextControls } from './ConceptContextControls';
import { ConceptFilePicker, ConceptFilesRead } from './ConceptFilePicker';
import {
  PROVIDER_LABELS,
  buildConceptExport,
  parseConceptExport,
  countTasks,
  moveTask,
  moveThread,
  orderWarnings,
  parseQuestionsBlock,
  removeTask,
  removeThread,
  stripQuestionsBlock,
  updateTaskField,
  updateThreadField,
} from '../utils/conceptPlan';
import { MarkdownEditor } from './MarkdownEditor';
import { MarkdownViewer } from './MarkdownViewer';

const ACTIONS_BLOCK_RE = /```aktionen[\s\S]*?```/gi;

/** Aktionsvorschläge werden als Knöpfe gezeigt, nicht als JSON im Text. */
export const stripActionsBlock = (text: string) => text.replace(ACTIONS_BLOCK_RE, '').trim();

const STATUS_LABEL: Record<string, string> = {
  TODO: 'To Do',
  REFINEMENT: 'Schärfung',
  REVIEW: 'Review',
  BLOCKED: 'Blockiert',
  DONE: 'Erledigt',
  CLOSED: 'Geschlossen',
  WONT_DO: 'Verworfen',
};

/** Standard-Rollen für KI-Aktionsvorschläge – konfigurierbar über SystemSettings; ADMIN darf immer. */
export const ACTION_EXECUTOR_ROLES = ['PRODUCT_OWNER', 'ARCHITECT', 'LEAD_ARCHITECT', 'ADMIN'];

export const canExecuteActions = (
  role: string | null | undefined,
  allowedRoles?: string[] | null
): boolean => {
  const r = (role || '').trim().toUpperCase();
  if (!r) return false;
  if (r === 'ADMIN') return true;
  const list = Array.isArray(allowedRoles) ? allowedRoles : ACTION_EXECUTOR_ROLES;
  return list.some((entry) => String(entry || '').trim().toUpperCase() === r);
};

export const describeAction = (a: ConceptAction): string => {
  switch (a.type) {
    case 'set_status':
      return `${a.task}: Status auf „${STATUS_LABEL[a.status || ''] || a.status}“ setzen`;
    case 'sync':
      return `${a.task}: „Mit main abgleichen“ starten`;
    case 'publish':
      return `${a.task}: Freigeben (Pull-Request anlegen)`;
    case 'create_task':
      return a.task_kind === 'PRUEFUNG' ? `Prüfaufgabe anlegen: „${a.title}“` : `Neuen Task anlegen: „${a.title}“`;
    default:
      return 'Unbekannte Aktion';
  }
};

const PROVIDER_OPTIONS = (Object.keys(PROVIDER_LABELS) as ConceptProvider[]).map((value) => ({
  value,
  label: PROVIDER_LABELS[value],
}));

type View = 'talk' | 'doc' | 'plan';

/** Abfrageintervall, solange eine KI-Runde im Hintergrund läuft. */
const POLL_INTERVAL_MS = 3000;
/** Releases, in die ein Plan übernommen werden darf (wie `suitable_plan_releases` im Backend). */
const PLAN_RELEASE_STATUSES: ProjectRelease['status'][] = ['PLANNED', 'READY'];

export interface ConceptWorkspaceProps {
  initialProjectId?: string;
}

export const ConceptWorkspace: React.FC<ConceptWorkspaceProps> = ({ initialProjectId }) => {
  const notify = useNotify();
  const runWithRelease = useReleaseGate();
  const navigate = useNavigate();
  const { currentUser } = useUser();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(initialProjectId || '');
  const [concepts, setConcepts] = useState<ConceptSummary[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [concept, setConcept] = useState<Concept | null>(null);
  const [view, setView] = useState<View>('talk');
  const [text, setText] = useState('');
  const [useRepo, setUseRepo] = useState(false);
  const [busy, setBusy] = useState<'' | 'send' | 'derive' | 'apply' | 'save' | 'check'>('');
  const [error, setError] = useState('');
  const [docDraft, setDocDraft] = useState('');
  const [planDraft, setPlanDraft] = useState<PlanDraft | null>(null);
  const [planDirty, setPlanDirty] = useState(false);
  const [structureDraft, setStructureDraft] = useState('');
  const [planInstructions, setPlanInstructions] = useState('');
  const [planReleases, setPlanReleases] = useState<ProjectRelease[]>([]);
  const [created, setCreated] = useState<ConceptCreatedThread[]>([]);
  const [showArchived, setShowArchived] = useState(false);
  const [situationText, setSituationText] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState('');
  const [showNew, setShowNew] = useState(false);
  const [newForm, setNewForm] = useState({ title: '', objective: '', ai_provider: 'worker-claude' as ConceptProvider, ai_model: '' });
  const [showSwitch, setShowSwitch] = useState(false);
  const [showRetry, setShowRetry] = useState(false);
  const [switchForm, setSwitchForm] = useState({ ai_provider: 'worker-claude' as ConceptProvider, ai_model: '', reason: '' });
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const importRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    api
      .getProjects()
      .then((list: Project[]) => {
        setProjects(list);
        if (!projectId && list.length > 0) setProjectId(list[0].id);
      })
      .catch((err: Error) => notify.error(err.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadConcepts = async (pid: string, keepSelection = true) => {
    if (!pid) return;
    try {
      const list = await api.listConcepts(pid, showArchived);
      setConcepts(list);
      if (!keepSelection || !list.some((c) => c.id === selectedId)) setSelectedId(list[0]?.id || '');
    } catch (err: any) {
      notify.error(err.message);
    }
  };

  useEffect(() => {
    setConcept(null);
    loadConcepts(projectId, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, showArchived]);

  const applyConcept = (c: Concept) => {
    setConcept(c);
    // Repo-Kontext ist am Konzept gespeichert (Standard an, sobald das Projekt ein Repo hat)
    setUseRepo(Boolean(c.project_has_repo && (c.use_repo_context ?? true)));
    setDocDraft(c.documentation_markdown || '');
    setPlanDraft(c.plan_draft?.draft ? JSON.parse(JSON.stringify(c.plan_draft.draft)) : null);
    setPlanDirty(false);
    setStructureDraft(c.target_structure || '');
  };

  useEffect(() => {
    setError('');
    setCreated([]);
    if (!selectedId) {
      setConcept(null);
      return;
    }
    api
      .getConcept(selectedId)
      .then(applyConcept)
      .catch((err: Error) => notify.error(err.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView?.({ behavior: 'smooth' });
  }, [concept?.messages.length]);

  const modelLabel = useMemo(() => {
    if (!concept) return '';
    const provider = PROVIDER_LABELS[concept.ai_provider] || concept.ai_provider || 'kein Anbieter';
    const model = concept.ai_model_resolved || concept.ai_model;
    return model ? `${provider} · ${model}` : `${provider} · wird bei der ersten Antwort festgehalten`;
  }, [concept]);

  const { settings } = useSettings();
  const docLimit = settings?.concept_doc_max_chars || 120000;
  const docTooLong = (concept?.documentation_markdown || '').length > docLimit;
  const docLimitText = `Das Konzeptdokument hat ${(concept?.documentation_markdown || '').length.toLocaleString('de-AT')} Zeichen. Die KI bekommt davon nur die ersten ${docLimit.toLocaleString('de-AT')} (Grenze unter Einstellungen → Konzept-Threads). Dokument kürzen oder Grenze erhöhen.`;
  const jobKind = concept?.job?.status === 'RUNNING' ? concept.job.kind || 'message' : '';
  const working = busy !== '' || jobKind !== '';
  const failedJob = concept?.job?.status === 'FAILED' ? concept.job : null;

  // Läuft eine KI-Runde im Hintergrund, alle paar Sekunden nachfragen, bis sie fertig ist.
  useEffect(() => {
    if (!concept || !jobKind) return;
    const id = concept.id;
    const timer = window.setInterval(async () => {
      try {
        const c = await api.getConcept(id);
        if (c.job?.status === 'RUNNING') {
          setConcept((prev) => (prev?.id === id && (prev.job?.repeat !== c.job?.repeat || prev.job?.wait_reason !== c.job?.wait_reason) ? { ...prev, job: c.job } : prev));
          return;
        }
        applyConcept(c);
        if (c.job?.status === 'DONE' && c.job.kind === 'derive') setView('plan');
        loadConcepts(projectId);
      } catch {
        // Netzwerkfehler beim Nachfragen ignorieren, der nächste Versuch kommt gleich.
      }
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [concept?.id, jobKind]);

  const handleArchive = async (archived: boolean) => {
    if (!concept) return;
    try {
      applyConcept(await api.archiveConcept(concept.id, archived));
      notify.success(archived ? 'Konzept archiviert. Über „Archivierte zeigen“ findest du es wieder.' : 'Konzept wiederhergestellt.');
      await loadConcepts(projectId);
    } catch (err: any) {
      notify.error(err.message);
    }
  };

  const handleDelete = () => {
    if (!concept) return;
    const target = concept;
    confirmDialog({
      header: 'Konzept endgültig löschen?',
      message: `„${target.title}“ wird mit dem ganzen Gesprächsverlauf, Konzeptdokument und Plan-Entwurf gelöscht. Das lässt sich nicht rückgängig machen.${
        target.plan_applied ? ' Bereits übernommene Threads und Tasks bleiben erhalten.' : ''
      } Wenn du es nur aus der Liste haben willst, nimm lieber „Archivieren“.`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Endgültig löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        try {
          await api.deleteConcept(target.id);
          notify.success(`Konzept „${target.title}“ gelöscht.`);
          setConcept(null);
          await loadConcepts(projectId, false);
        } catch (err: any) {
          notify.error(err.message);
        }
      },
    });
  };

  const handleCreate = async () => {
    if (!projectId || !newForm.title.trim()) return;
    setBusy('save');
    try {
      const c = await api.createConcept({ project_id: projectId, ...newForm, title: newForm.title.trim() });
      setShowNew(false);
      setNewForm({ title: '', objective: '', ai_provider: newForm.ai_provider, ai_model: '' });
      await loadConcepts(projectId);
      setSelectedId(c.id);
      applyConcept(c);
      setView('talk');
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setBusy('');
    }
  };

  const handleSend = async (override?: string) => {
    const message = (override ?? text).trim();
    if (!concept || !message) return;
    setBusy('send');
    setError('');
    try {
      const c = await api.sendConceptMessage(concept.id, message, useRepo);
      applyConcept(c);
      setText('');
      setView('talk');
      loadConcepts(projectId);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy('');
    }
  };

  /** Letzte Frage mit der aktuellen Dateiauswahl erneut stellen; die alte Antwort wird bei Erfolg ersetzt. */
  const handleRetry = async () => {
    if (!concept) return;
    setBusy('send');
    setError('');
    try {
      applyConcept(await api.retryConcept(concept.id));
      setShowRetry(false);
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setBusy('');
    }
  };

  const handleAdoptIntoDoc = async (m: ConceptMessage) => {
    if (!concept) return;
    const body = stripQuestionsBlock(m.content);
    const next = `${(concept.documentation_markdown || '').trimEnd()}${concept.documentation_markdown ? '\n\n' : ''}${body}\n`;
    try {
      applyConcept(await api.updateConceptDocument(concept.id, next));
      notify.success('Antwort ins Konzeptdokument übernommen.');
    } catch (err: any) {
      notify.error(err.message);
    }
  };

  const handleSaveDoc = async () => {
    if (!concept) return;
    setBusy('save');
    try {
      applyConcept(await api.updateConceptDocument(concept.id, docDraft));
      notify.success('Konzeptdokument gespeichert.');
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setBusy('');
    }
  };

  const handleSwitchModel = async () => {
    if (!concept || switchForm.reason.trim().length < 3) return;
    try {
      applyConcept(await api.switchConceptModel(concept.id, { ...switchForm, reason: switchForm.reason.trim() }));
      setShowSwitch(false);
      setSwitchForm({ ...switchForm, reason: '' });
      notify.success('Modell gewechselt. Der Wechsel ist im Verlauf vermerkt.');
    } catch (err: any) {
      notify.error(err.message);
    }
  };

  const handleDerive = async () => {
    if (!concept) return;
    setBusy('derive');
    setError('');
    try {
      applyConcept(await api.deriveConceptPlan(concept.id, planInstructions.trim()));
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy('');
    }
  };

  /** Dateipfade des Entwurfs gegen die Repos prüfen (Hintergrund; das Ergebnis kommt über das Polling). */
  const handleCheckPlan = async () => {
    if (!concept) return;
    setBusy('check');
    try {
      applyConcept(await api.checkConceptPlan(concept.id));
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setBusy('');
    }
  };

  // TW-338: Vorhandene, noch nicht deployte Releases des Projekts stehen für die Planübernahme zur Wahl.
  const conceptProjectId = concept?.project_id || '';
  const conceptApplied = Boolean(concept?.plan_applied);
  useEffect(() => {
    setPlanReleases([]);
    if (!conceptProjectId || conceptApplied) return;
    let alive = true;
    api
      .getProjectReleases(conceptProjectId)
      .then((list: ProjectRelease[]) => {
        if (alive) setPlanReleases(list.filter((r) => PLAN_RELEASE_STATUSES.includes(r.status)));
      })
      .catch((err: Error) => notify.error(err.message));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conceptProjectId, conceptApplied]);

  const releaseTargetOptions = useMemo(
    () => [
      { label: 'Neues Release anlegen', value: '' },
      ...planReleases.map((r) => ({ label: `${r.version} · ${r.title}`, value: r.id })),
    ],
    [planReleases],
  );
  const selectedPlanRelease = planReleases.find((r) => r.id === planDraft?.release?.release_id);

  const editRelease = (field: 'release_id' | 'version' | 'title' | 'goal', value: string) => {
    if (!planDraft) return;
    const release = { version: '', title: '', goal: '', ...(planDraft.release || {}) };
    editPlan({ ...planDraft, release: { ...release, [field]: value } });
  };

  const editPlan = (next: PlanDraft) => {
    setPlanDraft(next);
    setPlanDirty(true);
  };

  /** Nach der Übernahme: Ziel-Struktur am Konzept ändern; gilt für alle künftigen Läufe seiner Tasks. */
  const handleSaveStructure = async () => {
    if (!concept) return;
    setBusy('save');
    try {
      applyConcept(await api.setConceptTargetStructure(concept.id, structureDraft.trim()));
      notify.success('Ziel-Struktur gespeichert. Sie gilt ab dem nächsten KI-Lauf.');
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setBusy('');
    }
  };

  const handleSavePlan = async () => {
    if (!concept || !planDraft) return false;
    setBusy('save');
    try {
      applyConcept(await api.saveConceptPlanDraft(concept.id, planDraft));
      return true;
    } catch (err: any) {
      notify.error(err.message);
      return false;
    } finally {
      setBusy('');
    }
  };

  const handleExport = () => {
    if (!concept || !planDraft) return;
    const data = buildConceptExport(concept, planDraft);
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const safeTitle = concept.title.replace(/[^A-Za-z0-9ÄÖÜäöüß_-]+/g, '-').replace(/-+/g, '-').slice(0, 60);
    link.href = url;
    link.download = `plan-${concept.thread_key || 'konzept'}-${safeTitle}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const handleImportFile = async (file: File | undefined) => {
    if (!concept || !file) return;
    setBusy('save');
    try {
      const data = parseConceptExport(await file.text());
      let current = concept;
      if (data.documentation_markdown && !concept.documentation_markdown.trim()) {
        current = await api.updateConceptDocument(concept.id, data.documentation_markdown);
      }
      current = await api.saveConceptPlanDraft(current.id, data.plan);
      applyConcept(current);
      setView('plan');
      notify.success(
        `Entwurf importiert${data.source_thread_key ? ` (aus ${data.source_thread_key})` : ''}: ${data.plan.threads.length} Threads. Bitte prüfen und übernehmen.`,
      );
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setBusy('');
      if (importRef.current) importRef.current.value = '';
    }
  };

  const handleApply = () => {
    if (!concept || !planDraft) return;
    confirmDialog({
      header: 'Umsetzungsplan übernehmen',
      message: `${planDraft.threads.length} Threads mit ${countTasks(planDraft)} Tasks werden im Projekt angelegt, in dieser Reihenfolge und mit den Abhängigkeiten.${
        selectedPlanRelease ? ` Die Tasks werden in Plan-Reihenfolge an Release ${selectedPlanRelease.version} angehängt.` : ''
      } Das geht nur einmal.`,
      icon: 'pi pi-sitemap',
      acceptLabel: 'Übernehmen',
      rejectLabel: 'Abbrechen',
      accept: async () => {
        if (planDirty && !(await handleSavePlan())) return;
        setBusy('apply');
        try {
          const res = await api.applyConceptPlan(concept.id);
          applyConcept(res.concept);
          setCreated(res.created_threads);
          notify.success(`${res.created_threads.length} Threads angelegt.`);
          loadConcepts(projectId);
        } catch (err: any) {
          notify.error(err.message);
        } finally {
          setBusy('');
        }
      },
    });
  };

  const toggleSituation = async (enabled: boolean) => {
    if (!concept) return;
    try {
      applyConcept(await api.setConceptSituation(concept.id, enabled));
    } catch (err: any) {
      notify.error(err.message || 'Lagebild konnte nicht umgeschaltet werden.');
    }
  };

  const showSituation = async () => {
    if (!concept) return;
    setSituationText('');
    try {
      setSituationText((await api.previewConceptSituation(concept.id)).text);
    } catch (err: any) {
      setSituationText(null);
      notify.error(err.message || 'Lagebild konnte nicht geladen werden.');
    }
  };

  const allowedActionRoles = useMemo(() => {
    const base = Array.isArray(settings.situation_action_roles)
      ? settings.situation_action_roles
      : ACTION_EXECUTOR_ROLES;
    return base.includes('ADMIN') ? base : [...base, 'ADMIN'];
  }, [settings.situation_action_roles]);

  const mayExecuteActions = canExecuteActions(currentUser?.role, settings.situation_action_roles);
  const lockedActionHint = `Nur freigegebene Rollen dürfen diese Aktion ausführen (${allowedActionRoles.join(', ')}).`;

  const runAction = (m: ConceptMessage, index: number, action: ConceptAction) => {
    if (!concept) return;
    confirmDialog({
      header: 'Aktion ausführen?',
      message: `${describeAction(action)}${action.reason ? ` – Begründung der KI: ${action.reason}` : ''}`,
      icon: 'pi pi-question-circle',
      acceptLabel: 'Ausführen',
      rejectLabel: 'Abbrechen',
      accept: async () => {
        setActionBusy(`${m.id}:${index}`);
        try {
          const execute = () => api.executeConceptAction(concept.id, m.id, index);
          const res = await runWithRelease({
            assignBeforeRetry: true,
            findTask: async () => {
              const number = action.task?.match(/^[A-Z][A-Z0-9]*-(\d+)$/)?.[1];
              if (number) {
                const tasks = await api.getTasks({ project_id: concept.project_id, search: number });
                const task = tasks.find((candidate) =>
                  candidate.project_id === concept.project_id && candidate.task_number === Number(number)
                );
                if (task) return task;
              }
              throw new Error('Der Task dieser Konzept-Aktion konnte im Projekt nicht gefunden werden.');
            },
          }, execute);
          if (!res) return;
          applyConcept(res.concept);
          if (res.ok) notify.success(res.message);
          else notify.error(res.message);
        } catch (err: any) {
          notify.error(err.message || 'Aktion fehlgeschlagen.');
        } finally {
          setActionBusy('');
        }
      },
    });
  };

  const planApplied = Boolean(concept?.plan_draft?.applied);
  const planCheck = concept?.plan_draft?.check;
  const warnings = planDraft ? orderWarnings(planDraft) : [];

  const renderMessage = (m: ConceptMessage, isLast: boolean) => {
    if (m.role === 'SYSTEM') {
      return (
        <div key={m.id} className="text-xs text-600 surface-100 border-round p-2 flex align-items-start gap-2">
          <i className="pi pi-info-circle mt-1" />
          <span>{m.content}</span>
        </div>
      );
    }
    const isUser = m.role === 'USER';
    const questions = !isUser ? parseQuestionsBlock(m.content) : [];
    return (
      <div
        key={m.id}
        className={`border-round p-3 ${isUser ? 'bg-indigo-50 align-self-end' : 'bg-white border-1 surface-border'}`}
        style={{ maxWidth: '92%' }}
      >
        <div className="flex justify-content-between align-items-center gap-2 mb-1 text-xs text-500">
          <span className="font-semibold">
            {isUser ? m.author_name || 'Mensch' : 'KI'}
            {m.summarized && <Tag value="zusammengefasst" severity="secondary" className="ml-2 text-xs" />}
          </span>
          <span>{new Date(m.created_at).toLocaleString('de-AT')}</span>
        </div>
        {isUser ? (
          <div className="text-sm white-space-pre-wrap">{m.content}</div>
        ) : (
          <MarkdownViewer content={stripActionsBlock(stripQuestionsBlock(m.content))} />
        )}
        {!isUser && (m.actions || []).length > 0 && (
          <div className="mt-2 flex flex-column gap-1" data-testid="concept-actions">
            <div className="text-xs font-semibold text-600">Vorgeschlagene Aktionen (jede einzeln per Klick)</div>
            {(m.actions || []).map((a, idx) => {
              const done = (m.executed_actions || []).find((d) => d.index === idx);
              return (
                <div key={idx} className="surface-50 border-round p-2 flex align-items-center justify-content-between gap-2 flex-wrap">
                  <div className="text-sm">
                    <div>{describeAction(a)}</div>
                    {a.reason && <div className="text-xs text-600">{a.reason}</div>}
                    {done && <div className={`text-xs ${done.ok ? 'text-green-700' : 'text-red-600'}`}>{done.message}</div>}
                  </div>
                  {done?.ok ? (
                    <Tag value={`erledigt${done.actor ? ` · ${done.actor}` : ''}`} severity="success" />
                  ) : (
                    <span title={mayExecuteActions ? undefined : lockedActionHint}>
                      <Button
                        type="button"
                        size="small"
                        outlined
                        icon={mayExecuteActions ? 'pi pi-play' : 'pi pi-lock'}
                        label={done ? 'Erneut versuchen' : 'Ausführen'}
                        loading={actionBusy === `${m.id}:${idx}`}
                        disabled={working || Boolean(actionBusy) || !mayExecuteActions}
                        tooltip={mayExecuteActions ? undefined : lockedActionHint}
                        tooltipOptions={{ position: 'top', showOnDisabled: true }}
                        onClick={() => runAction(m, idx, a)}
                      />
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        )}
        {questions.length > 0 && isLast && !planApplied && (
          <div className="mt-2 flex flex-column gap-2">
            {questions.map((q) => (
              <div key={q.question} className="surface-50 border-round p-2">
                <div className="text-xs font-semibold mb-1">{q.question}</div>
                <div className="flex flex-wrap gap-1">
                  {q.options.map((opt) => (
                    <Button
                      key={opt}
                      type="button"
                      size="small"
                      outlined
                      label={opt}
                      disabled={working}
                      onClick={() => setText((prev) => (prev ? `${prev}\n` : '') + `${q.question} → ${opt}`)}
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
        {!isUser && (
          <div className="flex justify-content-end flex-wrap gap-2 mt-2 text-xs text-500 align-items-center">
            {m.model_name && <span>{m.model_name}</span>}
            {isLast && concept?.project_has_repo && !planApplied && (
              <Button
                type="button"
                size="small"
                text
                icon="pi pi-refresh"
                label="Mit mehr Kontext wiederholen"
                disabled={working || (m.executed_actions || []).length > 0}
                onClick={() => setShowRetry(true)}
              />
            )}
            <Button
              type="button"
              size="small"
              text
              icon="pi pi-file-import"
              label="Ins Konzeptdokument"
              onClick={() => handleAdoptIntoDoc(m)}
            />
          </div>
        )}
      </div>
    );
  };

  const renderPlan = () => {
    if (!planDraft) {
      return (
        <div className="flex flex-column gap-2">
          <Message
            severity="info"
            text="Noch kein Plan. Wenn das Brainstorming steht, leitet die KI daraus Threads und Tasks mit Reihenfolge und Abhängigkeiten ab. Du prüfst den Entwurf hier, bevor etwas angelegt wird."
          />
          <InputTextarea
            rows={3}
            autoResize
            value={planInstructions}
            onChange={(e) => setPlanInstructions(e.target.value)}
            placeholder="Optionale Vorgaben, z. B. höchstens 3 Threads, TDD für Backend-Tasks"
          />
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              icon="pi pi-upload"
              label="Entwurf importieren"
              outlined
              disabled={!concept || working}
              onClick={() => importRef.current?.click()}
            />
            <Button
              type="button"
              icon="pi pi-sitemap"
              label="Umsetzungsplan ableiten"
              loading={busy === 'derive' || jobKind === 'derive'}
              disabled={!concept || concept.messages.length === 0 || working}
              onClick={handleDerive}
            />
          </div>
        </div>
      );
    }
    return (
      <div className="flex flex-column gap-3">
        {planDraft.summary_markdown && (
          <div className="surface-50 border-round p-2">
            <MarkdownViewer content={planDraft.summary_markdown} />
          </div>
        )}
        <div className="flex flex-column gap-1" data-testid="plan-target-structure">
          <label htmlFor="plan-target-structure-input" className="font-semibold text-sm">
            Ziel-Struktur
          </label>
          <InputTextarea
            id="plan-target-structure-input"
            rows={4}
            autoResize
            maxLength={6000}
            value={planApplied ? structureDraft : planDraft.target_structure_markdown || ''}
            onChange={(e) =>
              planApplied
                ? setStructureDraft(e.target.value)
                : editPlan({ ...planDraft, target_structure_markdown: e.target.value })
            }
            placeholder="z. B. Backend in backend/apps/<app>/, Frontend in frontend/src/pages/; bestehende Komponente X wiederverwenden, nichts kopieren"
          />
          <small className="text-600">
            {planApplied
              ? 'Geht in den Prompt jedes Tasks aus diesem Konzept. Eine Änderung gilt ab dem nächsten KI-Lauf.'
              : 'Vorschlag der KI: Ordner, App-Grenzen, Wiederverwenden oder Kopieren. Mit „Plan übernehmen“ bestätigst du sie; danach geht sie in den Prompt jedes Tasks.'}
          </small>
          {planApplied && (
            <div>
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-save"
                label="Ziel-Struktur speichern"
                loading={busy === 'save'}
                disabled={working || structureDraft.trim() === (concept?.target_structure || '').trim()}
                onClick={handleSaveStructure}
              />
            </div>
          )}
        </div>
        <div className="flex flex-column gap-1" data-testid="plan-release">
          <span className="font-semibold text-sm">Release</span>
          {!planApplied && (
            <div data-testid="plan-release-target">
              <Dropdown
                className="p-inputtext-sm w-full"
                aria-label="Release-Auswahl"
                options={releaseTargetOptions}
                optionLabel="label"
                optionValue="value"
                value={planDraft.release?.release_id || ''}
                onChange={(e) => editRelease('release_id', e.value || '')}
              />
            </div>
          )}
          {!planApplied && selectedPlanRelease ? (
            <small className="text-600">
              {`Die neuen Tasks werden in Plan-Reihenfolge ans Ende der vorhandenen Reihenfolge von Release ${selectedPlanRelease.version} angehängt.`}
            </small>
          ) : (
          <>
          <div className="flex flex-wrap gap-2">
            <InputText
              className="p-inputtext-sm"
              style={{ width: '9rem' }}
              aria-label="Release-Version"
              maxLength={50}
              value={planDraft.release?.version || ''}
              disabled={planApplied}
              onChange={(e) => editRelease('version', e.target.value)}
              placeholder="z. B. v1.5.0"
            />
            <InputText
              className="p-inputtext-sm flex-1"
              style={{ minWidth: '14rem' }}
              aria-label="Release-Titel"
              maxLength={200}
              value={planDraft.release?.title || ''}
              disabled={planApplied}
              onChange={(e) => editRelease('title', e.target.value)}
              placeholder="Titel, z. B. Rollen und Katalog"
            />
          </div>
          <InputText
            className="p-inputtext-sm"
            aria-label="Release-Ziel"
            maxLength={500}
            value={planDraft.release?.goal || ''}
            disabled={planApplied}
            onChange={(e) => editRelease('goal', e.target.value)}
            placeholder="Ziel in einem Satz"
          />
          <small className="text-600">
            {planApplied
              ? concept?.plan_draft.release_version
                ? `Alle Tasks dieses Plans hängen am Release ${concept.plan_draft.release_version}.`
                : 'Für diesen Plan wurde kein Release angelegt.'
              : 'Vorschlag der KI. Mit „Plan übernehmen“ wird das Release angelegt und jedem Task in der berechneten Umsetzungsreihenfolge zugeordnet; ohne Version bekommt es eine Entwurfsnummer, eine vorhandene Version wird wiederverwendet. Ohne Titel entsteht kein Release.'}
          </small>
          </>
          )}
        </div>
        {!planApplied && (
          <div className="flex flex-column gap-2" data-testid="plan-check">
            {(planCheck?.warnings || []).map((w) => (
              <Message key={`${w.task_key}-${w.kind}-${w.path}`} severity="warn" text={w.message} />
            ))}
            {(planCheck?.unchecked || []).length > 0 && (
              <Message
                severity="info"
                text={`Dateiliste nicht abrufbar für: ${planCheck?.unchecked.join(', ')}. Die Pfade dieser Anwendung sind nicht geprüft.`}
              />
            )}
            <div className="flex align-items-center gap-2 flex-wrap">
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-search"
                label="Dateipfade prüfen"
                loading={busy === 'check' || jobKind === 'check'}
                disabled={working || planDirty}
                onClick={handleCheckPlan}
              />
              <small className="text-600">
                {planDirty
                  ? 'Erst den Entwurf speichern, dann prüfen.'
                  : planCheck?.paths_checked
                    ? `Dateipfade geprüft${(planCheck.warnings || []).length === 0 ? ', keine Auffälligkeit' : ''}.`
                    : 'Dateipfade noch nicht gegen die Repos geprüft.'}
              </small>
            </div>
          </div>
        )}
        {warnings.map((w) => (
          <Message key={w} severity="warn" text={w} />
        ))}
        {planDraft.threads.map((th, ti) => (
          <div key={th.key} className="border-1 surface-border border-round p-2 bg-white" data-testid={`plan-thread-${th.key}`}>
            <div className="flex align-items-center gap-2 flex-wrap">
              <Tag value={`${ti + 1}`} />
              <Tag value={th.key} severity="secondary" />
              <InputText
                className="p-inputtext-sm flex-1"
                value={th.title}
                disabled={planApplied}
                onChange={(e) => editPlan(updateThreadField(planDraft, ti, 'title', e.target.value))}
              />
              <Tag value={th.priority} severity={th.priority === 'HIGH' || th.priority === 'CRITICAL' ? 'warning' : 'info'} />
              {th.depends_on.length > 0 && <span className="text-xs text-600">nach {th.depends_on.join(', ')}</span>}
              {!planApplied && (
                <span className="flex gap-1">
                  <Button type="button" size="small" text icon="pi pi-arrow-up" aria-label="Thread nach oben" disabled={ti === 0} onClick={() => editPlan(moveThread(planDraft, ti, -1))} />
                  <Button type="button" size="small" text icon="pi pi-arrow-down" aria-label="Thread nach unten" disabled={ti === planDraft.threads.length - 1} onClick={() => editPlan(moveThread(planDraft, ti, 1))} />
                  <Button type="button" size="small" text severity="danger" icon="pi pi-trash" aria-label="Thread entfernen" onClick={() => editPlan(removeThread(planDraft, ti))} />
                </span>
              )}
            </div>
            {th.objective && <div className="text-xs text-600 mt-1">{th.objective}</div>}
            <div className="flex flex-column gap-1 mt-2 pl-3">
              {th.tasks.map((t, ki) => (
                <div key={t.key} className="flex align-items-center gap-2 flex-wrap">
                  <span className="text-xs text-500" style={{ minWidth: '2.5rem' }}>{t.key}</span>
                  <InputText
                    className="p-inputtext-sm flex-1"
                    value={t.title}
                    disabled={planApplied}
                    title={[t.description, ...t.acceptance_criteria.map((c) => `• ${c}`)].filter(Boolean).join('\n')}
                    onChange={(e) => editPlan(updateTaskField(planDraft, ti, ki, 'title', e.target.value))}
                  />
                  {t.kind === 'PRUEFUNG' && <Tag value="Prüfaufgabe" icon="pi pi-search" severity="info" className="text-xs" />}
                  {t.application && <Tag value={t.application} icon="pi pi-box" severity="secondary" className="text-xs" title="Ziel-Anwendung (Repo)" />}
                  <Tag value={t.required_skill} severity="secondary" className="text-xs" />
                  <span className="text-xs text-600">{t.story_points} SP</span>
                  {t.depends_on.length > 0 && <span className="text-xs text-600">nach {t.depends_on.join(', ')}</span>}
                  {!planApplied && (
                    <span className="flex gap-1">
                      <Button type="button" size="small" text icon="pi pi-arrow-up" aria-label="Task nach oben" disabled={ki === 0} onClick={() => editPlan(moveTask(planDraft, ti, ki, -1))} />
                      <Button type="button" size="small" text icon="pi pi-arrow-down" aria-label="Task nach unten" disabled={ki === th.tasks.length - 1} onClick={() => editPlan(moveTask(planDraft, ti, ki, 1))} />
                      <Button type="button" size="small" text severity="danger" icon="pi pi-times" aria-label="Task entfernen" onClick={() => editPlan(removeTask(planDraft, ti, ki))} />
                    </span>
                  )}
                </div>
              ))}
            </div>
          </div>
        ))}
        <div>
          <Button
            type="button"
            size="small"
            text
            icon="pi pi-download"
            label="Entwurf exportieren (z. B. für Prod)"
            onClick={handleExport}
          />
        </div>
        {planApplied ? (
          <>
            <Message
              severity="success"
              text={`Plan übernommen${concept?.plan_draft.applied_by ? ` von ${concept.plan_draft.applied_by}` : ''}. Die Threads stehen in dieser Reihenfolge im Projekt.`}
            />
            {concept && <ConceptPlanTasks concept={concept} />}
            {concept && <ConceptAutomationPanel threadId={concept.id} />}
          </>
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              icon="pi pi-save"
              label="Entwurf speichern"
              outlined
              disabled={!planDirty || working}
              loading={busy === 'save'}
              onClick={handleSavePlan}
            />
            <Button
              type="button"
              icon="pi pi-upload"
              label="Entwurf importieren"
              outlined
              disabled={working}
              onClick={() => importRef.current?.click()}
            />
            <Button
              type="button"
              icon="pi pi-refresh"
              label="Neu ableiten"
              outlined
              loading={busy === 'derive' || jobKind === 'derive'}
              disabled={working}
              onClick={handleDerive}
            />
            <Button
              type="button"
              icon="pi pi-check"
              severity="success"
              label={`Plan übernehmen (${planDraft.threads.length} Threads, ${countTasks(planDraft)} Tasks)`}
              loading={busy === 'apply'}
              disabled={working || planDraft.threads.length === 0}
              onClick={handleApply}
            />
          </div>
        )}
        {created.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {created.map((c) => (
              <Button
                key={c.id}
                type="button"
                size="small"
                text
                icon="pi pi-external-link"
                label={`${c.thread_key} ${c.title}`}
                onClick={() => navigate(`/projects?project=${projectId}&thread=${c.id}`)}
              />
            ))}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="grid">
      <ConfirmDialog />
      <input
        ref={importRef}
        type="file"
        accept="application/json,.json"
        className="hidden"
        data-testid="plan-import-input"
        onChange={(e) => handleImportFile(e.target.files?.[0])}
      />
      <div className="col-12 lg:col-3">
        <Card className="h-full">
          <div className="flex flex-column gap-2 p-fluid text-sm">
            <label className="font-semibold text-xs">Projekt</label>
            <Dropdown
              value={projectId}
              options={projects.map((p) => ({ label: p.name, value: p.id }))}
              placeholder="Projekt wählen..."
              onChange={(e) => setProjectId(e.value)}
              className="p-inputtext-sm"
            />
            <Button
              type="button"
              icon="pi pi-plus"
              label="Neues Konzept"
              size="small"
              disabled={!projectId}
              onClick={() => setShowNew(true)}
            />
            <div className="flex align-items-center gap-2 text-xs mt-1">
              <Checkbox inputId="concept-show-archived" checked={showArchived} onChange={(e) => setShowArchived(Boolean(e.checked))} />
              <label htmlFor="concept-show-archived">Archivierte zeigen</label>
            </div>
            <div className="flex flex-column gap-1 mt-2">
              {concepts.length === 0 && <span className="text-xs text-500">Noch keine Konzept-Threads in diesem Projekt.</span>}
              {concepts.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  className={`text-left border-round p-2 cursor-pointer border-1 ${c.id === selectedId ? 'border-indigo-400 bg-indigo-50' : 'surface-border bg-white'} ${c.archived ? 'opacity-60' : ''}`}
                  onClick={() => setSelectedId(c.id)}
                >
                  <div className="text-xs text-500">{c.thread_key}</div>
                  <div className="text-sm font-semibold">{c.title}</div>
                  <div className="text-xs text-500">
                    {c.message_count} Nachrichten{c.plan_applied ? ' · Plan übernommen' : ''}{c.archived ? ' · archiviert' : ''}
                  </div>
                </button>
              ))}
            </div>
          </div>
        </Card>
      </div>

      <div className="col-12 lg:col-9">
        {!concept ? (
          <Card>
            <Message
              severity="info"
              text="Wähle links ein Konzept oder lege ein neues an. Der Verlauf wird im Thread gespeichert, das Modell bleibt für das ganze Brainstorming gleich."
            />
          </Card>
        ) : (
          <Card>
            <div className="flex flex-wrap justify-content-between align-items-start gap-2 mb-2">
              <div>
                <div className="text-xs text-500">{concept.thread_key} · {concept.project_name}</div>
                <div className="text-lg font-bold">{concept.title}</div>
                {concept.objective && <div className="text-sm text-600">{concept.objective}</div>}
              </div>
              <div className="flex align-items-center gap-2 flex-wrap">
                <Tag icon="pi pi-lock" severity="info" value={`Modell: ${modelLabel}`} data-testid="concept-model" />
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-sync"
                  label="Modell wechseln"
                  onClick={() => {
                    setSwitchForm({ ai_provider: (concept.ai_provider || 'worker-claude') as ConceptProvider, ai_model: '', reason: '' });
                    setShowSwitch(true);
                  }}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  severity="secondary"
                  icon={concept.archived ? 'pi pi-replay' : 'pi pi-inbox'}
                  label={concept.archived ? 'Wiederherstellen' : 'Archivieren'}
                  disabled={jobKind !== ''}
                  onClick={() => handleArchive(!concept.archived)}
                />
                {canDeleteConcept(currentUser.role) && (
                  <Button
                    type="button"
                    size="small"
                    text
                    severity="danger"
                    icon="pi pi-trash"
                    label="Löschen"
                    disabled={jobKind !== ''}
                    onClick={handleDelete}
                  />
                )}
              </div>
            </div>
            {concept.is_paused && <Message severity="warn" text="Dieser Thread ist pausiert (Not-Aus). Die KI antwortet erst nach dem Fortsetzen." />}

            <div className="tw-toggle-bar gap-1 border-bottom-1 surface-border mb-3">
              <Button type="button" size="small" text={view !== 'talk'} icon="pi pi-comments" label={`Gespräch (${concept.messages.length})`} onClick={() => setView('talk')} />
              <Button type="button" size="small" text={view !== 'doc'} icon="pi pi-file-edit" label="Konzeptdokument" onClick={() => setView('doc')} />
              <Button type="button" size="small" text={view !== 'plan'} icon="pi pi-sitemap" label={planApplied ? 'Umsetzungsplan ✓' : 'Umsetzungsplan'} onClick={() => setView('plan')} />
            </div>

            {error && <Message severity="error" text={error} className="w-full mb-2" />}
            {!error && failedJob && (
              <div className="flex align-items-center gap-2 mb-2 flex-wrap" data-testid="concept-job-failed">
                <Message
                  severity="error"
                  className="flex-1"
                  text={`${failedJob.kind === 'derive' ? 'Plan-Ableitung' : 'Letzte Runde'} fehlgeschlagen: ${failedJob.error || 'unbekannter Fehler'}`}
                />
                {failedJob.kind === 'message' && failedJob.input && !text && (
                  <Button
                    type="button"
                    size="small"
                    outlined
                    icon="pi pi-replay"
                    label="Text wieder ins Eingabefeld"
                    onClick={() => {
                      setText(failedJob.input || '');
                      setView('talk');
                    }}
                  />
                )}
              </div>
            )}

            {view === 'talk' && (
              <div className="flex flex-column gap-2">
                {concept.situation_enabled && concept.project_has_repo && <RepoHealthBanner projectId={concept.project_id} />}
                {concept.conversation_summary && (
                  <details className="surface-50 border-round p-2 text-sm">
                    <summary className="cursor-pointer text-xs font-semibold">Zusammenfassung älterer Runden</summary>
                    <MarkdownViewer content={concept.conversation_summary} />
                  </details>
                )}
                <div className="flex flex-column gap-2" style={{ maxHeight: '55vh', overflowY: 'auto' }}>
                  {concept.messages.length === 0 && (
                    <span className="text-sm text-500">Beschreibe die Idee oder das Problem. Die KI fragt Schritt für Schritt nach und schlägt Optionen vor.</span>
                  )}
                  {concept.messages.map((m, i) => renderMessage(m, i === concept.messages.length - 1))}
                  {jobKind === 'message' && concept.job?.input && (
                    <div className="border-round p-3 bg-indigo-50 align-self-end opacity-70" style={{ maxWidth: '92%' }}>
                      <div className="text-xs text-500 font-semibold mb-1">{concept.job.actor || 'Mensch'} · wird gesendet</div>
                      <div className="text-sm white-space-pre-wrap">{concept.job.input}</div>
                    </div>
                  )}
                  {jobKind && (
                    <div className="flex align-items-center gap-2 text-sm text-600" data-testid="concept-job-running">
                      <i className="pi pi-spin pi-spinner" />
                      <span>
                        {jobKind === 'derive' ? 'KI leitet den Umsetzungsplan ab …' : jobKind === 'check' ? 'Dateipfade werden geprüft …' : concept.job?.repeat ? `KI hat fehlende Dateien nachgefordert und antwortet erneut (${concept.job.repeat}. Wiederholung) …` : jobKind === 'retry' ? 'KI beantwortet die letzte Frage mit mehr Kontext neu …' : 'KI denkt …'} {concept.job?.wait_reason} Du kannst die Seite verlassen, die Antwort wird gespeichert.
                      </span>
                    </div>
                  )}
                  <div ref={bottomRef} />
                </div>
                {docTooLong && <Message severity="warn" className="w-full" text={docLimitText} data-testid="concept-doc-too-long" />}
                <InputTextarea
                  rows={3}
                  autoResize
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  placeholder="Deine Nachricht (Strg+Enter zum Senden)"
                  disabled={working || planApplied}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) handleSend();
                  }}
                />
                <div>
                  <MicButton value={text} onChange={setText} disabled={working || planApplied} />
                </div>
                <AttachmentPanel threadId={concept.id} listenGlobalPaste />
                <div className="flex justify-content-between align-items-center flex-wrap gap-2">
                  <div className="flex align-items-center gap-2 text-xs">
                    <Checkbox
                      inputId="concept-repo"
                      checked={useRepo}
                      disabled={!concept.project_has_repo}
                      onChange={(e) => setUseRepo(Boolean(e.checked))}
                    />
                    <label htmlFor="concept-repo" title="Die KI liest das Projekt-Repo read-only (ganzer Dateibaum, passende Quelldateien; CLI-Modelle laufen im Repo). Gilt auch für „Plan ableiten“ und wird am Konzept gemerkt.">Repo-Kontext einbeziehen</label>
                    {!concept.project_has_repo ? (
                      <span className="text-500">· am Projekt ist kein „Lokaler Repo-Pfad (Worker)“ eingetragen</span>
                    ) : null}
                    <Checkbox
                      inputId="concept-situation"
                      className="ml-3"
                      checked={Boolean(concept.situation_enabled)}
                      disabled={working}
                      onChange={(e) => void toggleSituation(Boolean(e.checked))}
                    />
                    <label htmlFor="concept-situation" title="Tasks, PRs, Worker-Klon und Stages gehen bei jeder Runde mit; die KI darf Aktionen als Knöpfe vorschlagen.">
                      Lagebild mitsenden (Lage-Thread)
                    </label>
                    {concept.situation_enabled && (
                      <Button type="button" size="small" text label="Lagebild ansehen" onClick={() => void showSituation()} />
                    )}
                  </div>
                  <Button
                    type="button"
                    icon="pi pi-send"
                    label="Senden"
                    loading={busy === 'send' || jobKind === 'message'}
                    disabled={!text.trim() || working || planApplied}
                    onClick={() => handleSend()}
                  />
                </div>
                <ConceptContextControls concept={concept} working={working || planApplied} onConcept={applyConcept} />
              </div>
            )}

            {view === 'doc' && (
              <div className="flex flex-column gap-2">
                {docDraft.length > docLimit && (
                  <Message
                    severity="warn"
                    className="w-full"
                    text={`${docDraft.length.toLocaleString('de-AT')} von höchstens ${docLimit.toLocaleString('de-AT')} Zeichen: Der Rest geht nicht an die KI.`}
                  />
                )}
                <MarkdownEditor
                  value={docDraft}
                  onChange={setDocDraft}
                  resetKey={concept.id}
                  placeholder="Ziel, Entscheidungen, Architektur, offene Fragen..."
                  minHeight="24rem"
                />
                <div>
                  <Button
                    type="button"
                    icon="pi pi-save"
                    label="Konzeptdokument speichern"
                    loading={busy === 'save'}
                    disabled={docDraft === (concept.documentation_markdown || '') || working}
                    onClick={handleSaveDoc}
                  />
                </div>
              </div>
            )}

            {view === 'plan' && renderPlan()}
          </Card>
        )}
      </div>

      <Dialog
        header="Lagebild (so sieht es die KI bei der nächsten Runde)"
        visible={situationText !== null}
        style={{ width: 'min(60rem, 95vw)' }}
        onHide={() => setSituationText(null)}
      >
        {situationText === '' ? (
          <div className="text-sm text-600">
            <i className="pi pi-spin pi-spinner mr-2" />
            Lagebild wird zusammengestellt …
          </div>
        ) : (
          <pre className="text-xs white-space-pre-wrap m-0" style={{ maxHeight: '65vh', overflowY: 'auto' }}>
            {situationText}
          </pre>
        )}
      </Dialog>

      <Dialog header="Neues Konzept" visible={showNew} style={{ width: 'min(36rem, 95vw)' }} onHide={() => setShowNew(false)}>
        <div className="flex flex-column gap-2 p-fluid text-sm">
          <label className="font-semibold text-xs" htmlFor="concept-title">Titel *</label>
          <InputText id="concept-title" value={newForm.title} placeholder="z. B. Rollenprofile und Anwendungskatalog" onChange={(e) => setNewForm({ ...newForm, title: e.target.value })} />
          <label className="font-semibold text-xs" htmlFor="concept-objective">Worum geht es?</label>
          <InputTextarea id="concept-objective" rows={3} autoResize value={newForm.objective} placeholder="z. B. Infrastruktur-Rollen sollen KIKokon nutzen können, ohne die Entwickler-Ansicht zu ändern" onChange={(e) => setNewForm({ ...newForm, objective: e.target.value })} />
          <label className="font-semibold text-xs">KI-Anbieter</label>
          <Dropdown value={newForm.ai_provider} options={PROVIDER_OPTIONS} onChange={(e) => setNewForm({ ...newForm, ai_provider: e.value })} />
          <label className="font-semibold text-xs" htmlFor="concept-model">Modell (optional)</label>
          <InputText id="concept-model" value={newForm.ai_model} placeholder={newForm.ai_provider === 'litellm' ? 'leer = Standardmodell aus den Einstellungen' : 'leer = Modell der CLI'} onChange={(e) => setNewForm({ ...newForm, ai_model: e.target.value })} />
          <small className="text-500">Das Modell wird bei der ersten Antwort festgehalten und gilt für das ganze Brainstorming. Antwortet ein anderes Modell, bricht die Runde ab.</small>
          <Button type="button" label="Konzept anlegen" icon="pi pi-check" loading={busy === 'save'} disabled={!newForm.title.trim()} onClick={handleCreate} />
        </div>
      </Dialog>

      <Dialog header="Mit mehr Kontext wiederholen" visible={showRetry && Boolean(concept)} style={{ width: 'min(40rem, 95vw)' }} onHide={() => setShowRetry(false)}>
        {concept && (
          <div className="flex flex-column gap-3 text-sm">
            <Message
              severity="info"
              text="Die letzte Frage geht mit deiner Dateiauswahl erneut an die KI. Das ersetzt die bisherige Antwort, sobald die neue da ist; die alte bleibt in der Prompt-Historie."
            />
            <ConceptFilesRead job={concept.job} />
            <div className="flex flex-column gap-2 p-fluid">
              <ConceptFilePicker concept={concept} working={working} onConcept={applyConcept} />
            </div>
            <div>
              <Button type="button" icon="pi pi-refresh" label="Frage wiederholen" loading={busy === 'send'} disabled={working} onClick={() => void handleRetry()} />
            </div>
          </div>
        )}
      </Dialog>

      <Dialog header="Modell wechseln" visible={showSwitch} style={{ width: 'min(32rem, 95vw)' }} onHide={() => setShowSwitch(false)}>
        <div className="flex flex-column gap-2 p-fluid text-sm">
          <Message severity="warn" text="Ein Wechsel wird im Verlauf vermerkt. Das neue Modell übernimmt mit Zusammenfassung und Konzeptdokument." />
          <label className="font-semibold text-xs">KI-Anbieter</label>
          <Dropdown value={switchForm.ai_provider} options={PROVIDER_OPTIONS} onChange={(e) => setSwitchForm({ ...switchForm, ai_provider: e.value })} />
          <label className="font-semibold text-xs" htmlFor="switch-model">Modell</label>
          <InputText id="switch-model" value={switchForm.ai_model} placeholder="z. B. bedrock/anthropic.claude-sonnet-4-5" onChange={(e) => setSwitchForm({ ...switchForm, ai_model: e.target.value })} />
          <label className="font-semibold text-xs" htmlFor="switch-reason">Grund *</label>
          <InputText id="switch-reason" value={switchForm.reason} placeholder="z. B. altes Modell wird im Gateway abgeschaltet" onChange={(e) => setSwitchForm({ ...switchForm, reason: e.target.value })} />
          <Button type="button" label="Wechseln" icon="pi pi-sync" disabled={switchForm.reason.trim().length < 3} onClick={handleSwitchModel} />
        </div>
      </Dialog>
    </div>
  );
};

export default ConceptWorkspace;
