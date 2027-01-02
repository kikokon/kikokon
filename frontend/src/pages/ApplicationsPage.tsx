import React, { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Column } from 'primereact/column';
import { DataTable, DataTableExpandedRows } from 'primereact/datatable';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { InputText } from 'primereact/inputtext';
import RepoPathField, { repoPathError } from '../components/RepoPathField';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { Checkbox } from 'primereact/checkbox';
import { Tag } from 'primereact/tag';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import { ReleasePlanModal } from '../components/ReleasePlanModal';
import { EapBuildFields } from '../components/EapBuildFields';
import { ShortKeyField } from '../components/ShortKeyField';
import { StageDeployKindDialog } from '../components/StageDeployKindDialog';
import { PromoteNumberCheck } from '../components/PromoteNumberCheck';
import { PreviewSharesButton } from '../components/PreviewSharesButton';
import { StageDummyModeFields } from '../components/StageDummyModeFields';
import {
  formatDummyTaskNumbers,
  isProductionStage,
  resolveStageDummyPayload,
  stageDummyModeBadge,
} from '../utils/stageDummyMode';
import { buildRepairTask, repairBlockReason } from '../utils/applicationRepair';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { canDeployOrPromote, canManageWorkerCommands } from '../utils/permissions';
import type {
  Application,
  ApplicationCriticality,
  ApplicationDependenciesResponse,
  ApplicationDependency,
  ApplicationDependencyKind,
  ApplicationDependencyStatus,
  ApplicationLifecycleStatus,
  ApplicationLifecycleUsage,
  ApplicationServiceType,
  DesignGuide,
  DummyMode,
  DummyProfile,
  EapBuild,
  ImplementationTemplate,
  ImplementationTemplateSuggestion,
  InventoryMarkdownImportResult,
  ProjectRelease,
  ProjectStage,
  ReleaseKind,
  StageType,
} from '../types';
import {
  CRITICALITY_OPTIONS,
  criticalityLabel,
  criticalitySeverity,
  DEPENDENCY_KIND_OPTIONS,
  dependencyKindLabel,
  dependencyStatusLabel,
  DUMMY_PROFILE_OPTIONS,
  dummyProfileLabel,
  LIFECYCLE_OPTIONS,
  lifecycleLabel,
  lifecycleSeverity,
  originLabel,
  SERVICE_TYPE_OPTIONS,
  serviceTypeLabel,
} from '../utils/applications';
import { ApplicationDependencyMap } from '../components/ApplicationDependencyMap';
import { DesignGuidesPanel } from '../components/DesignGuidesPanel';
import { DesignMockupsGallery } from '../components/DesignMockupsGallery';
import { TargetPipelineStatus } from '../components/TargetPipelineStatus';
import { MainBuildStatusPanel } from '../components/MainBuildStatusPanel';
import SbomComponentsDialog from '../components/SbomComponentsDialog';
import { MobileTableSortBar, type MobileSortOption } from '../components/MobileTableSortBar';
import { lacksVersionNumber, promoteCheckKey, wasOnProd } from '../utils/releaseVersion';
import { normalizeSort, type SortOrderValue } from '../utils/tableSort';

const CATALOG_SORT_OPTIONS: MobileSortOption[] = [
  { label: 'Name', value: 'name' },
  { label: 'Typ', value: 'service_type' },
  { label: 'Lifecycle', value: 'lifecycle_status' },
  { label: 'Kritikalität', value: 'criticality' },
  { label: 'Herkunft', value: 'origin' },
  { label: 'Projekte', value: 'project_count' },
];

const STAGE_TYPE_OPTIONS: Array<{ label: string; value: StageType }> = [
  { label: 'Entwicklung (dev)', value: 'dev' },
  { label: 'Test / Staging', value: 'staging' },
  { label: 'Produktion', value: 'production' },
  { label: 'Benutzerdefiniert', value: 'custom' },
];

const RELEASE_KIND_OPTIONS: Array<{ label: string; value: ReleaseKind }> = [
  { label: 'Patch-Release (Wartung)', value: 'PATCH' },
  { label: 'Hotfix-Release (Störung)', value: 'HOTFIX' },
  { label: 'Feature-Release', value: 'FEATURE' },
];

function releaseKindLabel(kind?: string): string {
  if (kind === 'PATCH') return 'Patch';
  if (kind === 'HOTFIX') return 'Hotfix';
  return 'Feature';
}

function releaseKindSeverity(kind?: string): 'warning' | 'danger' | 'info' {
  if (kind === 'PATCH') return 'warning';
  if (kind === 'HOTFIX') return 'danger';
  return 'info';
}

function releaseStatusLabel(status: string): string {
  if (status === 'READY') return 'Bereit';
  if (status === 'DEPLOYED_TEST') return 'Auf Test';
  if (status === 'DEPLOYED_PROD') return 'Auf Prod';
  return 'Geplant';
}

