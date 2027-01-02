import { PreviewSharesButton } from '../components/PreviewSharesButton';
import React, { useEffect, useState } from 'react';
import { looksLikeRestart, outcomeIcon, waitUntilBack } from '../utils/deployFeedback';
import { useLocation, useNavigate } from 'react-router-dom';
import { useActiveProject } from '../context/ProjectContext';
import { useNotify } from '../context/ToastContext';
import { Card } from 'primereact/card';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { Checkbox } from 'primereact/checkbox';
import { Message } from 'primereact/message';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputTextarea } from 'primereact/inputtextarea';
import { Dropdown } from 'primereact/dropdown';
import { MultiSelect } from 'primereact/multiselect';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { Paginator } from 'primereact/paginator';
import { ProgressBar } from 'primereact/progressbar';
import { api } from '../api/client';
import { Application, Project, ProjectAiUsage, ProjectStage, ProjectIn, ProjectStageIn, StageType, ProjectThread, Task, ThreadPhase } from '../types';
import { useUser } from '../context/UserContext';
import { canCreateApplication, canDeleteProject, canDeleteStage, canDeleteThread, canDeployOrPromote, canManageWorkerCommands, isPoOrAdminRole } from '../utils/permissions';
import { MaintenanceButton } from '../components/Maintenance';
import { ThreadDocsModal } from '../components/ThreadDocsModal';
import { currentThread } from '../utils/currentThread';
import { AcceptanceProtocolModal } from '../components/AcceptanceProtocolModal';
import { IntakeDialog } from '../components/IntakeDialog';
import { CollaborationHubModal } from '../components/CollaborationHubModal';
import { SpecificationUploadModal } from '../components/SpecificationUploadModal';
import { ReleasePlanModal } from '../components/ReleasePlanModal';
import { NewApplicationDialog } from '../components/NewApplicationDialog';
import { ShortKeyField } from '../components/ShortKeyField';
import { ThreadDialog } from '../components/ThreadDialog';
import { formatDateTime } from '../utils/dateTime';
import { StageDeployKindDialog } from '../components/StageDeployKindDialog';
import { StageDummyModeFields } from '../components/StageDummyModeFields';
import { TargetPipelineStatus } from '../components/TargetPipelineStatus';
import { MainBuildStatusPanel } from '../components/MainBuildStatusPanel';
import { BuildProfileHint } from '../components/BuildProfileHint';
import { ProjectTestScopesEditor, normalizeScopesForPayload } from '../components/ProjectTestScopesEditor';
import SbomComponentsDialog from '../components/SbomComponentsDialog';
import {
  formatDummyTaskNumbers,
  isProductionStage,
  resolveStageDummyPayload,
  stageDummyModeBadge,
} from '../utils/stageDummyMode';
import { AiStudioPage } from './AiStudioPage';
import RepoPathField, { repoPathError } from '../components/RepoPathField';
import { appLocalStorage } from '../utils/appStorage';

function HandbookAction({ projectId }: { projectId: string }) {
  const notify = useNotify();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ message: string; url?: string } | null>(null);

  const publish = async () => {
    setBusy(true);
    setResult(null);
    try {
      setResult(await api.publishHandbook(projectId));
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Handbuch konnte nicht übernommen werden.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Button
        label="Handbuch ins Repository übernehmen"
        icon="pi pi-book"
        size="small"
        outlined
        tooltip="Alle freigegebenen Handbuchtexte als Pull-Request für dieses Repository vorschlagen"
        loading={busy}
        onClick={() => void publish()}
      />
      {result ? (
        <span role="status" className="text-sm">
          {result.url ? (
            <a href={result.url} target="_blank" rel="noreferrer">Pull-Request „{result.message}“ öffnen</a>
          ) : result.message}
        </span>
      ) : null}
    </>
  );
}

const STAGE_TYPE_OPTIONS: { label: string; value: StageType }[] = [
  { label: 'Development', value: 'dev' },
  { label: 'Staging', value: 'staging' },
  { label: 'Production', value: 'production' },
  { label: 'Benutzerdefiniert', value: 'custom' },
];





const THREAD_PHASE_CONFIG: Record<ThreadPhase, { label: string; severity: 'secondary' | 'info' | 'warning' | 'danger' | 'success'; icon: string }> = {
  SPECIFICATION: { label: '1. PO Spezifikation', severity: 'warning', icon: 'pi-file-edit' },
  IN_DEVELOPMENT: { label: '2. KI Coden', severity: 'info', icon: 'pi-code' },
  ARCH_APPROVAL: { label: '3. Architekt-Gate', severity: 'danger', icon: 'pi-shield' },
  PEER_REVIEW: { label: '4. Code-Review', severity: 'secondary', icon: 'pi-eye' },
  DOCS_READY: { label: '5. Doku & Runbook', severity: 'info', icon: 'pi-book' },
  COMPLETED: { label: '6. Fertig / Deploy', severity: 'success', icon: 'pi-check-circle' },
};

const PROJECT_STATUS_OPTIONS = [
  { label: '💡 Idee / Intake', value: 'IDEA' },
  { label: '📋 In Planung / Freigabe', value: 'PLANNING' },
  { label: '🚀 In Umsetzung', value: 'ACTIVE' },
  { label: '🟢 In Betrieb / Live', value: 'OPERATION' },
  { label: '📦 Archiviert', value: 'ARCHIVED' },
];

const stageSeverity = (type: StageType) => {
  if (type === 'production') return 'danger';
  if (type === 'staging') return 'warning';
  if (type === 'dev') return 'success';
  return 'info';
};

const stageTypeLabel = (type: StageType) => {
  const found = STAGE_TYPE_OPTIONS.find((o) => o.value === type);
  return found?.label ?? type;
};

// ─── Stage Dialog ────────────────────────────────────────────────────────────

interface StageDialogProps {
  visible: boolean;
  projectId: string;
  stage?: ProjectStage | null;
  onClose: () => void;
  onSaved: () => void;
}

const StageDialog: React.FC<StageDialogProps> = ({ visible, projectId, stage, onClose, onSaved }) => {
  const notify = useNotify();
  const isEdit = !!stage;
  const [form, setForm] = useState<ProjectStageIn>({
    name: '',
    stage_type: 'dev',
    dummy_mode: 'off',
    dummy_task_numbers: [],
    target_url: '',
    docker_image: '',
    portainer_webhook_url: '',
    is_active: true,
    order: 0,
  });
  const [taskNumbersInput, setTaskNumbersInput] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (stage) {
      const isProd = isProductionStage(stage);
      setForm({
        name: stage.name,
        stage_type: stage.stage_type,
        role: stage.role,
        dummy_mode: isProd ? 'off' : stage.dummy_mode ?? 'off',
        dummy_task_numbers: isProd ? [] : stage.dummy_task_numbers ?? [],
        target_url: stage.target_url,
        docker_image: stage.docker_image,
        portainer_webhook_url: stage.portainer_webhook_url,
        is_active: stage.is_active,
        order: stage.order,
      });
      setTaskNumbersInput(isProd ? '' : formatDummyTaskNumbers(stage.dummy_task_numbers));
    } else {
      setForm({
        name: '',
        stage_type: 'dev',
        dummy_mode: 'off',
        dummy_task_numbers: [],
        target_url: '',
        docker_image: '',
        portainer_webhook_url: '',
        is_active: true,
        order: 0,
      });
      setTaskNumbersInput('');
    }
  }, [stage, visible]);

  const handleSave = async () => {
    if (!form.name.trim()) return;
    const dummyPayload = resolveStageDummyPayload({
      stageType: form.stage_type,
      role: form.role,
      dummyMode: form.dummy_mode,
      taskNumbersInput,
    });
    if (!dummyPayload.ok) {
      notify.warn(dummyPayload.message);
      return;
    }
    const payload: ProjectStageIn = {
      ...form,
      dummy_mode: dummyPayload.dummy_mode,
      dummy_task_numbers: dummyPayload.dummy_task_numbers,
    };
    setSaving(true);
    try {
      if (isEdit && stage) {
        await api.updateStage(projectId, stage.id, payload);
      } else {
        await api.addStage(projectId, payload);
      }
      onSaved();
      onClose();
    } catch (err: any) {
      notify.error(err.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      header={isEdit ? 'Stage bearbeiten' : 'Neue Stage hinzufügen'}
      visible={visible}
      onHide={onClose}
      style={{ width: '480px', maxWidth: '95vw' }}
      footer={
        <div className="flex justify-content-end gap-2">
          <Button label="Abbrechen" icon="pi pi-times" className="p-button-text" onClick={onClose} />
          <Button label={isEdit ? 'Speichern' : 'Hinzufügen'} icon="pi pi-check" loading={saving} onClick={handleSave} />
        </div>
      }
    >
      <div className="flex flex-column gap-3">
        <div>
          <label className="block text-sm font-semibold mb-1">Stage-Name *</label>
          <InputText className="w-full" placeholder="z. B. local-pc, raspberry-pi, cloud" value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })} />
        </div>
        <div>
          <label className="block text-sm font-semibold mb-1">Typ</label>
          <Dropdown className="w-full" options={STAGE_TYPE_OPTIONS} value={form.stage_type}
            onChange={(e) => {
              const nextType = e.value as StageType;
              const nextProd = isProductionStage({ stage_type: nextType, role: form.role });
              setForm({
                ...form,
                stage_type: nextType,
                ...(nextProd ? { dummy_mode: 'off', dummy_task_numbers: [] } : {}),
              });
              if (nextProd) setTaskNumbersInput('');
            }} />
        </div>
        <StageDummyModeFields
          stageType={form.stage_type}
          role={form.role}
          dummyMode={form.dummy_mode ?? 'off'}
          taskNumbersInput={taskNumbersInput}
          onDummyModeChange={(next) => setForm({ ...form, dummy_mode: next })}
          onTaskNumbersInputChange={setTaskNumbersInput}
        />
        <div>
          <label className="block text-sm font-semibold mb-1">Ziel-URL</label>
          <InputText className="w-full" placeholder="https://app.example.org" value={form.target_url}
            onChange={(e) => setForm({ ...form, target_url: e.target.value })} />
        </div>
        <div>
          <label className="block text-sm font-semibold mb-1">Docker Image</label>
          <InputText className="w-full" placeholder="registry.example.org/org/app:latest" value={form.docker_image}
            onChange={(e) => setForm({ ...form, docker_image: e.target.value })} />
        </div>
        <div>
          <label className="block text-sm font-semibold mb-1">Deploy-Trigger URL (Watchtower)</label>
          <InputText className="w-full" placeholder="https://deploy.example.org/v1/update" value={form.portainer_webhook_url}
            onChange={(e) => setForm({ ...form, portainer_webhook_url: e.target.value })} />
          <small className="text-500">Leer lassen → kein automatischer Deploy-Trigger</small>
        </div>
        <div>
          <label className="block text-sm font-semibold mb-1">Reihenfolge</label>
          <InputText className="w-full" type="number" value={String(form.order)}
            onChange={(e) => setForm({ ...form, order: parseInt(e.target.value) || 0 })} />
        </div>
        <div className="flex align-items-center gap-2">
          <Checkbox inputId="project-stage-active" checked={form.is_active ?? true}
            onChange={(e) => setForm({ ...form, is_active: Boolean(e.checked) })} />
          <label htmlFor="project-stage-active">Stage aktiv</label>
        </div>
      </div>
    </Dialog>
  );
};

