"""Fehler des Git-Servers, unabhängig davon, welcher Server eingestellt ist."""

# Ohne die Adresse selbst: Sie könnte Zugangsdaten enthalten.
WRONG_ADDRESS = "Die Adresse passt nicht zum eingestellten Git-Server. Nötig ist die Webadresse eines Repos auf diesem Server."


class GitServerError(ValueError):
    """Der Git-Server ist falsch eingestellt, nicht erreichbar oder lehnt eine Anfrage ab."""


class GitServerUnavailable(GitServerError):
    """Der Git-Server antwortet nicht. Weitere Anfragen im selben Ablauf lohnen sich nicht."""


class GitServerConflict(GitServerError):
    """Der Stand des PRs oder die Merge-Bedingungen haben sich geändert."""


class InvalidIssueTaskKind(GitServerError):
    """Ein zu importierendes Issue enthält eine ungültige Task-Art."""


class GitServerUnsupported(GitServerError):
    """Der eingestellte Git-Server bietet diese Funktion nicht."""
