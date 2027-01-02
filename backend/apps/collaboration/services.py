from apps.system_settings.fallback_user import fallback_display_name
import re
import threading
from typing import List, Tuple
from django.contrib.auth.models import User
from django.db import close_old_connections
from ninja.errors import HttpError

from config.actor import person_name
from config.auth import require_roles
from config.cli_adapters import CLI_ADAPTER_ALIASES, CLI_ADAPTER_IDS, cli_names_with_aliases, get_adapter, run_label
from config.legacy_names import canonical_profile_id, same_profile_id
from .models import Comment, Notification


INSTRUCTION_ROLES = {"ADMIN", "ARCHITECT", "PRODUCT_OWNER"}
QUESTION_ANSWER_ROLES = INSTRUCTION_ROLES | {"DEVELOPER"}


def is_authenticated_human(request) -> bool:
    return getattr(request, "tw_authenticated", "") in {"session", "proxy"}


def require_instruction_author(request, allowed_roles=INSTRUCTION_ROLES):
    if not is_authenticated_human(request):
        raise HttpError(403, "Anweisungen erfordern eine persönliche Anmeldung.")
    require_roles(request, allowed_roles, "Die Rolle ist für verbindliche Anweisungen nicht berechtigt.")


def parse_mentions(content: str) -> List[str]:
    """Findet alle @benutzername Erwähnungen im Text."""
    matches = re.findall(r'@([a-zA-Z0-9_\-\.]+)', content)
    # Entferne Duplikate unter Beibehaltung der Reihenfolge
    seen = set()
    return [m.lower() for m in matches if not (m.lower() in seen or seen.add(m.lower()))]


LEGACY_AI_MENTION_HANDLES = {
    "antigravity", "agy", "claude", "gemini", "ollama", "ai", "litellm", "bedrock", "azure",
}
SUPPORTED_WORKER_MENTION_ADAPTERS = set(CLI_ADAPTER_IDS)  # TW-571: zentrale Liste


def configured_cli_mention_profiles(purpose: str = "CUSTOM") -> List[dict]:
    """Return enabled CLI profiles that can answer an explicit @mention for this purpose."""
    try:
        from apps.system_settings.models import SystemSettings

        raw_profiles = SystemSettings.get_solo().ai_worker_profiles or []
    except Exception:
        return []

    profiles: List[dict] = []
    for raw in raw_profiles:
        if not isinstance(raw, dict) or raw.get("kind") != "CLI" or not raw.get("enabled", False):
            continue
        purposes = raw.get("purposes") or []
        if purpose not in purposes:
            continue
        adapter = str(raw.get("adapter") or "").strip().lower()
        profile_id = str(raw.get("id") or "").strip().lower()
        if adapter not in SUPPORTED_WORKER_MENTION_ADAPTERS or not profile_id:
            continue
        handle = str(raw.get("mention") or "").strip().lower()
        if not handle:
            handle = get_adapter(adapter).mention
        if not re.fullmatch(r"[a-z0-9_.-]+", handle):
            continue
        aliases = {handle, adapter}
        # TW-493: Kurz-ID ohne Präfix; alte IDs (imac-*) ergeben dieselbe Kurz-ID wie worker-*.
        short_id = canonical_profile_id(profile_id).removeprefix("worker-")
        if re.fullmatch(r"[a-z0-9_.-]+", short_id):
            aliases.add(short_id)
        aliases |= {alias for alias, target in CLI_ADAPTER_ALIASES.items() if target == adapter}
        # Eigener Name des Profils (Handle oder Kurz-ID) – im Unterschied zum Adapter, den sich mehrere Profile teilen
        own_names = {short_id} | ({handle} if raw.get("mention") else set())
        profiles.append(
            {**raw, "adapter": adapter, "mention_handle": handle, "mention_aliases": aliases, "mention_names": own_names}
        )
    return profiles


def _routed_profile_id(purpose: str) -> str:
    try:
        from apps.system_settings.models import SystemSettings

        return str((SystemSettings.get_solo().ai_worker_routes or {}).get(purpose) or "").strip().lower()
    except Exception:
        return ""


