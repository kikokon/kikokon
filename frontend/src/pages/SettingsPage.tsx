import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Checkbox } from 'primereact/checkbox';
import { Column } from 'primereact/column';
import { DataTable } from 'primereact/datatable';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Message } from 'primereact/message';
import { MultiSelect } from 'primereact/multiselect';
import { Tag } from 'primereact/tag';
import { WriteProtectionSettings } from '../components/WriteProtectionSettings';
import { NotificationChannelsSettings } from '../components/NotificationChannelsSettings';
import { WebPushDeviceSettings } from '../components/WebPushDeviceSettings';
import { RoadmapPreviewPanel } from '../components/RoadmapPreviewPanel';
import { RoadmapDraftPanel } from '../components/RoadmapDraftPanel';
import { api } from '../api/client';
import { NAV_GROUPS } from '../components/navigation';
import { useActiveProject } from '../context/ProjectContext';
import { useSettings } from '../context/SettingsContext';
import { useNotify } from '../context/ToastContext';
import { WorkerProfileModelFields } from '../components/WorkerProfileModelFields';
import type {
  AIWorkerProfile,
  AIWorkerPurpose,
  OperatingProfileInfo,
  OperatingProfileName,
  OperatingStageName,
  RoleProfile,
  SystemSettingsUpdate,
  WorkerModels,
} from '../types';
import { BRAND_IMAGE_MAX_BYTES, DEFAULT_BRAND, isHexColor } from '../utils/branding';
import { ROLE_PROFILE_UPDATED_EVENT } from '../utils/roleProfile';

const SITUATION_ACTION_ROLE_OPTIONS = [
  { label: 'Product Owner (PRODUCT_OWNER)', value: 'PRODUCT_OWNER' },
  { label: 'Architekt (ARCHITECT)', value: 'ARCHITECT' },
  { label: 'Lead-Architekt (LEAD_ARCHITECT)', value: 'LEAD_ARCHITECT' },
  { label: 'Entwickler (DEVELOPER)', value: 'DEVELOPER' },
  { label: 'DevOps / Operator (OPERATOR)', value: 'OPERATOR' },
  { label: 'Security (SECURITY)', value: 'SECURITY' },
  { label: 'Admin (ADMIN)', value: 'ADMIN' },
];

const AI_WORKER_PURPOSE_OPTIONS: Array<{ label: string; value: AIWorkerPurpose }> = [
  { label: 'Umsetzung', value: 'IMPLEMENTATION' },
  { label: 'Code-Review', value: 'CODE_REVIEW' },
  { label: 'Fehlersuche', value: 'TROUBLESHOOT' },
  { label: 'YAML-Erzeugung', value: 'YAML_GEN' },
  { label: 'Überschneidungsanalyse', value: 'ANALYSIS' },
  { label: 'Allgemeine Aufgaben', value: 'CUSTOM' },
];

const AI_CLI_ADAPTER_OPTIONS = [
  { label: 'Google Antigravity CLI', value: 'agy' },
  { label: 'Claude Code CLI', value: 'claude' },
  { label: 'Gemini CLI', value: 'gemini' },
  { label: 'Codex CLI', value: 'codex' },
];

const NAV_ROUTE_ITEMS = NAV_GROUPS.flatMap((group) =>
  group.items.map((item) => ({
    label: `${item.label} (${item.to})`,
    shortLabel: item.label,
    group: group.heading,
    value: item.to,
  }))
);

const NAV_LABEL_BY_ROUTE: Record<string, string> = Object.fromEntries(
  NAV_ROUTE_ITEMS.map((item) => [item.value, item.shortLabel])
);

const CATEGORY_OPTIONS = [
  { label: 'Home Assistant / IoT', value: 'HOME_ASSISTANT' },
  { label: 'Backend-Service / API', value: 'BACKEND_SERVICE' },
  { label: 'Frontend / UI', value: 'FRONTEND_UI' },
  { label: 'DevOps / CI-CD', value: 'DEVOPS_CICD' },
  { label: 'Dokumentation / Specs', value: 'DOCUMENTATION' },
  { label: 'Testing / QA', value: 'TESTING' },
];

const PROFILE_LABELS: Record<OperatingProfileName, string> = {
  entwicklung: 'Entwicklung',
  heimserver: 'Heimserver',
  organisation: 'Organisation',
};

const STAGE_LABELS: Record<OperatingStageName, string> = {
  test: 'Test',
  staging: 'Staging',
  produktion: 'Produktion',
};

const profileSeverity = (profile: OperatingProfileName): 'info' | 'success' | 'warning' => {
  if (profile === 'organisation') return 'warning';
  if (profile === 'heimserver') return 'success';
  return 'info';
};

const stageSeverity = (stage: OperatingStageName): 'info' | 'secondary' | 'warning' => {
  if (stage === 'produktion') return 'info';
  if (stage === 'staging') return 'secondary';
  return 'warning';
};

