"""Urteil eines Audits aus der Antwort des Modells (TW-828), gemeinsam für Worker, LiteLLM, Gemini und Claude.

Es zählt nur eine schlichte Urteilszeile am Anfang der Antwort. Jede weitere Nennung irgendwo im Text macht sie „Nicht prüfbar“.
"""
import re
import unicodedata
from typing import Any

APPROVED, WARNING, BLOCKED, NOT_ASSESSABLE = "APPROVED", "WARNING", "BLOCKED", "NOT_ASSESSABLE"
NOT_ASSESSABLE_LABEL = "Nicht prüfbar"

ANSWER_FORMAT = (
    "Beginne deine Antwort sofort mit den drei Zeilen VERDICT, RISK_SCORE und SUMMARY, ohne Einleitung davor. Schreibe sie "
    "als schlichten Text: ohne Fettdruck, Aufzählungszeichen, Überschrift, Zitat oder Codeblock und ohne Zusatz. "
    "Hinter VERDICT steht genau eines der Wörter APPROVED, WARNING oder BLOCKED, hinter RISK_SCORE nur eine Zahl von 1 "
    "(harmlos) bis 5 (kritisch). Wiederhole Urteil und Risikowert danach nicht, auch nicht in Zitaten oder Code, sonst "
    "kann die Antwort nicht gewertet werden. Lag dir der Code nicht vollständig vor, vergib kein APPROVED. Beispiel:\n"
    "VERDICT: WARNING\n"
    "RISK_SCORE: 3\n"
    "SUMMARY: Kurze Zusammenfassung auf Deutsch\n"
    "- Befund oder Empfehlung"
)