def configured_cli_profile_for_mentions(mentions: List[str], purpose: str = "CUSTOM") -> dict | None:
    """Profil zur ersten passenden Erwähnung – eindeutig, auch wenn mehrere Profile denselben Adapter haben.

    Reihenfolge: (1) Profil, das genau so heißt (Handle oder Kurz-ID, z. B. @claude-sonnet),
    (2) das Profil, auf das die Route für diesen Zweck zeigt, (3) das erste in den Einstellungen.
    """
    profiles = configured_cli_mention_profiles(purpose)
    for mention in mentions:
        candidates = [p for p in profiles if mention in p["mention_aliases"]]
        if not candidates:
            continue
        named = [p for p in candidates if mention in p["mention_names"]]
        if named:
            return named[0]
        routed = _routed_profile_id(purpose)
        return next((p for p in candidates if same_profile_id(p.get("id"), routed)), candidates[0])
    return None


def post_comment(
    content: str,
    task=None,
    thread=None,
    author=None,
    author_name: str = "",
    is_ai_agent: bool = False,
    agent_name: str = "",
    kind: str = "",
    author_authenticated: bool = False,
) -> Tuple[Comment, List[str]]:
    """
    Speichert einen Kommentar und erzeugt automatisch Notifications für erwähnte Benutzer.
    Triggert KI-Agenten, wenn @claude oder @ollama erwähnt wird.

    `kind` leer = automatisch: Eine Frage an einen KI-Agenten ist eine Vorprüfung (die Antwort
    kommt lesend), alles andere ein Hinweis. So wird aus „@claude prüfe das, nur lesen“ keine
    Vorgabe für die spätere Umsetzung.
    """
    author_name = author_name or fallback_display_name()
    mentions = parse_mentions(content)

    configured_handles = {
        alias
        for profile in configured_cli_mention_profiles()
        for alias in profile["mention_aliases"]
    }
    ai_mention_handles = LEGACY_AI_MENTION_HANDLES | configured_handles
    asks_ai = not is_ai_agent and bool(set(mentions).intersection(ai_mention_handles))
    if not kind:
        kind = Comment.KIND_PRECHECK if asks_ai else Comment.KIND_HINT

    comment = Comment.objects.create(
        task=task,
        thread=thread,
        author=author,
        author_name=author_name,
        author_authenticated=author_authenticated and not is_ai_agent,
        is_ai_agent=is_ai_agent,
        agent_name=agent_name,
        content=content,
        kind=kind,
        mentioned_usernames=mentions,
    )

    # Erzeuge Benachrichtigungen für alle echten User
    title_target = task.title if task else (thread.title if thread else "Diskussion")
    link = f"/tasks" if task else f"/projects"

    for username in mentions:
        if username in ai_mention_handles | {"ki", "system"}:
            continue

        target_user = User.objects.filter(username__iexact=username).first()
        if target_user and target_user != author:
            Notification.objects.create(
                recipient=target_user,
                actor_name=author_name,
                title=f"Erwähnung von @{author_name}",
                message=f"{author_name} hat dich in '{title_target}' erwähnt: \"{content[:120]}...\"",
                link_url=link,
            )

    if asks_ai:
        _spawn_ai_response_async(comment.id, task.id if task else None, thread.id if thread else None, mentions)

    return comment, mentions


def _spawn_ai_response_async(comment_id, task_id, thread_id, mentions: List[str]):
    """Startet die KI-Antwort asynchron im Hintergrund, damit der HTTP-Request nicht blockiert."""
    def _worker():
        close_old_connections()
        try:
            from apps.tasks.models import Task
            from apps.projects.models import ProjectThread

            user_comment = Comment.objects.filter(id=comment_id).first()
            if not user_comment:
                return
            task = Task.objects.filter(id=task_id).first() if task_id else None
            thread = ProjectThread.objects.filter(id=thread_id).first() if thread_id else None
            trigger_ai_response(user_comment, task, thread, mentions)
        finally:
            close_old_connections()

    threading.Thread(target=_worker, daemon=True).start()