export const ApplicationsPage: React.FC = () => {
  const notify = useNotify();
  const navigate = useNavigate();
  const [repairApp, setRepairApp] = useState<Application | null>(null);
  const [repairTitle, setRepairTitle] = useState('');
  const [repairDescription, setRepairDescription] = useState('');
  const [savingRepair, setSavingRepair] = useState(false);

  const openRepairDialog = (app: Application) => {
    setRepairApp(app);
    setRepairTitle('');
    setRepairDescription('');
  };

  const submitRepair = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!repairApp || !repairTitle.trim()) return;
    setSavingRepair(true);
    try {
      const task = await api.createTask(
        buildRepairTask(repairApp, { title: repairTitle, description: repairDescription })
      );
      notify.success(
        `${task.task_key || 'Task'} für ${repairApp.name} angelegt. Auf „In Arbeit“ ziehen, dann „KI-Umsetzung“.`
      );
      setRepairApp(null);
      navigate(`/tasks?task=${task.id}`);
    } catch (err: any) {
      notify.error(err?.message || 'Reparatur-Task konnte nicht angelegt werden.');
    } finally {
      setSavingRepair(false);
    }
  };

  const [applications, setApplications] = useState<Application[]>([]);
  const [loading, setLoading] = useState(false);
  const [filterType, setFilterType] = useState<string>('');
  const [filterLifecycle, setFilterLifecycle] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState<string>('');

  const [expandedRows, setExpandedRows] = useState<DataTableExpandedRows>({});
  const [catalogSortField, setCatalogSortField] = useState<string | undefined>(undefined);
  const [catalogSortOrder, setCatalogSortOrder] = useState<SortOrderValue>(0);
  const [dependencyMapOpen, setDependencyMapOpen] = useState(false);
  const [depsByAppId, setDepsByAppId] = useState<Record<string, ApplicationDependenciesResponse>>({});
  const [stagesByAppId, setStagesByAppId] = useState<Record<string, ProjectStage[]>>({});
  const [releasesByAppId, setReleasesByAppId] = useState<Record<string, ProjectRelease[]>>({});
  const [usageByAppId, setUsageByAppId] = useState<Record<string, ApplicationLifecycleUsage>>({});
  const [usageFilterByAppId, setUsageFilterByAppId] = useState<Record<string, { from: string; to: string }>>({});
  // TW-470: SBOM-Komponentenliste (Quelle: Anwendung selbst oder Hauptprojekt)
  const [sbomDialog, setSbomDialog] = useState<{ kind: 'project' | 'application'; id: string; name: string } | null>(null);
  const [depsLoadingId, setDepsLoadingId] = useState<string | null>(null);
  const [deployingStageId, setDeployingStageId] = useState<string | null>(null);
  const [deployingReleaseId, setDeployingReleaseId] = useState<string | null>(null);
  // Promote eines Entwurfs: fragt zuerst nach der Versionsnummer.
  const [promote, setPromote] = useState<{ app: Application; rel: ProjectRelease; stages: ProjectStage[] } | null>(null);
  const [withoutVersion, setWithoutVersion] = useState(false);
  const [versionChecked, setVersionChecked] = useState('');
  const [draftingReleaseId, setDraftingReleaseId] = useState<string | null>(null);
  const [selectedStageForRelease, setSelectedStageForRelease] = useState<Record<string, string>>({});

  // Dialog: Stage an Anwendung anlegen / bearbeiten
  const [stageDialogApp, setStageDialogApp] = useState<Application | null>(null);
  const [editingStage, setEditingStage] = useState<ProjectStage | null>(null);
  const [stageName, setStageName] = useState('');
  const [stageType, setStageType] = useState<StageType>('production');
  const [stageDummyMode, setStageDummyMode] = useState<DummyMode>('off');
  const [stageDummyTaskNumbers, setStageDummyTaskNumbers] = useState('');
  const [stageTargetUrl, setStageTargetUrl] = useState('');
  const [stageWebhookUrl, setStageWebhookUrl] = useState('');
  const [stageDockerImage, setStageDockerImage] = useState('');
  const [savingStage, setSavingStage] = useState(false);
  const [deployKindStage, setDeployKindStage] = useState<{ app: Application; stage: ProjectStage } | null>(null);

  // Dialog: Patch-/Anwendungs-Release anlegen
  const [releasePlan, setReleasePlan] = useState<{ app: Application; releaseId: string } | null>(null);
  const [releaseDialogApp, setReleaseDialogApp] = useState<Application | null>(null);
  const [releaseKind, setReleaseKind] = useState<ReleaseKind>('PATCH');
  const [releaseVersion, setReleaseVersion] = useState('');
  const [releaseTitle, setReleaseTitle] = useState('');
  const [releaseTargetDate, setReleaseTargetDate] = useState('');
  const [releaseNotesUser, setReleaseNotesUser] = useState('');
  const [savingRelease, setSavingRelease] = useState(false);

  // Ansicht: Katalog oder Design Guides & Umsetzungsvorlagen
  const [activeView, setActiveView] = useState<'catalog' | 'design' | 'mockups'>('catalog');
  const [designGuides, setDesignGuides] = useState<DesignGuide[]>([]);
  const [approvedTemplates, setApprovedTemplates] = useState<ImplementationTemplate[]>([]);

  // Dialog: Anwendung anlegen / bearbeiten
  const [appDialogOpen, setAppDialogOpen] = useState(false);
  const [editingApp, setEditingApp] = useState<Application | null>(null);
  const [formName, setFormName] = useState('');
  const [formShortKey, setFormShortKey] = useState('');
  const [formDescription, setFormDescription] = useState('');
  const [formServiceType, setFormServiceType] = useState<ApplicationServiceType>('APPLICATION');
  const [formLifecycle, setFormLifecycle] = useState<ApplicationLifecycleStatus>('IN_DEVELOPMENT');
  const [formCriticality, setFormCriticality] = useState<ApplicationCriticality>('MEDIUM');
  const [formDummyProfile, setFormDummyProfile] = useState<DummyProfile>('NONE');
  const [formSimulatorHaUrl, setFormSimulatorHaUrl] = useState('');
  const [formDesignGuideId, setFormDesignGuideId] = useState('');
  const [formTemplateId, setFormTemplateId] = useState('');
  const [templateSuggestions, setTemplateSuggestions] = useState<ImplementationTemplateSuggestion[]>([]);
  const [formBusinessOwner, setFormBusinessOwner] = useState('');
  const [formTechnicalOwner, setFormTechnicalOwner] = useState('');
  const [formGitUrl, setFormGitUrl] = useState('');
  const [formRepoPath, setFormRepoPath] = useState('');
  const [pathError, setPathError] = useState('');
  const [eapBuild, setEapBuild] = useState<EapBuild | null>(null);
  const [formHandbookUrl, setFormHandbookUrl] = useState('');
  const [formExternalId, setFormExternalId] = useState('');
  // TW-479: Freigabe für die öffentliche Roadmap (nur PO/ADMIN)
  const [formPublicRoadmap, setFormPublicRoadmap] = useState(false);
  const { currentUser } = useUser();
  const canSetPublicRoadmap = currentUser.role === 'PRODUCT_OWNER' || currentUser.role === 'ADMIN';
  const allowWorkerCommands = canManageWorkerCommands(currentUser.role);
  const [savingApp, setSavingApp] = useState(false);

  // Dialog: Abhängigkeit hinzufügen
  const [depDialogOpen, setDepDialogOpen] = useState(false);
  const [depSourceId, setDepSourceId] = useState<string>('');
  const [depTargetId, setDepTargetId] = useState<string>('');
  const [depKind, setDepKind] = useState<ApplicationDependencyKind>('USES');
  const [depEmbeddedVersion, setDepEmbeddedVersion] = useState('');
  const [depDescription, setDepDescription] = useState('');
  const [depStatus, setDepStatus] = useState<ApplicationDependencyStatus>('CONFIRMED');
  const [savingDep, setSavingDep] = useState(false);

  // Dialog: Inventar-Markdown importieren (INVENTAR.md)
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  const [importMarkdown, setImportMarkdown] = useState('');
  const [importPreview, setImportPreview] = useState<InventoryMarkdownImportResult | null>(null);
  const [importing, setImporting] = useState(false);
  const [syncingForgejoInv, setSyncingForgejoInv] = useState(false);

  const loadApplications = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getApplications({
        service_type: filterType || undefined,
        lifecycle_status: filterLifecycle || undefined,
        q: searchQuery.trim() || undefined,
      });
      setApplications(data);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Anwendungskatalog konnte nicht geladen werden.';
      notify.error(msg, 'Anwendungen');
    } finally {
      setLoading(false);
    }
  }, [filterType, filterLifecycle, searchQuery, notify]);

  useEffect(() => {
    void loadApplications();
  }, [loadApplications]);

  const loadDesignCatalog = useCallback(async () => {
    try {
      const [guides, templates] = await Promise.all([
        api.getDesignGuides ? api.getDesignGuides() : Promise.resolve([]),
        api.getImplementationTemplates
          ? api.getImplementationTemplates({ status: 'APPROVED' })
          : Promise.resolve([]),
      ]);
      setDesignGuides(guides);
      setApprovedTemplates(templates);
    } catch {
      // Katalog-Dropdowns sind optional; bei Fehler bleiben Auswahlen leer
    }
  }, []);

  useEffect(() => {
    void loadDesignCatalog();
  }, [loadDesignCatalog]);

  useEffect(() => {
    if (!appDialogOpen || !api.suggestImplementationTemplates) {
      setTemplateSuggestions([]);
      return;
    }
    let cancelled = false;
    api
      .suggestImplementationTemplates({
        design_guide_id: formDesignGuideId || null,
        dummy_profile: formDummyProfile,
      })
      .then((res) => {
        if (!cancelled) setTemplateSuggestions(res || []);
      })
      .catch(() => {
        if (!cancelled) setTemplateSuggestions([]);
      });
    return () => {
      cancelled = true;
    };
  }, [appDialogOpen, formDesignGuideId, formDummyProfile]);

  const loadDependenciesFor = useCallback(
    async (applicationId: string) => {
      try {
        const res = await api.getApplicationDependencies(applicationId);
        setDepsByAppId((prev) => ({ ...prev, [applicationId]: res }));
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Abhängigkeiten konnten nicht geladen werden.';
        notify.error(msg, 'Abhängigkeiten');
      }
    },
    [notify]
  );

  const loadUsageFor = useCallback(
    async (applicationId: string, range?: { from?: string; to?: string }) => {
      try {
        const res = await api.getApplicationUsage(applicationId, {
          from: range?.from || undefined,
          to: range?.to || undefined,
        });
        setUsageByAppId((prev) => ({ ...prev, [applicationId]: res }));
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Lebenszyklus-Statistiken konnten nicht geladen werden.';
        notify.error(msg, 'Statistiken');
      }
    },
    [notify]
  );

  const loadDetailFor = useCallback(
    async (applicationId: string) => {
      setDepsLoadingId(applicationId);
      try {
        const [depsRes, stagesRes, releasesRes, usageRes] = await Promise.allSettled([
          api.getApplicationDependencies(applicationId),
          api.getApplicationStages(applicationId),
          api.getApplicationReleases(applicationId),
          api.getApplicationUsage(applicationId),
        ]);
        if (depsRes.status === 'fulfilled') {
          setDepsByAppId((prev) => ({ ...prev, [applicationId]: depsRes.value }));
        }
        if (stagesRes.status === 'fulfilled') {
          setStagesByAppId((prev) => ({ ...prev, [applicationId]: stagesRes.value }));
        }
        if (releasesRes.status === 'fulfilled') {
          setReleasesByAppId((prev) => ({ ...prev, [applicationId]: releasesRes.value }));
        }
        if (usageRes.status === 'fulfilled') {
          setUsageByAppId((prev) => ({ ...prev, [applicationId]: usageRes.value }));
        }
      } finally {
        setDepsLoadingId(null);
      }
    },
    []
  );

  // Kurzlink auf eine Anwendung oder eines ihrer Releases
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedAppId = searchParams.get('application');
  const linkedReleaseId = searchParams.get('release');
  useEffect(() => {
    if (!linkedAppId) return;
    let active = true;
    api.getApplication(linkedAppId)
      .then((app) => {
        if (!active) return;
        setSearchQuery(app.name);
        setExpandedRows({ [app.id]: true });
        void loadDetailFor(app.id);
        if (linkedReleaseId) setReleasePlan({ app, releaseId: linkedReleaseId });
        setSearchParams({}, { replace: true });
      })
      .catch(() => { if (active) notify.error('Die Anwendung aus dem Link konnte nicht geladen werden.'); });
    return () => { active = false; };
  }, [linkedAppId, linkedReleaseId, loadDetailFor, notify, setSearchParams]);

  const openCreateAppDialog = () => {
    setEditingApp(null);
    setFormName('');
    setFormShortKey('');
    setFormDescription('');
    setFormServiceType('APPLICATION');
    setFormLifecycle('IN_DEVELOPMENT');
    setFormCriticality('MEDIUM');
    setFormDummyProfile('NONE');
    setFormSimulatorHaUrl('');
    setFormDesignGuideId('');
    setFormTemplateId('');
    setFormBusinessOwner('');
    setFormTechnicalOwner('');
    setFormGitUrl('');
    setFormRepoPath('');
    setPathError('');
    setEapBuild(null);
    setFormHandbookUrl('');
    setFormExternalId('');
    setFormPublicRoadmap(false);
    setAppDialogOpen(true);
  };

  const openEditAppDialog = (app: Application) => {
    setEditingApp(app);
    setFormName(app.name);
    setFormShortKey(app.short_key || '');
    setFormDescription(app.description || '');
    setFormServiceType(app.service_type);
    setFormLifecycle(app.lifecycle_status);
    setFormCriticality(app.criticality);
    setFormDummyProfile(app.dummy_profile || 'NONE');
    setFormSimulatorHaUrl(app.simulator_ha_url || '');
    setFormDesignGuideId(app.design_guide_id || '');
    setFormTemplateId(app.implementation_template_id || '');
    setFormBusinessOwner(app.business_owner || '');
    setFormTechnicalOwner(app.technical_owner || '');
    setFormGitUrl(app.git_url || '');
    setFormRepoPath(app.repo_path || '');
    setPathError('');
    setEapBuild(app.eap_build ?? null);
    setFormHandbookUrl(app.handbook_url || '');
    setFormExternalId(app.external_id || '');
    setFormPublicRoadmap(!!app.public_roadmap);
    setAppDialogOpen(true);
  };

  const handleSaveApplication = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formName.trim()) {
      notify.warn('Bitte einen Namen für die Anwendung eingeben.', 'Pflichtfeld');
      return;
    }
    setSavingApp(true);
    try {
      const payload = {
        name: formName.trim(),
        short_key: formShortKey.trim(),
        description: formDescription.trim(),
        ...(allowWorkerCommands
          ? {
              dummy_profile: formDummyProfile,
              simulator_ha_url: formDummyProfile === 'DEVICE_SIM' ? formSimulatorHaUrl.trim() : '',
              eap_build: eapBuild,
            }
          : {}),
        design_guide_id: formDesignGuideId || null,
        implementation_template_id: formTemplateId || null,
        service_type: formServiceType,
        lifecycle_status: formLifecycle,
        criticality: formCriticality,
        business_owner: formBusinessOwner.trim(),
        technical_owner: formTechnicalOwner.trim(),
        git_url: formGitUrl.trim(),
        repo_path: formRepoPath.trim(),
        handbook_url: formHandbookUrl.trim(),
        external_id: formExternalId.trim(),
      };
      if (editingApp) {
        await api.updateApplication(editingApp.id, payload);
        if (canSetPublicRoadmap && formPublicRoadmap !== !!editingApp.public_roadmap) {
          await api.setApplicationPublicRoadmap(editingApp.id, formPublicRoadmap);
        }
        notify.success(`Anwendung „${payload.name}“ aktualisiert.`, 'Gespeichert');
      } else {
        const created = await api.createApplication(payload);
        if (canSetPublicRoadmap && formPublicRoadmap) await api.setApplicationPublicRoadmap(created.id, true);
        notify.success(`Anwendung „${payload.name}“ im Katalog angelegt.`, 'Angelegt');
      }
      setAppDialogOpen(false);
      await loadApplications();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Speichern fehlgeschlagen.';
      const invalid = repoPathError(err);
      setPathError(invalid);
      if (!invalid) notify.error(msg, 'Anwendung nicht gespeichert');
    } finally {
      setSavingApp(false);
    }
  };

  const openCreateDependencyDialog = (preselectedSourceId = '') => {
    setDepSourceId(preselectedSourceId || applications[0]?.id || '');
    const defaultTarget = applications.find((a) => a.id !== preselectedSourceId)?.id || '';
    setDepTargetId(defaultTarget);
    setDepKind('USES');
    setDepEmbeddedVersion('');
    setDepDescription('');
    setDepStatus('CONFIRMED');
    setDepDialogOpen(true);
  };

  const handleSaveDependency = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!depSourceId || !depTargetId) {
      notify.warn('Bitte Quelle und Ziel auswählen.', 'Pflichtfeld');
      return;
    }
    setSavingDep(true);
    try {
      await api.createApplicationDependency({
        source_id: depSourceId,
        target_id: depTargetId,
        kind: depKind,
        embedded_version: depKind === 'EMBEDS' ? depEmbeddedVersion.trim() : '',
        description: depDescription.trim(),
        status: depStatus,
      });
      notify.success('Abhängigkeit gespeichert.', 'Abhängigkeiten');
      setDepDialogOpen(false);
      if (expandedRows[depSourceId]) {
        await loadDependenciesFor(depSourceId);
      }
      if (expandedRows[depTargetId]) {
        await loadDependenciesFor(depTargetId);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Abhängigkeit konnte nicht angelegt werden.';
      notify.error(msg, 'Fehler');
    } finally {
      setSavingDep(false);
    }
  };

  const handleDependencyStatusChange = async (
    dep: ApplicationDependency,
    nextStatus: ApplicationDependencyStatus
  ) => {
    try {
      await api.setApplicationDependencyStatus(dep.id, nextStatus);
      notify.success(
        nextStatus === 'CONFIRMED' ? 'Abhängigkeit bestätigt.' : 'Abhängigkeit verworfen.',
        'Status geändert'
      );
      if (expandedRows[dep.source_id]) {
        await loadDependenciesFor(dep.source_id);
      }
      if (expandedRows[dep.target_id]) {
        await loadDependenciesFor(dep.target_id);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Status konnte nicht geändert werden.';
      notify.error(msg, 'Fehler');
    }
  };

  const handleMarkdownFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      setImportMarkdown(String(reader.result || ''));
      setImportPreview(null);
    };
    reader.readAsText(file);
  };

  const handleRunInventoryImport = async (dryRun: boolean) => {
    if (!importMarkdown.trim()) {
      notify.warn('Bitte zuerst Markdown-Inhalt einfügen oder eine Datei auswählen.', 'Inventar-Import');
      return;
    }
    setImporting(true);
    try {
      const res = await api.importInventoryMarkdown(importMarkdown, dryRun);
      setImportPreview(res);
      if (!dryRun) {
        notify.success(
          `Importiert: ${res.created} neu, ${res.updated} abgeglichen, ${res.dependencies} neue Abhängigkeiten.`,
          'Inventar übernommen'
        );
        setImportDialogOpen(false);
        setImportMarkdown('');
        setImportPreview(null);
        await loadApplications();
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Inventar-Import fehlgeschlagen.';
      notify.error(msg, 'Inventar-Import');
    } finally {
      setImporting(false);
    }
  };

  const handleSyncForgejoInventory = async () => {
    setSyncingForgejoInv(true);
    try {
      const res = await api.syncForgejoInventory({ dry_run: false });
      notify.success(
        `Aus Forgejo synchronisiert (${res.source_file}): ${res.created} neu, ${res.updated} abgeglichen, ${res.dependencies} neue Abhängigkeiten.`,
        'Inventar-Sync'
      );
      await loadApplications();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Forgejo-Inventar-Sync fehlgeschlagen.';
      notify.error(msg, 'Inventar-Sync');
    } finally {
      setSyncingForgejoInv(false);
    }
  };

  const openCreateStageDialog = (app: Application) => {
    setStageDialogApp(app);
    setEditingStage(null);
    setStageName('');
    setStageType('production');
    setStageDummyMode('off');
    setStageDummyTaskNumbers('');
    setStageTargetUrl('');
    setStageWebhookUrl('');
    setStageDockerImage('');
  };

  const openEditStageDialog = (app: Application, stage: ProjectStage) => {
    const isProd = isProductionStage(stage);
    setStageDialogApp(app);
    setEditingStage(stage);
    setStageName(stage.name);
    setStageType(stage.stage_type);
    setStageDummyMode(isProd ? 'off' : stage.dummy_mode ?? 'off');
    setStageDummyTaskNumbers(isProd ? '' : formatDummyTaskNumbers(stage.dummy_task_numbers));
    setStageTargetUrl(stage.target_url || '');
    setStageWebhookUrl(stage.portainer_webhook_url || '');
    setStageDockerImage(stage.docker_image || '');
  };

  const handleSaveStage = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!stageDialogApp) return;
    if (!stageName.trim()) {
      notify.warn('Bitte einen Stage-Namen eingeben.', 'Pflichtfeld');
      return;
    }
    const dummyPayload = resolveStageDummyPayload({
      stageType,
      role: editingStage?.role,
      dummyMode: stageDummyMode,
      taskNumbersInput: stageDummyTaskNumbers,
    });
    if (!dummyPayload.ok) {
      notify.warn(dummyPayload.message, 'Klick-Dummy');
      return;
    }
    setSavingStage(true);
    try {
      const existingStages = stagesByAppId[stageDialogApp.id] || [];
      const payload = {
        name: stageName.trim(),
        stage_type: stageType,
        dummy_mode: dummyPayload.dummy_mode,
        dummy_task_numbers: dummyPayload.dummy_task_numbers,
        target_url: stageTargetUrl.trim(),
        portainer_webhook_url: stageWebhookUrl.trim(),
        docker_image: stageDockerImage.trim(),
        is_active: editingStage ? editingStage.is_active : true,
        order: editingStage ? editingStage.order : existingStages.length + 1,
      };
      if (editingStage) {
        await api.updateApplicationStage(stageDialogApp.id, editingStage.id, payload);
        notify.success(`Stage „${stageName.trim()}“ gespeichert.`, 'Stages');
      } else {
        await api.createApplicationStage(stageDialogApp.id, payload);
        notify.success(`Stage „${stageName.trim()}“ angelegt.`, 'Stages');
      }
      const updated = await api.getApplicationStages(stageDialogApp.id);
      setStagesByAppId((prev) => ({ ...prev, [stageDialogApp.id]: updated }));
      setStageDialogApp(null);
      setEditingStage(null);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Stage konnte nicht gespeichert werden.';
      notify.error(msg, 'Stages');
    } finally {
      setSavingStage(false);
    }
  };

  const handleDeployStage = async (app: Application, stage: ProjectStage) => {
    setDeployingStageId(stage.id);
    try {
      const res = await api.deployApplicationStage(app.id, stage.id);
      if (res.success) {
        notify.success(res.message, `Deploy: ${stage.name}`);
      } else {
        notify.warn(res.message, `Deploy: ${stage.name}`);
      }
      const updated = await api.getApplicationStages(app.id);
      setStagesByAppId((prev) => ({ ...prev, [app.id]: updated }));
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Deploy fehlgeschlagen.';
      notify.error(msg, `Deploy: ${stage.name}`);
    } finally {
      setDeployingStageId(null);
    }
  };

  const openCreateReleaseDialog = (app: Application, defaultKind: ReleaseKind = 'PATCH') => {
    setReleaseDialogApp(app);
    setReleaseKind(defaultKind);
    setReleaseVersion('');
    setReleaseTitle('');
    setReleaseTargetDate('');
    setReleaseNotesUser('');
  };

  const handleSaveRelease = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!releaseDialogApp) return;
    if (!releaseTitle.trim()) {
      notify.warn('Bitte einen Titel für das Release eingeben.', 'Pflichtfeld');
      return;
    }
    setSavingRelease(true);
    try {
      const created = await api.createApplicationRelease(releaseDialogApp.id, {
        version: releaseVersion.trim(),
        title: releaseTitle.trim(),
        release_kind: releaseKind,
        target_date: releaseTargetDate || null,
        project_id: null,
        release_notes_user: releaseNotesUser.trim(),
      });
      notify.success(
        `${releaseKindLabel(created.release_kind)}-Release „${created.version}“ angelegt.`,
        'Releases'
      );
      const appId = releaseDialogApp.id;
      setReleaseDialogApp(null);
      const [updatedReleases, updatedUsage] = await Promise.allSettled([
        api.getApplicationReleases(appId),
        api.getApplicationUsage(appId),
      ]);
      if (updatedReleases.status === 'fulfilled') {
        setReleasesByAppId((prev) => ({ ...prev, [appId]: updatedReleases.value }));
      }
      if (updatedUsage.status === 'fulfilled') {
        setUsageByAppId((prev) => ({ ...prev, [appId]: updatedUsage.value }));
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Release konnte nicht angelegt werden.';
      notify.error(msg, 'Releases');
    } finally {
      setSavingRelease(false);
    }
  };

  const handleGenerateReleaseNotes = async (app: Application, rel: ProjectRelease) => {
    setDraftingReleaseId(rel.id);
    try {
      const updated = await api.generateApplicationReleaseNotesDraft(app.id, rel.id);
      setReleasesByAppId((prev) => ({
        ...prev,
        [app.id]: (prev[app.id] || []).map((r) => (r.id === rel.id ? updated : r)),
      }));
      notify.success(`Änderungsbericht für ${rel.version} aktualisiert.`, 'Release-Notes');
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Änderungsbericht konnte nicht erzeugt werden.';
      notify.error(msg, 'Release-Notes');
    } finally {
      setDraftingReleaseId(null);
    }
  };

  const handleDeployRelease = async (app: Application, rel: ProjectRelease, stages: ProjectStage[], confirmed = false) => {
    const targetStageId = selectedStageForRelease[rel.id] || stages[0]?.id || '';
    if (!targetStageId) {
      notify.warn('Bitte zuerst eine Ziel-Stage für diese Anwendung anlegen.', 'Release-Deploy');
      return;
    }
    const isProd = stages.find((stage) => stage.id === targetStageId)?.role === 'PROD';
    // Vor dem ersten Promote auf Prod: fehlende Nummer vergeben, abweichende Version im Code nennen.
    if (isProd && !(lacksVersionNumber(rel.version) ? wasOnProd(rel) : rel.deployed_prod_at) && !confirmed) {
      setWithoutVersion(false);
      setPromote({ app, rel, stages });
      return;
    }
    setDeployingReleaseId(rel.id);
    try {
      const res = confirmed && lacksVersionNumber(rel.version)
        ? await api.deployApplicationRelease(app.id, rel.id, targetStageId, false, { withoutVersion: true })
        : await api.deployApplicationRelease(app.id, rel.id, targetStageId, false);
      if (res.success) {
        notify.success(res.message, `Release ${rel.version}`);
      } else {
        notify.warn(res.message, `Release ${rel.version}`);
      }
      const [updatedReleases, updatedStages] = await Promise.allSettled([
        api.getApplicationReleases(app.id),
        api.getApplicationStages(app.id),
      ]);
      if (updatedReleases.status === 'fulfilled') {
        setReleasesByAppId((prev) => ({ ...prev, [app.id]: updatedReleases.value }));
      }
      if (updatedStages.status === 'fulfilled') {
        setStagesByAppId((prev) => ({ ...prev, [app.id]: updatedStages.value }));
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Release-Deploy fehlgeschlagen.';
      notify.error(msg, `Release ${rel.version}`);
    } finally {
      setDeployingReleaseId(null);
    }
  };

  const renderDependencyRow = (dep: ApplicationDependency, direction: 'OUT' | 'IN') => {
    const peerName = direction === 'OUT' ? dep.target_name : dep.source_name;
    const isProposed = dep.status === 'PROPOSED';
    return (
      <div
        key={dep.id}
        className="p-2 border-round surface-0 flex flex-wrap align-items-center justify-content-between gap-2 text-xs"
        style={{
          border: isProposed ? '1px dashed #d97706' : '1px solid var(--surface-border)',
        }}
      >
        <div className="flex flex-wrap align-items-center gap-2">
          <span className="text-600">
            {direction === 'OUT' ? `→ ${dependencyKindLabel(dep.kind)}:` : `← wird genutzt (${dependencyKindLabel(dep.kind)}) von:`}
          </span>
          <strong className="text-900">{peerName}</strong>
          {dep.embedded_version && (
            <Tag value={`Version ${dep.embedded_version}`} severity="info" className="font-mono text-xs" />
          )}
          <Tag
            value={dependencyStatusLabel(dep.status)}
            severity={
              dep.status === 'CONFIRMED' ? 'success' : dep.status === 'PROPOSED' ? 'warning' : 'secondary'
            }
            className="text-xs"
          />
          {dep.description && <span className="text-600">({dep.description})</span>}
        </div>

        {isProposed && (
          <div className="flex gap-1">
            <Button
              type="button"
              size="small"
              severity="success"
              outlined
              icon="pi pi-check"
              label="Bestätigen"
              onClick={() => void handleDependencyStatusChange(dep, 'CONFIRMED')}
            />
            <Button
              type="button"
              size="small"
              severity="danger"
              text
              icon="pi pi-times"
              label="Verwerfen"
              onClick={() => void handleDependencyStatusChange(dep, 'REJECTED')}
            />
          </div>
        )}
      </div>
    );
  };

  const rowExpansionTemplate = (app: Application) => {
    const deps = depsByAppId[app.id];
    const stages = stagesByAppId[app.id] || [];
    const releases = releasesByAppId[app.id] || [];
    const usage = usageByAppId[app.id];
    const usageFilter = usageFilterByAppId[app.id] || { from: '', to: '' };
    const isLoadingDeps = depsLoadingId === app.id;
    const embeddedBy = (deps?.incoming || []).filter((d) => d.kind === 'EMBEDS');
    const embeddedModules = (deps?.outgoing || []).filter((d) => d.kind === 'EMBEDS');

    return (
      <div className="p-3 surface-50 border-round flex flex-column gap-3">
        {/* Kopfzeile: Beschreibung, Repository & Handbuch */}
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <div className="text-xs text-700 flex flex-wrap gap-3">
            {app.description && <span>{app.description}</span>}
            {app.dummy_profile && app.dummy_profile !== 'NONE' && (
              <span>
                <strong>Klick-Dummy:</strong> {dummyProfileLabel(app.dummy_profile)}
              </span>
            )}
            {app.dummy_profile === 'DEVICE_SIM' && app.simulator_ha_url && (
              <span>
                <strong>HA-Testinstanz:</strong> <code className="font-mono" style={{ overflowWrap: 'anywhere' }}>{app.simulator_ha_url}</code>
              </span>
            )}
            {app.design_guide_name && (
              <span>
                <strong>Design Guide:</strong> {app.design_guide_name}
              </span>
            )}
            {app.implementation_template_name && (
              <span>
                <strong>Vorlage:</strong> {app.implementation_template_name}
              </span>
            )}
            {app.git_url && (
              <span>
                <strong>Git:</strong> <code className="font-mono" style={{ overflowWrap: 'anywhere' }}>{app.git_url}</code>
              </span>
            )}
            {app.eap_build && (
              <div>
                <strong>Bestand EAP</strong> · {app.eap_build.tool} · Java {app.eap_build.java} ·{' '}
                {app.eap_build.server.toUpperCase()} {app.eap_build.version}
                {app.eap_build.server === 'wildfly' && ' (Risiko gegenüber EAP)'}
              </div>
            )}
            {app.repo_path && (
              <span>
                <strong>Repo-Pfad:</strong> <code className="font-mono" style={{ overflowWrap: 'anywhere' }}>{app.repo_path}</code>
              </span>
            )}
            {app.handbook_url && (
              <a href={app.handbook_url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary font-semibold">
                Betriebshandbuch ↗
              </a>
            )}
          </div>
          <Button
            type="button"
            size="small"
            outlined
            icon="pi pi-share-alt"
            label="Abhängigkeit hinzufügen"
            onClick={() => openCreateDependencyDialog(app.id)}
          />
        </div>

        {/* CI-Status dieser Anwendung: letzter Build & Erfolgsquote */}
        <TargetPipelineStatus applicationId={app.id} />

        {/* Modul-Einbindungen (wiederverwendbare Module & einbindende Anwendungen) */}
        {app.service_type === 'MODULE' && embeddedBy.length > 0 && (
          <div className="p-2 border-round bg-purple-50 border-1 border-purple-200 text-xs flex flex-column gap-1">
            <strong className="text-purple-900">Wird als Modul eingebunden von:</strong>
            <div className="flex flex-wrap gap-1">
              {embeddedBy.map((d) => (
                <Tag
                  key={d.id}
                  value={`${d.source_name}${d.embedded_version ? ` (${d.embedded_version})` : ''}`}
                  severity="info"
                  className="text-xs font-mono"
                />
              ))}
            </div>
          </div>
        )}

        {embeddedModules.length > 0 && (
          <div className="p-2 border-round bg-blue-50 border-1 border-blue-200 text-xs flex flex-column gap-1">
            <strong className="text-blue-900">Eingebundene Module:</strong>
            <div className="flex flex-wrap gap-1">
              {embeddedModules.map((d) => (
                <Tag
                  key={d.id}
                  value={`${d.target_name}${d.embedded_version ? ` (${d.embedded_version})` : ''}`}
                  severity="info"
                  className="text-xs font-mono"
                />
              ))}
            </div>
          </div>
        )}

        {/* Stages & Releases (inkl. Patch-Releases ohne Projekt) */}
        <div className="grid">
          <div className="col-12 lg:col-5">
            <div className="p-2.5 border-round surface-0 border-1 surface-border flex flex-column gap-2 h-full">
              <div className="flex align-items-center justify-content-between gap-2">
                <span className="text-xs font-bold uppercase text-700">
                  Stages ({stages.length})
                </span>
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-plus"
                  label="Stage anlegen"
                  onClick={() => openCreateStageDialog(app)}
                />
              </div>

              {stages.length === 0 ? (
                <span className="text-xs text-500">Noch keine Deployment-Stages hinterlegt.</span>
              ) : (
                <div className="flex flex-column gap-1.5">
                  {stages.map((st) => {
                    const dummyBadge = stageDummyModeBadge(st);
                    return (
                    <div
                      key={st.id}
                      className="p-2 border-round surface-50 border-1 surface-border flex flex-wrap align-items-center justify-content-between gap-2 text-xs"
                    >
                      <div className="flex flex-wrap align-items-center gap-2">
                        <strong className="text-900">{st.name}</strong>
                        <Tag value={st.stage_type} severity="secondary" className="text-xs font-mono" />
                        {st.current_release_version && (
                          <Tag value={st.current_release_version} severity="success" className="text-xs font-mono" />
                        )}
                        {st.deploy_kind === 'apex' && <Tag value="APEX" severity="info" className="text-xs" />}
                        {st.deploy_kind === 'container' && <Tag value="Container" severity="info" className="text-xs" />}
                        {dummyBadge && <Tag value={dummyBadge.label} severity={dummyBadge.severity} className="text-xs" />}
                        {st.target_url && (
                          <a href={st.target_url} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-primary">
                            {st.target_url}
                          </a>
                        )}
                      </div>
                      <div className="flex gap-1">
                      {st.dummy_mode === 'all' && !isProductionStage(st) && (
                        <PreviewSharesButton kind="stage" targetId={st.id} canCreate={Boolean(st.is_active && st.target_url)} />
                      )}
                      <Button
                        type="button"
                        size="small"
                        text
                        icon="pi pi-pencil"
                        aria-label={`Stage ${st.name} bearbeiten`}
                        tooltip="Stage & Dummy-Modus bearbeiten"
                        tooltipOptions={{ position: 'top' }}
                        onClick={() => openEditStageDialog(app, st)}
                      />
                      <Button
                        type="button"
                        size="small"
                        text
                        icon="pi pi-database"
                        aria-label={`Deploy-Art der Stage ${st.name}`}
                        tooltip="Deploy-Art & APEX-Zugang"
                        tooltipOptions={{ position: 'top' }}
                        onClick={() => setDeployKindStage({ app, stage: st })}
                      />
                      {canDeployOrPromote(currentUser.role) && (
                        <Button
                          type="button"
                          size="small"
                          outlined
                          icon="pi pi-cloud-upload"
                          label="Deploy"
                          loading={deployingStageId === st.id}
                          aria-label={`Stage ${st.name} deployen`}
                          onClick={() => void handleDeployStage(app, st)}
                        />
                      )}
                      </div>
                      {(st.stage_type === 'staging' || st.role === 'TEST') && (
                        <div className="w-full">
                          <MainBuildStatusPanel applicationId={app.id} compact />
                        </div>
                      )}
                    </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          <div className="col-12 lg:col-7">
            <div className="p-2.5 border-round surface-0 border-1 surface-border flex flex-column gap-2 h-full">
              <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                <span className="text-xs font-bold uppercase text-700">
                  Releases & Patch-Releases ({releases.length})
                </span>
                <Button
                  type="button"
                  size="small"
                  outlined
                  icon="pi pi-tag"
                  label="Patch-Release anlegen"
                  onClick={() => openCreateReleaseDialog(app, 'PATCH')}
                />
              </div>

              {releases.length === 0 ? (
                <span className="text-xs text-500">
                  Noch keine Releases hinterlegt. Wartungs- und Security-Updates können direkt als Patch-Release ohne Projekt angelegt werden.
                </span>
              ) : (
                <div className="flex flex-column gap-1.5">
                  {releases.map((rel) => (
                    <div
                      key={rel.id}
                      className="p-2 border-round surface-50 border-1 surface-border flex flex-column gap-1.5 text-xs"
                    >
                      <div className="flex flex-wrap align-items-center justify-content-between gap-2">
                        <div className="flex flex-wrap align-items-center gap-2">
                          <span className="font-mono font-bold text-900">{rel.version}</span>
                          <span className="font-semibold text-800">{rel.title}</span>
                          <Tag
                            value={releaseKindLabel(rel.release_kind)}
                            severity={releaseKindSeverity(rel.release_kind)}
                            className="text-xs"
                          />
                          <Tag value={releaseStatusLabel(rel.status)} severity="secondary" className="text-xs" />
                          {!rel.project_id && (
                            <span className="text-500 italic">(direkt an Anwendung)</span>
                          )}
                        </div>

                        <div className="flex flex-wrap align-items-center gap-1">
                          <Button type="button" size="small" outlined icon="pi pi-box"
                            label="Releaseplan" aria-label={`Releaseplan ${rel.version} · ${rel.title}`}
                            onClick={() => setReleasePlan({ app, releaseId: rel.id })} />
                          <Button
                            type="button"
                            size="small"
                            text
                            icon="pi pi-file-edit"
                            label="Änderungsbericht"
                            loading={draftingReleaseId === rel.id}
                            onClick={() => void handleGenerateReleaseNotes(app, rel)}
                          />
                          {stages.length > 0 && canDeployOrPromote(currentUser.role) && (
                            <>
                              <Dropdown
                                value={selectedStageForRelease[rel.id] || stages[0].id}
                                options={stages.map((s) => ({ label: s.name, value: s.id }))}
                                onChange={(e) =>
                                  setSelectedStageForRelease((prev) => ({ ...prev, [rel.id]: e.value }))
                                }
                                className="p-inputtext-sm"
                                style={{ minWidth: '130px' }}
                              />
                              <Button
                                type="button"
                                size="small"
                                outlined
                                icon="pi pi-send"
                                label="Ausrollen"
                                loading={deployingReleaseId === rel.id}
                                onClick={() => void handleDeployRelease(app, rel, stages)}
                              />
                            </>
                          )}
                        </div>
                      </div>
                      {rel.release_notes_user && (
                        <div className="text-600 white-space-pre-line border-top-1 surface-border pt-1">
                          {rel.release_notes_user}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Lebenszyklus-Statistiken (Task 11b) */}
        {usage && (
          <div className="p-2.5 border-round surface-0 border-1 surface-border flex flex-column gap-2">
            <div className="flex flex-wrap align-items-center justify-content-between gap-2">
              <span className="text-xs font-bold uppercase text-700">
                Lebenszyklus-Statistiken (Projekte, Threads & Patch-Releases)
              </span>
              <div className="flex flex-wrap align-items-center gap-1.5 text-xs">
                <InputText
                  type="date"
                  value={usageFilter.from}
                  aria-label="Zeitraum von"
                  onChange={(e) =>
                    setUsageFilterByAppId((prev) => ({
                      ...prev,
                      [app.id]: { ...usageFilter, from: e.target.value },
                    }))
                  }
                  className="p-inputtext-sm"
                />
                <span className="text-500">–</span>
                <InputText
                  type="date"
                  value={usageFilter.to}
                  aria-label="Zeitraum bis"
                  onChange={(e) =>
                    setUsageFilterByAppId((prev) => ({
                      ...prev,
                      [app.id]: { ...usageFilter, to: e.target.value },
                    }))
                  }
                  className="p-inputtext-sm"
                />
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-refresh"
                  label="Filtern"
                  onClick={() => void loadUsageFor(app.id, usageFilter)}
                />
              </div>
            </div>

            <div className="grid text-xs">
              <div className="col-6 md:col-2">
                <div className="p-2 border-round surface-50">
                  <div className="text-500">KI-Tokens</div>
                  <div className="font-bold text-900 font-mono">
                    {usage.total_tokens !== null ? usage.total_tokens.toLocaleString('de-DE') : 'unbekannt'}
                  </div>
                  <div className="text-500">
                    {usage.total_prompts} Prompts · {usage.total_runs} Läufe
                  </div>
                </div>
              </div>
              <div className="col-6 md:col-2">
                <div className="p-2 border-round surface-50">
                  <div className="text-500">KI-Kosten (geschätzt)</div>
                  <div className="font-bold text-900 font-mono">
                    {usage.estimated_cost_eur !== null ? `${usage.estimated_cost_eur.toFixed(2)} €` : 'unbekannt'}
                  </div>
                  <div className="text-500">{usage.total_tasks_with_ai} KI-Tasks</div>
                </div>
              </div>
              <div className="col-6 md:col-2">
                <div className="p-2 border-round surface-50">
                  <div className="text-500">Story Points</div>
                  <div className="font-bold text-900 font-mono">
                    {usage.completed_story_points} / {usage.total_story_points} SP
                  </div>
                  <div className="text-500">Erledigt / Gesamt</div>
                </div>
              </div>
              <div className="col-6 md:col-2">
                <div className="p-2 border-round surface-50">
                  <div className="text-500">Releases</div>
                  <div className="font-bold text-900 font-mono">{usage.releases_count}</div>
                  <div className="text-500">{usage.patch_releases_count} Patch/Hotfix</div>
                </div>
              </div>
              <div className="col-6 md:col-2">
                <div className="p-2 border-round surface-50">
                  <div className="text-500">Tests & Coverage</div>
                  <div className="font-bold text-900 font-mono">
                    {typeof usage.backend_coverage_percent === 'number'
                      ? `${usage.backend_coverage_percent.toFixed(1)} %`
                      : '–'}
                  </div>
                  <div className="text-500">
                    BE {usage.backend_tests_passed ?? '–'}/{usage.backend_tests_total ?? '–'} · FE{' '}
                    {usage.frontend_tests_passed ?? '–'}/{usage.frontend_tests_total ?? '–'}
                  </div>
                </div>
              </div>
              <div className="col-6 md:col-2">
                <div className="p-2 border-round surface-50">
                  <div className="text-500">SBOM</div>
                  <div className="font-bold text-900 font-mono">
                    {typeof usage.sbom_components_total === 'number' ? (
                      usage.sbom_has_components && usage.sbom_source_kind && usage.sbom_source_id ? (
                        <button
                          type="button"
                          className="p-0 border-none bg-transparent cursor-pointer font-bold font-mono text-primary underline"
                          title="SBOM-Komponentenliste anzeigen"
                          data-testid={`sbom-components-link-${app.id}`}
                          onClick={() =>
                            setSbomDialog({
                              kind: usage.sbom_source_kind as 'project' | 'application',
                              id: usage.sbom_source_id as string,
                              name: app.name,
                            })
                          }
                        >
                          {usage.sbom_components_total} Komp.
                        </button>
                      ) : (
                        `${usage.sbom_components_total} Komp.`
                      )
                    ) : (
                      'Kein Scan'
                    )}
                  </div>
                  <div className="text-500">
                    Kritisch: {usage.sbom_vuln_critical ?? 0} · Hoch: {usage.sbom_vuln_high ?? 0}
                  </div>
                </div>
              </div>
            </div>

            {usage.by_project.length > 0 && (
              <div className="flex flex-wrap align-items-center gap-1.5 text-xs">
                <span className="text-600 font-semibold">Aufteilung:</span>
                {usage.by_project.map((slice) => (
                  <Tag
                    key={slice.project_id ?? slice.project_name}
                    severity="secondary"
                    className="text-xs font-mono"
                    value={`${slice.project_name}: ${slice.tokens !== null ? `${slice.tokens.toLocaleString('de-DE')} Tok` : 'Tokens unbekannt'} · ${slice.story_points_done}/${slice.story_points_total} SP`}
                  />
                ))}
              </div>
            )}

            {usage.involved_projects.length > 0 && (
              <div className="flex flex-wrap align-items-center gap-1.5 text-xs">
                <span className="text-600">Auch beteiligt in (ohne Doppelzählung):</span>
                {usage.involved_projects.map((p) => (
                  <Tag key={p.project_id} value={p.project_name} severity="info" className="text-xs" />
                ))}
              </div>
            )}
          </div>
        )}

        {isLoadingDeps && !deps ? (
          <span className="text-xs text-500">Lade Anwendungsdetails…</span>
        ) : (
          <div className="grid">
            <div className="col-12 md:col-6 flex flex-column gap-1.5">
              <span className="text-xs font-bold uppercase text-600">
                Ausgehende Abhängigkeiten ({deps?.outgoing.length || 0})
              </span>
              {!deps || deps.outgoing.length === 0 ? (
                <span className="text-xs text-500">Keine ausgehenden Abhängigkeiten hinterlegt.</span>
              ) : (
                deps.outgoing.map((d) => renderDependencyRow(d, 'OUT'))
              )}
            </div>
            <div className="col-12 md:col-6 flex flex-column gap-1.5">
              <span className="text-xs font-bold uppercase text-600">
                Eingehende Abhängigkeiten ({deps?.incoming.length || 0})
              </span>
              {!deps || deps.incoming.length === 0 ? (
                <span className="text-xs text-500">Keine eingehenden Abhängigkeiten hinterlegt.</span>
              ) : (
                deps.incoming.map((d) => renderDependencyRow(d, 'IN'))
              )}
            </div>
          </div>
        )}
      </div>
    );
  };

  const promoteStageId = promote ? selectedStageForRelease[promote.rel.id] || promote.stages[0]?.id || '' : '';

  return (
    <div className="flex flex-column gap-3 pb-4">
      {sbomDialog && (
        <SbomComponentsDialog
          visible
          onHide={() => setSbomDialog(null)}
          kind={sbomDialog.kind}
          ownerId={sbomDialog.id}
          ownerName={sbomDialog.name}
        />
      )}
      <div className="surface-card border-1 surface-border border-round p-3 flex flex-wrap align-items-center justify-content-between gap-3">
        <div className="flex flex-column gap-1">
          <div className="flex align-items-center gap-2">
            <i className="pi pi-sitemap text-xl text-primary" />
            <h2 className="m-0 text-xl font-bold text-900">Anwendungen & Service-Inventar</h2>
          </div>
          <span className="text-xs text-600">
            Zentraler Katalog für Anwendungen, wiederverwendbare Module, Server, Netzkomponenten, Zuständige und Abhängigkeiten.
          </span>
        </div>

        <div className="flex flex-wrap align-items-center gap-2 min-w-0 max-w-full">
          <div className="tw-toggle-bar border-1 surface-border border-round p-1 gap-1">
            <Button
              type="button"
              size="small"
              text={activeView !== 'catalog'}
              icon="pi pi-list"
              label="Katalog"
              onClick={() => setActiveView('catalog')}
            />
            <Button
              type="button"
              size="small"
              text={activeView !== 'design'}
              icon="pi pi-palette"
              label="Design Guides & Vorlagen"
              onClick={() => setActiveView('design')}
            />
            <Button
              type="button"
              size="small"
              text={activeView !== 'mockups'}
              icon="pi pi-images"
              label="Entwurfsbilder"
              onClick={() => setActiveView('mockups')}
            />
          </div>
          {activeView === 'catalog' && (
            <>
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-sitemap"
                label="Abhängigkeitskarte"
                onClick={() => setDependencyMapOpen(true)}
              />
              <Button
                type="button"
                size="small"
                outlined
                severity="info"
                icon="pi pi-sync"
                label="Aus Forgejo synchronisieren"
                loading={syncingForgejoInv}
                onClick={() => void handleSyncForgejoInventory()}
              />
              <Button
                type="button"
                size="small"
                outlined
                severity="secondary"
                icon="pi pi-upload"
                label="Inventar importieren"
                onClick={() => {
                  setImportPreview(null);
                  setImportDialogOpen(true);
                }}
              />
              <Button
                type="button"
                size="small"
                outlined
                icon="pi pi-share-alt"
                label="Abhängigkeit hinzufügen"
                disabled={applications.length < 2}
                onClick={() => openCreateDependencyDialog('')}
              />
              <Button
                type="button"
                size="small"
                icon="pi pi-plus"
                label="Anwendung anlegen"
                onClick={openCreateAppDialog}
              />
            </>
          )}
        </div>
      </div>

      {activeView === 'design' ? (
        <DesignGuidesPanel onChanged={() => void loadDesignCatalog()} />
      ) : activeView === 'mockups' ? (
        <DesignMockupsGallery />
      ) : (
        <>
      {/* Filter- & Suchleiste */}
      <div className="surface-card border-1 surface-border border-round p-3 flex flex-wrap align-items-center gap-2">
        <IconField iconPosition="left" className="flex-1" style={{ minWidth: '240px' }}>
          <InputIcon className="pi pi-search" />
          <InputText
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Name, Beschreibung, Verantwortliche oder CMDB-ID suchen..."
            className="w-full p-inputtext-sm"
          />
        </IconField>

        <Dropdown
          value={filterType}
          options={[{ label: 'Alle Typen', value: '' }, ...SERVICE_TYPE_OPTIONS]}
          onChange={(e) => setFilterType(e.value ?? '')}
          placeholder="Alle Typen"
          showClear={Boolean(filterType)}
          className="p-inputtext-sm"
          style={{ minWidth: '210px' }}
        />

        <Dropdown
          value={filterLifecycle}
          options={[{ label: 'Alle Lebenszyklen', value: '' }, ...LIFECYCLE_OPTIONS]}
          onChange={(e) => setFilterLifecycle(e.value ?? '')}
          placeholder="Alle Lebenszyklen"
          showClear={Boolean(filterLifecycle)}
          className="p-inputtext-sm"
          style={{ minWidth: '190px' }}
        />
      </div>

      {/* Katalog-Tabelle */}
      <div className="surface-card border-1 surface-border border-round p-2">
        <MobileTableSortBar
          options={CATALOG_SORT_OPTIONS}
          sortField={catalogSortField}
          sortOrder={catalogSortOrder}
          ariaLabel="Sortierung: Anwendungen"
          onChange={(next) => {
            setCatalogSortField(next.field);
            setCatalogSortOrder(next.order);
          }}
        />
        <DataTable
          value={applications}
          dataKey="id"
          selectionAriaLabel="name"
          loading={loading}
          expandedRows={expandedRows}
          onRowToggle={(e) => setExpandedRows(e.data as DataTableExpandedRows)}
          onRowExpand={(e) => {
            const row = e.data as Application;
            void loadDetailFor(row.id);
          }}
          rowExpansionTemplate={rowExpansionTemplate}
          removableSort
          sortField={catalogSortField}
          sortOrder={catalogSortOrder}
          onSort={(e) => {
            const next = normalizeSort(e.sortField, e.sortOrder);
            setCatalogSortField(next.field);
            setCatalogSortOrder(next.order);
          }}
          emptyMessage="Noch keine Anwendungen im Katalog hinterlegt."
          size="small"
          stripedRows
          responsiveLayout="stack"
          breakpoint="575.98px"
        >
          <Column expander style={{ width: '3rem' }} pt={{ rowToggler: { className: 'tw-touch-target' } }} />
          <Column
            field="name"
            header="Name"
            sortable
            body={(row: Application) => (
              <div className="flex flex-column">
                <span className="font-semibold text-900">{row.name}</span>
                {row.external_id && <span className="text-xs text-500 font-mono">{row.external_id}</span>}
                {row.dummy_profile && row.dummy_profile !== 'NONE' && (
                  <Tag value={dummyProfileLabel(row.dummy_profile)} severity="info" className="text-xs w-fit mt-1" />
                )}
              </div>
            )}
          />
          <Column
            field="service_type"
            header="Typ"
            sortable
            body={(row: Application) => <span className="text-sm">{serviceTypeLabel(row.service_type)}</span>}
          />
          <Column
            field="lifecycle_status"
            header="Lifecycle"
            sortable
            body={(row: Application) => (
              <Tag
                value={lifecycleLabel(row.lifecycle_status)}
                severity={lifecycleSeverity(row.lifecycle_status)}
                className="text-xs"
              />
            )}
          />
          <Column
            field="criticality"
            header="Kritikalität"
            sortable
            body={(row: Application) => (
              <Tag
                value={criticalityLabel(row.criticality)}
                severity={criticalitySeverity(row.criticality)}
                className="text-xs"
              />
            )}
          />
          <Column
            header="Verantwortlich"
            body={(row: Application) => (
              <div className="text-xs flex flex-column">
                {row.technical_owner && <span>Tech: {row.technical_owner}</span>}
                {row.business_owner && <span className="text-600">Fach: {row.business_owner}</span>}
                {!row.technical_owner && !row.business_owner && <span className="text-400">–</span>}
              </div>
            )}
          />
          <Column
            field="origin"
            header="Herkunft"
            sortable
            body={(row: Application) => <span className="text-xs text-600">{originLabel(row.origin)}</span>}
          />
          <Column
            field="project_count"
            header="Projekte"
            sortable
            body={(row: Application) => <span className="text-xs font-mono">{row.project_count}</span>}
          />
          <Column
            header=""
            style={{ width: '8rem' }}
            body={(row: Application) => (
              <div className="flex flex-wrap gap-1 justify-content-end">
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-wrench"
                  aria-label={`${row.name} reparieren`}
                  tooltip="Fehler melden / Reparatur – Task an dieser Anwendung anlegen (ohne Projekt)"
                  tooltipOptions={{ position: 'left' }}
                  onClick={() => openRepairDialog(row)}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-pencil"
                  aria-label={`${row.name} bearbeiten`}
                  onClick={() => openEditAppDialog(row)}
                />
              </div>
            )}
          />
        </DataTable>
      </div>
        </>
      )}

      {releasePlan && (
        <ReleasePlanModal key={releasePlan.releaseId} visible project={null}
          planningApplication={releasePlan.app} initialReleaseId={releasePlan.releaseId}
          onHide={() => setReleasePlan(null)} onUpdated={() => void loadDetailFor(releasePlan.app.id)} />
      )}

      {/* Dialog: Reparatur direkt an der Anwendung (Task ohne Projekt) */}
      <Dialog
        header="Abhängigkeitskarte der Anwendungen"
        visible={dependencyMapOpen}
        onHide={() => setDependencyMapOpen(false)}
        maximizable
        style={{ width: 'min(1200px, 96vw)' }}
        contentStyle={{ minHeight: '50vh' }}
      >
        {dependencyMapOpen && (
          <ApplicationDependencyMap
            onOpenApplication={(app) => {
              // Im Katalog zeigen: Filter lösen, nach dem Namen suchen und die Zeile aufklappen
              setDependencyMapOpen(false);
              setFilterType('');
              setFilterLifecycle('');
              setSearchQuery(app.name);
              setExpandedRows({ [app.id]: true });
              void loadDetailFor(app.id);
            }}
          />
        )}
      </Dialog>

      <Dialog
        header={repairApp ? `Fehler melden / Reparatur: ${repairApp.name}` : 'Reparatur'}
        visible={Boolean(repairApp)}
        onHide={() => !savingRepair && setRepairApp(null)}
        style={{ width: 'min(92vw, 560px)' }}
        modal
      >
        {repairApp && (
          <form onSubmit={submitRepair} className="flex flex-column gap-3">
            <div className="text-sm text-700">
              Legt einen Bugfix-Task direkt an dieser Anwendung an – ohne Projekt. Die KI-Umsetzung arbeitet im Repo
              der Anwendung{repairApp.repo_path ? ` (${repairApp.repo_path})` : ''}.
            </div>
            {repairBlockReason(repairApp) && (
              <Message severity="warn" className="w-full justify-content-start" text={repairBlockReason(repairApp) || ''} />
            )}
            <div className="flex flex-column gap-1">
              <label htmlFor="repair-title" className="text-sm font-semibold">Was ist kaputt?</label>
              <InputText
                id="repair-title"
                value={repairTitle}
                onChange={(e) => setRepairTitle(e.target.value)}
                placeholder="z. B. Login liefert Fehler 500"
                autoFocus
              />
            </div>
            <div className="flex flex-column gap-1">
              <label htmlFor="repair-description" className="text-sm font-semibold">Details</label>
              <InputTextarea
                id="repair-description"
                value={repairDescription}
                onChange={(e) => setRepairDescription(e.target.value)}
                rows={5}
                placeholder="Schritte zum Nachstellen, erwartetes vs. tatsächliches Verhalten, Fehlermeldung …"
              />
            </div>
            <div className="flex justify-content-end gap-2">
              <Button type="button" size="small" text label="Abbrechen" onClick={() => setRepairApp(null)} disabled={savingRepair} />
              <Button
                type="submit"
                size="small"
                icon="pi pi-wrench"
                label="Task anlegen & öffnen"
                loading={savingRepair}
                disabled={!repairTitle.trim()}
              />
            </div>
          </form>
        )}
      </Dialog>

      {/* Dialog: Anwendung anlegen / bearbeiten */}
      <Dialog
        header={editingApp ? `Anwendung bearbeiten: ${editingApp.name}` : 'Neue Anwendung anlegen'}
        visible={appDialogOpen}
        onHide={() => !savingApp && setAppDialogOpen(false)}
        style={{ width: 'min(92vw, 640px)' }}
        modal
      >
        <form onSubmit={handleSaveApplication} className="flex flex-column gap-3 pt-2">
          <div>
            <label htmlFor="app-name" className="block text-xs font-bold mb-1">
              Name *
            </label>
            <InputText
              id="app-name"
              value={formName}
              onChange={(e) => setFormName(e.target.value)}
              placeholder="z. B. Keycloak IdP oder Kundenportal"
              className="w-full p-inputtext-sm"
              required
            />
          </div>
          <ShortKeyField id="app-short-key" value={formShortKey} onChange={setFormShortKey} />

          <div className="grid">
            <div className="col-12 md:col-4">
              <label htmlFor="app-type" className="block text-xs font-bold mb-1">
                Typ
              </label>
              <Dropdown
                inputId="app-type"
                value={formServiceType}
                options={SERVICE_TYPE_OPTIONS}
                onChange={(e) => setFormServiceType(e.value)}
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-4">
              <label htmlFor="app-lifecycle" className="block text-xs font-bold mb-1">
                Lifecycle-Status
              </label>
              <Dropdown
                inputId="app-lifecycle"
                value={formLifecycle}
                options={LIFECYCLE_OPTIONS}
                onChange={(e) => setFormLifecycle(e.value)}
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-4">
              <label htmlFor="app-crit" className="block text-xs font-bold mb-1">
                Kritikalität
              </label>
              <Dropdown
                inputId="app-crit"
                value={formCriticality}
                options={CRITICALITY_OPTIONS}
                onChange={(e) => setFormCriticality(e.value)}
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-4">
              <label htmlFor="app-dummy-profile" className="block text-xs font-bold mb-1">
                Klick-Dummy-Profil
              </label>
              <Dropdown
                inputId="app-dummy-profile"
                value={formDummyProfile}
                options={DUMMY_PROFILE_OPTIONS}
                disabled={!allowWorkerCommands}
                onChange={(e) => setFormDummyProfile(e.value)}
                className="w-full p-inputtext-sm"
              />
              {!allowWorkerCommands && (
                <small className="text-500 block mt-1">Nur Administratoren (ADMIN) dürfen das Prüfprofil ändern.</small>
              )}
            </div>
            <div className="col-12 md:col-4">
              <label htmlFor="app-design-guide" className="block text-xs font-bold mb-1">
                Design Guide
              </label>
              <Dropdown
                inputId="app-design-guide"
                value={formDesignGuideId}
                options={[
                  { label: 'Kein Design Guide', value: '' },
                  ...designGuides.map((g) => ({ label: g.name, value: g.id })),
                ]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setFormDesignGuideId(e.value || '')}
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-4">
              <label htmlFor="app-impl-template" className="block text-xs font-bold mb-1">
                Umsetzungsvorlage
              </label>
              <Dropdown
                inputId="app-impl-template"
                value={formTemplateId}
                options={[
                  { label: 'Keine Umsetzungsvorlage', value: '' },
                  ...approvedTemplates.map((t) => ({ label: t.name, value: t.id })),
                ]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setFormTemplateId(e.value || '')}
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          {formDummyProfile === 'DEVICE_SIM' && (
            <div>
              <label htmlFor="app-simulator-ha-url" className="block text-xs font-bold mb-1">
                Home-Assistant-Testinstanz (optional)
              </label>
              <InputText
                id="app-simulator-ha-url"
                value={formSimulatorHaUrl}
                disabled={!allowWorkerCommands}
                onChange={(e) => setFormSimulatorHaUrl(e.target.value)}
                placeholder="z. B. https://ha-test.example.org"
                className="w-full p-inputtext-sm font-mono"
              />
              <small className="text-600">
                Leer lassen für den integrierten Gerätesimulator (.kikokon/simulator/*.yml). Bei Home-Assistant-Oberflächen ersetzt eine Test-Instanz mit Demo-Geräten den Simulator.
              </small>
            </div>
          )}

          {templateSuggestions.length > 0 &&
            templateSuggestions[0].is_recommended &&
            templateSuggestions[0].template.id !== formTemplateId && (
              <div className="p-2 border-round surface-50 border-1 surface-border flex flex-wrap align-items-center justify-content-between gap-2 text-xs">
                <div>
                  <span className="font-bold text-900">
                    Vorschlag nach Guide & Profil: {templateSuggestions[0].template.name}
                  </span>
                  {templateSuggestions[0].match_reasons.length > 0 && (
                    <span className="text-600 ml-2">
                      ({templateSuggestions[0].match_reasons.join(', ')})
                    </span>
                  )}
                </div>
                <Button
                  type="button"
                  size="small"
                  outlined
                  icon="pi pi-check"
                  label="Vorschlag übernehmen"
                  onClick={() => setFormTemplateId(templateSuggestions[0].template.id)}
                />
              </div>
            )}

          <div>
            <label htmlFor="app-desc" className="block text-xs font-bold mb-1">
              Beschreibung
            </label>
            <InputTextarea
              id="app-desc"
              value={formDescription}
              onChange={(e) => setFormDescription(e.target.value)}
              rows={2}
              autoResize
              placeholder="Zweck, Schnittstellen, Standort-Hinweise..."
              className="w-full"
            />
          </div>

          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="app-tech-owner" className="block text-xs font-bold mb-1">
                Technisch Verantwortliche(r)
              </label>
              <InputText
                id="app-tech-owner"
                value={formTechnicalOwner}
                onChange={(e) => setFormTechnicalOwner(e.target.value)}
                placeholder="Benutzername oder Team"
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="app-biz-owner" className="block text-xs font-bold mb-1">
                Fachlich Verantwortliche(r)
              </label>
              <InputText
                id="app-biz-owner"
                value={formBusinessOwner}
                onChange={(e) => setFormBusinessOwner(e.target.value)}
                placeholder="Fachbereich oder PO"
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="app-git" className="block text-xs font-bold mb-1">
                Git-Repository-URL (optional)
              </label>
              <InputText
                id="app-git"
                value={formGitUrl}
                onChange={(e) => setFormGitUrl(e.target.value)}
                placeholder="https://git.example.org/org/app.git"
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="app-repo-path" className="block text-xs font-bold mb-1">
                Lokaler Repo-Pfad Worker (optional)
              </label>
              <RepoPathField
                id="app-repo-path"
                value={formRepoPath}
                error={pathError}
                onChange={(value) => {
                  setPathError('');
                  setFormRepoPath(value);
                }}
                placeholder="z. B. /srv/repos/beispiel-app"
              />
            </div>
          </div>

          <EapBuildFields
            value={eapBuild}
            onChange={setEapBuild}
            disabled={!allowWorkerCommands}
            applicationId={editingApp?.repo_path && editingApp.repo_path === formRepoPath.trim()
              && editingApp.git_url === formGitUrl.trim() ? editingApp.id : undefined}
          />

          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="app-handbook" className="block text-xs font-bold mb-1">
                Betriebshandbuch-URL (optional)
              </label>
              <InputText
                id="app-handbook"
                value={formHandbookUrl}
                onChange={(e) => setFormHandbookUrl(e.target.value)}
                placeholder="https://..."
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="app-extid" className="block text-xs font-bold mb-1">
                Externe ID / CMDB-ID (optional)
              </label>
              <InputText
                id="app-extid"
                value={formExternalId}
                onChange={(e) => setFormExternalId(e.target.value)}
                placeholder="z. B. CI-00412"
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12">
              <div className="flex align-items-center gap-2">
                <Checkbox
                  inputId="app-public-roadmap"
                  checked={formPublicRoadmap}
                  onChange={(e) => setFormPublicRoadmap(!!e.checked)}
                  disabled={!canSetPublicRoadmap}
                />
                <label htmlFor="app-public-roadmap" className="text-sm font-bold">
                  Öffentliche Roadmap
                </label>
              </div>
              <small className="text-600">
                Nur freigegebene Anwendungen zeigen an Tasks und Releases die Felder „öffentlich“ und erscheinen in der ROADMAP.md.
                {!canSetPublicRoadmap && ' Ändern dürfen nur PO und ADMIN.'}
              </small>
            </div>
          </div>

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button
              type="button"
              size="small"
              text
              label="Abbrechen"
              onClick={() => setAppDialogOpen(false)}
            />
            <Button type="submit" size="small" icon="pi pi-save" label="Speichern" loading={savingApp} />
          </div>
        </form>
      </Dialog>

      {/* Dialog: Abhängigkeit hinzufügen */}
      <Dialog
        header="Abhängigkeit hinzufügen"
        visible={depDialogOpen}
        onHide={() => !savingDep && setDepDialogOpen(false)}
        style={{ width: 'min(92vw, 520px)' }}
        modal
      >
        <form onSubmit={handleSaveDependency} className="flex flex-column gap-3 pt-2">
          <div>
            <label htmlFor="dep-source" className="block text-xs font-bold mb-1">
              Ausgehende Anwendung (Quelle)
            </label>
            <Dropdown
              inputId="dep-source"
              value={depSourceId}
              options={applications.map((a) => ({ label: `${a.name} (${serviceTypeLabel(a.service_type)})`, value: a.id }))}
              onChange={(e) => setDepSourceId(e.value)}
              filter
              placeholder="Quelle wählen"
              className="w-full p-inputtext-sm"
            />
          </div>

          <div>
            <label htmlFor="dep-kind" className="block text-xs font-bold mb-1">
              Art der Abhängigkeit
            </label>
            <Dropdown
              inputId="dep-kind"
              value={depKind}
              options={DEPENDENCY_KIND_OPTIONS}
              onChange={(e) => setDepKind(e.value)}
              className="w-full p-inputtext-sm"
            />
          </div>

          <div>
            <label htmlFor="dep-target" className="block text-xs font-bold mb-1">
              Ziel-Anwendung / Komponente
            </label>
            <Dropdown
              inputId="dep-target"
              value={depTargetId}
              options={applications
                .filter((a) => a.id !== depSourceId)
                .map((a) => ({ label: `${a.name} (${serviceTypeLabel(a.service_type)})`, value: a.id }))}
              onChange={(e) => setDepTargetId(e.value)}
              filter
              placeholder="Ziel wählen"
              className="w-full p-inputtext-sm"
            />
          </div>

          {depKind === 'EMBEDS' && (
            <div>
              <label htmlFor="dep-ver" className="block text-xs font-bold mb-1">
                Eingebundene Modul-Version (optional)
              </label>
              <InputText
                id="dep-ver"
                value={depEmbeddedVersion}
                onChange={(e) => setDepEmbeddedVersion(e.target.value)}
                placeholder="z. B. 2.3.1"
                className="w-full p-inputtext-sm"
              />
            </div>
          )}

          <div>
            <label htmlFor="dep-desc" className="block text-xs font-bold mb-1">
              Beschreibung / Beleg (optional)
            </label>
            <InputText
              id="dep-desc"
              value={depDescription}
              onChange={(e) => setDepDescription(e.target.value)}
              placeholder="z. B. OIDC-Login über Port 8443"
              className="w-full p-inputtext-sm"
            />
          </div>

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setDepDialogOpen(false)} />
            <Button type="submit" size="small" icon="pi pi-check" label="Hinzufügen" loading={savingDep} />
          </div>
        </form>
      </Dialog>

      {/* Dialog: Inventar-Markdown importieren */}
      <Dialog
        header="Inventar-Markdown importieren (INVENTAR.md)"
        visible={importDialogOpen}
        onHide={() => !importing && setImportDialogOpen(false)}
        style={{ width: 'min(92vw, 640px)' }}
        modal
      >
        <div className="flex flex-column gap-3 pt-2">
          <div className="text-xs text-700">
            Importiert Geräte, Dienste, Platinen und Web-Apps idempotent in den Katalog. Abschnitte mit „Zugangsdaten“ werden automatisch übersprungen; bestehende manuell gepflegte Owner- und Lifecycle-Felder bleiben erhalten.
          </div>

          <div>
            <input
              type="file"
              accept=".md,.txt,text/markdown"
              onChange={handleMarkdownFileSelect}
              className="text-xs"
            />
          </div>

          <InputTextarea
            value={importMarkdown}
            onChange={(e) => {
              setImportMarkdown(e.target.value);
              setImportPreview(null);
            }}
            rows={8}
            placeholder="# Inventar-Markdown hier einfügen oder oben als .md-Datei auswählen..."
            className="w-full font-mono text-xs"
          />

          {importPreview && (
            <Message
              severity="info"
              className="w-full"
              text={`Vorschau (Dry-Run): ${importPreview.applications_found} Einträge erkannt (${importPreview.created} neu, ${importPreview.updated} bestehend), ${importPreview.dependencies} Abhängigkeiten.`}
            />
          )}

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button
              type="button"
              size="small"
              text
              label="Abbrechen"
              onClick={() => setImportDialogOpen(false)}
            />
            <Button
              type="button"
              size="small"
              outlined
              icon="pi pi-eye"
              label="Vorschau (Dry-Run)"
              loading={importing}
              disabled={!importMarkdown.trim()}
              onClick={() => void handleRunInventoryImport(true)}
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-check"
              label="Jetzt importieren"
              loading={importing}
              disabled={!importMarkdown.trim()}
              onClick={() => void handleRunInventoryImport(false)}
            />
          </div>
        </div>
      </Dialog>

      <StageDeployKindDialog
        stage={deployKindStage?.stage ?? null}
        onClose={() => setDeployKindStage(null)}
        onSave={(st, payload) => api.updateApplicationStage(deployKindStage?.app.id ?? '', st.id, payload)}
        onSaved={() => { if (deployKindStage) void loadDetailFor(deployKindStage.app.id); }}
      />

      {/* Dialog: Stage an Anwendung anlegen / bearbeiten */}
      <Dialog
        header={
          stageDialogApp
            ? editingStage
              ? `Stage bearbeiten: ${editingStage.name}`
              : `Stage anlegen: ${stageDialogApp.name}`
            : 'Stage'
        }
        visible={stageDialogApp !== null}
        onHide={() => !savingStage && (setStageDialogApp(null), setEditingStage(null))}
        style={{ width: 'min(92vw, 520px)' }}
        modal
      >
        <form onSubmit={handleSaveStage} className="flex flex-column gap-3 pt-2">
          <div className="grid">
            <div className="col-12 md:col-7">
              <label htmlFor="app-stage-name" className="block text-xs font-bold mb-1">
                Stage-Name *
              </label>
              <InputText
                id="app-stage-name"
                value={stageName}
                onChange={(e) => setStageName(e.target.value)}
                placeholder="z. B. Produktion Pi oder Teststage"
                className="w-full p-inputtext-sm"
                required
              />
            </div>
            <div className="col-12 md:col-5">
              <label htmlFor="app-stage-type" className="block text-xs font-bold mb-1">
                Typ
              </label>
              <Dropdown
                inputId="app-stage-type"
                value={stageType}
                options={STAGE_TYPE_OPTIONS}
                onChange={(e) => {
                  const nextType = e.value as StageType;
                  setStageType(nextType);
                  if (isProductionStage({ stage_type: nextType, role: editingStage?.role })) {
                    setStageDummyMode('off');
                    setStageDummyTaskNumbers('');
                  }
                }}
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          <StageDummyModeFields
            stageType={stageType}
            role={editingStage?.role}
            dummyMode={stageDummyMode}
            taskNumbersInput={stageDummyTaskNumbers}
            onDummyModeChange={setStageDummyMode}
            onTaskNumbersInputChange={setStageDummyTaskNumbers}
          />

          <div>
            <label htmlFor="app-stage-url" className="block text-xs font-bold mb-1">
              Ziel-URL (optional)
            </label>
            <InputText
              id="app-stage-url"
              value={stageTargetUrl}
              onChange={(e) => setStageTargetUrl(e.target.value)}
              placeholder="https://..."
              className="w-full p-inputtext-sm"
            />
          </div>

          <div>
            <label htmlFor="app-stage-webhook" className="block text-xs font-bold mb-1">
              Portainer- / Deploy-Webhook-URL (optional)
            </label>
            <InputText
              id="app-stage-webhook"
              value={stageWebhookUrl}
              onChange={(e) => setStageWebhookUrl(e.target.value)}
              placeholder="https://deploy.example.org/api/webhooks/..."
              className="w-full p-inputtext-sm"
            />
          </div>

          <div>
            <label htmlFor="app-stage-image" className="block text-xs font-bold mb-1">
              Docker-Image (optional)
            </label>
            <InputText
              id="app-stage-image"
              value={stageDockerImage}
              onChange={(e) => setStageDockerImage(e.target.value)}
              placeholder="registry.example.org/org/app:latest"
              className="w-full p-inputtext-sm"
            />
          </div>

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setStageDialogApp(null)} />
            <Button type="submit" size="small" icon="pi pi-save" label="Stage speichern" loading={savingStage} />
          </div>
        </form>
      </Dialog>

      {/* Dialog: Patch-Release / Release an Anwendung anlegen */}
      <Dialog
        header={releaseDialogApp ? `Release anlegen: ${releaseDialogApp.name}` : 'Release anlegen'}
        visible={releaseDialogApp !== null}
        onHide={() => !savingRelease && setReleaseDialogApp(null)}
        style={{ width: 'min(92vw, 560px)' }}
        modal
      >
        <form onSubmit={handleSaveRelease} className="flex flex-column gap-3 pt-2">
          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="app-rel-kind" className="block text-xs font-bold mb-1">
                Release-Art
              </label>
              <Dropdown
                inputId="app-rel-kind"
                value={releaseKind}
                options={RELEASE_KIND_OPTIONS}
                onChange={(e) => setReleaseKind(e.value)}
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="app-rel-version" className="block text-xs font-bold mb-1">
                Version (optional, leer = Entwurf)
              </label>
              <InputText
                id="app-rel-version"
                value={releaseVersion}
                onChange={(e) => setReleaseVersion(e.target.value)}
                placeholder="z. B. 1.4.1"
                className="w-full p-inputtext-sm font-mono"
              />
            </div>
          </div>

          <div>
            <label htmlFor="app-rel-title" className="block text-xs font-bold mb-1">
              Titel *
            </label>
            <InputText
              id="app-rel-title"
              value={releaseTitle}
              onChange={(e) => setReleaseTitle(e.target.value)}
              placeholder="z. B. Sicherheits-Patch OIDC-Bibliothek"
              className="w-full p-inputtext-sm"
              required
            />
          </div>

          <div>
            <label htmlFor="app-rel-date" className="block text-xs font-bold mb-1">
              Zieldatum (optional)
            </label>
            <InputText
              id="app-rel-date"
              type="date"
              value={releaseTargetDate}
              onChange={(e) => setReleaseTargetDate(e.target.value)}
              className="w-full p-inputtext-sm"
            />
          </div>

          <div>
            <label htmlFor="app-rel-notes" className="block text-xs font-bold mb-1">
              Änderungshinweise für Anwender (optional)
            </label>
            <InputTextarea
              id="app-rel-notes"
              value={releaseNotesUser}
              onChange={(e) => setReleaseNotesUser(e.target.value)}
              rows={3}
              autoResize
              placeholder="Kurze Zusammenfassung der behobenen Fehler oder Wartungsarbeiten..."
              className="w-full text-xs"
            />
          </div>

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setReleaseDialogApp(null)} />
            <Button type="submit" size="small" icon="pi pi-check" label="Release anlegen" loading={savingRelease} />
          </div>
        </form>
      </Dialog>

      <Dialog
        header={promote ? `Release ${promote.rel.version} auf Prod ausrollen` : ''}
        visible={Boolean(promote)}
        onHide={() => setPromote(null)}
        modal
        style={{ width: '640px', maxWidth: '94vw' }}
        footer={promote && (
          <div className="flex justify-content-end gap-2">
            <Button type="button" text severity="secondary" label="Abbrechen" onClick={() => setPromote(null)} />
            <Button
              type="button"
              label="Jetzt promoten"
              disabled={lacksVersionNumber(promote.rel.version) ? !withoutVersion : versionChecked !== promoteCheckKey(promote.rel, promoteStageId)}
              onClick={() => {
                setPromote(null);
                void handleDeployRelease(promote.app, promote.rel, promote.stages, true);
              }}
            />
          </div>
        )}
      >
        {promote && (
          <PromoteNumberCheck
            owner={{ kind: 'application', id: promote.app.id }}
            release={promote.rel}
            stageId={promoteStageId}
            onChecked={setVersionChecked}
            withoutVersion={withoutVersion}
            onWithoutVersion={setWithoutVersion}
            onAssigned={(updated) => {
              setPromote({ ...promote, rel: updated });
              setReleasesByAppId((prev) => ({
                ...prev,
                [promote.app.id]: (prev[promote.app.id] || []).map((rel) => (rel.id === updated.id ? updated : rel)),
              }));
            }}
          />
        )}
      </Dialog>
    </div>
  );
};
