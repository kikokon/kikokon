"""Zugang zum Git-Server. Aufrufer nutzen `git_server()` und wissen nicht, welcher Server eingestellt ist."""
from .errors import GitServerConflict, GitServerError, GitServerUnavailable, GitServerUnsupported

__all__ = [
    "GitServerConflict", "GitServerError", "GitServerUnavailable", "GitServerUnsupported", "check_state", "git_server", "server_name",
]


def git_server():
    """Adapter zur Einstellung GIT_SERVER. GitServerError nennt den Grund, wenn sie nicht nutzbar ist."""
    from .config import FORGEJO, GITHUB, git_server_config

    config = git_server_config()
    if config.server == GITHUB and not config.error:
        from .github import GitHubServer

        return GitHubServer()
    # Ohne Token lassen sich öffentliche Forgejo-Repos lesen. Alles andere meldet das fehlende Token selbst.
    if config.server != FORGEJO or (config.blocking_error and not config.token_missing):
        raise GitServerError(config.error)
    from .forgejo import ForgejoServer

    return ForgejoServer()


def server_name() -> str:
    """Name des eingestellten Git-Servers für Meldungen."""
    from .config import GITHUB, git_server_config

    return "GitHub" if git_server_config().server == GITHUB else "Forgejo"


def check_state(task, sha: str, **options) -> dict:
    """Prüfstatus zu einem Commit. Lässt er sich nicht lesen, ist er `unknown` mit Grund und nie grün."""
    from .shared import empty_check_state

    try:
        return git_server().get_check_state(task, sha, **options)
    except GitServerError as exc:
        state = empty_check_state("unknown", str(exc), sha)
        return {**state, "unsupported": True} if isinstance(exc, GitServerUnsupported) else state
