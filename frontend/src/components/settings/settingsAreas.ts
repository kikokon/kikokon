import type { ComponentType } from 'react';
import { AiModelSettings } from './AiModelSettings';
import { AutomationSettings } from './AutomationSettings';
import { ConnectionSettings } from './ConnectionSettings';
import { DeviceSettings } from './DeviceSettings';
import { GeneralSettings } from './GeneralSettings';
import { PlanningSettings } from './PlanningSettings';
import { PresentationSettings } from './PresentationSettings';
import { RoleProfileSettings } from './RoleProfileSettings';
import { SecuritySettings } from './SecuritySettings';
import { WorkerSettings } from './WorkerSettings';

export interface SettingsField {
  /** Name in den Systemeinstellungen */
  name: string;
  label: string;
  /** id des Eingabefelds, falls sie vom Namen abweicht */
  elementId?: string;
}

export interface SettingsArea {
  key: string;
  /** Adresse unter /settings/ */
  path: string;
  label: string;
  icon: string;
  Component: ComponentType;
  /** Felder, die über „Änderungen speichern“ laufen */
  fields: SettingsField[];
  /** Weitere Begriffe für die Suche ohne eigenes Formularfeld */
  topics?: string[];
}

export interface SettingsLevel {
  key: 'meine' | 'rollen' | 'anwendung';
  label: string;
  areas: SettingsArea[];
}

/**
 * Einzige Stelle für Ebenen und Bereiche der Einstellungen.
 * Neue Bereiche hier eintragen; eine Ebene ohne Bereiche erscheint nicht.
 */
