"""TW-819: Ein Lauf geht nur an einen Worker, auf dem der gewählte Agent installiert ist."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.projects import services_planning_ai
from apps.projects.models import Project, ProjectThread, ReleasePlanningSession
from apps.system_settings.models import SystemSettings
from apps.tasks import grooming
from apps.tasks.models import BacklogGroomingSession, Task

from . import automation_overview, code_audit, router, worker_queue, worker_scaling, worker_selection
from .models import AgentExecutionRun, TaskWorkerBinding, Worker, WorkerQueueEntry
from .models_workers import WorkerDirectRun
from .repo_context import build_concept_repo_context
from .sandbox_service import TaskWorktreeService
from .tests_worker_operating_state import ADDRESS_A, ADDRESS_B, ASSIGNED, OFF, WAITING, StateSetup
from .worker_service import WorkerService

ADDRESS_C = "https://c.example.org"
# Wie worker/src/http.rs und scripts/imac-worker/imac-worker-agent.py. Der Python-Worker nennt OpenCode nicht.
RUST = {"claude_installed": True, "codex_installed": False, "agy_installed": False, "gemini_installed": False,
        "opencode_installed": True}
PYTHON = {"claude_installed": True, "codex_installed": True, "agy_installed": True, "gemini_installed": False}
RUST_CAPABILITIES = ["jobs", "verify", "opencode", "claude"]
PROFILES = [
    {"id": "eigenes-codex", "name": "Codex gründlich", "kind": "CLI", "adapter": "codex", "enabled": True},
    {"id": "eigenes-claude", "name": "Claude", "kind": "CLI", "adapter": "claude", "enabled": True},
    {"id": "eigenes-opencode", "name": "OpenCode", "kind": "CLI", "adapter": "opencode", "enabled": True},
    {"id": "gateway", "name": "Gateway", "kind": "GATEWAY", "adapter": "litellm", "enabled": True},
]
for profile in PROFILES:
    profile["purposes"] = ["CUSTOM", "ANALYSIS"]


def reply(capabilities, installed):
    return Mock(status_code=200, json=Mock(side_effect=lambda: {
        "is_awake": True, "host": "", "mac": "", "agent_version": "1", "capabilities": capabilities, **installed,
    }))


class AgentSetup(StateSetup):
    """A ist der Rust-Worker und steht vorn, B der Python-Worker. Beide haben ihren Status gemeldet."""

    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(
            CLI_WORKER_ENABLED=True, WOL_ENABLED=True, WORKER_ALLOWED_URLS=[ADDRESS_A, ADDRESS_B, ADDRESS_C],
        ))
        SystemSettings.get_solo()
        SystemSettings.objects.filter(pk=1).update(ai_worker_profiles=PROFILES, ai_worker_routes={"CUSTOM": "eigenes-codex"})
        self.b = self.worker("B", ADDRESS_B, repo_root="/srv/repos")
        self.answers = {ADDRESS_A: reply(RUST_CAPABILITIES, RUST), ADDRESS_B: reply(["jobs", "verify"], PYTHON)}
        self.get.side_effect = lambda url, **_: self.answers[url.removesuffix("/status")]
        self.report()

    def report(self):
        for worker in Worker.objects.all():
            WorkerService(worker).get_status()
        self.a.refresh_from_db()
        if Worker.objects.filter(pk=self.b.pk).exists():
            self.b.refresh_from_db()

    def without_codex(self):
        self.answers[ADDRESS_B] = reply(["jobs", "verify"], {**PYTHON, "codex_installed": False})
        self.report()

    def start(self, cli="codex", **options):
        run = self.enqueue(cli=cli, **options)
        run.refresh_from_db()
        return run

    def project_task(self, *workers):
        project = Project.objects.create(name="P")
        project.workers.set(workers)
        return Task.objects.create(title="T", project=project, status="IN_PROGRESS")

    def reason(self, run):
        view = next(item for item in automation_overview.queue_view()["waiting"] if item["id"] == run.pk)
        run.refresh_from_db()
        self.assertEqual(run.summary, view["wait_reason"])
        return run.summary


class QueueTests(AgentSetup, TestCase):
    def test_codex_goes_only_to_the_worker_that_has_it(self):
        for cli in ("codex", "eigenes-codex", "default"):
            with self.subTest(cli=cli):
                run = self.start(cli)
                self.assertEqual(run.worker_id, self.b.pk)
                waiting = self.start(cli)
                self.assertEqual((self.entry(waiting).state, waiting.worker_id), (WAITING, None), "B ist belegt, A frei.")
                AgentExecutionRun.objects.all().delete()

    def test_antigravity_alias_goes_only_to_the_worker_that_has_it(self):
        SystemSettings.objects.filter(pk=1).update(ai_worker_profiles=[])
        for cli in ("agy", "antigravity"):
            with self.subTest(cli=cli):
                self.assertEqual(self.start(cli).worker_id, self.b.pk)
                AgentExecutionRun.objects.all().delete()

    def test_claude_uses_every_worker_that_has_it(self):
        self.assertEqual([self.start("claude").worker_id for _ in range(2)], [self.a.pk, self.b.pk])

    def test_opencode_still_needs_its_capability(self):
        Worker.objects.filter(pk=self.b.pk).update(position=0)
        self.assertEqual(self.start("opencode").worker_id, self.a.pk)

    def test_sleeping_worker_with_the_agent_is_assigned_for_waking(self):
        Worker.objects.filter(pk=self.b.pk).update(reachable=False)
        run = self.start()
        self.assertEqual((run.worker_id, self.entry(run).state), (self.b.pk, ASSIGNED))

    def test_without_the_agent_the_run_names_agent_and_remedy(self):
        self.without_codex()
        run = self.start()
        reason = self.reason(run)
        self.assertIn("Kein Worker hat Codex CLI", reason)
        self.assertIn("installieren", reason)
        self.assertIn("anderes Worker-Profil", reason)
        SystemSettings.objects.filter(pk=1).update(ai_worker_profiles=PROFILES)
        self.answers[ADDRESS_A] = reply(["jobs"], {**RUST, "opencode_installed": False})
        self.report()
        self.assertIn("Kein Worker hat OpenCode CLI", self.reason(self.start("opencode")))

    def test_run_ends_with_the_reason_instead_of_waiting_forever(self):
        self.without_codex()
        bound = self.start(task=self.task(self.a), read_only_refinement=True)
        free = self.start()
        late = timezone.now() - timedelta(minutes=router.CLI_QUEUE_MAX_WAIT_MINUTES + 1)
        for run in (bound, free):
            # Auch ein am Worker abgewiesener Lauf wartet nicht endlos.
            AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={"capability_wait": True})
        WorkerQueueEntry.objects.update(arrived_at=late)
        AgentExecutionRun.objects.update(poll_heartbeat_at=timezone.now())
        worker_queue.dispatch()
        for run in (bound, free):
            run.refresh_from_db()
            self.assertEqual(run.status, "FAILED")
            self.assertIn("Codex CLI", run.summary)
        self.assertFalse(WorkerQueueEntry.objects.exists())

    def test_run_ends_when_no_worker_has_agent_and_capability_together(self):
        self.answers[ADDRESS_A] = reply(["jobs", "read_only", "check_checkout"], RUST)
        self.report()
        task = self.project_task()
        Task.objects.filter(pk=task.pk).update(task_kind="PRUEFUNG")
        task.refresh_from_db()
        run = self.start(task=task)
        self.assertEqual(self.entry(run).state, WAITING)
        self.assertIn("Kein Worker hat Codex CLI und zugleich die Fähigkeit check_checkout, read_only", self.reason(run))
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            resume_context={"capability_wait": True}, poll_heartbeat_at=timezone.now(),
        )
        WorkerQueueEntry.objects.update(
            arrived_at=timezone.now() - timedelta(minutes=router.CLI_QUEUE_MAX_WAIT_MINUTES + 1),
        )
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertIn("read_only", run.summary)

    def test_run_starts_once_the_agent_is_installed(self):
        self.without_codex()
        run = self.start()
        self.answers[ADDRESS_B] = reply(["jobs", "verify"], PYTHON)
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.b.pk)

    def test_project_on_the_wrong_worker_names_it_and_never_moves(self):
        run = self.start(task=self.project_task(self.a))
        self.assertEqual((run.worker_id, self.entry(run).state), (None, WAITING))
        reason = self.reason(run)
        self.assertIn("nur A zugeordnet", reason)
        self.assertIn("Codex CLI", reason)

    def test_bound_run_names_its_worker(self):
        run = self.start(task=self.task(self.a), read_only_refinement=True)
        self.assertEqual(self.entry(run).state, WAITING)
        self.assertIn("Der gebundene Worker A hat Codex CLI nicht", self.reason(run))

    def test_older_or_never_checked_worker_is_used_as_before(self):
        self.answers[ADDRESS_A] = reply(["jobs"], {})
        self.report()
        self.assertEqual(self.start().worker_id, self.a.pk)
        AgentExecutionRun.objects.all().delete()
        Worker.objects.filter(pk=self.a.pk).delete()
        fresh = self.worker("C", ADDRESS_A, position=0, status_checked_at=None)
        self.assertEqual(self.start().worker_id, fresh.pk)

    def test_single_worker_is_used_as_before(self):
        self.b.delete()
        self.assertEqual(self.start().worker_id, self.a.pk)

    def test_sync_is_not_held_because_git_alone_may_be_enough(self):
        run = self.start(task=self.task(self.a), sync_base="main")
        self.assertEqual((run.worker_id, self.entry(run).state), (self.a.pk, ASSIGNED))

    def test_verify_run_needs_no_agent(self):
        self.assertEqual(worker_selection.required_agent("verify"), "")
        self.assertEqual(worker_selection.required_agent("gateway"), "")

    def test_current_status_counts_before_the_start(self):
        Worker.objects.filter(pk=self.a.pk).update(agents={})
        run = self.start()
        self.assertEqual(run.worker_id, self.a.pk)
        self.assertIsNone(worker_queue.ready_for_start(run, WorkerService(self.a)))
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.b.pk)


class DirectCallTests(AgentSetup, TestCase):
    def call(self, cli="codex", client=None, **options):
        with patch.object(WorkerService, "_run_cli", autospec=True, return_value={"success": True}) as run:
            result = (client or WorkerService()).execute_cli(cli=cli, prompt="Test", **options)
        return result, run.call_args.args[0].worker_id if run.called else None

    def test_direct_call_uses_the_worker_with_the_agent(self):
        self.assertEqual(self.call()[1], self.b.pk)
        self.assertEqual(self.call("opencode")[1], self.a.pk)
        self.assertEqual(self.call("claude")[1], self.a.pk)
        SystemSettings.objects.filter(pk=1).update(ai_worker_routes={"CUSTOM": "eigenes-claude", "ANALYSIS": "eigenes-codex"})
        self.assertEqual(self.call("default", purpose="ANALYSIS")[1], self.b.pk)

    def test_sleeping_worker_with_the_agent_is_used(self):
        Worker.objects.filter(pk=self.b.pk).update(reachable=False)
        self.assertEqual(self.call()[1], self.b.pk)

    def test_missing_agent_is_named(self):
        self.without_codex()
        result, worker = self.call()
        self.assertIsNone(worker)
        self.assertIn("Kein Worker hat Codex CLI", result["error"])

    def test_project_on_the_wrong_worker_is_named(self):
        result, worker = self.call(task=self.project_task(self.a))
        self.assertIsNone(worker)
        self.assertIn("nur A zugeordnet", result["error"])

    def test_bound_worker_is_never_replaced(self):
        task = self.task(self.a)
        result, worker = self.call(client=WorkerService(self.a), task=task)
        self.assertIsNone(worker)
        self.assertIn("Der gebundene Worker A hat Codex CLI nicht", result["error"])

    def test_call_without_a_chosen_worker_stays_on_the_bound_one(self):
        result, worker = self.call(task=self.task(self.a))
        self.assertIsNone(worker)
        self.assertIn("Der gebundene Worker A hat Codex CLI nicht", result["error"])
        for name in ("task", "about_task"):
            with self.subTest(name):
                self.assertEqual(self.call("claude", **{name: self.task(self.b)})[1], self.b.pk)

    @override_settings(FORGEJO_BASE_URL="https://git.example.org")
    def test_call_without_a_chosen_worker_uses_the_repo_of_the_bound_one(self):
        project = Project.objects.create(
            name="P", repo_path="/srv/a/test", git_url="https://git.example.org/team/test.git",
        )
        task = Task.objects.create(title="T", project=project, status="IN_PROGRESS")
        TaskWorkerBinding.objects.create(task=task, worker=self.b)
        with patch.object(WorkerService, "_run_cli", autospec=True, return_value={"success": True}) as run:
            for cwd, expected in (("/srv/a/test", "/srv/repos/test"), ("/srv/repos/wt/tw-1", "/srv/repos/wt/tw-1")):
                with self.subTest(cwd):
                    WorkerService().execute_cli(cli="claude", prompt="Test", task=task, cwd=cwd)
                    self.assertEqual(run.call_args.args[0].worker_id, self.b.pk)
                    self.assertEqual(run.call_args.kwargs["cwd"], expected)

    def test_capability_follows_the_purpose_like_the_agent(self):
        SystemSettings.objects.filter(pk=1).update(
            ai_worker_profiles=[{**profile, "purposes": ["CUSTOM", "CODE_REVIEW"]} for profile in PROFILES],
            ai_worker_routes={"CUSTOM": "eigenes-opencode", "CODE_REVIEW": "eigenes-codex"},
        )
        self.answers[ADDRESS_C] = reply(["jobs"], PYTHON)
        third = self.worker("C", ADDRESS_C)
        self.report()
        # Der schlafende B steht vor C. Nur wer wirklich passt, wird nach Erreichbarkeit gewählt.
        Worker.objects.filter(pk=self.b.pk).update(reachable=False)
        self.assertEqual(self.call("default", purpose="CODE_REVIEW")[1], third.pk)
        self.assertEqual(self.call("default")[1], self.a.pk)
        self.assertEqual(worker_queue.worker_for_new_run(ai=True, cli="default", purpose="CODE_REVIEW"), third)

    def test_older_and_single_workers_are_used_as_before(self):
        Worker.objects.filter(pk=self.a.pk).update(agents={})
        self.assertEqual(self.call()[1], self.a.pk)
        self.report()
        self.b.delete()
        self.assertEqual(self.call()[1], self.a.pk)

    def test_switched_off_worker_with_the_agent_is_named_and_requested(self):
        Worker.objects.filter(pk=self.b.pk).update(operating_state=OFF, state_automatic=True)
        result, worker = self.call()
        self.assertIsNone(worker)
        self.assertIn("B ist vom automatischen Skalieren ausgeschaltet", result["error"])
        self.b.refresh_from_db()
        self.assertIsNotNone(self.b.wanted_until)

    def test_replacement_before_the_worktree_has_the_agent(self):
        self.assertEqual(worker_queue.worker_for_new_run(ai=True, cli="codex"), self.b)
        self.assertIsNone(worker_queue.worker_for_new_run(ai=True, cli="claude"))

    def test_audit_uses_the_worker_with_the_agent_of_its_purpose(self):
        other = {**PROFILES[1], "id": "nur-custom", "adapter": "claude", "purposes": ["CUSTOM"]}
        review = {**PROFILES[0], "id": "pruefung", "purposes": ["CODE_REVIEW"]}
        SystemSettings.objects.filter(pk=1).update(
            ai_worker_profiles=[other, review], ai_worker_routes={"CUSTOM": "nur-custom", "CODE_REVIEW": "pruefung"},
        )
        for choice, provider in (("codex", "auto"), ("pruefung", "auto"), (None, "worker-codex")):
            with self.subTest(choice=choice, provider=provider):
                self.assertEqual(self.audited_worker(choice, provider), self.b.pk)

    def audited_worker(self, choice, provider):
        used = []

        def audit(client, **_):
            used.append(client.worker_id)
            return {"success": True, "output": "VERDICT: WARNING", "model": "po-test"}

        with (
            override_settings(KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN"),
            patch.dict("os.environ", {"AI_PROVIDER": provider}),
            patch.object(WorkerService, "audit_changes_via_cli", autospec=True, side_effect=audit),
            patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)),
            patch.object(router, "_preparation_heartbeat"),
        ):
            self.client.post(
                "/api/v1/ai/claude-audit", {"target_name": "T", "code_content": "x", "preferred_cli": choice},
                content_type="application/json", HTTP_AUTHORIZATION="Bearer test-nur-lokal",
            )
        return used[0] if used else None

    def test_concept_round_ends_at_once_with_the_reason(self):
        self.without_codex()
        thread = Mock(project=Project.objects.create(name="P"), title="T", repo_context_worker=None, queued_since=None, maintenance_wait=None)
        thread.project_id = thread.project.pk
        with patch.object(worker_queue.time, "sleep", side_effect=AssertionError("wartet")):
            result = worker_queue.execute_concept(thread, cli="codex", actor="po-test", prompt="Test", cwd=None)
        self.assertIn("Kein Worker hat Codex CLI", result["error"])
        run = AgentExecutionRun.objects.get()
        self.assertEqual((run.status, run.summary), ("FAILED", result["error"]))

    def test_closed_worker_is_never_taken_for_a_missing_capability(self):
        Worker.objects.filter(pk=self.b.pk).update(operating_state=OFF, access_state="", agents={"codex": True})
        with patch.object(Worker, "access_refusal", "abgelehnt"):
            result, worker = self.call()
        self.assertIsNone(worker)
        self.assertIn("B", result["error"])

    @override_settings(FORGEJO_BASE_URL="https://git.example.org")
    def test_concept_round_is_not_bound_to_a_worker_without_the_agent(self):
        for assigned, expected in (((), self.b), ((self.a, self.b), self.b), ((self.a,), None)):
            with self.subTest(assigned=assigned):
                project = Project.objects.create(
                    name="P", repo_path="/srv/repos/test", git_url="https://git.example.org/team/test.git",
                )
                project.workers.set(assigned)
                thread = Mock(project=project, ai_provider="worker-codex", concept_context_paths=[], repo_requested={},
                              repo_context_worker=None)
                with patch("requests.post", return_value=Mock(status_code=503)):
                    build_concept_repo_context(thread, "Frage")
                self.assertEqual(thread.repo_context_worker, expected)


class ProjectAssignmentTests(AgentSetup, TestCase):
    """Kriterium 5: Die Zuordnung gilt auf jedem Weg, auch wenn der erste Worker den Agenten hätte."""

    def setUp(self):
        super().setUp()
        self.answers[ADDRESS_A] = reply(["jobs", "verify"], PYTHON)
        self.answers[ADDRESS_B] = reply(["jobs", "verify"], {**PYTHON, "codex_installed": False})
        self.report()
        self.assigned = self.project_task(self.b)

    def call(self, cli="codex", client=None, **options):
        with patch.object(WorkerService, "_run_cli", autospec=True, return_value={"success": True}) as run:
            result = (client or WorkerService()).execute_cli(cli=cli, prompt="Test", **options)
        return result, run.call_args.args[0].worker_id if run.called else None

    def test_direct_call_never_leaves_the_assigned_worker(self):
        for options in ({"task": self.assigned}, {"project": self.assigned.project}):
            with self.subTest(options=list(options)):
                result, worker = self.call(**options)
                self.assertIsNone(worker)
                self.assertIn("nur B zugeordnet", result["error"])
                self.assertEqual(self.call("claude", **options)[1], self.b.pk)

    def test_replacement_and_chosen_worker_respect_the_assignment(self):
        project = self.assigned.project
        self.assertEqual(worker_queue.worker_for_new_run(project), self.b)
        self.assertEqual(worker_queue.worker_for_new_run(project, ai=True, cli="claude"), self.b)
        with self.assertRaisesMessage(worker_selection.WorkerClosed, "nur B zugeordnet"):
            worker_queue.worker_for_new_run(project, ai=True, cli="codex")
        result, worker = self.call("claude", WorkerService(self.a), task=self.assigned)
        self.assertIsNone(worker)
        self.assertIn("nur B zugeordnet", result["error"])

    def test_assigned_worker_that_is_off_is_named(self):
        Worker.objects.filter(pk=self.b.pk).update(operating_state=OFF)
        result, worker = self.call("claude", task=self.assigned)
        self.assertIsNone(worker)
        self.assertIn("B ist", result["error"])

    def test_bound_task_stays_on_its_worker(self):
        TaskWorkerBinding.objects.create(task=self.assigned, worker=self.a)
        self.assertEqual(self.call(client=WorkerService(self.a), task=self.assigned)[1], self.a.pk)

    def test_without_assignment_or_with_one_worker_nothing_changes(self):
        free = self.project_task()
        self.assertEqual(self.call(task=free)[1], self.a.pk)
        self.assertIsNone(worker_queue.worker_for_new_run(free.project, ai=True, cli="codex"))
        self.a.delete()
        for task in (free, self.assigned):
            self.assertEqual(self.call(task=task)[1], self.b.pk)
            self.assertIsNone(worker_queue.worker_for_new_run(task.project, ai=True, cli="codex"))

    def test_planning_and_grooming_name_their_project(self):
        SystemSettings.objects.filter(pk=1).update(ai_worker_routes={"ANALYSIS": "eigenes-claude"})
        project = self.assigned.project
        for module, model in (
            (services_planning_ai, ReleasePlanningSession), (grooming, BacklogGroomingSession),
        ):
            with self.subTest(module.__name__), patch.object(
                WorkerService, "_run_cli", autospec=True, return_value={"success": True, "output": "Antwort"},
            ) as run:
                module.run_turn(model.objects.create(project=project))
                self.assertEqual(run.call_args.args[0].worker_id, self.b.pk)


class FreshStatusTests(AgentSetup, TestCase):
    """Der gespeicherte Stand kann veraltet sein. Vor der Ausführung zählt, was der Worker jetzt meldet."""

    def setUp(self):
        super().setUp()
        self.answers[ADDRESS_A] = reply(["verify"], PYTHON)
        self.answers[ADDRESS_B] = reply(["verify"], PYTHON)
        self.report()
        self.post = self.enterContext(patch("requests.post", return_value=Mock(
            status_code=200, json=Mock(return_value={"success": True, "output": "Antwort"}),
        )))
        self.remove(ADDRESS_A)

    def remove(self, address):
        self.answers[address] = reply(["verify"], {**PYTHON, "codex_installed": False})

    def used(self):
        return {ADDRESS_A if call.args[0].startswith(ADDRESS_A) else ADDRESS_B for call in self.post.call_args_list}

    def test_direct_call_moves_on_to_the_next_worker(self):
        for client in (WorkerService(), WorkerService(self.a)):
            with self.subTest(explicit=client.explicit_worker is not None):
                Worker.objects.filter(pk=self.a.pk).update(agents={"codex": True})
                self.post.reset_mock()
                result = client.execute_cli(cli="codex", prompt="Test")
                self.assertTrue(result["success"], result)
                self.assertEqual(self.used(), {ADDRESS_B})
        self.assertFalse(WorkerDirectRun.objects.exists())

    def test_reason_is_named_when_no_worker_is_left(self):
        self.remove(ADDRESS_B)
        result = WorkerService().execute_cli(cli="codex", prompt="Test")
        self.assertIn("Kein Worker hat Codex CLI", result["error"])
        bound = WorkerService(self.a).execute_cli(cli="codex", prompt="Test", task=self.task(self.a))
        self.assertIn("Der gebundene Worker A hat Codex CLI nicht", bound["error"])
        self.post.assert_not_called()

    def test_single_worker_and_missing_field_are_used_as_before(self):
        self.answers[ADDRESS_A] = reply(["verify"], {})
        self.assertTrue(WorkerService().execute_cli(cli="codex", prompt="Test")["success"])
        self.b.delete()
        self.remove(ADDRESS_A)
        self.assertTrue(WorkerService().execute_cli(cli="codex", prompt="Test")["success"])
        self.assertEqual(self.used(), {ADDRESS_A})

    def test_concept_round_moves_on_to_the_next_worker(self):
        project = Project.objects.create(name="P")
        thread = ProjectThread.objects.create(project=project, title="T")
        result = worker_queue.execute_concept(thread, cli="codex", actor="po-test", prompt="Test", cwd=None)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.used(), {ADDRESS_B})

    def sync(self, result):
        run = self.start(task=self.task(self.a), sync_base="main", read_only_refinement=True)
        fn, *args = self.background.call_args.args
        with patch.object(TaskWorktreeService, "sync_branch", return_value=result), \
                patch.object(TaskWorktreeService, "release_base_branch", return_value="main"):
            fn(*args, **self.background.call_args.kwargs)
        run.refresh_from_db()
        return run

    def test_sync_with_conflict_waits_with_the_reason(self):
        run = self.sync({"success": False, "conflict": True, "message": "Konflikt"})
        self.assertEqual((run.status, self.entry(run).state), ("PENDING", WAITING))
        self.assertIn("Der gebundene Worker A hat Codex CLI nicht", run.summary)
        self.post.assert_not_called()
        # Kein ständiger neuer Versuch, und nach der Höchstwartezeit ist Schluss.
        self.background.reset_mock()
        worker_queue.dispatch()
        self.background.assert_not_called()
        WorkerQueueEntry.objects.update(
            arrived_at=timezone.now() - timedelta(minutes=router.CLI_QUEUE_MAX_WAIT_MINUTES + 1),
        )
        worker_queue.dispatch()
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")

    def test_sync_with_git_alone_needs_no_agent(self):
        run = self.sync({"success": True, "head_sha": "a" * 40})
        self.assertEqual((run.status, run.model_name), ("SUCCESS", "Git"))


@override_settings(FORGEJO_BASE_URL="https://git.example.org")
class AuditTests(AgentSetup, TestCase):
    """Der Audit im Hintergrund (TW-828) wählt seinen Worker nach denselben Regeln wie andere KI-Aufrufe."""

    MAIN = "/srv/projekte/test"

    def setUp(self):
        super().setUp()
        SystemSettings.objects.filter(pk=1).update(ai_worker_profiles=[{**PROFILES[0], "purposes": ["CODE_REVIEW"]}])
        self.capabilities = ["verify", "context_files"]
        self.answers[ADDRESS_A] = self.answers[ADDRESS_B] = reply(self.capabilities, PYTHON)
        self.report()
        self.project = Project.objects.create(
            name="P", repo_path=self.MAIN, git_url="https://git.example.org/team/test.git",
        )
        self.open = Task.objects.create(title="T", project=self.project, status="IN_PROGRESS")
        self.post = self.enterContext(patch("requests.post", return_value=Mock(
            status_code=200, json=Mock(return_value={"success": True, "output": "VERDICT: WARNING"}),
        )))
        self.enterContext(patch.object(router, "run_in_background", side_effect=lambda fn, *args: fn(*args)))
        self.enterContext(patch.object(router, "_preparation_heartbeat"))

    def audit(self, task=None, files=("a.py",), cli="codex"):
        self.post.reset_mock()
        run = code_audit.start(
            target_name="T", code="" if files else "x = 1", files=list(files), description="", task=task,
            project=self.project, cli=cli, actor="po-test", identity="",
        )
        run.refresh_from_db()
        return run, [(ADDRESS_A if call.args[0].startswith(ADDRESS_A) else ADDRESS_B, call.kwargs["json"].get("cwd"))
                     for call in self.post.call_args_list]

    def bind(self):
        TaskWorkerBinding.objects.create(task=self.open, worker=self.a, repo_path=self.MAIN)

    def test_audit_moves_on_when_the_agent_is_gone(self):
        self.answers[ADDRESS_A] = reply(self.capabilities, {**PYTHON, "codex_installed": False})
        self.assertEqual(self.audit(self.open)[1], [(ADDRESS_B, "/srv/repos/test")])
        self.assertFalse(TaskWorkerBinding.objects.exists(), "Ein Audit bindet den Task nicht.")

    def test_audit_of_a_bound_task_never_moves(self):
        self.bind()
        self.answers[ADDRESS_A] = reply(self.capabilities, {**PYTHON, "codex_installed": False})
        run, used = self.audit(self.open)
        self.assertEqual(used, [])
        self.assertIn("Der gebundene Worker A hat Codex CLI nicht", run.summary)

    def test_audit_of_a_bound_task_uses_its_worker_even_when_drained_or_no_longer_assigned(self):
        self.bind()
        self.project.workers.set([self.b])
        self.assertEqual(self.audit(self.open)[1], [(ADDRESS_A, self.MAIN)])
        worker_queue.set_operating_state(self.a.pk, Worker.OperatingState.DRAINING)
        self.assertEqual(self.audit(self.open)[1], [(ADDRESS_A, self.MAIN)])

    def test_audit_respects_the_project_assignment(self):
        self.project.workers.set([self.b])
        for files in (("a.py",), ()):
            with self.subTest(files=files):
                self.assertEqual([address for address, _ in self.audit(files=files)[1]], [ADDRESS_B])

    def test_audit_with_files_uses_the_worker_that_can_send_them(self):
        self.answers[ADDRESS_A] = reply(["verify"], PYTHON)
        self.report()
        self.assertEqual(self.audit()[1], [(ADDRESS_B, "/srv/repos/test")])
        self.assertEqual(self.audit(files=())[1], [(ADDRESS_A, None)])
        self.answers[ADDRESS_B] = reply(["verify"], PYTHON)
        self.report()
        run, sent = self.audit()
        self.assertEqual(sent, [], "Ohne die Dateien darf kein Modellaufruf starten.")
        self.assertIn("Worker aktualisieren", run.summary)

    def test_audit_with_files_never_starts_without_them(self):
        self.answers[ADDRESS_A] = reply(["verify"], PYTHON)
        self.answers[ADDRESS_B] = reply(self.capabilities, {**PYTHON, "codex_installed": False})
        self.report()
        run, sent = self.audit()
        self.assertEqual(sent, [])
        self.assertIn("Worker aktualisieren", run.summary)

    def test_audit_with_files_moves_on_when_the_worker_lost_the_capability(self):
        self.answers[ADDRESS_A] = reply(["verify"], PYTHON)
        self.assertEqual(self.audit()[1], [(ADDRESS_B, "/srv/repos/test")])


@override_settings(FORGEJO_BASE_URL="https://git.example.org", KIKOKON_API_TOKEN="test-nur-lokal",
                   KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="po-test")
class PreparedWorktreeTests(AgentSetup, TestCase):
    """Ein Worktree gehört zu dem Worker, auf dem er entstand. Der Lauf darf nie in ein Haupt-Repo ausweichen."""

    MAIN = "/srv/repos/test"
    WORKTREE = "/srv/repos/test-worktrees/tw-1"

    def setUp(self):
        super().setUp()
        self.answers[ADDRESS_A] = reply(["verify"], PYTHON)
        self.answers[ADDRESS_B] = reply(["verify"], PYTHON)
        self.report()
        project = Project.objects.create(name="P", repo_path=self.MAIN, git_url="https://git.example.org/team/test.git")
        self.open = Task.objects.create(title="T", project=project, status="IN_PROGRESS")
        self.post = self.enterContext(patch("requests.post", return_value=Mock(
            status_code=200, json=Mock(return_value={"success": True, "output": "Antwort"}),
        )))
        self.enterContext(patch.object(router, "_ensure_task_ready_for_ai_implementation"))
        self.enterContext(patch.object(TaskWorktreeService, "get_worktree_status", return_value={}))
        self.prepared = []
        self.after_preparation = lambda: None

        def prepare(service, task, **_):
            self.prepared.append(service.worker.name)
            self.after_preparation()
            return {"supported": True, "worktree_path": self.WORKTREE}

        self.enterContext(patch.object(TaskWorktreeService, "prepare_worktree", autospec=True, side_effect=prepare))

    def remove(self):
        self.answers[ADDRESS_A] = reply(["verify"], {**PYTHON, "codex_installed": False})

    def started(self):
        return [(ADDRESS_A if call.args[0].startswith(ADDRESS_A) else ADDRESS_B, call.kwargs["json"]["cwd"])
                for call in self.post.call_args_list if "cwd" in (call.kwargs.get("json") or {})]

    def request(self):
        return self.client.post(
            "/api/v1/ai/worker/execute",
            {"cli": "codex", "prompt": "Test", "task_id": str(self.open.pk), "use_repo_context": True,
             "use_isolated_worktree": True, "async_mode": False, "allow_refinement_skill": True},
            "application/json", HTTP_AUTHORIZATION="Bearer test-nur-lokal",
        )

    def test_direct_call_with_a_prepared_folder_never_moves(self):
        self.remove()
        for agents in ({"codex": True}, {"codex": False}):  # erst bei der Ausführung bemerkt, schon bei der Auswahl bekannt
            with self.subTest(agents=agents):
                Worker.objects.filter(pk=self.a.pk).update(agents=agents)
                result = WorkerService().execute_cli(cli="codex", prompt="Test", task=self.open, cwd=self.WORKTREE)
                self.assertFalse(result["success"])
                self.assertIn("Codex CLI nicht", result["error"])
                self.assertEqual(self.started(), [])

    def test_disturbed_worker_with_a_prepared_folder_names_its_problem(self):
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            result = WorkerService().execute_cli(cli="codex", prompt="Test", task=self.open, cwd=self.WORKTREE)
            self.assertIn("„A“", result["error"])
            self.assertEqual(self.started(), [])
            moved = WorkerService().execute_cli(cli="codex", prompt="Test", task=self.open, cwd=self.MAIN)
        self.assertTrue(moved["success"], moved)
        self.assertEqual(self.started(), [(ADDRESS_B, self.MAIN)])

    def test_direct_call_in_the_main_repo_still_moves(self):
        self.remove()
        for cwd in (self.MAIN, self.MAIN + "/"):
            self.post.reset_mock()
            Worker.objects.filter(pk=self.a.pk).update(agents={"codex": True})
            self.assertTrue(WorkerService().execute_cli(cli="codex", prompt="Test", task=self.open, cwd=cwd)["success"])
            self.assertEqual(self.started(), [(ADDRESS_B, self.MAIN)])

    def test_synchronous_run_prepares_on_the_worker_with_the_agent(self):
        self.remove()
        response = self.request()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["success"], response.content)
        self.assertEqual(self.prepared, ["B"])
        self.assertEqual(self.started(), [(ADDRESS_B, self.WORKTREE)])

    def test_synchronous_run_stays_in_its_worktree_when_the_agent_vanishes(self):
        self.after_preparation = self.remove
        response = self.request()
        self.assertFalse(response.json()["success"])
        self.assertEqual((self.prepared, self.started()), (["A"], []))

    def test_synchronous_run_stays_in_its_worktree_when_the_worker_is_drained(self):
        self.after_preparation = lambda: worker_queue.set_operating_state(self.a.pk, Worker.OperatingState.DRAINING)
        response = self.request()
        self.assertFalse(response.json()["success"])
        self.assertEqual((self.prepared, self.started()), (["A"], []))

    def queued(self, **options):
        return self.start(task=self.open, use_repo_context=True, use_isolated_worktree=True, repo_override=self.MAIN,
                          read_only_refinement=True, **options)

    def work(self):
        fn, *args = self.background.call_args.args
        fn(*args, **self.background.call_args.kwargs)

    def run_on_a_then_b(self, run):
        self.assertEqual(run.worker_id, self.a.pk)
        self.work()  # Weist A ab. finish() teilt den Lauf sofort neu zu.
        self.assertEqual(self.prepared, [], "Auf A darf kein Worktree entstehen.")
        self.assertFalse(TaskWorkerBinding.objects.filter(task=self.open).exists())
        run.refresh_from_db()
        self.assertEqual((run.status, run.worker_id, self.entry(run).state), ("PENDING", self.b.pk, ASSIGNED))
        self.work()
        run.refresh_from_db()
        self.assertEqual((run.status, self.prepared), ("SUCCESS", ["B"]), run.summary)
        self.assertEqual(self.started(), [(ADDRESS_B, self.WORKTREE)])

    def test_queued_run_moves_on_before_the_worktree(self):
        for name, agents, known in (("veraltet", {"codex": True}, "codex"), ("nach der Migration", {}, "")):
            with self.subTest(name):
                AgentExecutionRun.objects.all().delete()
                TaskWorkerBinding.objects.all().delete()
                self.prepared.clear()
                self.post.reset_mock()
                self.remove()
                Worker.objects.update(agents=agents)
                run = self.queued()
                WorkerQueueEntry.objects.filter(run=run).update(required_agent=known)
                self.run_on_a_then_b(run)

    def test_queued_run_with_a_missing_capability_moves_on_before_the_worktree(self):
        Task.objects.filter(pk=self.open.pk).update(task_kind="PRUEFUNG")
        self.open.refresh_from_db()
        self.answers[ADDRESS_B] = reply(["verify", "read_only", "check_checkout"], PYTHON)
        self.report()
        Worker.objects.filter(pk=self.a.pk).update(capabilities=["verify", "read_only", "check_checkout"])
        self.post.return_value.json.return_value["check_commit"] = "a" * 40
        self.run_on_a_then_b(self.queued())

    def test_bound_run_waits_for_its_worker_without_a_new_worktree(self):
        TaskWorkerBinding.objects.create(task=self.open, worker=self.a)
        self.remove()
        run = self.queued()
        self.work()
        run.refresh_from_db()
        self.assertEqual((self.prepared, self.entry(run).state, self.entry(run).worker_id), ([], WAITING, self.a.pk))
        self.assertIn("Codex CLI nicht", run.summary)

    def test_sync_with_conflict_moves_on_before_the_worktree(self):
        self.remove()
        run = self.queued(sync_base="main")
        with patch.object(TaskWorktreeService, "sync_branch", return_value={"conflict": True, "message": "Konflikt"}), \
                patch.object(TaskWorktreeService, "release_base_branch", return_value="main"):
            self.run_on_a_then_b(run)

    def test_concept_round_is_bound_only_after_the_status(self):
        self.remove()
        for assigned, expected in (((), None), ((self.a, self.b), None), ((self.b,), self.b)):
            with self.subTest(assigned=assigned):
                Worker.objects.update(agents={"codex": True})
                self.open.project.workers.set(assigned)
                thread = Mock(project=self.open.project, ai_provider="worker-codex", concept_context_paths=[],
                              repo_requested={}, repo_context_worker=None)
                build_concept_repo_context(thread, "Frage")
                self.assertEqual(thread.repo_context_worker, expected)


class CapabilityTests(AgentSetup, TestCase):
    """Prüfaufgaben brauchen neben dem Agenten die Fähigkeit read_only."""

    def test_check_task_uses_the_worker_with_agent_and_capability(self):
        self.answers[ADDRESS_C] = reply(["jobs", "read_only", "check_checkout"], PYTHON)
        third = self.worker("C", ADDRESS_C)
        task = self.project_task()
        Task.objects.filter(pk=task.pk).update(task_kind="PRUEFUNG")
        task.refresh_from_db()
        # A ohne Codex, danach A mit Codex, aber beide Male ohne read_only.
        for installed in (RUST, PYTHON):
            self.answers[ADDRESS_A] = reply(["jobs", "verify"], installed)
            self.report()
            with self.subTest(codex=installed["codex_installed"]):
                chosen = worker_queue.worker_for_new_run(task.project, ai=True, cli="codex", task=task)
                self.assertEqual(chosen, third)
                with patch.object(WorkerService, "_run_cli", autospec=True, return_value={"success": True}) as run:
                    WorkerService().execute_cli(cli="codex", prompt="Test", task=task)
                self.assertEqual(run.call_args.args[0].worker_id, third.pk)


class DisplayTests(AgentSetup, TestCase):
    def test_management_shows_the_agents_of_each_worker(self):
        Worker.objects.create(name="C", address=ADDRESS_A, position=9)
        with override_settings(KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN"):
            workers = self.client.get("/api/v1/workers", HTTP_AUTHORIZATION="Bearer test-nur-lokal").json()
        shown = {worker["name"]: {agent["label"]: agent["installed"] for agent in worker["agents"]} for worker in workers}
        self.assertEqual(shown["A"], {
            "Google Antigravity CLI": False, "Claude Code CLI": True, "Gemini CLI": False, "Codex CLI": False,
            "OpenCode CLI": True,
        })
        self.assertIsNone(shown["B"]["OpenCode CLI"], "Nicht gemeldet ist nicht dasselbe wie nicht installiert.")
        self.assertEqual(shown["C"], dict.fromkeys(shown["A"]))

    def test_management_shows_no_old_report_while_the_worker_sleeps(self):
        # schläft, nach einem Tokenwechsel ungeprüft, Adresse nicht mehr freigegeben
        for reachable, allowed in ((False, [ADDRESS_A, ADDRESS_B]), (None, [ADDRESS_A, ADDRESS_B]), (True, [ADDRESS_B])):
            Worker.objects.filter(pk=self.a.pk).update(reachable=reachable)
            with self.subTest(reachable=reachable, allowed=allowed), override_settings(
                KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN", WORKER_ALLOWED_URLS=allowed,
            ):
                workers = self.client.get("/api/v1/workers", HTTP_AUTHORIZATION="Bearer test-nur-lokal").json()
                [agents] = [worker["agents"] for worker in workers if worker["name"] == "A"]
                self.assertEqual({agent["installed"] for agent in agents}, {None})
        # Die Auswahl rechnet weiter mit der letzten Meldung: Die Anzeige sperrt keinen Start.
        self.assertTrue(Worker.objects.get(pk=self.a.pk).agents)

    def test_mentions_offer_an_agent_of_another_worker(self):
        def handles():
            with override_settings(KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN"):
                response = self.client.get(
                    "/api/v1/collaboration/mention-agents", HTTP_AUTHORIZATION="Bearer test-nur-lokal",
                )
            return {agent["handle"] for agent in response.json()}

        self.assertLessEqual({"codex", "claude", "opencode"}, handles())
        self.without_codex()
        self.assertNotIn("codex", handles())


class ScalingTests(AgentSetup, TestCase):
    def setUp(self):
        super().setUp()
        SystemSettings.objects.filter(pk=1).update(
            worker_scaling_enabled=True, worker_scaling_min=1, worker_scaling_max=2,
        )
        worker_scaling.tick()
        Worker.objects.filter(pk=self.b.pk).update(
            operating_state=OFF, state_automatic=True, state_changed_at=timezone.now() - timedelta(minutes=5),
        )

    def needed(self):
        values = worker_scaling.current_values()
        return [values[worker_scaling.value_key(worker.pk)] for worker in (self.a, self.b)]

    def test_run_starts_the_worker_with_the_agent(self):
        self.start("claude")
        self.assertEqual(self.needed(), [1, 0])
        self.start()
        self.assertEqual(self.needed(), [1, 1])

    def test_missing_agent_starts_no_worker_and_is_named(self):
        Worker.objects.filter(pk=self.b.pk).update(agents={"codex": False})
        self.start()
        self.assertEqual(self.needed(), [1, 0])
        self.assertIn("Kein Worker hat Codex CLI", " ".join(worker_scaling.overview()["warnings"]))


class StoredAnswerTests(SimpleTestCase):
    def test_only_clear_answers_are_stored(self):
        from config.cli_adapters import installed_agents

        self.assertEqual(installed_agents({"codex_installed": True, "claude_installed": None, "agy_installed": "ja"}), {"codex": True})
        self.assertEqual(installed_agents({}), {})


class MigrationTests(TransactionTestCase):
    def test_old_version_can_still_insert(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))

        def models(name):
            executor = MigrationExecutor(connection)
            executor.migrate([("ai_assistant", name)])
            apps = executor.loader.project_state([("ai_assistant", name)]).apps
            return [apps.get_model("ai_assistant", model) for model in ("Worker", "AgentExecutionRun", "WorkerQueueEntry")]

        old = models("0045_worker_quota")
        current = models("0049_worker_agents")
        worker = old[0].objects.create(name="A", address=ADDRESS_A)
        run = old[1].objects.create(title="T")
        old[2].objects.create(run=run)
        stored = current[0].objects.get(pk=worker.pk)
        self.assertEqual((stored.agents, stored.token_rejected), ({}, False))
        self.assertEqual(current[2].objects.get().required_agent, "")