_VERDICT_LINE = re.compile(r"VERDICT: ?(APPROVED|WARNING|BLOCKED)[ \t]*")
_RISK_LINE = re.compile(r"RISK_SCORE: ?([1-5])(?:/5)?[ \t]*")
# Jede weitere Nennung, gleich wie verziert und wo sie steht
_ANY_VERDICT = re.compile(r"verdict[\W_]*[:=]|(?:verdict|urteil)[\W_]*(?:approved|warning|blocked)", re.IGNORECASE)
_ANY_RISK = re.compile(r"risk[\W_]*score[\W_]*[:=]|(?<![^\W_])(?:risk|risiko)(?:[^\w\n]|_)*[:=](?:[^\w\n]|_)*\d", re.IGNORECASE)
# Widerruf nach APPROVED: Wer im selben Satz von Freigabe und von Ablehnung spricht, gibt im Zweifel nicht frei.
_RELEASE = (
    r"(?:\bfreigabe(?:fähig|reif)?\b|\blgtm\b|\bfrei(?:zu)?geb\w*|\bfreigegeb\w*|\b(?:gebe|geben)\b.*\bfrei\b|\bapprov(?:e|ed|al|ing)\b|\burteil\b|\bverdict\b"
    r"|\babnahme\b|\bzustimm\w*|\bgrünes licht\b|\bmerg(?:en|ed)\b|\bgemergt\b|\bmerge (?:this|it)\b)"
)
_RELEASE_RE = re.compile(_RELEASE)
# Bedingungen gelten auch vor der Freigabe. Bei Aussagen über ihren Status muss die Zusage eindeutig sein.
_CONDITIONAL = re.compile(
    r"\b(?:nur|wenn|falls|sobald|solange|sofern|vorausgesetzt|erst|bedingt|eingeschränkt|if|unless|only|provided|until)\b"
    r"|\bunter (?:der |dem |den )?(?:bedingung|voraussetzung|auflage|vorbehalt)\w*"
)
_RELEASE_STATUS = re.compile(r"\b(?:freigabe\b\s*:?\s*|(?:abnahme|approval)\s+(?:ist|wird|bleibt|is)\s+)(.+)")
_CONFIRMED = re.compile(
    r"steht nichts im wege|kann erteilt werden|ohne (?:auflagen|einschränkungen|vorbehalte)|ja|ok|"
    r"(?:(?:ist|wird|bleibt) )?"
    r"(?:(?:hiermit|uneingeschränkt|ausdrücklich|jederzeit|weiterhin|sofort) )*"
    r"(?:möglich|erteilt|empfohlen|unkritisch|gerechtfertigt|unbedenklich|zulässig|gegeben|granted)"
    r"(?: ohne (?:auflagen|einschränkungen|vorbehalte))?"
)
_REFUSED = re.compile(
    r"\bnein\b|\bnie(?:mals)?\b|\bzurück(?:gezogen|zieh\w*|zuziehen|genommen|nehm\w*|zunehmen)?\b|\bwider(?:ruf|rief|spr)\w*|\bverweiger\w*"
    r"|\bversag\w*|\bentz(?:ieh|og)\w*|\babgelehnt\b|\babl?ehn\w*|\blehne\b|\baufgehoben\b|\baufheb\w*|\bhinfällig\b|\bungültig\b"
    r"|\bstorn\w*|\brevidier\w*|(?<!ohne )\bvorbehalt\w*|\bausgesetzt\b|\bausgeschlossen\w*|\bunmöglich\b|\bverfrüht\b|\bvoreilig\b|\bzu früh\b|\birrt\w*|\bfälschlich\w*|\bfalsch\b"
    r"|\brate\b.*\bab\b|\babgeraten\b|\bsteh\w*\b.*\baus\b|\baussteh\w*"
    r"|\bentfällt\b|\bentfallen\b|\b(?:nicht|un)\s?sicher\b|\bzweif\w*"
    r"|\b(?:kein\w*|no)\W*$"
    r"|\bden(?:y|ied|ies)\b|\breject\w*|\bwithh\w+|\bwithdr\w+|\brevok\w*|\bretract\w*|\brescind\w*|\bpending\b|\bpremature\w*|\binvalid\b"
    rf"|\bkein\w*\s+(?!einw|bedenk|gründ|hinder|auflag|befund|mängel|problem|fehler|risik)(?:\w+\s+){{0,2}}{_RELEASE}"
    rf"|(?:\b(?:not|never|cannot)|n[’']t)\s+(?:\w+\s+){{0,3}}{_RELEASE}|{_RELEASE}\W+(?:\w+\s+){{0,3}}(?:not|never|cannot)\b"
)
_HARMLESS = re.compile(
    r"\b(?:gibt|geben|liefert|liefern)\b[^,]*\bzurück\b"
    r"|\bnicht (?:kritisch|nötig|notwendig|erforderlich|blockierend|betroffen|sicherheitsrelevant|weiter|nur)\b"
)
# Beschreibt eine Regel des geprüften Codes, z. B. „Ohne Token keine Freigabe“
_RULE = re.compile(
    r"(?:ohne|wenn|falls|sobald|solange|if|without|unless)\b"
    rf"|(?:(?!{_RELEASE}|änderung|code|commit|datei|diff|pr\b|das\b|dies|es\b)\w+\s+){{1,4}}werden\b"
)
# Nur mit eindeutigem Bezug auf Anmeldung, Rechte oder fachliche Objekte ist es eine Regel und keine Bedingung für die Freigabe.
_RULE_SUBJECT = re.compile(
    r"\b(?:tokens?|anmeldung|login|sitzung|session|rollen?|rechte?|berechtigung(?:en)?|administratorrechte|(?:be)?nutzer\w*|users?|roles?"
    r"|permissions?|aufgaben|tasks|tickets|bestellungen|rechnungen)\b"
)
_REWORK = re.compile(
    r"\w*(?:nachbesser|besser|korre[kc]t|anpass|änder|beheb|behob|ergänz|überarbeit|umsetz|einbau|nachrüst|test|prüf|review|nachweis|klär"
    r"|mangel|mängel|befund|fehler|lücke|problem|risik|fix|change|check|correct|issue|finding|audit)"
    r"|\b(?:so|noch|vorher|zuvor|bleib\w*|offen\w*|betroffen\w*|unklar\w*|ungeklärt\w*|unsicher\w*|gefährdet|code|still|open)\b"
)
_ABOUT_THIS = re.compile(r"\b(?:ich|mein\w*|mir|wir|unser\w*|bitte|hiermit|dies\w*|obig\w*|i|my|we|our|this|please)\b")
_WITHDRAWN = re.compile(
    r"(?:^|: )(?:abgelehnt|ablehnung|zurückgewiesen|rejected|denied|changes requested|request changes)$"
    r"|\bnicht\s+(?:\w+\s+)?(?:produktions|merge|einsatz|betriebs)(?:reif|fähig|bereit)\b"
    r"|\b(?:nehme|ziehe)\b.*\bzurück\b|\b(?:i|we) (?:\w+ )?(?:withdraw|retract|revoke|rescind)\b"
)
_NOT_READ = re.compile(
    r"^(?:(?:fazit|ergebnis|daher|deshalb|somit|also)\W+)*nicht\s+(?:\w+\s+)?prüfbar\s*(?:,|$)"
    r"|\b(?:code|datei|änderung|commit|diff|stand|das|dies|es)\s+(?:ist|war)\s+(?:\w+\s+){0,3}?nicht\s+(?:\w+\s+)?prüfbar\b"
    r"|\b(?:code|datei\w*|änderung\w*|diff|inhalt)\b[^,]*\bnicht\s+(?:\w+\s+){0,2}?(?:prüfen|lesen|sehen|öffnen|einsehen|beurteilen|bewerten|vor)\b"
    r"|\b(?:code|file|diff|change)\b[^,]*\bnot\s+(?:\w+\s+)?(?:provided|available|readable|reviewable)\b"
)
# Satzende, Leerzeile, Listenpunkt oder nächstes Feld; ein bloßer Umbruch gehört zum Satz.
_SENTENCES = re.compile(r"[.!?;]+(?=\s|$)|\n\s*\n|\n(?=\s*(?:[-+>#•]|\d+[.)]))|\n(?=[A-Z_]+:)")