// ─── Project Dialog ───────────────────────────────────────────────────────────

interface ProjectDialogProps {
  visible: boolean;
  project?: Project | null;
  onClose: () => void;
  onSaved: () => void;
}

const ProjectDialog: React.FC<ProjectDialogProps> = ({ visible, project, onClose, onSaved }) => {
  const notify = useNotify();
  const isEdit = !!project;
  const [form, setForm] = useState<ProjectIn>({
    name: '',
    short_key: '',
    description: '',
    git_url: '',
    repo_path: '',
    status: 'ACTIVE',
    target_objective: '',
    architectural_rules: '',
    verify_commands: '',
    test_scopes: {},
  });
  const [pathError, setPathError] = useState('');
  const [availableApps, setAvailableApps] = useState<Application[]>([]);
  const [selectedAppIds, setSelectedAppIds] = useState<string[]>([]);
  const [primaryAppId, setPrimaryAppId] = useState<string | null>(null);
  const [hadInitialLinks, setHadInitialLinks] = useState(false);
  // Angelegt, aber Verknüpfen gescheitert: erneutes Speichern aktualisiert dieses Projekt statt ein zweites anzulegen
  const [createdProjectId, setCreatedProjectId] = useState<string | null>(null);
  const [newAppVisible, setNewAppVisible] = useState(false);
  const [saving, setSaving] = useState(false);
  const { currentUser } = useUser();
  const allowWorkerCommands = canManageWorkerCommands(currentUser.role);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setCreatedProjectId(null);
    setNewAppVisible(false);
    setPathError('');

    api
      .getApplications()
      .then((apps) => {
        if (!cancelled) setAvailableApps(apps);
      })
      .catch(() => {
        if (!cancelled) setAvailableApps([]);
      });

    if (project) {
      setForm({
        name: project.name,
        short_key: project.short_key || '',
        description: project.description,
        git_url: project.git_url,
        repo_path: project.repo_path || '',
        status: project.status,
        target_objective: project.target_objective || '',
        architectural_rules: project.architectural_rules || '',
        verify_commands: project.verify_commands || '',
        test_scopes: project.test_scopes || {},
      });
      const initialLinks = project.applications || [];
      const initialIds = initialLinks.map((a) => a.id);
      const initialPrimary =
        initialLinks.find((a) => a.is_primary)?.id ?? (initialIds.length === 1 ? initialIds[0] : null);
      setSelectedAppIds(initialIds);
      setPrimaryAppId(initialPrimary);
      setHadInitialLinks(initialIds.length > 0);

      api
        .getProjectApplicationLinks(project.id)
        .then((links) => {
          if (cancelled) return;
          const ids = links.map((l) => l.id);
          const prim = links.find((l) => l.is_primary)?.id ?? (ids.length === 1 ? ids[0] : null);
          setSelectedAppIds(ids);
          setPrimaryAppId(prim);
          setHadInitialLinks(ids.length > 0);
        })
        .catch(() => null);
    } else {
      setForm({ name: '', short_key: '', description: '', git_url: '', repo_path: '', status: 'ACTIVE', target_objective: '', architectural_rules: '', verify_commands: '', test_scopes: {} });
      setSelectedAppIds([]);
      setPrimaryAppId(null);
      setHadInitialLinks(false);
    }

    return () => {
      cancelled = true;
    };
  }, [project, visible]);

  const handleSelectedAppsChange = (nextIds: string[]) => {
    setSelectedAppIds(nextIds);
    if (nextIds.length === 0) {
      setPrimaryAppId(null);
    } else if (nextIds.length === 1) {
      setPrimaryAppId(nextIds[0]);
    } else if (primaryAppId && !nextIds.includes(primaryAppId)) {
      setPrimaryAppId(nextIds[0]);
    }
  };

  const handleAppCreated = (app: Application) => {
    setAvailableApps((prev) => [...prev.filter((a) => a.id !== app.id), app]);
    handleSelectedAppsChange([...selectedAppIds, app.id]);
  };

  const handleSave = async () => {
    if (!form.name.trim()) return;
    setSaving(true);
    try {
      const payload: ProjectIn = allowWorkerCommands
        ? { ...form, test_scopes: normalizeScopesForPayload(form.test_scopes) }
        : (({ verify_commands: _omitCmd, test_scopes: _omitScopes, ...rest }) => rest)(form);
      const existingId = project?.id ?? createdProjectId;
      const savedProject = existingId
        ? await api.updateProject(existingId, payload)
        : await api.createProject(payload);

      const effectivePrimary =
        selectedAppIds.length === 0
          ? null
          : selectedAppIds.length === 1
          ? selectedAppIds[0]
          : primaryAppId && selectedAppIds.includes(primaryAppId)
          ? primaryAppId
          : null;

      if (selectedAppIds.length > 0 || hadInitialLinks || createdProjectId) {
        try {
          await api.setProjectApplicationLinks(savedProject.id, {
            application_ids: selectedAppIds,
            primary_id: effectivePrimary,
          });
        } catch (err: any) {
          if (!isEdit) setCreatedProjectId(savedProject.id);
          notify.error(
            `Das Projekt ist gespeichert, aber die Anwendungen konnten nicht verknüpft werden: ${err.message} – ` +
              'Bitte erneut speichern; es wird kein zweites Projekt angelegt.'
          );
          onSaved();
          return;
        }
      }

      onSaved();
      onClose();
    } catch (err: any) {
      const invalid = repoPathError(err);
      setPathError(invalid);
      if (!invalid) notify.error(err.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
    <Dialog
      header={isEdit ? 'Projekt bearbeiten' : 'Neues Projekt anlegen'}
      visible={visible}
      onHide={onClose}
      style={{ width: '92vw', maxWidth: '1600px' }}
      maximizable
      footer={
        <div className="flex justify-content-end gap-2">
          <Button label="Abbrechen" icon="pi pi-times" className="p-button-text" onClick={onClose} />
          <Button label={isEdit || createdProjectId ? 'Speichern' : 'Anlegen'} icon="pi pi-check" loading={saving} onClick={handleSave} />
        </div>
      }
    >
      <div className="grid mt-1">
        {/* Linke Hauptspalte: viel Platz zum Schreiben (Jira-Stil) */}
        <div className="col-12 lg:col-8 p-fluid flex flex-column gap-3">
          <div>
            <label className="block text-xs font-bold text-600 uppercase mb-1">Projektname *</label>
            <InputText
              className="w-full text-base font-semibold"
              placeholder="z. B. Transkription POC"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              autoFocus
            />
          </div>
          <ShortKeyField id="project_short_key" value={form.short_key ?? ''} onChange={(short_key) => setForm({ ...form, short_key })} />
          <div>
            <label className="block text-xs font-bold text-600 uppercase mb-1">Beschreibung</label>
            <InputTextarea
              className="w-full text-sm"
              rows={5}
              autoResize
              placeholder="Fachlicher Zweck, Zielgruppe, Systemgrenzen..."
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-purple-700 uppercase mb-1">
              <i className="pi pi-compass mr-1" />
              Projekt-Ziel für KI (Objectives &amp; Constraints)
            </label>
            <InputTextarea
              className="w-full text-sm font-sans"
              rows={4}
              autoResize
              placeholder="z. B. Security-first: Keine Secrets im Klartext, OIDC O-Profil nutzen..."
              value={form.target_objective}
              onChange={(e) => setForm({ ...form, target_objective: e.target.value })}
            />
            <small className="text-500 block mt-1">Wird automatisch in KI-Prompts für dieses Projekt injiziert.</small>
          </div>
          <div>
            <label className="block text-xs font-bold text-purple-700 uppercase mb-1">
              <i className="pi pi-shield mr-1" />
              Architektur- &amp; Leitplanken-Regeln
            </label>
            <InputTextarea
              className="w-full text-sm font-mono"
              rows={5}
              autoResize
              placeholder="z. B. Strict TypeScript, Tests vor jedem Commit, Richtlinie 3.15 v4.0..."
              value={form.architectural_rules}
              onChange={(e) => setForm({ ...form, architectural_rules: e.target.value })}
            />
            <small className="text-500 block mt-1">Verbindliche Prüfregeln für KI-Umsetzung und 4-Augen-Audit.</small>
          </div>
          <div>
            <label htmlFor="project_verify_commands" className="block text-xs font-bold text-purple-700 uppercase mb-1">
              <i className="pi pi-check-square mr-1" />
              Prüfbefehle
            </label>
            <InputTextarea
              id="project_verify_commands"
              className="w-full text-sm font-mono"
              rows={3}
              autoResize
              placeholder="z. B. npm test (ein Befehl pro Zeile)"
              value={form.verify_commands ?? ''}
              disabled={!allowWorkerCommands}
              onChange={(e) => setForm({ ...form, verify_commands: e.target.value })}
            />
            {!allowWorkerCommands && (
              <small className="text-500 block mt-1">Nur Administratoren (ADMIN) dürfen Prüfbefehle ändern.</small>
            )}
            <small className="text-500 block mt-1">Bei Konflikten nutzt die KI diese Befehle nach dem Abgleich. Für abgeglichene Tasks ist grüne PR-CI erforderlich. Leer = keine automatischen Prüfungen hinterlegt.</small>
            {isEdit && project?.repo_path && <BuildProfileHint projectId={project.id} />}
          </div>
          <ProjectTestScopesEditor
            value={form.test_scopes ?? {}}
            disabled={!allowWorkerCommands}
            onChange={(test_scopes) => setForm({ ...form, test_scopes })}
          />
        </div>

        {/* Rechte Jira-Sidebar: Status & Repository */}
        <div className="col-12 lg:col-4">
          <div className="bg-gray-50 border-1 surface-border border-round p-3 p-fluid flex flex-column gap-3 text-xs">
            <div className="font-bold text-500 uppercase">Projekt-Details</div>
            <div>
              <label className="block font-semibold mb-1">Status</label>
              <Dropdown
                className="w-full p-inputtext-sm"
                options={PROJECT_STATUS_OPTIONS}
                value={form.status}
                onChange={(e) => setForm({ ...form, status: e.value })}
              />
            </div>
            <div>
              <label className="block font-semibold mb-1">Git Repository URL</label>
              <InputText
                className="w-full p-inputtext-sm font-mono"
                placeholder="https://git.example.org/org/projekt.git"
                value={form.git_url}
                onChange={(e) => setForm({ ...form, git_url: e.target.value })}
              />
            </div>
            <div>
              <label htmlFor="project-repo-path" className="block font-semibold mb-1">Lokaler Repo-Pfad (Worker)</label>
              <RepoPathField
                id="project-repo-path"
                placeholder="z. B. /srv/repos/beispiel-projekt"
                value={form.repo_path || ''}
                error={pathError}
                onChange={(repo_path) => {
                  setPathError('');
                  setForm({ ...form, repo_path });
                }}
              >
                Hat die Hauptanwendung einen eigenen Pfad, gilt für Tasks dieser.
              </RepoPathField>
            </div>

            <div className="border-top-1 surface-border pt-3 flex flex-column gap-2">
              <div className="font-bold text-500 uppercase">Anwendungskatalog</div>
              <div>
                <div className="flex align-items-center justify-content-between gap-2 mb-1">
                  <label htmlFor="project-affected-apps" className="font-semibold">
                    Betroffene Anwendungen
                  </label>
                  {canCreateApplication(currentUser.role) && (
                    <Button
                      type="button"
                      size="small"
                      text
                      icon="pi pi-plus"
                      label="Neue Anwendung"
                      className="w-auto p-1 text-xs"
                      onClick={() => setNewAppVisible(true)}
                    />
                  )}
                </div>
                <MultiSelect
                  inputId="project-affected-apps"
                  className="w-full p-inputtext-sm"
                  value={selectedAppIds}
                  options={availableApps.map((a) => ({ label: a.name, value: a.id }))}
                  optionLabel="label"
                  optionValue="value"
                  onChange={(e) => handleSelectedAppsChange((e.value as string[]) ?? [])}
                  placeholder="Anwendungen auswählen (optional)"
                  filter
                  display="chip"
                />
              </div>
              <div>
                <label htmlFor="project-primary-app" className="block font-semibold mb-1">
                  Hauptanwendung
                </label>
                <Dropdown
                  inputId="project-primary-app"
                  className="w-full p-inputtext-sm"
                  value={primaryAppId}
                  options={availableApps
                    .filter((a) => selectedAppIds.includes(a.id))
                    .map((a) => ({ label: a.name, value: a.id }))}
                  optionLabel="label"
                  optionValue="value"
                  onChange={(e) => setPrimaryAppId(e.value ?? null)}
                  placeholder={
                    selectedAppIds.length === 0
                      ? 'Zuerst Anwendung auswählen'
                      : 'Hauptanwendung wählen'
                  }
                  showClear={selectedAppIds.length > 1}
                  disabled={selectedAppIds.length === 0}
                />
              </div>
            </div>
          </div>
        </div>
      </div>
    </Dialog>
    <NewApplicationDialog
      visible={visible && newAppVisible}
      onHide={() => setNewAppVisible(false)}
      onCreated={handleAppCreated}
    />
    </>
  );
};

// ─── Stage Card ───────────────────────────────────────────────────────────────

interface StageCardProps {
  stage: ProjectStage;
  projectId: string;
  isSelfProject: boolean;
  onEdit: (s: ProjectStage) => void;
  onDelete: (s: ProjectStage) => void;
  onDeploy: (s: ProjectStage) => void;
  onDeployKind: (s: ProjectStage) => void;
  deploying: string | null;
}

const StageCard: React.FC<StageCardProps> = ({ stage, projectId, isSelfProject, onEdit, onDelete, onDeploy, onDeployKind, deploying }) => {
  const { currentUser } = useUser();
  const isDeploying = deploying === stage.id;
  const isSelfManagedStage =
    isSelfProject && (stage.stage_type === 'staging' || stage.stage_type === 'production');
  const allowDeploy = canDeployOrPromote(currentUser.role);
  const allowDeleteStage = canDeleteStage(currentUser.role);
  const canDeploy = allowDeploy && (Boolean(stage.portainer_webhook_url) || isSelfManagedStage || stage.deploy_kind === 'apex' || stage.deploy_kind === 'container');
  const dummyBadge = stageDummyModeBadge(stage);

  return (
    <div className="p-2.5 sm:p-3 border-round border-1 surface-border surface-50 flex flex-column gap-2">
      <div className="flex flex-wrap justify-content-between align-items-center gap-2">
        <div className="flex flex-wrap align-items-center gap-2">
          <i className={`pi ${stage.stage_type === 'production' ? 'pi-server' : stage.stage_type === 'staging' ? 'pi-cloud' : 'pi-desktop'} text-sm`} />
          <span className="font-semibold text-sm text-900">{stage.name}</span>
          <Tag value={stageTypeLabel(stage.stage_type)} severity={stageSeverity(stage.stage_type)} className="text-xs" />
          {!stage.is_active && <Tag value="Inaktiv" severity="secondary" className="text-xs" />}
          {stage.is_current && <Tag value="Aktuelle Stage" severity="success" className="text-xs" />}
          {stage.deploy_kind === 'apex' && <Tag value="APEX" severity="info" className="text-xs" />}
          {stage.deploy_kind === 'container' && <Tag value="Container" severity="info" className="text-xs" />}
          {dummyBadge && <Tag value={dummyBadge.label} severity={dummyBadge.severity} className="text-xs" />}
        </div>
        <div className="flex gap-1">
          {stage.dummy_mode === 'all' && !isProductionStage(stage) && (
            <PreviewSharesButton kind="stage" targetId={stage.id}
              canCreate={Boolean(stage.is_active && stage.target_url)} />
          )}
          {!isSelfProject && (
            <Button
              icon="pi pi-database"
              size="small"
              className="p-button-text p-button-sm"
              tooltip="Deploy-Art & APEX-Zugang"
              tooltipOptions={{ position: 'top' }}
              aria-label={`Deploy-Art der Stage ${stage.name}`}
              onClick={() => onDeployKind(stage)}
            />
          )}
          {canDeploy && (
            <Button
              icon={stage.stage_type === 'production' ? 'pi pi-upload' : 'pi pi-refresh'}
              size="small"
              className="p-button-text p-button-sm"
              aria-label={stage.stage_type === 'production' ? 'Prod geht über ein Release (Releaseplan)' : 'Deploy zu dieser Stage'}
              tooltip={stage.stage_type === 'production' ? 'Prod geht über ein Release (Releaseplan)' : 'Deploy zu dieser Stage'}
              tooltipOptions={{ position: 'top' }}
              loading={isDeploying}
              onClick={() => onDeploy(stage)}
            />
          )}
          {!isSelfProject && (
            <>
              <Button icon="pi pi-pencil" size="small" className="p-button-text p-button-sm" aria-label={`Stage ${stage.name} bearbeiten`} onClick={() => onEdit(stage)} />
              {allowDeleteStage && (
                <Button icon="pi pi-trash" size="small" className="p-button-text p-button-danger p-button-sm" aria-label={`Stage ${stage.name} löschen`} onClick={() => onDelete(stage)} />
              )}
            </>
          )}
          {isSelfProject && (
            <Button icon="pi pi-pencil" size="small" className="p-button-text p-button-sm" aria-label={`Stage ${stage.name} bearbeiten`} onClick={() => onEdit(stage)} />
          )}
        </div>
      </div>
      {stage.target_url && (
        <div className="text-xs text-600 flex align-items-center min-w-0">
          <i className="pi pi-link mr-1 flex-shrink-0" />
          <a
            href={stage.target_url}
            target="_blank"
            rel="noreferrer"
            className="tw-touch-target inline-flex align-items-center max-w-full min-w-0 text-primary no-underline hover:underline"
          >
            <span className="truncate">{stage.target_url}</span>
          </a>
        </div>
      )}
      {stage.docker_image && (
        <div className="text-xs font-mono text-500 truncate">
          <i className="pi pi-box mr-1" />{stage.docker_image}
        </div>
      )}
      {!canDeploy && (
        <div className="text-xs text-500 italic">Kein Deploy-Trigger konfiguriert</div>
      )}
      {(stage.stage_type === 'staging' || stage.role === 'TEST') && (
        <MainBuildStatusPanel projectId={projectId} compact />
      )}
    </div>
  );
};

// ─── Main Page ────────────────────────────────────────────────────────────────

export const ProjectsPage: React.FC = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const { currentUser } = useUser();
  const { activeProjectId } = useActiveProject();
  const notify = useNotify();
  const [projects, setProjects] = useState<Project[]>([]);
  const [totalProjects, setTotalProjects] = useState<number>(0);
  const [pageFirst, setPageFirst] = useState<number>(0);
  const [pageRows, setPageRows] = useState<number>(24);
  const [loading, setLoading] = useState(true);
  const [savedProjectFilters] = useState(() => {
    try {
      const raw = appLocalStorage.getItem('tw_projects_filters');
      return raw ? JSON.parse(raw) : {};
    } catch {
      return {};
    }
  });
  const [projectSearch, setProjectSearch] = useState<string>(savedProjectFilters.projectSearch || '');
  const [projectStatusFilter, setProjectStatusFilter] = useState<string | null>(savedProjectFilters.projectStatusFilter || null);
  const [selectedProjectFilterId, setSelectedProjectFilterId] = useState<string | null>(savedProjectFilters.selectedProjectFilterId || null);

  useEffect(() => {
    if (!new URLSearchParams(location.search).get('project')) {
      setSelectedProjectFilterId(activeProjectId);
    }
  }, [activeProjectId, location.search]);

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const projectParam = params.get('project');
    const threadParam = params.get('thread');
    if (projectParam) {
      setSelectedProjectFilterId(projectParam);
    }
    if (threadParam && projects.length > 0) {
      for (const proj of projects) {
        const found = proj.threads?.find((th) => th.id === threadParam);
        if (found) {
          setThreadProjectId(proj.id);
          setEditThread(found);
          setThreadDialogVisible(true);
          params.delete('thread');
          const nextSearch = params.toString();
          navigate(`/projects${nextSearch ? `?${nextSearch}` : ''}`, { replace: true });
          break;
        }
      }
    }
  }, [location.search, projects, navigate]);

  // TW-470: SBOM-Komponentenliste
  const [sbomProject, setSbomProject] = useState<Project | null>(null);
  const [sbomIssuesOnly, setSbomIssuesOnly] = useState(false);
  const openSbom = (project: Project, issuesOnly: boolean) => {
    setSbomIssuesOnly(issuesOnly);
    setSbomProject(project);
  };

  // Project dialog
  const [projectDialogVisible, setProjectDialogVisible] = useState(false);
  const [editProject, setEditProject] = useState<Project | null>(null);

  // Stage dialog
  const [stageDialogVisible, setStageDialogVisible] = useState(false);
  const [stageProjectId, setStageProjectId] = useState<string>('');
  const [deployKindStage, setDeployKindStage] = useState<{ projectId: string; stage: ProjectStage } | null>(null);
  const [editStage, setEditStage] = useState<ProjectStage | null>(null);

  // Thread dialog
  const [threadDialogVisible, setThreadDialogVisible] = useState(false);
  const [threadProjectId, setThreadProjectId] = useState<string>('');
  const [editThread, setEditThread] = useState<ProjectThread | null>(null);

  // Living Docs Modal
  const [docsModalVisible, setDocsModalVisible] = useState(false);
  const [docsProjectId, setDocsProjectId] = useState<string>('');
  const [docsThread, setDocsThread] = useState<ProjectThread | null>(null);

  // Acceptance Protocol Modal
  const [protocolModalVisible, setProtocolModalVisible] = useState(false);
  const [protocolThread, setProtocolThread] = useState<ProjectThread | null>(null);

  // F-01: KI-Vorhaben-Intake Dialog
  const [intakeDialogVisible, setIntakeDialogVisible] = useState(false);

  // Releaseplan Modal
  const [releaseModalProject, setReleaseModalProject] = useState<Project | null>(null);
  const [linkedReleaseId, setLinkedReleaseId] = useState<string>();
  const [releasePlanDraft, setReleasePlanDraft] = useState<{
    task: Task;
    project: Project | null;
    application?: Application;
  } | null>(null);

  // TW-123 can consume the same task and effective scope from the release-plan URL.
  const planningParams = new URLSearchParams(location.search);
  const planningTaskId = planningParams.get('releasePlanTask');
  const planningProjectId = planningParams.get('project');
  const planningApplicationId = planningParams.get('releasePlanApplication');

  useEffect(() => {
    setReleasePlanDraft(null);
    if (!planningTaskId) return;
    let cancelled = false;
    async function loadPlanningDraft(taskId: string) {
      try {
        const [task, project] = await Promise.all([
          api.getTask(taskId),
          planningProjectId ? api.getProject(planningProjectId) : null,
        ]);
        const primaryAppId = project?.applications?.find((app) => app.is_primary)?.id;
        const application = planningApplicationId && planningApplicationId !== primaryAppId
          ? await api.getApplication(planningApplicationId)
          : undefined;
        if (!project && !application) throw new Error('Projekt oder Ziel-Anwendung fehlt.');
        if (!cancelled) setReleasePlanDraft({ task, project, application });
      } catch (error) {
        if (!cancelled) notify.error(`Releaseplan konnte nicht geöffnet werden. ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    void loadPlanningDraft(planningTaskId);
    return () => { cancelled = true; };
  }, [planningTaskId, planningProjectId, planningApplicationId, notify]);

  // Kurzlink auf ein Release: Releaseplan des Projekts mit diesem Release öffnen
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const releaseId = params.get('release');
    const project = projects.find((p) => p.id === params.get('project'));
    if (!releaseId || !project) return;
    setLinkedReleaseId(releaseId);
    setReleaseModalProject(project);
    params.delete('release');
    navigate({ search: params.toString() }, { replace: true });
  }, [location.search, projects, navigate]);

  const closeReleasePlan = () => {
    setReleaseModalProject(null);
    setLinkedReleaseId(undefined);
    if (planningTaskId) {
      planningParams.delete('releasePlanTask');
      planningParams.delete('releasePlanApplication');
      navigate({ search: planningParams.toString() }, { replace: true });
    }
  };
  const [syncingForgejoId, setSyncingForgejoId] = useState<string | null>(null);

  const handleForgejoProjectSync = async (project: Project) => {
    setSyncingForgejoId(project.id);
    try {
      const res = await api.syncProjectWithForgejo(project.id);
      const warnText = res.warnings.length > 0 ? ` Hinweise: ${res.warnings.join('; ')}` : '';
      notify.info(`${res.message}${warnText}`, 'Forgejo-Abgleich');
      load();
    } catch (err: any) {
      notify.error(`Forgejo-Abgleich fehlgeschlagen: ${err.message}`);
    } finally {
      setSyncingForgejoId(null);
    }
  };

  // KI-Nutzungs-Dialog
  const [aiUsageProject, setAiUsageProject] = useState<Project | null>(null);
  const [aiUsageData, setAiUsageData] = useState<ProjectAiUsage | null>(null);
  const [aiUsageLoading, setAiUsageLoading] = useState(false);
  const [aiDrilldown, setAiDrilldown] = useState<{
    tab: 'runs' | 'history';
    projectId: string;
    projectName: string;
  } | null>(null);

  const handleOpenAiUsage = async (project: Project) => {
    setAiUsageProject(project);
    setAiUsageData(null);
    setAiUsageLoading(true);
    try {
      const data = await api.getProjectAiUsage(project.id);
      setAiUsageData(data);
    } catch (err: any) {
      notify.error(`KI-Nutzung konnte nicht geladen werden: ${err.message}`);
    } finally {
      setAiUsageLoading(false);
    }
  };

  // Epic 3: Collaboration Hub & Thread Widgets
  const [collaborationHubVisible, setCollaborationHubVisible] = useState(false);

  // F-20: Lastenheft-Upload Modal
  const [specUploadVisible, setSpecUploadVisible] = useState(false);
  const [specUploadProject, setSpecUploadProject] = useState<{ id: string; name: string } | null>(null);

  // Deploy state
  const [deploying, setDeploying] = useState<string | null>(null);
  const [deployMsg, setDeployMsg] = useState<string | null>(null);

  useEffect(() => {
    try {
      appLocalStorage.setItem(
        'tw_projects_filters',
        JSON.stringify({
          projectSearch,
          projectStatusFilter,
          selectedProjectFilterId,
        })
      );
    } catch {
      // ignore storage errors
    }
  }, [projectSearch, projectStatusFilter, selectedProjectFilterId]);

  const load = () => {
    setLoading(true);
    if (selectedProjectFilterId) {
      api
        .getProject(selectedProjectFilterId)
        .then((proj) => {
          setProjects([proj]);
          setTotalProjects(1);
        })
        .catch(() => {
          setProjects([]);
          setTotalProjects(0);
        })
        .finally(() => setLoading(false));
      return;
    }
    api
      .getProjectsPaged({
        search: projectSearch.trim() || undefined,
        status: projectStatusFilter || undefined,
        limit: pageRows,
        offset: pageFirst,
      })
      .then((res) => {
        setProjects(res.items);
        setTotalProjects(res.total);
      })
      .catch(() => {
        setProjects([]);
        setTotalProjects(0);
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, [projectSearch, projectStatusFilter, selectedProjectFilterId, pageFirst, pageRows]);

  const handleReapproveBudget = async (projectId: string) => {
    try {
      const res = await api.reapproveBudget(projectId, 25);
      notify.success(res.message);
      load();
    } catch (err: any) {
      notify.error(`Fehler bei Re-Budgetierung: ${err.message}`);
    }
  };

  const handleApproveArchitecture = async (projectId: string, threadId: string) => {
    try {
      await api.approveArchitecture(projectId, threadId, currentUser.display_name);
      load();
    } catch (err: any) {
      notify.error(`Fehler bei Architektur-Freigabe: ${err.message}`);
    }
  };

  const handleApproveCode = async (projectId: string, threadId: string) => {
    try {
      await api.approveCode(projectId, threadId, currentUser.display_name);
      load();
    } catch (err: any) {
      notify.error(`Fehler bei Code-Freigabe: ${err.message}`);
    }
  };

  const handleToggleProjectPause = async (projectId: string) => {
    try {
      await api.toggleProjectPause(projectId);
      load();
    } catch (err: any) {
      notify.error(`Fehler beim Ändern des Projekt-Pausenstatus: ${err.message}`);
    }
  };

  const handleToggleThreadPause = async (projectId: string, threadId: string) => {
    try {
      await api.toggleThreadPause(projectId, threadId);
      load();
    } catch (err: any) {
      notify.error(`Fehler beim Ändern des Thread-Pausenstatus: ${err.message}`);
    }
  };

  const handleDeleteProject = (project: Project) => {
    confirmDialog({
      header: 'Projekt löschen',
      message: `Projekt "${project.name}" und alle Stages wirklich löschen?`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        try {
          const res = await api.deleteProject(project.id);
          if (res.error) notify.error(res.error);
          else load();
        } catch (err) {
          notify.error(err instanceof Error ? err.message : 'Projekt konnte nicht gelöscht werden.');
        }
      },
    });
  };

  const handleDeleteStage = (projectId: string, stage: ProjectStage) => {
    confirmDialog({
      header: 'Stage löschen',
      message: `Stage "${stage.name}" wirklich entfernen?`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        try {
          await api.deleteStage(projectId, stage.id);
          load();
        } catch (err) {
          notify.error(err instanceof Error ? err.message : 'Stage konnte nicht gelöscht werden.');
        }
      },
    });
  };

  const [deleteThreadTarget, setDeleteThreadTarget] = useState<{ projectId: string; thread: ProjectThread } | null>(null);
  const [deleteThreadTaskAction, setDeleteThreadTaskAction] = useState<string>('WONT_DO');
  const [deletingThread, setDeletingThread] = useState(false);

  const handleDeleteThread = (projectId: string, thread: ProjectThread) => {
    setDeleteThreadTarget({ projectId, thread });
    setDeleteThreadTaskAction('WONT_DO');
  };

  const confirmDeleteThread = async () => {
    if (!deleteThreadTarget) return;
    setDeletingThread(true);
    try {
      await api.deleteThread(deleteThreadTarget.projectId, deleteThreadTarget.thread.id, deleteThreadTaskAction);
      notify.success(`Thread „${deleteThreadTarget.thread.title}“ gelöscht.`);
      setDeleteThreadTarget(null);
      load();
    } catch (err: any) {
      notify.error(err?.message || 'Thread konnte nicht gelöscht werden.');
    } finally {
      setDeletingThread(false);
    }
  };

  const handleDeploy = (projectId: string, stage: ProjectStage) => {
    if (stage.stage_type === 'production') {
      // TW-175: Prod geht über ein Release – nur so vermerkt KIKokon, was mit welchem Commit auf Prod läuft
      confirmDialog({
        header: 'Prod geht über ein Release',
        message: `Nach "${stage.name}" wird am Release promotet: Releaseplan öffnen, das Release wählen und dort „Nach ${stage.name} promoten“. KIKokon vermerkt dabei, welches Release mit welchem Commit auf Prod läuft; darauf baut der Hotfix-Weg auf.`,
        icon: 'pi pi-info-circle',
        acceptLabel: 'Releaseplan öffnen',
        rejectLabel: 'Abbrechen',
        accept: () => {
          const project = projects.find((p) => p.id === projectId);
          if (project) setReleaseModalProject(project);
        },
      });
      return;
    }
    void runDeploy(projectId, stage);
  };

  const runDeploy = async (projectId: string, stage: ProjectStage) => {
    setDeploying(stage.id);
    setDeployMsg(null);
    try {
      const res = await api.deployToStage(projectId, stage.id);
      setDeployMsg(`${outcomeIcon(res)} ${res.message}`);
    } catch (err: any) {
      if (stage.stage_type === 'production' && looksLikeRestart(err)) {
        // Promote nach Prod: Watchtower startet das Backend neu, die Antwort geht dabei verloren (TW-174)
        setDeployMsg(`⏳ ${stage.name} startet mit dem neuen Stand neu. Die Seite fragt nach, bis er wieder antwortet …`);
        const back = await waitUntilBack(() => api.getProject(projectId));
        setDeployMsg(
          back
            ? `✅ ${stage.name} antwortet wieder. Die Antwort auf den Klick ging beim Neustart verloren; den neuen Stand zeigt die Versionsanzeige oben.`
            : `❌ ${stage.name} antwortet seit vier Minuten nicht. Bitte Health und Container auf dem Pi prüfen.`,
        );
      } else {
        setDeployMsg(`❌ ${err.message}`);
      }
    } finally {
      setDeploying(null);
    }
  };

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3 sm:gap-4">
      <ConfirmDialog />
      {sbomProject && (
        <SbomComponentsDialog
          visible
          onHide={() => setSbomProject(null)}
          kind="project"
          ownerId={sbomProject.id}
          ownerName={sbomProject.name}
          licenseIssuesOnly={sbomIssuesOnly}
        />
      )}

      {/* Header */}
      <div className="surface-card p-3 sm:p-4 border-round shadow-1 border-1 surface-border flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <span className="text-purple-600 font-semibold text-xs uppercase tracking-wider">WISSEN &amp; QUALITÄT</span>
          <h2 className="text-xl sm:text-2xl font-bold text-900 m-0 mt-1">Projekte</h2>
          <p className="text-600 m-0 mt-1 text-xs sm:text-sm">
            Vorhaben, Feature-Threads, Budgets, Stages und Releases über den gesamten Lebenszyklus verwalten.
          </p>
        </div>
        <div className="flex flex-wrap gap-2 w-full md:w-auto">
          <Button
            label="Collaboration Hub"
            icon="pi pi-compass"
            className="p-button-outlined p-button-teal p-button-sm"
            onClick={() => setCollaborationHubVisible(true)}
            tooltip="Rollen-Dokumentations-Pool & zentrale Schnittstellen-Mockups (Epic 3)"
          />
          <Button
            label="Kunden-Intake (KI)"
            icon="pi pi-sparkles"
            className="p-button-outlined p-button-sm"
            onClick={() => setIntakeDialogVisible(true)}
            tooltip="Neues Kunden-Vorhaben dialoggeführt mit KI erfassen"
          />
          <Button
            label="Neues Projekt"
            icon="pi pi-plus"
            size="small"
            onClick={() => { setEditProject(null); setProjectDialogVisible(true); }}
          />
        </div>
      </div>

      {/* Deploy-Ergebnis Banner */}
      {deployMsg && (
        <div className="p-3 border-round border-1 surface-border bg-surface-50 text-sm flex justify-content-between align-items-center gap-2">
          <span>{deployMsg}</span>
          <Button icon="pi pi-times" className="p-button-text p-button-sm" aria-label="Deploy-Meldung schließen" onClick={() => setDeployMsg(null)} />
        </div>
      )}

      {/* Project Filter Bar */}
      <Card className="shadow-1 border-1 surface-border p-0">
        <div className="flex flex-wrap align-items-center gap-2 sm:gap-3 p-2">
          <IconField iconPosition="left" className="flex-1 min-w-12rem">
            <InputIcon className="pi pi-search" />
            <InputText
              value={projectSearch}
              onChange={(e) => setProjectSearch(e.target.value)}
              placeholder="Projekt suchen..."
              className="w-full p-inputtext-sm"
            />
          </IconField>
          <Dropdown
            optionValue="value"
            value={selectedProjectFilterId}
            options={[
              { label: 'Alle Projekte', value: null },
              ...projects.map((p) => ({ label: p.name, value: p.id })),
            ]}
            optionLabel="label"
            onChange={(e) => setSelectedProjectFilterId(e.value ?? null)}
            placeholder="Direkt auswählen"
            filter
            showClear
            className="p-inputtext-sm"
          />
          <Dropdown
            optionValue="value"
            value={projectStatusFilter}
            options={[
              { label: 'Alle Status', value: null },
              { label: 'Idee / Intake', value: 'IDEA' },
              { label: 'In Planung', value: 'PLANNING' },
              { label: 'In Umsetzung', value: 'ACTIVE' },
              { label: 'In Betrieb', value: 'OPERATION' },
              { label: 'Archiviert', value: 'ARCHIVED' },
            ]}
            optionLabel="label"
            onChange={(e) => setProjectStatusFilter(e.value ?? null)}
            placeholder="Status"
            showClear
            className="p-inputtext-sm"
          />
        </div>
      </Card>

      {/* Project Cards */}
      {loading ? (
        <div className="text-center text-500 py-6"><i className="pi pi-spin pi-spinner text-2xl" /></div>
      ) : (() => {
        const filteredProjects = projects.filter((p) => {
          if (selectedProjectFilterId && p.id !== selectedProjectFilterId) return false;
          if (projectStatusFilter && p.status !== projectStatusFilter) return false;
          if (projectSearch.trim()) {
            const q = projectSearch.trim().toLowerCase();
            return p.name.toLowerCase().includes(q) || (p.description || '').toLowerCase().includes(q);
          }
          return true;
        });

        if (filteredProjects.length === 0) {
          return (
            <div className="text-center text-500 py-8">
              <i className="pi pi-folder-open text-4xl mb-3 block" />
              {projects.length === 0
                ? 'Noch keine Projekte angelegt. Erstelle dein erstes Projekt!'
                : 'Keine Projekte entsprechen den aktuellen Filterkriterien.'}
            </div>
          );
        }

        return filteredProjects.map((project) => (
          <Card key={project.id} className="shadow-1 border-1 surface-border">
            {/* Project Header */}
            <div className="flex flex-column gap-3 mb-3">
              <div className="flex align-items-start gap-2.5 sm:gap-3 w-full min-w-0">
                <div className={`flex align-items-center justify-content-center border-round w-2.5rem h-2.5rem flex-shrink-0 ${project.is_self ? 'bg-purple-100' : 'bg-indigo-100'}`}>
                  <i className={`pi ${project.is_self ? 'pi-bolt text-purple-600' : 'pi-folder text-indigo-600'} text-lg`} />
                </div>
                <div className="flex-1 min-w-0">
                  <div className="flex flex-wrap align-items-center gap-1.5 sm:gap-2">
                    <span className={`font-bold text-base sm:text-lg ${project.is_paused ? 'text-500 line-through' : 'text-900'}`}>{project.name}</span>
                    {project.is_self && <Tag value="System" severity="info" className="text-xs" />}
                    {project.is_paused && (
                      <Tag value="🛑 NOT-AUS / PAUSIERT" severity="danger" className="text-xs font-bold" />
                    )}
                    {project.portfolio_prio && (
                      <Tag
                        value={`Prio: ${project.portfolio_prio}`}
                        severity={project.portfolio_prio === 'STRATEGIC' ? 'danger' : project.portfolio_prio === 'HIGH' ? 'warning' : 'info'}
                        className="text-xs"
                      />
                    )}
                    <Tag
                      value={
                        project.status === 'IDEA' ? '💡 Idee' :
                        project.status === 'PLANNING' ? '📋 Planung' :
                        project.status === 'ACTIVE' ? '🚀 In Umsetzung' :
                        project.status === 'OPERATION' ? '🟢 In Betrieb' : 'Archiviert'
                      }
                      severity={project.status === 'OPERATION' ? 'success' : project.status === 'ACTIVE' ? 'info' : 'warning'}
                      className="text-xs"
                    />
                  </div>
                  {project.intake_customer_name && (
                    <span className="text-xs text-purple-800 bg-purple-50 px-2 py-0.5 border-round font-semibold mt-1 inline-block">
                      👤 Kunde: {project.intake_customer_name}
                    </span>
                  )}
                  {project.description && (
                    <p className="text-500 text-xs sm:text-sm m-0 mt-1">{project.description}</p>
                  )}
                  {project.git_url && (
                    <a
                      href={project.git_url}
                      target="_blank"
                      rel="noreferrer"
                      className="tw-touch-target inline-flex align-items-center max-w-full text-xs text-primary no-underline hover:underline mt-1"
                    >
                      <i className="pi pi-github mr-1 flex-shrink-0" />
                      <span className="truncate">{project.git_url}</span>
                    </a>
                  )}
                  {project.repo_path_hint && (
                    <div className="mt-2" data-testid={`repo-path-hint-${project.id}`}>
                      <Message severity="warn" text={project.repo_path_hint} className="w-full justify-content-start text-xs" />
                    </div>
                  )}
                  {project.applications && project.applications.length > 0 && (
                    <div
                      className="flex flex-wrap align-items-center gap-1.5 mt-2"
                      data-testid={`project-apps-${project.id}`}
                    >
                      <span className="text-xs text-600 font-semibold">Anwendungen:</span>
                      {project.applications.map((appLink) => (
                        <Tag
                          key={appLink.id}
                          icon={appLink.is_primary ? 'pi pi-star-fill' : 'pi pi-sitemap'}
                          severity={appLink.is_primary ? 'success' : 'secondary'}
                          value={appLink.is_primary ? `${appLink.name} (Hauptanwendung)` : appLink.name}
                          className="text-xs"
                        />
                      ))}
                    </div>
                  )}
                  <div className="mt-2">
                    <TargetPipelineStatus projectId={project.id} />
                  </div>
                  {project.target_objective && (
                    <div className="mt-2 text-xs bg-purple-50 border-1 border-purple-100 p-2 border-round text-purple-900">
                      <i className="pi pi-compass mr-1 text-purple-600 font-bold" />
                      <span className="font-semibold">KI-Ziel: </span>
                      {project.target_objective}
                    </div>
                  )}

                  {/* F-03: Budget- & Governance Schwellenwerte */}
                  <div className="mt-2 p-2 border-round surface-50 border-1 surface-border flex flex-column gap-1">
                    <div className="flex flex-wrap justify-content-between gap-1 text-xs text-600">
                      <span>Ressourcen-Budget: <strong>{project.used_sp || 0}</strong> von <strong>{project.allocated_budget_sp || 50}</strong> SP</span>
                      <span className={`font-bold ${(project.budget_usage_percent || 0) >= 100 ? 'text-red-600' : (project.budget_usage_percent || 0) >= 80 ? 'text-orange-600' : 'text-purple-700'}`}>
                        {project.budget_usage_percent || 0}%
                      </span>
                    </div>
                    <ProgressBar
                      value={project.budget_usage_percent || 0}
                      showValue={false}
                      style={{ height: '6px' }}
                    />
                    {project.budget_reapproval_required && (
                      <div className="flex flex-wrap justify-content-between align-items-center gap-2 mt-1 text-xs bg-red-50 text-red-700 p-1.5 border-round border-1 border-red-200">
                        <span>⚠️ Budgetgrenze erreicht! Re-Genehmigung erforderlich.</span>
                        <Button
                          label="+25 SP genehmigen"
                          size="small"
                          className="p-button-danger p-button-xs py-0.5 text-xs"
                          onClick={() => handleReapproveBudget(project.id)}
                        />
                      </div>
                    )}
                  </div>

                  {/* Tests & Testabdeckung */}
                  {(project.backend_tests_total !== null && project.backend_tests_total !== undefined) ||
                  (project.frontend_tests_total !== null && project.frontend_tests_total !== undefined) ? (
                    <div className="mt-2 p-2 border-round surface-50 border-1 surface-border flex flex-wrap align-items-center justify-content-between gap-2 text-xs">
                      <div className="flex flex-wrap align-items-center gap-2">
                        <span className="font-semibold text-700">
                          <i className="pi pi-check-square mr-1 text-purple-600" />
                          Tests &amp; Abdeckung (Ziel ≥ {project.coverage_target_percent ?? 80}%):
                        </span>
                        {typeof project.backend_tests_total === 'number' && (
                          <Tag
                            value={`Backend: ${project.backend_tests_passed ?? 0}/${project.backend_tests_total}${
                              typeof project.backend_coverage_percent === 'number'
                                ? ` (${project.backend_coverage_percent.toFixed(0)}% Cov.)`
                                : ''
                            }`}
                            severity={
                              typeof project.backend_coverage_percent === 'number' &&
                              project.backend_coverage_percent >= (project.coverage_target_percent ?? 80)
                                ? 'success'
                                : typeof project.backend_coverage_percent === 'number' && project.backend_coverage_percent >= 60
                                ? 'warning'
                                : 'danger'
                            }
                            className="text-xs"
                          />
                        )}
                        {typeof project.frontend_tests_total === 'number' && (
                          <Tag
                            value={`Frontend: ${project.frontend_tests_passed ?? 0}/${project.frontend_tests_total}${
                              typeof project.frontend_coverage_percent === 'number'
                                ? ` (${project.frontend_coverage_percent.toFixed(0)}% Cov.)`
                                : ''
                            }`}
                            severity={
                              (project.frontend_tests_passed ?? 0) === project.frontend_tests_total
                                ? 'info'
                                : 'danger'
                            }
                            className="text-xs"
                          />
                        )}
                      </div>
                      {(project.tests_commit_sha || project.tests_updated_at) && (
                        <span className="text-500 font-mono">
                          {project.tests_commit_sha ? project.tests_commit_sha.slice(0, 7) : ''}
                          {project.tests_commit_sha && project.tests_updated_at ? ' · ' : ''}
                          {project.tests_updated_at
                            ? new Date(project.tests_updated_at).toLocaleString('de-AT')
                            : ''}
                        </span>
                      )}
                    </div>
                  ) : null}

                  {/* SBOM & Supply-Chain Security (CycloneDX / Trivy / JFrog Xray) */}
                  {/* Immer sichtbar, damit die Funktion auffindbar ist; ohne Daten mit Hinweis. */}
                  {typeof project.sbom_components_total === 'number' ||
                  typeof project.sbom_vuln_critical === 'number' ||
                  typeof project.sbom_vuln_high === 'number' ||
                  Boolean(project.sbom_scanner) ? (
                    <div className="mt-2 p-2 border-round surface-50 border-1 surface-border flex flex-wrap align-items-center justify-content-between gap-2 text-xs">
                      <div className="flex flex-wrap align-items-center gap-2">
                        <span className="font-semibold text-700">
                          <i className="pi pi-shield mr-1 text-indigo-600" />
                          SBOM &amp; Supply-Chain
                          {project.sbom_format ? ` (${project.sbom_format})` : ''}:
                        </span>
                        {typeof project.sbom_components_total === 'number' &&
                          (project.sbom_has_components ? (
                            // TW-470: Klick öffnet die gespeicherte Komponentenliste
                            <button
                              type="button"
                              className="p-0 border-none bg-transparent cursor-pointer"
                              title="SBOM-Komponentenliste anzeigen"
                              data-testid="sbom-components-link"
                              onClick={() => openSbom(project, false)}
                            >
                              <Tag
                                value={`${project.sbom_components_total} Komponenten`}
                                severity="info"
                                icon="pi pi-list"
                                className="text-xs"
                              />
                            </button>
                          ) : (
                            <Tag
                              value={`${project.sbom_components_total} Komponenten`}
                              severity="info"
                              className="text-xs"
                            />
                          ))}
                        {/* TW-504: Kennzahl = offene CVE-Einträge; Klick öffnet die gefilterte CVE-Ansicht. */}
                        <button
                          type="button"
                          className="p-0 border-none bg-transparent cursor-pointer"
                          title="Offene Schwachstellen dieses Projekts anzeigen"
                          data-testid="sbom-cve-link"
                          onClick={() => navigate(`/schwachstellen?project=${project.id}&status=ACTIVE`)}
                        >
                          <Tag
                            value={`CVEs: ${project.sbom_vuln_critical ?? 0} Krit. · ${project.sbom_vuln_high ?? 0} Hoch · ${project.sbom_vuln_medium ?? 0} Mittel · ${project.sbom_vuln_low ?? 0} Niedrig`}
                            severity={
                              (project.sbom_vuln_critical ?? 0) > 0
                                ? 'danger'
                                : (project.sbom_vuln_high ?? 0) > 0
                                ? 'warning'
                                : (project.sbom_vuln_medium ?? 0) > 0 || (project.sbom_vuln_low ?? 0) > 0
                                ? 'info'
                                : 'success'
                            }
                            className="text-xs"
                            icon="pi pi-external-link"
                          />
                        </button>
                        {typeof project.sbom_license_issues === 'number' &&
                          project.sbom_license_issues > 0 &&
                          (project.sbom_has_components ? (
                            <button
                              type="button"
                              className="p-0 border-none bg-transparent cursor-pointer"
                              title="Komponenten mit Lizenz-Hinweis anzeigen"
                              data-testid="sbom-license-issues-link"
                              onClick={() => openSbom(project, true)}
                            >
                              <Tag
                                value={`${project.sbom_license_issues} Lizenz-Hinweis(e)`}
                                severity="warning"
                                icon="pi pi-list"
                                className="text-xs"
                              />
                            </button>
                          ) : (
                            <Tag
                              value={`${project.sbom_license_issues} Lizenz-Hinweis(e)`}
                              severity="warning"
                              className="text-xs"
                              title="Keine Komponentenliste gespeichert; sie kommt mit dem nächsten CI-Lauf auf main."
                            />
                          ))}
                        {project.sbom_scanner && (
                          <span className="text-600">
                            Scanner: <strong>{project.sbom_scanner}</strong>
                          </span>
                        )}
                        {project.sbom_report_url && (
                          <a
                            href={project.sbom_report_url}
                            target="_blank"
                            rel="noreferrer"
                            className="tw-touch-target inline-flex align-items-center text-primary font-semibold no-underline hover:underline"
                          >
                            <i className="pi pi-external-link mr-1 text-xs" />
                            Scan-Bericht
                          </a>
                        )}
                      </div>
                      {(project.sbom_commit_sha || project.sbom_updated_at) && (
                        <span className="text-500 font-mono">
                          {project.sbom_commit_sha ? project.sbom_commit_sha.slice(0, 7) : ''}
                          {project.sbom_commit_sha && project.sbom_updated_at ? ' · ' : ''}
                          {project.sbom_updated_at
                            ? new Date(project.sbom_updated_at).toLocaleString('de-AT')
                            : ''}
                        </span>
                      )}
                    </div>
                  ) : (
                    <div
                      className="mt-2 p-2 border-round surface-50 border-1 surface-border flex flex-wrap align-items-center gap-2 text-xs"
                      data-testid="sbom-empty"
                    >
                      <span className="font-semibold text-700">
                        <i className="pi pi-shield mr-1 text-indigo-600" />
                        SBOM &amp; Supply-Chain:
                      </span>
                      <Tag value="Noch keine SBOM-Daten" severity="secondary" className="text-xs" />
                      <span className="text-600">
                        Werte kommen per CI an <code>/api/v1/projects/sbom-metrics</code>.
                      </span>
                    </div>
                  )}
                </div>
              </div>
              <div className="flex flex-wrap align-items-center gap-2 w-full pt-1">
                <Button
                  label={project.is_paused ? 'Projekt fortsetzen' : 'Not-Aus (Pause)'}
                  icon={project.is_paused ? 'pi pi-play' : 'pi pi-pause'}
                  size="small"
                  className={`p-button-sm ${project.is_paused ? 'p-button-success' : 'p-button-outlined p-button-danger'}`}
                  tooltip="Stoppt oder reaktiviert alle automatischen KI-Läufe für dieses gesamte Projekt"
                  onClick={() => handleToggleProjectPause(project.id)}
                />
                {project.is_self && <MaintenanceButton />}
                <Button
                  label="Lastenheft (KI)"
                  icon="pi pi-file-import"
                  size="small"
                  className="p-button-outlined p-button-teal p-button-sm"
                  tooltip="Bestehendes Lastenheft analysieren & automatische Threads anlegen (F-20)"
                  onClick={() => {
                    setSpecUploadProject({ id: project.id, name: project.name });
                    setSpecUploadVisible(true);
                  }}
                />
                <Button
                  label="Neuer Thread"
                  icon="pi pi-link"
                  size="small"
                  className="p-button-outlined p-button-sm"
                  onClick={() => { setThreadProjectId(project.id); setEditThread(null); setThreadDialogVisible(true); }}
                />
                <Button
                  label="Releaseplan"
                  icon="pi pi-box"
                  size="small"
                  severity="help"
                  className="p-button-outlined p-button-sm"
                  onClick={() => setReleaseModalProject(project)}
                />
                <Button
                  label="KI-Nutzung"
                  icon="pi pi-chart-bar"
                  size="small"
                  severity="info"
                  className="p-button-outlined p-button-sm"
                  tooltip="Kosten, Laufzeiten & Nutzung nach Personen für dieses Projekt anzeigen"
                  onClick={() => handleOpenAiUsage(project)}
                />
                {project.git_url && (
                  <Button
                    label="Forgejo Sync"
                    icon="pi pi-sync"
                    size="small"
                    severity="info"
                    className="p-button-outlined p-button-sm"
                    tooltip="Issues & Wiki mit Forgejo abgleichen"
                    loading={syncingForgejoId === project.id}
                    onClick={() => handleForgejoProjectSync(project)}
                  />
                )}
                {isPoOrAdminRole(currentUser.role) && (project.git_url || project.applications?.length) ? (
                  <HandbookAction projectId={project.id} />
                ) : null}
                <Button
                  label="Stage hinzufügen"
                  icon="pi pi-plus"
                  size="small"
                  className="p-button-outlined p-button-sm"
                  onClick={() => { setStageProjectId(project.id); setEditStage(null); setStageDialogVisible(true); }}
                />
                <Button
                  icon="pi pi-pencil"
                  size="small"
                  className="p-button-text p-button-sm"
                  aria-label="Projekt bearbeiten"
                  tooltip="Projekt bearbeiten"
                  onClick={() => { setEditProject(project); setProjectDialogVisible(true); }}
                />
                {!project.is_self && canDeleteProject(currentUser.role) && (
                  <Button
                    icon="pi pi-trash"
                    size="small"
                    className="p-button-text p-button-danger p-button-sm"
                    aria-label="Projekt löschen"
                    tooltip="Projekt löschen"
                    onClick={() => handleDeleteProject(project)}
                  />
                )}
              </div>
            </div>

            {/* Stages */}
            {project.stages.length === 0 ? (
              <div className="text-500 text-sm text-center py-3 border-1 surface-border border-round border-dashed">
                Noch keine Stages definiert — füge Dev, Staging oder Production hinzu.
              </div>
            ) : (
              <div className="flex flex-column gap-2">
                <div className="flex align-items-center gap-2 mb-1">
                  <i className="pi pi-arrow-right-arrow-left text-xs text-500" />
                  <span className="text-xs text-500 font-semibold uppercase tracking-wider">
                    Deployment-Pipeline ({project.stages.length} {project.stages.length === 1 ? 'Stage' : 'Stages'})
                  </span>
                </div>
                <div className="flex flex-column gap-2 pl-2 border-left-2 border-purple-200">
                  {project.stages.map((stage) => (
                    <StageCard
                      key={stage.id}
                      stage={stage}
                      projectId={project.id}
                      isSelfProject={project.is_self}
                      onEdit={(s) => { setStageProjectId(project.id); setEditStage(s); setStageDialogVisible(true); }}
                      onDelete={(s) => handleDeleteStage(project.id, s)}
                      onDeploy={(s) => handleDeploy(project.id, s)}
                      onDeployKind={(s) => setDeployKindStage({ projectId: project.id, stage: s })}
                      deploying={deploying}
                    />
                  ))}
                </div>
              </div>
            )}

            {/* Feature Threads (Epics / Streams) */}
            <div className="mt-4 pt-3 border-top-1 surface-border">
              <div className="flex flex-wrap justify-content-between align-items-center gap-2 mb-2">
                <div className="flex align-items-center gap-2">
                  <i className="pi pi-share-alt text-purple-600 font-bold" />
                  <span className="text-xs text-700 font-bold uppercase tracking-wider">
                    Feature-Threads & Stories ({project.threads?.length || 0})
                  </span>
                </div>
                <Button
                  label="Thread erstellen"
                  icon="pi pi-plus"
                  size="small"
                  className="p-button-text p-button-sm text-purple-700"
                  onClick={() => { setThreadProjectId(project.id); setEditThread(null); setThreadDialogVisible(true); }}
                />
              </div>

              {(!project.threads || project.threads.length === 0) ? (
                <div className="text-500 text-xs py-2 px-3 border-round surface-50 border-1 surface-border border-dashed">
                  Noch keine Feature-Threads angelegt. Bündle zusammenhängende Tasks in einem Thread (Epic), um KI-Ziele gemeinsam zu vererben.
                </div>
              ) : (
                <div className="grid">
                  {project.threads.map((th) => {
                    const percent = th.task_count > 0 ? Math.round((th.completed_task_count / th.task_count) * 100) : 0;
                    const phaseConfig = THREAD_PHASE_CONFIG[th.phase || 'SPECIFICATION'] || THREAD_PHASE_CONFIG.SPECIFICATION;
                    return (
                      <div key={th.id} className="col-12 md:col-6 lg:col-4">
                        <div className="p-3 border-round border-1 surface-border bg-white shadow-none hover:shadow-1 transition-shadow flex flex-column justify-content-between h-full">
                          <div>
                            <div className="flex justify-content-between align-items-start gap-2 mb-1">
                              <div className="flex flex-wrap align-items-center gap-1">
                                {th.thread_key && (
                                  <span className="font-mono font-bold text-xs text-indigo-700 bg-indigo-50 border-1 border-indigo-200 px-1.5 py-0.5 border-round flex-shrink-0">
                                    {th.thread_key}
                                  </span>
                                )}
                                <span
                                  className={`font-semibold text-sm ${th.is_paused ? 'text-500 line-through' : 'text-900'}`}
                                  title={`Erzeugt: ${formatDateTime(th.created_at)}\nGeändert: ${formatDateTime(th.updated_at)}`}
                                >
                                  {th.title}
                                </span>
                                {th.is_paused && (
                                  <Tag value="PAUSIERT" severity="danger" className="text-xs" />
                                )}
                                {th.thread_kind === 'CONCEPT' && (
                                  <Tag value="Konzept" severity="contrast" icon="pi pi-sitemap" className="text-xs" />
                                )}
                                {typeof th.position === 'number' && (
                                  <span className="text-xs text-500" title="Reihenfolge im Projekt">#{th.position}</span>
                                )}
                              </div>
                              <Tag
                                value={th.status === 'ACTIVE' ? 'Aktiv' : th.status === 'COMPLETED' ? 'Fertig' : th.status}
                                severity={th.status === 'COMPLETED' ? 'success' : th.status === 'ACTIVE' ? 'info' : 'warning'}
                                className="text-xs"
                              />
                            </div>
                            
                            {/* Phase Badge */}
                            <div className="mb-2">
                              <Tag
                                value={phaseConfig.label}
                                severity={phaseConfig.severity}
                                icon={`pi ${phaseConfig.icon}`}
                                className="text-xs font-semibold"
                              />
                            </div>

                            {th.objective && (
                              <p className="text-xs text-600 m-0 mb-2 line-clamp-2">
                                <i className="pi pi-compass mr-1 text-purple-600" />
                                {th.objective}
                              </p>
                            )}

                            {/* Approval Badges */}
                            <div className="flex flex-wrap gap-1 mb-2">
                              {th.arch_approved_by && (
                                <span className="inline-flex align-items-center text-xs px-2 py-1 bg-green-50 text-green-700 border-round border-1 border-green-200">
                                  <i className="pi pi-shield mr-1" /> Architekt: {th.arch_approved_by}
                                </span>
                              )}
                              {th.peer_reviewed_by && (
                                <span className="inline-flex align-items-center text-xs px-2 py-1 bg-blue-50 text-blue-700 border-round border-1 border-blue-200">
                                  <i className="pi pi-check mr-1" /> Review: {th.peer_reviewed_by}{th.peer_review_same_person ? ' (dieselbe Person)' : ''}
                                </span>
                              )}
                            </div>
                          </div>
                          <div>
                            <div className="mb-2">
                              <div className="flex justify-content-between text-xs text-500 mb-1">
                                <span>{th.completed_task_count} von {th.task_count} Tasks erledigt</span>
                                <span className="font-bold">{percent}%</span>
                              </div>
                              <ProgressBar value={percent} showValue={false} style={{ height: '4px' }} />
                            </div>

                            {/* Lifecycle Gate Actions */}
                            <div className="flex flex-wrap gap-1 mb-2 pt-2 border-top-1 surface-border">
                              {/* Architekt-Freigabe Gate */}
                              {(th.phase === 'ARCH_APPROVAL' || th.phase === 'SPECIFICATION' || th.phase === 'IN_DEVELOPMENT') && !th.arch_approved_by && (
                                <Button
                                  label="Architektur freigeben"
                                  icon="pi pi-shield"
                                  size="small"
                                  className="p-button-outlined p-button-warning p-button-xs text-xs py-1"
                                  onClick={() => handleApproveArchitecture(project.id, th.id)}
                                  tooltip="Architekt-Gate: Freigabe der Architektur & Vorgaben"
                                />
                              )}
                              
                              {/* Code-Review Gate */}
                              {(th.phase === 'PEER_REVIEW' || th.phase === 'ARCH_APPROVAL') && !th.peer_reviewed_by && (
                                <Button
                                  label="Code freigeben"
                                  icon="pi pi-check-circle"
                                  size="small"
                                  className="p-button-outlined p-button-info p-button-xs text-xs py-1"
                                  onClick={() => handleApproveCode(project.id, th.id)}
                                  tooltip="Entwickler-Review: Sign-Off für den Code-Merge"
                                />
                              )}
                            </div>

                            <div className="flex justify-content-end gap-1">
                              {/* Thread Not-Aus Schalter */}
                              <Button
                                icon={th.is_paused ? 'pi pi-play' : 'pi pi-pause'}
                                size="small"
                                className={`p-button-text p-button-sm ${th.is_paused ? 'p-button-success' : 'p-button-warning'}`}
                                aria-label={th.is_paused ? 'Thread fortsetzen' : 'Not-Aus: Thread pausieren'}
                                tooltip={th.is_paused ? 'Thread fortsetzen' : 'Not-Aus: Thread pausieren'}
                                onClick={() => handleToggleThreadPause(project.id, th.id)}
                              />
                              <Button
                                icon="pi pi-pencil"
                                size="small"
                                className="p-button-text p-button-sm"
                                aria-label="Bearbeiten (inkl. Doku, Abnahme & Widgets)"
                                tooltip="Bearbeiten (inkl. Doku, Abnahme & Widgets)"
                                onClick={() => { setThreadProjectId(project.id); setEditThread(th); setThreadDialogVisible(true); }}
                              />
                              {canDeleteThread(currentUser.role) && (
                                <Button
                                  icon="pi pi-trash"
                                  size="small"
                                  className="p-button-text p-button-danger p-button-sm"
                                  aria-label="Thread löschen"
                                  onClick={() => handleDeleteThread(project.id, th)}
                                />
                              )}
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </Card>
        ));
      })()}

      {!selectedProjectFilterId && totalProjects > pageRows && (
        <Paginator
          first={pageFirst}
          rows={pageRows}
          totalRecords={totalProjects}
          rowsPerPageOptions={[12, 24, 50]}
          onPageChange={(e) => {
            setPageFirst(e.first);
            setPageRows(e.rows);
          }}
        />
      )}

      {/* Dialogs */}
      <ProjectDialog
        visible={projectDialogVisible}
        project={editProject}
        onClose={() => setProjectDialogVisible(false)}
        onSaved={load}
      />
      <StageDeployKindDialog
        stage={deployKindStage?.stage ?? null}
        onClose={() => setDeployKindStage(null)}
        onSave={(st, payload) => api.updateStage(deployKindStage?.projectId ?? '', st.id, payload)}
        onSaved={load}
      />
      <StageDialog
        visible={stageDialogVisible}
        projectId={stageProjectId}
        stage={editStage}
        onClose={() => setStageDialogVisible(false)}
        onSaved={load}
      />
      <ThreadDialog
        visible={threadDialogVisible}
        projectId={threadProjectId}
        thread={currentThread(projects, editThread)}
        onClose={() => setThreadDialogVisible(false)}
        onSaved={load}
        onOpenDocs={(th) => {
          setDocsProjectId(threadProjectId);
          setDocsThread(th);
          setDocsModalVisible(true);
        }}
        onOpenProtocol={(th) => {
          setProtocolThread(th);
          setProtocolModalVisible(true);
        }}
      />
      <ThreadDocsModal
        visible={docsModalVisible}
        onHide={() => setDocsModalVisible(false)}
        projectId={docsProjectId}
        thread={currentThread(projects, docsThread)}
        onDocsUpdated={load}
      />
      {protocolThread && (
        <AcceptanceProtocolModal
          visible={protocolModalVisible}
          onHide={() => setProtocolModalVisible(false)}
          threadId={protocolThread.id}
          threadTitle={protocolThread.title}
          testerName={currentUser.display_name}
        />
      )}
      <IntakeDialog
        visible={intakeDialogVisible}
        onHide={() => setIntakeDialogVisible(false)}
        onProjectCreated={load}
      />
      <CollaborationHubModal
        visible={collaborationHubVisible}
        onHide={() => setCollaborationHubVisible(false)}
      />
      <ReleasePlanModal
        key={releasePlanDraft?.task.id ?? 'default-release-plan'}
        visible={Boolean(releaseModalProject || releasePlanDraft)}
        onHide={closeReleasePlan}
        project={releasePlanDraft?.project ?? releaseModalProject}
        planningTask={releasePlanDraft?.task}
        planningApplication={releasePlanDraft?.application}
        initialReleaseId={linkedReleaseId}
        onUpdated={load}
      />
      {specUploadProject && (
        <SpecificationUploadModal
          visible={specUploadVisible}
          onHide={() => setSpecUploadVisible(false)}
          projectId={specUploadProject.id}
          projectName={specUploadProject.name}
          onStructureCreated={load}
        />
      )}

      <Dialog
        header="Feature-Thread löschen"
        visible={Boolean(deleteThreadTarget)}
        style={{ width: '500px', maxWidth: '95vw' }}
        modal
        onHide={() => setDeleteThreadTarget(null)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" className="p-button-text" onClick={() => setDeleteThreadTarget(null)} />
            <Button
              label="Thread löschen"
              icon="pi pi-trash"
              severity="danger"
              loading={deletingThread}
              onClick={confirmDeleteThread}
            />
          </div>
        }
      >
        {deleteThreadTarget && (
          <div className="flex flex-column gap-3 text-sm pt-1">
            <p className="m-0 text-800">
              Möchtest du den Feature-Thread <strong>„{deleteThreadTarget.thread.title}“</strong> wirklich löschen?
            </p>
            <div className="p-fluid">
              <label className="block text-xs font-semibold text-600 uppercase mb-1">
                Umgang mit zugehörigen Tasks ({deleteThreadTarget.thread.task_count || 0})
              </label>
              <Dropdown
                value={deleteThreadTaskAction}
                options={[
                  { label: "Auf „Verworfen (Won't Do)“ setzen (empfohlen)", value: 'WONT_DO' },
                  { label: 'Tasks behalten (Status unverändert lassen)', value: 'KEEP' },
                  { label: 'Auf „Erledigt (DONE)“ setzen', value: 'DONE' },
                  { label: 'Auf „Blockiert (BLOCKED)“ setzen', value: 'BLOCKED' },
                  { label: 'Zugehörige Tasks komplett mitlöschen', value: 'DELETE' },
                ]}
                onChange={(e) => setDeleteThreadTaskAction(e.value)}
              />
            </div>
          </div>
        )}
      </Dialog>

      {/* Projekt-KI-Nutzung Dialog */}
      <Dialog
        header={aiUsageProject ? `KI-Nutzung: ${aiUsageProject.name}` : 'KI-Nutzung'}
        visible={Boolean(aiUsageProject)}
        onHide={() => {
          setAiUsageProject(null);
          setAiUsageData(null);
        }}
        style={{ width: '94vw', maxWidth: '760px' }}
        dismissableMask
        footer={
          <div className="flex flex-wrap justify-content-between align-items-center gap-2">
            <div className="flex flex-wrap gap-2">
              {aiUsageProject && (
                <>
                  <Button
                    type="button"
                    label="KI-Läufe öffnen"
                    icon="pi pi-bolt"
                    size="small"
                    severity="info"
                    outlined
                    onClick={() =>
                      setAiDrilldown({
                        tab: 'runs',
                        projectId: aiUsageProject.id,
                        projectName: aiUsageProject.name,
                      })
                    }
                  />
                  <Button
                    type="button"
                    label="Prompthistorie öffnen"
                    icon="pi pi-history"
                    size="small"
                    severity="secondary"
                    outlined
                    onClick={() =>
                      setAiDrilldown({
                        tab: 'history',
                        projectId: aiUsageProject.id,
                        projectName: aiUsageProject.name,
                      })
                    }
                  />
                </>
              )}
            </div>
            <Button
              type="button"
              label="Schließen"
              size="small"
              onClick={() => {
                setAiUsageProject(null);
                setAiUsageData(null);
              }}
            />
          </div>
        }
      >
        {aiUsageLoading ? (
          <div className="py-5 text-center text-500 text-sm">
            <i className="pi pi-spin pi-spinner mr-2" />
            Lade KI-Nutzungsdaten …
          </div>
        ) : aiUsageData ? (
          <div className="flex flex-column gap-3 text-sm">
            {/* KPI-Karten */}
            <div className="grid">
              <div className="col-6 md:col-3">
                <div className="p-2.5 border-round surface-50 border-1 surface-border h-full">
                  <div className="text-xs text-500 uppercase font-semibold">Prompts & Läufe</div>
                  <div className="text-xl font-bold text-900 mt-1">
                    {aiUsageData.total_prompts + aiUsageData.total_runs}
                  </div>
                  <div className="text-xs text-600 mt-1">
                    {aiUsageData.total_prompts} Prompts · {aiUsageData.total_runs} Läufe ·{' '}
                    {aiUsageData.total_tasks_with_ai} Tasks
                  </div>
                </div>
              </div>
              <div className="col-6 md:col-3">
                <div className="p-2.5 border-round surface-50 border-1 surface-border h-full">
                  <div className="text-xs text-500 uppercase font-semibold">Tokens gesamt</div>
                  <div className="text-xl font-bold text-900 mt-1">
                    {aiUsageData.total_tokens !== null ? aiUsageData.total_tokens.toLocaleString('de-DE') : 'unbekannt'}
                  </div>
                  <div className="text-xs text-600 mt-1">Alle Modelle</div>
                </div>
              </div>
              <div className="col-6 md:col-3">
                <div className="p-2.5 border-round surface-50 border-1 surface-border h-full">
                  <div className="text-xs text-500 uppercase font-semibold">KI-Laufzeit</div>
                  <div className="text-xl font-bold text-900 mt-1">
                    {(aiUsageData.total_duration_ms / 1000).toFixed(1)}s
                  </div>
                  <div className="text-xs text-600 mt-1">
                    Ø {(aiUsageData.avg_duration_ms / 1000).toFixed(1)}s / Aufruf
                  </div>
                </div>
              </div>
              <div className="col-6 md:col-3">
                <div className="p-2.5 border-round surface-50 border-1 surface-border h-full">
                  <div className="text-xs text-500 uppercase font-semibold">Gesch. Kosten</div>
                  <div className="text-xl font-bold text-purple-700 mt-1">
                    {aiUsageData.estimated_cost_eur !== null ? `${aiUsageData.estimated_cost_eur.toFixed(4)} €` : 'unbekannt'}
                  </div>
                  <div className="text-xs text-600 mt-1">Token-Schätzung</div>
                </div>
              </div>
            </div>

            {/* Nutzung nach Personen */}
            <div className="border-1 surface-border border-round p-3">
              <div className="text-xs font-bold uppercase text-700 mb-2 flex align-items-center gap-2">
                <i className="pi pi-users text-primary" />
                Nutzung nach Personen ({aiUsageData.by_person.length})
              </div>
              {aiUsageData.by_person.length === 0 ? (
                <div className="text-xs text-500">Noch keine projektbezogenen KI-Nutzungen erfasst.</div>
              ) : (
                <div className="flex flex-column gap-1.5">
                  {aiUsageData.by_person.map((row) => (
                    <div
                      key={row.person}
                      className="flex flex-wrap align-items-center justify-content-between gap-2 p-2 border-round surface-50 text-xs"
                    >
                      <span className="font-semibold text-900">{row.person}</span>
                      <span className="text-600">
                        <strong>{row.total_count}×</strong> ({row.prompts_count} Prompts / {row.runs_count} Läufe) ·{' '}
                        {row.tokens !== null ? `${row.tokens.toLocaleString('de-DE')} Tokens` : 'Tokens unbekannt'} ·{' '}
                        {(row.duration_ms / 1000).toFixed(1)}s ·{' '}
                        <strong>
                          {row.estimated_cost_eur !== null ? `${row.estimated_cost_eur.toFixed(4)} €` : 'Kosten unbekannt'}
                        </strong>
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Modelle & Zwecke */}
            <div className="grid">
              <div className="col-12 md:col-6">
                <div className="border-1 surface-border border-round p-3 h-full">
                  <div className="text-xs font-bold uppercase text-700 mb-2">Modelle</div>
                  {aiUsageData.by_model.length === 0 ? (
                    <div className="text-xs text-500">Keine Daten</div>
                  ) : (
                    <div className="flex flex-column gap-1 text-xs">
                      {aiUsageData.by_model.map((m) => (
                        <div key={m.model_name} className="flex justify-content-between gap-2 py-1 border-bottom-1 surface-border">
                          <span className="font-mono text-900 truncate">{m.model_name}</span>
                          <span className="text-600 white-space-nowrap">
                            {m.count}× · {(m.duration_ms / 1000).toFixed(1)}s ·{' '}
                            {m.estimated_cost_eur !== null ? `${m.estimated_cost_eur.toFixed(4)} €` : 'unbekannt'}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
              <div className="col-12 md:col-6">
                <div className="border-1 surface-border border-round p-3 h-full">
                  <div className="text-xs font-bold uppercase text-700 mb-2">Zwecke / Skills</div>
                  {aiUsageData.by_purpose.length === 0 ? (
                    <div className="text-xs text-500">Keine Daten</div>
                  ) : (
                    <div className="flex flex-column gap-1 text-xs">
                      {aiUsageData.by_purpose.map((pu) => (
                        <div key={pu.purpose} className="flex justify-content-between gap-2 py-1 border-bottom-1 surface-border">
                          <span className="text-900 truncate">{pu.purpose}</span>
                          <span className="text-600 white-space-nowrap">
                            {pu.count}× · {(pu.duration_ms / 1000).toFixed(1)}s
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            </div>
          </div>
        ) : (
          <div className="py-4 text-center text-500 text-sm">Keine Daten verfügbar.</div>
        )}
      </Dialog>

      {/* Eingebetteter Drilldown-Dialog für KI-Läufe & Prompthistorie ohne Verlassen der Maske */}
      <Dialog
        header={
          aiDrilldown
            ? `${aiDrilldown.tab === 'runs' ? 'KI-Läufe' : 'Prompt- & Audit-Historie'} – ${aiDrilldown.projectName}`
            : ''
        }
        visible={Boolean(aiDrilldown)}
        onHide={() => setAiDrilldown(null)}
        style={{ width: '95vw', maxWidth: '1220px' }}
        maximizable
        dismissableMask
      >
        {aiDrilldown && (
          <AiStudioPage
            embeddedTab={aiDrilldown.tab}
            embeddedProjectId={aiDrilldown.projectId}
          />
        )}
      </Dialog>
    </div>
  );
};
