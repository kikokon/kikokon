from datetime import datetime
import re
from typing import Any, Optional
from uuid import UUID
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from ninja import Schema
from pydantic import AliasChoices, Field, field_validator, model_validator

from config.cli_adapters import WORKER_PROFILE_ADAPTERS
from config.legacy_names import LEGACY_PROFILE_IDS

HEX_COLOR_PATTERN = r"^#[0-9A-Fa-f]{6}$"
ROLE_KEY_RE = re.compile(r"^[A-Z][A-Z_]{0,39}$")
BRAND_IMAGE_PATTERN = r"^(|data:image/(png|jpeg|webp|svg\+xml);base64,[A-Za-z0-9+/=]+)$"
BRAND_IMAGE_MAX_CHARS = 700_000


# Modellname oder Alias in einem Worker-Profil; dieselbe Prüfung macht der Worker-Agent noch einmal.
WORKER_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}")
WORKER_REASONING_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")


class ProfileLockedSettingOut(Schema):
    key: str
    label: str
    value: str
    reason: str = "durch Profil festgelegt"
    setting_field: Optional[str] = None


class OperatingProfileOut(Schema):
    profile: str
    profile_label: str
    stage: str
    stage_label: str
    locked_settings: list[ProfileLockedSettingOut] = Field(default_factory=list)
    locked_fields: dict[str, str] = Field(default_factory=dict)


