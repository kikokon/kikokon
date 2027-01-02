export type TaskStatus = 'TODO' | 'REFINEMENT' | 'IN_PROGRESS' | 'REVIEW' | 'APPROVED' | 'BLOCKED' | 'DONE' | 'CLOSED' | 'WONT_DO';
export type TaskLinkType = 'BLOCKS' | 'RELATES_TO' | 'DUPLICATES';
/** Beziehung aus Sicht des offenen Tasks; BLOCKED_BY („hängt ab von“) wird als Gegenrichtung von BLOCKS gespeichert. */
export type TaskLinkRelation = TaskLinkType | 'BLOCKED_BY';
export interface TaskPendingLink {
  other_task_id: string;
  relation: TaskLinkRelation;
}

export interface TaskLink {
  id: string;
  direction: 'OUTGOING' | 'INCOMING';
  link_type: TaskLinkType;
  relation_label: string;
  related_task_id: string;
  related_task_key?: string;
  related_task_title: string;
  related_task_status: string;
  created_at: string;
}

export interface TaskAttachment {
  id: string;
  task_id?: string | null;
  thread_id?: string | null;
  ticket_id?: string | null;
  filename: string;
  content_type: string;
  size_bytes: number;
  url: string;
  created_at: string;
}

export interface MentionAgentTarget {
  handle: string;
  label: string;
  icon: string;
}
export type TaskPriority = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
export type TaskCategory = 
  | 'FEATURE_FULLSTACK'
  | 'BUGFIX'
  | 'BACKEND_SERVICE' 
  | 'FRONTEND_UI' 
  | 'KUBERNETES_DEVOPS' 
  | 'DATABASE_MIGRATION' 
  | 'SECURITY_COMPLIANCE' 
  | 'HOME_ASSISTANT' 
  | 'ESPHOME' 
  | 'NODE_RED' 
  | 'HARDWARE' 
  | 'GENERAL';

export type SnippetType = 
  | 'BACKEND_CODE'
  | 'FRONTEND_CODE'
  | 'OPENAPI_SPEC'
  | 'K8S_MANIFEST'
  | 'SQL_MIGRATION'
  | 'HA_AUTOMATION' 
  | 'HA_SCRIPT' 
  | 'ESPHOME_YAML' 
  | 'MICROPYTHON' 
  | 'NODE_RED_FLOW' 
  | 'GENERIC_YAML';

export interface CodeSnippet {
  id: string;
  task_id: string;
  snippet_type: SnippetType;
  title: string;
  code_content: string;
  is_valid_yaml: boolean;
  validation_errors: string[];
  created_at: string;
  updated_at: string;
}

export type TaskRequiredSkill =
  | 'none'
  | 'grill-me'
  | 'test-driven-development'
  | 'systematic-debugging'
  | 'verification-audit'
  | 'brainstorming-design'
  | 'refactoring-clean-code'
  // eigene oder importierte Skills (TW-11)
  | (string & {});

export type SkillPhase = 'REFINEMENT' | 'IMPLEMENTATION' | 'REVIEW' | 'ANY';

export interface SuperpowersSkill {
  id: string;
  name: string;
  phase?: SkillPhase;
  is_implementation_default?: boolean;
  token_weight: string;
  instruction: string;
  /** Fest eingebaut: nur Name und Text änderbar, nicht löschbar. */
  builtin?: boolean;
  /** Der Text eines eingebauten Skills wurde angepasst. */
  customized?: boolean;
  source?: string;
}

/** Skill in der Verwaltung (TW-11), auch abgeschaltete eigene. */
export interface ManagedSkill extends SuperpowersSkill {
  is_enabled?: boolean;
  updated_by?: string;
  updated_at?: string | null;
}

/** Umsetzung ändert Code; eine Prüfaufgabe liest nur, liefert einen Bericht und braucht keinen Pull-Request. */
export type TaskKind = 'UMSETZUNG' | 'PRUEFUNG';
export type TaskUiPhase = '' | 'DUMMY' | 'UMSETZUNG';

export interface DummyApprovalSummary {
  status: 'RUNNING' | 'DONE' | 'FAILED';
  round?: number;
  run_id?: string;
  proposal?: string;
  error?: string;
  model?: string;
  comment_count?: number;
  actor?: string;
  started_at?: string;
  finished_at?: string;
}

export interface LastRunNotice {
  status: string;
  cli_outcome: string;
  message: string;
  worktree_has_changes?: boolean | null;
  timeout_minutes?: number | null;
}

/** TW-341: Release als Filteroption im Aufgabenboard (Projekt- oder Anwendungsrelease). */
export interface TaskReleaseOption {
  project_id?: string | null;
  application_id?: string | null;
  id: string;
  version: string;
  title: string;
  status: string;
  scope: 'PROJECT' | 'APPLICATION';
  scope_name: string;
  /** Eindeutige Bezeichnung, z. B. „Anwendung Kasse · 1.0.0 – Frühling“. */
  label: string;
}

export interface Task {
  id: string;
  task_number?: number | null;
  task_key?: string;
  title: string;
  description: string;
  task_kind?: TaskKind;
  /** Die Überschneidungsprüfung läuft; bei konfliktfreiem Ergebnis wechselt der Task selbst nach „In Bearbeitung“. */
  start_pending?: boolean;
  status: TaskStatus;
  ui_phase?: TaskUiPhase;
  dummy_state?: {
    archived_pr?: { number?: number; url?: string; merged?: boolean };
    archived_prs?: Array<{ number?: number; url?: string; merged?: boolean; round?: number; dummy_release_id?: string | null }>;
    round?: number;
    approved_by?: string;
    approved_at?: string;
    dummy_release_id?: string;
    switch_task_number?: number;
    approval_summary?: DummyApprovalSummary;
  };
  priority: TaskPriority;
  category: TaskCategory;
  required_skill: TaskRequiredSkill;
  device_target: string;
  tags: string[];
  is_for_developer?: boolean;
  is_paused?: boolean;
  has_active_ai_run?: boolean;
  active_ai_run_id?: string | null;
  /** Nur beim Anlegen: Beziehungen, die gleich mit entstehen. */
  pending_links?: TaskPendingLink[];
  /** Es gab bereits einen abgeschlossenen KI-Lauf (Knopf → „KI-Nachbesserung“). */
  has_ai_result?: boolean;
  /** Verbrauch des letzten abgeschlossenen KI-Laufs (TW-578). */
  last_run_usage?: RunUsageInfo | null;
  /** Hinweis auf den Ausgang des letzten KI-Laufs, z. B. Zeitlimit (TW-709). */
  last_run_notice?: LastRunNotice | null;
  story_points?: number;
  position?: number | null;
  /** Reihenfolge im Release (TW-336), unabhängig von Thread-Position und Planschritt. */
  release_position?: number | null;
  /** Schlüssel aus dem Konzept-Umsetzungsplan (z. B. A1). */
  plan_key?: string;
  /** Schritt im Konzept-Umsetzungsplan (Abhängigkeiten zuerst). */
  plan_step?: number | null;
  completed_at?: string | null;
  snippet_count?: number;
  prompt_count?: number;
  snippets?: CodeSnippet[];
  project_id?: string | null;
  project_name?: string | null;
  /** Reparatur direkt an einer Anwendung: deren Repo hat bei der KI-Umsetzung Vorrang. */
  application_id?: string | null;
  application_name?: string | null;
  /** Backend: Für diesen Task ist ein Repo (Anwendung oder Projekt) für die KI-Umsetzung bekannt. */
  has_repo?: boolean;
  thread_id?: string | null;
  thread_title?: string | null;
  thread_key?: string;
  thread_status?: string;
  links?: TaskLink[];
  target_stage_id?: string | null;
  target_stage_name?: string | null;
  release_id?: string | null;
  release_version?: string | null;
  forgejo_issue_number?: number | null;
  forgejo_issue_url?: string;
  forgejo_pr_url?: string;
  forgejo_pr_number?: number | null;
  forgejo_pr_merged?: boolean;
  refined_at_commit?: string;
  created_at: string;
  updated_at: string;
}

export interface TaskFreshness {
  stale: boolean;
  changed_files: string[];
  since_commit: string;
  main_commit: string;
  message: string;
}

export interface BurndownStats {
  total_tasks: number;
  completed_tasks: number;
  open_tasks: number;
  total_points: number;
  completed_points: number;
  remaining_points: number;
  percent_done: number;
  human_tasks: number;
  ai_tasks: number;
}

export interface PromptLog {
  id: string;
  task_id?: string | null;
  thread_id?: string | null;
  thread_title?: string;
  model_name: string;
  prompt_purpose: string;
  system_prompt: string;
  user_prompt: string;
  response_text: string;
  tokens_used: number;
  duration_ms: number;
  created_at: string;
}

export interface PromptLogSummary {
  id: string;
  task_id?: string | null;
  model_name: string;
  prompt_purpose: string;
  prompt_preview: string;
  thread_id?: string | null;
  thread_title?: string;
  tokens_used: number;
  duration_ms: number;
  created_at: string;
}

export interface PromptLogPagedResponse {
  total: number;
  limit: number;
  offset: number;
  items: PromptLogSummary[];
  available_models: string[];
  available_purposes: string[];
}

export interface TeamPulseFeedback {
  id: string;
  submitter_role: 'DEVELOPER' | 'ARCHITECT' | 'OPERATOR' | 'PRODUCT_OWNER';
  friction_score: number;
  category: string;
  feedback_notes: string;
  ai_sentiment: 'POSITIVE' | 'NEUTRAL' | 'CRITICAL';
  created_at: string;
}

export interface OllamaStatus {
  is_online: boolean;
  base_url: string;
  default_model: string;
  available_models: string[];
  error?: string | null;
}

export interface BuildRun {
  id: string;
  commit_sha: string;
  commit_message: string;
  branch: string;
  workflow_name: string;
  status: 'PENDING' | 'IN_PROGRESS' | 'SUCCESS' | 'FAILURE';
  deployed_to_pi: boolean;
  image_tag: string;
  failed_job?: string;
  run_url?: string;
  duration_seconds: number;
  task_count: number;
  created_at: string;
  updated_at: string;
}

export interface PipelineStatus {
  latest_build: BuildRun | null;
  total_builds: number;
  success_rate_percent: number;
  current_commit_sha: string;
  is_deployed: boolean;
  backend_build?: string;
}

export interface MainBuildStatus {
  latest_main_build: BuildRun | null;
  latest_main_failed: boolean;
  staging_commit_sha: string;
  staging_commit_sha7: string;
  main_head_sha: string;
  main_head_sha7: string;
  staging_diverges: boolean;
  can_restart_main_build: boolean;
  restart_in_flight: boolean;
  last_dispatch_run_url: string;
  forgejo_error: string;
}

/** Einordnung von :staging zu den Versionen; leere Felder heißen „nicht belegbar“. */
export interface StageVersion {
  staging_commit_sha: string;
  base_version: string;
  base_on_prod: boolean;
  exact: boolean;
  change_count: number;
  change_unit: 'PR' | 'COMMIT' | '';
  releases: { version: string; title: string; contained: number; total: number }[];
  build_state: 'RUNNING' | 'FAILED' | 'NONE' | '';
  /** Hinweis auf Jobs, die zu lange auf einen Runner warten. */
  runner_waiting?: string;
  /** :staging ist gebaut, die Teststage läuft aber noch auf dem alten Stand. */
  stage_update_failed?: boolean;
  stage_update_url?: string;
}

export interface MainBuildRestartResult {
  success: boolean;
  message: string;
  run_url: string;
  dispatched_at: string;
}

export type StageType = 'dev' | 'staging' | 'production' | 'custom';
export type StageRole = 'TEST' | 'PROD';
export type DummyMode = 'off' | 'all' | 'list';

export interface ProjectStage {
  id: string;
  name: string;
  stage_type: StageType;
  role: StageRole;
  dummy_mode?: DummyMode;
  dummy_task_numbers?: number[];
  deployed_image: string;
  target_url: string;
  docker_image: string;
  portainer_webhook_url: string;
  current_release_version?: string;
  is_active: boolean;
  is_current: boolean;
  order: number;
  deploy_kind?: DeployKind;
  apex_tns_alias?: string;
  apex_db_user?: string;
  apex_workspace?: string;
  apex_app_id?: number | null;
  apex_parsing_schema?: string;
  apex_source_dir?: string;
  apex_password_set?: boolean;
  apex_wallet_set?: boolean;
  apex_wallet_password_set?: boolean;
}

/** Deploy-Art einer Stage (TW-177): Docker-Image, Oracle-APEX-App oder (TW-205) Container per Digest über SSH. */
export type DeployKind = 'docker' | 'apex' | 'container';

/** Ein protokollierter Schritt eines Container-Laufs (TW-205). */
export interface ContainerStep {
  step: 'connect' | 'pull' | 'db_check' | 'flyway' | 'start' | 'health' | 'smoke' | string;
  label: string;
  status: 'RUNNING' | 'DONE' | 'FAILED' | 'SKIPPED';
  message: string;
  log: string;
  started_at: string;
  finished_at: string | null;
}

/** Auftrag an eine Container-Stage (TW-205), läuft im Hintergrund. */
export interface ContainerJob {
  id: string;
  stage_id: string;
  kind: 'CHECK' | 'DEPLOY' | 'ROLLBACK';
  status: 'RUNNING' | 'DONE' | 'FAILED';
  commit_sha: string;
  image_ref: string;
  running_digest: string;
  health_status: string;
  smoke_status: '' | 'PENDING' | 'PASSED' | 'FAILED' | 'SKIPPED';
  failed_step: string;
  steps: ContainerStep[];
  diagnosis: Record<string, unknown>;
  message: string;
  restored_previous: boolean;
  /** TW-207: Ergebnis von DB-Vorprüfung und Flyway. */
  migration_status?: '' | 'DONE' | 'FAILED' | 'SKIPPED' | 'BLOCKED';
  schema_version?: string;
  db_check?: { ok?: boolean; failed?: string; checks?: { check: string; label: string; ok: boolean; detail: string }[] };
  release_id: string | null;
  triggered_by: string;
  created_at: string;
  finished_at: string | null;
}

