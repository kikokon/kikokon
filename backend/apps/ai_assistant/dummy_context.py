"""Prompt-Kontext für Klick-Dummy-Phase (DUMMY) und anschließende Umsetzung (UMSETZUNG) (TW-305)."""
from __future__ import annotations

import logging
from typing import List

import requests

from config.legacy_names import REPO_META_WRITE_DIR
from config.outbound_http import credentialed_request

from apps.ai_assistant.check_tasks import is_check_task
from apps.ai_assistant.skills_registry import (
    _project_has_apex,
    _project_has_jakarta_angular,
    get_skill_instruction,
)
from apps.projects.models_applications import Application, ImplementationTemplate, task_application
from apps.tasks.models import Task

logger = logging.getLogger(__name__)

DUMMY_PHASE_MARKER = "=== KLICK-DUMMY-PHASE (OBERFLÄCHEN-VORSCHAU) ==="
UMSETZUNG_PHASE_MARKER = "=== UMSETZUNGSPHASE NACH KLICK-DUMMY-ABNAHME ==="
MAX_PR_FILES = 25


def story_key_for_task(task: Task) -> str:
    key = (getattr(task, "task_key", "") or "").strip()
    if key:
        return key
    num = getattr(task, "task_number", None)
    if num:
        return f"TW-{num}"
    return f"TASK-{str(getattr(task, 'pk', 'unknown'))[:8]}"


def resolve_dummy_profile(task: Task) -> str:
    """Ermittelt das effektive Klick-Dummy-Profil (WEB_MOCK, APEX, ...) für einen Task."""
    app = task_application(task)
    if app is not None:
        profile = (getattr(app, "dummy_profile", "") or "").strip()
        if profile and profile != Application.DummyProfile.NONE:
            return profile
        tpl = getattr(app, "implementation_template", None)
        if (
            tpl is not None
            and getattr(tpl, "status", "") == ImplementationTemplate.Status.APPROVED
            and getattr(tpl, "dummy_profile", "") not in ("", Application.DummyProfile.NONE)
        ):
            return tpl.dummy_profile
    project = getattr(task, "project", None)
    if _project_has_apex(project):
        return Application.DummyProfile.APEX
    if _project_has_jakarta_angular(project):
        return Application.DummyProfile.WEB_MOCK
    return Application.DummyProfile.NONE


def resolve_dummy_skill_id(task: Task) -> str:
    profile = resolve_dummy_profile(task)
    if profile == Application.DummyProfile.WEB_MOCK:
        return "dummy-web"
    if profile == Application.DummyProfile.APEX:
        return "dummy-apex"
    if profile == Application.DummyProfile.DEVICE_SIM:
        return "dummy-device-sim"
    if profile == Application.DummyProfile.IMAGES:
        return "dummy-images"
    return ""


