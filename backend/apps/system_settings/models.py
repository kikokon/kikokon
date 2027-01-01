import os
import uuid
from datetime import timedelta
from django.conf import settings as django_settings
from django.db import models


def _setting_or_env(name: str, default: str = "") -> str:
    """Liest zuerst Umgebungsvariable, dann Django-Setting (inkl. YAML-Datei), sonst neutralen Standard."""
    from config.legacy_names import LEGACY_WORKER_ENV_ALIASES, worker_env

    # TW-493-Übergang: Worker-Variablen auch unter dem alten Namen IMAC_WORKER_* lesen.
    env_val = worker_env(name) if name in LEGACY_WORKER_ENV_ALIASES else os.getenv(name, "").strip()
    if env_val:
        return env_val
    val = getattr(django_settings, name, None)
    if val is not None:
        text = str(val).strip()
        if text:
            return text
    return default


DEFAULT_SITUATION_ACTION_ROLES = ['PRODUCT_OWNER', 'ARCHITECT', 'LEAD_ARCHITECT', 'ADMIN']


def default_ai_worker_profiles() -> list:
    return [
        {"id": "worker-agy", "name": "Google Antigravity CLI", "kind": "CLI", "target": "Worker", "adapter": "agy", "enabled": True, "purposes": ["IMPLEMENTATION", "CODE_REVIEW", "TROUBLESHOOT", "YAML_GEN", "ANALYSIS", "CUSTOM"], "auth_mode": "Google-Konto"},
        {"id": "worker-claude", "name": "Claude Code CLI", "kind": "CLI", "target": "Worker", "adapter": "claude", "enabled": True, "purposes": ["IMPLEMENTATION", "CODE_REVIEW", "TROUBLESHOOT", "YAML_GEN", "ANALYSIS", "CUSTOM"], "auth_mode": "Claude-Konto"},
        {"id": "worker-gemini", "name": "Gemini CLI", "kind": "CLI", "target": "Worker", "adapter": "gemini", "enabled": True, "purposes": ["IMPLEMENTATION", "CODE_REVIEW", "TROUBLESHOOT", "YAML_GEN", "ANALYSIS", "CUSTOM"], "auth_mode": "Google-Konto"},
        {"id": "worker-codex", "name": "Codex CLI", "kind": "CLI", "target": "Worker", "adapter": "codex", "enabled": True, "purposes": ["IMPLEMENTATION", "CODE_REVIEW", "TROUBLESHOOT", "ANALYSIS", "CUSTOM"], "auth_mode": "ChatGPT-Subscription"},
    ]


def default_ai_worker_routes() -> dict:
    return {"IMPLEMENTATION": "worker-agy", "CODE_REVIEW": "worker-claude", "TROUBLESHOOT": "worker-gemini", "YAML_GEN": "worker-agy", "ANALYSIS": "worker-claude", "CUSTOM": "worker-agy"}


def default_situation_action_roles() -> list:
    return list(DEFAULT_SITUATION_ACTION_ROLES)


# TW-417: Push-Dienste der gängigen Browser (Chrome/Edge/Android, Safari/iOS, Firefox, Windows/WNS)
DEFAULT_WEBPUSH_ALLOWED_HOSTS = (
    "fcm.googleapis.com",
    "web.push.apple.com",
    "updates.push.services.mozilla.com",
    "push.services.mozilla.com",
    "*.notify.windows.com",
)


def default_webpush_allowed_hosts() -> str:
    return "\n".join(DEFAULT_WEBPUSH_ALLOWED_HOSTS)


