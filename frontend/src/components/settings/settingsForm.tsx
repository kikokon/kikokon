import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { Dispatch, ReactNode, SetStateAction } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Message } from 'primereact/message';
import { api } from '../../api/client';
import { useSettings } from '../../context/SettingsContext';
import { useUser } from '../../context/UserContext';
import type {
  OperatingProfileInfo,
  OperatingProfileName,
  OperatingStageName,
  ManagedWorker,
  SystemSettings,
  SystemSettingsUpdate,
} from '../../types';
import { canManageSettings } from '../../utils/permissions';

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

const TARGET_FIELDS = ['worker_host', 'litellm_base_url'] as const;

/** Gespeicherter Stand aller Felder der Ebene „Anwendung“. */
export function settingsFormValues(settings: SystemSettings): SystemSettingsUpdate {
  return {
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
    concept_file_requests_max: settings.concept_file_requests_max ?? 2,
    situation_max_chars: settings.situation_max_chars,
    situation_action_roles: settings.situation_action_roles ?? ['PRODUCT_OWNER', 'ARCHITECT', 'LEAD_ARCHITECT', 'ADMIN'],
    followup_tasks_max_per_run: settings.followup_tasks_max_per_run ?? 3,
    ai_prompt_task_comments_max: settings.ai_prompt_task_comments_max ?? 10,
    ai_prompt_blocker_results_max: settings.ai_prompt_blocker_results_max ?? 3,
    ai_prompt_blocker_result_chars: settings.ai_prompt_blocker_result_chars ?? 2000,
    comment_ai_timeout_seconds: settings.comment_ai_timeout_seconds ?? 240,
    forgejo_mergeable_wait_seconds: settings.forgejo_mergeable_wait_seconds ?? 20,
    ai_cli_idle_exit_seconds: settings.ai_cli_idle_exit_seconds ?? 90,
    codex_quota_interval_minutes: settings.codex_quota_interval_minutes ?? 10,
    login_address_limit: settings.login_address_limit ?? 30,
    login_pair_limit: settings.login_pair_limit ?? 5,
    login_window_seconds: settings.login_window_seconds ?? 15,
    repo_context_max_bytes: settings.repo_context_max_bytes ?? 60000,
    worker_wake_interval_seconds: settings.worker_wake_interval_seconds ?? 60,
    worktree_prepare_max_timeouts: settings.worktree_prepare_max_timeouts ?? 3,
    maintenance_reminder_hours: settings.maintenance_reminder_hours ?? 4,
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
    ci_runner_wait_minutes: settings.ci_runner_wait_minutes ?? 15,
    automation_require_test_evidence: settings.automation_require_test_evidence ?? true,
    automation_halt_all_incidents: settings.automation_halt_all_incidents ?? false,
    automation_default_skill: settings.automation_default_skill || 'test-driven-development',
    release_auto_merge_enabled: settings.release_auto_merge_enabled ?? true,
    merge_require_verify_evidence: settings.merge_require_verify_evidence ?? true,
    verify_run_timeout_minutes: settings.verify_run_timeout_minutes ?? 20,
    verify_run_wait_minutes: settings.verify_run_wait_minutes ?? 180,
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
    worker_change_check_hours: settings.worker_change_check_hours ?? 24,
    solo_mode_enabled: settings.solo_mode_enabled ?? false,
    organisation_name: settings.organisation_name ?? '',
    other_installations: settings.other_installations ?? [],
    worker_scaling_enabled: settings.worker_scaling_enabled ?? false,
    worker_scaling_min: settings.worker_scaling_min ?? 1,
    worker_scaling_max: settings.worker_scaling_max ?? 1,
    worker_command_guard_enabled: settings.worker_command_guard_enabled ?? true,
    worker_command_guard_allowed_containers: settings.worker_command_guard_allowed_containers ?? '',
    worker_command_guard_write_paths: settings.worker_command_guard_write_paths ?? '',
    worker_check_allowed_commands:
      settings.worker_check_allowed_commands ?? 'npm run audit:ui\nnpm run verify\nmanage.py check\nmanage.py test',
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
    confirm_credential_targets: false,
  };
}

const differs = (a: unknown, b: unknown) => JSON.stringify(a) !== JSON.stringify(b);