def _build_catalog_context_for_comment(task, thread) -> str:
    """Kompakte Übersicht zu aktuellem Task sowie verfügbaren Projekten & Anwendungen für Aktions-Vorschläge."""
    lines: List[str] = []
    try:
        from apps.projects.models import Project
        from apps.projects.models_applications import Application

        if task is not None:
            proj_label = task.project.name if getattr(task, "project_id", None) and task.project else "Kein Projekt"
            app_label = (
                task.application.name
                if getattr(task, "application_id", None) and task.application
                else "Projekt-Standard"
            )
            key_prefix = f"{task.task_key} · " if getattr(task, "task_key", "") else ""
            lines.append(
                f"Aktueller Task-Kontext: {key_prefix}Status={task.status}, Projekt='{proj_label}', Ziel-Anwendung='{app_label}'"
            )

        proj_names = list(Project.objects.order_by("name").values_list("name", flat=True)[:25])
        if proj_names:
            lines.append("Verfügbare Projekte: " + ", ".join(proj_names))

        apps = list(Application.objects.order_by("name")[:40])
        if apps:
            app_entries = []
            for a in apps:
                repo_slug = (a.git_url or "").rstrip("/").rsplit("/", 1)[-1].removesuffix(".git") if a.git_url else ""
                app_entries.append(f"{a.name} (Repo: {repo_slug})" if repo_slug else a.name)
            lines.append("Verfügbare Anwendungen im Katalog: " + ", ".join(app_entries))
    except Exception:
        pass
    return "\n".join(lines)


def retry_ai_for_comment(comment: Comment) -> Tuple[Comment, List[str]]:
    """
    Startet die KI-Antwort für einen bestehenden Benutzer-Kommentar (oder den Auslöser-Kommentar
    vor einer fehlgeschlagenen KI-Antwort) erneut, ohne den Benutzer-Kommentar zu duplizieren.
    """
    configured_handles = {
        alias
        for profile in configured_cli_mention_profiles()
        for alias in profile["mention_aliases"]
    }
    ai_mention_handles = LEGACY_AI_MENTION_HANDLES | configured_handles

    source = comment
    if comment.is_ai_agent:
        qs = (
            Comment.objects.filter(task_id=comment.task_id, is_ai_agent=False)
            if comment.task_id
            else Comment.objects.filter(thread_id=comment.thread_id, is_ai_agent=False)
        )
        candidates = list(qs.filter(created_at__lte=comment.created_at).order_by("-created_at")[:10])
        found = None
        for cand in candidates:
            cand_mentions = parse_mentions(cand.content)
            if set(cand_mentions).intersection(ai_mention_handles):
                found = cand
                break
        if found is None:
            raise ValueError("Kein vorausgehender Benutzer-Kommentar mit @KI-Erwähnung gefunden.")
        source = found

    mentions = parse_mentions(source.content)
    matched = [m for m in mentions if m in ai_mention_handles]
    if not matched:
        raise ValueError("Dieser Kommentar enthält keine @KI-Erwähnung.")

    _spawn_ai_response_async(
        source.id,
        source.task_id,
        source.thread_id,
        mentions,
    )
    return source, matched


def trigger_ai_response(user_comment: Comment, task, thread, mentions: List[str]):
    """In der Wartung (TW-826) nennt der Kommentarstream den Grund. „Erneut versuchen“ geht danach wie sonst."""
    from apps.ai_assistant import maintenance

    try:
        with maintenance.work("KI-Antwort im Kommentar"):
            _trigger_ai_response(user_comment, task, thread, mentions)
    except maintenance.MaintenanceActive as exc:
        Comment.objects.create(
            task=task, thread=thread, author=None, author_name="KIKokon Guard", is_ai_agent=True,
            agent_name="KIKokon Guard", kind=Comment.KIND_HINT, content=f"⚠️ **KI-Antwort nicht gestartet:** {exc}",
            mentioned_usernames=[person_name(user_comment.author_name).lower()],
        )