/** Nicht geheime Angaben einer Container-Stage (TW-205). */
export interface ContainerStageConfigIn {
  confirm_credential_targets?: boolean;
  runtime?: 'docker' | 'podman';
  ssh_host?: string;
  ssh_port?: number;
  ssh_user?: string;
  ssh_host_key?: string;
  image_repository?: string;
  platform?: string;
  container_name?: string;
  network?: string;
  host_port?: number;
  container_port?: number;
  health_path?: string;
  db_health_path?: string;
  env_vars?: Record<string, string>;
  db_jdbc_url?: string;
  db_user?: string;
  migrate_command?: string;
  smoke_routes?: string[];
  health_timeout_seconds?: number;
  db_migration_user?: string;
  db_expected_service?: string;
  db_schema?: string;
  db_required_privileges?: string[];
  db_tool_image?: string;
  /** TW-269: eigene Registry-Basis der Stage (leer = global REGISTRY_BASE_URL). */
  registry_base_url?: string;
  registry_username?: string;
  /** TW-269: Port nur auf 127.0.0.1 veröffentlichen (Reverse-Proxy davor). */
  publish_localhost_only?: boolean;
  /** TW-275: TEST-Stage nach rotem Smoke-Test auf den vorherigen Digest zurückrollen (Standard an). */
  smoke_rollback?: boolean;
}

/** Stand einer Container-Stage; Secrets nur als „gesetzt ja/nein“ bzw. Variablennamen. */
export interface ContainerStageStatus extends Required<Omit<ContainerStageConfigIn, "confirm_credential_targets">> {
  stage_id: string;
  deploy_kind: DeployKind;
  role: StageRole;
  target_url: string;
  secrets_key_configured: boolean;
  private_key_set: boolean;
  db_password_set: boolean;
  db_migration_password_set: boolean;
  db_check_missing: string;
  db_required_privileges_effective: string[];
  db_schema_version: string;
  db_wallet_set: boolean;
  db_wallet_filename: string;
  registry_token_set: boolean;
  smoke_user: string;
  smoke_password_set: boolean;
  registry_effective: string;
  secret_env_keys: string[];
  secrets_updated_at: string | null;
  current_image_ref: string;
  previous_image_ref: string;
  health_status: string;
  health_checked_at: string | null;
  missing: string[];
  ready: boolean;
  jobs: ContainerJob[];
}

/** Stand der APEX-Angaben einer Stage; Zugangsdaten nur als „gesetzt ja/nein“. */
export interface ApexStageStatus {
  stage_id: string;
  deploy_kind: DeployKind;
  secrets_key_configured: boolean;
  password_set: boolean;
  wallet_set: boolean;
  wallet_password_set: boolean;
  wallet_filename: string;
  wallet_aliases: string[];
  without_wallet?: boolean;
  credentials_updated_at: string | null;
  missing: string[];
  ready: boolean;
  /** Letzter Auftrag je Art (ping, validate, import, export). */
  jobs?: Partial<Record<'ping' | 'validate' | 'import' | 'export' | 'dbscripts' | 'prepare' | 'smoke', ApexJob | null>>;
  test_user?: string;
  test_password_set?: boolean;
  smoke_ready?: boolean;
}

/** Auftrag an den Worker für eine APEX-Stage (TW-177), läuft im Hintergrund. */
export interface ApexJob {
  id: string;
  stage_id: string;
  kind: 'PING' | 'VALIDATE' | 'IMPORT' | 'EXPORT' | 'DBSCRIPTS' | 'PREPARE' | 'SMOKE';
  status: 'RUNNING' | 'DONE' | 'FAILED';
  commit_sha: string;
  message: string;
  output: string;
  result: Record<string, unknown>;
  triggered_by: string;
  created_at: string;
  finished_at: string | null;
}

export type ThreadPhase =
  | 'SPECIFICATION'
  | 'IN_DEVELOPMENT'
  | 'ARCH_APPROVAL'
  | 'PEER_REVIEW'
  | 'DOCS_READY'
  | 'COMPLETED';