class SystemSettings(models.Model):
    """Zentrale Admin-Konfiguration (Singleton mit pk=1) für KIKokon."""

    # KI & Token-Budget
    max_context_tokens = models.PositiveIntegerField(default=60000)
    cost_per_1k_tokens_eur = models.FloatField(default=0.012)
    litellm_default_model = models.CharField(
        max_length=160,
        default='bedrock/anthropic.claude-3-5-sonnet',
    )
    litellm_audit_model = models.CharField(
        max_length=160,
        default='bedrock/anthropic.claude-3-5-sonnet',
    )
    prompt_retention_days = models.PositiveIntegerField(default=90)
    # Konzept-Threads: ab dieser Länge (Zeichen) werden ältere Runden zusammengefasst
    concept_summary_trigger_chars = models.PositiveIntegerField(default=30000)
    # So viele letzte Nachrichten gehen immer wörtlich an die KI
    concept_recent_messages = models.PositiveIntegerField(default=8)
    # So viele Zeichen des Konzeptdokuments gehen höchstens in den Prompt
    concept_doc_max_chars = models.PositiveIntegerField(default=120000)
    # Konzept-Threads: Inventar (KIKokon-Anwendungen + Inventar-Datei aus einem Forgejo-Repo) mitsenden
    concept_inventory_enabled = models.BooleanField(default=True)
    concept_inventory_git_url = models.CharField(max_length=300, blank=True, default="")
    concept_inventory_file = models.CharField(max_length=200, blank=True, default="INVENTAR.md")
    concept_inventory_max_chars = models.PositiveIntegerField(default=24000)
    # claude/agy-CLI bekommt den Prompt als ein Argument (Linux-Grenze 128 KiB): Budget in Bytes
    concept_cli_prompt_max_bytes = models.PositiveIntegerField(default=100000)
    # Konzept-Threads: So oft darf die KI je Nachricht fehlende Dateien nachfordern (0 = aus, höchstens 2)
    concept_file_requests_max = models.PositiveIntegerField(default=2)
    # Lage-Thread: so viele Zeichen Lagebild (Tasks, PRs, Worker, Stages) gehen höchstens in den Prompt
    situation_max_chars = models.PositiveIntegerField(default=12000)
    # Lage-Thread: welche Rollen Aktions-Knöpfe ausführen dürfen (ADMIN darf immer)
    situation_action_roles = models.JSONField(default=default_situation_action_roles)
    # KI-Umsetzung: höchstens so viele Folgetasks pro Lauf im Status „To Do“ anlegen (0 = aus)
    followup_tasks_max_per_run = models.PositiveIntegerField(default=3)
    # Seit TW-513 ohne Wirkung (Kommentare gehen nur per Checkbox beim Start mit, dann alle); bleibt für Abwärtskompatibilität
    ai_prompt_task_comments_max = models.PositiveIntegerField(default=10)
    # KI-Umsetzung: Ergebnisse erledigter Vorgänger-Tasks (Beziehung „blockiert“) im Prompt
    # (Anzahl Vorgänger, 0 = aus; Zeichen je Vorgänger für Kommentare und Lauf-Ergebnis)
    ai_prompt_blocker_results_max = models.PositiveIntegerField(default=3)
    ai_prompt_blocker_result_chars = models.PositiveIntegerField(default=2000)
    # Kommentar-Mentions (@antigravity / @claude): Timeout in Sekunden für Worker-CLI-Antworten
    comment_ai_timeout_seconds = models.PositiveIntegerField(default=240)
    # „PR mergen“: so lange wartet KIKokon, bis Forgejo die Mergebarkeit nach einem Push neu berechnet hat (0 = nicht warten)
    forgejo_mergeable_wait_seconds = models.PositiveIntegerField(default=20)
    # KI-Lauf: Die CLI wird beendet, wenn sie so lange nichts mehr tut – keine Ausgabe, keine Rechenzeit,
    # keine Dateiänderung (0 = aus). Fängt CLIs ab, die nach getaner Arbeit hängen bleiben.
    ai_cli_idle_exit_seconds = models.PositiveIntegerField(default=90)
    # Abstand, in dem ein Worker das Kontingent von Codex im Hintergrund abfragt, dazu nach jedem Codex-Lauf (0 = aus)
    codex_quota_interval_minutes = models.PositiveIntegerField(default=10, db_default=10)
    login_address_limit = models.PositiveIntegerField(default=30, db_default=30)
    login_pair_limit = models.PositiveIntegerField(default=5, db_default=5)
    login_window_seconds = models.PositiveIntegerField(default=15, db_default=15)
    # So viele Byte genannter Dateien gibt der Worker einem lesenden Lauf im Repo höchstens mit (TW-828)
    repo_context_max_bytes = models.PositiveIntegerField(default=60_000, db_default=60_000)
    # Abstand zwischen zwei automatischen Weckversuchen desselben Workers, gemeinsam für alle Läufe
    worker_wake_interval_seconds = models.PositiveIntegerField(default=60, db_default=60)
    # So viele Zeitüberschreitungen der Worktree-Vorbereitung in Folge beenden einen Lauf
    worktree_prepare_max_timeouts = models.PositiveIntegerField(default=3, db_default=3)
    # Überschneidungsprüfung: vor „In Arbeit“ prüfen, ob andere laufende Tasks denselben Code ändern
    overlap_check_enabled = models.BooleanField(default=True)
    # Darf der PO trotz Überschneidung „bewusst parallel“ (mit Begründung) starten?
    overlap_allow_parallel = models.BooleanField(default=True)
    # Dateimuster (durch Komma getrennt), die bei der Überschneidungsprüfung nur als Hinweis zählen
    overlap_doc_file_patterns = models.CharField(max_length=300, blank=True, default="*.md")
    # Ist das Kontingent des gewählten Modells erschöpft, die Analyse einmal mit dem nächsten aktivierten Profil wiederholen
    overlap_quota_fallback_enabled = models.BooleanField(default=True)
    # Wechsel nach „In Bearbeitung“ ohne Analyse: Analyse selbst starten und den Wechsel danach ausführen
    overlap_auto_start_enabled = models.BooleanField(default=True)
    # Nachbesserung (Review/Freigegeben → In Bearbeitung) ohne neue Prüfung; nachgeprüft wird, was der Lauf neu anfasst
    overlap_rework_skip_enabled = models.BooleanField(default=True)
    # Wird ein „bewusst parallel“-Partner nach main übernommen: beim anderen „Mit main abgleichen“ selbst starten (ohne Push)
    overlap_partner_sync_enabled = models.BooleanField(default=True)
    # Prüfaufgaben: so viele Zeichen der lesenden Pi-Diagnose gehen höchstens in den Prompt (0 = aus)
    pi_diagnose_max_chars = models.PositiveIntegerField(default=6000)
    # TW-470: Höchstgröße einer per CI gemeldeten SBOM (Komponentenliste oder Datei) in KB
    sbom_max_upload_kb = models.PositiveIntegerField(default=10240)
    # Automatiklauf: Zeitlimit eines Umsetzungslaufs in Minuten
    automation_run_timeout_minutes = models.PositiveIntegerField(default=20)
    automation_timeout_completion_enabled = models.BooleanField(default=True)
    # Automatiklauf: so lange auf das CI-Ergebnis des Pull-Requests warten, dann anhalten (Minuten)
    automation_ci_wait_minutes = models.PositiveIntegerField(default=30)
    # Wartet ein CI-Job länger auf einen Runner, zeigen Automatiklauf und Release das an (Minuten)
    ci_runner_wait_minutes = models.PositiveIntegerField(default=15, db_default=15)
    # Automatiklauf: ohne gemeldeten Testnachweis vor dem Freigeben anhalten
    automation_require_test_evidence = models.BooleanField(default=True)
    automation_halt_all_incidents = models.BooleanField(default=False)
    # Betriebszustand der Konsole, bleibt beim Zurücksetzen der Admin-Einstellungen erhalten.
    # Zugleich der Schalter der Wartung für ganz KIKokon (TW-826), siehe apps.ai_assistant.maintenance.
    automation_paused = models.BooleanField(default=False)
    # Erinnerung, wenn die Wartung so viele Stunden an ist (0 = keine). Sie endet trotzdem nur von Hand.
    maintenance_reminder_hours = models.PositiveSmallIntegerField(default=4, db_default=4)
    worker_disconnected = models.BooleanField(default=False)
    # TW-511: Skill für Automatikläufe, wenn am Task keiner gesetzt ist ("none" = ohne Skill)
    automation_default_skill = models.CharField(max_length=50, default='test-driven-development')
    # Release-Automatiklauf: automatischen Merge nach grüner CI (AUTO_AFTER_CI) erlauben
    release_auto_merge_enabled = models.BooleanField(default=True)
    # Merge ohne CI-Status: braucht einen bestandenen Prüflauf (Prüfbefehle des Projekts im Worktree)
    merge_require_verify_evidence = models.BooleanField(default=True)
    # Zeitlimit eines Prüflaufs in Minuten
    verify_run_timeout_minutes = models.PositiveIntegerField(default=20)
    # So lange darf ein Prüflauf auf seinen Worker warten, dann endet er als fehlgeschlagen
    verify_run_wait_minutes = models.PositiveIntegerField(default=180, db_default=180)
    # TW-177: Lebenszeichen an APEX-Stages (Always Free stoppt eine DB nach 7 Tagen Leerlauf). 0 = aus.
    apex_keepalive_days = models.PositiveSmallIntegerField(default=6)
    # Zeitlimit einer Brainstorming-Runde im AI Studio in Minuten
    brainstorm_timeout_minutes = models.PositiveIntegerField(default=10)
    # Mikrofon-Knopf an großen Textfeldern: Die Sprache erkennt der Browser (bei Chrome und Edge beim Hersteller),
    # deshalb standardmäßig aus
    speech_input_enabled = models.BooleanField(default=False)
    speech_input_language = models.CharField(max_length=10, default='de-DE')
    # Prozessdiagramm am Release: Zeitlimit für den Vorschlag der KI in Minuten
    diagram_suggestion_timeout_minutes = models.PositiveIntegerField(default=10)
    # TW-479: Öffentliche Roadmap – Sperrwörter (eines je Zeile), Einleitung und Zeitlimit des KI-Textvorschlags
    public_roadmap_blocklist = models.TextField(blank=True, default='')
    public_roadmap_intro = models.TextField(blank=True, default='')
    public_text_timeout_minutes = models.PositiveIntegerField(default=10)
    # TW-412: Benachrichtigungen bei Halts – Hauptschalter, Basis-URL für Links und Name der Installation
    notify_enabled = models.BooleanField(default=False)
    notify_base_url = models.CharField(max_length=300, blank=True, default='')
    notify_instance_name = models.CharField(max_length=80, blank=True, default='')
    # TW-415: Ziel-Hosts für Webhook-Kanäle (je Zeile ein Host, http://host erlaubt auch http); leer = kein Webhook
    notify_webhook_allowed_hosts = models.TextField(blank=True, default='')
    # TW-417: Web-Push – Kontakt für die Push-Dienste (mailto: oder https://), erlaubte Push-Dienst-Hosts
    # (je Zeile, *.domain = alle Unterdomains) und das selbst erzeugte VAPID-Schlüsselpaar
    # (privater Schlüssel nur verschlüsselt über apps.projects.secret_box, verlässt das Backend nie)
    notify_webpush_contact = models.CharField(max_length=200, blank=True, default='')
    notify_webpush_allowed_hosts = models.TextField(blank=True, default=default_webpush_allowed_hosts)
    notify_webpush_vapid_public = models.CharField(max_length=200, blank=True, default='')
    notify_webpush_vapid_private = models.TextField(blank=True, default='')
    # Whiteboard: so groß darf eine gespeicherte Zeichnung höchstens sein (eingefügte Bilder zählen mit)
    whiteboard_max_mb = models.PositiveIntegerField(default=8)
    # KI-Skills: so viele Zeichen darf die Anweisung eines Skills höchstens haben (geht in jeden Prompt)
    skill_instruction_max_chars = models.PositiveIntegerField(default=6000)
    # Backlog-Grooming: so viele offene Tasks gehen höchstens in eine Sitzung
    grooming_max_tasks = models.PositiveIntegerField(default=80)
    # Backlog-Grooming: so viele Zeichen der Beschreibung je Task sieht die KI
    grooming_description_chars = models.PositiveIntegerField(default=400)
    # Automatiklauf: liegt der Task-Zweig hinter dem Zielbranch, vor dem Freigeben selbst abgleichen (lokal, ohne Push)
    automation_auto_sync_enabled = models.BooleanField(default=True)
    # Überschneidungsprüfung Stufe 3: vor „PR mergen“ Release-Reihenfolge & inzwischen gemergte Tasks prüfen
    release_order_check_enabled = models.BooleanField(default=True)
    # Darf der PO trotz Warnung in Stufe 3 mit Pflichtbegründung bewusst vorziehen / freigeben?
    release_order_allow_override = models.BooleanField(default=True)
    # Floorplan-Code-Karte: maximal so viele getrackte Dateien pro Repo-Scan im Grundriss-Cache speichern
    code_map_max_files = models.PositiveIntegerField(default=5000)
    # KI-Läufe auf dem Worker: so viele Bildanhänge höchstens als Dateien mitschicken (0 = aus)
    ai_attachments_max_count = models.PositiveIntegerField(default=10)
    # ... und höchstens so viele MB Bilddaten insgesamt pro Lauf
    ai_attachments_max_mb = models.PositiveIntegerField(default=20)

    # Workflow & Timings
    default_budget_sp = models.PositiveIntegerField(default=25)
    # TW-493: Spaltenname bleibt dauerhaft (abwärtskompatibel, kein Schemaeingriff)
    worker_idle_threshold_minutes = models.PositiveIntegerField(default=15, db_column='imac_idle_threshold_minutes')
    ui_polling_seconds = models.PositiveIntegerField(default=30)
    # Klick-Dummy & Worktree-Vorschau-Plätze auf dem Worker (TW-303)
    preview_static_max_slots = models.PositiveIntegerField(default=6)
    preview_static_ttl_hours = models.PositiveIntegerField(default=48)
    preview_backend_max_slots = models.PositiveIntegerField(default=1)
    preview_backend_ttl_hours = models.PositiveIntegerField(default=4)
    # Einzelbetrieb (TW-796): Wer die Architektur freigegeben hat, darf auch die Peer-Review freigeben.
    solo_mode_enabled = models.BooleanField(default=False, db_default=False)
    # TW-831: Name der eigenen Organisation und weitere Installationen [{organisations, name, url}], nur bei Proxy-Anmeldung.
    organisation_name = models.CharField(max_length=80, blank=True, default='', db_default='')
    other_installations = models.JSONField(default=list, db_default=[], blank=True)
    # So lange gilt ein geprüfter Worktree-Stand (TW-767). Danach zählt er als unbekannt.
    worker_change_check_hours = models.PositiveIntegerField(default=24, db_default=24)
    # Automatisches Skalieren (TW-768): KIKokon leert überzählige Worker und meldet dem Cluster je Worker 0 oder 1.
    worker_scaling_enabled = models.BooleanField(default=False, db_default=False)
    worker_scaling_min = models.PositiveIntegerField(default=1, db_default=1)
    worker_scaling_max = models.PositiveIntegerField(default=1, db_default=1)
    # Letzter erfolgreicher Takt, keine Einstellung.
    worker_scaling_checked_at = models.DateTimeField(null=True, blank=True)
    # Schutzgeländer für KI-Läufe auf dem Worker (TW-506): sperrt Befehle außerhalb des eigenen Tasks.
    worker_command_guard_enabled = models.BooleanField(default=True)
    # Zusätzlich erlaubte Container-/Compose-Projektnamen (Glob je Zeile, {slug} = Worktree-Name)
    worker_command_guard_allowed_containers = models.TextField(blank=True, default='')
    # Zusätzlich beschreibbare Pfade außerhalb des Worktrees (z. B. Caches), ein Pfad je Zeile
    worker_command_guard_write_paths = models.TextField(blank=True, default='')
    # Freigegebene Prüfbefehle für Prüfaufgaben (Task-Art PRUEFUNG, TW-558), ein Befehlspräfix je Zeile.
    DEFAULT_CHECK_ALLOWED_COMMANDS = (
        'npm run audit:ui\n'
        'npm run verify\n'
        'manage.py check\n'
        'manage.py test'
    )
    worker_check_allowed_commands = models.TextField(blank=True, default=DEFAULT_CHECK_ALLOWED_COMMANDS)

    # Infrastruktur-URLs
    approved_credential_targets = models.JSONField(default=dict, blank=True, editable=False)
    # TW-493: Spaltenname bleibt dauerhaft (abwärtskompatibel, kein Schemaeingriff)
    worker_host = models.CharField(max_length=255, blank=True, default='', db_column='imac_worker_host')
    forgejo_base_url = models.CharField(max_length=255, blank=True, default='')
    litellm_base_url = models.CharField(max_length=255, blank=True, default='http://litellm:4000/v1')
    # Ausführungsprofile sind UI-Konfiguration; Credentials bleiben in CLI-Konten oder Secrets.
    ai_worker_profiles = models.JSONField(default=default_ai_worker_profiles)
    ai_worker_routes = models.JSONField(default=default_ai_worker_routes)

    # Schreibschutz der API (7.1 / TW-565 / TW-566): Standard ein nach Ersteinrichtung; Lesen bleibt im Heimnetz offen,
    # Schreiben braucht Anmeldung mit eigenem Benutzerkonto (Django User + UserProfile) oder API-Token.
    # Bewusst nicht in default_values(): „Auf Standard zurücksetzen“ schaltet den Schutz und das Admin-Konto nicht ab.
    write_protection_enabled = models.BooleanField(default=True)
    # Veraltet seit TW-566 (Migration 0060 überführt Alt-Passwörter in das Admin-Konto und leert dieses Feld).
    write_password_hash = models.CharField(max_length=256, blank=True, default='')
    admin_username = models.CharField(max_length=150, blank=True, default='')
    setup_code_hash = models.CharField(max_length=128, blank=True, default='')
    # [{id, name, role, hash (SHA-256), created_at, created_by}] – der Token selbst wird nie gespeichert
    api_tokens = models.JSONField(default=list, blank=True)

    # Fachliche Defaults
    default_task_category = models.CharField(max_length=64, default='HOME_ASSISTANT')
    default_username = models.CharField(max_length=100, default='admin')
    default_training_audience = models.CharField(max_length=120, default='Endanwender & Support')
    log_level = models.CharField(max_length=16, default='WARNING')

    # Erscheinungsbild (Branding); leere Logos = mitgelieferte Standard-Logos
    brand_product_name = models.CharField(max_length=80, default='KIKokon')
    brand_primary_color = models.CharField(max_length=7, default='#603FC2')
    brand_accent_color = models.CharField(max_length=7, default='#E4A128')
    brand_logo_data_url = models.TextField(blank=True, default='')
    brand_mark_data_url = models.TextField(blank=True, default='')

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Systemeinstellung'
        verbose_name_plural = 'Systemeinstellungen'

    @classmethod
    def default_values(cls) -> dict:
        from config.profiles import has_capability

        return {
            'max_context_tokens': 60000,
            'cost_per_1k_tokens_eur': 0.012,
            'litellm_default_model': _setting_or_env('LITELLM_DEFAULT_MODEL', 'bedrock/anthropic.claude-3-5-sonnet'),
            'litellm_audit_model': _setting_or_env(
                'LITELLM_AUDIT_MODEL',
                _setting_or_env('LITELLM_DEFAULT_MODEL', 'bedrock/anthropic.claude-3-5-sonnet'),
            ),
            'prompt_retention_days': 90,
            'concept_summary_trigger_chars': 30000,
            'concept_recent_messages': 8,
            'concept_doc_max_chars': 120000,
            'concept_inventory_enabled': True,
            'concept_inventory_git_url': _setting_or_env('CONCEPT_INVENTORY_GIT_URL', ''),
            'concept_inventory_file': 'INVENTAR.md',
            'concept_inventory_max_chars': 24000,
            'concept_cli_prompt_max_bytes': 100000,
            'concept_file_requests_max': 2,
            'situation_max_chars': 12000,
            'situation_action_roles': default_situation_action_roles(),
            'followup_tasks_max_per_run': 3,
            'ai_prompt_task_comments_max': 10,
            'ai_prompt_blocker_results_max': 3,
            'ai_prompt_blocker_result_chars': 2000,
            'comment_ai_timeout_seconds': 240,
            'forgejo_mergeable_wait_seconds': 20,
            'ai_cli_idle_exit_seconds': 90,
            'codex_quota_interval_minutes': 10,
            'login_address_limit': 30,
            'login_pair_limit': 5,
            'login_window_seconds': 15,
            'repo_context_max_bytes': 60_000,
            'worker_wake_interval_seconds': 60,
            'worktree_prepare_max_timeouts': 3,
            'maintenance_reminder_hours': 4,
            'overlap_check_enabled': True,
            'overlap_allow_parallel': True,
            'overlap_doc_file_patterns': '*.md',
            'overlap_quota_fallback_enabled': True,
            'overlap_auto_start_enabled': True,
            'overlap_rework_skip_enabled': True,
            'overlap_partner_sync_enabled': True,
            'pi_diagnose_max_chars': 6000,
            'sbom_max_upload_kb': 10240,
            'automation_run_timeout_minutes': 20,
            'automation_timeout_completion_enabled': True,
            'automation_ci_wait_minutes': 30,
            'ci_runner_wait_minutes': 15,
            'automation_require_test_evidence': True,
            'automation_halt_all_incidents': False,
            'automation_default_skill': 'test-driven-development',
            'release_auto_merge_enabled': has_capability('auto_merge_enabled'),
            'merge_require_verify_evidence': True,
            'verify_run_timeout_minutes': 20,
            'verify_run_wait_minutes': 180,
            'apex_keepalive_days': 6,
            'brainstorm_timeout_minutes': 10,
            'speech_input_enabled': False,
            'speech_input_language': 'de-DE',
            'whiteboard_max_mb': 8,
            'diagram_suggestion_timeout_minutes': 10,
            'public_roadmap_blocklist': '',
            'public_roadmap_intro': '',
            'public_text_timeout_minutes': 10,
            'notify_enabled': False,
            'notify_base_url': '',
            'notify_instance_name': '',
            'notify_webhook_allowed_hosts': '',
            'notify_webpush_contact': '',
            'notify_webpush_allowed_hosts': default_webpush_allowed_hosts(),
            'skill_instruction_max_chars': 6000,
            'grooming_max_tasks': 80,
            'grooming_description_chars': 400,
            'automation_auto_sync_enabled': True,
            'release_order_check_enabled': True,
            'release_order_allow_override': True,
            'code_map_max_files': 5000,
            'ai_attachments_max_count': 10,
            'ai_attachments_max_mb': 20,
            'default_budget_sp': 25,
            'worker_idle_threshold_minutes': 15,
            'ui_polling_seconds': 30,
            'preview_static_max_slots': 6,
            'preview_static_ttl_hours': 48,
            'preview_backend_max_slots': 1,
            'preview_backend_ttl_hours': 4,
            'solo_mode_enabled': False,
            'organisation_name': '',
            'other_installations': [],
            'worker_change_check_hours': 24,
            'worker_scaling_enabled': False,
            'worker_scaling_min': 1,
            'worker_scaling_max': 1,
            'worker_command_guard_enabled': True,
            'worker_command_guard_allowed_containers': '',
            'worker_command_guard_write_paths': '',
            'worker_check_allowed_commands': cls.DEFAULT_CHECK_ALLOWED_COMMANDS,
            'worker_host': _setting_or_env('WORKER_HOST', ''),
            'forgejo_base_url': _setting_or_env('FORGEJO_BASE_URL', ''),
            'litellm_base_url': _setting_or_env('LITELLM_BASE_URL', 'http://litellm:4000/v1'),
            'ai_worker_profiles': default_ai_worker_profiles(),
            'ai_worker_routes': default_ai_worker_routes(),
            'default_task_category': 'HOME_ASSISTANT',
            'default_username': 'admin',
            'default_training_audience': 'Endanwender & Support',
            'log_level': 'WARNING',
            'brand_product_name': 'KIKokon',
            'brand_primary_color': '#603FC2',
            'brand_accent_color': '#E4A128',
            'brand_logo_data_url': '',
            'brand_mark_data_url': '',
        }

    @classmethod
    def get_solo(cls, *, for_update=False) -> 'SystemSettings':
        settings = cls.objects.select_for_update() if for_update else cls.objects
        obj, _ = settings.get_or_create(pk=1, defaults=cls.default_values())
        return obj

    @classmethod
    def automation_is_paused(cls) -> bool:
        return cls.objects.filter(pk=1, automation_paused=True).exists()

    @classmethod
    def worker_is_disconnected(cls) -> bool:
        return cls.objects.filter(pk=1, worker_disconnected=True).exists()

    @classmethod
    def worker_wake_interval(cls) -> timedelta:
        seconds = cls.objects.filter(pk=1).values_list("worker_wake_interval_seconds", flat=True).first()
        return timedelta(seconds=60 if seconds is None else seconds)

    @classmethod
    def codex_quota_interval(cls) -> int:
        minutes = cls.objects.filter(pk=1).values_list("codex_quota_interval_minutes", flat=True).first()
        return 10 if minutes is None else minutes


