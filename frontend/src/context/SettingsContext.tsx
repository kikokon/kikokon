import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { api } from '../api/client';
import type { AuthStatus, SystemSettings, SystemSettingsUpdate } from '../types';
import { DEFAULT_BRAND, applyBranding } from '../utils/branding';

export const DEFAULT_SYSTEM_SETTINGS: SystemSettings = {
  max_context_tokens: 60000,
  cost_per_1k_tokens_eur: 0.012,
  litellm_default_model: 'bedrock/anthropic.claude-3-5-sonnet',
  litellm_audit_model: 'bedrock/anthropic.claude-3-5-sonnet',
  prompt_retention_days: 90,
  concept_summary_trigger_chars: 30000,
  concept_recent_messages: 8,
  concept_doc_max_chars: 120000,
  concept_inventory_enabled: true,
  concept_inventory_git_url: '',
  concept_inventory_file: 'INVENTAR.md',
  concept_inventory_max_chars: 24000,
  concept_cli_prompt_max_bytes: 100000,
  concept_file_requests_max: 2,
  situation_max_chars: 12000,
  situation_action_roles: ['PRODUCT_OWNER', 'ARCHITECT', 'LEAD_ARCHITECT', 'ADMIN'],
  followup_tasks_max_per_run: 3,
  ai_prompt_task_comments_max: 10,
  ai_prompt_blocker_results_max: 3,
  ai_prompt_blocker_result_chars: 2000,
  comment_ai_timeout_seconds: 240,
  forgejo_mergeable_wait_seconds: 20,
  ai_cli_idle_exit_seconds: 90,
  codex_quota_interval_minutes: 10,
  login_address_limit: 30,
  login_pair_limit: 5,
  login_window_seconds: 15,
  repo_context_max_bytes: 60000,
  worker_wake_interval_seconds: 60,
  worktree_prepare_max_timeouts: 3,
  maintenance_reminder_hours: 4,
  overlap_check_enabled: true,
  overlap_allow_parallel: true,
  overlap_doc_file_patterns: '*.md',
  overlap_quota_fallback_enabled: true,
  overlap_auto_start_enabled: true,
  overlap_rework_skip_enabled: true,
  overlap_partner_sync_enabled: true,
  pi_diagnose_max_chars: 6000,
  sbom_max_upload_kb: 10240,
  automation_run_timeout_minutes: 20,
  automation_timeout_completion_enabled: true,
  automation_ci_wait_minutes: 30,
  ci_runner_wait_minutes: 15,
  automation_require_test_evidence: true,
  automation_default_skill: 'test-driven-development',
  release_auto_merge_enabled: true,
  merge_require_verify_evidence: true,
  verify_run_timeout_minutes: 20,
  verify_run_wait_minutes: 180,
  apex_keepalive_days: 6,
  brainstorm_timeout_minutes: 10,
  whiteboard_max_mb: 8,
  diagram_suggestion_timeout_minutes: 10,
  public_roadmap_blocklist: '',
  public_roadmap_intro: '',
  public_text_timeout_minutes: 10,
  notify_enabled: false,
  notify_base_url: '',
  notify_instance_name: '',
  notify_webhook_allowed_hosts: '',
  notify_webpush_contact: '',
  notify_webpush_allowed_hosts: '',
  skill_instruction_max_chars: 6000,
  speech_input_enabled: false,
  speech_input_language: 'de-DE',
  grooming_max_tasks: 80,
  grooming_description_chars: 400,
  automation_auto_sync_enabled: true,
  release_order_check_enabled: true,
  release_order_allow_override: true,
  code_map_max_files: 5000,
  ai_attachments_max_count: 10,
  ai_attachments_max_mb: 20,
  default_budget_sp: 25,
  worker_idle_threshold_minutes: 15,
  ui_polling_seconds: 30,
  preview_static_max_slots: 6,
  preview_static_ttl_hours: 48,
  preview_backend_max_slots: 1,
  preview_backend_ttl_hours: 4,
  worker_change_check_hours: 24,
  solo_mode_enabled: false,
  organisation_name: '',
  other_installations: [],
  worker_scaling_enabled: false,
  worker_scaling_min: 1,
  worker_scaling_max: 1,
  worker_command_guard_enabled: true,
  worker_command_guard_allowed_containers: '',
  worker_command_guard_write_paths: '',
  worker_check_allowed_commands: 'npm run audit:ui\nnpm run verify\nmanage.py check\nmanage.py test',
  worker_host: '',
  forgejo_base_url: '',
  litellm_base_url: 'http://litellm:4000/v1',
  ai_worker_profiles: [
    { id: 'worker-agy', name: 'Google Antigravity CLI', kind: 'CLI', target: 'Worker', adapter: 'agy', enabled: true, purposes: ['IMPLEMENTATION', 'CODE_REVIEW', 'TROUBLESHOOT', 'YAML_GEN', 'ANALYSIS', 'CUSTOM'], auth_mode: 'Google-Konto' },
    { id: 'worker-claude', name: 'Claude Code CLI', kind: 'CLI', target: 'Worker', adapter: 'claude', enabled: true, purposes: ['IMPLEMENTATION', 'CODE_REVIEW', 'TROUBLESHOOT', 'YAML_GEN', 'ANALYSIS', 'CUSTOM'], auth_mode: 'Claude-Konto' },
    { id: 'worker-gemini', name: 'Gemini CLI', kind: 'CLI', target: 'Worker', adapter: 'gemini', enabled: true, purposes: ['IMPLEMENTATION', 'CODE_REVIEW', 'TROUBLESHOOT', 'YAML_GEN', 'ANALYSIS', 'CUSTOM'], auth_mode: 'Google-Konto' },
    { id: 'worker-codex', name: 'Codex CLI', kind: 'CLI', target: 'Worker', adapter: 'codex', enabled: true, purposes: ['IMPLEMENTATION', 'CODE_REVIEW', 'TROUBLESHOOT', 'ANALYSIS', 'CUSTOM'], auth_mode: 'ChatGPT-Subscription' },
  ],
  ai_worker_routes: { IMPLEMENTATION: 'worker-agy', CODE_REVIEW: 'worker-claude', TROUBLESHOOT: 'worker-gemini', YAML_GEN: 'worker-agy', ANALYSIS: 'worker-claude', CUSTOM: 'worker-agy' },
  default_task_category: 'HOME_ASSISTANT',
  default_username: '',
  default_training_audience: 'Endanwender & Support',
  log_level: 'WARNING',
  brand_product_name: DEFAULT_BRAND.productName,
  brand_primary_color: DEFAULT_BRAND.primaryColor,
  brand_accent_color: DEFAULT_BRAND.accentColor,
  brand_logo_data_url: '',
  brand_mark_data_url: '',
  updated_at: '',
};

