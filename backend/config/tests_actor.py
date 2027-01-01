"""TW-796: Verlauf und Protokoll nennen die angemeldete Person, nie einen frei gesetzten Header."""
import ast
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.ai_assistant.models import AgentSkill, AutomationRun, BrainstormSession
from apps.collaboration.models import Comment, UserProfile, Whiteboard
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.projects.models_applications import Application
from apps.system_settings.models import WorkerCommandAuditLog
from apps.tasks.models import Task
from config import write_protection
from config.actor import MAX_ACTOR_LENGTH, actor_identity, actor_name, is_same_person, person_name

BACKEND = Path(__file__).resolve().parent.parent
PASSWORD = "-".join(("sicheres", "passwort"))
SPOOFED = {"X-KIKokon-User": "fremde-person", "X-KIKokon-Role": "ADMIN"}


def _request(username="", via="", token_name=""):
    return SimpleNamespace(tw_username=username, tw_authenticated=via, tw_token_name=token_name)


class ActorNameTests(SimpleTestCase):
    def test_only_tokens_get_a_suffix(self):
        self.assertEqual(actor_name(_request("anna", "session")), "anna")
        self.assertEqual(actor_name(_request("anna", "proxy")), "anna")
        self.assertEqual(actor_name(_request("anna")), "anna")
        self.assertEqual(actor_name(_request("anna", "token", "CI")), "anna (API-Token „CI“)")
        self.assertEqual(actor_name(_request("CI", "token", "CI")), "CI (API-Token)")
        self.assertEqual(actor_name(_request("api-token", "token")), "api-token (API-Token)")
        self.assertEqual(actor_identity(_request("anna", "token", "CI")), "anna")

    def test_request_without_sign_in_has_no_actor(self):
        bare = SimpleNamespace(headers=SPOOFED)
        self.assertEqual((actor_name(bare), actor_identity(bare)), ("", ""))

    def test_long_names_keep_the_suffix_and_stay_the_same_person(self):
        long_name = "a" * 150
        name = actor_name(_request(long_name, "token", "t" * 80))
        self.assertEqual(len(name), MAX_ACTOR_LENGTH)
        self.assertTrue(name.endswith("“)"))
        self.assertTrue(is_same_person(name, long_name))

    def test_token_and_owner_are_the_same_person(self):
        self.assertEqual(person_name("anna (API-Token „CI“)"), "anna")
        self.assertTrue(is_same_person("anna (API-Token „CI“)", " Anna "))
        self.assertTrue(is_same_person("anna (API-Token „CI“)", "anna (API-Token „x“) (API-Token „y“)"))
        self.assertFalse(is_same_person("anna", "annabell"))
        self.assertFalse(is_same_person("", ""))


# --- Sperre gegen neue direkte Zugriffe ---------------------------------------------------------------------------

# Nur hier darf ein Benutzer- oder Rollen-Header gelesen werden.
IDENTITY_HEADER_READERS = {"config/auth.py"}
# Zugriffe mit einem Namen, der erst zur Laufzeit feststeht, oder auf alle Header zugleich.
DYNAMIC_HEADER_READERS = {
    "config/auth.py": "liest auch die Header des Anmelde-Proxys",
    "config/legacy_names.py": "request_header selbst; jeder Aufruf davon wird hier geprüft",
    "config/write_protection.py": "prüft für die Ersteinrichtung nur die Absenderadresse",
    "apps/servicedesk/router.py": "Webhook gibt alle Header an den Ticket-Adapter, geschützt durch das Webhook-Secret",
}
# Nur hier wird der festgestellte Name direkt gelesen; sonst fehlte der Zusatz für Tokens.
USERNAME_READERS = {"config/auth.py", "config/actor.py"}


def _is_identity_header(text: str) -> bool:
    name = text.strip().lower().replace("_", "-").removeprefix("http-")
    return name in {"x-kikokon-user", "x-kikokon-role", "x-forwarded-user", "remote-user", "x-remote-user"}


def _is_header_map(node) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in {"headers", "META"} and "request" in ast.unparse(node.value).lower()


