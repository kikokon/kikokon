"""
Die Ziel-Struktur geht mit in den Prompt jedes Tasks: die des Konzepts, aus dem der Task stammt,
sonst die seines Releases (für Tasks ohne Konzept).

Beim Ableiten des Umsetzungsplans hält die Konzept-KI fest, in welchen Ordnern und Apps der Code
entsteht, wo die App-Grenzen liegen und was wiederverwendet statt kopiert wird. Der PO bestätigt
oder ändert das im Plan-Entwurf. Ohne diese Vorgabe entschied jeder Task-Lauf die Struktur neu,
und parallele Tasks legten dasselbe an verschiedenen Stellen an.
"""
from typing import Optional

MAX_TARGET_STRUCTURE_CHARS = 6000
SECTION_MARKER = "Ziel-Struktur des Konzepts"
RELEASE_SECTION_MARKER = "Ziel-Struktur des Releases"


def concept_for_task(task):
    """Konzept, aus dem der Task stammt (über seinen Feature-Thread), sonst None."""
    thread = getattr(task, "thread", None) if task is not None else None
    if thread is None:
        return None
    if getattr(thread, "thread_kind", "") == "CONCEPT":
        return thread
    return getattr(thread, "source_concept", None)


def build_target_structure_section(task) -> str:
    concept = concept_for_task(task)
    text = (getattr(concept, "target_structure", "") or "").strip() if concept is not None else ""
    if not text:
        # Kein Konzept oder dort nichts festgelegt: Dann gilt die Vorgabe des Releases
        return build_release_structure_section(task)
    name = " ".join(p for p in [getattr(concept, "thread_key", "") or "", f"„{concept.title}“"] if p)
    return (
        f"{SECTION_MARKER} {name} (verbindlich für alle Tasks dieses Konzepts: Ordner, App-Grenzen, "
        "Wiederverwenden statt Kopieren. Passt die Aufgabe nicht dazu, nachfragen statt eine eigene "
        "Struktur anzulegen):\n" + text[:MAX_TARGET_STRUCTURE_CHARS]
    )


def build_release_structure_section(task) -> str:
    release = getattr(task, "release", None) if task is not None and getattr(task, "release_id", None) else None
    text = (getattr(release, "target_structure", "") or "").strip() if release is not None else ""
    if not text:
        return ""
    name = " ".join(p for p in [release.version or "", f"„{release.title}“" if release.title else ""] if p)
    return (
        f"{RELEASE_SECTION_MARKER} {name} (verbindlich für alle Tasks dieses Releases: Ordner, App-Grenzen, "
        "Wiederverwenden statt Kopieren. Passt die Aufgabe nicht dazu, nachfragen statt eine eigene "
        "Struktur anzulegen):\n" + text[:MAX_TARGET_STRUCTURE_CHARS]
    )


def add_target_structure(prompt: str, task) -> str:
    """Hängt die Ziel-Struktur an (idempotent)."""
    if SECTION_MARKER in (prompt or "") or RELEASE_SECTION_MARKER in (prompt or ""):
        return prompt
    section = build_target_structure_section(task)
    return f"{prompt}\n\n{section}" if section else prompt


def clean_target_structure(value: Optional[str]) -> str:
    return (value or "").strip()[:MAX_TARGET_STRUCTURE_CHARS]