class LoginAttempt(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    expires = models.BigIntegerField(db_index=True)
    count = models.PositiveIntegerField(default=0)


class RoleProfile(models.Model):
    """Konfigurierbares Rollenprofil für Navigation, Startseite und Arbeitsbereich."""

    DEFAULT_PROFILES = (
        ('PRODUCT_OWNER', 'Product Owner'),
        ('DEVELOPER', 'Entwickler'),
        ('ARCHITECT', 'Architekt'),
        ('ADMIN', 'Administrator'),
        ('OPERATOR', 'Infrastruktur/Betrieb'),
        ('SECURITY', 'Security/Schwachstellen'),
    )

    key = models.CharField(max_length=32, unique=True)
    label = models.CharField(max_length=80)
    start_route = models.CharField(max_length=120, default='/')
    hidden_routes = models.JSONField(default=list, blank=True)
    extra_nav = models.JSONField(default=list, blank=True)
    dashboard_tiles = models.JSONField(default=list, blank=True)
    thread_templates = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['key']
        verbose_name = 'Rollenprofil'
        verbose_name_plural = 'Rollenprofile'

    def __str__(self) -> str:
        return f'{self.label} ({self.key})'

    @classmethod
    def for_role(cls, role: str | None) -> 'RoleProfile | None':
        if not role or not str(role).strip():
            return None
        return cls.objects.filter(key=str(role).strip().upper()).first()


class WorkerCommandAuditLog(models.Model):
    """Unveränderliches Audit-Protokoll für Änderungen an Feldern, aus denen der Worker Befehle bildet (TW-568 / S1)."""

    ACTION_CHOICES = [
        ("CREATE", "Angelegt"),
        ("UPDATE", "Geändert"),
        ("RESET", "Zurückgesetzt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.CharField(max_length=150, db_index=True)
    actor_role = models.CharField(max_length=32, blank=True, default="")
    auth_via = models.CharField(max_length=32, blank=True, default="")
    target_type = models.CharField(max_length=40, db_index=True)
    target_id = models.CharField(max_length=64, db_index=True)
    target_name = models.CharField(max_length=200, blank=True, default="")
    field_name = models.CharField(max_length=80, db_index=True)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES, default="UPDATE")
    old_value = models.TextField(blank=True, default="")
    new_value = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Worker-Befehls-Audit"
        verbose_name_plural = "Worker-Befehls-Audits"

    def __str__(self) -> str:
        return f"[{self.action}] {self.target_type}:{self.target_id}.{self.field_name} by {self.actor}"