def find_header_reads(source: str) -> dict:
    """Fundstellen je Art. Dokumentation und Kommentare zählen nicht."""
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    found = {"identity": [], "dynamic": [], "username": []}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _is_identity_header(node.value) and not isinstance(parents.get(node), ast.Expr):
                found["identity"].append(node.lineno)
            if node.value.strip().lower() == "x-kikokon-":
                found["dynamic"].append(node.lineno)
            if node.value == "tw_username":
                found["username"].append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == "tw_username" and isinstance(node.ctx, ast.Load):
            found["username"].append(node.lineno)
        elif isinstance(node, (ast.Name, ast.Attribute)) and "HEADER_PREFIX" in (getattr(node, "id", ""), getattr(node, "attr", "")):
            found["dynamic"].append(node.lineno)
        elif isinstance(node, ast.Call) and "request_header" in (getattr(node.func, "id", ""), getattr(node.func, "attr", "")):
            name = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "name"), None)
            if isinstance(name, ast.Constant):
                if str(name.value).strip().lower() in {"user", "role"}:
                    found["identity"].append(node.lineno)
            elif not (isinstance(name, ast.Name) and name.id == "AI_TOKEN_HEADER_NAME"):
                found["dynamic"].append(node.lineno)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "getattr" and len(node.args) > 1:
            attribute = node.args[1].value if isinstance(node.args[1], ast.Constant) else ""
            if attribute in ("headers", "META") and "request" in ast.unparse(node.args[0]).lower():
                found["dynamic"].append(node.lineno)
        if _is_header_map(node):
            parent = parents.get(node)
            key = None
            if isinstance(parent, ast.Subscript) and parent.value is node:
                key = parent.slice
            elif isinstance(parent, ast.Attribute) and parent.attr == "get" and isinstance(parents.get(parent), ast.Call):
                args = parents[parent].args
                key = args[0] if args else None
            elif isinstance(parent, ast.Compare) and node in parent.comparators:
                key = parent.left
            if not isinstance(key, ast.Constant):
                found["dynamic"].append(node.lineno)
    return found


def _backend_sources():
    for folder in ("apps", "config"):
        for path in sorted((BACKEND / folder).rglob("*.py")):
            relative = path.relative_to(BACKEND).as_posix()
            if path.name.startswith(("tests", "test_")) or "/tests/" in relative or "/migrations/" in relative:
                continue
            yield relative, path.read_text(encoding="utf-8-sig")


class HeaderGuardTests(SimpleTestCase):
    maxDiff = None

    def _files(self, kind):
        return {
            f"{path}:{line}": path for path, source in _backend_sources() for line in find_header_reads(source)[kind]
        }

    def test_scan_covers_the_backend(self):
        paths = {path for path, _ in _backend_sources()}
        self.assertGreater(len(paths), 150)
        self.assertLessEqual(IDENTITY_HEADER_READERS | set(DYNAMIC_HEADER_READERS) | USERNAME_READERS, paths)

    def test_only_sign_in_reads_user_and_role_headers(self):
        hits = [place for place, path in self._files("identity").items() if path not in IDENTITY_HEADER_READERS]
        self.assertEqual(hits, [], "Den Handelnden liefert config.actor.actor_name(request), nie der Header.")

    def test_no_header_access_with_a_computed_name(self):
        hits = [place for place, path in self._files("dynamic").items() if path not in DYNAMIC_HEADER_READERS]
        self.assertEqual(hits, [], "Header nur mit festem Namen lesen oder die Ausnahme hier begründen.")

    def test_username_is_read_through_the_shared_functions(self):
        hits = [place for place, path in self._files("username").items() if path not in USERNAME_READERS]
        self.assertEqual(hits, [], "actor_name (Verlauf) oder actor_identity (Rechte, Zuordnung) verwenden.")

    def test_guard_recognises_the_usual_ways(self):
        for source in (
            'request_header(request, "User")',
            'legacy_names.request_header(request, name="Role")',
            'request.headers.get("X-KIKokon-User", "")',
            'request.headers["x-kikokon-user"]',
            'request.META.get("HTTP_X_KIKOKON_USER")',
            'self.request.META["HTTP_X_FORWARDED_USER"]',
            'NAME = "X-KIKokon-User"',
        ):
            with self.subTest(source=source):
                self.assertTrue(find_header_reads(source)["identity"])
        for source in (
            "request_header(request, name)",
            "request.headers.get(name)",
            "dict(request.headers)",
            "headers = request.headers",
            "for key in request.META: pass",
            'HEADER_PREFIX + "User"',
            'f"X-KIKokon-{name}"',
            'getattr(request, "headers", {})',
        ):
            with self.subTest(source=source):
                self.assertTrue(find_header_reads(source)["dynamic"])
        self.assertTrue(find_header_reads('getattr(request, "tw_username", "")')["username"])
        self.assertTrue(find_header_reads("request.tw_username")["username"])
        harmless = '"""Liest X-KIKokon-User nicht."""\nrequest.headers.get("Referer")\nrequest_header(request, "Setup-Code")'
        self.assertEqual(find_header_reads(harmless), {"identity": [], "dynamic": [], "username": []})