class SystemSettingsOut(Schema):
    max_context_tokens: int
    cost_per_1k_tokens_eur: float
    litellm_default_model: str
    litellm_audit_model: str
    prompt_retention_days: int
    concept_summary_trigger_chars: int = 30000
    concept_recent_messages: int = 8
    concept_doc_max_chars: int = 120000
    concept_inventory_enabled: bool = True
    concept_inventory_git_url: str = ""
    concept_inventory_file: str = "INVENTAR.md"
    concept_inventory_max_chars: int = 24000
    concept_cli_prompt_max_bytes: int = 100000
    concept_file_requests_max: int = 2
    situation_max_chars: int = 12000
    situation_action_roles: list[str] = []
    followup_tasks_max_per_run: int = 3
    ai_prompt_task_comments_max: int = 10
    ai_prompt_blocker_results_max: int = 3
    ai_prompt_blocker_result_chars: int = 2000
    comment_ai_timeout_seconds: int = 240
    forgejo_mergeable_wait_seconds: int = 20
    ai_cli_idle_exit_seconds: int = 90
    codex_quota_interval_minutes: int = 10
    login_address_limit: int = 30
    login_pair_limit: int = 5
    login_window_seconds: int = 15
    repo_context_max_bytes: int = 60_000
    worker_wake_interval_seconds: int = 60
    worktree_prepare_max_timeouts: int = 3
    maintenance_reminder_hours: int = 4
    overlap_check_enabled: bool = True
    overlap_allow_parallel: bool = True
    overlap_doc_file_patterns: str = "*.md"
    overlap_quota_fallback_enabled: bool = True
    overlap_auto_start_enabled: bool = True
    overlap_rework_skip_enabled: bool = True
    overlap_partner_sync_enabled: bool = True
    pi_diagnose_max_chars: int = 6000
    sbom_max_upload_kb: int = 10240
    automation_run_timeout_minutes: int = 20
    automation_timeout_completion_enabled: bool = True
    automation_ci_wait_minutes: int = 30
    ci_runner_wait_minutes: int = 15
    automation_require_test_evidence: bool = True
    automation_halt_all_incidents: bool = False
    automation_default_skill: str = "test-driven-development"
    release_auto_merge_enabled: bool = True
    merge_require_verify_evidence: bool = True
    verify_run_timeout_minutes: int = 20
    verify_run_wait_minutes: int = 180
    apex_keepalive_days: int = 6
    brainstorm_timeout_minutes: int = 10
    speech_input_enabled: bool = False
    speech_input_language: str = 'de-DE'
    whiteboard_max_mb: int = 8
    diagram_suggestion_timeout_minutes: int = 10
    public_roadmap_blocklist: str = ''
    public_roadmap_intro: str = ''
    public_text_timeout_minutes: int = 10
    notify_enabled: bool = False
    notify_base_url: str = ''
    notify_instance_name: str = ''
    notify_webhook_allowed_hosts: str = ''
    notify_webpush_contact: str = ''
    notify_webpush_allowed_hosts: str = ''
    skill_instruction_max_chars: int = 6000
    grooming_max_tasks: int = 80
    grooming_description_chars: int = 400
    automation_auto_sync_enabled: bool = True
    release_order_check_enabled: bool = True
    release_order_allow_override: bool = True
    code_map_max_files: int = 5000
    ai_attachments_max_count: int = 10
    ai_attachments_max_mb: int = 20
    default_budget_sp: int
    worker_idle_threshold_minutes: int
    ui_polling_seconds: int
    preview_static_max_slots: int = 6
    preview_static_ttl_hours: int = 48
    preview_backend_max_slots: int = 1
    preview_backend_ttl_hours: int = 4
    worker_change_check_hours: int = 24
    solo_mode_enabled: bool = False
    organisation_name: str = ''
    other_installations: list[dict[str, Any]] = []
    worker_scaling_enabled: bool = False
    worker_scaling_min: int = 1
    worker_scaling_max: int = 1
    worker_command_guard_enabled: bool = True
    worker_command_guard_allowed_containers: str = ""
    worker_command_guard_write_paths: str = ""
    worker_check_allowed_commands: str = ""
    worker_host: str
    forgejo_base_url: str
    litellm_base_url: str
    ai_worker_profiles: list[dict[str, Any]] = []
    ai_worker_routes: dict[str, str] = {}
    default_task_category: str
    default_username: str
    default_training_audience: str
    log_level: str
    brand_product_name: str
    brand_primary_color: str
    brand_accent_color: str
    brand_logo_data_url: str
    brand_mark_data_url: str
    updated_at: datetime
    operating_profile: OperatingProfileOut
    runbook_url: str

    @staticmethod
    def resolve_runbook_url(obj) -> str:
        url = settings.KIKOKON_RUNBOOK_URL
        try:
            URLValidator(schemes=["http", "https"])(url)
        except ValidationError:
            return ""
        return url

    @staticmethod
    def resolve_other_installations(obj) -> list[dict[str, str]]:
        """Auch eine beschädigte Liste muss sich in den Einstellungen anzeigen und richten lassen."""
        entries = getattr(obj, "other_installations", None)
        return [
            {key: entry[key] if isinstance(entry.get(key), str) else "" for key in ("organisations", "name", "url")}
            for entry in (entries if isinstance(entries, list) else []) if isinstance(entry, dict)
        ]

    @staticmethod
    def resolve_operating_profile(obj) -> dict[str, Any]:
        from config.profiles import profile_settings_info

        return profile_settings_info()


class InstallationIn(Schema):
    organisations: str = Field("", max_length=1000)
    name: str = Field("", max_length=80)
    url: str = Field("", max_length=300)