interface SettingsContextValue {
  settings: SystemSettings;
  loading: boolean;
  refreshSettings: () => Promise<void>;
  saveSettings: (updates: SystemSettingsUpdate) => Promise<SystemSettings>;
  resetSettings: () => Promise<SystemSettings>;
}

const SettingsContext = createContext<SettingsContextValue>({
  settings: DEFAULT_SYSTEM_SETTINGS,
  loading: false,
  refreshSettings: async () => {},
  saveSettings: async () => DEFAULT_SYSTEM_SETTINGS,
  resetSettings: async () => DEFAULT_SYSTEM_SETTINGS,
});

export const SettingsProvider: React.FC<{ children: React.ReactNode; session?: AuthStatus }> = ({ children, session }) => {
  const [settings, setSettings] = useState<SystemSettings>(() => ({
    ...DEFAULT_SYSTEM_SETTINGS,
    brand_product_name: session?.brand_product_name || DEFAULT_BRAND.productName,
    brand_logo_data_url: session?.brand_logo_data_url || '',
  }));
  const canReadSettings = !session || session.role === 'ADMIN';
  const [loading, setLoading] = useState<boolean>(true);

  const refreshSettings = useCallback(async () => {
    try {
      if (canReadSettings) setSettings(await api.getSettings());
    } catch {
      // Fallback auf sichere Defaults bei Offline/Init
    } finally {
      setLoading(false);
    }
  }, [canReadSettings]);

  useEffect(() => {
    refreshSettings();
  }, [refreshSettings]);

  // Erscheinungsbild (Farben, Favicon, Titel) bei jeder Änderung anwenden
  useEffect(() => {
    applyBranding(settings);
  }, [
    settings.brand_product_name,
    settings.brand_primary_color,
    settings.brand_accent_color,
    settings.brand_mark_data_url,
  ]);

  const saveSettings = useCallback(async (updates: SystemSettingsUpdate) => {
    const updated = await api.updateSettings(updates);
    setSettings(updated);
    return updated;
  }, []);

  const resetSettings = useCallback(async () => {
    const reset = await api.resetSettings();
    setSettings(reset);
    return reset;
  }, []);

  return (
    <SettingsContext.Provider
      value={{
        settings,
        loading,
        refreshSettings,
        saveSettings,
        resetSettings,
      }}
    >
      {children}
    </SettingsContext.Provider>
  );
};

export function useSettings(): SettingsContextValue {
  return useContext(SettingsContext);
}