/** Nur die Werte, die vom gespeicherten Stand abweichen. */
function changedValues(form: SystemSettingsUpdate, saved: SystemSettingsUpdate): SystemSettingsUpdate {
  return Object.fromEntries(
    Object.entries(form).filter(([key, value]) => differs(value, saved[key as keyof SystemSettingsUpdate])),
  ) as SystemSettingsUpdate;
}

type Feedback = { severity: 'success' | 'error'; text: string } | null;

interface SettingsFormValue {
  workers: ManagedWorker[] | null;
  setWorkers: Dispatch<SetStateAction<ManagedWorker[] | null>>;
  /** Lädt die Liste beim ersten Öffnen eines Bereichs, der sie braucht. */
  requestWorkers: () => void;
  reloadWorkers: () => void;
  workerLoadError: boolean;
  workersLoading: boolean;
  /** Offener Worker im Formular: `null` = neuer Worker, `undefined` = Formular geschlossen */
  editingWorker: ManagedWorker | null | undefined;
  setEditingWorker: Dispatch<SetStateAction<ManagedWorker | null | undefined>>;
  /** Ungespeicherte Angaben im Worker-Formular. Die Werte selbst (auch das Token) bleiben im Formular (TW-810). */
  workerDirty: boolean;
  setWorkerDirty: Dispatch<SetStateAction<boolean>>;
  showWorkerHost: boolean;
  /** Ohne Proxy-Anmeldung wirkungslos, deshalb dort nur mit vorhandenen Einträgen sichtbar (TW-831). */
  showInstallations: boolean;
  settings: SystemSettings;
  form: SystemSettingsUpdate;
  setForm: (update: (prev: SystemSettingsUpdate) => SystemSettingsUpdate) => void;
  /** Namen der Felder mit ungespeicherten Änderungen */
  changedFields: string[];
  canManage: boolean;
  operatingProfile: OperatingProfileInfo;
  lockReason: (field: string) => string | undefined;
  feedback: Feedback;
  setFeedback: Dispatch<SetStateAction<Feedback>>;
  save: () => Promise<void>;
  saving: boolean;
  reset: () => Promise<void>;
  resetting: boolean;
  loading: boolean;
}

const SettingsFormContext = createContext<SettingsFormValue | null>(null);

export function useSettingsForm(): SettingsFormValue {
  const value = useContext(SettingsFormContext);
  if (!value) throw new Error('useSettingsForm braucht SettingsFormProvider.');
  return value;
}