class SystemSettingsIn(Schema):
    confirm_credential_targets: bool = False
    max_context_tokens: Optional[int] = Field(None, ge=1000, le=2000000)
    cost_per_1k_tokens_eur: Optional[float] = Field(None, ge=0.0, le=10.0)
    litellm_default_model: Optional[str] = Field(None, min_length=1, max_length=160)
    litellm_audit_model: Optional[str] = Field(None, min_length=1, max_length=160)
    prompt_retention_days: Optional[int] = Field(None, ge=0, le=3650)
    concept_summary_trigger_chars: Optional[int] = Field(None, ge=2000, le=500000)
    concept_recent_messages: Optional[int] = Field(None, ge=2, le=50)
    concept_doc_max_chars: Optional[int] = Field(None, ge=5000, le=400000)
    concept_inventory_enabled: Optional[bool] = None
    concept_inventory_git_url: Optional[str] = Field(None, max_length=300)
    concept_inventory_file: Optional[str] = Field(None, max_length=200, pattern=r"^[A-Za-z0-9_./-]*$")
    concept_inventory_max_chars: Optional[int] = Field(None, ge=2000, le=120000)
    concept_cli_prompt_max_bytes: Optional[int] = Field(None, ge=20000, le=125000)
    concept_file_requests_max: Optional[int] = Field(None, ge=0, le=2)
    situation_max_chars: Optional[int] = Field(None, ge=2000, le=60000)
    situation_action_roles: Optional[list[str]] = Field(None, max_length=15)
    followup_tasks_max_per_run: Optional[int] = Field(None, ge=0, le=10)
    ai_prompt_task_comments_max: Optional[int] = Field(None, ge=0, le=30)
    ai_prompt_blocker_results_max: Optional[int] = Field(None, ge=0, le=10)
    ai_prompt_blocker_result_chars: Optional[int] = Field(None, ge=300, le=8000)
    comment_ai_timeout_seconds: Optional[int] = Field(None, ge=30, le=900)
    forgejo_mergeable_wait_seconds: Optional[int] = Field(None, ge=0, le=60)
    ai_cli_idle_exit_seconds: Optional[int] = Field(None, ge=0, le=3600)
    codex_quota_interval_minutes: Optional[int] = Field(None, ge=0, le=1440)
    login_address_limit: Optional[int] = Field(None, ge=1, le=300)
    login_pair_limit: Optional[int] = Field(None, ge=1, le=50)
    login_window_seconds: Optional[int] = Field(None, ge=5, le=60)
    repo_context_max_bytes: Optional[int] = Field(None, ge=6_000, le=100_000)
    worker_wake_interval_seconds: Optional[int] = Field(None, ge=30, le=900)
    worktree_prepare_max_timeouts: Optional[int] = Field(None, ge=1, le=20)
    maintenance_reminder_hours: Optional[int] = Field(None, ge=0, le=720)
    overlap_check_enabled: Optional[bool] = None
    overlap_allow_parallel: Optional[bool] = None
    overlap_doc_file_patterns: Optional[str] = Field(None, max_length=300)
    overlap_quota_fallback_enabled: Optional[bool] = None
    overlap_auto_start_enabled: Optional[bool] = None
    overlap_rework_skip_enabled: Optional[bool] = None
    overlap_partner_sync_enabled: Optional[bool] = None
    pi_diagnose_max_chars: Optional[int] = Field(None, ge=0, le=40000)
    sbom_max_upload_kb: Optional[int] = Field(None, ge=64, le=102400)
    automation_run_timeout_minutes: Optional[int] = Field(None, ge=5, le=120)
    automation_timeout_completion_enabled: Optional[bool] = None
    automation_ci_wait_minutes: Optional[int] = Field(None, ge=1, le=240)
    ci_runner_wait_minutes: Optional[int] = Field(None, ge=1, le=240)
    automation_require_test_evidence: Optional[bool] = None
    automation_halt_all_incidents: Optional[bool] = None
    automation_default_skill: Optional[str] = Field(None, max_length=50)
    release_auto_merge_enabled: Optional[bool] = None
    merge_require_verify_evidence: Optional[bool] = None
    verify_run_timeout_minutes: Optional[int] = Field(None, ge=2, le=120)
    verify_run_wait_minutes: Optional[int] = Field(None, ge=5, le=1440)
    apex_keepalive_days: Optional[int] = Field(None, ge=0, le=6)
    brainstorm_timeout_minutes: Optional[int] = Field(None, ge=2, le=60)
    speech_input_enabled: Optional[bool] = None
    speech_input_language: Optional[str] = Field(None, pattern=r'^[a-z]{2}-[A-Z]{2}$')
    whiteboard_max_mb: Optional[int] = Field(None, ge=1, le=10)
    diagram_suggestion_timeout_minutes: Optional[int] = Field(None, ge=2, le=60)
    public_roadmap_blocklist: Optional[str] = Field(None, max_length=20000)
    public_roadmap_intro: Optional[str] = Field(None, max_length=2000)
    public_text_timeout_minutes: Optional[int] = Field(None, ge=2, le=60)
    notify_enabled: Optional[bool] = None
    notify_base_url: Optional[str] = Field(None, max_length=300, pattern=r'^(https?://[^\s]+)?$')
    notify_instance_name: Optional[str] = Field(None, max_length=80)
    notify_webhook_allowed_hosts: Optional[str] = Field(None, max_length=4000)
    notify_webpush_contact: Optional[str] = Field(None, max_length=200, pattern=r'^(mailto:[^\s@]+@[^\s@]+\.[^\s@]+|https://[^\s/]+(/\S*)?)?$')
    notify_webpush_allowed_hosts: Optional[str] = Field(None, max_length=4000)
    skill_instruction_max_chars: Optional[int] = Field(None, ge=200, le=40000)
    grooming_max_tasks: Optional[int] = Field(None, ge=5, le=300)
    grooming_description_chars: Optional[int] = Field(None, ge=0, le=4000)
    automation_auto_sync_enabled: Optional[bool] = None
    release_order_check_enabled: Optional[bool] = None
    release_order_allow_override: Optional[bool] = None
    code_map_max_files: Optional[int] = Field(None, ge=100, le=50000)
    ai_attachments_max_count: Optional[int] = Field(None, ge=0, le=50)
    ai_attachments_max_mb: Optional[int] = Field(None, ge=1, le=100)
    default_budget_sp: Optional[int] = Field(None, ge=1, le=1000)
    # TW-493-Übergang (entfernen ab 2027-06-30): alter Feldname imac_idle_threshold_minutes wird angenommen.
    worker_idle_threshold_minutes: Optional[int] = Field(
        None, ge=1, le=1440,
        validation_alias=AliasChoices("worker_idle_threshold_minutes", "imac_idle_threshold_minutes"),
    )
    ui_polling_seconds: Optional[int] = Field(None, ge=5, le=3600)
    preview_static_max_slots: Optional[int] = Field(None, ge=1, le=20)
    preview_static_ttl_hours: Optional[int] = Field(None, ge=1, le=720)
    preview_backend_max_slots: Optional[int] = Field(None, ge=0, le=5)
    preview_backend_ttl_hours: Optional[int] = Field(None, ge=1, le=168)
    worker_change_check_hours: Optional[int] = Field(None, ge=1, le=168)
    solo_mode_enabled: Optional[bool] = None
    organisation_name: Optional[str] = Field(None, max_length=80)
    # Inhalt prüft installations.clean mit verständlichen Meldungen
    other_installations: Optional[list[InstallationIn]] = Field(None, max_length=100)
    worker_scaling_enabled: Optional[bool] = None
    # Die Obergrenze ist die Zahl der eingetragenen Worker, siehe _check_scaling_limits.
    worker_scaling_min: Optional[int] = Field(None, ge=1, le=1000)
    worker_scaling_max: Optional[int] = Field(None, ge=1, le=1000)
    worker_command_guard_enabled: Optional[bool] = None
    worker_command_guard_allowed_containers: Optional[str] = Field(None, max_length=4000)
    worker_command_guard_write_paths: Optional[str] = Field(None, max_length=4000)
    worker_check_allowed_commands: Optional[str] = Field(None, max_length=4000)
    # TW-493-Übergang (entfernen ab 2027-06-30): alter Feldname imac_worker_host wird angenommen.
    worker_host: Optional[str] = Field(
        None, max_length=255, validation_alias=AliasChoices("worker_host", "imac_worker_host"),
    )
    forgejo_base_url: Optional[str] = Field(None, max_length=255)
    litellm_base_url: Optional[str] = Field(None, max_length=255)
    ai_worker_profiles: Optional[list[dict[str, Any]]] = Field(None, max_length=24)
    ai_worker_routes: Optional[dict[str, str]] = None
    default_task_category: Optional[str] = Field(None, min_length=1, max_length=64)
    default_username: Optional[str] = Field(None, min_length=1, max_length=100)
    default_training_audience: Optional[str] = Field(None, min_length=1, max_length=120)
    log_level: Optional[str] = Field(None, pattern="^(INFO|WARNING|ERROR)$")
    brand_product_name: Optional[str] = Field(None, min_length=1, max_length=80)
    brand_primary_color: Optional[str] = Field(None, pattern=HEX_COLOR_PATTERN)
    brand_accent_color: Optional[str] = Field(None, pattern=HEX_COLOR_PATTERN)
    # Leerer String = Standard-Logo; sonst nur Bild-Data-URLs (max. ca. 500 KB)
    brand_logo_data_url: Optional[str] = Field(None, max_length=BRAND_IMAGE_MAX_CHARS, pattern=BRAND_IMAGE_PATTERN)
    brand_mark_data_url: Optional[str] = Field(None, max_length=BRAND_IMAGE_MAX_CHARS, pattern=BRAND_IMAGE_PATTERN)

    @field_validator("ai_worker_profiles")
    @classmethod
    def _validate_ai_worker_profiles(cls, value: Optional[list[dict[str, Any]]]) -> Optional[list[dict[str, Any]]]:
        if value is None:
            return value
        allowed_adapters = WORKER_PROFILE_ADAPTERS  # TW-571: zentrale Liste
        allowed_purposes = {"IMPLEMENTATION", "CODE_REVIEW", "TROUBLESHOOT", "YAML_GEN", "ANALYSIS", "CUSTOM"}
        seen_ids: set[str] = set()
        for profile in value:
            profile_id = str(profile.get("id") or "").strip()
            # TW-493-Übergang: alte Standard-IDs (imac-*) werden beim Speichern auf worker-* umgestellt.
            if profile_id in LEGACY_PROFILE_IDS:
                profile_id = LEGACY_PROFILE_IDS[profile_id]
                profile["id"] = profile_id
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", profile_id):
                raise ValueError("Worker-Profil-ID muss aus Kleinbuchstaben, Zahlen, _ oder - bestehen.")
            if profile_id in seen_ids:
                raise ValueError(f"Doppelte Worker-Profil-ID: {profile_id}")
            seen_ids.add(profile_id)
            if profile.get("kind") not in {"CLI", "LITELLM"}:
                raise ValueError("Worker-Profil kind muss CLI oder LITELLM sein.")
            if profile.get("adapter") not in allowed_adapters:
                raise ValueError("Unbekannter Worker-Adapter.")
            if not str(profile.get("name") or "").strip() or not str(profile.get("target") or "").strip():
                raise ValueError("Name und Ausführungsziel sind für jedes Worker-Profil erforderlich.")
            if any(purpose not in allowed_purposes for purpose in (profile.get("purposes") or [])):
                raise ValueError("Worker-Profil enthält einen unbekannten Einsatzzweck.")
            if any(key.lower() in {"api_key", "token", "password", "secret", "credential"} for key in profile):
                raise ValueError("Zugangsdaten gehören nicht in Worker-Profile, sondern in den Secret-Store.")
            label = str(profile.get("name") or profile_id)
            for key, title in (("model", "Modell"), ("fallback_model", "Ausweichmodell")):
                model = str(profile.get(key) or "").strip()
                if model and not WORKER_MODEL_RE.fullmatch(model):
                    raise ValueError(
                        f"{title} „{model[:80]}“ im Profil „{label}“ ist ungültig "
                        "(erlaubt: Buchstaben, Ziffern und . _ : / @ -, höchstens 80 Zeichen)."
                    )
                if key in profile:
                    profile[key] = model
            effort = str(profile.get("reasoning_effort") or "").strip().lower()
            if effort and effort not in WORKER_REASONING_EFFORTS:
                raise ValueError(
                    f"Denkaufwand „{effort[:20]}“ im Profil „{label}“ ist ungültig "
                    f"(erlaubt: {', '.join(WORKER_REASONING_EFFORTS)})."
                )
            if "reasoning_effort" in profile:
                profile["reasoning_effort"] = effort
        return value

    @field_validator("ai_worker_routes")
    @classmethod
    def _validate_ai_worker_routes(cls, value: Optional[dict[str, str]]) -> Optional[dict[str, str]]:
        if value is None:
            return value
        # SERVICEDESK: Modell für die KI-Aufbereitung neuer Service-Desk-Tickets (TW-75); ohne Eintrag gilt das alte Verhalten
        allowed = {"IMPLEMENTATION", "CODE_REVIEW", "TROUBLESHOOT", "YAML_GEN", "ANALYSIS", "CUSTOM", "SERVICEDESK"}
        if any(purpose not in allowed for purpose in value):
            raise ValueError("Unbekannter Einsatzzweck in Worker-Routen.")
        # TW-493-Übergang: Routen auf alte Standard-IDs (imac-*) zeigen auf worker-*.
        return {purpose: LEGACY_PROFILE_IDS.get(profile_id, profile_id) for purpose, profile_id in value.items()}

    @model_validator(mode="after")
    def _routes_reference_known_profiles(self):
        if self.ai_worker_profiles is not None and self.ai_worker_routes is not None:
            profile_ids = {str(profile.get("id")) for profile in self.ai_worker_profiles}
            if any(profile_id not in profile_ids for profile_id in self.ai_worker_routes.values()):
                raise ValueError("Jede Worker-Route muss auf ein vorhandenes Profil zeigen.")
        return self

    @field_validator("situation_action_roles")
    @classmethod
    def _validate_situation_action_roles(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        if value is None:
            return value
        cleaned: list[str] = []
        for role in value:
            key = str(role or "").strip().upper()
            if not ROLE_KEY_RE.fullmatch(key):
                raise ValueError(
                    f"Ungültige Rolle {role!r} (nur Großbuchstaben A-Z und Unterstrich erlaubt)."
                )
            if key not in cleaned:
                cleaned.append(key)
        return cleaned

    @field_validator("brand_primary_color", "brand_accent_color")
    @classmethod
    def _upper_hex(cls, value: Optional[str]) -> Optional[str]:
        return value.upper() if value else value


class GitServerValueOut(Schema):
    name: str
    is_set: bool


class GitServerStatusOut(Schema):
    server: str
    error: str
    values: list[GitServerValueOut]


class SystemLogsOut(Schema):
    file_path: str
    total_lines: int
    lines: list[str]


class RoleProfileNavItem(Schema):
    to: str = Field(..., min_length=1, max_length=120)
    label: str = Field(..., min_length=1, max_length=80)
    icon: str = Field(..., min_length=1, max_length=80)
    group: str = Field(..., min_length=1, max_length=80)
    badge: Optional[str] = Field(default=None, max_length=80)


class RoleProfileOut(Schema):
    key: str
    label: str
    start_route: str
    hidden_routes: list[str]
    extra_nav: list[dict[str, Any]]
    dashboard_tiles: list[Any]
    thread_templates: list[Any]
    updated_at: datetime


class RoleProfileIn(Schema):
    label: str = Field(..., min_length=1, max_length=80)
    start_route: str = Field(..., min_length=1, max_length=120)
    hidden_routes: list[str] = Field(default_factory=list)
    extra_nav: Optional[list[RoleProfileNavItem]] = None


class WorkerCommandAuditOut(Schema):
    id: UUID
    created_at: datetime
    actor: str
    actor_role: str
    auth_via: str
    target_type: str
    target_id: str
    target_name: str
    field_name: str
    action: str
    old_value: str
    new_value: str