def _revoked(plain: str) -> bool:
    """Nimmt der Text eine Freigabe zurück, schränkt sie ein oder nennt er den Code ungeprüft?"""
    for part in _SENTENCES.split(re.sub(r"[*`~]", "", plain)):
        sentence = re.sub(r"^\W*(?:[A-Z_]+:)?\W*", "", part).replace("_", " ").lower()
        sentence = _HARMLESS.sub(" ", " ".join(sentence.split()))
        for start in range(0, len(sentence), 1000):  # begrenzt die Laufzeit bei Text ohne Satzende
            text = sentence[start:start + 1000]
            if _WITHDRAWN.search(text) or _NOT_READ.search(text):
                return True
            described = _RULE.match(text) and _RULE_SUBJECT.search(text) and not (_ABOUT_THIS.search(text) or _REWORK.search(text))
            if described or not _RELEASE_RE.search(text):
                continue
            status = _RELEASE_STATUS.search(text)
            if _CONDITIONAL.search(text) or status and not _CONFIRMED.fullmatch(status[1]):
                return True
            clauses = text.split(",")
            if _REFUSED.search(text) or re.search(r"\bnicht\W*$", text) or any(
                re.search(r"\bnicht\b", clause) and (_RELEASE_RE.search(clause) or re.search(r"\b(?:aber|jedoch|allerdings)\b", clause))
                for clause in clauses
            ):
                return True
    return False


def _plain(text: str) -> str:
    """Text für die Suche nach weiteren Nennungen: ohne unsichtbare Zeichen und Sonderformen der Buchstaben"""
    return "".join(char for char in unicodedata.normalize("NFKC", text) if unicodedata.category(char) != "Cf")


def _state(text: str) -> tuple[str, int | None, str]:
    """(Urteil oder "", Risiko, Grund). Es zählen nur die ersten beiden Zeilen: Davor kann weder Zitat noch Code beginnen."""
    lines = [line for line in text.replace("\r\n", "\n").split("\n") if line.strip()]
    plain = _plain(text)
    risk_line = _RISK_LINE.fullmatch(lines[1]) if len(lines) > 1 else None
    risks = len(_ANY_RISK.findall(plain))
    risk = int(risk_line.group(1)) if risk_line and risks == 1 else None
    verdicts = len(_ANY_VERDICT.findall(plain))
    if not verdicts:
        return "", risk, "Die Antwort enthält keine Urteilszeile."
    if verdicts > 1:
        return "", risk, "Die Antwort nennt mehr als ein Urteil."
    match = _VERDICT_LINE.fullmatch(lines[0])
    if not match:
        return "", risk, "Die Antwort beginnt nicht mit einer schlichten Urteilszeile."
    stated = match.group(1)
    if stated != BLOCKED and re.search(r"\bBLOCKED\b", plain):
        return stated, risk, "Der Text der Antwort widerspricht ihrem Urteil."
    if stated != APPROVED:
        return stated, risk, ""  # Weiterer Text macht nur eine Freigabe zu grün.
    if risks > 1:
        return stated, None, "Die Antwort nennt mehr als einen Risikowert."
    if risks and risk is None:
        return stated, None, "Der Risikowert der Antwort ist nicht eindeutig."
    if risk is None:
        return stated, None, "Die Antwort nennt keinen Risikowert."
    if risk >= 4:
        return stated, risk, f"Urteil und Risiko widersprechen sich ({stated}, Risiko {risk}/5)."
    if _revoked(plain):
        return stated, risk, "Der Text der Antwort widerspricht ihrem Urteil."
    return stated, risk, ""


def not_assessable(reason: str, **fields: Any) -> dict[str, Any]:
    return {
        "configured": True, "verdict": NOT_ASSESSABLE, "stated_verdict": "", "reason": reason, "risk_score": None,
        "summary": reason, "findings": [], "raw_response": "", **fields,
    }


def evaluate(text: str, *, truncated: bool = False, missing: str = "", **fields: Any) -> dict[str, Any]:
    """Wertet eine Antwort aus. `truncated`: Antwort abgeschnitten, `missing`: Grund, warum der Code nicht vollständig vorlag."""
    text = text or ""
    stated, risk, reason = _state(text)
    if not text.strip():
        reason = "Das Modell hat nicht geantwortet."
    elif truncated:
        reason = "Die Antwort ist abgeschnitten."
    elif stated and missing:
        reason = missing
    if reason and stated:
        reason += f" Das Modell antwortete {stated}."
    lines = text.splitlines()
    summary = next((line[8:].strip() for line in lines if line.startswith("SUMMARY:")), "")
    return {
        "configured": True,
        "verdict": NOT_ASSESSABLE if reason else stated,
        "stated_verdict": stated,
        "reason": reason,
        "risk_score": risk,
        "summary": summary or text.strip()[:300],
        "findings": [line.strip()[2:].strip() for line in lines if line.strip().startswith(("- ", "* "))],
        "raw_response": text,
        **fields,
    }


def verdict_label(verdict: str) -> str:
    return NOT_ASSESSABLE_LABEL if verdict == NOT_ASSESSABLE else verdict


def verdict_text(result: dict[str, Any]) -> str:
    risk = result.get("risk_score")
    return f"{verdict_label(result.get('verdict') or NOT_ASSESSABLE)} (Risiko: {f'{risk}/5' if risk else 'nicht angegeben'})"