def _trigger_ai_response(user_comment: Comment, task, thread, mentions: List[str]):
    """
    Erzeugt eine KI-Antwort im Kommentarstream, wenn der Agent per @-Mention gerufen wurde.
    Unterstützt:
    1. Enterprise LiteLLM Gateway (Amazon Bedrock, Azure, lokales vLLM) mit Guardrails & Token-Policies
    2. Google Gemini Cloud API / Worker CLI (@claude, @antigravity)
    3. Lokales Ollama
    """
    import os
    import time
    from apps.ai_assistant.services import OllamaService
    from apps.ai_assistant.gemini_service import GeminiAuditService
    from apps.ai_assistant.litellm_service import LiteLLMService
    from apps.ai_assistant.skills_registry import get_skill_instruction

    started_at = time.time()
    worker_profile = configured_cli_profile_for_mentions(mentions)

    # Not-Aus / Sicherheits-Schalter prüfen (Task, Thread oder Projekt pausiert)
    paused_reason = None
    if task is not None:
        if getattr(task, "is_paused", False):
            paused_reason = f"Task „{task.title}“ ist pausiert (Not-Aus)."
        elif getattr(task, "thread", None) and getattr(task.thread, "is_paused", False):
            paused_reason = f"Feature-Thread „{task.thread.title}“ ist pausiert (Not-Aus)."
        elif getattr(task, "project", None) and getattr(task.project, "is_paused", False):
            paused_reason = f"Projekt „{task.project.name}“ ist pausiert (Sicherheitsschalter aktiv)."
    elif thread is not None:
        if getattr(thread, "is_paused", False):
            paused_reason = f"Feature-Thread „{thread.title}“ ist pausiert (Not-Aus)."
        elif getattr(thread, "project", None) and getattr(thread.project, "is_paused", False):
            paused_reason = f"Projekt „{thread.project.name}“ ist pausiert (Sicherheitsschalter aktiv)."

    if paused_reason:
        Comment.objects.create(
            task=task,
            thread=thread,
            author=None,
            author_name="KIKokon Guard",
            is_ai_agent=True,
            agent_name="KIKokon Guard",
            content=f"⏸️ **KI-Ausführung gestoppt:** {paused_reason}",
            mentioned_usernames=[person_name(user_comment.author_name).lower()],
        )
        return

    task_desc = (getattr(task, "description", "") or "").strip()
    skill_id = getattr(task, "required_skill", "none") or "none"
    lower_content = (user_comment.content or "").lower()
    if skill_id == "none" and any(k in lower_content for k in ["grill", "refin", "rückfrag", "schärf", "akzeptanzkriterien"]):
        skill_id = "grill-me"
    skill_instruction = get_skill_instruction(skill_id)

    history_qs = Comment.objects.filter(task=task) if task else (Comment.objects.filter(thread=thread) if thread else Comment.objects.none())
    recent_comments = list(history_qs.exclude(id=user_comment.id).order_by("-created_at")[:5])
    recent_comments.reverse()
    from apps.ai_assistant.prompt_data import data_block, is_external_task

    history_block = "\n".join(
        data_block(f"- {c.author_name}: {c.content[:400]}") for c in recent_comments
    )

    catalog_context = _build_catalog_context_for_comment(task, thread)

    context_parts = [
        "Du wurdest im Kommentarstream von KIKokon erwähnt. Beantworte die fachliche Frage im aktuellen Kommentar im Rahmen des Kommentar-Modus.",
        f"Aufgabe/Thread: {data_block(task.title) if task and is_external_task(task) else (task.title if task else (thread.title if thread else 'Allgemein'))}",
    ]
    if catalog_context:
        context_parts.append(catalog_context)
    if task_desc:
        context_parts.append("Aktuelle Task-Beschreibung:\n" + (data_block(task_desc[:1500]) if is_external_task(task) else task_desc[:1500]))
    if history_block:
        context_parts.append(f"Bisheriger Verlauf:\n{history_block}")
    if skill_instruction:
        context_parts.append(f"Aktiver Skill ({skill_id}):\n{skill_instruction}")
    context_parts.append("Aktueller Kommentar:\n" + data_block(f"{user_comment.author_name}: {user_comment.content}"))
    context_parts.append(
        "Antworte auf Deutsch, prägnant, strukturiert in Markdown und lösungsorientiert.\n"
        "WICHTIG: Führe im Kommentar-Modus KEINE Shell-/cURL-/Datenbank-Schreibbefehle aus, um Tasks anzulegen oder zu ändern! "
        "Ein Task kann in KIKokon direkt eine abweichende `Ziel-Anwendung` (`application`) besitzen, ohne das Projekt zu verlassen.\n"
        "Wenn du Rückfragen an den Product Owner stellst, nummeriere sie klar und hänge optional einen "
        "```questions JSON-Block ([{\"question\": \"...\", \"options\": [\"...\"]}]) an.\n"
        "Wenn der Product Owner möchte, dass Tasks angelegt, die Ziel-Anwendung dieses Tasks umgestellt oder der Status geändert wird "
        "(oder wenn du eine solche Aktion konkret vorschlägst), hänge am Ende deiner Antwort einen ```actions JSON-Block an, "
        "den der PO per 1-Klick ausführen kann:\n"
        "Für reine Leseaufgaben mit Bericht verwende task_kind PRUEFUNG.\n"
        "```actions\n"
        "[\n"
        "  {\"type\": \"set_task_application\", \"label\": \"Ziel-Anwendung auf <App-Name> setzen\", \"application_name\": \"<App-Name>\"},\n"
        "  {\"type\": \"create_task\", \"label\": \"Task anlegen: <Kurztitel>\", \"title\": \"...\", \"task_kind\": \"UMSETZUNG\", \"description\": \"...\", \"project_name\": \"...\", \"application_name\": \"...\", \"priority\": \"MEDIUM\"},\n"
        "  {\"type\": \"update_task_status\", \"label\": \"Diesen Task auf Verworfen (Won't Do) setzen\", \"status\": \"WONT_DO\"}\n"
        "]\n"
        "```"
    )
    context_prompt = "\n\n".join(context_parts)

    ai_provider = (os.getenv("AI_PROVIDER") or "auto").lower()
    run_failed = False
    try:
        from apps.system_settings.models import SystemSettings

        comment_timeout_sec = max(30, min(900, int(SystemSettings.get_solo().comment_ai_timeout_seconds or 240)))
    except Exception:
        comment_timeout_sec = 240

    try:
        # 1. Option: LiteLLM Corporate Gateway (OpenShift / Enterprise)
        litellm = LiteLLMService(user_token=getattr(user_comment.author, 'api_token', None) if user_comment.author else None)
        gateway_mentioned = any(m in {"litellm", "bedrock", "azure"} for m in mentions)
        if (gateway_mentioned or (ai_provider == "litellm" and worker_profile is None)) and litellm.is_configured():
            target_model = None
            if 'bedrock' in mentions:
                target_model = os.getenv("LITELLM_BEDROCK_MODEL") or "bedrock/anthropic.claude-3-5-sonnet"
            elif 'azure' in mentions:
                target_model = os.getenv("LITELLM_AZURE_MODEL") or "azure/gpt-4o"

            messages = [
                {"role": "system", "content": "Du bist der intelligente Software-Architektur- und Support-Assistent in KIKokon Enterprise."},
                {"role": "user", "content": context_prompt}
            ]
            response_text = litellm.chat_completion(
                messages=messages,
                model=target_model,
                user_id=person_name(user_comment.author_name),
                temperature=0.2
            )
            agent_label = f"Enterprise AI ({target_model or litellm.default_model})"
        # 2. Option: ausdrücklich erwähnter CLI-Worker aus den Einstellungen oder Gemini API.
        elif (worker_profile or any(m in {"antigravity", "agy", "gemini", "claude", "ai"} for m in mentions)) and "ollama" not in mentions:
            from apps.ai_assistant.audit_verdict import verdict_text
            from apps.ai_assistant.worker_service import WorkerService
            gemini = GeminiAuditService()
            wants_claude = "claude" in mentions
            use_gemini_api = (
                not wants_claude
                and gemini.is_configured()
                and (worker_profile is None or worker_profile.get("adapter") == "gemini")
            )

            if use_gemini_api:
                audit_res = gemini.audit_changes(
                    target_name=task.title if task else "Diskussion",
                    code_content=task.snippets.first().code_content if (task and task.snippets.exists()) else user_comment.content,
                    context_description=user_comment.content,
                    task=task
                )
                agent_label = "Google Gemini (AI Lead)"
                response_text = f"**Google Gemini Analyse:**\n\n{audit_res.get('summary', '')}\n\n*Urteil:* {verdict_text(audit_res)}"
            else:
                from apps.ai_assistant.sandbox_service import worker_for_worktree

                worker = WorkerService(worker_for_worktree(task))
                adapter = worker_profile.get("adapter") if worker_profile else ("claude" if wants_claude else "agy")
                cli_target = worker_profile.get("id") if worker_profile else adapter
                preferred_label = run_label(adapter, (worker_profile or {}).get("name", adapter))
                cli_res = worker.execute_cli(
                    cli=cli_target,
                    prompt=context_prompt,
                    timeout_sec=comment_timeout_sec,
                    auto_wake=True,
                    task=task,
                    purpose="CUSTOM",
                )
                if cli_res.get("success") and (cli_res.get("output") or "").strip():
                    agent_label = preferred_label
                    response_text = cli_res["output"]
                else:
                    err_detail = (
                        cli_res.get("error")
                        or cli_res.get("output")
                        or f"Keine Antwort innerhalb von {comment_timeout_sec}s erhalten."
                    ).strip()
                    explicit_cli = worker_profile is not None or any(
                        m in cli_names_with_aliases() for m in mentions
                    )
                    ollama = OllamaService()
                    if not explicit_cli and ollama.check_connection().get("is_online"):
                        ollama_res = ollama.execute_prompt(user_prompt=context_prompt, task=task, purpose="CUSTOM")
                        agent_label = "Ollama Local AI (Fallback)"
                        response_text = ollama_res.get("response", "Keine Antwort erhalten.")
                        if ollama_res.get("status_ok") is False:
                            run_failed = True
                    else:
                        agent_label = preferred_label
                        response_text = (
                            f"⚠️ **{preferred_label} konnte nicht antworten:** {err_detail}\n\n"
                            "Du kannst die Anfrage über **„Erneut versuchen“** direkt nochmals anstoßen "
                            "(das Kommentar-Timeout ist unter `/settings` einstellbar)."
                        )
                        run_failed = True
        # 3. Option: Lokales Ollama
        else:
            ollama = OllamaService()
            ollama_res = ollama.execute_prompt(user_prompt=context_prompt, task=task, purpose="CUSTOM")
            agent_label = "Ollama Local AI"
            response_text = ollama_res.get('response', 'Keine Antwort erhalten.')
            if ollama_res.get("status_ok") is False:
                run_failed = True
    except Exception as e:
        agent_label = "KIKokon AI"
        response_text = f"Entschuldigung, beim Verarbeiten der Anfrage ist ein Fehler aufgetreten: {str(e)}"
        run_failed = True

    # Erzeuge automatische Agenten-Antwort im Stream. Eine echte Antwort ist das Ergebnis einer
    # lesenden Prüfung (Kontext für die Umsetzung, kein Auftrag); eine Fehlermeldung ist nur ein Hinweis.
    answer_failed = run_failed or response_text.startswith(
        ("⚠️", "[SIMULIERTER FALLBACK", "Entschuldigung, beim Verarbeiten")
    )
    Comment.objects.create(
        task=task,
        thread=thread,
        author=None,
        author_name=agent_label,
        is_ai_agent=True,
        agent_name=agent_label,
        content=response_text,
        kind=Comment.KIND_HINT if answer_failed else Comment.KIND_PRECHECK,
        mentioned_usernames=[person_name(user_comment.author_name).lower()],
    )

    # Protokolliere den Kommentar-Dialog ebenfalls im Run-Log (AgentExecutionRun)
    if task is not None:
        try:
            from apps.ai_assistant.models import AgentExecutionRun

            duration_ms = max(1, int((time.time() - started_at) * 1000))
            is_err = (
                run_failed
                or response_text.startswith("⚠️")
                or response_text.startswith("[SIMULIERTER FALLBACK")
                or response_text.startswith("Entschuldigung, beim Verarbeiten")
            )
            AgentExecutionRun.objects.create(
                task=task,
                title=f"Kommentar-Dialog: {agent_label}"[:255],
                model_name=agent_label[:100],
                skill_used=skill_id or "none",
                status="FAILED" if is_err else "SUCCESS",
                summary=(response_text[:280] + "...") if len(response_text) > 280 else response_text,
                steps=[
                    {
                        "step_type": "CONTEXT_LOAD",
                        "title": "Task- & Thread-Kontext geladen",
                        "detail": f"Anfrage von {user_comment.author_name}: {user_comment.content[:140]}",
                        "status": "SUCCESS",
                    },
                    {
                        "step_type": "ANALYSIS",
                        "title": f"Antwort durch {agent_label}",
                        "detail": f"Antwortlänge: {len(response_text)} Zeichen",
                        "status": "FAILED" if is_err else "SUCCESS",
                    },
                ],
                total_tokens=0,
                total_duration_ms=duration_ms,
            )
        except Exception:
            pass