export const SettingsPage: React.FC = () => {
  const { settings, loading, saveSettings, resetSettings } = useSettings();
  const { projects, refreshProjects, activeProjectId, activeProject } = useActiveProject();
  const notify = useNotify();
  const [form, setForm] = useState<SystemSettingsUpdate>({});
  const [saving, setSaving] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [togglingSelfPause, setTogglingSelfPause] = useState(false);
  const [feedback, setFeedback] = useState<{ severity: 'success' | 'error'; text: string } | null>(null);
  const [litellmModelOptions, setLitellmModelOptions] = useState<string[]>([]);
  const [implementationSkills, setImplementationSkills] = useState<{ label: string; value: string }[]>([]);
  const [healthFallback, setHealthFallback] = useState<{
    profile: OperatingProfileName;
    stage: OperatingStageName;
  } | null>(null);

  useEffect(() => {
    if (typeof api.getLiteLLMModels !== 'function') return;
    api.getLiteLLMModels().then((result) => setLitellmModelOptions(result.models || [])).catch(() => setLitellmModelOptions([]));
  }, []);

  useEffect(() => {
    if (typeof api.getSuperpowersSkills !== 'function') return;
    api
      .getSuperpowersSkills()
      .then((skills) =>
        setImplementationSkills(
          skills
            .filter((skill) => skill.phase === 'IMPLEMENTATION' || skill.phase === 'ANY')
            .map((skill) => ({ label: skill.name, value: skill.id })),
        ),
      )
      .catch(() => setImplementationSkills([]));
  }, []);

  const defaultSkillOptions = useMemo(() => {
    const current = form.automation_default_skill || 'test-driven-development';
    const options = [{ label: 'Kein Skill', value: 'none' }, ...implementationSkills];
    if (!options.some((o) => o.value === current)) options.push({ label: current, value: current });
    return options;
  }, [implementationSkills, form.automation_default_skill]);

  useEffect(() => {
    if (settings.operating_profile || typeof api.getHealth !== 'function') return;
    api
      .getHealth()
      .then((h) => {
        const profile: OperatingProfileName =
          h.profile === 'organisation' || h.profile === 'heimserver' || h.profile === 'entwicklung'
            ? h.profile
            : 'entwicklung';
        const stage: OperatingStageName =
          h.stage === 'produktion' || h.stage === 'staging' || h.stage === 'test' ? h.stage : 'test';
        setHealthFallback({ profile, stage });
      })
      .catch(() => null);
  }, [settings.operating_profile]);

  const operatingProfile: OperatingProfileInfo = useMemo(() => {
    if (settings.operating_profile) return settings.operating_profile;
    const profile = healthFallback?.profile ?? 'entwicklung';
    const stage = healthFallback?.stage ?? 'test';
    return {
      profile,
      profile_label: PROFILE_LABELS[profile],
      stage,
      stage_label: STAGE_LABELS[stage],
      locked_settings: [],
      locked_fields: {},
    };
  }, [settings.operating_profile, healthFallback]);

  const lockReason = useCallback(
    (field: string): string | undefined => operatingProfile.locked_fields?.[field],
    [operatingProfile],
  );
  const autoMergeLockReason = lockReason('release_auto_merge_enabled');
  const workerHostLockReason = lockReason('worker_host');
  const workerIdleLockReason = lockReason('worker_idle_threshold_minutes');
  const workerProfilesLockReason = lockReason('ai_worker_profiles') || lockReason('ai_worker_routes');
  const writeProtectionLockReason = lockReason('write_protection');

  // Rollenprofile
  const [roleProfiles, setRoleProfiles] = useState<RoleProfile[]>([]);
  const [roleProfilesLoading, setRoleProfilesLoading] = useState(false);
  const [editingProfile, setEditingProfile] = useState<RoleProfile | null>(null);
  const [editLabel, setEditLabel] = useState('');
  const [editStartRoute, setEditStartRoute] = useState('');
  const [editHiddenRoutes, setEditHiddenRoutes] = useState<string[]>([]);
  const [savingProfile, setSavingProfile] = useState(false);

  const loadRoleProfiles = useCallback(async () => {
    setRoleProfilesLoading(true);
    try {
      const data = await api.getRoleProfiles();
      setRoleProfiles(data);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Rollenprofile konnten nicht geladen werden.';
      notify.error(msg, 'Rollenprofile');
    } finally {
      setRoleProfilesLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    loadRoleProfiles();
  }, [loadRoleProfiles]);

  const startRouteOptions = useMemo(() => {
    const options = [...NAV_ROUTE_ITEMS.map((item) => ({ label: item.label, value: item.value }))];
    const seen = new Set(options.map((o) => o.value));
    if (editingProfile) {
      for (const extra of editingProfile.extra_nav || []) {
        if (extra.to && !seen.has(extra.to)) {
          seen.add(extra.to);
          options.push({ label: `${extra.label} (${extra.to})`, value: extra.to });
        }
      }
      if (editingProfile.start_route && !seen.has(editingProfile.start_route)) {
        seen.add(editingProfile.start_route);
        options.push({ label: editingProfile.start_route, value: editingProfile.start_route });
      }
    }
    return options;
  }, [editingProfile]);

  const openEditProfileDialog = (profile: RoleProfile) => {
    setEditingProfile(profile);
    setEditLabel(profile.label || '');
    setEditStartRoute(profile.start_route || '/');
    setEditHiddenRoutes([...(profile.hidden_routes || [])]);
  };

  const closeEditProfileDialog = () => {
    if (savingProfile) return;
    setEditingProfile(null);
    setEditLabel('');
    setEditStartRoute('');
    setEditHiddenRoutes([]);
  };

  const handleSaveRoleProfile = async () => {
    if (!editingProfile || savingProfile) return;
    setSavingProfile(true);
    try {
      const updated = await api.updateRoleProfile(editingProfile.key, {
        label: editLabel,
        start_route: editStartRoute,
        hidden_routes: editHiddenRoutes,
      });
      setRoleProfiles((prev) => prev.map((p) => (p.key === updated.key ? updated : p)));
      window.dispatchEvent(new Event(ROLE_PROFILE_UPDATED_EVENT));
      notify.success(`Rollenprofil „${updated.label}“ gespeichert.`, 'Rollenprofile');
      setEditingProfile(null);
      setEditLabel('');
      setEditStartRoute('');
      setEditHiddenRoutes([]);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Rollenprofil konnte nicht gespeichert werden.';
      notify.error(msg, 'Rollenprofil nicht gespeichert');
    } finally {
      setSavingProfile(false);
    }
  };

  const formatRouteLabel = (route: string, profile?: RoleProfile): string => {
    if (NAV_LABEL_BY_ROUTE[route]) {
      return `${NAV_LABEL_BY_ROUTE[route]} (${route})`;
    }
    const extraMatch = profile?.extra_nav?.find((e) => e.to === route);
    if (extraMatch) {
      return `${extraMatch.label} (${route})`;
    }
    return route;
  };

  const selfProject =
    projects.find((p) => p.is_self) ||
    projects.find((p) => p.name.toLowerCase().includes('kikokon'));

  const handleToggleSelfPause = async () => {
    if (!selfProject || togglingSelfPause) return;
    setTogglingSelfPause(true);
    setFeedback(null);
    try {
      const res = await api.toggleProjectPause(selfProject.id);
      refreshProjects();
      setFeedback({
        severity: 'success',
        text: res.is_paused
          ? 'Sicherheitsschalter aktiviert: Weiterentwicklung an KIKokon selbst ist pausiert.'
          : 'Sicherheitsschalter deaktiviert: Weiterentwicklung an KIKokon ist wieder freigegeben.',
      });
    } catch (err: any) {
      setFeedback({
        severity: 'error',
        text: err?.message || 'Status des Sicherheitsschalters konnte nicht geändert werden.',
      });
    } finally {
      setTogglingSelfPause(false);
    }
  };
  useEffect(() => {
    setForm({
      max_context_tokens: settings.max_context_tokens,
      cost_per_1k_tokens_eur: settings.cost_per_1k_tokens_eur,
      litellm_default_model: settings.litellm_default_model,
      litellm_audit_model: settings.litellm_audit_model,
      prompt_retention_days: settings.prompt_retention_days,
      concept_summary_trigger_chars: settings.concept_summary_trigger_chars,
      concept_recent_messages: settings.concept_recent_messages,
      concept_doc_max_chars: settings.concept_doc_max_chars,
      concept_inventory_enabled: settings.concept_inventory_enabled ?? true,
      concept_inventory_git_url: settings.concept_inventory_git_url ?? '',
      concept_inventory_file: settings.concept_inventory_file ?? 'INVENTAR.md',
      concept_inventory_max_chars: settings.concept_inventory_max_chars ?? 24000,
      concept_cli_prompt_max_bytes: settings.concept_cli_prompt_max_bytes ?? 100000,
      situation_max_chars: settings.situation_max_chars,
      situation_action_roles: settings.situation_action_roles ?? ['PRODUCT_OWNER', 'ARCHITECT', 'LEAD_ARCHITECT', 'ADMIN'],
      followup_tasks_max_per_run: settings.followup_tasks_max_per_run ?? 3,
      ai_prompt_task_comments_max: settings.ai_prompt_task_comments_max ?? 10,
      ai_prompt_blocker_results_max: settings.ai_prompt_blocker_results_max ?? 3,
      ai_prompt_blocker_result_chars: settings.ai_prompt_blocker_result_chars ?? 2000,
      comment_ai_timeout_seconds: settings.comment_ai_timeout_seconds ?? 240,
      forgejo_mergeable_wait_seconds: settings.forgejo_mergeable_wait_seconds ?? 20,
      ai_cli_idle_exit_seconds: settings.ai_cli_idle_exit_seconds ?? 90,
      overlap_check_enabled: settings.overlap_check_enabled,
      overlap_allow_parallel: settings.overlap_allow_parallel,
      overlap_doc_file_patterns: settings.overlap_doc_file_patterns ?? '*.md',
      overlap_quota_fallback_enabled: settings.overlap_quota_fallback_enabled ?? true,
      overlap_auto_start_enabled: settings.overlap_auto_start_enabled ?? true,
      overlap_rework_skip_enabled: settings.overlap_rework_skip_enabled ?? true,
      overlap_partner_sync_enabled: settings.overlap_partner_sync_enabled ?? true,
      automation_run_timeout_minutes: settings.automation_run_timeout_minutes ?? 20,
      automation_timeout_completion_enabled: settings.automation_timeout_completion_enabled ?? true,
      pi_diagnose_max_chars: settings.pi_diagnose_max_chars ?? 6000,
      sbom_max_upload_kb: settings.sbom_max_upload_kb ?? 10240,
      automation_ci_wait_minutes: settings.automation_ci_wait_minutes ?? 30,
      automation_require_test_evidence: settings.automation_require_test_evidence ?? true,
      automation_default_skill: settings.automation_default_skill || 'test-driven-development',
      release_auto_merge_enabled: settings.release_auto_merge_enabled ?? true,
      merge_require_verify_evidence: settings.merge_require_verify_evidence ?? true,
      verify_run_timeout_minutes: settings.verify_run_timeout_minutes ?? 20,
      apex_keepalive_days: settings.apex_keepalive_days ?? 6,
      brainstorm_timeout_minutes: settings.brainstorm_timeout_minutes ?? 10,
      skill_instruction_max_chars: settings.skill_instruction_max_chars ?? 6000,
      whiteboard_max_mb: settings.whiteboard_max_mb ?? 8,
      diagram_suggestion_timeout_minutes: settings.diagram_suggestion_timeout_minutes ?? 10,
      public_roadmap_blocklist: settings.public_roadmap_blocklist ?? '',
      public_roadmap_intro: settings.public_roadmap_intro ?? '',
      public_text_timeout_minutes: settings.public_text_timeout_minutes ?? 10,
      notify_enabled: settings.notify_enabled ?? false,
      notify_base_url: settings.notify_base_url ?? '',
      notify_instance_name: settings.notify_instance_name ?? '',
      notify_webhook_allowed_hosts: settings.notify_webhook_allowed_hosts ?? '',
      notify_webpush_contact: settings.notify_webpush_contact ?? '',
      notify_webpush_allowed_hosts: settings.notify_webpush_allowed_hosts ?? '',
      speech_input_enabled: settings.speech_input_enabled ?? false,
      speech_input_language: settings.speech_input_language ?? 'de-DE',
      grooming_max_tasks: settings.grooming_max_tasks ?? 80,
      grooming_description_chars: settings.grooming_description_chars ?? 400,
      automation_auto_sync_enabled: settings.automation_auto_sync_enabled ?? true,
      release_order_check_enabled: settings.release_order_check_enabled ?? true,
      release_order_allow_override: settings.release_order_allow_override ?? true,
      code_map_max_files: settings.code_map_max_files ?? 5000,
      ai_attachments_max_count: settings.ai_attachments_max_count ?? 10,
      ai_attachments_max_mb: settings.ai_attachments_max_mb ?? 20,
      default_budget_sp: settings.default_budget_sp,
      worker_idle_threshold_minutes: settings.worker_idle_threshold_minutes,
      ui_polling_seconds: settings.ui_polling_seconds,
      preview_static_max_slots: settings.preview_static_max_slots ?? 6,
      preview_static_ttl_hours: settings.preview_static_ttl_hours ?? 48,
      preview_backend_max_slots: settings.preview_backend_max_slots ?? 1,
      preview_backend_ttl_hours: settings.preview_backend_ttl_hours ?? 4,
      worker_command_guard_enabled: settings.worker_command_guard_enabled ?? true,
      worker_command_guard_allowed_containers: settings.worker_command_guard_allowed_containers ?? '',
      worker_command_guard_write_paths: settings.worker_command_guard_write_paths ?? '',
      worker_host: settings.worker_host,
      forgejo_base_url: settings.forgejo_base_url,
      litellm_base_url: settings.litellm_base_url,
      ai_worker_profiles: settings.ai_worker_profiles ?? [],
      ai_worker_routes: settings.ai_worker_routes ?? {},
      default_task_category: settings.default_task_category,
      default_username: settings.default_username,
      default_training_audience: settings.default_training_audience,
      log_level: settings.log_level,
      brand_product_name: settings.brand_product_name,
      brand_primary_color: settings.brand_primary_color,
      brand_accent_color: settings.brand_accent_color,
      brand_logo_data_url: settings.brand_logo_data_url,
      brand_mark_data_url: settings.brand_mark_data_url,
    });
  }, [settings]);

  const handleBrandImage = (field: 'brand_logo_data_url' | 'brand_mark_data_url') => (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    if (!/^image\/(png|jpeg|webp|svg\+xml)$/.test(file.type)) {
      setFeedback({ severity: 'error', text: 'Bitte ein PNG-, JPG-, WebP- oder SVG-Bild wählen.' });
      return;
    }
    if (file.size > BRAND_IMAGE_MAX_BYTES) {
      setFeedback({ severity: 'error', text: 'Das Bild ist größer als 500 KB. Bitte eine kleinere Datei wählen.' });
      return;
    }
    const reader = new FileReader();
    reader.onload = () => setForm((prev) => ({ ...prev, [field]: String(reader.result || '') }));
    reader.readAsDataURL(file);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setFeedback(null);
    try {
      const lockedKeys = new Set(Object.keys(operatingProfile.locked_fields || {}));
      const payload = Object.fromEntries(
        Object.entries(form).filter(([key]) => !lockedKeys.has(key)),
      ) as SystemSettingsUpdate;
      await saveSettings(payload);
      setForm((prev) => ({ ...prev, confirm_credential_targets: false }));
      setFeedback({ severity: 'success', text: 'Einstellungen gespeichert und direkt aktiv.' });
    } catch (err: any) {
      setFeedback({ severity: 'error', text: err?.message || 'Speichern fehlgeschlagen.' });
    } finally {
      setSaving(false);
    }
  };

  const handleReset = async () => {
    setResetting(true);
    setFeedback(null);
    try {
      await resetSettings();
      setFeedback({ severity: 'success', text: 'Alle Einstellungen auf Standardwerte zurückgesetzt.' });
    } catch (err: any) {
      setFeedback({ severity: 'error', text: err?.message || 'Zurücksetzen fehlgeschlagen.' });
    } finally {
      setResetting(false);
    }
  };

  const workerProfiles = form.ai_worker_profiles ?? settings.ai_worker_profiles ?? [];
  const editableCliProfiles = workerProfiles.filter((profile) => profile.kind === 'CLI');
  const workerProfileOptions = editableCliProfiles
    .filter((profile) => profile.enabled)
    .map((profile) => ({ label: `${profile.name} (${profile.target})`, value: profile.id }));
  // Modelllisten je CLI (vom Worker, im Backend 1 h gecacht). Der Worker wird dafür nicht geweckt.
  const [workerModels, setWorkerModels] = useState<Record<string, WorkerModels>>({});
  const [workerModelsLoading, setWorkerModelsLoading] = useState(false);
  const cliAdapters = Array.from(new Set(editableCliProfiles.map((profile) => profile.adapter))).sort().join(',');
  const loadWorkerModels = useCallback(
    async (refresh = false) => {
      if (workerProfilesLockReason) return;
      const adapters = cliAdapters ? cliAdapters.split(',') : [];
      if (adapters.length === 0) return;
      setWorkerModelsLoading(true);
      const results = await Promise.all(
        adapters.map((cli) =>
          api
            .getWorkerModels(cli, refresh)
            .catch((err): WorkerModels => ({ cli, models: [], default: '', supported: false, error: err?.message || 'Modellliste nicht abrufbar.' }))
        )
      );
      setWorkerModels(Object.fromEntries(results.map((entry) => [entry.cli, entry])));
      setWorkerModelsLoading(false);
    },
    [cliAdapters, workerProfilesLockReason]
  );
  useEffect(() => {
    void loadWorkerModels();
  }, [loadWorkerModels]);
  const workerModelsError = Object.values(workerModels).find((entry) => entry.error)?.error || '';
  const savedProfile = (profileId: string) => (settings.ai_worker_profiles ?? []).find((profile) => profile.id === profileId);
  const updateWorkerProfile = (profileId: string, patch: Partial<AIWorkerProfile>) => {
    setForm((prev) => ({
      ...prev,
      ai_worker_profiles: (prev.ai_worker_profiles ?? settings.ai_worker_profiles ?? []).map((profile) =>
        profile.id === profileId ? { ...profile, ...patch } : profile
      ),
    }));
  };
  const addWorkerProfile = () => {
    const id = `cli-${Date.now().toString(36)}`;
    const profile: AIWorkerProfile = {
      id,
      name: 'Neue CLI',
      kind: 'CLI',
      target: 'Worker',
      adapter: 'claude',
      enabled: false,
      purposes: ['IMPLEMENTATION'],
      auth_mode: 'CLI-Konto',
    };
    setForm((prev) => ({ ...prev, ai_worker_profiles: [...(prev.ai_worker_profiles ?? settings.ai_worker_profiles ?? []), profile] }));
  };
  const removeWorkerProfile = (profileId: string) => {
    setForm((prev) => {
      const profiles = (prev.ai_worker_profiles ?? settings.ai_worker_profiles ?? []).filter((profile) => profile.id !== profileId);
      const routes = { ...(prev.ai_worker_routes ?? settings.ai_worker_routes ?? {}) };
      for (const purpose of Object.keys(routes)) {
        if (routes[purpose as AIWorkerPurpose] === profileId) delete routes[purpose as AIWorkerPurpose];
      }
      return { ...prev, ai_worker_profiles: profiles, ai_worker_routes: routes };
    });
  };

  return (
    <div className="tw-page" style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
    <form onSubmit={handleSave} style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '1rem',
        }}
      >
        <div>
          <div style={{ fontSize: '0.75rem', fontWeight: 700, color: '#0d9488', letterSpacing: '0.05em' }}>BETRIEB</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', marginTop: '0.2rem' }}>
            <h1 style={{ margin: 0, fontSize: '1.45rem', fontWeight: 700, color: 'var(--text-color)' }}>
              Einstellungen
            </h1>
            <Tag value="Zentral & Live" severity="info" />
          </div>
          <p style={{ margin: '0.35rem 0 0', color: 'var(--text-color-secondary)', fontSize: '0.92rem' }}>
            Zentrale Vorgaben für KI-Budgets, Intervalle, Endpunkte, Kategorien und Schulungszielgruppen.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.6rem', alignItems: 'center' }}>
          <Button
            type="button"
            label="Standardwerte"
            icon="pi pi-refresh"
            severity="secondary"
            outlined
            loading={resetting}
            disabled={loading || saving}
            onClick={handleReset}
          />
          <Button
            type="submit"
            label="Änderungen speichern"
            icon="pi pi-check"
            loading={saving}
            disabled={loading || resetting}
          />
        </div>
      </div>

      {feedback && (
        <Message severity={feedback.severity} text={feedback.text} style={{ width: '100%' }} />
      )}

      {/* Betriebsprofil, Stufe und durch Profil festgelegte Vorgaben (TW-425) */}
      <Card
        data-testid="operating-profile-card"
        style={{
          borderRadius: '10px',
          border: '1px solid var(--surface-border)',
          background: 'var(--surface-card)',
        }}
      >
        <div className="flex flex-column gap-3">
          <div className="flex flex-wrap align-items-center justify-content-between gap-3">
            <div className="flex flex-column gap-1">
              <div className="flex flex-wrap align-items-center gap-2">
                <i className="pi pi-sliders-h text-primary" style={{ fontSize: '1.05rem' }} />
                <span className="font-bold text-900">Betriebsprofil &amp; Stufe</span>
                <Tag
                  value={`${operatingProfile.profile_label} (${operatingProfile.profile})`}
                  severity={profileSeverity(operatingProfile.profile)}
                />
                <Tag
                  value={`${operatingProfile.stage_label} (${operatingProfile.stage})`}
                  severity={stageSeverity(operatingProfile.stage)}
                />
              </div>
              <span className="text-xs text-600 line-height-3">
                Profil (<code>KIKOKON_PROFILE</code>) und Stufe (<code>KIKOKON_STAGE</code>) werden beim Start über Konfiguration oder Umgebungsvariablen festgelegt und sind hier nur lesbar.
              </span>
            </div>
          </div>

          {operatingProfile.locked_settings.length > 0 && (
            <div
              data-testid="profile-locked-settings"
              className="flex flex-column gap-2 pt-2 border-top-1 surface-border"
            >
              <div className="flex flex-wrap align-items-center gap-2">
                <i className="pi pi-lock text-yellow-700" style={{ fontSize: '0.95rem' }} />
                <span className="font-semibold text-sm text-900">
                  Verbindliche Profilvorgaben (nicht lockerbar)
                </span>
              </div>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))',
                  gap: '0.6rem',
                }}
              >
                {operatingProfile.locked_settings.map((item) => (
                  <div
                    key={item.key}
                    className="flex align-items-start justify-content-between gap-2 p-2 border-round border-1 surface-border surface-50"
                  >
                    <div className="flex flex-column gap-1" style={{ minWidth: 0 }}>
                      <span className="font-semibold text-sm text-900">{item.label}</span>
                      <span className="text-xs text-700">{item.value}</span>
                    </div>
                    <Tag
                      icon="pi pi-lock"
                      value={item.reason}
                      severity="warning"
                      style={{ flexShrink: 0 }}
                    />
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </Card>

      {/* Sicherheitsschalter für KIKokon-Selbstentwicklung */}
      {selfProject && (
        <Card
          style={{
            borderRadius: '10px',
            border: selfProject.is_paused ? '1px solid #ef4444' : '1px solid #dfe1e6',
            background: selfProject.is_paused ? 'var(--red-50)' : 'var(--surface-card)',
          }}
        >
          <div className="flex flex-wrap align-items-center justify-content-between gap-3">
            <div className="flex flex-column gap-1" style={{ maxWidth: '720px' }}>
              <div className="flex align-items-center gap-2">
                <i
                  className={`pi ${selfProject.is_paused ? 'pi-lock text-red-600' : 'pi-shield text-purple-600'}`}
                  style={{ fontSize: '1.1rem' }}
                />
                <span className="font-bold text-900">
                  Sicherheitsschalter: Weiterentwicklung an {selfProject.name}
                </span>
                <Tag
                  value={selfProject.is_paused ? 'PAUSIERT (Not-Aus aktiv)' : 'AKTIV'}
                  severity={selfProject.is_paused ? 'danger' : 'success'}
                />
              </div>
              <span className="text-xs text-700 line-height-3">
                Pausiert alle automatischen KI-Umsetzungen, Code-Generierungen, Doku-Läufe und Freigabe-Gates für
                KIKokon selbst. Der laufende Betrieb und andere Projekte bleiben unberührt.
              </span>
            </div>
            <Button
              type="button"
              icon={selfProject.is_paused ? 'pi pi-play' : 'pi pi-pause'}
              label={selfProject.is_paused ? 'Weiterentwicklung fortsetzen' : 'Weiterentwicklung pausieren'}
              severity={selfProject.is_paused ? 'success' : 'danger'}
              outlined={!selfProject.is_paused}
              loading={togglingSelfPause}
              onClick={handleToggleSelfPause}
            />
          </div>
        </Card>
      )}

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
          gap: '1.25rem',
        }}
      >
        <Card
          title="KI & Token-Budget"
          subTitle="Steuert Kontextfenster-Warnung, Kostenschätzung und LiteLLM-Standardmodelle"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label htmlFor="max_context_tokens" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Max. Kontext-Budget (Tokens)
              </label>
              <InputNumber
                inputId="max_context_tokens"
                value={form.max_context_tokens ?? 60000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, max_context_tokens: e.value ?? 60000 }))}
                min={1000}
                max={2000000}
                step={5000}
                useGrouping
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="cost_per_1k" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Geschätzte Kosten pro 1.000 Tokens (EUR)
              </label>
              <InputNumber
                inputId="cost_per_1k"
                value={form.cost_per_1k_tokens_eur ?? 0.012}
                onValueChange={(e) => setForm((prev) => ({ ...prev, cost_per_1k_tokens_eur: e.value ?? 0.012 }))}
                min={0}
                max={10}
                minFractionDigits={3}
                maxFractionDigits={4}
                step={0.001}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="litellm_default_model" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Standard-Modell (LiteLLM)
              </label>
              <InputText
                id="litellm_default_model"
                list="litellm-model-aliases"
                value={form.litellm_default_model ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, litellm_default_model: e.target.value }))}
                placeholder="z. B. bedrock/anthropic.claude-3-5-sonnet"
                style={{ width: '100%' }}
              />
              <datalist id="litellm-model-aliases">
                {litellmModelOptions.map((model) => <option key={model} value={model} />)}
              </datalist>
            </div>

            <div>
              <label htmlFor="litellm_audit_model" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Vier-Augen-Audit-Modell (LiteLLM)
              </label>
              <InputText
                id="litellm_audit_model"
                list="litellm-model-aliases-audit"
                value={form.litellm_audit_model ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, litellm_audit_model: e.target.value }))}
                placeholder="z. B. bedrock/anthropic.claude-3-5-sonnet"
                style={{ width: '100%' }}
              />
              <datalist id="litellm-model-aliases-audit">
                {litellmModelOptions.map((model) => <option key={model} value={model} />)}
              </datalist>
            </div>

            <div>
              <label htmlFor="prompt_retention_days" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Prompt-Historie Aufbewahrung (Tage, 0 = unbegrenzt)
              </label>
              <InputNumber
                inputId="prompt_retention_days"
                value={form.prompt_retention_days ?? 90}
                onValueChange={(e) => setForm((prev) => ({ ...prev, prompt_retention_days: e.value ?? 90 }))}
                min={0}
                max={3650}
                step={30}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="concept_summary_trigger_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: Zusammenfassen ab (Zeichen im Verlauf)
              </label>
              <InputNumber
                inputId="concept_summary_trigger_chars"
                value={form.concept_summary_trigger_chars ?? 30000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, concept_summary_trigger_chars: e.value ?? 30000 }))}
                min={2000}
                max={500000}
                step={5000}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="concept_recent_messages" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: letzte Nachrichten immer wörtlich
              </label>
              <InputNumber
                inputId="concept_recent_messages"
                value={form.concept_recent_messages ?? 8}
                onValueChange={(e) => setForm((prev) => ({ ...prev, concept_recent_messages: e.value ?? 8 }))}
                min={2}
                max={50}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="concept_doc_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: Konzeptdokument höchstens (Zeichen im Prompt)
              </label>
              <InputNumber
                inputId="concept_doc_max_chars"
                value={form.concept_doc_max_chars ?? 120000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, concept_doc_max_chars: e.value ?? 120000 }))}
                min={5000}
                max={400000}
                step={10000}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="concept_inventory_enabled"
                checked={form.concept_inventory_enabled ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="concept_inventory_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Konzept-Threads: Inventar mitsenden</strong>
                <br />
                Anwendungen aus dem KIKokon-Inventar, die Inventar-Datei unten und die je Konzept gewählten verwandten
                Anwendungen (deren Repos lesend über Forgejo) gehen bei jeder KI-Runde mit.
              </label>
            </div>

            <div>
              <label htmlFor="concept_inventory_git_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: Inventar-Repo (Git-URL auf Forgejo)
              </label>
              <InputText
                id="concept_inventory_git_url"
                value={form.concept_inventory_git_url ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_git_url: e.target.value }))}
                placeholder="z. B. https://git.example.org/org/inventar.git"
                disabled={!(form.concept_inventory_enabled ?? true)}
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="concept_inventory_file" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: Inventar-Datei im Repo
              </label>
              <InputText
                id="concept_inventory_file"
                value={form.concept_inventory_file ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_file: e.target.value }))}
                placeholder="z. B. INVENTAR.md"
                disabled={!(form.concept_inventory_enabled ?? true)}
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="concept_inventory_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: Inventar höchstens (Zeichen im Prompt, sonst passende Abschnitte)
              </label>
              <InputNumber
                inputId="concept_inventory_max_chars"
                value={form.concept_inventory_max_chars ?? 24000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, concept_inventory_max_chars: e.value ?? 24000 }))}
                min={2000}
                max={120000}
                step={2000}
                disabled={!(form.concept_inventory_enabled ?? true)}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="concept_cli_prompt_max_bytes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Konzept-Threads: Prompt für claude/agy-CLI höchstens (Bytes; Linux erlaubt max. 128 KiB, Repo-Kontext und Inventar werden sonst gekürzt)
              </label>
              <InputNumber
                inputId="concept_cli_prompt_max_bytes"
                value={form.concept_cli_prompt_max_bytes ?? 100000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, concept_cli_prompt_max_bytes: e.value ?? 100000 }))}
                min={20000}
                max={125000}
                step={5000}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="situation_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Lage-Thread: Lagebild höchstens (Zeichen im Prompt)
              </label>
              <InputNumber
                inputId="situation_max_chars"
                value={form.situation_max_chars ?? 12000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, situation_max_chars: e.value ?? 12000 }))}
                min={2000}
                max={60000}
                step={1000}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="situation_action_roles" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Lage-Thread: Aktions-Knöpfe ausführen dürfen
              </label>
              <MultiSelect
                inputId="situation_action_roles"
                value={form.situation_action_roles ?? []}
                options={SITUATION_ACTION_ROLE_OPTIONS}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setForm((prev) => ({ ...prev, situation_action_roles: Array.isArray(e.value) ? e.value : [] }))}
                display="chip"
                placeholder="Rollen wählen (Admin darf immer)"
                style={{ width: '100%' }}
              />
              <small className="text-600">Admin darf immer ausführen – auch wenn die Auswahl leer ist.</small>
            </div>

            <div>
              <label htmlFor="followup_tasks_max_per_run" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Umsetzung: Folgetasks höchstens pro Lauf (0 = aus)
              </label>
              <InputNumber
                inputId="followup_tasks_max_per_run"
                value={form.followup_tasks_max_per_run ?? 3}
                onValueChange={(e) => setForm((prev) => ({ ...prev, followup_tasks_max_per_run: e.value ?? 3 }))}
                min={0}
                max={10}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="ai_prompt_blocker_results_max" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Läufe: Ergebnisse erledigter Vorgänger-Tasks im Prompt (Anzahl, 0 = aus)
              </label>
              <InputNumber
                inputId="ai_prompt_blocker_results_max"
                value={form.ai_prompt_blocker_results_max ?? 3}
                onValueChange={(e) => setForm((prev) => ({ ...prev, ai_prompt_blocker_results_max: e.value ?? 3 }))}
                min={0}
                max={10}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">Hat ein Task auf andere gewartet (Beziehung „blockiert“) und sind diese erledigt, gehen deren Kommentare und das Ergebnis ihres letzten KI-Laufs als Kontext mit.</small>
            </div>

            <div>
              <label htmlFor="ai_prompt_blocker_result_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Läufe: Zeichen je Vorgänger-Task im Prompt
              </label>
              <InputNumber
                inputId="ai_prompt_blocker_result_chars"
                value={form.ai_prompt_blocker_result_chars ?? 2000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, ai_prompt_blocker_result_chars: e.value ?? 2000 }))}
                min={300}
                max={8000}
                step={100}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="comment_ai_timeout_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Kommentar-Mentions (@antigravity / @claude): Timeout (Sekunden)
              </label>
              <InputNumber
                inputId="comment_ai_timeout_seconds"
                value={form.comment_ai_timeout_seconds ?? 240}
                onValueChange={(e) => setForm((prev) => ({ ...prev, comment_ai_timeout_seconds: e.value ?? 240 }))}
                min={30}
                max={900}
                step={30}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">Maximale Antwortzeit für Worker-CLIs im Kommentarstream (Standard: 240 s).</small>
            </div>

            <div>
              <label htmlFor="forgejo_mergeable_wait_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                „PR mergen“: Wartezeit auf Forgejo-Merge-Prüfung (Sekunden, 0 = nicht warten)
              </label>
              <InputNumber
                inputId="forgejo_mergeable_wait_seconds"
                value={form.forgejo_mergeable_wait_seconds ?? 20}
                onValueChange={(e) => setForm((prev) => ({ ...prev, forgejo_mergeable_wait_seconds: e.value ?? 20 }))}
                min={0}
                max={60}
                step={5}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">Direkt nach einem Push berechnet Forgejo die Mergebarkeit neu. Erst nach dieser Wartezeit meldet KIKokon einen Konflikt.</small>
            </div>

            <div>
              <label htmlFor="ai_cli_idle_exit_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Lauf: Abbruch bei Leerlauf (Sekunden, 0 = aus)
              </label>
              <InputNumber
                inputId="ai_cli_idle_exit_seconds"
                value={form.ai_cli_idle_exit_seconds ?? 90}
                onValueChange={(e) => setForm((prev) => ({ ...prev, ai_cli_idle_exit_seconds: e.value ?? 90 }))}
                min={0}
                max={3600}
                step={30}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">Der Worker beendet eine CLI, die so lange nichts mehr tut: keine Ausgabe, keine Rechenzeit, keine Dateiänderung. Das fängt CLIs ab, die nach getaner Arbeit hängen bleiben. Das Ergebnis bleibt erhalten.</small>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="overlap_check_enabled"
                checked={form.overlap_check_enabled ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_check_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="overlap_check_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Überschneidungsprüfung vor „In Arbeit“</strong>
                <br />
                Vor dem Start prüft die KI, welche Dateien und Methoden ein Task ändert, und vergleicht mit laufenden Tasks
                (nur Projekte mit Repo-Pfad).
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="overlap_allow_parallel"
                checked={form.overlap_allow_parallel ?? true}
                disabled={!(form.overlap_check_enabled ?? true)}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_allow_parallel: Boolean(e.checked) }))}
              />
              <label htmlFor="overlap_allow_parallel" style={{ fontSize: '0.85rem' }}>
                <strong>„Bewusst parallel“ erlauben</strong>
                <br />
                Ohne Haken muss der PO bei Überschneidung nacheinander umsetzen oder zusammenlegen; Starten ohne Prüfung ist dann
                ebenfalls gesperrt.
              </label>
            </div>

            <div>
              <label htmlFor="overlap_doc_file_patterns" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Überschneidung: Doku-Dateien nur als Hinweis (Dateimuster, durch Komma getrennt)
              </label>
              <InputText
                id="overlap_doc_file_patterns"
                value={form.overlap_doc_file_patterns ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_doc_file_patterns: e.target.value }))}
                placeholder="z. B. *.md, docs/*"
                disabled={!(form.overlap_check_enabled ?? true)}
                style={{ width: '100%' }}
              />
              <small className="text-600">
                Haben zwei Tasks nur solche Dateien gemeinsam (etwa die README), blockiert das nicht. Leer = jede gemeinsame Datei zählt.
              </small>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="overlap_auto_start_enabled"
                checked={form.overlap_auto_start_enabled ?? true}
                disabled={!(form.overlap_check_enabled ?? true)}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_auto_start_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="overlap_auto_start_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Prüfen und danach selbst starten</strong>
                <br />
                Wird ein Task ohne Analyse nach „In Bearbeitung“ geschoben, startet die Analyse von selbst. Bei
                konfliktfreiem Ergebnis wechselt der Task den Status, sonst bleibt er stehen und nennt den Grund.
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="overlap_rework_skip_enabled"
                checked={form.overlap_rework_skip_enabled ?? true}
                disabled={!(form.overlap_check_enabled ?? true)}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_rework_skip_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="overlap_rework_skip_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Nachbesserung ohne neue Prüfung</strong>
                <br />
                Geht ein Task aus „Review“ oder „Freigegeben“ zurück nach „In Bearbeitung“, startet er ohne neue
                Überschneidungsprüfung. Fasst der Lauf weitere Dateien an, werden nur diese danach nachgeprüft.
                Blocker (nacheinander umsetzen) gelten weiter.
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="overlap_partner_sync_enabled"
                checked={form.overlap_partner_sync_enabled ?? true}
                disabled={!(form.overlap_check_enabled ?? true)}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_partner_sync_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="overlap_partner_sync_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Partner nach dem Merge abgleichen</strong>
                <br />
                Wird ein Task nach main übernommen, startet bei seinen „bewusst parallel“-Partnern von selbst „Mit
                main abgleichen“ – lokal im Worktree. Gepusht wird weiterhin erst mit „Freigeben“.
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="overlap_quota_fallback_enabled"
                checked={form.overlap_quota_fallback_enabled ?? true}
                disabled={!(form.overlap_check_enabled ?? true)}
                onChange={(e) => setForm((prev) => ({ ...prev, overlap_quota_fallback_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="overlap_quota_fallback_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Bei erschöpftem Kontingent anderes Modell versuchen</strong>
                <br />
                Meldet das gewählte Modell „Kontingent erschöpft“ (429), startet die Analyse einmal mit dem nächsten aktivierten
                CLI-Profil. Standardmodell: Route „Überschneidungsanalyse“ unter KI-Worker.
              </label>
            </div>

            <div>
              <label htmlFor="pi_diagnose_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Prüfaufgaben: Umfang der Pi-Diagnose im Auftrag (Zeichen)
              </label>
              <InputNumber
                inputId="pi_diagnose_max_chars"
                value={form.pi_diagnose_max_chars ?? 6000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, pi_diagnose_max_chars: e.value ?? 6000 }))}
                min={0}
                max={40000}
                step={1000}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">
                Prüfaufgaben bekommen den Stand vom Pi (Container, Stacks, Ports, Platte, Speicher) als Tatsachen dazu, sofern
                der Diagnose-Dienst eingerichtet ist. 0 schaltet das ab.
              </small>
            </div>

            <div>
              <label htmlFor="sbom_max_upload_kb" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                SBOM aus der CI: Höchstgröße (KB)
              </label>
              <InputNumber
                inputId="sbom_max_upload_kb"
                value={form.sbom_max_upload_kb ?? 10240}
                onValueChange={(e) => setForm((prev) => ({ ...prev, sbom_max_upload_kb: e.value ?? 10240 }))}
                min={64}
                max={102400}
                step={1024}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">
                Größere Komponentenlisten oder SBOM-Dateien lehnt KIKokon mit HTTP 413 ab. Die Komponentenliste im
                Kennzahlen-Aufruf ist zusätzlich durch das Django-Limit für Anfragen (2,5 MB) begrenzt.
              </small>
            </div>

            <div>
              <label htmlFor="automation_run_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Automatiklauf: Zeitlimit der Umsetzung (Minuten)
              </label>
              <InputNumber
                inputId="automation_run_timeout_minutes"
                value={form.automation_run_timeout_minutes ?? 20}
                onValueChange={(e) => setForm((prev) => ({ ...prev, automation_run_timeout_minutes: e.value ?? 20 }))}
                min={5}
                max={120}
                step={5}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">So lange darf ein Umsetzungslauf im Automatiklauf höchstens dauern.</small>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="automation_timeout_completion_enabled"
                checked={form.automation_timeout_completion_enabled ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, automation_timeout_completion_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="automation_timeout_completion_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Automatiklauf: Abschlusslauf nach Zeitüberschreitung</strong>
                <br />
                Liegen beim Zeitlimit Änderungen im Task-Worktree vor, startet einmal pro Automatiklauf ein Folgeversuch im selben Worktree.
              </label>
            </div>

            <div>
              <label htmlFor="automation_ci_wait_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Automatiklauf: Wartezeit auf die CI-Prüfung (Minuten)
              </label>
              <InputNumber
                inputId="automation_ci_wait_minutes"
                value={form.automation_ci_wait_minutes ?? 30}
                onValueChange={(e) => setForm((prev) => ({ ...prev, automation_ci_wait_minutes: e.value ?? 30 }))}
                min={1}
                max={240}
                step={5}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">Ist die CI-Prüfung des Pull-Requests danach noch nicht fertig, hält der Automatiklauf an und nennt den Grund.</small>
            </div>

            <div data-testid="automation-default-skill">
              <label htmlFor="automation_default_skill" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Standard-Skill für Automatikläufe
              </label>
              <Dropdown
                inputId="automation_default_skill"
                value={form.automation_default_skill || 'test-driven-development'}
                options={defaultSkillOptions}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setForm((prev) => ({ ...prev, automation_default_skill: String(e.value || 'none') }))}
                style={{ width: '100%' }}
              />
              <small className="text-600">Gilt, wenn am Task kein Skill gesetzt ist (nicht für Prüfaufgaben). Der Task selbst bleibt unverändert.</small>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="automation_require_test_evidence"
                checked={form.automation_require_test_evidence ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, automation_require_test_evidence: Boolean(e.checked) }))}
              />
              <label htmlFor="automation_require_test_evidence" style={{ fontSize: '0.85rem' }}>
                <strong>Automatiklauf: ohne Testnachweis vor dem Freigeben anhalten</strong>
                <br />
                Meldet die KI kein Testergebnis, legt der Automatiklauf keinen Pull-Request an, sondern fragt nach.
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="release_auto_merge_enabled"
                checked={autoMergeLockReason ? false : (form.release_auto_merge_enabled ?? true)}
                disabled={Boolean(autoMergeLockReason)}
                onChange={(e) => setForm((prev) => ({ ...prev, release_auto_merge_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="release_auto_merge_enabled" style={{ fontSize: '0.85rem' }}>
                <span className="inline-flex flex-wrap align-items-center gap-2">
                  <strong>Automatischen Merge im Release-Lauf erlauben</strong>
                  {autoMergeLockReason && <Tag icon="pi pi-lock" value={autoMergeLockReason} severity="warning" />}
                </span>
                <br />
                Ist diese Einstellung aus, bietet der Release-Automatiklauf die Merge-Regel „Automatisch nach grüner CI“
                nicht an und behandelt auch laufende Läufe wie „Manuelle Prüfung“ (Halt vor „PR mergen“).
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="merge_require_verify_evidence"
                checked={form.merge_require_verify_evidence ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, merge_require_verify_evidence: Boolean(e.checked) }))}
              />
              <label htmlFor="merge_require_verify_evidence" style={{ fontSize: '0.85rem' }}>
                <strong>Repos ohne CI: Merge nur mit bestandenem Prüflauf</strong>
                <br />
                Meldet Forgejo für einen Pull-Request keine CI-Prüfung, führt der Worker die Prüfbefehle des Projekts im
                Worktree aus. Ohne grünen Prüflauf hält der Merge an (bewusste Ausnahme mit Begründung möglich, nicht bei
                Release-Tasks).
              </label>
            </div>

            <div>
              <label htmlFor="verify_run_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Prüflauf ohne CI: Zeitlimit (Minuten)
              </label>
              <InputNumber
                inputId="verify_run_timeout_minutes"
                value={form.verify_run_timeout_minutes ?? 20}
                onValueChange={(e) => setForm((prev) => ({ ...prev, verify_run_timeout_minutes: e.value ?? 20 }))}
                min={2}
                max={120}
                step={5}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">So lange dürfen die Prüfbefehle eines Projekts im Worktree höchstens laufen.</small>
            </div>

            <div>
              <label htmlFor="apex_keepalive_days" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                APEX-Stages: Lebenszeichen alle … Tage
              </label>
              <InputNumber
                inputId="apex_keepalive_days"
                value={form.apex_keepalive_days ?? 6}
                onValueChange={(e) => setForm((prev) => ({ ...prev, apex_keepalive_days: e.value ?? 6 }))}
                min={0}
                max={6}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">
                Oracle Cloud Always Free stoppt eine Datenbank nach 7 Tagen ohne Verbindung. KIKokon testet die
                Verbindung jeder APEX-Stage, wenn es so lange keinen erfolgreichen Kontakt gab. 0 = aus.
              </small>
            </div>

            <div>
              <label htmlFor="brainstorm_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Brainstorming: Zeitlimit einer KI-Runde (Minuten)
              </label>
              <InputNumber
                inputId="brainstorm_timeout_minutes"
                value={form.brainstorm_timeout_minutes ?? 10}
                onValueChange={(e) => setForm((prev) => ({ ...prev, brainstorm_timeout_minutes: e.value ?? 10 }))}
                min={2}
                max={60}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">
                So lange darf eine Runde im „Mehrstufigen Brainstorming für Tasks“ laufen. Die Runde läuft im Hintergrund;
                ohne Abschluss gilt sie danach als fehlgeschlagen und lässt sich erneut senden.
              </small>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="speech_input_enabled"
                checked={form.speech_input_enabled ?? false}
                onChange={(e) => setForm((prev) => ({ ...prev, speech_input_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="speech_input_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Mikrofoneingabe an großen Textfeldern</strong>
                <br />
                Zeigt einen Mikrofon-Knopf an Beschreibungen, Kommentaren und KI-Eingaben. Die Sprache erkennt der Browser:
                Chrome und Edge schicken die Aufnahme dafür an Google bzw. Microsoft, Safari an Apple. Firefox kann es nicht.
                Schalten Sie das nur ein, wenn Sie nichts diktieren, was das Haus nicht verlassen darf (etwa Kundendaten).
              </label>
            </div>

            <div>
              <label htmlFor="speech_input_language" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Mikrofoneingabe: Sprache
              </label>
              <Dropdown
                inputId="speech_input_language"
                value={form.speech_input_language ?? 'de-DE'}
                options={[
                  { label: 'Deutsch (Deutschland)', value: 'de-DE' },
                  { label: 'Deutsch (Österreich)', value: 'de-AT' },
                  { label: 'Deutsch (Schweiz)', value: 'de-CH' },
                  { label: 'Englisch (USA)', value: 'en-US' },
                  { label: 'Englisch (Großbritannien)', value: 'en-GB' },
                ]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setForm((prev) => ({ ...prev, speech_input_language: e.value }))}
                disabled={!(form.speech_input_enabled ?? false)}
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="diagram_suggestion_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Prozessdiagramm: Zeitlimit für den Vorschlag der KI (Minuten)
              </label>
              <InputNumber
                inputId="diagram_suggestion_timeout_minutes"
                value={form.diagram_suggestion_timeout_minutes ?? 10}
                onValueChange={(e) => setForm((prev) => ({ ...prev, diagram_suggestion_timeout_minutes: e.value ?? 10 }))}
                min={2}
                max={60}
                style={{ width: '100%' }}
              />
              <small style={{ color: 'var(--text-muted)' }}>
                Gilt für „Von der KI vorschlagen lassen“ am Release. Das Modell bestimmt das Worker-Profil der Route „Analyse“.
              </small>
            </div>

            <div>
              <label htmlFor="whiteboard_max_mb" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Whiteboard: Größe einer Zeichnung (MB, höchstens)
              </label>
              <InputNumber
                inputId="whiteboard_max_mb"
                value={form.whiteboard_max_mb ?? 8}
                onValueChange={(e) => setForm((prev) => ({ ...prev, whiteboard_max_mb: e.value ?? 8 }))}
                min={1}
                max={10}
                style={{ width: '100%' }}
              />
              <small style={{ color: 'var(--text-muted)' }}>
                Eingefügte Bilder zählen mit. Größere Zeichnungen lehnt der Server beim Speichern ab.
              </small>
            </div>

            <div>
              <label htmlFor="skill_instruction_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Skills: Länge einer Anweisung (Zeichen, höchstens)
              </label>
              <InputNumber
                inputId="skill_instruction_max_chars"
                value={form.skill_instruction_max_chars ?? 6000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, skill_instruction_max_chars: e.value ?? 6000 }))}
                min={200}
                max={40000}
                step={500}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">
                Die Anweisung eines Skills geht in jeden KI-Auftrag, der ihn nutzt. Die Grenze gilt beim Anlegen, Ändern und
                Importieren (AI Studio, Reiter „Skills“).
              </small>
            </div>

            <div>
              <label htmlFor="grooming_max_tasks" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Backlog-Grooming: Tasks je Sitzung (höchstens)
              </label>
              <InputNumber
                inputId="grooming_max_tasks"
                value={form.grooming_max_tasks ?? 80}
                onValueChange={(e) => setForm((prev) => ({ ...prev, grooming_max_tasks: e.value ?? 80 }))}
                min={5}
                max={300}
                step={10}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">Hat der offene Backlog mehr Tasks, betrachtet eine Sitzung die ersten nach Nummer.</small>
            </div>

            <div>
              <label htmlFor="grooming_description_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Backlog-Grooming: Zeichen der Beschreibung je Task
              </label>
              <InputNumber
                inputId="grooming_description_chars"
                value={form.grooming_description_chars ?? 400}
                onValueChange={(e) => setForm((prev) => ({ ...prev, grooming_description_chars: e.value ?? 400 }))}
                min={0}
                max={4000}
                step={100}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small className="text-600">So viel von jeder Beschreibung sieht die KI. Mehr hilft beim Erkennen von Dubletten, kostet aber Kontext.</small>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="automation_auto_sync_enabled"
                checked={form.automation_auto_sync_enabled ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, automation_auto_sync_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="automation_auto_sync_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Automatiklauf: vor dem Freigeben mit dem Zielbranch abgleichen</strong>
                <br />
                Liegt der Task-Zweig hinter dem Zielbranch, startet der Automatiklauf „Mit main abgleichen“ – lokal im
                Worktree. Gelingt der Abgleich nicht, hält er vor dem Freigeben an.
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="release_order_check_enabled"
                checked={form.release_order_check_enabled ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, release_order_check_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="release_order_check_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Überschneidungsprüfung Stufe 3 vor „PR mergen“</strong>
                <br />
                Prüft vor der Übernahme nach <code>main</code>, ob frühere Releases im Projekt noch offen sind oder inzwischen
                andere Tasks mit gleicher Berührungsfläche nach <code>main</code> gemergt wurden.
              </label>
            </div>

            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="release_order_allow_override"
                checked={form.release_order_allow_override ?? true}
                disabled={!(form.release_order_check_enabled ?? true)}
                onChange={(e) => setForm((prev) => ({ ...prev, release_order_allow_override: Boolean(e.checked) }))}
              />
              <label htmlFor="release_order_allow_override" style={{ fontSize: '0.85rem' }}>
                <strong>Bewusste PO-Freigabe bei Stufe-3-Warnung erlauben</strong>
                <br />
                Erlaubt die vorzeitige Übernahme nach <code>main</code> mit protokollierter Pflichtbegründung (mind. 10 Zeichen).
              </label>
            </div>

            <div>
              <label htmlFor="code_map_max_files" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Code-Karte: Maximal gecachte Dateien pro Projekt-Scan
              </label>
              <InputNumber
                inputId="code_map_max_files"
                value={form.code_map_max_files ?? 5000}
                onValueChange={(e) => setForm((prev) => ({ ...prev, code_map_max_files: e.value ?? 5000 }))}
                min={100}
                max={50000}
                step={500}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="ai_attachments_max_count" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Läufe: Maximale Bildanhänge pro Lauf (0 = keine)
              </label>
              <InputNumber
                inputId="ai_attachments_max_count"
                value={form.ai_attachments_max_count ?? 10}
                onValueChange={(e) => setForm((prev) => ({ ...prev, ai_attachments_max_count: e.value ?? 10 }))}
                min={0}
                max={50}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
              <small style={{ color: 'var(--text-color-secondary)' }}>
                Bilder aus Task, Thread oder Ticket werden als Dateien zum Worker übertragen.
              </small>
            </div>

            <div>
              <label htmlFor="ai_attachments_max_mb" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                KI-Läufe: Maximale Größe aller Bildanhänge (MB)
              </label>
              <InputNumber
                inputId="ai_attachments_max_mb"
                value={form.ai_attachments_max_mb ?? 20}
                onValueChange={(e) => setForm((prev) => ({ ...prev, ai_attachments_max_mb: e.value ?? 20 }))}
                min={1}
                max={100}
                suffix=" MB"
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>
          </div>
        </Card>

        <Card
          title="Benachrichtigungen"
          subTitle="Meldungen, wenn ein Automatik- oder KI-Lauf ohne Menschen nicht weiterkommt"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="notify_enabled"
                checked={form.notify_enabled ?? false}
                onChange={(e) => setForm((prev) => ({ ...prev, notify_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="notify_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Benachrichtigungen senden (Hauptschalter)</strong>
                <br />
                Halts, Rückfragen und das Ende eines Halts gehen im Hintergrund an die aktiven Kanäle.
                Ein Versandfehler hält keinen Lauf auf.
              </label>
            </div>
            <div>
              <label htmlFor="notify_base_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Basis-URL für Links in Meldungen
              </label>
              <InputText
                id="notify_base_url"
                value={form.notify_base_url ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, notify_base_url: e.target.value }))}
                maxLength={300}
                placeholder="z. B. https://kikokon.example.org"
                style={{ width: '100%' }}
              />
            </div>
            <div>
              <label htmlFor="notify_instance_name" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Name dieser Installation (optional)
              </label>
              <InputText
                id="notify_instance_name"
                value={form.notify_instance_name ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, notify_instance_name: e.target.value }))}
                maxLength={80}
                placeholder="z. B. Heimserver"
                style={{ width: '100%' }}
              />
              <small className="text-600">Leer = Produktname. Steht in jeder Meldung, damit mehrere Installationen unterscheidbar sind.</small>
            </div>
            <div>
              <label htmlFor="notify_webhook_allowed_hosts" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Erlaubte Webhook-Hosts (einer je Zeile)
              </label>
              <InputTextarea
                id="notify_webhook_allowed_hosts"
                value={form.notify_webhook_allowed_hosts ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, notify_webhook_allowed_hosts: e.target.value }))}
                rows={3}
                maxLength={4000}
                placeholder="z. B. ntfy.example.org"
                style={{ width: '100%' }}
              />
              <small className="text-600">
                Webhook-Kanäle senden nur an diese Hosts, nur per https und ohne Weiterleitungen. Leer = Webhook-Kanäle sind nicht nutzbar.
                Nur ein Eintrag mit http:// davor (z. B. http://nodered.example.org) erlaubt für diesen Host auch http.
              </small>
            </div>
            <div>
              <label htmlFor="notify_webpush_contact" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Kontakt für Web-Push (mailto: oder https://)
              </label>
              <InputText
                id="notify_webpush_contact"
                value={form.notify_webpush_contact ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, notify_webpush_contact: e.target.value }))}
                maxLength={200}
                placeholder="z. B. mailto:betrieb@example.org"
                style={{ width: '100%' }}
              />
              <small className="text-600">
                Pflicht für Web-Push: Die Push-Dienste der Browser (Google, Apple, Mozilla, Microsoft) melden sich hier bei Problemen.
              </small>
            </div>
            <div>
              <label htmlFor="notify_webpush_allowed_hosts" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Erlaubte Push-Dienste für Web-Push (einer je Zeile)
              </label>
              <InputTextarea
                id="notify_webpush_allowed_hosts"
                value={form.notify_webpush_allowed_hosts ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, notify_webpush_allowed_hosts: e.target.value }))}
                rows={4}
                maxLength={4000}
                placeholder="z. B. fcm.googleapis.com"
                style={{ width: '100%' }}
              />
              <small className="text-600">
                Geräte lassen sich nur mit Push-Adressen dieser Hosts anmelden, gesendet wird nur per https. *.domain erlaubt alle Unterdomains
                (z. B. *.notify.windows.com). Ab Werk: Chrome/Android, Safari/iPhone, Firefox und Edge/Windows.
              </small>
            </div>
            <small className="text-600">
              Hauptschalter, Basis-URL, Name, Webhook-Hosts und Web-Push-Angaben werden mit „Änderungen speichern“ übernommen; Kanäle und Geräte speichern sofort.
              Die Testnachricht nutzt den gespeicherten Stand.
            </small>
            <NotificationChannelsSettings />
            <WebPushDeviceSettings />
          </div>
        </Card>

        <Card
          title="Öffentliche Roadmap"
          subTitle="ROADMAP.md aus freigegebenen Tasks und Releases (nur Anwendungen mit Freigabe)"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label htmlFor="public_roadmap_intro" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Einleitung (optional)
              </label>
              <InputTextarea
                id="public_roadmap_intro"
                value={form.public_roadmap_intro ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, public_roadmap_intro: e.target.value }))}
                rows={2}
                maxLength={2000}
                placeholder="z. B. Hier steht, woran gerade gearbeitet wird."
                style={{ width: '100%' }}
              />
            </div>
            <div>
              <label htmlFor="public_roadmap_blocklist" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Sperrwörter (eines je Zeile)
              </label>
              <InputTextarea
                id="public_roadmap_blocklist"
                value={form.public_roadmap_blocklist ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, public_roadmap_blocklist: e.target.value }))}
                rows={4}
                placeholder="z. B. Namen von Personen, Firmen oder Kundenanwendungen"
                style={{ width: '100%' }}
              />
              <small className="text-600">
                Vor dem Schreiben prüft ein Filter auf private IPs, interne Hostnamen (z. B. *.local, Stage- und Forgejo-Adressen),
                diese Wörter und die Namen nicht freigegebener Anwendungen. Ein Treffer bricht ab und zeigt die Stelle.
              </small>
            </div>
            <div>
              <label htmlFor="public_text_timeout_minutes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Zeitlimit für „Öffentlichen Text vorschlagen“ (Minuten)
              </label>
              <InputNumber
                inputId="public_text_timeout_minutes"
                value={form.public_text_timeout_minutes ?? 10}
                onValueChange={(e) => setForm((prev) => ({ ...prev, public_text_timeout_minutes: e.value ?? 10 }))}
                min={2}
                max={60}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>
            <RoadmapPreviewPanel />
            <small className="text-600">
              Die Vorschau nutzt den gespeicherten Stand der Einstellungen. Für den öffentlichen Export siehe README (export_roadmap).
            </small>
            <h4 className="m-0 mt-3">Roadmap-Entwurf (docs/ROADMAP.md)</h4>
            <RoadmapDraftPanel projectId={activeProjectId} projectName={activeProject?.name} />
          </div>
        </Card>

        <Card
          title="Workflow & Timings"
          subTitle="Standard-Story-Points, Polling-Intervall und Worker-Sleep-Schwelle"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label htmlFor="default_budget_sp" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Standard-Budget für neue Projekte (Story Points)
              </label>
              <InputNumber
                inputId="default_budget_sp"
                value={form.default_budget_sp ?? 25}
                onValueChange={(e) => setForm((prev) => ({ ...prev, default_budget_sp: e.value ?? 25 }))}
                min={1}
                max={1000}
                step={5}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="ui_polling_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                UI-Aktualisierungsintervall (Sekunden)
              </label>
              <InputNumber
                inputId="ui_polling_seconds"
                value={form.ui_polling_seconds ?? 30}
                onValueChange={(e) => setForm((prev) => ({ ...prev, ui_polling_seconds: e.value ?? 30 }))}
                min={5}
                max={3600}
                step={5}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="worker_idle_threshold" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.5rem', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                <span>Worker Auto-Sleep Idle-Schwelle (Minuten)</span>
                {workerIdleLockReason && <Tag icon="pi pi-lock" value={workerIdleLockReason} severity="warning" />}
              </label>
              <InputNumber
                inputId="worker_idle_threshold"
                value={form.worker_idle_threshold_minutes ?? 15}
                onValueChange={(e) => setForm((prev) => ({ ...prev, worker_idle_threshold_minutes: e.value ?? 15 }))}
                min={1}
                max={1440}
                step={5}
                disabled={Boolean(workerIdleLockReason)}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="preview_static_max_slots" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Statische Vorschau-Plätze (max.)
              </label>
              <InputNumber
                inputId="preview_static_max_slots"
                value={form.preview_static_max_slots ?? 6}
                onValueChange={(e) => setForm((prev) => ({ ...prev, preview_static_max_slots: e.value ?? 6 }))}
                min={1}
                max={20}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="preview_static_ttl_hours" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Statische Vorschau Stopp ohne Aufruf (Stunden)
              </label>
              <InputNumber
                inputId="preview_static_ttl_hours"
                value={form.preview_static_ttl_hours ?? 48}
                onValueChange={(e) => setForm((prev) => ({ ...prev, preview_static_ttl_hours: e.value ?? 48 }))}
                min={1}
                max={720}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="preview_backend_max_slots" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Vorschau-Plätze mit Backend (max.)
              </label>
              <InputNumber
                inputId="preview_backend_max_slots"
                value={form.preview_backend_max_slots ?? 1}
                onValueChange={(e) => setForm((prev) => ({ ...prev, preview_backend_max_slots: e.value ?? 1 }))}
                min={0}
                max={5}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="preview_backend_ttl_hours" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Vorschau mit Backend Stopp ohne Aufruf (Stunden)
              </label>
              <InputNumber
                inputId="preview_backend_ttl_hours"
                value={form.preview_backend_ttl_hours ?? 4}
                onValueChange={(e) => setForm((prev) => ({ ...prev, preview_backend_ttl_hours: e.value ?? 4 }))}
                min={1}
                max={168}
                step={1}
                style={{ width: '100%' }}
                inputStyle={{ width: '100%' }}
              />
            </div>
          </div>
        </Card>

        <Card
          title="Schutzgeländer für KI-Läufe"
          subTitle="Sperrt Befehle der Worker-CLIs gegen fremde Container, Datenbanken und Dateien außerhalb des Task-Worktrees"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div className="flex flex-column gap-3">
            <div className="flex align-items-start gap-2">
              <Checkbox
                inputId="worker_command_guard_enabled"
                checked={form.worker_command_guard_enabled ?? true}
                onChange={(e) => setForm((prev) => ({ ...prev, worker_command_guard_enabled: Boolean(e.checked) }))}
              />
              <label htmlFor="worker_command_guard_enabled" style={{ fontSize: '0.85rem' }}>
                <strong>Schutzgeländer aktiv</strong>
                <br />
                Ein gesperrter Befehl bricht nur diesen Befehl ab, nicht den Lauf, und erscheint im Lauf als Zwischenfall.
                Eigene Container und Compose-Projekte sind erlaubt, wenn ihr Name den Worktree-Namen enthält.
              </label>
            </div>
            <div>
              <label htmlFor="worker_command_guard_allowed_containers" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Zusätzlich erlaubte Container/Compose-Projekte (Muster je Zeile)
              </label>
              <InputTextarea
                id="worker_command_guard_allowed_containers"
                value={form.worker_command_guard_allowed_containers ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, worker_command_guard_allowed_containers: e.target.value }))}
                rows={3}
                maxLength={4000}
                disabled={!(form.worker_command_guard_enabled ?? true)}
                placeholder="z. B. testdb-{slug}"
                style={{ width: '100%' }}
              />
              <small className="text-600">Platzhalter * und {'{slug}'} (Name des Task-Worktrees). Leer = nur eigene Task-Container.</small>
            </div>
            <div>
              <label htmlFor="worker_command_guard_write_paths" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Zusätzlich beschreibbare Pfade außerhalb des Worktrees (einer je Zeile)
              </label>
              <InputTextarea
                id="worker_command_guard_write_paths"
                value={form.worker_command_guard_write_paths ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, worker_command_guard_write_paths: e.target.value }))}
                rows={2}
                maxLength={4000}
                disabled={!(form.worker_command_guard_enabled ?? true)}
                placeholder="z. B. /opt/build-cache"
                style={{ width: '100%' }}
              />
              <small className="text-600">Temp-Verzeichnisse und übliche Caches (~/.cache, ~/.npm) sind immer erlaubt.</small>
            </div>
          </div>
        </Card>

        <Card
          title="Worker-Profile & Routing"
          subTitle="CLI-Adapter, Ausführungsziel und Standardwahl je Einsatzzweck"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div className="flex flex-column gap-3">
            {workerProfilesLockReason && (
              <div className="flex flex-wrap align-items-center gap-2">
                <Message
                  severity="warn"
                  text={`Entfernte CLI-Worker sind im aktuellen Betriebsprofil deaktiviert (${workerProfilesLockReason}).`}
                />
                <Tag icon="pi pi-lock" value={workerProfilesLockReason} severity="warning" />
              </div>
            )}
            <Message severity="info" text="Profile beschreiben Adapter, Ziel und Modell. Ohne Modell gilt die Config-Datei der CLI auf dem Worker. Mehrere Profile mit demselben Adapter sind erlaubt, z. B. „Claude Opus“ und „Claude Sonnet“. Zugangsdaten bleiben beim CLI-Konto oder im Secret-Store." />
            {workerModelsError && !workerProfilesLockReason && (
              <div className="flex align-items-center gap-2 flex-wrap" data-testid="worker-models-hint">
                <Message severity="warn" text={`Modellliste unvollständig: ${workerModelsError} Modelle lassen sich trotzdem frei eintragen.`} />
                <Button type="button" label="Neu laden" icon="pi pi-refresh" text size="small" loading={workerModelsLoading} onClick={() => void loadWorkerModels(true)} />
              </div>
            )}
            {editableCliProfiles.map((profile) => (
              <div key={profile.id} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 12rem), 1fr))', alignItems: 'end', gap: '0.75rem', border: '1px solid var(--surface-border)', borderRadius: '6px', padding: '0.75rem', minWidth: 0, opacity: workerProfilesLockReason ? 0.65 : 1 }}>
                <div style={{ minWidth: 0 }}>
                  <label className="block font-semibold text-sm mb-1" htmlFor={`worker-name-${profile.id}`}>Name</label>
                  <InputText id={`worker-name-${profile.id}`} value={profile.name} disabled={Boolean(workerProfilesLockReason)} onChange={(e) => updateWorkerProfile(profile.id, { name: e.target.value })} style={{ width: '100%', minWidth: 0 }} />
                </div>
                <div style={{ minWidth: 0 }}>
                  <label className="block font-semibold text-sm mb-1" htmlFor={`worker-adapter-${profile.id}`}>Adapter</label>
                  <Dropdown inputId={`worker-adapter-${profile.id}`} value={profile.adapter} disabled={Boolean(workerProfilesLockReason)} options={AI_CLI_ADAPTER_OPTIONS} onChange={(e) => updateWorkerProfile(profile.id, e.value === profile.adapter ? {} : { adapter: e.value, model: '', fallback_model: '', reasoning_effort: '' })} style={{ width: '100%', minWidth: 0 }} />
                </div>
                <div style={{ minWidth: 0 }}>
                  <label className="block font-semibold text-sm mb-1" htmlFor={`worker-target-${profile.id}`}>Ausführungsziel</label>
                  <InputText id={`worker-target-${profile.id}`} value={profile.target} disabled={Boolean(workerProfilesLockReason)} onChange={(e) => updateWorkerProfile(profile.id, { target: e.target.value })} style={{ width: '100%', minWidth: 0 }} />
                </div>
                <div style={{ minWidth: 0 }}>
                  <label className="block font-semibold text-sm mb-1" htmlFor={`worker-purposes-${profile.id}`}>Einsetzbar für</label>
                  <MultiSelect inputId={`worker-purposes-${profile.id}`} value={profile.purposes} disabled={Boolean(workerProfilesLockReason)} options={AI_WORKER_PURPOSE_OPTIONS} optionLabel="label" optionValue="value" onChange={(e) => updateWorkerProfile(profile.id, { purposes: e.value })} display="chip" style={{ width: '100%', maxWidth: '100%' }} />
                </div>
                <div className="flex align-items-center justify-content-between gap-2" style={{ minWidth: 0, minHeight: '2.5rem' }}>
                  <label className="flex align-items-center gap-2 text-sm" htmlFor={`worker-enabled-${profile.id}`}>
                    <Checkbox inputId={`worker-enabled-${profile.id}`} checked={workerProfilesLockReason ? false : profile.enabled} disabled={Boolean(workerProfilesLockReason)} onChange={(e) => updateWorkerProfile(profile.id, { enabled: Boolean(e.checked) })} />
                    Aktiv
                  </label>
                  <Button type="button" icon="pi pi-trash" severity="danger" text disabled={Boolean(workerProfilesLockReason)} aria-label={`${profile.name} entfernen`} onClick={() => removeWorkerProfile(profile.id)} />
                </div>
                <WorkerProfileModelFields
                  profile={profile}
                  models={workerModels[profile.adapter]}
                  unsaved={JSON.stringify(savedProfile(profile.id) ?? null) !== JSON.stringify(profile)}
                  disabled={Boolean(workerProfilesLockReason)}
                  onChange={(patch) => updateWorkerProfile(profile.id, patch)}
                />
              </div>
            ))}
            <div className="flex justify-content-between align-items-center flex-wrap gap-2">
              <Button type="button" label="CLI-Profil hinzufügen" icon="pi pi-plus" outlined disabled={Boolean(workerProfilesLockReason)} onClick={addWorkerProfile} />
              <small className="text-600">Task-Chat-Mentions (z. B. @codex) erscheinen für aktive CLI-Profile mit dem Zweck „Allgemeine Aufgaben“.</small>
            </div>
            <div className="grid">
              {AI_WORKER_PURPOSE_OPTIONS.map((purpose) => (
                <div key={purpose.value} className="col-12 md:col-6">
                  <label className="block font-semibold text-sm mb-1" htmlFor={`worker-route-${purpose.value}`}>{purpose.label}</label>
                  <Dropdown
                    inputId={`worker-route-${purpose.value}`}
                    value={form.ai_worker_routes?.[purpose.value] ?? settings.ai_worker_routes?.[purpose.value] ?? ''}
                    options={workerProfileOptions}
                    optionLabel="label"
                    optionValue="value"
                    placeholder="Ausführungs-CLI wählen"
                    disabled={Boolean(workerProfilesLockReason)}
                    onChange={(e) => setForm((prev) => ({
                      ...prev,
                      ai_worker_routes: { ...(prev.ai_worker_routes ?? settings.ai_worker_routes ?? {}), [purpose.value]: e.value },
                    }))}
                    className="w-full"
                  />
                </div>
              ))}
              <div className="col-12 md:col-6">
                <label className="block font-semibold text-sm mb-1" htmlFor="worker-route-SERVICEDESK">Service-Desk-Analyse</label>
                <Dropdown
                  inputId="worker-route-SERVICEDESK"
                  value={form.ai_worker_routes?.SERVICEDESK ?? settings.ai_worker_routes?.SERVICEDESK ?? ''}
                  options={workerProfileOptions}
                  optionLabel="label"
                  optionValue="value"
                  placeholder="Google Antigravity CLI, bei Fehlschlag Claude (wie bisher)"
                  showClear
                  disabled={Boolean(workerProfilesLockReason)}
                  onChange={(e) => setForm((prev) => {
                    const routes: Record<string, string> = { ...(prev.ai_worker_routes ?? settings.ai_worker_routes ?? {}) };
                    if (e.value) routes.SERVICEDESK = e.value;
                    else delete routes.SERVICEDESK;
                    return { ...prev, ai_worker_routes: routes as typeof settings.ai_worker_routes };
                  })}
                  className="w-full"
                />
                <small className="text-600">
                  Modell für die KI-Aufbereitung neuer Service-Desk-Tickets. Am Ticket lässt es sich abweichend wählen.
                </small>
              </div>
            </div>
          </div>
        </Card>

        <Card
          title="Infrastruktur-URLs"
          subTitle="Zentrale Endpunkte für Worker, Git/Forgejo und LiteLLM-Proxy"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label htmlFor="worker_host" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.5rem', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                <span>Worker Host / IP</span>
                {workerHostLockReason && <Tag icon="pi pi-lock" value={workerHostLockReason} severity="warning" />}
              </label>
              <InputText
                id="worker_host"
                value={form.worker_host ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, worker_host: e.target.value }))}
                placeholder="z. B. worker.example.org"
                disabled={Boolean(workerHostLockReason)}
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="forgejo_base_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Forgejo Basis-URL
              </label>
              <InputText
                id="forgejo_base_url"
                value={form.forgejo_base_url ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, forgejo_base_url: e.target.value }))}
                placeholder="z. B. https://git.example.org"
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="litellm_base_url" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                LiteLLM Proxy Basis-URL
              </label>
              <InputText
                id="litellm_base_url"
                value={form.litellm_base_url ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, litellm_base_url: e.target.value }))}
                placeholder="z. B. https://litellm.example.org/v1"
                style={{ width: '100%' }}
              />
            </div>
            <div className="flex align-items-center gap-2">
              <Checkbox inputId="confirm_credential_targets" checked={Boolean(form.confirm_credential_targets)}
                onChange={(e) => setForm((prev) => ({ ...prev, confirm_credential_targets: Boolean(e.checked) }))} />
              <label htmlFor="confirm_credential_targets">Worker- und LiteLLM-Zieladressen für gespeicherte Tokens bestätigen</label>
            </div>
            <small className="text-600">Zusätzliche Zieladressen müssen in der Betriebskonfiguration freigegeben sein.</small>
          </div>
        </Card>

        <Card
          title="Fachliche Defaults"
          subTitle="Vorbelegungen beim Erstellen neuer Tasks und für Freigabe-Aktionen"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label htmlFor="default_task_category" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Standard-Task-Kategorie
              </label>
              <Dropdown
                inputId="default_task_category"
                value={form.default_task_category ?? 'HOME_ASSISTANT'}
                options={CATEGORY_OPTIONS}
                onChange={(e) => setForm((prev) => ({ ...prev, default_task_category: e.value }))}
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="default_username" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Standard-Benutzer / Freigeber
              </label>
              <InputText
                id="default_username"
                value={form.default_username ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, default_username: e.target.value }))}
                placeholder="z. B. Product Owner"
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="default_training_audience" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Standard-Zielgruppe für Schulungsunterlagen
              </label>
              <InputText
                id="default_training_audience"
                value={form.default_training_audience ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, default_training_audience: e.target.value }))}
                placeholder="z. B. Endanwender & Support"
                style={{ width: '100%' }}
              />
            </div>

            <div>
              <label htmlFor="log_level" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Backend Log-Level (kikokon.log)
              </label>
              <Dropdown
                inputId="log_level"
                value={form.log_level ?? 'WARNING'}
                options={[
                  { label: 'WARNING (4xx / Warnungen & Fehler)', value: 'WARNING' },
                  { label: 'ERROR (Nur kritische Fehler / 5xx)', value: 'ERROR' },
                  { label: 'INFO (Alle Infos, Warnungen & Fehler)', value: 'INFO' },
                ]}
                onChange={(e) => setForm((prev) => ({ ...prev, log_level: e.value }))}
                style={{ width: '100%' }}
              />
            </div>

            {settings.updated_at && (
              <div style={{ fontSize: '0.8rem', color: 'var(--text-color-secondary)', marginTop: '0.25rem' }}>
                Zuletzt aktualisiert: {new Date(settings.updated_at).toLocaleString('de-AT')}
              </div>
            )}
          </div>
        </Card>

        <Card
          title="Erscheinungsbild"
          subTitle="Produktname, Farben, Logo und Favicon für diese Installation"
          style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
            <div>
              <label htmlFor="brand_product_name" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                Produktname (Browser-Tab)
              </label>
              <InputText
                id="brand_product_name"
                value={form.brand_product_name ?? ''}
                onChange={(e) => setForm((prev) => ({ ...prev, brand_product_name: e.target.value }))}
                placeholder={`z. B. ${DEFAULT_BRAND.productName}`}
                style={{ width: '100%' }}
              />
            </div>

            {([
              ['brand_primary_color', 'Primärfarbe (Buttons, Navigation)', DEFAULT_BRAND.primaryColor],
              ['brand_accent_color', 'Akzentfarbe (Hervorhebungen)', DEFAULT_BRAND.accentColor],
            ] as const).map(([field, label, fallback]) => {
              const value = form[field] ?? '';
              const valid = isHexColor(value);
              return (
                <div key={field}>
                  <label htmlFor={field} style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                    {label}
                  </label>
                  <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
                    <input
                      type="color"
                      aria-label={`${label} auswählen`}
                      value={valid ? value : fallback}
                      onChange={(e) => setForm((prev) => ({ ...prev, [field]: e.target.value.toUpperCase() }))}
                      style={{ width: '2.75rem', height: '2.5rem', padding: 0, border: '1px solid var(--surface-border)', borderRadius: '6px', background: 'none', cursor: 'pointer' }}
                    />
                    <InputText
                      id={field}
                      value={value}
                      onChange={(e) => setForm((prev) => ({ ...prev, [field]: e.target.value.trim() }))}
                      placeholder={`z. B. ${fallback}`}
                      invalid={!!value && !valid}
                      style={{ flex: 1, fontFamily: 'monospace' }}
                    />
                    <Button
                      type="button"
                      icon="pi pi-undo"
                      className="p-button-text"
                      tooltip="Standardfarbe"
                      aria-label="Standardfarbe verwenden"
                      onClick={() => setForm((prev) => ({ ...prev, [field]: fallback }))}
                    />
                  </div>
                  {!!value && !valid && (
                    <small style={{ color: 'var(--status-error)' }}>Bitte als Hex-Wert angeben, z. B. {fallback}.</small>
                  )}
                </div>
              );
            })}

            {([
              ['brand_logo_data_url', 'Logo (Seitenleiste, Querformat)', DEFAULT_BRAND.logoUrl],
              ['brand_mark_data_url', 'Favicon / App-Symbol (quadratisch)', DEFAULT_BRAND.markUrl],
            ] as const).map(([field, label, fallback]) => {
              const custom = form[field] || '';
              const inputId = `${field}_file`;
              return (
                <div key={field}>
                  <label htmlFor={inputId} style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
                    {label}
                  </label>
                  <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
                    <div
                      style={{
                        width: field === 'brand_logo_data_url' ? '180px' : '48px',
                        height: '48px',
                        border: '1px solid var(--surface-border)',
                        borderRadius: '6px',
                        background: 'var(--surface-card)',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        padding: '4px',
                      }}
                    >
                      <img src={custom || fallback} alt="" style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' }} />
                    </div>
                    <input
                      id={inputId}
                      type="file"
                      accept="image/png,image/jpeg,image/webp,image/svg+xml"
                      onChange={handleBrandImage(field)}
                      style={{ fontSize: '0.8rem', maxWidth: '100%' }}
                    />
                    {custom && (
                      <Button
                        type="button"
                        label="Standard verwenden"
                        icon="pi pi-times"
                        className="p-button-text p-button-sm"
                        onClick={() => setForm((prev) => ({ ...prev, [field]: '' }))}
                      />
                    )}
                  </div>
                </div>
              );
            })}

            <div style={{ fontSize: '0.8rem', color: 'var(--text-color-secondary)' }}>
              Bilder bis 500 KB (PNG, JPG, WebP oder SVG). Änderungen werden nach dem Speichern für alle sofort sichtbar.
            </div>
          </div>
        </Card>
      </div>
    </form>

      <WriteProtectionSettings profileLockedReason={writeProtectionLockReason} />

      <Card
        title="Rollenprofile"
        subTitle="Startseite und sichtbare Menüpunkte je Rolle (Änderungen nur für Administrator und Architekt; Zusatzpunkte bleiben unverändert)"
        style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}
      >
        <DataTable
          value={roleProfiles}
          dataKey="key"
          loading={roleProfilesLoading}
          emptyMessage="Keine Rollenprofile gefunden."
          size="small"
          stripedRows
          responsiveLayout="scroll"
        >
          <Column
            field="key"
            header="Rolle"
            body={(row: RoleProfile) => <Tag value={row.key} severity="info" />}
            style={{ width: '11rem' }}
          />
          <Column field="label" header="Bezeichnung" style={{ minWidth: '12rem' }} />
          <Column
            field="start_route"
            header="Startseite"
            body={(row: RoleProfile) => <span>{formatRouteLabel(row.start_route, row)}</span>}
            style={{ minWidth: '13rem' }}
          />
          <Column
            field="hidden_routes"
            header="Ausgeblendete Punkte"
            body={(row: RoleProfile) =>
              row.hidden_routes && row.hidden_routes.length > 0 ? (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem' }}>
                  {row.hidden_routes.map((route) => (
                    <Tag key={route} value={NAV_LABEL_BY_ROUTE[route] || route} severity="warning" />
                  ))}
                </div>
              ) : (
                <span style={{ color: 'var(--text-color-secondary)', fontSize: '0.85rem' }}>Keine</span>
              )
            }
          />
          <Column
            header="Aktion"
            body={(row: RoleProfile) => (
              <Button
                type="button"
                label="Bearbeiten"
                icon="pi pi-pencil"
                size="small"
                outlined
                onClick={() => openEditProfileDialog(row)}
              />
            )}
            style={{ width: '9rem', textAlign: 'right' }}
          />
        </DataTable>
      </Card>

      <Dialog
        header={editingProfile ? `Rollenprofil bearbeiten: ${editingProfile.key}` : 'Rollenprofil bearbeiten'}
        visible={Boolean(editingProfile)}
        onHide={closeEditProfileDialog}
        style={{ width: '92vw', maxWidth: '540px' }}
        dismissableMask={!savingProfile}
        footer={
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.5rem' }}>
            <Button
              type="button"
              label="Abbrechen"
              severity="secondary"
              outlined
              disabled={savingProfile}
              onClick={closeEditProfileDialog}
            />
            <Button
              type="button"
              label="Speichern"
              icon="pi pi-check"
              loading={savingProfile}
              onClick={handleSaveRoleProfile}
            />
          </div>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <div>
            <label htmlFor="role_profile_label" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Bezeichnung
            </label>
            <InputText
              id="role_profile_label"
              value={editLabel}
              onChange={(e) => setEditLabel(e.target.value)}
              placeholder="z. B. Infrastruktur/Betrieb"
              style={{ width: '100%' }}
            />
          </div>

          <div>
            <label htmlFor="role_profile_start_route" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Startseite
            </label>
            <Dropdown
              inputId="role_profile_start_route"
              value={editStartRoute}
              options={startRouteOptions}
              onChange={(e) => setEditStartRoute(e.value)}
              placeholder="Startseite wählen"
              style={{ width: '100%' }}
            />
          </div>

          <div>
            <label htmlFor="role_profile_hidden_routes" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
              Ausgeblendete Menüpunkte
            </label>
            <MultiSelect
              inputId="role_profile_hidden_routes"
              value={editHiddenRoutes}
              options={NAV_ROUTE_ITEMS.map((item) => ({ label: item.label, value: item.value }))}
              onChange={(e) => setEditHiddenRoutes(Array.isArray(e.value) ? e.value : [])}
              display="chip"
              filter
              placeholder="Menüpunkte zum Ausblenden wählen..."
              style={{ width: '100%' }}
            />
          </div>

          <div style={{ fontSize: '0.8rem', color: 'var(--text-color-secondary)' }}>
            Zusätzliche Navigationspunkte (<code>extra_nav</code>) werden systemseitig verwaltet und beim Speichern nicht überschrieben.
          </div>
        </div>
      </Dialog>
    </div>
  );
};