/** Gemeinsamer Formularzustand der Ebene „Anwendung“ für alle Bereiche. */
export function SettingsFormProvider({ children }: { children: ReactNode }) {
  const { settings, loading, saveSettings, resetSettings } = useSettings();
  const { currentUser, session } = useUser();
  const canManage = canManageSettings(currentUser.role);
  const [workers, setWorkers] = useState<ManagedWorker[] | null>(null);
  const [workerRequest, setWorkerRequest] = useState(0);
  const requestWorkers = useCallback(() => setWorkerRequest((count) => count || 1), []);
  const reloadWorkers = useCallback(() => setWorkerRequest((count) => count + 1), []);
  const [workersLoading, setWorkersLoading] = useState(false);
  const [editingWorker, setEditingWorker] = useState<ManagedWorker | null>();
  const [workerDirty, setWorkerDirty] = useState(false);
  const [workerLoadError, setWorkerLoadError] = useState(false);
  const showWorkerHost = canManage && !workerLoadError && !workers?.length;
  const showInstallations = session?.via === 'proxy' || Boolean(settings.organisation_name || settings.other_installations?.length);

  useEffect(() => {
    if (!canManage) {
      setWorkers(null);
      setWorkersLoading(false);
      return;
    }
    if (!workerRequest) return;
    let active = true;
    setWorkersLoading(true);
    api.listWorkers().then((list) => {
      if (!active) return;
      setWorkers(list);
      setWorkerLoadError(false);
    }).catch(() => {
      if (active) setWorkerLoadError(true);
    }).finally(() => {
      if (active) setWorkersLoading(false);
    });
    return () => { active = false; };
  }, [canManage, workerRequest]);
  // Nur die Änderungen werden gemerkt: So überschreibt eine Aktualisierung im Hintergrund keine Eingaben.
  const [changes, setChanges] = useState<SystemSettingsUpdate>({});
  const [saving, setSaving] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [healthFallback, setHealthFallback] = useState<{
    profile: OperatingProfileName;
    stage: OperatingStageName;
  } | null>(null);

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

  const saved = useMemo(() => settingsFormValues(settings), [settings]);
  const form = useMemo(() => ({ ...saved, ...changes }), [saved, changes]);
  const setForm = useCallback(
    (update: (prev: SystemSettingsUpdate) => SystemSettingsUpdate) => {
      if (!canManage) return;
      setChanges((prev) => changedValues(update({ ...saved, ...prev }), saved));
    },
    [saved, canManage],
  );
  const pending = useMemo(
    () => Object.fromEntries(Object.entries(changedValues(form, saved)).filter(([key]) =>
      !lockReason(key) && (key !== 'worker_host' || showWorkerHost)
    )) as SystemSettingsUpdate,
    [form, saved, lockReason, showWorkerHost],
  );
  const changedFields = useMemo(() => Object.keys(pending), [pending]);

  const save = async () => {
    if (saving || changedFields.length === 0) return;
    setSaving(true);
    setFeedback(null);
    const payload: SystemSettingsUpdate = { ...pending };
    if (payload.confirm_credential_targets) {
      // Das Backend bestätigt nur Zieladressen, die in derselben Anfrage stehen.
      for (const field of TARGET_FIELDS) {
        if (!lockReason(field) && (field !== 'worker_host' || showWorkerHost)) payload[field] = form[field];
      }
    }
    try {
      await saveSettings(payload);
      // Eingaben, die während des Speicherns dazukamen, bleiben erhalten.
      setChanges((prev) => changedValues(prev, payload));
      setFeedback({ severity: 'success', text: 'Einstellungen gespeichert und direkt aktiv.' });
    } catch (err: unknown) {
      setFeedback({ severity: 'error', text: (err instanceof Error && err.message) || 'Speichern fehlgeschlagen.' });
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    setResetting(true);
    setFeedback(null);
    try {
      await resetSettings();
      setChanges({});
      setFeedback({ severity: 'success', text: 'Alle Einstellungen auf Standardwerte zurückgesetzt.' });
    } catch (err: unknown) {
      setFeedback({ severity: 'error', text: (err instanceof Error && err.message) || 'Zurücksetzen fehlgeschlagen.' });
    } finally {
      setResetting(false);
    }
  };

  return (
    <SettingsFormContext.Provider
      value={{
        workers, setWorkers, requestWorkers, reloadWorkers, workerLoadError, workersLoading, showWorkerHost, showInstallations,
        editingWorker, setEditingWorker, workerDirty, setWorkerDirty,
        settings, form, setForm, changedFields, canManage, operatingProfile, lockReason,
        feedback, setFeedback, save, saving, reset, resetting, loading,
      }}
    >
      {children}
    </SettingsFormContext.Provider>
  );
}

export function SettingsCard({ title, subTitle, children }: { title: string; subTitle?: string; children: ReactNode }) {
  return (
    <Card title={title} subTitle={subTitle} style={{ borderRadius: '10px', border: '1px solid var(--surface-border)' }}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>{children}</div>
    </Card>
  );
}

/** Meldung und neuer Versuch, wenn die Worker-Liste nicht lädt (TW-810). */
export function WorkerLoadError() {
  const { workerLoadError, workersLoading, reloadWorkers } = useSettingsForm();
  if (!workerLoadError) return null;
  return (
    <div className="flex flex-wrap align-items-center gap-2">
      <Message severity="error" text="Worker-Liste konnte nicht geladen werden." />
      <Button type="button" label="Erneut laden" icon="pi pi-refresh" size="small" outlined loading={workersLoading} onClick={reloadWorkers} />
    </div>
  );
}

/** Kennzeichnet Teile, die nicht über „Änderungen speichern“ laufen. */
export function SavesDirectly() {
  return (
    <p className="m-0 text-sm text-600">
      <i className="pi pi-bolt mr-1" aria-hidden="true" />
      Änderungen in diesem Bereich speichern Sie direkt beim jeweiligen Eintrag.
    </p>
  );
}