export interface ProjectThread {
  id: string;
  thread_number?: number | null;
  thread_key?: string;
  project_id: string;
  title: string;
  description: string;
  objective: string;
  status: 'PLANNING' | 'ACTIVE' | 'IN_REVIEW' | 'COMPLETED';
  phase: ThreadPhase;
  priority: TaskPriority;
  tags: string[];
  is_paused?: boolean;
  arch_approved_by?: string;
  arch_approved_at?: string | null;
  peer_reviewed_by?: string;
  peer_reviewed_at?: string | null;
  /** Dieselbe Person hat Architektur und Code freigegeben (Einzelbetrieb, TW-796). */
  peer_review_same_person?: boolean;
  documentation_markdown?: string;
  runbook_markdown?: string;
  training_markdown?: string;
  docs_generation_status?: 'IDLE' | 'RUNNING' | 'COMPLETED' | 'FAILED';
  docs_generation_error?: string;
  task_count: number;
  completed_task_count: number;
  /** Nur CLOSED und WONT_DO; DONE zählt noch als offen. */
  closed_task_count?: number;
  thread_kind?: 'FEATURE' | 'CONCEPT';
  position?: number | null;
  source_concept_id?: string | null;
  blocked_by_ids?: string[];
  /** TW-510: Öffentliche Kurzbeschreibung für den Roadmap-Entwurf */
  public_summary?: string;
  public_handbook?: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ProjectThreadIn {
  title: string;
  description?: string;
  objective?: string;
  status?: string;
  phase?: ThreadPhase;
  priority?: string;
  tags?: string[];
  is_paused?: boolean;
  documentation_markdown?: string;
  runbook_markdown?: string;
  training_markdown?: string;
  public_summary?: string;
  public_handbook?: boolean | null;
}

export interface ThreadDocsResult {
  success: boolean;
  status?: 'IDLE' | 'RUNNING' | 'COMPLETED' | 'FAILED';
  message: string;
  file_path?: string | null;
  documentation_markdown: string;
  runbook_markdown: string;
  training_markdown?: string;
}

/** Ziel eines Kurzlinks (/TW-123, /KASSE). */
export interface ShortLinkHit {
  kind: 'TASK' | 'THREAD' | 'RELEASE' | 'PROJECT' | 'APPLICATION';
  id: string;
  label: string;
  title: string;
  context: string;
  route: string;
}

export interface Project {
  id: string;
  name: string;
  short_key?: string;
  description: string;
  git_url: string;
  repo_path?: string;
  /** Hinweis, wenn Projekt und Hauptanwendung verschiedene Repo-Pfade nennen; leer = kein Unterschied. */
  repo_path_hint?: string;
  status: 'IDEA' | 'PLANNING' | 'ACTIVE' | 'OPERATION' | 'ARCHIVED';
  portfolio_prio?: 'LOW' | 'MEDIUM' | 'HIGH' | 'STRATEGIC';
  allocated_budget_sp?: number;
  used_sp?: number;
  remaining_sp?: number;
  budget_usage_percent?: number;
  budget_threshold_warned?: boolean;
  budget_reapproval_required?: boolean;
  intake_customer_name?: string;
  intake_needs_summary?: string;
  target_objective?: string;
  architectural_rules?: string;
  verify_commands?: string;
  test_scopes?: ProjectTestScopes;
  is_self: boolean;
  is_paused?: boolean;
  backend_tests_total?: number | null;
  backend_tests_passed?: number | null;
  backend_coverage_percent?: number | null;
  frontend_tests_total?: number | null;
  frontend_tests_passed?: number | null;
  frontend_coverage_percent?: number | null;
  coverage_target_percent?: number;
  tests_commit_sha?: string;
  tests_updated_at?: string | null;
  sbom_components_total?: number | null;
  sbom_vuln_critical?: number | null;
  sbom_vuln_high?: number | null;
  sbom_vuln_medium?: number | null;
  sbom_vuln_low?: number | null;
  sbom_license_issues?: number | null;
  sbom_scanner?: string;
  sbom_format?: string;
  sbom_report_url?: string;
  sbom_commit_sha?: string;
  sbom_updated_at?: string | null;
  /** TW-470: Komponentenliste gespeichert (sonst nur Kennzahlen) */
  sbom_has_components?: boolean;
  stages: ProjectStage[];
  threads?: ProjectThread[];
  applications?: ProjectApplicationLink[];
}

export interface TestScopeRule {
  id: string;
  label: string;
  paths: string[];
  commands: string[];
  notes?: string;
}

export interface ProjectTestScopes {
  scopes?: TestScopeRule[];
  neutral_paths?: string[];
  cross_reference_paths?: string[];
}

export interface RunTestScopeResult {
  id: string;
  label: string;
  affected: boolean;
  status: 'passed' | 'failed' | 'not_affected' | 'missing' | string;
  evidence: string;
  triggering_files?: string[];
}

export interface ProjectIn {
  name: string;
  short_key?: string;
  description?: string;
  git_url?: string;
  repo_path?: string;
  status?: string;
  portfolio_prio?: string;
  allocated_budget_sp?: number;
  intake_customer_name?: string;
  intake_needs_summary?: string;
  target_objective?: string;
  architectural_rules?: string;
  verify_commands?: string;
  test_scopes?: ProjectTestScopes;
  is_paused?: boolean;
}

// ─── F-01: Vorhaben-Intake mit KI ────────────────────────────────────────────

export interface IntakeChatResponse {
  ai_reply: string;
  extracted_title?: string | null;
  extracted_needs?: string | null;
  extracted_objective?: string | null;
  suggested_budget_sp: number;
  is_ready_for_conversion: boolean;
}

export interface ConvertIntakeRequest {
  project_name: string;
  customer_name: string;
  needs_summary: string;
  target_objective: string;
  portfolio_prio: string;
  allocated_budget_sp: number;
}

export interface ProjectStageIn {
  name: string;
  stage_type?: StageType;
  role?: StageRole;
  dummy_mode?: DummyMode;
  dummy_task_numbers?: number[];
  deployed_image?: string;
  target_url?: string;
  docker_image?: string;
  portainer_webhook_url?: string;
  is_active?: boolean;
  order?: number;
  deploy_kind?: DeployKind;
  apex_tns_alias?: string;
  apex_db_user?: string;
  apex_workspace?: string;
  /** 0 löscht die App-ID. */
  apex_app_id?: number;
  apex_parsing_schema?: string;
  apex_source_dir?: string;
}

export interface StageDeployResult {
  success: boolean;
  message: string;
  stage_name: string;
  project_name: string;
}

export type ReleaseStatus = 'PLANNED' | 'READY' | 'DEPLOYED_TEST' | 'DEPLOYED_PROD';
export type ReleaseKind = 'FEATURE' | 'PATCH' | 'HOTFIX';
export type TargetDateKind = 'FIXED' | 'SOFT';

export interface ReleaseTaskSummary {
  id: string;
  title: string;
  status: TaskStatus;
  category: TaskCategory;
  forgejo_issue_number?: number | null;
  forgejo_pr_url?: string;
  forgejo_pr_number?: number | null;
  forgejo_pr_merged: boolean;
  task_key?: string;
  /** Position im Release (TW-336), 1 = zuerst umsetzen. */
  release_position?: number | null;
  /** TW-337: Offene Vorgänger, die im Release erst später folgen. */
  order_conflicts?: string[];
}

/** TW-337: Vollständige Task-Reihenfolge eines Releases speichern. */
export interface ReleaseOrderIn {
  task_ids: string[];
  /** Stand der geladenen Reihenfolge; weicht er ab, antwortet der Server mit 409. */
  order_version: string;
}

export interface ProjectReleaseIn {
  version?: string;
  title: string;
  order?: number | null;
  target_date?: string | null;
  goal?: string;
  target_date_kind?: TargetDateKind;
  constraints?: string;
  /** Ordner, App-Grenzen, Wiederverwenden statt Kopieren – für Tasks ohne Konzept. */
  target_structure?: string;
  /** Prozessdiagramm als Mermaid-Text; leer = automatisch aus Tasks und Abhängigkeiten (TW-111). */
  process_diagram?: string;
  target_branch?: string;
  base_release_id?: string | null;
  release_kind?: ReleaseKind;
  git_tag?: string;
  release_notes_user?: string;
  task_ids?: string[];
}

export interface ProjectReleaseUpdateIn {
  version?: string;
  title?: string;
  order?: number | null;
  target_date?: string | null;
  goal?: string;
  target_date_kind?: TargetDateKind;
  constraints?: string;
  target_structure?: string;
  /** Prozessdiagramm als Mermaid-Text; leer = automatisch aus Tasks und Abhängigkeiten (TW-111). */
  process_diagram?: string;
  target_branch?: string;
  base_release_id?: string | null;
  status?: ReleaseStatus;
  release_kind?: ReleaseKind;
  release_notes_user?: string;
  git_tag?: string;
}

/** TW-227: "add" ergänzt nur, "replace" setzt die Task-Liste des Releases exakt. */
export type ReleaseAssignMode = 'add' | 'replace';

export interface ReleaseAssignTasksResult extends ProjectRelease {
  added_task_keys: string[];
  removed_task_keys: string[];
}

/** Projekt oder Anwendung, zu der ein Release gehört */
export interface ReleaseOwner {
  kind: 'project' | 'application';
  id: string;
}

export interface ReleaseSemverPreview {
  current_highest: string;
  next_patch: string;
  next_minor: string;
  next_major: string;
  /** Version im Code des Stands, der auf Prod ginge; leer ohne Versionsdatei */
  code_version: string;
}

export interface ProjectRelease {
  id: string;
  project_id?: string | null;
  application_id?: string | null;
  release_kind?: ReleaseKind;
  version: string;
  title: string;
  order?: number | null;
  target_date?: string | null;
  goal: string;
  target_date_kind: TargetDateKind;
  constraints: string;
  target_structure?: string;
  /** Prozessdiagramm als Mermaid-Text; leer = automatisch aus Tasks und Abhängigkeiten (TW-111). */
  process_diagram?: string;
  target_branch: string;
  base_release_id?: string | null;
  stage_deployments: ReleaseStageDeployment[];
  delete_block_reason?: string;
  status: ReleaseStatus;
  release_notes_user: string;
  /** TW-418: wer den Bericht zuletzt wann geändert hat */
  release_notes_updated_by?: string;
  release_notes_updated_at?: string | null;
  /** TW-418: Prozessdiagramm (Mermaid), beim Prod-Promote gesichert oder nachträglich per KI erzeugt */
  history_diagram?: string;
  history_captured_at?: string | null;
  history_generation_status?: ReleaseArtifactsGenerationStatus;
  git_tag: string;
  /** Wer den Promote ohne Versionsnummer bestätigt hat */
  unnumbered_promote_by?: string;
  deployed_test_at?: string | null;
  deployed_prod_at?: string | null;
  /** Commit, der mit diesem Release auf Prod läuft (Basis für einen Hotfix). */
  prod_commit_sha?: string;
  /** Rücksprung auf dieses Release (TW-176): leer = nie zurückgeholt. */
  rollback?: ReleaseRollbackInfo;
  /** Rückführung eines Hotfix nach main (TW-127): leer = keine. */
  backmerge?: ReleaseBackmergeInfo;
  tasks_total: number;
  tasks_merged: number;
  tasks_done: number;
  tasks: ReleaseTaskSummary[];
  /** TW-337: Kennung der gespeicherten Reihenfolge (für PUT …/order). */
  order_version?: string;
  order_warnings?: string[];
  created_at: string;
  updated_at: string;
}

export interface ReleaseRollbackInfo {
  at?: string;
  from_commit?: string;
  by?: string;
  tag?: string;
  level?: string;
}

export interface ReleaseBackmergeInfo {
  state?: 'OPEN' | 'MERGED' | 'ERROR' | string;
  number?: number;
  url?: string;
  conflict?: boolean;
  message?: string;
  checked_at?: string;
}

export interface ReleaseStageDeployment {
  stage_id: string;
  stage_name: string;
  stage_role?: StageRole;
  status?: 'UNVERIFIED' | 'PENDING' | 'CONFIRMED';
  source_image_refs?: Record<string, string>;
  image_refs?: Record<string, string>;
  deployed_image: string;
  deployed_at: string;
  worker_update?: { state?: string; commit?: string; message?: string };
}

export interface ReleaseDeployResult {
  success: boolean;
  message: string;
  release_version: string;
  release_status: ReleaseStatus;
  stage_name: string;
  outcome?: 'CONFIRMED' | 'UNVERIFIED' | 'WAITING_FOR_BUILD' | 'FAILED' | '';
}

export interface ProjectForgejoSyncResult {
  success: boolean;
  message: string;
  issues_created: number;
  issues_imported: number;
  issues_closed?: number;
  wiki_pages_synced: number;
  warnings: string[];
}

export interface ExecutionStep {
  index: number;
  step_type: string;
  /** So liefert das Backend den Typ bei Worker-Läufen. */
  type?: string;
  timestamp?: string;
  title: string;
  detail: string;
  code_snippet?: string | null;
  status?: 'SUCCESS' | 'WARNING' | 'FAILED';
}

export interface IncidentRun {
  id: string;
  task_id?: string | null;
  title: string;
  created_at: string;
  incidents?: RunIncident[];
  incidents_acknowledged_at?: string | null;
  incidents_acknowledged_by?: string;
  incident_followup_task_id?: string | null;
  incident_followup_task_key?: string;
  has_open_incidents?: boolean;
  incident_followup?: { title: string; description: string } | null;
}

export interface IncidentListItem extends IncidentRun {
  task_title: string;
  task_key: string;
}

export interface RunTokenUsage {
  input_tokens?: number | null;
  output_tokens?: number | null;
  cache_read_tokens?: number | null;
  cache_write_tokens?: number | null;
  total_tokens?: number | null;
}

export interface RunUsageInfo {
  model?: string | null;
  duration_ms?: number | null;
  usage?: RunTokenUsage | null;
}

export interface AgentExecutionRun extends IncidentRun {
  worker_name?: string;
  model_name: string;
  model?: string | null;
  skill_used: string;
  status: 'PENDING' | 'SUCCESS' | 'WARNING' | 'FAILED' | 'CANCELLED';
  summary: string;
  steps: ExecutionStep[];
  total_tokens: number | null;
  duration_ms?: number | null;
  total_duration_ms: number;
  usage?: RunTokenUsage | null;
  started_at?: string | null;
  /** Nur solange der Lauf PENDING ist. */
  phase?: '' | 'WARTET' | 'LAEUFT' | 'WARTET_AUF_ANTWORT';
  cli_outcome?: string;
  cli_exit_code?: number | null;
  worktree_has_changes?: boolean | null;
  /** TW-513: Kommentare gingen als Prompt-Kontext mit (null: Lauf von vor TW-513). */
  include_comments?: boolean | null;
  changed_files_count?: number | null;
  test_evidence?: string;
  test_scope_results?: RunTestScopeResult[];
  /** Vom Worker belegte Tests, die sich in der Sandbox ohne Sockets selbst übersprangen. */
  sandbox_skipped_count?: number;
  timeout_sec?: number | null;
  cancelled_at?: string | null;
  cancelled_by?: string;
}

export interface AgentRunCancelResponse {
  cancelled: boolean;
  state: 'CANCELLED' | 'ALREADY_FINISHED' | 'NOT_FOUND' | 'NO_WORKER_JOB' | 'STOPPING';
  message: string;
  run: AgentExecutionRun;
}

export interface RunIncident {
  severity?: 'schwer' | 'leicht';
  source: 'report' | 'guard';
  what: string;
  command: string;
  affected: string;
  assessment: string;
  kind?: string;
  rule?: string;
  /** "sandbox" = vom Worker belegt: Der Test scheiterte nur an gesperrten Sockets. */
  proof?: 'sandbox';
}

export interface AuditFile {
  path: string;
  /** Größe der Datei; null bei Auszügen der Suche */
  bytes: number | null;
  sent_bytes: number;
  complete: boolean;
  /** Verlangt oder im Auftrag genannt, sonst Treffer der Suche */
  named: boolean;
}

export interface ClaudeAuditResult {
  run_id: string;
  state: 'RUNNING' | 'DONE';
  waiting: boolean;
  target_name: string;
  task_id: string | null;
  project_id: string | null;
  files: string[];
  configured: boolean;
  auditor: string;
  /** null, solange der Audit läuft */
  verdict: 'APPROVED' | 'WARNING' | 'BLOCKED' | 'NOT_ASSESSABLE' | null;
  verdict_label: string;
  reason: string;
  risk_score: number | null;
  summary: string;
  findings: string[];
  raw_response: string;
  /** Was der Worker dem Modell mitgegeben hat; null ohne Meldung */
  context: { commit: string; files: AuditFile[] } | null;
}

export interface ProjectAiPersonUsage {
  person: string;
  prompts_count: number;
  runs_count: number;
  total_count: number;
  tokens: number | null;
  duration_ms: number;
  estimated_cost_eur: number | null;
}

export interface ProjectAiModelUsage {
  model_name: string;
  count: number;
  tokens: number | null;
  duration_ms: number;
  estimated_cost_eur: number | null;
}

export interface ProjectAiPurposeUsage {
  purpose: string;
  count: number;
  tokens: number | null;
  duration_ms: number;
}

export interface ProjectAiUsage {
  project_id: string;
  project_name: string;
  total_prompts: number;
  total_runs: number;
  total_tasks_with_ai: number;
  total_tokens: number | null;
  total_duration_ms: number;
  avg_duration_ms: number;
  estimated_cost_eur: number | null;
  last_activity_at?: string | null;
  by_person: ProjectAiPersonUsage[];
  by_model: ProjectAiModelUsage[];
  by_purpose: ProjectAiPurposeUsage[];
}

// ─── Team Collaboration & @Mentions ──────────────────────────────────────────

export interface TeamUser {
  id: number;
  username: string;
  display_name: string;
  role: string;
  avatar_color: string;
}

/** Zweck eines Kommentars für die KI-Umsetzung (Vorprüfung = nur Kontext, kein Auftrag). */
export type CommentKind = 'HINWEIS' | 'ANWEISUNG' | 'VORPRUEFUNG';

export interface Comment {
  id: string;
  task_id?: string | null;
  thread_id?: string | null;
  author_name: string;
  is_ai_agent: boolean;
  agent_name: string;
  content: string;
  kind?: CommentKind;
  mentioned_usernames: string[];
  created_at: string;
}

export interface CommentIn {
  content: string;
  author_name: string;
  task_id?: string | null;
  thread_id?: string | null;
  /** leer = automatisch (Frage an einen KI-Agenten wird zur Vorprüfung) */
  kind?: CommentKind | '';
}

export interface TeamNotification {
  id: string;
  actor_name: string;
  title: string;
  message: string;
  link_url: string;
  is_read: boolean;
  created_at: string;
}

// ─── Compliance, DSGVO & Security (Epic 4) ───────────────────────────────────

export interface DataProcessingRecord {
  id: string;
  project_id?: string | null;
  project_name?: string | null;
  activity_name: string;
  description: string;
  data_categories: string[];
  affected_groups: string;
  data_origin: string;
  recipients: string[];
  processing_systems: string[];
  retention_period: string;
  legal_basis: string;
  is_third_country_transfer: boolean;
  technical_measures: string;
  created_at: string;
  updated_at: string;
}

export interface SecurityAlert {
  id: string;
  project_id?: string | null;
  project_name?: string | null;
  cve_id: string;
  package_name: string;
  vulnerable_version: string;
  patched_version: string;
  severity: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  status: 'OPEN' | 'IN_PROGRESS' | 'RESOLVED' | 'DISMISSED';
  source?: 'MANUAL' | 'CI_AUDIT';
  summary: string;
  created_task_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AcceptanceProtocol {
  protocol_id: string;
  project_name: string;
  thread_title: string;
  tested_by: string;
  test_date: string;
  test_scope: string;
  test_cases_count: number;
  test_cases_passed: number;
  status: 'APPROVED' | 'PENDING';
  markdown_content: string;
}

export interface CheckCatalogSectionItem {
  id: string;
  question: string;
  answer_type: string;
  conditional?: boolean;
}

export interface CheckCatalogSection {
  code: string;
  title: string;
  items: CheckCatalogSectionItem[];
}

export interface CheckCatalogMandatoryRule {
  id: string;
  rule: string;
}

export interface CheckCatalog {
  id: string;
  slug: string;
  name: string;
  version: string;
  description: string;
  source_type: 'FILE' | 'REPO' | 'MANUAL';
  source_url: string;
  source_path: string;
  source_ref: string;
  section_count: number;
  item_count: number;
  mandatory_rule_count: number;
  sections: CheckCatalogSection[];
  mandatory_rules: CheckCatalogMandatoryRule[];
  markdown_content: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface CheckCatalogImportResult {
  created: boolean;
  updated: boolean;
  dry_run: boolean;
  catalog_id: string | null;
  slug: string;
  name: string;
  version: string;
  section_count: number;
  item_count: number;
  mandatory_rule_count: number;
}

// ─── Service Desk, Support & Deep-Linking (Epic 5) ───────────────────────────

export interface ServiceDeskTicket {
  id: string;
  external_ticket_id: string;
  /** Abwärtskompatibler Alias auf external_ticket_id. */
  helix_ticket_id?: string;
  title: string;
  description: string;
  submitter_email: string;
  ticket_type: string;
  severity: string;
  status: string;
  project_id?: string | null;
  project_name?: string | null;
  created_task_id?: string | null;
  created_task_key?: string | null;
  created_task_title?: string | null;
  created_task_status?: string | null;
  is_archived?: boolean;
  archived_at?: string | null;
  ai_reproduction_analysis: string;
  faq_solution_proposal: string;
  deep_link_target_route: string;
  deep_link_prefilled_state: Record<string, any>;
  created_at: string;
  updated_at: string;
}

export interface TicketArchiveResponse {
  id: string;
  is_archived: boolean;
  archived_at?: string | null;
}

export interface CreateTaskForTicketResponse {
  ticket_id: string;
  task_id: string;
  task_key?: string | null;
  task_title: string;
  created: boolean;
  ticket: ServiceDeskTicket;
}

export interface BackfillMissingTasksItem {
  ticket_id: string;
  external_ticket_id: string;
  helix_ticket_id?: string;
  title: string;
  status: string;
  task_id?: string | null;
  task_key?: string | null;
}

export interface BackfillMissingTasksResponse {
  dry_run: boolean;
  missing_count: number;
  created_count: number;
  ticket_ids: string[];
  items: BackfillMissingTasksItem[];
}

export interface TicketAdapterInfo {
  id: string;
  name: string;
  description: string;
  aliases: string[];
  webhook_path: string;
  example_payload: Record<string, unknown>;
}

export interface TicketWebhookPayload {
  external_ticket_id: string;
  title: string;
  description: string;
  submitter_email?: string;
  ticket_type?: string;
  severity?: string;
  project_id?: string | null;
  target_route?: string;
  prefilled_state?: Record<string, any>;
  auto_reproduce_with_ai?: boolean;
  /** Worker-Profil für die KI-Aufbereitung; leer = Route „Service-Desk-Analyse“ aus den Einstellungen. */
  ai_profile_id?: string;
}

export interface AssistantHelpResponse {
  answer: string;
  quick_tips: string[];
  deep_link_route?: string | null;
}

// ─── Epic 3: AI- & Human-Kollaboration, Widgets & Mockups ─────────────────────

export interface CollaborationWidget {
  id: string;
  thread_id?: string | null;
  task_id?: string | null;
  widget_type: 'CHECKLIST' | 'DECISION_TREE' | 'MERMAID_FLOW' | 'ARCHITECTURE_NOTE';
  title: string;
  content_data: Record<string, any>;
  author_name: string;
  created_at: string;
  updated_at: string;
}

export interface RoleDocPool {
  id: string;
  role_type: 'SOLUTION_ARCHITECT' | 'SOFTWARE_ARCHITECT' | 'DEV_LEAD' | 'LEAD_PO' | 'INTERFACE_LEAD';
  title: string;
  guidelines_markdown: string;
  is_global_default: boolean;
  version: string;
  created_at: string;
  updated_at: string;
}

export interface SharedInterfaceMockup {
  id: string;
  name: string;
  endpoint_path: string;
  http_method: string;
  description: string;
  request_schema_sample: Record<string, any>;
  mock_response_data: Record<string, any>;
  response_status_code: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

// ─── F-20: Lastenheft-Analyse & Strukturierung ────────────────────────────────

export interface SpecificationAnalysisThread {
  title: string;
  objective: string;
  description: string;
  priority: string;
  estimated_sp: number;
  sample_tasks: string[];
}

export interface SpecificationAnalysisResponse {
  project_id: string;
  project_name: string;
  document_title: string;
  executive_summary: string;
  extracted_technical_requirements: string[];
  identified_threads: SpecificationAnalysisThread[];
  total_suggested_sp: number;
  created_threads_count: number;
}

export interface WorkerSettingsInput {
  auto_ensure_repo: boolean;
  /** Läuft dauerhaft (TW-762): wird nie schlafen gelegt oder geweckt, jeder Ausfall gilt als Fehler. */
  always_on: boolean;
  name: string;
  address: string;
  max_parallel: number;
  repo_root: string;
  wol_mac: string;
  wol_broadcast: string | null;
  project_ids: string[];
  token?: string;
}

/** Absicht des Betriebs (TW-766): normal, keine neuen Läufe mehr, absichtlich ausgeschaltet. */
export type WorkerOperatingState = 'ACTIVE' | 'DRAINING' | 'OFF';

export interface WorkerRepoSetup {
  status: 'IDLE' | 'RUNNING' | 'DONE' | 'FAILED';
  message: string;
}

/** Erst die Rückfrage mit Bestätigungsschlüssel, danach das Ergebnis. */
export interface RetiredWorktreeAnswer {
  question?: string;
  confirmation?: string;
  success?: boolean;
  message?: string;
}

/** Grund, warum ein Worker noch gebraucht wird (TW-767). */
export interface WorkerHoldReason {
  code: string;
  text: string;
  /** Laufende Arbeit: verhindert das Ausschalten von Hand. */
  blocks_off: boolean;
}

/** Werte, die der Cluster zum Skalieren abfragt (TW-768). Bei `error` bekommt er keinen Wert. */
export interface WorkerScalingOverview {
  error: string;
  token_set: boolean;
  warnings: string[];
  workers: { id: number; name: string; key: string; value: number }[];
}

export interface ManagedWorker extends Omit<WorkerSettingsInput, 'token'> {
  repo_setups: Record<string, WorkerRepoSetup>;
  operating_state: WorkerOperatingState;
  /** Vom automatischen Skalieren gesetzt, nicht von Hand (TW-768). */
  state_automatic?: boolean;
  hold_reasons: WorkerHoldReason[];
  id: number;
  position: number;
  token_set: boolean;
  token_set_at: string | null;
  /** Grund, warum hier kein KI-Lauf startet (Adresse, Token, Zugangsart), sonst leer (TW-806, TW-820). */
  access_refusal?: string;
  /** Der Worker antwortet, lehnt das gespeicherte Token aber ab (TW-857). */
  token_rejected?: boolean;
  /** null: noch nicht geprüft */
  reachable: boolean | null;
  /** Agenten, zu denen sich der Worker geäußert hat. Fehlt einer, ist unbekannt, ob er installiert ist (TW-819). */
  agents?: { label: string; installed: boolean | null }[];
  capabilities: string[];
  cached_models: Record<string, { id: string; label: string }[]>;
}

export interface WorkerStatus {
  is_awake: boolean;
  host: string;
  mac: string;
  host_reachable?: boolean;
  agent_reachable?: boolean;
  disconnected?: boolean;
  always_on?: boolean;
  operating_state?: WorkerOperatingState;
  /** Dauerhaft laufender Worker, den der Hintergrundtakt noch nie abgefragt hat. */
  not_checked?: boolean;
  status_detail?: string;
  /** null = unbekannt (nicht gemeldet oder nicht gespeichert). */
  cpu_temp_c: number | null;
  idle_minutes: number | null;
  idle_threshold_minutes: number | null;
  claude_installed: boolean | null;
  claude_version: string;
  claude_authenticated: boolean | null;
  claude_auth_info: string;
  gemini_installed: boolean | null;
  gemini_version: string;
  gemini_authenticated: boolean | null;
  gemini_auth_info: string;
  agy_version?: string;
  codex_installed?: boolean | null;
  codex_version?: string;
  opencode_installed?: boolean | null;
  opencode_version?: string;
  jdk_version?: string;
  node_version?: string;
  agent_version?: string;
  agent_commit?: string;
  protocol_version?: string;
  capabilities?: string[];
}

export interface WorkerActionResult {
  success: boolean;
  is_awake: boolean;
  message: string;
  status: WorkerStatus;
}

export interface SystemSettings {
  max_context_tokens: number;
  cost_per_1k_tokens_eur: number;
  litellm_default_model: string;
  litellm_audit_model: string;
  prompt_retention_days: number;
  concept_summary_trigger_chars: number;
  concept_recent_messages: number;
  concept_doc_max_chars: number;
  concept_inventory_enabled?: boolean;
  concept_inventory_git_url?: string;
  concept_inventory_file?: string;
  concept_inventory_max_chars?: number;
  concept_cli_prompt_max_bytes?: number;
  concept_file_requests_max?: number;
  situation_max_chars?: number;
  situation_action_roles?: string[];
  followup_tasks_max_per_run?: number;
  ai_prompt_task_comments_max?: number;
  ai_prompt_blocker_results_max?: number;
  ai_prompt_blocker_result_chars?: number;
  comment_ai_timeout_seconds?: number;
  forgejo_mergeable_wait_seconds?: number;
  ai_cli_idle_exit_seconds?: number;
  /** Abstand der Kontingent-Abfrage von Codex in Minuten, 0 = aus. */
  codex_quota_interval_minutes?: number;
  login_address_limit?: number;
  login_pair_limit?: number;
  login_window_seconds?: number;
  repo_context_max_bytes?: number;
  /** Abstand zwischen zwei automatischen Weckversuchen desselben Workers in Sekunden. */
  worker_wake_interval_seconds?: number;
  /** So viele Zeitüberschreitungen der Worktree-Vorbereitung in Folge beenden einen Lauf. */
  worktree_prepare_max_timeouts?: number;
  maintenance_reminder_hours?: number;
  overlap_check_enabled: boolean;
  overlap_allow_parallel: boolean;
  overlap_doc_file_patterns?: string;
  overlap_quota_fallback_enabled?: boolean;
  /** Wechsel nach „In Bearbeitung“ ohne Analyse startet die Analyse und führt den Wechsel danach aus. */
  overlap_auto_start_enabled?: boolean;
  overlap_rework_skip_enabled?: boolean;
  overlap_partner_sync_enabled?: boolean;
  /** Automatiklauf: Zeitlimit eines Umsetzungslaufs in Minuten. */
  pi_diagnose_max_chars?: number;
  /** TW-470: Höchstgröße einer per CI gemeldeten SBOM in KB */
  sbom_max_upload_kb?: number;
  automation_run_timeout_minutes?: number;
  automation_timeout_completion_enabled?: boolean;
  /** Automatiklauf: so lange auf das CI-Ergebnis warten, dann anhalten (Minuten). */
  automation_ci_wait_minutes?: number;
  ci_runner_wait_minutes?: number;
  automation_require_test_evidence?: boolean;
  automation_halt_all_incidents?: boolean;
  automation_default_skill?: string;
  release_auto_merge_enabled?: boolean;
  merge_require_verify_evidence?: boolean;
  verify_run_timeout_minutes?: number;
  verify_run_wait_minutes?: number;
  /** TW-177: Lebenszeichen an APEX-Stages alle n Tage (0 = aus, höchstens 6). */
  apex_keepalive_days?: number;
  brainstorm_timeout_minutes?: number;
  whiteboard_max_mb?: number;
  diagram_suggestion_timeout_minutes?: number;
  /** TW-479: Öffentliche Roadmap */
  public_roadmap_blocklist?: string;
  public_roadmap_intro?: string;
  public_text_timeout_minutes?: number;
  /** TW-412: Benachrichtigungen bei Halts (Hauptschalter, Link-Basis, Name der Installation) */
  notify_enabled?: boolean;
  notify_base_url?: string;
  notify_instance_name?: string;
  /** TW-415: Erlaubte Ziel-Hosts für Webhook-Kanäle (je Zeile einer, http://host erlaubt auch http) */
  notify_webhook_allowed_hosts?: string;
  /** TW-417: Web-Push – Kontakt für die Push-Dienste (mailto: oder https://) und erlaubte Push-Dienst-Hosts */
  notify_webpush_contact?: string;
  notify_webpush_allowed_hosts?: string;
  skill_instruction_max_chars?: number;
  /** Mikrofon-Knopf an großen Textfeldern (Spracherkennung des Browsers). */
  speech_input_enabled?: boolean;
  speech_input_language?: string;
  grooming_max_tasks?: number;
  grooming_description_chars?: number;
  automation_auto_sync_enabled?: boolean;
  release_order_check_enabled?: boolean;
  release_order_allow_override?: boolean;
  code_map_max_files?: number;
  ai_attachments_max_count?: number;
  ai_attachments_max_mb?: number;
  default_budget_sp: number;
  worker_idle_threshold_minutes: number;
  ui_polling_seconds: number;
  preview_static_max_slots?: number;
  preview_static_ttl_hours?: number;
  preview_backend_max_slots?: number;
  preview_backend_ttl_hours?: number;
  worker_change_check_hours?: number;
  solo_mode_enabled?: boolean;
  /** TW-831: Name der eigenen Organisation und Ziele für den Wechsel */
  organisation_name?: string;
  other_installations?: InstallationEntry[];
  worker_scaling_enabled?: boolean;
  worker_scaling_min?: number;
  worker_scaling_max?: number;
  worker_command_guard_enabled?: boolean;
  worker_command_guard_allowed_containers?: string;
  worker_command_guard_write_paths?: string;
  worker_check_allowed_commands?: string;
  worker_host: string;
  forgejo_base_url: string;
  litellm_base_url: string;
  ai_worker_profiles: AIWorkerProfile[];
  ai_worker_routes: Record<AIWorkerPurpose, string> & { SERVICEDESK?: string };
  default_task_category: string;
  default_username: string;
  default_training_audience: string;
  log_level: string;
  brand_product_name: string;
  brand_primary_color: string;
  brand_accent_color: string;
  brand_logo_data_url: string;
  brand_mark_data_url: string;
  updated_at: string;
  operating_profile?: OperatingProfileInfo;
  runbook_url?: string;
}

export type OperatingProfileName = 'entwicklung' | 'heimserver' | 'organisation';
export type OperatingStageName = 'test' | 'staging' | 'produktion';

export interface ProfileLockedSetting {
  key: string;
  label: string;
  value: string;
  reason: string;
  setting_field?: string | null;
}

export interface OperatingProfileInfo {
  profile: OperatingProfileName;
  profile_label: string;
  stage: OperatingStageName;
  stage_label: string;
  locked_settings: ProfileLockedSetting[];
  locked_fields: Record<string, string>;
}

export interface SystemLogsResponse {
  file_path: string;
  total_lines: number;
  lines: string[];
}

export type SystemSettingsUpdate = Partial<Omit<SystemSettings, 'updated_at' | 'operating_profile' | 'runbook_url'>> & { confirm_credential_targets?: boolean };

export type AIWorkerPurpose = 'IMPLEMENTATION' | 'CODE_REVIEW' | 'TROUBLESHOOT' | 'YAML_GEN' | 'ANALYSIS' | 'CUSTOM';
export type AIWorkerKind = 'CLI' | 'LITELLM';
/** CLI-Adapter kommen aus dem Backend (GET /ai/worker/adapters), dazu das LiteLLM-Gateway. */
export type AIWorkerAdapter = string;

/** TW-571: Ein CLI-Adapter aus config/cli_adapters.py. */
export interface WorkerAdapter {
  value: string;
  label: string;
  run_label?: string;
  mention?: string;
  icon?: string;
  /** Fähigkeit, die der Worker in `capabilities` melden muss (z. B. „opencode“). */
  required_capability?: string;
  reasoning_effort?: boolean;
}
export interface AIWorkerProfile {
  id: string;
  name: string;
  kind: AIWorkerKind;
  target: string;
  adapter: AIWorkerAdapter;
  enabled: boolean;
  purposes: AIWorkerPurpose[];
  auth_mode: string;
  /** Modell oder Alias; leer = Config-Datei bzw. Standard der CLI. */
  model?: string;
  /** Nur Claude (--fallback-model). */
  fallback_model?: string;
  /** Nur Codex (model_reasoning_effort). */
  reasoning_effort?: string;
}

export interface WorkerModels {
  cli: string;
  models: { id: string; label: string }[];
  /** Modell aus der Config-Datei der CLI auf dem Worker. */
  default: string;
  supported: boolean;
  error: string;
}

// ─── TW-66: Team-Posteingang (/inbox) Kanban & Triage ────────────────────────

export type InboxItemKind =
  | 'ARCH_GATE'
  | 'CODE_GATE'
  | 'TASK_REVIEW'
  | 'PAUSED_TASK'
  | 'AI_QUESTION'
  | 'PREVIEW_FEEDBACK'
  | 'MENTION'
  | 'SERVICE_DESK'
  | 'SYSTEM_NOTICE';

export interface PreviewFeedbackOption {
  task_id: string;
  task_key: string;
  title: string;
  is_candidate: boolean;
}

export type InboxTriageStatus = 'NEW' | 'WAITING' | 'READY_FOR_REVIEW' | 'DONE';
export type InboxViewMode = 'list' | 'kanban';
export type InboxSortOption = 'PRIORITY' | 'NEWEST' | 'OLDEST';

export interface InboxItem {
  id: string;
  kind: InboxItemKind;
  triage_status: InboxTriageStatus;
  title: string;
  subtitle: string;
  detail: string;
  priority: TaskPriority;
  target_route: string;
  project_id?: string | null;
  project_name?: string | null;
  thread_id?: string | null;
  thread_key: string;
  thread_title?: string | null;
  task_id?: string | null;
  task_key: string;
  ticket_id?: string | null;
  ticket_key: string;
  assignee_username: string;
  assignee_display: string;
  assignee_type: 'HUMAN' | 'AI';
  source_status: string;
  version: string;
  created_at: string;
  updated_at: string;
  can_transition: boolean;
  can_approve: boolean;
  allowed_target_statuses: InboxTriageStatus[];
  requires_confirmation_for: InboxTriageStatus[];
  permission_hint: string;
  primary_action_label?: string | null;
  /** Strukturierte KI-Rückfrage („Wartet auf Antwort“): Antwort mit Optionen direkt auf der Karte. */
  question_id?: string | null;
  answer_options?: string[];
  can_answer?: boolean;
  /** Mehrdeutiges Vorschau-Feedback (TW-322 / TW-310): Story-Zuordnung & KI-Vorschlag im Eingang. */
  preview_feedback_id?: number | null;
  preview_feedback_screenshot_url?: string | null;
  preview_feedback_stories?: PreviewFeedbackOption[];
  preview_feedback_ai_status?: string | null;
  preview_feedback_ai_task_id?: string | null;
  preview_feedback_ai_task_key?: string | null;
  preview_feedback_ai_task_title?: string | null;
  preview_feedback_ai_reason?: string | null;
  can_assign_feedback?: boolean;
}

export interface InboxCounts {
  total_active: number;
  new: number;
  waiting: number;
  ready_for_review: number;
  done: number;
  arch: number;
  review: number;
  paused_or_sd: number;
}

export interface InboxListResponse {
  revision: string;
  generated_at: string;
  counts: InboxCounts;
  items: InboxItem[];
}

export interface InboxRevisionResponse {
  revision: string;
  total_active: number;
}

export interface InboxTransitionRequest {
  item_id: string;
  target_status: InboxTriageStatus;
  action?: 'APPROVE' | string;
  expected_version?: string;
}

export interface InboxTransitionResponse {
  success: boolean;
  message: string;
  revision: string;
  item: InboxItem;
}

export interface RoleProfileNavItem {
  to: string;
  label: string;
  icon: string;
  group: string;
  badge?: string;
}

/** Alias aus TW-78 */
export type RoleProfileExtraNav = RoleProfileNavItem;

export interface RoleProfile {
  key: string;
  label: string;
  start_route: string;
  hidden_routes: string[];
  extra_nav: RoleProfileNavItem[];
  dashboard_tiles: Record<string, unknown>[];
  thread_templates: Record<string, unknown>[];
  updated_at: string;
}

export interface RoleProfileUpdate {
  label: string;
  start_route: string;
  hidden_routes: string[];
  extra_nav?: RoleProfileNavItem[];
}




// --- Konzept-Threads (Brainstorming → Umsetzungsplan) ---

export type ConceptProvider = 'worker-claude' | 'worker-agy' | 'worker-codex' | 'litellm';

export interface ConceptMessage {
  id: string;
  role: 'USER' | 'ASSISTANT' | 'SYSTEM';
  author_name: string;
  content: string;
  model_name: string;
  duration_ms: number;
  summarized: boolean;
  created_at: string;
  /** Lage-Thread: Aktionsvorschläge der KI (nur bei eingeschaltetem Lagebild). */
  actions?: ConceptAction[];
  executed_actions?: ConceptActionResult[];
}

export interface ConceptAction {
  type: 'set_status' | 'sync' | 'publish' | 'create_task';
  task_kind?: TaskKind;
  task?: string;
  status?: string;
  title?: string;
  description?: string;
  reason?: string;
}

export interface ConceptActionResult {
  index: number;
  ok: boolean;
  message: string;
  actor?: string;
  at?: string;
}

export interface PlanTaskDraft {
  key: string;
  title: string;
  description: string;
  acceptance_criteria: string[];
  required_skill: string;
  category: string;
  story_points: number;
  /** Prüfaufgabe: liest nur und liefert einen Bericht. */
  kind?: TaskKind;
  /** Name der Anwendung (Repo), in der der Task arbeitet; leer = Hauptanwendung. */
  application?: string;
  depends_on: string[];
}

/** Release-Entwurf des Plans. Ohne Titel legt „Plan übernehmen“ kein Release an. */
export interface PlanReleaseDraft {
  /** TW-338: vorhandenes Release statt Neuanlage (leer = neues Release aus Version/Titel/Ziel). */
  release_id?: string;
  version: string;
  title: string;
  goal: string;
}

export interface PlanCheckWarning {
  task_key: string;
  kind: 'UNKNOWN_APPLICATION' | 'OTHER_APPLICATION' | 'NOT_FOUND';
  path: string;
  message: string;
}

/** Ergebnis der Prüfung des Entwurfs gegen die Repos des Projekts. */
export interface PlanCheck {
  warnings: PlanCheckWarning[];
  paths_checked: boolean;
  /** Anwendungen, deren Dateiliste nicht abrufbar war. */
  unchecked: string[];
  checked_at?: string;
}

export interface PlanThreadDraft {
  key: string;
  title: string;
  objective: string;
  description: string;
  priority: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  depends_on: string[];
  tasks: PlanTaskDraft[];
}

export interface PlanDraft {
  summary_markdown: string;
  /** Ziel-Struktur für alle Tasks des Plans: Ordner, App-Grenzen, Wiederverwenden statt Kopieren. */
  target_structure_markdown?: string;
  release?: PlanReleaseDraft;
  threads: PlanThreadDraft[];
}

export interface ConceptPlanState {
  draft?: PlanDraft;
  check?: PlanCheck;
  release_version?: string;
  applied?: boolean;
  applied_by?: string;
  applied_at?: string;
  updated_by?: string;
  model?: string;
  created_thread_ids?: string[];
}

export interface ConceptSummary {
  id: string;
  thread_key: string;
  project_id: string;
  project_name: string;
  title: string;
  status: string;
  ai_provider: ConceptProvider | '';
  ai_model: string;
  ai_model_resolved: string;
  message_count: number;
  plan_applied: boolean;
  archived?: boolean;
  updated_at: string;
}

export interface Concept extends ConceptSummary {
  objective: string;
  description: string;
  documentation_markdown: string;
  conversation_summary: string;
  is_paused: boolean;
  project_has_repo: boolean;
  messages: ConceptMessage[];
  plan_draft: ConceptPlanState;
  /** Nach der Übernahme: angelegte Tasks in Umsetzungsreihenfolge. */
  plan_tasks?: ConceptPlanTask[];
  /** Repo-Kontext für KI-Runden und „Plan ableiten“ (am Konzept gemerkt). */
  use_repo_context?: boolean;
  /** Verwandte Anwendungen aus dem Inventar (Repos lesend). */
  related_application_ids?: string[];
  /** Von Hand mitgegebene Dateien und Ordner (enden mit „/“) im Projekt-Repo. */
  context_paths?: string[];
  /** Offene „nicht geprüft“-Punkte der letzten KI-Antwort (für den Prüfauftrag). */
  open_check_points?: string[];
  job?: ConceptJob;
  situation_enabled?: boolean;
  /** Bestätigte Ziel-Struktur; geht in den Prompt jedes Tasks aus diesem Konzept. */
  target_structure?: string;
}

export interface ConceptPlanTask {
  id: string;
  task_key: string;
  title: string;
  status: TaskStatus;
  plan_key: string;
  plan_step: number | null;
  thread_key: string;
  /** Offene Vorgänger (Task-Keys), auf die dieser Task wartet. */
  waiting_for: string[];
}

/** KI-Runde im Hintergrund: läuft weiter, auch wenn der Browser geschlossen wird. */
export interface ConceptJob {
  status?: 'RUNNING' | 'DONE' | 'FAILED';
  kind?: 'message' | 'derive' | 'verify' | 'check' | 'retry';
  input?: string;
  actor?: string;
  error?: string;
  error_code?: number;
  started_at?: string;
  finished_at?: string;
  /** Was von den gewählten verwandten Repos in der letzten Runde wirklich mitging. */
  related_repos?: ConceptRelatedRepoStatus[];
  /** Dateien des Projekt-Repos, die in der letzten Runde im Prompt standen; cut = nur der Anfang. */
  repo_files?: { path: string; cut: boolean }[];
  /** Von Hand gewählte Pfade, die nicht gelesen werden konnten. */
  repo_missing?: string[];
  /** Pfade und Suchwörter, die die KI in dieser Runde selbst nachgefordert hat. */
  repo_requested?: string[];
  /** Grund, warum die letzte Runde ohne das Projekt-Repo lief (Klon fehlt oder ist nicht lesbar). */
  repo_unavailable?: string;
  /** Die Runde wartet, weil kein Worker neue Läufe annimmt. */
  wait_reason?: string;
  /** Laufende Wiederholung mit nachgeladenen Dateien (1 oder 2). */
  repeat?: number;
}

export interface ConceptRelatedRepoStatus {
  name: string;
  status: 'ok' | 'cut' | 'dropped' | 'unreadable' | 'no_repo';
  reason: string;
  files: string[];
}

export interface ConceptCreatedThread {
  id: string;
  thread_key: string;
  title: string;
  position: number | null;
  task_count: number;
}

export interface TaskOverlapRef {
  task_id: string;
  task_key: string;
  title: string;
  status: string;
}

export interface TaskOverlapItem extends TaskOverlapRef {
  release_version: string | null;
  files: string[];
  /** Gemeinsame Dateien, die nur als Hinweis zählen (Doku-Muster aus den Einstellungen). */
  doc_files?: string[];
  hint_only?: boolean;
  symbols: string[];
  source: 'Worktree' | 'Analyse';
}

export interface TaskMergedOverlapItem extends TaskOverlapRef {
  release_version: string | null;
  files: string[];
  symbols: string[];
  merged_at: string | null;
  /** Nur in der Merge-Prüfung: warum sich nicht feststellen ließ, ob der PR den Task schon enthält. */
  check_error?: string;
}

export interface EarlierOpenReleaseItem {
  id: string;
  version: string;
  title: string;
  status: ReleaseStatus;
  order: number | null;
  target_date: string | null;
  tasks_total: number;
  tasks_open: number;
}

export interface TaskMergeCheckState {
  enabled: boolean;
  ok_to_merge: boolean;
  requires_override: boolean;
  allow_override: boolean;
  hard_block_reason: string | null;
  task_release: {
    id: string;
    version: string;
    title: string;
    order: number | null;
    target_date: string | null;
  } | null;
  blockers: TaskOverlapRef[];
  earlier_open_releases: EarlierOpenReleaseItem[];
  merged_overlaps: TaskMergedOverlapItem[];
  reasons: string[];
}

export interface TaskOverlapState {
  enabled: boolean;
  allow_parallel: boolean;
  surface: {
    status: 'NONE' | 'RUNNING' | 'DONE' | 'FAILED';
    files: string[];
    symbols: string[];
    note: string;
    error: string;
    /** Hinweis, z. B. automatischer zweiter Versuch nach erschöpftem Kontingent. */
    info?: string;
    /** Worker-Profil des letzten Laufs. */
    profile_id?: string;
    /** Der letzte Lauf durfte bei erschöpftem Kontingent nicht auf ein anderes Profil ausweichen. */
    fixed_profile?: boolean;
    /** Der letzte Lauf endete mit erschöpftem Kontingent bei festem Profil. */
    quota_pause?: boolean;
    analyzed_at: string | null;
    synced_main_at?: string | null;
    run_id: string | null;
    /** Nach dieser Analyse wechselt der Task bei konfliktfreiem Ergebnis selbst nach „In Bearbeitung“. */
    pending_start?: boolean;
    /** Warum ein gemerkter Start nicht ausgeführt wurde. */
    start_note?: string;
  };
  /** Einstellung: Analyse und Start in einem Schritt. */
  auto_start?: boolean;
  /** Nachbesserung auf dem bestehenden Stand: startet ohne neue Prüfung, nachgeprüft wird nach dem Lauf. */
  rework?: {
    /** Der Wechsel nach „In Bearbeitung“ wäre jetzt eine Nachbesserung. */
    eligible: boolean;
    /** Der Task läuft gerade als Nachbesserung. */
    active: boolean;
    started_at?: string | null;
    checked_at?: string | null;
    /** Dateien, die der letzte Lauf zusätzlich angefasst hat. */
    added_files: string[];
    /** Ergebnis der Nachprüfung, wenn dabei eine Überschneidung gefunden wurde. */
    note: string;
  };
  blockers: TaskOverlapRef[];
  overlaps: TaskOverlapItem[];
  /** Tasks, mit denen nur Doku-Dateien gemeinsam sind – kein Hindernis. */
  doc_hints?: TaskOverlapItem[];
  merged_overlaps?: TaskMergedOverlapItem[];
  unresolved_task_ids: string[];
  decision: { action?: string; reason?: string; by?: string; at?: string };
  needs_analysis: boolean;
  can_start: boolean;
}

export type OverlapAction = 'SEQUENTIAL' | 'COMBINE' | 'PARALLEL' | 'SKIP';

/** Backlog-Grooming (TW-165): ein Vorschlag der KI, den der PO einzeln übernimmt oder ablehnt. */
export interface GroomingSuggestion {
  id: string;
  kind: 'MERGE' | 'CLOSE' | 'UPDATE' | 'LINK' | 'THREAD';
  kind_label: string;
  state: 'OPEN' | 'APPLIED' | 'REJECTED' | 'FAILED';
  rationale: string;
  task_keys: string[];
  titles?: Record<string, string>;
  result: string;
  decided_by?: string;
  decided_at?: string;
  keep?: string;
  merge?: string[];
  task?: string;
  changes?: Partial<Record<'title' | 'description' | 'priority', string>>;
  before?: Partial<Record<'title' | 'description' | 'priority', string>>;
  source?: string;
  target?: string;
  relation?: 'BLOCKS' | 'RELATES_TO' | 'DUPLICATES';
  tasks?: string[];
  thread?: string;
  thread_title?: string;
}

export interface GroomingSession {
  id: string;
  project_id: string;
  application_id: string | null;
  status: 'OPEN' | 'CLOSED';
  task_count: number;
  open_suggestions: number;
  applied_suggestions: number;
  job: { status?: 'RUNNING' | 'DONE' | 'FAILED'; error?: string; started_at?: string };
  created_by: string;
  created_at: string;
  updated_at: string;
  messages?: Array<{ role: 'USER' | 'ASSISTANT' | 'SYSTEM'; content: string; author?: string; at?: string }>;
  suggestions?: GroomingSuggestion[];
  /** Nur in der Antwort auf „übernehmen“: Grund, warum der Vorschlag nicht mehr passt. */
  error?: string;
}

/** Brainstorming für Tasks als gespeicherte Sitzung (TW-96). */
export interface BrainstormMessage {
  role: 'user' | 'assistant';
  text: string;
  model?: string;
  duration_ms?: number;
  doc_names?: string[];
  image_names?: string[];
  at?: string;
}

export interface BrainstormSessionSummary {
  id: string;
  title: string;
  state: 'IDLE' | 'RUNNING' | 'FAILED';
  rounds: number;
  project_id: string | null;
  thread_id: string | null;
  is_archived: boolean;
  created_by: string;
  updated_at: string;
  created_at: string;
}

export interface BrainstormSession extends BrainstormSessionSummary {
  messages: BrainstormMessage[];
  error: string;
  last_cli: string;
  run_started_at: string | null;
  timeout_seconds: number;
}

export interface VerificationContext {
  application: string;
  repo: string;
  worktree: string;
  profile: string;
  commands: string[];
  warning: string;
}

/** Nachweis vor dem Merge bei Repos ohne CI (Prüflauf im Worktree). */
export interface VerifyEvidence {
  required: boolean;
  state: 'not_needed' | 'passed' | 'running' | 'failed' | 'missing' | 'no_commands';
  message: string;
  commands: string[];
  verification_context?: VerificationContext;
  can_start: boolean;
  /** Bewusster Merge ohne Nachweis ist möglich (nie bei Release-Tasks). */
  allow_override: boolean;
  run: {
    id: string;
    state: 'RUNNING' | 'PASSED' | 'FAILED';
    head_sha: string;
    commands: string[];
    output: string;
    error: string;
    triggered_by: string;
    created_at: string | null;
    finished_at: string | null;
  } | null;
}

/** Fund des Secret-Scans (gitleaks); der Wert ist immer maskiert (TW-514). */
export interface SecretFinding {
  commit: string;
  commit7: string;
  file: string;
  line: number | null;
  rule: string;
  value: string;
}

/** Schwachstelle aus pip-audit/npm audit im CI-Log (TW-514). */
export interface AuditFinding {
  ecosystem: string;
  package: string;
  version: string;
  severity: string;
  ids: string[];
  fix: string;
}

/** Fund des Export-Scans auf private Bezüge (TW-590): nur Datei und Zeile, kein Muster. */
export interface PublicFinding {
  file: string;
  line: number | null;
}

/** Auszug aus dem Log des fehlgeschlagenen CI-Jobs (TW-514). */
export interface CiLogExcerpt {
  kind: 'secret_scan' | 'public_scan' | 'audit' | 'tests' | 'generic' | 'unavailable';
  job: string;
  secret_findings: SecretFinding[];
  public_findings?: PublicFinding[];
  audit_findings: AuditFinding[];
  /** Namen der gescheiterten Tests, sofern im Log erkennbar. */
  failed_tests?: string[];
  lines: string[];
  /** true = im aktuellen Stand behoben, aber noch in einem früheren Commit des PRs. */
  history_only: boolean | null;
  error: string;
}

/** Fund des Vorab-Secret-Scans am Worker vor dem Push (TW-514). */
export interface SecretScanResult {
  state: 'current' | 'history' | string;
  findings: SecretFinding[];
}

/** Fund des Vorab-Export-Scans am Worker vor dem Push (TW-590). */
export interface PublicScanResult {
  state: 'findings' | string;
  findings: PublicFinding[];
}

export interface CiDetails {
  sha: string;
  sha7: string;
  checked_at: string;
  failed_job: string;
  failed_jobs: string[];
  run_url: string;
  previous_sha: string;
  previous_sha7: string;
  same_as_last_failure: boolean | null;
  stand_label: string;
  log_excerpt?: CiLogExcerpt | null;
}

export interface TaskPullRequest {
  sync_ci_required?: boolean;
  after_sync?: boolean;
  approved?: boolean;
  exists: boolean;
  number: number | null;
  url: string;
  state: string;
  merged: boolean;
  mergeable: boolean | null;
  ci_state: 'success' | 'pending' | 'failure' | 'none' | 'unknown';
  ci_description: string;
  ci_details?: CiDetails | null;
  verify?: VerifyEvidence | null;
  preview?: {
    status: 'queued' | 'running' | 'ready' | 'failed' | 'expired';
    message: string;
  } | null;
  apex_preview_available?: boolean;
  apex_preview?: ApexPrPreview | null;
  message: string;
}

export interface ApexPrPreview {
  app_id: number;
  status: 'queued' | 'running' | 'ready' | 'stale' | 'failed' | 'deleting';
  commit_sha: string;
  url: string;
  message: string;
}

export interface RepoHealthWorktree {
  path: string;
  branch: string;
  ahead: number;
  behind: number;
  uncommitted: number;
  files: number;
  new_migrations: string[];
}

export interface RepoHealth {
  supported: boolean;
  message?: string;
  base_branch?: string;
  fetched?: boolean;
  local_ahead?: number;
  local_behind?: number;
  unpushed_commits?: string[];
  worktrees?: RepoHealthWorktree[];
  /** TW-230: Versioniertes Build-Profil des Basiszweigs laut Worker ('' = kein Profil). */
  build_profile?: string;
  build_profile_error?: string;
  /** Aus den Prüfbefehlen des Projekts abgeleitetes Profil ('' = keins). */
  project_build_profile?: string;
  build_profile_warning?: string;
  warnings?: string[];
  ok?: boolean;
}

// ─── Floorplan-Code-Karte (/code-map) ────────────────────────────────────────

export type CodeMapHeat = 'HOTSPOT' | 'ACTIVE_AI' | 'ACTIVE' | 'PLANNED' | 'QUIET';

export interface CodeMapTaskRef {
  id: string;
  task_key: string;
  title: string;
  status: TaskStatus;
  priority: TaskPriority;
  has_running_ai: boolean;
  release_version: string | null;
  thread_key: string | null;
  touched_files_in_room: string[];
}

export interface CodeMapHotspotFile {
  path: string;
  task_keys: string[];
}

export interface CodeMapFileEntry {
  path: string;
  size: number;
  active_task_keys: string[];
  planned_task_keys: string[];
  merged_task_keys: string[];
  has_running_ai: boolean;
  is_hotspot: boolean;
}

export interface CodeMapRoom {
  key: string;
  label: string;
  wing_key: string;
  wing_label: string;
  file_count: number;
  total_bytes: number;
  heat: CodeMapHeat;
  active_tasks: CodeMapTaskRef[];
  planned_tasks: CodeMapTaskRef[];
  recent_merged_tasks: CodeMapTaskRef[];
  hotspot_files: CodeMapHotspotFile[];
  files: CodeMapFileEntry[];
}

export interface CodeMapWing {
  key: string;
  label: string;
  rooms_count: number;
  files_count: number;
  rooms: CodeMapRoom[];
}

export interface ProjectCodeMap {
  project_id: string;
  project_name: string;
  has_repo_path: boolean;
  has_git_url: boolean;
  repo_path: string;
  cache: {
    has_scan: boolean;
    scanned_at: string | null;
    source: string;
    base_branch: string;
    commit_sha: string;
    total_tracked_files: number;
    truncated: boolean;
  };
  scan_result?: {
    success: boolean;
    worker_sleeping: boolean;
    source: string;
    message: string;
  } | null;
  summary: {
    wings_count: number;
    rooms_count: number;
    total_files: number;
    active_tasks_count: number;
    running_ai_count: number;
    planned_tasks_count: number;
    hotspot_rooms_count: number;
    hotspot_files_count: number;
  };
  wings: CodeMapWing[];
}

// ─── Anwendungskatalog / Service-Inventar (TH-12 / TW-37..TW-39) ─────────────

export type ApplicationServiceType =
  | 'APPLICATION'
  | 'MODULE'
  | 'FIREWALL'
  | 'SERVER'
  | 'NETWORK'
  | 'WAF'
  | 'IDP'
  | 'CERTIFICATE'
  | 'DATABASE'
  | 'DEVICE'
  | 'OTHER';

export type ApplicationLifecycleStatus =
  | 'IN_DEVELOPMENT'
  | 'ON_TEST'
  | 'IN_OPERATION'
  | 'PHASE_OUT'
  | 'RETIRED';

export type ApplicationCriticality = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
export type ApplicationOrigin = 'MANUAL' | 'IMPORT' | 'AI_LEARNED' | 'CMDB';
export type ApplicationDependencyKind =
  | 'USES'
  | 'EMBEDS'
  | 'RUNS_ON'
  | 'PROTECTED_BY'
  | 'AUTHENTICATES_VIA';
export type ApplicationDependencyStatus = 'PROPOSED' | 'CONFIRMED' | 'REJECTED';

export interface ProjectApplicationLink {
  id: string;
  name: string;
  lifecycle_status: ApplicationLifecycleStatus;
  is_primary: boolean;
}

export type DummyProfile = 'WEB_MOCK' | 'APEX' | 'DEVICE_SIM' | 'IMAGES' | 'NONE';
export type ImplementationTemplateStatus = 'DRAFT' | 'APPROVED';

export interface DesignGuide {
  id: string;
  name: string;
  description: string;
  penpot_ref: string;
  tokens_version: string;
  tokens_json: Record<string, unknown>;
  tokens_filename: string;
  tokens_updated_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DesignGuideIn {
  name: string;
  description?: string;
  penpot_ref?: string;
  tokens_version?: string;
  tokens_json?: Record<string, unknown>;
  tokens_filename?: string;
}

export interface DesignBundleImportResult {
  guides_created: number;
  guides_updated: number;
  templates_created: number;
  templates_updated: number;
  guide_names: string[];
  template_names: string[];
  dry_run: boolean;
  source_type: string;
  source_ref: string;
}

export interface ImplementationTemplate {
  id: string;
  name: string;
  description: string;
  design_guide_id: string | null;
  design_guide_name: string;
  dummy_profile: DummyProfile;
  technology: string;
  git_url: string;
  repo_path: string;
  template_path: string;
  skill_id: string;
  component_library: string;
  pinned_commit: string;
  status: ImplementationTemplateStatus;
  created_at: string;
  updated_at: string;
}

export interface ImplementationTemplateIn {
  name: string;
  description?: string;
  design_guide_id?: string | null;
  dummy_profile?: DummyProfile;
  technology?: string;
  git_url?: string;
  repo_path?: string;
  template_path?: string;
  skill_id?: string;
  component_library?: string;
  pinned_commit?: string;
  status?: ImplementationTemplateStatus;
}

export interface ImplementationTemplateSuggestion {
  template: ImplementationTemplate;
  score: number;
  match_reasons: string[];
  is_recommended: boolean;
}

export interface EapBuild {
  tool: 'gradle' | 'maven';
  java: number;
  server: 'eap' | 'tomcat' | 'wildfly';
  version: string;
}

export interface EapScan {
  state: 'RUNNING' | 'DONE' | 'FAILED';
  config?: Partial<EapBuild>;
  message?: string;
}

export interface Application {
  eap_build?: EapBuild | null;
  id: string;
  name: string;
  short_key?: string;
  description: string;
  dummy_profile?: DummyProfile;
  simulator_ha_url?: string;
  design_guide_id?: string | null;
  design_guide_name?: string;
  implementation_template_id?: string | null;
  implementation_template_name?: string;
  service_type: ApplicationServiceType;
  lifecycle_status: ApplicationLifecycleStatus;
  criticality: ApplicationCriticality;
  business_owner: string;
  technical_owner: string;
  git_url: string;
  repo_path: string;
  handbook_url: string;
  external_id: string;
  origin: ApplicationOrigin;
  project_count: number;
  sbom_components_total?: number | null;
  sbom_vuln_critical?: number | null;
  sbom_vuln_high?: number | null;
  sbom_vuln_medium?: number | null;
  sbom_vuln_low?: number | null;
  sbom_license_issues?: number | null;
  sbom_scanner?: string;
  sbom_format?: string;
  sbom_report_url?: string;
  sbom_commit_sha?: string;
  /** TW-479: Anwendung erscheint in der öffentlichen Roadmap */
  public_roadmap?: boolean;
  sbom_updated_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApplicationIn {
  eap_build?: EapBuild | null;
  name: string;
  short_key?: string;
  description?: string;
  dummy_profile?: DummyProfile;
  simulator_ha_url?: string;
  design_guide_id?: string | null;
  implementation_template_id?: string | null;
  service_type?: ApplicationServiceType;
  lifecycle_status?: ApplicationLifecycleStatus;
  criticality?: ApplicationCriticality;
  business_owner?: string;
  technical_owner?: string;
  git_url?: string;
  repo_path?: string;
  handbook_url?: string;
  external_id?: string;
  origin?: ApplicationOrigin;
}

export interface ApplicationDependency {
  id: string;
  source_id: string;
  source_name: string;
  target_id: string;
  target_name: string;
  kind: ApplicationDependencyKind;
  embedded_version: string;
  description: string;
  status: ApplicationDependencyStatus;
  origin: string;
  evidence: Array<Record<string, unknown>>;
  last_seen_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApplicationDependenciesResponse {
  outgoing: ApplicationDependency[];
  incoming: ApplicationDependency[];
}

export interface ApplicationDependencyIn {
  source_id: string;
  target_id: string;
  kind?: ApplicationDependencyKind;
  embedded_version?: string;
  description?: string;
  status?: ApplicationDependencyStatus;
}

export interface InventoryMarkdownImportResult {
  created: number;
  updated: number;
  dependencies: number;
  applications_found: number;
  dry_run: boolean;
}

export interface ForgejoInventorySyncResult extends InventoryMarkdownImportResult {
  source_git_url: string;
  source_file: string;
}

export interface ApplicationReleaseIn {
  version?: string;
  title: string;
  order?: number | null;
  target_date?: string | null;
  goal?: string;
  target_date_kind?: TargetDateKind;
  constraints?: string;
  target_branch?: string;
  base_release_id?: string | null;
  release_kind?: ReleaseKind;
  project_id?: string | null;
  release_notes_user?: string;
  git_tag?: string;
  task_ids?: string[];
}

export interface ApplicationProjectUsageSlice {
  project_id: string | null;
  project_name: string;
  prompts_count: number;
  runs_count: number;
  tokens: number | null;
  duration_ms: number;
  estimated_cost_eur: number | null;
  story_points_total: number;
  story_points_done: number;
}

export interface ApplicationInvolvedProject {
  project_id: string;
  project_name: string;
  status: string;
}

export interface ApplicationLifecycleUsage {
  application_id: string;
  application_name: string;
  from_date?: string | null;
  to_date?: string | null;
  total_prompts: number;
  total_runs: number;
  total_tasks_with_ai: number;
  total_tokens: number | null;
  total_duration_ms: number;
  avg_duration_ms: number;
  estimated_cost_eur: number | null;
  last_activity_at?: string | null;
  total_story_points: number;
  completed_story_points: number;
  releases_count: number;
  patch_releases_count: number;
  backend_tests_total?: number | null;
  backend_tests_passed?: number | null;
  backend_coverage_percent?: number | null;
  frontend_tests_total?: number | null;
  frontend_tests_passed?: number | null;
  frontend_coverage_percent?: number | null;
  sbom_components_total?: number | null;
  sbom_vuln_critical?: number | null;
  sbom_vuln_high?: number | null;
  sbom_vuln_medium?: number | null;
  sbom_vuln_low?: number | null;
  sbom_scanner?: string;
  /** TW-470: Herkunft der SBOM-Kennzahlen und ob eine Komponentenliste gespeichert ist */
  sbom_source_kind?: '' | 'project' | 'application';
  sbom_source_id?: string | null;
  sbom_has_components?: boolean;
  by_person: ProjectAiPersonUsage[];
  by_model: ProjectAiModelUsage[];
  by_purpose: ProjectAiPurposeUsage[];
  by_project: ApplicationProjectUsageSlice[];
  involved_projects: ApplicationInvolvedProject[];
}

export type AutomationRunState = 'ACTIVE' | 'HALTED' | 'DONE' | 'CANCELLED';

export interface AutomationRunStep {
  id: string;
  label: string;
  status: 'done' | 'current' | 'halted' | 'cancelled' | 'open';
}

export interface AutomationRunAction {
  id: string;
  label: string;
}

/** Automatiklauf eines Tasks: Pipeline bis zum Pull-Request, Halt vor „PR mergen“. */
export interface AutomationRun {
  worker_name?: string;
  id: string;
  task_id: string;
  task_key: string;
  task_title: string;
  task_status: string;
  state: AutomationRunState;
  step: string;
  step_label: string;
  steps: AutomationRunStep[];
  halt_code: string;
  halt_reason: string;
  /** Kennung des angezeigten Halts; geht mit jeder Aktion zurück. */
  halt_ref?: string;
  /** Warum der Lauf gerade wartet, z. B. auf das Ende der Wartung */
  wait_reason?: string;
  halt_actions: AutomationRunAction[];
  profile_id: string;
  only_profile: boolean;
  instruction: string;
  execution_run_id?: string | null;
  worktree_path: string;
  branch: string;
  base_branch: string;
  pr_number?: number | null;
  pr_url: string;
  /** Hinweis, wenn CI-Jobs zu lange auf einen Runner warten. */
  ci_waiting?: string;
  /** Angaben zum fehlgeschlagenen CI-Stand bei Halt CI_FAILED (TW-403). */
  ci_failure?: CiDetails | null;
  /** Fund des Vorab-Secret-Scans bei Halt SECRET_FOUND/SECRET_HISTORY (TW-514). */
  secret_scan?: SecretScanResult | null;
  /** Fund des Vorab-Export-Scans bei Halt PRIVATE_REF_FOUND (TW-590). */
  public_scan?: PublicScanResult | null;
  /** Offene Rückfrage der KI, an der der Lauf hält. */
  question?: AgentQuestion | null;
  /** Merge, Test und Prod getrennt, aus Nachweisen. */
  delivery?: TaskDelivery;
  history: Array<{ at: string; step: string; kind: string; note: string }>;
  triggered_by: string;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

export interface ParallelAutomationRun {
  kind: 'RELEASE' | 'CONCEPT' | 'TASK';
  kind_label: string;
  id: string;
  state: 'ACTIVE' | 'HALTED';
  state_label: string;
  label: string;
  release_id?: string | null;
  release_version: string;
  release_title: string;
  current_task_id?: string | null;
  current_task_key: string;
  current_task_title: string;
  project_id?: string | null;
  project_name: string;
  application_id?: string | null;
  application_name: string;
  route: string;
}

export interface AutomationTaskState {
  can_start: boolean;
  block_reason: string;
  /** Prüfaufgabe, deren Beschreibung eine Dateiänderung verlangt (sperrt den Start nicht). */
  kind_hint?: string;
  run: AutomationRun | null;
  parallel_runs?: ParallelAutomationRun[];
}

export interface ConceptAutomationTask {
  task_id: string;
  task_key: string;
  title: string;
  thread_key: string;
  plan_step?: number | null;
  plan_key: string;
  status: string;
  task_kind: string;
  release_version: string;
  waiting_for: string[];
  /** done = erledigt, next = als nächster dran, queued = danach, waiting = wartet auf Vorgänger, attention = hier hält der Lauf an */
  state: 'done' | 'next' | 'queued' | 'waiting' | 'attention' | 'skipped';
  note: string;
}

export interface ConceptAutomationRun {
  id: string;
  thread_id: string;
  state: AutomationRunState;
  profile_id: string;
  only_profile: boolean;
  current_task_id?: string | null;
  current_task_key: string;
  current_task_title: string;
  current_step_label: string;
  halt_code: string;
  halt_reason: string;
  /** Warum der Lauf gerade wartet, z. B. auf das Ende der Wartung */
  wait_reason?: string;
  halt_actions: AutomationRunAction[];
  skipped_task_ids: string[];
  history: Array<{ at: string; kind: string; note: string }>;
  triggered_by: string;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

/** „Automatiklauf vorbereiten“ am Konzept: Reihenfolge, Ziel-Release, Worker-Profil, Freigabepunkte. */
export interface ConceptAutomationPreview {
  thread_id: string;
  thread_key: string;
  title: string;
  can_start: boolean;
  block_reason: string;
  default_profile: { id: string; name: string };
  releases: Array<{ id: string; version: string; title: string; status: string; target_branch: string; task_count: number }>;
  tasks: ConceptAutomationTask[];
  open_count: number;
  checkpoints: string[];
  warnings: string[];
  run: ConceptAutomationRun | null;
  parallel_runs?: ParallelAutomationRun[];
}

/** Zustand eines Tasks im Release-Automatiklauf (TW-346/TW-349). */
export type ReleaseAutomationTaskState = 'done' | 'build' | 'current' | 'skipped' | 'waiting' | 'next' | 'queued';

export interface ReleaseAutomationTask {
  task_id: string;
  task_key: string;
  title: string;
  status: string;
  release_position?: number | null;
  waiting_for: string[];
  pr_number?: number | null;
  state: ReleaseAutomationTaskState;
  /** Während des Laufs entstandener Folgetask (TW-348) */
  followup?: boolean;
}

export type ReleaseAutomationMergeRule = 'MANUAL' | 'AUTO_AFTER_CI';

export interface ReleaseAutomationRun {
  id: string;
  release_id: string;
  state: AutomationRunState;
  profile_id: string;
  profile_name: string;
  only_profile: boolean;
  merge_rule: ReleaseAutomationMergeRule;
  target_task_id?: string | null;
  target_task_key: string;
  target_task_title: string;
  target_problem: string;
  pause_requested: boolean;
  current_task_id?: string | null;
  current_task_key: string;
  current_task_title: string;
  current_run_id?: string | null;
  current_step_label: string;
  halt_code: string;
  halt_reason: string;
  /** Kennung des angezeigten Halts; geht mit jeder Aktion zurück. */
  halt_ref?: string;
  /** Warum der Lauf gerade wartet, z. B. auf das Ende der Wartung */
  wait_reason?: string;
  halt_actions: AutomationRunAction[];
  progress: { done?: number; total?: number; skipped?: string[] };
  skipped_task_ids: string[];
  /** Gemergt, wartet auf den grünen Build des Zielbranches */
  build_gate?: { task_id?: string; task_key?: string; pr_number?: number | null; merge_commit?: string; target_branch?: string; repo?: string; merged_at?: string; opened_at?: string; reason?: string } | null;
  history: Array<{ at: string; kind: string; note: string }>;
  triggered_by: string;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

export interface ReleaseAutomationStatus {
  release_id: string;
  version: string;
  project_id?: string | null;
  application_id?: string | null;
  can_start: boolean;
  block_reason: string;
  auto_merge_enabled?: boolean;
  available_merge_rules?: ReleaseAutomationMergeRule[];
  default_profile: { id: string; name: string };
  available_profiles: Array<{ id: string; name: string; adapter: string; model: string }>;
  tasks: ReleaseAutomationTask[];
  checkpoints: string[];
  run: ReleaseAutomationRun | null;
  parallel_runs?: ParallelAutomationRun[];
}

/** Rückfrage der KI aus einem beendeten Lauf: Befund, Frage, Optionen. Die Antwort startet einen Folgelauf. */
export interface AgentQuestion {
  id: string;
  task_id: string;
  task_key: string;
  task_title: string;
  execution_run_id?: string | null;
  question: string;
  finding: string;
  options: string[];
  status: 'OPEN' | 'ANSWERED' | 'WITHDRAWN';
  answer: string;
  answered_by: string;
  answered_at?: string | null;
  followup_run_id?: string | null;
  created_at: string;
}

export type ReleasePrState = 'none' | 'merged' | 'approved' | 'needs_approval' | 'conflict' | 'closed' | 'unknown';

export interface ReleaseGateTask {
  task_id: string;
  task_key: string;
  title: string;
  status: string;
  pr_number?: number | null;
  pr_url: string;
  pr_state: ReleasePrState;
  pr_state_label: string;
  message: string;
  open: boolean;
  approval_head_sha?: string | null;
}

export interface ReleaseGateStage {
  stage_id: string;
  name: string;
  role: string;
  stage_type: string;
  current_release_version: string;
  allowed: boolean;
  /** Grund, warum das Release (noch) nicht auf diese Stage darf. */
  reason: string;
  note: string;
  can_mark_tasks_done?: boolean;
  mark_tasks_done_reason?: string;
}

/** Lage eines Releases vor Merge und Promote (TW-120). */
export interface ReleaseGate {
  release_id: string;
  is_active: boolean;
  inactive_reason: string;
  target_branch: string;
  merge_allowed: boolean;
  merge_block_reason: string;
  mergeable_count: number;
  tasks: ReleaseGateTask[];
  stages: ReleaseGateStage[];
  /** Rückführung eines ausgerollten Hotfix nach main (leer = keine). */
  backmerge?: ReleaseBackmerge;
}

export interface ReleaseBackmerge {
  state?: 'OPEN' | 'MERGED' | 'ERROR';
  number?: number | null;
  url?: string;
  conflict?: boolean;
  message?: string;
}

export interface ReleaseMergeResult {
  release_id: string;
  merged: Array<{ task_id: string; pr_number?: number | null }>;
  skipped: Array<{ task_id: string; pr_number?: number | null; reason: string; message: string }>;
}

export interface UrgentTaskRow {
  task_id: string;
  task_key: string;
  title: string;
  status: string;
  pr_number?: number | null;
  on_main: boolean;
}

/** Vorschau einer dringenden Änderung (TW-124): Vorziehen oder Release-Schnitt, mit Empfehlung. */
export interface UrgentChangePreview {
  release_id: string;
  release_version: string;
  task: UrgentTaskRow;
  recommendation: 'ADVANCE' | 'CUT';
  reason: string;
  target_date_fixed: boolean;
  advance: { moving: UrgentTaskRow[]; waiting: UrgentTaskRow[]; to_sync: UrgentTaskRow[]; note: string };
  cut: { a1: UrgentTaskRow[]; a2: UrgentTaskRow[]; to_sync: UrgentTaskRow[]; note: string };
  shifted_releases: Array<{ release_id: string; version: string; order: number }>;
}

export interface PlanningProposalRelease {
  version: string;
  title: string;
  order: number;
  target_stage: string;
  goal: string;
  target_date: string | null;
  target_date_kind: TargetDateKind;
  constraints: string;
  task_keys: string[];
  rationale: string;
  existing_release_id?: string | null;
}

export interface PlanningProposal {
  releases?: PlanningProposalRelease[];
  unassigned?: Array<{ task_key: string; reason: string }>;
  notes?: string;
  source?: string;
  result?: Array<{ release_id: string; version: string; created: boolean; task_keys: string[] }>;
}

export interface PlanningContextTask {
  id: string;
  task_key: string;
  title: string;
  status: string;
  links: Array<{ label: string; task_key: string; title: string; status: string; in_selection: boolean }>;
}

/** Planungssitzung im Release-Plan (TH-30): Auswahl, Verlauf, Vorschlag. Angelegt wird erst nach Bestätigung. */
export interface PlanningSession {
  id: string;
  project_id: string;
  status: 'OPEN' | 'CONFIRMED' | 'CANCELLED';
  selection_mode: 'STATUS' | 'TQL';
  selection_statuses: string[];
  tql_query: string;
  task_ids: string[];
  task_count: number;
  messages: Array<{ role: 'USER' | 'ASSISTANT' | 'SYSTEM'; content: string; author?: string; at?: string }>;
  proposal: PlanningProposal;
  job: { status?: 'RUNNING' | 'DONE' | 'FAILED'; error?: string };
  created_by: string;
  created_at: string;
  updated_at: string;
  closed_at?: string | null;
  context?: { tasks: PlanningContextTask[]; stages: Array<{ name: string; role: string }> } | null;
}

/** Vorschau eines Hotfix-Release vom Prod-Stand (TW-125). */
export interface HotfixPreview {
  possible: boolean;
  reason: string;
  base_release_id?: string;
  base_version?: string;
  base_title?: string;
  prod_commit_sha?: string;
  needs_commit?: boolean;
  version?: string;
  needs_version?: boolean;
  branch?: string;
  /** TW-172: auf Prod läuft ein anderer Commit als vermerkt */
  running_commit?: string;
  stale?: boolean;
  stale_message?: string;
}

/** Feste Rollen für API-Tokens und Sitzungen (TW-390). */
export type ApiTokenRole = 'DEVELOPER' | 'PRODUCT_OWNER' | 'ARCHITECT' | 'OPERATOR' | 'SECURITY' | 'ADMIN';

/** Anmeldestatus und öffentliche Angaben für die Anmeldeseite. */
/** Andere Installation, zu der die angemeldete Person wechseln darf (TW-831). */
export interface OtherInstallation {
  name: string;
  url: string;
}

/** Eintrag in den Einstellungen: `organisations` ist der Zusatz an der Rolle, z. B. OKZ=TEST-02. */
export interface InstallationEntry extends OtherInstallation {
  organisations: string;
}

export interface AuthStatus {
  write_protection: boolean;
  forced_off: boolean;
  strict_auth?: boolean;
  password_set: boolean;
  setup_required?: boolean;
  setup_code_required?: boolean;
  admin_username?: string;
  brand_product_name?: string;
  brand_logo_data_url?: string;
  authenticated: boolean;
  username: string;
  role?: string;
  via: '' | 'session' | 'token' | 'proxy';
  /** Grund, wenn der Anmelde-Proxy einen Benutzer ohne Zugang meldet. */
  access_denied?: string;
  /** Nur bei Anmeldung über den Proxy: lesbarer Name, E-Mail und Abmeldeadresse des Proxys (TW-797). */
  display_name?: string;
  email?: string;
  logout_url?: string;
  /** Nur bei Anmeldung über den Proxy (TW-831): Name der eigenen Organisation und erlaubte andere Installationen. */
  organisation?: string;
  other_installations?: OtherInstallation[];
}

export interface ApiTokenInfo {
  id: string;
  name: string;
  role?: string;
  created_at: string;
  created_by: string;
  /** Klartext, nur direkt nach dem Erzeugen. */
  token?: string | null;
}

/** Benutzerkonto für eigene Anmeldung mit fester Rolle (TW-566). */
export interface AccountInfo {
  id: number;
  username: string;
  display_name: string;
  role: ApiTokenRole;
  is_active: boolean;
  has_password: boolean;
  avatar_color?: string;
  last_login?: string | null;
  date_joined?: string | null;
  /** Nur im Betrieb hinter einem Anmelde-Proxy: Kennung aus der Proxy-Anmeldung, leer = nicht verknüpft. */
  proxy_subject?: string;
  email?: string;
}

export interface DeliveryStep {
  /** CONFIRMED = belegt, PENDING = läuft/offen, UNVERIFIED = ohne Nachweis, STALE = nach letztem Deploy gemergt, NONE = noch nicht. */
  state: 'CONFIRMED' | 'PENDING' | 'UNVERIFIED' | 'STALE' | 'NONE';
  label: string;
  detail: string;
  at?: string | null;
  stage?: string;
}

/** Auslieferung eines Tasks in drei getrennten Zuständen (6.4). Ein geschlossener Task ist kein Nachweis für Prod. */
export interface TaskDelivery {
  task_id: string;
  release_version: string;
  merged: DeliveryStep;
  test: DeliveryStep;
  prod: DeliveryStep;
  note: string;
}

/** Whiteboard (TW-108): die Zeichnung selbst wird getrennt geladen */
export interface Whiteboard {
  id: string;
  project_id: string;
  release_id?: string | null;
  release_version?: string | null;
  thread_id?: string | null;
  thread_title?: string | null;
  title: string;
  version: number;
  size_bytes: number;
  element_count: number;
  created_by: string;
  updated_by: string;
  created_at: string;
  updated_at: string;
}

/** Vorschlag der KI für das Prozessdiagramm eines Releases */
export type ReleaseArtifactsGenerationStatus = 'NONE' | 'RUNNING' | 'DONE' | 'FAILED';

/** TW-418: Stand der KI-Erzeugung von Bericht und Diagramm samt aktuellem Release */
export interface ReleaseHistoryArtifacts {
  state: {
    status: ReleaseArtifactsGenerationStatus;
    error: string;
    run_id?: string | null;
    model?: string;
    phase?: string;
    actor?: string;
    started_at?: string | null;
    overwrite?: boolean;
    /** Was nicht ersetzt wurde, weil es schon da war oder inzwischen geändert wurde */
    kept?: string[];
  };
  release: ProjectRelease;
}

export interface DiagramSuggestion {
  status: 'NONE' | 'RUNNING' | 'DONE' | 'FAILED';
  code: string;
  error: string;
  explanation: string;
  run_id?: string | null;
  model?: string;
  phase?: string;
  actor?: string;
  started_at?: string | null;
  task_count?: number;
}

/** TW-176: Vorprüfung für den Rücksprung auf ein früheres Release */
export interface RollbackMigration {
  path: string;
  ops: string[];
  level: 'ADDITIVE' | 'WARN';
  notes: string[];
}

export interface RollbackPreview {
  possible: boolean;
  reason: string;
  target_version: string;
  target_commit: string;
  running_commit: string;
  tag: string;
  image_exists: boolean | null;
  migrations: RollbackMigration[];
  level: '' | 'NONE' | 'ADDITIVE' | 'WARN';
  level_note: string;
  needs_ack: boolean;
}

export type DesignMockupTargetKind = 'epaper' | 'display' | 'native_app' | 'pdf' | 'email';
export type DesignMockupRenderStatus = 'draft' | 'generating' | 'ready' | 'failed';
export type DesignMockupPinKind = 'note' | 'approval';
export type DesignMockupPinStatus = 'open' | 'resolved';

export interface DesignMockupPin {
  id: string;
  pin_number: number;
  x_pct: number;
  y_pct: number;
  message: string;
  kind: DesignMockupPinKind;
  status: DesignMockupPinStatus;
  author_name: string;
  comment_id?: string | null;
  resolved_by: string;
  resolved_at?: string | null;
  created_at: string;
}

export interface DesignMockup {
  id: string;
  task_id?: string | null;
  task_key: string;
  task_title: string;
  application_id?: string | null;
  application_name: string;
  design_guide_id?: string | null;
  design_guide_name: string;
  tokens_version: string;
  title: string;
  target_kind: DesignMockupTargetKind;
  width: number;
  height: number;
  grayscale: boolean;
  html_source: string;
  render_status: DesignMockupRenderStatus;
  render_error: string;
  ai_run_id?: string | null;
  round: number;
  created_by: string;
  has_image: boolean;
  image_url?: string | null;
  open_pins_count: number;
  pins: DesignMockupPin[];
  tokens_css: string;
  rendered_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface DesignMockupIn {
  task_id?: string | null;
  application_id?: string | null;
  design_guide_id?: string | null;
  title: string;
  target_kind: DesignMockupTargetKind;
  width: number;
  height: number;
  grayscale?: boolean;
  html_source?: string;
  render_now?: boolean;
}

export interface DesignMockupGenerateIn {
  mockup_id?: string | null;
  task_id?: string | null;
  application_id?: string | null;
  design_guide_id?: string | null;
  title?: string;
  target_kind: DesignMockupTargetKind;
  width: number;
  height: number;
  grayscale?: boolean;
  instructions?: string;
}

/** TW-479: Filter-Treffer im öffentlichen Text (Zeile/Spalte ab 1). */
export interface RoadmapFinding {
  line: number;
  column: number;
  match: string;
  reason: string;
  source: string;
  text: string;
}

export interface PublicTextSuggestion {
  status: 'NONE' | 'RUNNING' | 'DONE' | 'FAILED';
  title: string;
  summary: string;
  error: string;
  findings: RoadmapFinding[];
  run_id?: string | null;
  model?: string;
  phase?: string;
  actor?: string;
  started_at?: string | null;
}

export interface PublicFieldsState {
  enabled: boolean;
  application_name: string;
  is_public: boolean;
  public_title: string;
  public_summary: string;
  suggestion: PublicTextSuggestion;
}

export interface RoadmapPreview {
  markdown: string;
  ok: boolean;
  findings: RoadmapFinding[];
  release_count: number;
  task_count: number;
}

export type PublicItemKind = 'task' | 'release';

/** TW-510: Entwurf für docs/roadmap.md und docs/roadmap.de.md */
export interface RoadmapDraft {
  files: Record<string, string>;
  ok: boolean;
  findings: RoadmapFinding[];
  counts: Record<'now' | 'next' | 'later' | 'ideas', number>;
}

export interface RoadmapDraftPullRequest {
  branch: string;
  number: number | null;
  url: string;
}

/** TW-470: SBOM-Komponentenliste (CycloneDX) eines Projekts oder einer Anwendung */
export type SbomOwnerKind = 'project' | 'application';
export type SbomSeverity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW' | 'UNKNOWN';

export interface SbomVulnerability {
  id: string;
  severity: SbomSeverity;
}

export interface SbomComponent {
  name: string;
  version: string;
  type: string;
  license: string;
  purl: string;
  license_issue?: boolean | null;
  vulnerabilities: SbomVulnerability[];
}

export interface SbomComponentList {
  owner_kind: SbomOwnerKind;
  owner_id: string;
  owner_name: string;
  commit_sha: string;
  scanner: string;
  sbom_format: string;
  updated_at: string | null;
  has_document: boolean;
  components: SbomComponent[];
}

/** TW-416: Benachrichtigungskanäle (Einstellungen > Benachrichtigungen) */
export type NotificationGroup = 'entscheidung' | 'fehler' | 'kontingent' | 'info';
export type NotificationQuietMode = 'verwerfen' | 'morgens_sammeln';

export interface NotificationChannelType {
  typ: string;
  label: string;
  felder: string[];
  geheimnis_label: string;
}

export interface NotificationChannel {
  id: string;
  typ: string;
  name: string;
  aktiv: boolean;
  einstellungen: Record<string, unknown>;
  /** Das Geheimnis selbst liefert das Backend nie aus. */
  has_geheimnis: boolean;
  gruppen: NotificationGroup[];
  ruhezeit_von: string | null;
  ruhezeit_bis: string | null;
  ruhezeit_modus: NotificationQuietMode;
  verfuegbar: boolean;
  created_at: string;
  updated_at: string;
}

export interface NotificationChannelInput {
  typ?: string;
  name?: string;
  aktiv?: boolean;
  einstellungen?: Record<string, unknown>;
  /** Leer = unverändert */
  geheimnis?: string;
  geheimnis_loeschen?: boolean;
  gruppen?: NotificationGroup[];
  ruhezeit_von?: string | null;
  ruhezeit_bis?: string | null;
  ruhezeit_modus?: NotificationQuietMode;
}

export interface NotificationTestState {
  status: '' | 'RUNNING' | 'SENT' | 'FAILED';
  fehler: string;
  gestartet_at: string | null;
  beendet_at: string | null;
}

export interface NotificationDeliveryRow {
  id: number;
  status: 'PENDING' | 'SENT' | 'FAILED' | 'SKIPPED';
  versuche: number;
  letzter_fehler: string;
  created_at: string;
  sent_at: string | null;
  next_try_at: string | null;
  art: string;
  gruppe: string;
  code: string;
  titel: string;
}

export interface GitServerStatus {
  server: '' | 'forgejo' | 'github';
  error: string;
  values: { name: string; is_set: boolean }[];
}

/** TW-417: Web-Push – Anmeldung dieses Geräts (Einstellungen > Meine Einstellungen > Meine Geräte) */
export interface WebPushConfig {
  verfuegbar: boolean;
  public_key: string;
  hinweis: string;
}

export interface WebPushDevice {
  id: string;
  endpoint: string;
  geraetename: string;
  gruppen: NotificationGroup[];
  ruhezeit_von: string | null;
  ruhezeit_bis: string | null;
  angelegt: string;
  zuletzt: string | null;
  letzter_fehler: string;
  test_status: '' | 'RUNNING' | 'SENT' | 'FAILED';
}

export interface WebPushDeviceInput {
  geraetename?: string;
  gruppen?: NotificationGroup[];
  ruhezeit_von?: string | null;
  ruhezeit_bis?: string | null;
}

export interface WebPushSubscribeInput extends WebPushDeviceInput {
  endpoint: string;
  keys: { p256dh: string; auth: string };
}

/** TW-496: Zentrale Übersicht der Automatikläufe (Task, Konzept, Release) und der Warteschlange. */
export type AutomationOverviewKind = 'TASK' | 'CONCEPT' | 'RELEASE';
export type AutomationOverviewState = 'RUNNING' | 'WAITING' | 'HALTED' | 'PAUSED' | 'DONE' | 'CANCELLED';

export interface AutomationOverviewItem {
  worker_name?: string;
  kind: AutomationOverviewKind;
  kind_label: string;
  id: string;
  project_id: string | null;
  project_name: string;
  target_id: string | null;
  target_label: string;
  current_task_id: string | null;
  current_task_label: string;
  route: string;
  state: string;
  display_state: AutomationOverviewState;
  display_label: string;
  step_label: string;
  halt_code: string;
  halt_reason: string;
  /** Kennung des angezeigten Halts; geht mit jeder Aktion zurück. */
  halt_ref?: string;
  pause_requested: boolean;
  triggered_by: string;
  created_at: string;
  heartbeat_at: string | null;
  finished_at: string | null;
  stale: boolean;
  profile_id: string;
  profile_name: string;
  execution_run_id: string | null;
  execution_run_phase: string;
  parent_kind: string;
  parent_id: string;
  parent_label: string;
  actions: { id: 'pause' | 'resume' | 'cancel'; label: string }[];
}

export interface AutomationLoadGroup {
  key: string;
  label: string;
  total: number;
  RUNNING: number;
  WAITING: number;
  HALTED: number;
  PAUSED: number;
}

export interface AutomationQueueEntry {
  worker_name?: string;
  wait_reason?: string;
  runtime_seconds?: number | null;
  summary?: string;
  can_restart?: boolean;
  id: string;
  title: string;
  model_name: string;
  phase: string;
  task_id: string | null;
  task_label: string;
  project_id: string | null;
  project_name: string;
  triggered_by: string;
  created_at: string;
  started_at: string | null;
  automation_run_id: string | null;
  profile_name: string;
  position: number | null;
  wait_minutes: number | null;
  near_limit: boolean;
}

/** Von der CLI gemeldetes Kontingentfenster (TW-745); null = nicht gemeldet. */
export interface QuotaWindow {
  cli: string;
  label: string;
  window_minutes: number | null;
  status: 'ok' | 'exhausted';
  used_percent: number | null;
  resets_at: string;
  reported_at: string;
}

export interface WorkerQuota extends QuotaWindow {
  worker_name: string;
}

export interface AutomationWorkerCard {
  name: string;
  operating_state?: WorkerOperatingState;
  reachable: boolean | null;
  token_rejected?: boolean;
  status_checked_at: string | null;
  occupied: number;
  max_parallel: number;
  running: AutomationQueueEntry[];
  waiting: AutomationQueueEntry[];
  hidden: number;
  events: { title: string; timestamp: string }[];
  messages: string[];
  quota?: QuotaWindow[];
}

export interface AutomationOverview {
  workers?: AutomationWorkerCard[];
  hidden?: number;
  total: number;
  limit: number;
  offset: number;
  counts: Record<'RUNNING' | 'WAITING' | 'HALTED' | 'PAUSED', number>;
  items: AutomationOverviewItem[];
  load: { by_profile: AutomationLoadGroup[]; by_user: AutomationLoadGroup[] };
  stale_after_seconds: number;
  queue: {
    hidden?: number;
    holder: AutomationQueueEntry | null;
    waiting: AutomationQueueEntry[];
    retired?: { id: number; task_label: string; worker_name: string }[];
    max_wait_minutes: number;
    warn_after_minutes: number;
    can_reorder: boolean;
  };
  can_act: boolean;
  can_repair?: boolean;
}

/** TW-411: Statuskarten des Dashboards (eine Antwort für alle vier Karten). */
export interface DashboardCard<T> {
  items: T[];
  total: number;
  /** Leer, wenn die Karte geladen wurde; sonst Hinweis, warum sie ausgefallen ist. */
  error: string;
}

export interface DashboardAutomationItem {
  worker_name?: string;
  id: string;
  kind: 'TASK' | 'CONCEPT' | 'RELEASE';
  kind_label: string;
  target_label: string;
  route: string;
  step_label: string;
  state: string;
  display_state: string;
  display_label: string;
  halted: boolean;
  halt_reason: string;
  project_name: string;
  created_at: string;
}

export interface DashboardAiRunItem {
  worker_name?: string;
  id: string;
  title: string;
  model_name: string;
  status: 'PENDING' | 'SUCCESS' | 'WARNING' | 'FAILED';
  phase: string;
  running: boolean;
  task_id: string | null;
  task_label: string;
  route: string;
  duration_ms: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface DashboardQueueItem {
  position?: number;
  worker_name?: string;
  wait_reason?: string;
  id: string;
  source: 'AI_RUN' | 'CONCEPT' | 'RELEASE';
  source_label: string;
  queue_state: string;
  task_id: string | null;
  task_label: string;
  route: string;
  queued_at: string;
  wait_minutes: number;
}

export interface DashboardReleaseItem {
  id: string;
  version: string;
  title: string;
  status: string;
  status_label: string;
  target_date: string | null;
  target_date_kind: 'FIXED' | 'SOFT';
  done_tasks: number;
  total_tasks: number;
  /** null = keine Tasks zugeordnet */
  progress_percent: number | null;
  route: string;
}

export interface DashboardOverview {
  automation: DashboardCard<DashboardAutomationItem>;
  ai_runs: DashboardCard<DashboardAiRunItem>;
  queue: DashboardCard<DashboardQueueItem>;
  releases: DashboardCard<DashboardReleaseItem>;
  card_limit: number;
  generated_at: string;
}

/** Wartung für ganz KIKokon (TW-826) */
export interface MaintenanceStatus {
  active: boolean;
  reason: string;
  actor: string;
  source: string;
  started_at: string | null;
  /** Nichts läuft mehr, und jeder Worker hat das danach bestätigt */
  ready: boolean;
  running: { label: string; worker: string }[];
  workers: { name: string; state: 'READY' | 'BUSY' | 'WAITING' | 'UNREACHABLE'; text: string }[];
  waiting: number;
  suggest_end: boolean;
  promote_state: string;
  overdue: boolean;
}