export const SETTINGS_LEVELS: SettingsLevel[] = [
  {
    key: 'meine',
    label: 'Meine Einstellungen',
    areas: [
      {
        key: 'geraete',
        path: 'meine/geraete',
        label: 'Meine Geräte',
        icon: 'pi pi-mobile',
        Component: DeviceSettings,
        fields: [],
        topics: ['Push-Mitteilungen', 'Ruhezeit'],
      },
    ],
  },
  {
    key: 'rollen',
    label: 'Rollen',
    areas: [
      {
        key: 'profile',
        path: 'rollen/profile',
        label: 'Rollenprofile',
        icon: 'pi pi-users',
        Component: RoleProfileSettings,
        fields: [],
        topics: ['Startseite und Menüpunkte je Rolle'],
      },
    ],
  },
  {
    key: 'anwendung',
    label: 'Anwendung',
    areas: [
      {
        key: 'allgemein',
        path: 'anwendung/allgemein',
        label: 'Allgemein',
        icon: 'pi pi-sliders-h',
        Component: GeneralSettings,
        fields: [
          { name: 'default_task_category', label: 'Standard-Task-Kategorie' },
          { name: 'default_username', label: 'Standard-Benutzer / Freigeber' },
          { name: 'default_training_audience', label: 'Standard-Zielgruppe für Schulungsunterlagen' },
          { name: 'default_budget_sp', label: 'Standard-Budget für neue Projekte (Story Points)' },
          { name: 'solo_mode_enabled', label: 'Einzelbetrieb: eigene Threads in der Peer-Review freigeben' },
          { name: 'ui_polling_seconds', label: 'UI-Aktualisierungsintervall (Sekunden)' },
          { name: 'log_level', label: 'Backend Log-Level (kikokon.log)' },
          { name: 'speech_input_enabled', label: 'Mikrofoneingabe an großen Textfeldern' },
          { name: 'speech_input_language', label: 'Mikrofoneingabe: Sprache' },
        ],
        topics: ['Betriebsprofil und Stufe', 'Runbook'],
      },
      {
        key: 'ki',
        path: 'anwendung/ki',
        label: 'KI und Modelle',
        icon: 'pi pi-sparkles',
        Component: AiModelSettings,
        fields: [
          { name: 'max_context_tokens', label: 'Max. Kontext-Budget (Tokens)' },
          { name: 'cost_per_1k_tokens_eur', label: 'Geschätzte Kosten pro 1.000 Tokens (EUR)', elementId: 'cost_per_1k' },
          { name: 'litellm_default_model', label: 'Standard-Modell (LiteLLM)' },
          { name: 'litellm_audit_model', label: 'Vier-Augen-Audit-Modell (LiteLLM)' },
          { name: 'prompt_retention_days', label: 'Prompt-Historie Aufbewahrung (Tage, 0 = unbegrenzt)' },
          { name: 'ai_prompt_blocker_results_max', label: 'KI-Läufe: Ergebnisse erledigter Vorgänger-Tasks im Prompt (Anzahl, 0 = aus)' },
          { name: 'ai_prompt_blocker_result_chars', label: 'KI-Läufe: Zeichen je Vorgänger-Task im Prompt' },
          { name: 'skill_instruction_max_chars', label: 'KI-Skills: Länge einer Anweisung (Zeichen, höchstens)' },
          { name: 'code_map_max_files', label: 'Code-Karte: Maximal gecachte Dateien pro Projekt-Scan' },
          { name: 'ai_attachments_max_count', label: 'KI-Läufe: Maximale Bildanhänge pro Lauf (0 = keine)' },
          { name: 'ai_attachments_max_mb', label: 'KI-Läufe: Maximale Größe aller Bildanhänge (MB)' },
          { name: 'comment_ai_timeout_seconds', label: 'Kommentar-Mentions (@antigravity / @claude): Timeout (Sekunden)' },
        ],
      },
      {
        key: 'konzepte',
        path: 'anwendung/konzepte',
        label: 'Konzepte und Planung',
        icon: 'pi pi-lightbulb',
        Component: PlanningSettings,
        fields: [
          { name: 'concept_summary_trigger_chars', label: 'Konzept-Threads: Zusammenfassen ab (Zeichen im Verlauf)' },
          { name: 'concept_recent_messages', label: 'Konzept-Threads: letzte Nachrichten immer wörtlich' },
          { name: 'concept_doc_max_chars', label: 'Konzept-Threads: Konzeptdokument höchstens (Zeichen im Prompt)' },
          { name: 'concept_cli_prompt_max_bytes', label: 'Konzept-Threads: Prompt für claude/agy-CLI höchstens (Bytes; Linux erlaubt max. 128 KiB, Repo-Kontext und Inventar werden sonst gekürzt)' },
          { name: 'concept_file_requests_max', label: 'Konzept-Threads: So oft darf die KI je Nachricht fehlende Dateien nachfordern (0 = aus; jede Wiederholung ist ein eigener KI-Lauf)' },
          { name: 'concept_inventory_enabled', label: 'Konzept-Threads: Inventar mitsenden' },
          { name: 'concept_inventory_git_url', label: 'Konzept-Threads: Inventar-Repo (Git-URL auf Forgejo)' },
          { name: 'concept_inventory_file', label: 'Konzept-Threads: Inventar-Datei im Repo' },
          { name: 'concept_inventory_max_chars', label: 'Konzept-Threads: Inventar höchstens (Zeichen im Prompt, sonst passende Abschnitte)' },
          { name: 'situation_max_chars', label: 'Lage-Thread: Lagebild höchstens (Zeichen im Prompt)' },
          { name: 'situation_action_roles', label: 'Lage-Thread: Aktions-Knöpfe ausführen dürfen' },
          { name: 'brainstorm_timeout_minutes', label: 'Brainstorming: Zeitlimit einer KI-Runde (Minuten)' },
          { name: 'diagram_suggestion_timeout_minutes', label: 'Prozessdiagramm: Zeitlimit für den Vorschlag der KI (Minuten)' },
          { name: 'whiteboard_max_mb', label: 'Whiteboard: Größe einer Zeichnung (MB, höchstens)' },
          { name: 'grooming_max_tasks', label: 'Backlog-Grooming: Tasks je Sitzung (höchstens)' },
          { name: 'grooming_description_chars', label: 'Backlog-Grooming: Zeichen der Beschreibung je Task' },
          { name: 'followup_tasks_max_per_run', label: 'KI-Umsetzung: Folgetasks höchstens pro Lauf (0 = aus)' },
        ],
      },
      {
        key: 'automatik',
        path: 'anwendung/automatik',
        label: 'Automatik und Merge',
        icon: 'pi pi-forward',
        Component: AutomationSettings,
        fields: [
          { name: 'automation_run_timeout_minutes', label: 'KI-Umsetzung: Zeitlimit pro Lauf (Minuten)' },
          { name: 'automation_timeout_completion_enabled', label: 'Automatiklauf: Abschlusslauf nach Zeitüberschreitung' },
          { name: 'ai_cli_idle_exit_seconds', label: 'KI-Lauf: Abbruch bei Leerlauf (Sekunden, 0 = aus)' },
          { name: 'maintenance_reminder_hours', label: 'Wartung: Erinnerung nach (Stunden, 0 = aus)' },
          { name: 'automation_default_skill', label: 'Standard-Skill für Automatikläufe' },
          { name: 'automation_auto_sync_enabled', label: 'Automatiklauf: vor dem Freigeben mit dem Zielbranch abgleichen' },
          { name: 'automation_require_test_evidence', label: 'Automatiklauf: ohne Testnachweis vor dem Freigeben anhalten' },
          { name: 'automation_halt_all_incidents', label: 'Automatiklauf hält bei Zwischenfällen' },
          { name: 'merge_require_verify_evidence', label: 'Repos ohne CI: Merge nur mit bestandenem Prüflauf' },
          { name: 'verify_run_timeout_minutes', label: 'Prüflauf ohne CI: Zeitlimit (Minuten)' },
          { name: 'verify_run_wait_minutes', label: 'Prüflauf ohne CI: Höchste Wartezeit (Minuten)' },
          { name: 'release_auto_merge_enabled', label: 'Automatischen Merge im Release-Lauf erlauben' },
          { name: 'automation_ci_wait_minutes', label: 'Automatiklauf: Wartezeit auf die CI-Prüfung (Minuten)' },
          { name: 'ci_runner_wait_minutes', label: 'CI: Hinweis, wenn ein Job auf einen Runner wartet, nach (Minuten)' },
          { name: 'forgejo_mergeable_wait_seconds', label: '„PR mergen“: Wartezeit auf Forgejo-Merge-Prüfung (Sekunden, 0 = nicht warten)' },
          { name: 'release_order_check_enabled', label: 'Überschneidungsprüfung Stufe 3 vor „PR mergen“' },
          { name: 'release_order_allow_override', label: 'Bewusste PO-Freigabe bei Stufe-3-Warnung erlauben' },
          { name: 'overlap_check_enabled', label: 'Überschneidungsprüfung vor „In Arbeit“' },
          { name: 'overlap_allow_parallel', label: '„Bewusst parallel“ erlauben' },
          { name: 'overlap_doc_file_patterns', label: 'Überschneidung: Doku-Dateien nur als Hinweis (Dateimuster, durch Komma getrennt)' },
          { name: 'overlap_auto_start_enabled', label: 'Prüfen und danach selbst starten' },
          { name: 'overlap_rework_skip_enabled', label: 'Nachbesserung ohne neue Prüfung' },
          { name: 'overlap_partner_sync_enabled', label: 'Partner nach dem Merge abgleichen' },
          { name: 'overlap_quota_fallback_enabled', label: 'Bei erschöpftem Kontingent anderes Modell versuchen' },
        ],
      },
      {
        key: 'worker',
        path: 'anwendung/worker',
        label: 'Worker und Vorschauen',
        icon: 'pi pi-server',
        Component: WorkerSettings,
        fields: [
          { name: 'ai_worker_profiles', label: 'Worker-Profile (CLI-Adapter, Modell, Ausführungsziel)', elementId: 'worker-profile' },
          { name: 'ai_worker_routes', label: 'Standard-Worker je Einsatzzweck (Routing)', elementId: 'worker-route-IMPLEMENTATION' },
          { name: 'worker_command_guard_enabled', label: 'Schutzgeländer aktiv' },
          { name: 'worker_command_guard_allowed_containers', label: 'Zusätzlich erlaubte Container/Compose-Projekte (Muster je Zeile)' },
          { name: 'worker_command_guard_write_paths', label: 'Zusätzlich beschreibbare Pfade außerhalb des Worktrees (einer je Zeile)' },
          { name: 'worker_check_allowed_commands', label: 'Freigegebene Prüfbefehle für Prüfaufgaben (einer je Zeile)' },
          { name: 'worker_idle_threshold_minutes', label: 'Worker Auto-Sleep Idle-Schwelle (Minuten)', elementId: 'worker_idle_threshold' },
          { name: 'codex_quota_interval_minutes', label: 'Codex-Kontingent abfragen alle (Minuten, 0 = aus)' },
          { name: 'repo_context_max_bytes', label: 'Genannte Dateien je lesendem Lauf (Byte, max.)' },
          { name: 'worker_wake_interval_seconds', label: 'Weckabstand je Worker (Sekunden)' },
          { name: 'worktree_prepare_max_timeouts', label: 'Zeitüberschreitungen der Worktree-Vorbereitung bis zum Abbruch' },
          { name: 'preview_static_max_slots', label: 'Statische Vorschau-Plätze (max.)' },
          { name: 'preview_static_ttl_hours', label: 'Statische Vorschau Stopp ohne Aufruf (Stunden)' },
          { name: 'preview_backend_max_slots', label: 'Vorschau-Plätze mit Backend (max.)' },
          { name: 'preview_backend_ttl_hours', label: 'Vorschau mit Backend Stopp ohne Aufruf (Stunden)' },
          { name: 'worker_change_check_hours', label: 'Geprüfter Worktree-Stand gilt (Stunden)' },
          { name: 'worker_scaling_enabled', label: 'Worker automatisch skalieren' },
          { name: 'worker_scaling_min', label: 'Mindestzahl der Worker' },
          { name: 'worker_scaling_max', label: 'Höchstzahl der Worker' },
        ],
      },
      {
        key: 'verbindungen',
        path: 'anwendung/verbindungen',
        label: 'Verbindungen',
        icon: 'pi pi-link',
        Component: ConnectionSettings,
        fields: [
          { name: 'worker_host', label: 'Worker Host / IP' },
          { name: 'forgejo_base_url', label: 'Forgejo Basis-URL' },
          { name: 'litellm_base_url', label: 'LiteLLM Proxy Basis-URL' },
          { name: 'confirm_credential_targets', label: 'Worker- und LiteLLM-Zieladressen für gespeicherte Tokens bestätigen' },
          { name: 'organisation_name', label: 'Name der Organisation dieser Installation' },
          { name: 'other_installations', label: 'Weitere Installationen für den Wechsel der Organisation' },
          { name: 'apex_keepalive_days', label: 'APEX-Stages: Lebenszeichen alle … Tage' },
          { name: 'pi_diagnose_max_chars', label: 'Prüfaufgaben: Umfang der Pi-Diagnose im Auftrag (Zeichen)' },
          { name: 'sbom_max_upload_kb', label: 'SBOM aus der CI: Höchstgröße (KB)' },
        ],
      },
      {
        key: 'aussenauftritt',
        path: 'anwendung/aussenauftritt',
        label: 'Benachrichtigungen und Außenauftritt',
        icon: 'pi pi-megaphone',
        Component: PresentationSettings,
        fields: [
          { name: 'notify_enabled', label: 'Benachrichtigungen senden (Hauptschalter)' },
          { name: 'notify_base_url', label: 'Basis-URL für Links in Meldungen' },
          { name: 'notify_instance_name', label: 'Name dieser Installation (optional)' },
          { name: 'notify_webhook_allowed_hosts', label: 'Erlaubte Webhook-Hosts (einer je Zeile)' },
          { name: 'notify_webpush_contact', label: 'Kontakt für Web-Push (mailto: oder https://)' },
          { name: 'notify_webpush_allowed_hosts', label: 'Erlaubte Push-Dienste für Web-Push (einer je Zeile)' },
          { name: 'public_roadmap_intro', label: 'Einleitung (optional)' },
          { name: 'public_roadmap_blocklist', label: 'Sperrwörter (eines je Zeile)' },
          { name: 'public_text_timeout_minutes', label: 'Zeitlimit für „Öffentlichen Text vorschlagen“ (Minuten)' },
          { name: 'brand_product_name', label: 'Produktname (Browser-Tab)' },
          { name: 'brand_primary_color', label: 'Primärfarbe (Buttons, Navigation)' },
          { name: 'brand_accent_color', label: 'Akzentfarbe (Hervorhebungen)' },
          { name: 'brand_logo_data_url', label: 'Logo (Seitenleiste, Querformat)', elementId: 'brand_logo_data_url_file' },
          { name: 'brand_mark_data_url', label: 'Favicon / App-Symbol (quadratisch)', elementId: 'brand_mark_data_url_file' },
        ],
        topics: ['Benachrichtigungskanäle', 'Erscheinungsbild', 'Roadmap-Entwurf'],
      },
      {
        key: 'sicherheit',
        path: 'anwendung/sicherheit',
        label: 'Sicherheit und Konten',
        icon: 'pi pi-shield',
        Component: SecuritySettings,
        fields: [
          { name: 'login_address_limit', label: 'Versuche je Adresse' },
          { name: 'login_pair_limit', label: 'Versuche je Konto und Adresse' },
          { name: 'login_window_seconds', label: 'Zeitfenster (Sekunden)' },
        ],
        topics: ['Lokale Anmeldung und Einrichtungscode', 'Sicherheitsschalter: Weiterentwicklung pausieren', 'Schreibschutz der API', 'API-Tokens', 'Benutzerkonten'],
      },
    ],
  },
];

export const visibleLevels = (levels: SettingsLevel[]): SettingsLevel[] => levels.filter((level) => level.areas.length > 0);

export const areaUrl = (area: SettingsArea): string => `/settings/${area.path}`;

export const defaultAreaUrl = (isAdmin: boolean): string =>
  isAdmin ? '/settings/anwendung/allgemein' : '/settings/meine/geraete';

export interface SettingsHit {
  label: string;
  area: SettingsArea;
  level: SettingsLevel;
  elementId?: string;
}

/** Findet Felder, Themen und Bereiche; alle Suchwörter müssen vorkommen. */
export function searchSettings(levels: SettingsLevel[], query: string): SettingsHit[] {
  const words = query.toLocaleLowerCase('de').split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  return levels.flatMap((level) =>
    level.areas.flatMap((area) =>
      [
        { label: area.label, elementId: undefined },
        ...(area.topics ?? []).map((label) => ({ label, elementId: undefined })),
        ...area.fields.map((field) => ({ label: field.label, elementId: field.elementId ?? field.name })),
      ]
        .filter(({ label }) => words.every((word) => label.toLocaleLowerCase('de').includes(word)))
        .map((entry) => ({ ...entry, area, level })),
    ),
  );
}