def _fetch_dummy_pr_files(task: Task, pr_number: int) -> List[str]:
    """Liest geänderte Dateipfade des archivierten Dummy-PRs aus Forgejo (SSRF-geschützt, best effort)."""
    try:
        from apps.tasks.services_forgejo import _api

        api, headers = _api(task)
        resp = credentialed_request(
            requests.get,
            f"{api}/pulls/{int(pr_number)}/files",
            headers=headers,
            timeout=5,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if not isinstance(data, list):
            return []
        items: List[str] = []
        for entry in data[:MAX_PR_FILES]:
            if not isinstance(entry, dict):
                continue
            path = str(entry.get("filename") or "").strip()
            if not path:
                continue
            status = str(entry.get("status") or "").strip()
            items.append(f"{path} ({status})" if status else path)
        return items
    except Exception as exc:
        logger.debug("Dummy-PR-Dateien für Task %s PR #%s nicht geladen: %s", getattr(task, "pk", "?"), pr_number, exc)
        return []


def _build_dummy_section(task: Task, story_key: str, existing_prompt: str) -> str:
    profile = resolve_dummy_profile(task)
    skill_id = resolve_dummy_skill_id(task)
    if profile == Application.DummyProfile.IMAGES:
        lines = [
            DUMMY_PHASE_MARKER,
            f"Story-Kennung: {story_key}",
            f"Effektives Klick-Dummy-Profil: {profile}",
            "Verbindliche Entwurfsbild-Regeln:",
            "- Kein Schalter: Für das Profil IMAGES gibt es keinen Story-Schalter und keine UI-Markierungsattribute.",
            "- HTML aus Design-Guide-Tokens: Erzeuge eine eigenständige HTML5-Seite mit den CSS-Tokens des Design Guides der Anwendung und Testdaten (ohne externe URLs).",
            "- Nicht selbst rendern: Starte keinen Browser, keinen Container und kein Rendering-Werkzeug; das ist im KI-Lauf gesperrt. Gib die fertige Seite im Ergebnis als genau einen ```html-Codeblock aus, dazu Zielgröße in Pixeln und ob Graustufen (E-Paper) gelten. Das PNG entsteht daraus in der Entwurfsbilder-Galerie von KIKokon.",
            "- Nur als Vorlage: Ablage in der KIKokon-Entwurfsbilder-Galerie mit Feedback-Pins.",
        ]
    else:
        lines = [
            DUMMY_PHASE_MARKER,
            f"Story-Kennung: {story_key}",
            f"Effektives Klick-Dummy-Profil: {profile or 'NONE'}",
            "Verbindliche Dummy-Regeln:",
            f"- Schalter je Story: Dummy-Funktionen ausschließlich über den Story-Schalter für {story_key} aktivieren (auf Prod / bei deaktiviertem Schalter aus).",
            "- Testdaten-Dienst mit gleicher Schnittstelle wie der echte: Mocks/Testdaten über dieselbe Dienst-/API-Schnittstelle bereitstellen, sodass die spätere Umsetzung nahtlos tauschen kann.",
        ]
        if profile == Application.DummyProfile.APEX:
            lines.append(
                f"- Markierung & APEX-Aufbau: Eigene Build Option je Story (z. B. tw-story-{getattr(task, 'task_number', '') or story_key.lower()}, status: exclude), "
                f"Beispieltabellen in db/NN_*.sql sowie eindeutige statische ID (`staticId`) je Dummy-Komponente."
            )
        elif profile == Application.DummyProfile.DEVICE_SIM:
            lines.append(
                f'- Markierung `data-tw-story`: Alle Dummy-UI-Bereiche dieser Story mit `data-tw-story="{story_key}"` markieren.'
            )
            lines.append(
                f"- Gerätesimulator (`{REPO_META_WRITE_DIR}/simulator/*.yml`): Szenarien für Messwerte, Schaltzustände und Störungen im Repo ablegen; die Vorschau startet Frontend + Simulator-Container. In der späteren Umsetzung wird nur der Geräte-Adapter getauscht."
            )
            app = task_application(task)
            ha_url = (getattr(app, "simulator_ha_url", "") or "").strip() if app else ""
            if ha_url or getattr(task, "category", "") == "HOME_ASSISTANT":
                lines.append(
                    "- Home Assistant: Läuft die Anzeige über Home Assistant, ersetzt eine Test-Instanz mit Demo-Geräten den eigenen Simulator (Anbindung über die konfigurierte Test-Instanz statt produktiver Entitäten)."
                )
        else:
            lines.append(
                f'- Markierung `data-tw-story`: Alle Dummy-UI-Bereiche dieser Story mit `data-tw-story="{story_key}"` markieren (Angular: DI-Testdaten-Dienste, React: MSW).'
            )

    if skill_id:
        skill_text = get_skill_instruction(skill_id)
        if skill_text and skill_text not in (existing_prompt or ""):
            lines.append(f"Aktiver Dummy-Skill ({skill_id}):\n{skill_text}")
    return "\n\n".join(lines)


def _build_umsetzung_section(task: Task, story_key: str) -> str:
    profile = resolve_dummy_profile(task)
    state = task.dummy_state if isinstance(getattr(task, "dummy_state", None), dict) else {}
    history = task.archived_dummy_prs
    archived = history[-1] if history else {}

    lines = [
        UMSETZUNG_PHASE_MARKER,
        f"Story-Kennung: {story_key}",
    ]

    pr_number = archived.get("number")
    pr_lines: List[str] = ["Referenz auf den abgenommenen Dummy-PR:"]
    if pr_number:
        pr_lines.append(f"- Dummy-PR: #{pr_number}")
        if archived.get("url"):
            pr_lines.append(f"- PR-URL: {archived['url']}")
        approval = archived.get("approval") if isinstance(archived.get("approval"), dict) else {}
        if approval.get("head_sha"):
            pr_lines.append(f"- Freigegebener Dummy-Commit: {approval['head_sha']}")
        if approval.get("base"):
            pr_lines.append(f"- Zielbranch: {approval['base']}")
        if state.get("approved_by"):
            when = f" am {state['approved_at']}" if state.get("approved_at") else ""
            pr_lines.append(f"- Abgenommen von: {state['approved_by']}{when}")
        pr_files = _fetch_dummy_pr_files(task, int(pr_number))
        if pr_files:
            pr_lines.append("- Geänderte Dateien im Dummy-PR:\n" + "\n".join(f"  - {f}" for f in pr_files))
    else:
        pr_lines.append(
            f"- Dieser Task folgt auf die Klick-Dummy-Phase. Suche im Repository nach den bestehenden Dummy-Markierungen und Schaltern für {story_key}."
        )
    lines.append("\n".join(pr_lines))

    ak_lines = [
        "Ergänzung der Akzeptanzkriterien:",
        "- Übernimm Layout, UI-Struktur und Abläufe aus dem freigegebenen Dummy-PR als verbindliche Oberfläche.",
        "- Setze alle Akzeptanzkriterien aus der Task-Beschreibung sowie alle nach der Dummy-Abnahme in Beschreibung oder PO-Kommentaren ergänzten Anforderungen vollständig mit echter Backend-/DB-/Geschäftslogik und Tests um.",
    ]
    extra_ak = state.get("acceptance_criteria")
    if isinstance(extra_ak, list) and extra_ak:
        ak_lines.append(
            "Zusätzliche Akzeptanzkriterien aus der Dummy-Abnahme:\n"
            + "\n".join(f"- {str(item).strip()}" for item in extra_ak if str(item).strip())
        )
    if isinstance(state.get("notes"), str) and state["notes"].strip():
        ak_lines.append(f"PO-Hinweis aus der Dummy-Abnahme:\n{state['notes'].strip()}")
    lines.append("\n".join(ak_lines))

    if profile == Application.DummyProfile.IMAGES:
        mockups = list(task.design_mockups.order_by("-rendered_at", "-created_at")[:5])
        if mockups:
            m_lines = ["Abgenommene Entwurfsbilder (nur als Vorlage):"]
            for m in mockups:
                gray_txt = ", Graustufen" if m.grayscale else ""
                m_lines.append(f"- {m.title} ({m.width}×{m.height} px{gray_txt}, Status: {m.render_status})")
            lines.append("\n".join(m_lines))
        lines.append(
            "Hinweis zum Profil IMAGES:\n"
            "- Das freigegebene Entwurfsbild dient ausschließlich als visuelle Vorlage; es gibt keinen Dummy-Schalter zu entfernen."
        )
        return "\n\n".join(lines)

    cleanup_lines = [
        "Schalter und Testdaten entfernen (zwingend für diese Story):",
        f"- Schalter je Story für {story_key} vollständig entfernen, sodass die echte Funktion regulär aktiv ist.",
        f"- Alle Dummy-Testdaten, DI-Testdaten-Dienste, MSW-Handler und Beispieltabellen-Stubs für {story_key} entfernen und durch die echte Implementierung mit derselben Schnittstelle ersetzen.",
    ]
    if profile == Application.DummyProfile.APEX:
        cleanup_lines.append(
            f"- APEX: Build Option für {story_key} an den Komponenten und als ungenutzte Build Option entfernen; produktive `staticId`s stabil behalten (DB-Migrationen bleiben additiv in neuen `db/NN_*.sql`)."
        )
    elif profile == Application.DummyProfile.DEVICE_SIM:
        cleanup_lines.append(
            f'- Web / Gerätesteuerung: Markierung `data-tw-story="{story_key}"` und Story-Stubs entfernen; Geräte-Adapter auf echte Hardware-/Node-RED-/Home-Assistant-Schnittstelle umstellen (`data-testid` stabil behalten).'
        )
    else:
        cleanup_lines.append(
            f'- Web: Markierung `data-tw-story="{story_key}"` und Dummy-Hilfsdateien entfernen; produktive `data-testid`-Selektoren stabil behalten.'
        )
    mode_flag = (
        "apex"
        if profile == Application.DummyProfile.APEX
        else ("device-sim" if profile == Application.DummyProfile.DEVICE_SIM else "web")
    )
    cleanup_lines.append(
        f"- Verifikation: Vor der Freigabe `tw-dummy-check --phase UMSETZUNG --mode {mode_flag} --story {story_key}` ausführen; es dürfen keine Schalter- oder Testdatenreste verbleiben."
    )
    lines.append("\n".join(cleanup_lines))
    return "\n\n".join(lines)


def build_dummy_phase_section(task: Task | None, *, existing_prompt: str = "") -> str:
    """Erstellt den Prompt-Abschnitt für Tasks in DUMMY- oder UMSETZUNG-Phase."""
    if task is None or is_check_task(task):
        return ""
    ui_phase = getattr(task, "ui_phase", Task.UiPhase.NONE) or Task.UiPhase.NONE
    story_key = story_key_for_task(task)
    if ui_phase == Task.UiPhase.DUMMY:
        return _build_dummy_section(task, story_key, existing_prompt)
    if ui_phase == Task.UiPhase.UMSETZUNG:
        return _build_umsetzung_section(task, story_key)
    return ""


def add_dummy_phase_context(prompt: str, task: Task | None) -> str:
    """Hängt den Klick-Dummy-/Umsetzungs-Kontext idempotent an einen Task-Prompt an."""
    if DUMMY_PHASE_MARKER in (prompt or "") or UMSETZUNG_PHASE_MARKER in (prompt or ""):
        return prompt
    section = build_dummy_phase_section(task, existing_prompt=prompt or "")
    return f"{prompt}\n\n{section}" if section else prompt
