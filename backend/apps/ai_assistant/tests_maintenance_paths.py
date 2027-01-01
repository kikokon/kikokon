"""Wächter zur Wartung (TW-826): Jeder schreibende Aufruf nach außen ist geschützt oder bewusst ausgenommen.

Schlägt der Test bei einem neuen Aufruf fehl: Sendet er Arbeit an einen Worker oder ein Modell, gehört er hinter
`maintenance.work`, `maintenance.guarded` oder `WorkerService._request`. Sonst hier mit Grund eintragen.
"""
import ast
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

WRITING = {"post", "put", "patch", "delete", "request", "Session"}
AI, WORKER = "apps/ai_assistant/", "apps/projects/"
GUARDED_CALLS = {  # Der Dekorator steht an der Funktion selbst
    AI + "claude_service.py:ClaudeAuditService.audit_changes",
    AI + "gemini_service.py:GeminiAuditService.audit_changes",
    AI + "litellm_service.py:LiteLLMService.chat_completion",
    AI + "litellm_service.py:LiteLLMService.chat_completion_meta",
    AI + "services.py:OllamaService.execute_prompt",
}
# Schutz an anderer Stelle, mit eigenem Test in tests_maintenance*.py
GUARDED_BY_CALLER = {
    WORKER + "handbook_pr.py:_worker_call": "nur aus propose_handbook",
    "apps/git_server/forgejo/pulls.py:_merge_pr": "nur aus merge_pr",
}
READS_ONLY = {  # Liest auf dem Worker im Repo, beginnt dort keine Arbeit
    AI + "repo_context.py:build_concept_repo_context", AI + "repo_context.py:build_concept_repo_context.read_tree",
    WORKER + "code_map.py:_scan_via_worker", "apps/tasks/overlap.py:_call_worker_changes_since",
}
DEPLOYS = {  # Eine Person rollt aus oder zurück. Das zählt als offene Arbeit. Automatisches ruht, siehe dummy_stage.
    "apps/cicd/services.py:deploy_staging_on_worker", "apps/cicd/services.py:promote_staging_on_worker",
    "apps/cicd/services.py:trigger_deploy._call", WORKER + "services_apex.py:_worker_post",
    WORKER + "services_container.py:_worker_post", WORKER + "services_release_deploy.py:_trigger_and_confirm",
    WORKER + "services_worker_release.py:request_worker_update",
}
NO_WORKER = {  # Forgejo ohne Merge, Benachrichtigungen
    "apps/notifications/webhook.py:_session", "apps/notifications/webpush.py:_session._NoRedirectSession",
    "apps/git_server/forgejo/projects.py:_find_milestone", "apps/git_server/forgejo/projects.py:_upsert_wiki_page",
    "apps/git_server/forgejo/projects.py:sync_release_milestone_to_forgejo",
    "apps/git_server/forgejo/projects.py:sync_release_to_forgejo_releases",
    "apps/git_server/forgejo/pulls.py:close_task_issue", "apps/git_server/forgejo/pulls.py:create_or_update_pr",
    "apps/git_server/forgejo/pulls.py:dispatch_repo_workflow", "apps/git_server/forgejo/pulls.py:sync_task_to_forgejo",
}


def _calls():
    """Fundstellen als `Pfad:Klasse.Funktion`, dazu die Namen der Dekoratoren der umgebenden Funktionen."""
    found = {}

    safe = set()  # Argument von WorkerService._request: Dort sitzt die Sperre.

    def visit(node, path, names, decorators):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_request" and node.args:
            safe.add(id(node.args[0]))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [*names, node.name]
            decorators = decorators | {ast.unparse(item) for item in node.decorator_list}
        if (
            isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "requests"
            and node.attr in WRITING and id(node) not in safe
        ):
            found.setdefault(f"{path}:{'.'.join(names)}", set()).update(decorators)
        for child in ast.iter_child_nodes(node):
            visit(child, path, names, decorators)

    base = Path(settings.BASE_DIR)
    for folder in ("apps", "config"):
        for file in sorted((base / folder).rglob("*.py")):
            if not file.name.startswith("test") and "migrations" not in file.parts:
                visit(ast.parse(file.read_text(encoding="utf-8")), file.relative_to(base).as_posix(), [], frozenset())
    return found


class OutgoingCallTests(SimpleTestCase):
    maxDiff = None

    def test_every_writing_call_is_guarded_or_listed(self):
        listed = [*GUARDED_CALLS, *GUARDED_BY_CALLER, *READS_ONLY, *DEPLOYS, *NO_WORKER]
        self.assertEqual(sorted(_calls()), sorted(listed))

    def test_guarded_calls_carry_the_decorator(self):
        calls = _calls()
        for key in sorted(GUARDED_CALLS):
            with self.subTest(key):
                self.assertTrue(any(name.startswith("maintenance.guarded(") for name in calls[key]))

    def test_handbook_is_guarded_although_the_git_server_sends_the_request(self):
        tree = ast.parse((Path(settings.BASE_DIR) / "apps/projects/handbook_pr.py").read_text(encoding="utf-8"))
        function = next(item for item in tree.body if getattr(item, "name", "") == "propose_handbook")
        self.assertTrue(any(ast.unparse(item).startswith("maintenance.guarded(") for item in function.decorator_list))

    def test_worker_requests_pass_the_single_gate(self):
        """`_send` umgeht die Sperre und gehört nur `_request`. Eigene Sitzungen oder Bibliotheken gibt es nicht."""
        source = {
            file: file.read_text(encoding="utf-8")
            for file in (Path(settings.BASE_DIR) / "apps").rglob("*.py") if not file.name.startswith("test")
        }
        senders = [file.name for file, text in source.items() for _ in range(text.count("._send("))]
        self.assertEqual(senders, ["worker_service.py"] * 2)
        for word in ("import httpx", "import aiohttp", "http.client", "import openai", "import anthropic", "import litellm"):
            self.assertEqual([file.name for file, text in source.items() if word in text], [], word)