# --- Verhalten an den Endpunkten ----------------------------------------------------------------------------------


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class ActorEndpointTests(TestCase):
    def setUp(self):
        user = User.objects.create_user("anna", password=PASSWORD)
        UserProfile.objects.create(user=user, display_name="Anna Test", role="ADMIN")
        self.project = Project.objects.create(name="Testprojekt", repo_path="/srv/repo-test")
        self.app = Application.objects.create(name="Testanwendung")
        self.thread = ProjectThread.objects.create(project=self.project, title="Freigaben", phase="ARCH_APPROVAL")
        self.task = Task.objects.create(project=self.project, title="Testtask", status="TODO")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Erstes")
        self.app_release = ProjectRelease.objects.create(
            application=self.app, version="1.0.0", title="Erstes der Anwendung"
        )

    def _protection(self, enabled):
        self.addCleanup(patch.stopall)
        patch("config.write_protection.is_enabled", return_value=enabled).start()
        patch("config.write_protection.is_setup_required", return_value=False).start()

    def _open_operation(self):
        self._protection(False)
        return Client(headers=SPOOFED)

    def _session(self):
        self._protection(True)
        client = Client(headers=SPOOFED)
        res = self._send(client, "/api/v1/auth/login", {"username": "anna", "password": PASSWORD})
        self.assertEqual(res.status_code, 200, res.content)
        return client

    def _token(self, name="CI", created_by="anna", role="ADMIN"):
        token = write_protection.create_token(name, created_by=created_by, role=role)["token"]
        return Client(headers={**SPOOFED, "Authorization": f"Bearer {token}"})

    def _send(self, client, path, body=None, method="post"):
        return getattr(client, method)(
            path, data=json.dumps(body or {}), content_type="application/json", headers={"Origin": "http://testserver"}
        )

    # Endpunkte, die den Namen an einen Dienst weitergeben: (Pfad, Daten, Dienst, Stelle des Namens)
    def _delegating(self):
        project, task = f"/api/v1/projects/{self.project.id}", f"/api/v1/tasks/{self.task.id}"
        rel, app_rel = f"{project}/releases/{self.release.id}", (
            f"/api/v1/projects/applications/{self.app.id}/releases/{self.app_release.id}"
        )
        urgent = {"task_id": str(self.task.id), "action": "ADVANCE"}
        return [
            (f"{rel}/diagram-suggestion", {}, "apps.projects.diagram_suggestion.start", 2),
            (f"{rel}/rollback", {}, "apps.projects.services_rollback.perform", "actor"),
            (f"{rel}/urgent", urgent, "apps.projects.services_release_urgent.apply", "actor"),
            (f"{project}/hotfix-release", {}, "apps.projects.services_hotfix.create_hotfix_release", "actor"),
            (f"{app_rel}/diagram-suggestion", {}, "apps.projects.diagram_suggestion.start", 2),
            (f"{app_rel}/urgent", urgent, "apps.projects.services_release_urgent.apply", "actor"),
            (f"/api/v1/roadmap/task/{self.task.id}/suggestion", {}, "apps.projects.roadmap.start_suggestion", 1),
            ("/api/v1/roadmap/draft/pull-request", {"project_id": str(self.project.id)},
             "apps.projects.roadmap_draft.propose_pull_request", "actor"),
            (f"{task}/overlap/analyze", {}, "apps.tasks.overlap.start_analysis", "actor"),
            (f"{task}/overlap/decision", {"action": "PARALLEL", "reason": "Test"}, "apps.tasks.overlap.decide", "actor"),
            ("/api/v1/grooming/sessions", {"project_id": str(self.project.id)}, "apps.tasks.grooming.create_session", "actor"),
            (f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge", {},
             "apps.ai_assistant.router.merge_approved_pull_request", "actor"),
            (f"/api/v1/ai/worker/worktree/{self.task.id}/verify", {}, "apps.ai_assistant.verify_runs.start", "actor"),
        ]

    def _assert_delegated(self, client, expected):
        class Stop(Exception):
            """Der Dienst selbst ist hier nicht Gegenstand."""

        client.raise_request_exception = False
        context = patch("apps.ai_assistant.router._verify_context", return_value=(self.task, "abc", {"state": "none"}))
        with context, patch("apps.tasks.overlap.resolve_analysis_profile", return_value="worker-test"):
            for path, body, target, place in self._delegating():
                with self.subTest(path=path), patch(target, side_effect=Stop) as service:
                    self._send(client, path, body)
                    self.assertTrue(service.called, f"{target} wurde nicht aufgerufen")
                    args, kwargs = service.call_args
                    self.assertEqual(kwargs[place] if isinstance(place, str) else args[place], expected)

    def test_services_receive_the_signed_in_user(self):
        self._assert_delegated(self._session(), "anna")

    def test_services_receive_the_token_name(self):
        self._assert_delegated(self._token(), "anna (API-Token „CI“)")

    def test_services_receive_the_comfort_header_in_open_operation(self):
        self._assert_delegated(self._open_operation(), "fremde-person")

    def _write_history(self, client):
        """Schreibt über verschiedene Router echte Einträge und liefert die gespeicherten Namen."""
        steps = (
            ("/api/v1/skills", {"id": "test-skill", "name": "Testskill", "instruction": "Prüfe die Änderung sorgfältig. " * 5}),
            ("/api/v1/brainstorm/sessions", {"project_id": str(self.project.id), "title": "Ideen"}),
            ("/api/v1/whiteboards", {"project_id": str(self.project.id), "title": "Skizze"}),
            (f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture?username=Fremde", {}),
        )
        for path, body in steps:
            res = self._send(client, path, body)
            self.assertIn(res.status_code, (200, 201), (path, res.content))
        with TemporaryDirectory() as folder, override_settings(DATA_DIR=Path(folder)):
            protocol = self._send(
                client, f"/api/v1/compliance/threads/{self.thread.id}/acceptance-protocol?tester_name=Fremde"
            ).json()
        res = self._send(
            client, f"/api/v1/projects/{self.project.id}/releases/{self.release.id}", {"release_notes_user": "Neu"}, "put"
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.thread.refresh_from_db()
        self.release.refresh_from_db()
        board = Whiteboard.objects.get()
        return {
            AgentSkill.objects.get(skill_id="test-skill").updated_by,
            BrainstormSession.objects.get().created_by,
            board.created_by,
            board.updated_by,
            self.thread.arch_approved_by,
            protocol["tested_by"],
            self.release.release_notes_updated_by,
        }

    def test_history_names_the_signed_in_user(self):
        self.assertEqual(self._write_history(self._session()), {"anna"})

    def test_history_shows_token_actions(self):
        self.assertEqual(self._write_history(self._token()), {"anna (API-Token „CI“)"})

    def test_open_operation_keeps_the_comfort_header(self):
        self.assertEqual(self._write_history(self._open_operation()), {"fremde-person"})

    def test_token_value_never_reaches_the_history(self):
        secret = write_protection.create_token("Skript", role="ADMIN")["token"]
        client = Client(headers={"Authorization": f"Bearer {secret}"})
        names = self._write_history(client)
        self.assertEqual(names, {"Skript (API-Token)"})
        with override_settings(KIKOKON_API_TOKEN="fester-wert", KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="bot"):
            fixed = Client(headers={**SPOOFED, "Authorization": "Bearer fester-wert"})
            self._send(fixed, "/api/v1/whiteboards", {"project_id": str(self.project.id), "title": "Zweite"})
        self.assertEqual(Whiteboard.objects.get(title="Zweite").created_by, "bot (API-Token)")

    def test_worker_command_audit_names_the_token(self):
        res = self._send(
            self._token(), f"/api/v1/projects/{self.project.id}", {"name": "Testprojekt", "verify_commands": "python manage.py check"}, "put"
        )
        self.assertEqual(res.status_code, 200, res.content)
        entry = WorkerCommandAuditLog.objects.get()
        self.assertEqual((entry.actor, entry.auth_via), ("anna (API-Token „CI“)", "token"))

    # -- Rechte und Zuordnung ------------------------------------------------------------------------------------

    def _approve_code(self, client, query=""):
        return self._send(client, f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-code{query}")

    def _approve_architecture(self, client):
        res = self._send(client, f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture")
        self.assertEqual(res.status_code, 200, res.content)

    def test_four_eyes_treats_person_and_token_as_one(self):
        token = self._token()
        session = self._session()
        for first, second in ((token, session), (session, token), (token, self._token("Zweites"))):
            ProjectThread.objects.filter(pk=self.thread.pk).update(phase="ARCH_APPROVAL")
            self._approve_architecture(first)
            for query in ("", "?username=Fremde"):
                self.assertEqual(self._approve_code(second, query).status_code, 400)
            res = self._send(second, "/api/v1/collaboration/inbox/transition", {
                "item_id": f"code-{self.thread.id}", "action": "APPROVE", "target_status": "DONE",
            })
            self.assertIn(res.status_code, (400, 403), res.content)
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.peer_reviewed_by, "")

    def test_code_review_names_the_signed_in_user_not_the_parameter(self):
        ProjectThread.objects.filter(pk=self.thread.pk).update(
            phase="PEER_REVIEW", arch_approved_by="berta", arch_approved_at="2026-01-01T00:00:00Z"
        )
        self.assertEqual(self._approve_code(self._session(), "?username=Fremde").status_code, 200)
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.peer_reviewed_by, "anna")

    def test_comments_by_token_are_marked_and_stay_editable(self):
        token = self._token()
        res = self._send(token, "/api/v1/collaboration/comments", {"task_id": str(self.task.id), "content": "Notiz"})
        self.assertEqual(res.status_code, 200, res.content)
        comment = Comment.objects.get()
        self.assertEqual((comment.author_name, comment.author_authenticated), ("anna (API-Token „CI“)", False))
        old = Comment.objects.create(task=self.task, author_name="anna", content="Vor der Umstellung")
        own = Comment.objects.create(task=self.task, author_name="anna", author_authenticated=True, content="Persönlich")
        session, other = self._session(), self._token("Fremd", created_by="berta")

        def edit(client, target):
            return self._send(client, f"/api/v1/collaboration/comments/{target.id}", {"content": "Neu"}, "patch").status_code

        self.assertEqual([edit(c, t) for c in (token, session) for t in (comment, old)], [200] * 4)
        self.assertEqual([edit(session, own), edit(token, own)], [200, 403])
        self.assertEqual([edit(other, t) for t in (comment, old, own)], [403] * 3)

    def test_created_tokens_and_assignment_keep_the_plain_username(self):
        session = self._session()
        res = self._send(session, "/api/v1/auth/tokens", {"name": "Neu", "role": "DEVELOPER"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["created_by"], "anna")

    def test_run_filter_finds_person_and_tokens(self):
        for name in ("anna", "anna (API-Token „CI“)", "annabell"):
            task = Task.objects.create(project=self.project, title=name)
            AutomationRun.objects.create(task=task, triggered_by=name)
        res = self._token().get("/api/v1/automation/overview?state=ALL&triggered_by=Anna")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual({r["triggered_by"] for r in res.json()["items"]}, {"anna", "anna (API-Token „CI“)"})
