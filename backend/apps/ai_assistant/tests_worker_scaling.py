"""TW-768: Benötigte Worker berechnen, leeren und über einen eigenen Endpunkt ausgeben."""
import json
import secrets
from datetime import timedelta
from unittest.mock import Mock, patch

import requests
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.cicd import services as cicd
from apps.projects import services_apex_preview
from apps.projects.models import ApexJob, ApexPreview, ContainerJob, Project, ProjectStage
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

from . import automation, pr_previews, verify_runs, worker_bindings, worker_queue, worker_repair, worker_scaling, worker_selection
from .models import AgentExecutionRun, RetiredWorktree, TaskWorkerBinding, Worker, WorkerQueueEntry
from .models_workers import WorkerDirectRun, WorkerRepoSetup
from .tests_worker_operating_state import (
    ACTIVE, ADDRESS_A, ADDRESS_B, ASSIGNED, DRAINING, OFF, WAITING, RaceSetup, StateSetup, status_reply,
)
from .worker_service import WorkerService

ADDRESS_C = "https://c.example.org"
TOKEN = secrets.token_urlsafe()
URL = "/api/v1/worker-scaling"
STEP = worker_scaling.RECHECK_AFTER + timedelta(seconds=1)


class ScalingSetup(StateSetup):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(
            WORKER_ALLOWED_URLS=[ADDRESS_A, ADDRESS_B, ADDRESS_C], KIKOKON_SCALING_TOKEN=TOKEN,
        ))
        SystemSettings.get_solo()
        worker_scaling._warned.clear()
        self.b = self.worker("B", ADDRESS_B)

    def configure(self, low=1, high=2, enabled=True):
        SystemSettings.objects.filter(pk=1).update(
            worker_scaling_enabled=enabled, worker_scaling_min=low, worker_scaling_max=high,
        )

    def later(self, step=STEP):
        """Verschiebt alle gespeicherten Zeitpunkte des Skalierens in die Vergangenheit."""
        for name in ("state_changed_at", "started_at"):
            Worker.objects.exclude(**{name: None}).update(**{name: F(name) - step})

    def tick(self, times=1):
        for _ in range(times):
            worker_scaling.tick()
            self.later()

    def fetch(self, token=TOKEN, **headers):
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.get(URL, **headers)

    def values(self):
        response = self.fetch()
        self.assertEqual(response.status_code, 200, response.content)
        names = {worker_scaling.value_key(worker.pk): worker.name for worker in Worker.objects.all()}
        return {names[key]: value for key, value in response.json().items()}

    def settle(self):
        """Drei Takte: leeren, erneut prüfen und Spielraum, falls sich dabei etwas ändert."""
        self.tick(3)
        return self.values()

    def assertUnavailable(self, response=None):
        response = response or self.fetch()
        self.assertEqual(response.status_code, 503, response.content)
        self.assertEqual(set(response.json()), {"detail"})
        return response.json()["detail"]

    def states(self):
        return {worker.name: worker.operating_state for worker in Worker.objects.all()}

    def scale_down(self, worker):
        Worker.objects.filter(pk=worker.pk).update(
            operating_state=OFF, state_automatic=True, state_changed_at=timezone.now() - STEP,
        )

    def as_role(self, method, path, role="ADMIN", data=None):
        token = secrets.token_urlsafe()
        with override_settings(KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE=role):
            return getattr(self.client, method)(
                path, json.dumps(data or {}) if method != "get" else None, content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )

    def capability(self, run, name):
        WorkerQueueEntry.objects.filter(run=run).update(required_capability=name)


class ScalingTestCase(ScalingSetup, TestCase):
    pass


class CalculationTests(ScalingTestCase):
    def test_without_work_the_minimum_stays_on(self):
        self.worker("C", ADDRESS_C)
        self.configure(high=3)
        self.assertEqual(self.settle(), {"A": 1, "B": 0, "C": 0})
        self.configure(low=2, high=3)
        self.assertEqual(self.settle(), {"A": 1, "B": 1, "C": 0})

    def test_more_work_than_slots_adds_workers_up_to_the_maximum(self):
        self.worker("C", ADDRESS_C)
        self.configure(high=2)
        self.settle()
        self.enqueue()
        self.assertEqual(self.values(), {"A": 1, "B": 0, "C": 0}, "Ein Platz reicht für einen Lauf.")
        self.enqueue()
        self.assertEqual(self.values(), {"A": 1, "B": 1, "C": 0})
        self.enqueue()
        self.assertEqual(self.values(), {"A": 1, "B": 1, "C": 0}, "Nicht mehr als die Höchstzahl.")
        self.assertIn("Höchstzahl", " ".join(worker_scaling.overview()["warnings"]))
        self.configure(high=3)
        self.assertEqual(self.values(), {"A": 1, "B": 1, "C": 1})

    def test_free_slots_of_running_workers_are_used_first(self):
        Worker.objects.filter(pk=self.a.pk).update(max_parallel=3)
        self.configure()
        self.settle()
        for _ in range(3):
            self.enqueue()
        self.assertEqual(self.settle(), {"A": 1, "B": 0})

    def test_bound_task_keeps_its_worker_and_needs_no_other(self):
        self.task(self.b)
        self.configure()
        self.assertEqual(self.settle(), {"A": 0, "B": 1})
        self.assertEqual(self.states()["B"], ACTIVE)

    def test_missing_capability_does_not_count_and_is_reported(self):
        self.configure()
        self.settle()
        run = self.enqueue()
        AgentExecutionRun.objects.filter(pk=run.pk).update(worker=None)
        WorkerQueueEntry.objects.filter(run=run).update(state=WAITING, worker=None, required_capability="apex")
        self.assertEqual(self.settle(), {"A": 1, "B": 0})
        self.assertIn("1 wartender Lauf", " ".join(worker_scaling.overview()["warnings"]))
        self.assertIn("Fähigkeit", " ".join(worker_scaling.overview()["warnings"]))

    def test_capability_starts_the_worker_that_has_it(self):
        Worker.objects.filter(pk=self.b.pk).update(capabilities=["jobs", "apex"])
        self.configure()
        self.settle()
        Worker.objects.filter(pk=self.a.pk).update(busy_until_next_status=True)
        run = self.enqueue()
        self.capability(run, "apex")
        self.assertEqual(self.values(), {"A": 1, "B": 1})

    def test_never_contacted_worker_may_have_the_capability(self):
        self.configure()
        self.settle()
        Worker.objects.filter(pk=self.b.pk).update(capabilities=[], status_checked_at=None, reachable=None)
        Worker.objects.filter(pk=self.a.pk).update(busy_until_next_status=True)
        self.capability(self.enqueue(), "apex")
        self.assertEqual(self.values()["B"], 1)

    def test_project_with_fixed_workers_starts_only_those(self):
        self.worker("C", ADDRESS_C)
        project = Project.objects.create(name="P")
        self.configure(high=3)
        self.settle()
        project.workers.add(Worker.objects.get(name="C"))
        run = self.enqueue(Task.objects.create(title="T", project=project, status="IN_PROGRESS"))
        self.assertEqual(self.entry(run).state, WAITING)
        self.assertEqual(self.values(), {"A": 1, "B": 0, "C": 1})

    def test_two_runs_of_one_unbound_task_need_one_worker(self):
        self.configure()
        self.settle()
        task = self.task()
        for _ in range(2):
            run = AgentExecutionRun.objects.create(title="T", status="PENDING", task=task)
            WorkerQueueEntry.objects.create(run=run)
        self.assertEqual(self.values(), {"A": 1, "B": 0})

    def test_lowered_maximum_keeps_workers_with_work_and_warns(self):
        self.task(self.a)
        self.task(self.b)
        self.configure()
        self.assertEqual(self.settle(), {"A": 1, "B": 1})
        self.assertEqual(self.states(), {"A": ACTIVE, "B": ACTIVE})
        self.assertEqual(worker_scaling.overview()["warnings"], [])
        self.configure(high=1)
        self.assertEqual(self.settle(), {"A": 1, "B": 1})
        self.assertEqual(self.states(), {"A": ACTIVE, "B": DRAINING}, "Der überzählige nimmt nichts Neues an.")
        self.assertIn("Höchstzahl 1", " ".join(worker_scaling.overview()["warnings"]))
        TaskWorkerBinding.objects.filter(worker=self.b).delete()
        self.assertEqual(self.settle(), {"A": 1, "B": 0})

    def test_deleted_worker_lowers_the_effective_limits(self):
        self.configure(low=2, high=2)
        self.settle()
        response = self.as_role("delete", f"/api/v1/workers/{self.b.pk}")
        self.assertEqual(response.status_code, 204, response.content)
        self.assertEqual(self.settle(), {"A": 1})
        self.assertIn("eingetragen", " ".join(worker_scaling.overview()["warnings"]))


class DisturbedTests(ScalingTestCase):
    """TW-806: Ein Worker mit gesperrter Adresse oder unlesbarem Token hilft der Mindestzahl nicht."""

    def test_healthy_worker_gets_the_minimum_place(self):
        self.configure()
        self.assertEqual(self.settle(), {"A": 1, "B": 0})
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            self.assertEqual(self.settle(), {"A": 0, "B": 1})
            self.assertEqual(self.states(), {"A": OFF, "B": ACTIVE})
            self.configure(low=2, high=2)
            self.assertEqual(self.settle(), {"A": 1, "B": 1})
            self.configure()
            self.assertEqual(self.settle(), {"A": 0, "B": 1})
        self.assertEqual(self.settle(), {"A": 0, "B": 1})  # Wieder in Ordnung: kein Wechsel ohne Grund.

    def test_all_disturbed_changes_nothing(self):
        self.configure()
        self.settle()
        with override_settings(WORKER_ALLOWED_URLS=[]):
            self.assertEqual(self.settle(), {"A": 1, "B": 0})


class ReplacementOrderTests(ScalingTestCase):
    """TW-806 und TW-857: Gestörte Worker kommen zuletzt, davor die zuletzt gescheiterten."""

    def setUp(self):
        super().setUp()
        self.worker("C", ADDRESS_C)
        self.configure(high=1)
        worker_scaling.tick()
        Worker.objects.update(operating_state=OFF, state_automatic=True, state_changed_at=timezone.now() - STEP)

    def first(self):
        """Welcher Worker bekommt den einen Platz?"""
        return [name for name, value in self.values().items() if value]

    def test_disturbed_then_failed_then_healthy(self):
        self.assertEqual(self.first(), ["A"])
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B, ADDRESS_C]):
            self.assertEqual(self.first(), ["B"])  # A gestört
            Worker.objects.filter(name="B").update(reachable=False, token_rejected=True)
            self.assertEqual(self.first(), ["C"])  # B gescheitert
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            self.assertEqual(self.first(), ["B"])  # Gescheitert geht noch vor gestört.

    def test_running_disturbed_worker_yields_to_a_failed_one(self):
        Worker.objects.filter(name="A").update(operating_state=ACTIVE, state_automatic=False)
        Worker.objects.filter(name="B").update(reachable=False, token_rejected=True)
        self.assertEqual(self.first(), ["A"])
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            self.assertEqual(self.settle(), {"A": 0, "B": 1, "C": 0})

    def test_requested_workers_follow_the_same_order_within_the_maximum(self):
        Worker.objects.update(wanted_until=timezone.now() + timedelta(minutes=5))
        Worker.objects.filter(name="B").update(reachable=False, token_rejected=True)
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B, ADDRESS_C]):
            self.assertEqual(self.first(), ["C"])
            self.configure(high=2)
            self.assertEqual(self.first(), ["B", "C"])

    def test_disturbed_worker_is_named_once_with_its_real_reason(self):
        Worker.objects.filter(name="A").update(
            operating_state=ACTIVE, state_automatic=False, always_on=True, reachable=False, token_rejected=True)
        Worker.objects.exclude(name="A").delete()
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=run)
        with override_settings(WORKER_ALLOWED_URLS=[]):
            warnings = " ".join(worker_scaling.overview()["warnings"])
        self.assertEqual(warnings.count("WORKER_ALLOWED_URLS"), 1, warnings)
        self.assertIn("1 wartender Lauf ohne nutzbaren Worker", warnings)
        for contradiction in ("Token passt nicht", "antwortet nicht"):
            self.assertNotIn(contradiction, warnings)


class UnreachableTests(ScalingTestCase):
    """Ein Worker, der trotz Start nicht antwortet, darf keinen Platz vortäuschen."""

    def setUp(self):
        super().setUp()
        self.configure()
        self.settle()
        self.assertEqual(self.states(), {"A": ACTIVE, "B": OFF})
        self.run_waiting = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=self.run_waiting)

    def broken(self, **fields):
        Worker.objects.filter(pk=self.a.pk).update(
            **{"reachable": False, "always_on": True, "state_changed_at": None, **fields})

    def warnings(self):
        return " ".join(worker_scaling.overview()["warnings"])

    def test_broken_worker_is_replaced_and_reported(self):
        self.assertEqual(self.values()["B"], 0)
        self.broken()
        self.assertEqual(self.values()["B"], 1)
        self.assertIn("A antwortet nicht", self.warnings())
        self.tick()
        self.assertEqual(self.states()["B"], ACTIVE)

    def test_broken_worker_does_not_block_the_maximum(self):
        self.configure(high=1)
        self.broken()
        self.assertEqual(self.settle(), {"A": 0, "B": 1})

    def test_started_worker_gets_time_to_answer(self):
        self.broken(started_at=timezone.now() - worker_scaling.DEMAND_FOR + timedelta(minutes=1))
        self.assertEqual(self.values()["B"], 0)
        self.assertNotIn("antwortet nicht", self.warnings())
        self.broken(started_at=timezone.now() - worker_scaling.DEMAND_FOR - timedelta(minutes=1))
        self.assertEqual(self.values()["B"], 1)

    def test_starting_worker_keeps_its_time_while_draining(self):
        self.configure(high=1)
        AgentExecutionRun.objects.all().delete()
        self.scale_down(self.a)
        self.settle()
        self.assertEqual(self.states()["A"], ACTIVE, "Der Takt hat A gerade gestartet.")
        self.broken(operating_state=DRAINING, state_automatic=True, state_changed_at=timezone.now())
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=run)
        self.assertNotIn("antwortet nicht", self.warnings())
        self.tick()
        self.assertEqual(self.states(), {"A": ACTIVE, "B": OFF})

    def test_reopening_a_drained_worker_gives_no_new_time(self):
        self.broken(started_at=timezone.now() - timedelta(hours=1), operating_state=DRAINING,
                    state_automatic=True, state_changed_at=timezone.now())
        self.assertIn("A antwortet nicht", self.warnings())
        worker_queue.set_operating_state(self.a.pk, ACTIVE)
        self.assertIn("A antwortet nicht", self.warnings())

    def test_never_answering_worker_counts_as_broken_too(self):
        self.broken(status_checked_at=None, capabilities=[])
        self.assertEqual(self.values()["B"], 1)

    def test_not_yet_checked_worker_is_not_broken(self):
        self.broken(reachable=None)
        self.assertEqual(self.values()["B"], 1)
        self.assertNotIn("antwortet nicht", self.warnings())
        self.broken(reachable=None, status_checked_at=None, capabilities=[])
        self.assertEqual(self.values()["B"], 0)

    def test_sleeping_worker_that_can_be_woken_is_not_broken(self):
        self.broken(always_on=False)
        self.assertEqual(self.values()["B"], 0)
        self.assertNotIn("antwortet nicht", self.warnings())
        self.magic.assert_not_called()
        self.broken(always_on=False, wol_mac="")
        self.assertEqual(self.values()["B"], 1)

    def test_worker_with_an_address_no_longer_allowed_is_broken_not_an_error(self):
        self.broken(always_on=False)
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            self.assertEqual(self.values()["B"], 1)


class BlockedPlaceTests(ScalingTestCase):
    """TW-857: Die Höchstzahl gilt immer. Belegt ein Worker ohne Nutzen den Platz, nennt ihn die Übersicht."""

    def setUp(self):
        super().setUp()
        self.configure(high=1)
        self.settle()
        self.scale_down(self.b)
        self.task(self.a)

    def warnings(self):
        return " ".join(worker_scaling.overview()["warnings"])

    def wait(self):
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=run)

    def test_unreachable_worker_with_a_task_is_named(self):
        Worker.objects.filter(pk=self.a.pk).update(reachable=False, always_on=True, state_changed_at=None)
        self.wait()
        self.assertEqual(self.settle(), {"A": 1, "B": 0}, "Die Höchstzahl wird nicht überschritten.")
        self.assertIn("A blockiert den einzigen Platz", self.warnings())
        self.assertIn("antwortet nicht", self.warnings())
        self.assertIn("Offene Tasks", self.warnings())
        self.assertIn("Pod und Adresse prüfen", self.warnings())
        self.assertTrue(TaskWorkerBinding.objects.filter(worker=self.a).exists(), "Nichts wird aufgeräumt.")

    def test_disturbed_worker_with_a_task_names_its_configuration(self):
        self.wait()
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            self.assertEqual(self.settle(), {"A": 1, "B": 0})
            warnings = self.warnings()
        self.assertIn("A blockiert den einzigen Platz", warnings)
        self.assertIn("seine Konfiguration berichtigen", warnings)
        self.assertNotIn("Pod und Adresse prüfen", warnings)

    def test_worker_switched_off_by_hand_with_a_task_is_named(self):
        Worker.objects.filter(pk=self.a.pk).update(operating_state=OFF, state_automatic=False)
        self.wait()
        self.assertEqual(self.settle(), {"A": 1, "B": 0})
        self.assertIn("A blockiert den einzigen Platz", self.warnings())
        self.assertIn("von Hand ausgeschaltet", self.warnings())
        self.assertIn("„Normalbetrieb“", self.warnings())

    def failed_wake(self, **fields):
        """A schläft, ein Lauf wartet seit einer Stunde und hat A vergeblich geweckt."""
        long_ago = timezone.now() - timedelta(hours=1)
        Worker.objects.filter(pk=self.a.pk).update(
            **{"reachable": False, "status_checked_at": long_ago, "state_changed_at": None, **fields})
        run = AgentExecutionRun.objects.create(
            title="T", status="PENDING", worker=self.a, resume_context={"wake_attempted": True},
        )
        entry = WorkerQueueEntry.objects.create(run=run)
        WorkerQueueEntry.objects.filter(pk=entry.pk).update(arrived_at=long_ago)
        return run

    def test_worker_that_does_not_wake_up_is_named_but_stays_in_use(self):
        run = self.failed_wake()
        self.assertEqual(self.settle(), {"A": 1, "B": 0})
        self.assertIn("A blockiert den einzigen Platz", self.warnings())
        self.assertIn("trotz Wecken nicht", self.warnings())
        self.assertNotIn("Seine Plätze zählen nicht", self.warnings())
        self.assertEqual(self.states(), {"A": ACTIVE, "B": OFF}, "Nur anzeigen, nichts ausschalten.")
        run.resume_context = {}
        run.save()
        self.assertNotIn("blockiert", self.warnings(), "Ein schlafender Worker ist kein Ausfall.")

    def test_a_wake_shared_with_other_runs_counts_for_every_waiting_run(self):
        """TW-743: Je Weckabstand weckt nur einer. Der wartende Lauf selbst hat dann keinen eigenen Versuch."""
        now = timezone.now()
        run = self.failed_wake(last_wake_at=now - timedelta(minutes=1), wake_since=now - timedelta(minutes=1))
        for context in ({}, {"wake_attempted": True}):
            AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context=context)
            self.assertNotIn("blockiert", self.warnings(), "Der erste Versuch ist erst eine Minute her.")
        AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={})
        Worker.objects.filter(pk=self.a.pk).update(wake_since=now - timedelta(minutes=20))
        self.assertIn("trotz Wecken nicht", self.warnings())
        Worker.objects.filter(pk=self.a.pk).update(last_wake_at=timezone.now() - timedelta(hours=2))
        self.assertNotIn("blockiert", self.warnings(), "Dieser Versuch lag vor dem Lauf.")

    def test_an_open_job_from_an_earlier_outage_does_not_shorten_the_time_to_start(self):
        now = timezone.now()
        run = self.failed_wake(last_wake_at=now, wake_since=now - timedelta(minutes=1))
        WorkerQueueEntry.objects.filter(run=run).update(state=ASSIGNED, worker=self.a)
        AgentExecutionRun.objects.filter(pk=run.pk).update(
            worker_job_id=run.pk.hex,
            resume_context={worker_queue.JOB_WAKE_SINCE: (now - timedelta(hours=1)).isoformat()},
        )
        self.assertNotIn("trotz Wecken nicht", self.warnings())
        Worker.objects.filter(pk=self.a.pk).update(wake_since=now - timedelta(minutes=20))
        self.assertIn("trotz Wecken nicht", self.warnings())

    def test_failed_wake_is_named_only_after_the_time_to_start(self):
        run = self.failed_wake()
        now = timezone.now()
        WorkerQueueEntry.objects.filter(run=run).update(arrived_at=now)
        self.assertNotIn("blockiert", self.warnings(), "Der Lauf wartet erst kurz.")
        WorkerQueueEntry.objects.filter(run=run).update(arrived_at=now - timedelta(hours=1))
        self.assertIn("blockiert", self.warnings())
        Worker.objects.filter(pk=self.a.pk).update(status_checked_at=now)
        self.assertNotIn("blockiert", self.warnings(), "A hat gerade noch geantwortet.")
        Worker.objects.filter(pk=self.a.pk).update(status_checked_at=now - timedelta(hours=1), reachable=True)
        self.assertNotIn("blockiert", self.warnings())

    def test_running_run_with_an_old_failed_wake_gives_no_hint(self):
        run = self.failed_wake()
        self.assertIn("blockiert", self.warnings())
        WorkerQueueEntry.objects.filter(run=run).update(state=ASSIGNED, worker=self.a)
        self.assertNotIn("blockiert", self.warnings())

    def outage(self, *, running, bound):
        """A fällt aus. Der Lauf wartet auf A oder läuft dort schon, mit oder ohne Task auf A."""
        long_ago = timezone.now() - timedelta(hours=1)
        TaskWorkerBinding.objects.all().delete()
        AgentExecutionRun.objects.all().delete()
        Worker.objects.filter(pk=self.b.pk).update(operating_state=OFF, state_automatic=True, reachable=True)
        Worker.objects.filter(pk=self.a.pk).update(
            operating_state=ACTIVE, state_automatic=False, reachable=False, status_checked_at=long_ago,
            started_at=None, state_changed_at=None,
        )
        self.a.refresh_from_db()
        run = AgentExecutionRun.objects.create(
            title="T", status="PENDING", worker=self.a, task=self.task(self.a) if bound else None,
            worker_job_id="job" if running else "", started_at=long_ago if running else None,
        )
        WorkerQueueEntry.objects.create(
            run=run, worker=self.a if running or bound else None, worker_bound=bound,
            state=ASSIGNED if running else WAITING,
        )
        WorkerQueueEntry.objects.update(arrived_at=long_ago)
        if running:
            self.assertIsNone(worker_repair.probe_job(run, resume=True))
        elif WorkerService(self.a).can_wake():
            AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context={"wake_attempted": True})
        run.refresh_from_db()
        return run

    def probe(self, run, minutes=0):
        """Nächste Wiederaufnahme, vorher vergeht Zeit."""
        now = timezone.now() + timedelta(minutes=minutes)
        with patch.object(timezone, "now", return_value=now):
            worker_repair.probe_job(run, resume=True)
            run.refresh_from_db()
            worker_scaling.tick()
            self.assertEqual(worker_scaling.overview()["error"], "")
            return self.warnings()

    def test_every_outage_ends_in_a_replacement_or_a_hint(self):
        asleep, silent = "trotz Wecken nicht", "Pod und Adresse prüfen"
        for wol, running, bound, hint in (
            (True, False, False, asleep), (True, False, True, asleep),
            (True, True, False, asleep), (True, True, True, asleep),
            (False, False, False, ""), (False, False, True, silent),
            (False, True, False, silent), (False, True, True, silent),
        ):
            with self.subTest(wol=wol, running=running, bound=bound), override_settings(
                WOL_ENABLED=wol, CLI_WORKER_ENABLED=True,
            ):
                run = self.outage(running=running, bound=bound)
                later = timezone.now() + worker_scaling.DEMAND_FOR + timedelta(minutes=1)
                with patch.object(timezone, "now", return_value=later):
                    history = []
                    for _ in range(6):
                        self.tick()
                        history.append(self.values())
                    warnings = self.warnings()
                self.assertLessEqual(max(sum(values.values()) for values in history), 1, history)
                self.assertEqual(history[-1], {"A": 1, "B": 0} if hint else {"A": 0, "B": 1}, history)
                if hint:
                    self.assertIn("A blockiert den einzigen Platz", warnings)
                    self.assertIn(hint, warnings)
                    self.assertIn("die Höchstzahl erhöhen", warnings)
                else:
                    self.assertNotIn("blockiert", warnings)
                run.refresh_from_db()
                self.assertEqual((run.status, run.worker_job_id), ("PENDING", "job" if running else ""))

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_running_job_is_named_only_after_the_time_to_start_and_until_an_answer(self):
        run = self.outage(running=True, bound=True)
        self.assertNotIn("blockiert", self.warnings(), "Eben erst geweckt.")
        self.assertNotIn("blockiert", self.probe(run, 10))
        # Weitere Weckversuche beginnen die Frist nicht neu.
        self.assertIn("blockiert", self.probe(run, 16))
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=200, json=Mock(return_value={"state": "RUNNING"}))
        self.assertNotIn("blockiert", self.probe(run, 17))
        self.get.side_effect = requests.ConnectionError()
        self.assertNotIn("blockiert", self.probe(run, 18), "Ein neuer Ausfall hat eine neue Frist.")
        self.assertIn("blockiert", self.probe(run, 34))

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_wake_note_and_open_start_are_kept_independently(self):
        run = self.outage(running=True, bound=True)
        since = run.resume_context["job_wake_since"]
        started = timezone.now() - timedelta(minutes=1)
        kept = {"timeout_sec": 600, "start_open_since": started.isoformat()}
        for name, opened, answer, expected in (
            ("weiter aus", started, None, {**kept, "job_wake_since": since}),
            ("läuft", started, (200, {"state": "RUNNING"}), {"timeout_sec": 600}),
            ("noch unbekannt", started, (404, {}), kept),
            ("Frist abgelaufen", started - timedelta(days=1), None, {**kept, "job_wake_since": since}),
        ):
            with self.subTest(name):
                context = {**kept, "start_open_since": opened.isoformat(), "job_wake_since": since}
                if "start_open_since" in expected:
                    expected = {**expected, "start_open_since": opened.isoformat()}
                AgentExecutionRun.objects.filter(pk=run.pk).update(resume_context=context)
                run.refresh_from_db()
                self.get.side_effect = None if answer else requests.ConnectionError()
                if answer:
                    self.get.return_value = Mock(status_code=answer[0], json=Mock(return_value=answer[1]))
                worker_repair.probe_job(run, resume=True)
                run.refresh_from_db()
                self.assertEqual(run.resume_context, expected)

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_refused_job_forgets_the_wake_note(self):
        run = self.outage(running=True, bound=True)
        self.assertIn("job_wake_since", run.resume_context)
        worker_queue.defer_busy(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.worker_job_id, "")
        self.assertNotIn("job_wake_since", run.resume_context, "Der nächste Job beginnt eine eigene Frist.")

    def occupy(self, **fields):
        """Setzt A zurück und belegt den einen Platz wie beschrieben. `job`: laufender Job statt offenem Task."""
        long_ago = timezone.now() - timedelta(hours=1)
        job, work = fields.pop("job", False), fields.pop("work", True)
        AgentExecutionRun.objects.all().delete()
        TaskWorkerBinding.objects.all().delete()
        Worker.objects.update(wanted_until=None)
        Worker.objects.filter(pk=self.b.pk).update(
            operating_state=OFF, state_automatic=True, reachable=True, capabilities=["jobs", "verify", "extra"],
            state_changed_at=timezone.now() - STEP,
        )
        Worker.objects.filter(pk=self.a.pk).update(**{
            "operating_state": ACTIVE, "state_automatic": False, "reachable": True, "always_on": False,
            "token_rejected": False, "status_checked_at": long_ago, "started_at": None, "state_changed_at": None,
            **fields,
        })
        if job:
            run = AgentExecutionRun.objects.create(
                title="T", status="PENDING", worker=self.a, worker_job_id="job", started_at=long_ago,
            )
            WorkerQueueEntry.objects.create(run=run, worker=self.a, state=ASSIGNED)
        elif work:
            self.task(self.a)

    def demand(self, kind):
        """Arbeit, die nur B übernehmen kann. Sie versucht A deshalb nie zu wecken."""
        if kind == "Aufruf":
            Worker.objects.filter(pk=self.b.pk).update(wanted_until=timezone.now() + timedelta(minutes=5))
            return
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        if kind == "Fähigkeit":
            WorkerQueueEntry.objects.create(run=run, required_capability="extra")
        else:
            project = Project.objects.create(name="Q")
            self.b.projects.set([project])
            WorkerQueueEntry.objects.create(run=run, project=project)

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_whoever_takes_the_place_is_named_with_the_reason(self):
        silent = {"reachable": False}
        task, job = "Offene Tasks sind an den Worker gebunden", "läuft oder startet noch ein KI-Lauf"
        rows = (
            ("schläft oder ausgefallen, Task", silent, ("A blockiert", "schläft oder ausgefallen", task)),
            ("schläft oder ausgefallen, Job", {**silent, "job": True}, ("A blockiert", "schläft oder ausgefallen", job)),
            ("ausgefallen ohne Weckweg", {**silent, "always_on": True}, ("A blockiert", "Pod und Adresse", task)),
            ("Token falsch", {**silent, "token_rejected": True}, ("A blockiert", "das Token abgleichen", task)),
            ("von Hand aus", {"operating_state": OFF}, ("A blockiert", "von Hand ausgeschaltet", task)),
            ("von Hand geleert", {"operating_state": DRAINING, "work": False}, ("Belegt von: A (wird von Hand geleert",)),
            ("startet noch", {**silent, "started_at": timezone.now()}, ("Belegt von: A", task)),
            ("noch nicht geprüft", {"reachable": None}, ("Belegt von: A", task)),
            ("gesund, Task", {}, ("Belegt von: A", task)),
            ("gesund, Job", {"job": True}, ("Belegt von: A", job)),
            ("gesund, anderer Aufruf", {"work": False, "wanted_until": timezone.now() + timedelta(minutes=5)},
             ("Belegt von: A (wird für andere Arbeit gebraucht",)),
        )
        for name, fields, hints in rows:
            for kind in ("Fähigkeit", "Projekt", "Aufruf"):
                with self.subTest(name, kind=kind):
                    self.occupy(**fields)
                    self.demand(kind)
                    warnings = self.warnings()
                    for hint in hints:
                        self.assertIn(hint, warnings)
                    self.assertNotIn("trotz Wecken", warnings, "Niemand hat A geweckt.")
                    self.assertEqual("A blockiert" in warnings, "A blockiert" in hints)
                    self.assertEqual(warnings.count("Belegt von"), int("A blockiert" not in hints))
                    self.assertEqual(self.values()["B"], 0)

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_busy_worker_that_stops_responding_blocks_the_only_place(self):
        self.occupy(busy_until_next_status=True)
        Worker.objects.filter(pk=self.a.pk).update(reachable=False)
        self.wait()
        self.assertEqual(self.settle(), {"A": 1, "B": 0})
        warnings = self.warnings()
        self.assertIn("A blockiert den einzigen Platz", warnings)
        self.assertIn("schläft oder ausgefallen", warnings)
        self.assertIn("Offene Tasks", warnings)

    def test_unchecked_worker_with_a_task_has_no_confirmed_slot(self):
        self.occupy(reachable=None)
        self.wait()
        self.assertIn("Belegt von: A", self.warnings())

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_sleeping_worker_is_skipped_when_a_matching_worker_is_reachable(self):
        self.occupy(reachable=False)
        self.configure(high=2)
        self.worker("C", ADDRESS_C)
        Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, busy_until_next_status=True)
        self.task(self.b)
        self.wait()
        self.assertIn("A blockiert", self.warnings())

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_waiting_run_cannot_use_its_worker_during_retry(self):
        for reason in ("wake_attempted", "capability_wait", "retry_busy"):
            with self.subTest(reason):
                self.occupy(reachable=reason == "retry_busy")
                run = AgentExecutionRun.objects.create(
                    title="T", status="PENDING", worker=self.a, poll_heartbeat_at=timezone.now(),
                    resume_context={reason: True},
                )
                WorkerQueueEntry.objects.create(run=run)
                self.assertIn("A blockiert" if reason != "retry_busy" else "Belegt von: A", self.warnings())

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_sleeping_worker_without_blocked_work_gives_no_hint(self):
        self.occupy(reachable=False)
        self.assertEqual(self.warnings(), "")

    @override_settings(WOL_ENABLED=True, CLI_WORKER_ENABLED=True)
    def test_each_of_several_places_is_named(self):
        self.occupy(reachable=False)
        third = self.worker("C", ADDRESS_C)
        self.configure(high=2)
        self.task(third)
        self.demand("Fähigkeit")
        self.assertIn("A blockiert einen von 2 Plätzen", self.warnings())
        self.assertIn("Belegt von: C (", self.warnings())

    def test_healthy_worker_blocks_nothing(self):
        self.assertNotIn("blockiert", self.warnings())

    def test_free_place_or_missing_replacement_gives_no_hint(self):
        Worker.objects.filter(pk=self.a.pk).update(reachable=False, always_on=True, state_changed_at=None)
        self.configure(high=2)
        self.assertNotIn("blockiert", self.warnings())
        self.configure(high=1)
        self.assertIn("blockiert", self.warnings())
        self.b.delete()
        self.assertNotIn("blockiert", self.warnings())

    def test_without_scaling_nothing_changes(self):
        Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, state_automatic=False)
        Worker.objects.filter(pk=self.a.pk).update(reachable=False)
        self.configure(high=1, enabled=False)
        before = self.states()
        self.tick()
        self.assertEqual(self.states(), before)
        self.assertEqual(worker_scaling.overview()["warnings"], [])


class ReplacementTests(ScalingTestCase):
    """TW-857: Ein Ersatz startet erst, wenn der bisherige Worker wirklich 0 meldet."""

    def test_sum_never_exceeds_the_maximum(self):
        self.worker("C", ADDRESS_C)
        broken = {
            "Token": {"reachable": False, "token_rejected": True},
            "Ausfall": {"reachable": False, "always_on": True, "state_changed_at": None},
            "Fähigkeit": {"capabilities": []},
        }
        for high in (1, 2):
            for name, fields in broken.items():
                with self.subTest(name, high=high):
                    Worker.objects.update(
                        reachable=True, token_rejected=False, always_on=False, capabilities=["jobs", "verify"],
                        operating_state=ACTIVE, state_automatic=False,
                    )
                    self.configure(low=1, high=high)
                    self.settle()
                    Worker.objects.filter(pk=self.a.pk).update(**fields)
                    for _ in range(high):
                        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
                        WorkerQueueEntry.objects.create(run=run, required_capability="verify")
                    history = [self.values()]
                    for _ in range(5):
                        self.tick()
                        history.append(self.values())
                    self.assertLessEqual(max(sum(values.values()) for values in history), high, history)
                    self.assertEqual(history[-1]["B"], 1, history)
                    AgentExecutionRun.objects.all().delete()

    def test_unwakeable_worker_does_not_take_the_place_back(self):
        """Eine MAC allein macht nicht weckbar: Betriebsprofil und Adressfreigabe entscheiden mit."""
        for name, options in (
            ("Profil ohne Wake-on-LAN", {"WOL_ENABLED": False}),
            ("Adresse nicht freigegeben", {"WOL_ENABLED": True, "WORKER_ALLOWED_URLS": [ADDRESS_B]}),
        ):
            with self.subTest(name), override_settings(**options):
                Worker.objects.update(reachable=True, operating_state=ACTIVE, state_automatic=False)
                self.configure(low=1, high=1)
                self.settle()
                Worker.objects.filter(pk=self.a.pk).update(wol_mac="02:00:00:00:00:01")
                run = AgentExecutionRun.objects.create(title="T", status="PENDING")
                WorkerQueueEntry.objects.create(run=run, required_capability="verify")
                history = []
                for _ in range(10):
                    # A antwortet auch nach jedem neuen Start nicht.
                    Worker.objects.filter(pk=self.a.pk).exclude(operating_state=OFF).update(reachable=False)
                    self.tick()
                    history.append(self.values())
                self.assertLessEqual(max(sum(values.values()) for values in history), 1, history)
                self.assertEqual([values["B"] for values in history[4:]], [1] * 6, history)
                run.delete()

    def draining(self):
        """A läuft leer und belegt den einen Platz noch. B und C sind aus, B steht in der Reihenfolge vorn."""
        self.worker("C", ADDRESS_C)
        self.configure(high=2)
        self.settle()
        Worker.objects.filter(pk=self.a.pk).update(
            operating_state=DRAINING, state_automatic=True, state_changed_at=timezone.now(), capabilities=[],
        )

    def test_healthy_worker_gets_the_place_before_a_failed_one(self):
        self.draining()
        Worker.objects.filter(name="B").update(reachable=False, token_rejected=True)
        for _ in range(2):
            run = AgentExecutionRun.objects.create(title="T", status="PENDING")
            WorkerQueueEntry.objects.create(run=run, required_capability="verify")
        self.assertEqual(self.values(), {"A": 1, "B": 0, "C": 1})

    def test_requested_worker_gets_the_place_first(self):
        self.draining()
        Worker.objects.filter(name="C").update(wanted_until=timezone.now() + timedelta(minutes=5))
        for _ in range(2):
            run = AgentExecutionRun.objects.create(title="T", status="PENDING")
            WorkerQueueEntry.objects.create(run=run, required_capability="verify")
        self.assertEqual(self.values(), {"A": 1, "B": 0, "C": 1})

    def test_free_place_starts_the_replacement_at_once(self):
        self.configure(high=2)
        self.settle()
        Worker.objects.filter(pk=self.a.pk).update(capabilities=[])
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=run, required_capability="verify")
        self.assertEqual(self.values()["B"], 1)


class HoldingTests(ScalingTestCase):
    """Jeder Grund aus hold_reasons hält, nicht nur die, die das Ausschalten von Hand verhindern."""

    def assertHeld(self, code):
        self.assertIn(code, [reason.code for reason in worker_bindings.hold_reasons(self.b)])
        for state, automatic in ((ACTIVE, False), (DRAINING, True), (OFF, True), (OFF, False)):
            Worker.objects.filter(pk=self.b.pk).update(
                operating_state=state, state_automatic=automatic, state_changed_at=timezone.now() - STEP,
            )
            self.configure(high=1)
            self.assertEqual(self.values()["B"], 1, (state, automatic))
            self.assertEqual(self.settle()["B"], 1, (state, automatic))

    def setUp(self):
        super().setUp()
        self.configure()
        self.tick()

    def test_running_run(self):
        AgentExecutionRun.objects.create(title="T", status="PENDING", worker=self.b, started_at=timezone.now())
        self.assertHeld("RUNNING")

    def test_waiting_bound_run(self):
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=run, worker=self.b, worker_bound=True)
        self.assertHeld("WAITING")

    def test_direct_run(self):
        WorkerDirectRun.objects.create(worker=self.b, expires_at=timezone.now() + timedelta(minutes=5))
        self.assertHeld("DIRECT_RUN")

    def test_repo_setup(self):
        WorkerRepoSetup.objects.create(
            worker=self.b, project=Project.objects.create(name="P"), started_at=timezone.now(), status="RUNNING",
        )
        self.assertHeld("REPO_SETUP")

    def test_binding_with_unknown_state(self):
        self.task(self.b)
        self.assertHeld("BINDING")
        self.assertHeld("UNKNOWN")

    def test_unpublished_changes_and_cleanup_of_a_finished_task(self):
        task = self.task(self.b)
        Task.objects.filter(pk=task.pk).update(status="DONE")
        TaskWorkerBinding.objects.update(unpublished="YES", checked_at=timezone.now())
        self.assertHeld("UNPUBLISHED")
        TaskWorkerBinding.objects.update(unpublished="NO")
        self.assertHeld("CLEANUP")

    def test_retired_worktree(self):
        RetiredWorktree.objects.create(
            worker=self.b, address=ADDRESS_B, repo_path="/repos/demo", branch="ai/tw-1",
        )
        self.assertHeld("CLEANUP")

    def test_running_apex_job_holds_the_workers_that_can_run_it(self):
        stage = ProjectStage.objects.create(project=Project.objects.create(name="P"), name="S")
        Worker.objects.filter(pk=self.b.pk).update(capabilities=["jobs", "apex"], operating_state=DRAINING,
                                                   state_automatic=True)
        job = ApexJob.objects.create(stage=stage, kind="IMPORT")
        self.b.refresh_from_db()
        self.assertEqual([reason.code for reason in worker_bindings.hold_reasons(self.b)], ["DEPLOYMENT"])
        self.assertFalse(any(reason.blocks_off for reason in worker_bindings.hold_reasons(self.b)))
        self.assertEqual(worker_bindings.hold_reasons(self.a), [])
        self.assertEqual(self.settle()["B"], 1)
        ApexJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(worker_bindings.hold_reasons(self.b), [])

    def test_running_container_job_holds_the_first_worker(self):
        stage = ProjectStage.objects.create(project=Project.objects.create(name="P"), name="S")
        self.task(self.b)
        ContainerJob.objects.create(stage=stage, kind="DEPLOY")
        self.assertEqual([reason.code for reason in worker_bindings.hold_reasons(self.a)], ["DEPLOYMENT"])
        self.assertEqual(self.settle(), {"A": 1, "B": 1})
        ContainerJob.objects.update(status="DONE")
        self.assertEqual(self.settle(), {"A": 0, "B": 1})

    def test_job_keeps_a_worker_switched_off_by_hand_only_if_it_was_running_before(self):
        self.task(self.b)
        Worker.objects.filter(pk=self.a.pk).update(capabilities=["jobs", "apex"])
        stage = ProjectStage.objects.create(project=Project.objects.create(name="P"), name="S")
        running = {
            "Container": lambda: ContainerJob.objects.create(stage=stage, kind="DEPLOY"),
            "APEX": lambda: ApexJob.objects.create(stage=stage, kind="IMPORT"),
            "Vorschau": lambda: self.apex_preview(stage),
        }
        for name, start in running.items():
            with self.subTest(name):
                self.set_state(self.a, ACTIVE)
                job = start()
                field = "next_attempt_at" if name == "Vorschau" else "created_at"
                type(job).objects.filter(pk=job.pk).update(**{field: getattr(job, field) - 2 * STEP})
                self.set_state(self.a, OFF)
                self.later()
                self.assertEqual(self.values()["A"], 1)
                job.delete()
                self.assertEqual(self.values()["A"], 0)
                job = start()
                self.assertEqual(self.values()["A"], 0, "Später gestartete Aufträge nutzen ihn nicht.")
                job.delete()

    def apex_preview(self, stage):
        return ApexPreview.objects.create(
            stage=stage, slot=0, app_id=100, pr_number=1, commit_sha="a" * 40, status="running",
            next_attempt_at=timezone.now() + services_apex_preview.CLAIM_FOR,
        )

    def test_running_apex_preview_holds(self):
        stage = ProjectStage.objects.create(project=Project.objects.create(name="P"), name="S")
        preview = self.apex_preview(stage)
        Worker.objects.filter(pk=self.b.pk).update(capabilities=["jobs", "apex"])
        self.b.refresh_from_db()
        self.assertEqual([reason.code for reason in worker_bindings.hold_reasons(self.b)], ["DEPLOYMENT"])
        self.assertEqual(worker_bindings.hold_reasons(self.a), [])
        ApexPreview.objects.filter(pk=preview.pk).update(next_attempt_at=timezone.now())
        self.assertEqual(worker_bindings.hold_reasons(self.b), [])


class FixedCallTests(ScalingTestCase):
    """Staging-Deploy, Promotion und Vorschau-Start sprechen einen festen Worker direkt an."""

    CALLS = (cicd.deploy_staging_on_worker, cicd.promote_staging_on_worker)

    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(
            DEPLOY_ALLOWED_HOSTS=["a.example.org", "b.example.org"],
            REGISTRY_BASE_URL="https://registry.example.org", REGISTRY_NAMESPACE="team",
        ))
        self.status = self.enterContext(patch.object(WorkerService, "get_status", return_value={
            "is_awake": True, "capabilities": ["preview"]}))
        self.post = self.enterContext(patch.object(cicd.requests, "post"))
        self.reply = Mock(status_code=200, json=Mock(return_value={"success": True, "message": "OK"}))
        self.post.side_effect = self.answer
        self.during = None
        self.task(self.b)  # B hält, A ist damit überzählig.

    def answer(self, *args, **kwargs):
        self.during = self.settle()
        return self.reply

    def test_worker_stays_on_during_the_call(self):
        self.configure()
        for call in self.CALLS:
            for reply in (self.reply, OSError("Verbindung weg")):
                with self.subTest(call=call.__name__, reply=reply):
                    Worker.objects.update(operating_state=ACTIVE, state_automatic=False)
                    self.during = None

                    def answer(*args, **kwargs):
                        self.answer()
                        if isinstance(reply, Exception):
                            raise reply
                        return reply

                    self.post.side_effect = answer
                    self.assertEqual(call()["success"], reply is self.reply)
                    self.assertEqual(self.during, {"A": 1, "B": 1})
                    self.assertFalse(WorkerDirectRun.objects.exists())
                    self.assertEqual(self.settle(), {"A": 0, "B": 1})

    def test_record_outlives_the_time_limit_of_the_call(self):
        self.configure()
        limits = []

        def answer(*args, **kwargs):
            record = WorkerDirectRun.objects.get()
            limits.append((record.expires_at - timezone.now()).total_seconds() - kwargs["timeout"])
            return self.reply

        self.post.side_effect = answer
        for call in self.CALLS:
            self.assertTrue(call()["success"])
        self.assertEqual(len(limits), 2)
        self.assertGreater(min(limits), 60)

    def test_automatically_switched_off_worker_is_requested(self):
        self.configure()
        for call in self.CALLS:
            with self.subTest(call=call.__name__):
                self.scale_down(self.a)
                Worker.objects.update(wanted_until=None)
                self.tick()
                self.assertEqual(self.values()["A"], 0)
                result = call()
                self.assertFalse(result["success"])
                self.assertIn("startet bei Bedarf", result["message"])
                self.assertIn("erneut versuchen", result["message"])
                self.assertEqual(self.values()["A"], 1)
        self.post.assert_not_called()

    def test_without_scaling_nothing_changes(self):
        self.configure(enabled=False)
        self.post.side_effect = lambda *args, **kwargs: (
            self.assertFalse(WorkerDirectRun.objects.exists()) or self.reply)
        for state in (ACTIVE, DRAINING):
            self.set_state(self.a, state)
            for call in self.CALLS:
                with patch.object(worker_queue, "lock_queue") as lock:
                    self.assertTrue(call()["success"])
                lock.assert_not_called()
                self.assertTrue(self.post.call_args.args[0].startswith(ADDRESS_A), "Keine Umleitung.")

    def test_switched_off_by_hand_is_neither_requested_nor_redirected(self):
        self.set_state(self.a, OFF)
        self.status.return_value = {"is_awake": False}
        for enabled in (False, True):
            self.configure(enabled=enabled)
            for call in self.CALLS:
                message = call()["message"]
                self.assertIn("absichtlich", message)
                self.assertNotIn("erneut versuchen", message)
        self.post.assert_not_called()
        self.a.refresh_from_db()
        self.assertIsNone(self.a.wanted_until)
        self.assertFalse(WorkerDirectRun.objects.exists())

    def start_preview(self):
        return pr_previews._worker("preview/pr-start", {"slug": "pr-test", "repo_path": ""}, wake=True)

    def test_starting_preview_holds_its_worker(self):
        Worker.objects.filter(pk=self.a.pk).update(capabilities=["preview"])
        self.configure()
        result = self.start_preview()
        self.assertTrue(result["success"], result)
        self.assertEqual(self.during, {"A": 1, "B": 1})
        self.assertFalse(WorkerDirectRun.objects.exists())

    def test_preview_worker_switched_off_after_its_selection_is_requested(self):
        Worker.objects.filter(pk=self.a.pk).update(capabilities=["preview"])
        self.configure()
        original = worker_selection.special_worker

        def select(*args, **kwargs):
            result = original(*args, **kwargs)
            self.scale_down(self.a)
            return result

        with patch.object(worker_selection, "special_worker", side_effect=select):
            result = self.start_preview()
        self.assertTrue(result["retryable"], result)
        self.post.assert_not_called()
        self.a.refresh_from_db()
        self.assertIsNotNone(self.a.wanted_until)


class ShrinkTests(ScalingTestCase):
    def test_worker_is_drained_checked_again_and_only_then_reported_with_zero(self):
        self.configure()
        worker_scaling.tick()
        self.assertEqual((self.states(), self.values()), ({"A": ACTIVE, "B": DRAINING}, {"A": 1, "B": 1}))
        worker_scaling.tick()  # Der zweite Gunicorn-Prozess taktet kurz danach.
        self.assertEqual((self.states()["B"], self.values()["B"]), (DRAINING, 1))
        self.later()
        worker_scaling.tick()
        self.assertEqual((self.states(), self.values()), ({"A": ACTIVE, "B": OFF}, {"A": 1, "B": 0}))

    def test_work_seen_while_draining_restarts_the_check(self):
        self.task(self.a)
        self.configure(high=1)
        self.tick()
        direct = WorkerDirectRun.objects.create(worker=self.b, expires_at=timezone.now() + timedelta(minutes=5))
        worker_scaling.tick()
        direct.delete()
        worker_scaling.tick()
        self.assertEqual((self.states()["B"], self.values()["B"]), (DRAINING, 1))
        self.later()
        self.tick()
        self.assertEqual(self.values()["B"], 0)

    def test_recheck_waits_at_least_one_tick(self):
        self.assertGreaterEqual(worker_scaling.RECHECK_AFTER.total_seconds(), automation.WATCHDOG_SECONDS)
        self.assertGreater(worker_scaling.STALE_AFTER.total_seconds(), 2 * automation.WATCHDOG_SECONDS)

    def test_background_tick_of_the_queue_drives_the_scaling(self):
        self.configure()
        worker_queue.tick()
        self.assertEqual(self.states(), {"A": ACTIVE, "B": DRAINING})
        self.assertIsNotNone(SystemSettings.get_solo().worker_scaling_checked_at)


class GrowTests(ScalingTestCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.settle()
        self.assertEqual(self.states(), {"A": ACTIVE, "B": OFF})

    def test_unreachable_worker_returns_to_one_and_takes_the_waiting_run(self):
        Worker.objects.update(wol_mac="")
        project = Project.objects.create(name="P")
        project.workers.add(self.b)
        run = self.enqueue(Task.objects.create(title="T", project=project, status="IN_PROGRESS"))
        run.refresh_from_db()
        self.assertEqual((run.status, self.entry(run).state), ("PENDING", WAITING))
        self.assertIn("automatischen Skalieren", run.summary)
        self.assertEqual(self.values()["B"], 1, "Der Endpunkt wartet nicht auf den nächsten Takt.")
        worker_queue.tick()
        self.b.refresh_from_db()
        self.assertEqual((self.b.operating_state, self.b.state_automatic), (ACTIVE, False))
        self.assertEqual((self.values()["B"], self.entry(run).state), (1, WAITING))
        self.get.side_effect = None
        self.get.return_value = status_reply()
        worker_queue.tick()
        self.assertEqual((self.entry(run).state, self.entry(run).worker_id), (ASSIGNED, self.b.pk))

    def test_bound_run_brings_its_worker_back(self):
        run = AgentExecutionRun.objects.create(title="T", status="PENDING")
        WorkerQueueEntry.objects.create(run=run, worker=self.b, worker_bound=True)
        self.assertEqual(self.values()["B"], 1)
        self.tick()
        self.assertEqual(self.states()["B"], ACTIVE)

    def test_direct_call_fails_with_reason_and_starts_the_worker(self):
        project = Project.objects.create(name="P")
        project.workers.add(self.a)
        self.scale_down(self.a)
        Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, state_automatic=False)
        self.assertEqual(self.settle(), {"A": 0, "B": 1})
        result = WorkerService().execute_cli(cli="agy", prompt="Test", project=project)
        self.assertFalse(result["success"])
        self.assertIn("startet bei Bedarf", result["error"])
        self.assertEqual(self.values(), {"A": 1, "B": 1})
        self.tick()
        self.assertEqual(self.states()["A"], ACTIVE)
        Worker.objects.filter(pk=self.a.pk).update(wanted_until=timezone.now())
        self.assertEqual(sum(self.settle().values()), 1)

    def test_fixed_paths_of_the_first_worker_bring_it_back(self):
        self.scale_down(self.a)
        Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, state_automatic=False)
        self.assertEqual(self.values()["A"], 0)
        result = WorkerService().wake()
        self.assertFalse(result["is_awake"])
        self.assertIn("startet bei Bedarf", result["message"])
        self.assertEqual(self.values()["A"], 1)
        Worker.objects.filter(pk=self.a.pk).update(wanted_until=None)
        self.assertIn("startet bei Bedarf", WorkerService().ensure_awake()["message"])
        self.assertEqual(self.values()["A"], 1)

    def test_request_leaves_workers_closed_by_hand_alone(self):
        self.set_state(self.a, OFF)
        self.b.refresh_from_db()
        worker_scaling.request([self.a, self.b])
        wanted = dict(Worker.objects.values_list("name", "wanted_until"))
        self.assertIsNone(wanted["A"])
        self.assertIsNotNone(wanted["B"])
        Worker.objects.update(wanted_until=None)
        Worker.objects.filter(pk=self.b.pk).update(state_automatic=False)
        worker_scaling.request([self.b])  # Inzwischen von Hand ausgeschaltet.
        self.assertFalse(Worker.objects.exclude(wanted_until=None).exists())

    def test_new_run_without_queue_requests_only_if_it_starts_now(self):
        self.scale_down(self.a)
        with self.assertRaises(worker_selection.WorkerClosed):
            worker_queue.worker_for_new_run()
        self.assertFalse(Worker.objects.exclude(wanted_until=None).exists())
        with self.assertRaises(worker_selection.WorkerClosed):
            worker_queue.worker_for_new_run(start=True)
        self.assertEqual(Worker.objects.exclude(wanted_until=None).get(), self.a)

    def test_request_beyond_the_maximum_is_reported(self):
        self.task(self.a)
        self.configure(high=1)
        self.settle()
        self.assertEqual(worker_scaling.overview()["warnings"], [])
        self.b.refresh_from_db()
        worker_scaling.request([self.b])
        self.assertEqual(self.values()["B"], 0)
        self.assertIn("B wird für einen Aufruf gebraucht", " ".join(worker_scaling.overview()["warnings"]))
        self.configure(high=2)
        self.assertEqual(worker_scaling.overview()["warnings"], [])

    def test_special_call_brings_a_suitable_worker_back(self):
        Worker.objects.filter(pk=self.b.pk).update(capabilities=["preview"])
        with self.assertRaises(worker_selection.SpecialWorkerError):
            worker_selection.special_worker("preview", wake=False)
        self.assertEqual(self.values()["B"], 0)
        with self.assertRaises(worker_selection.SpecialWorkerError):
            worker_selection.special_worker("preview")
        self.assertEqual(self.values()["B"], 1)

    def test_verify_run_waits_for_the_first_worker_instead_of_failing(self):
        self.scale_down(self.a)
        Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, state_automatic=False)
        with patch.object(verify_runs, "commands_for", return_value=["true"]):
            check = verify_runs.start(self.task(), "a" * 40)
        self.assertEqual((check.state, self.entry(check.execution_run).state), ("RUNNING", WAITING))
        self.assertEqual(self.values()["A"], 1)
        self.tick()
        self.assertEqual(self.states()["A"], ACTIVE)


class ExistingInstallationTests(ScalingTestCase):
    def snapshot(self):
        return list(Worker.objects.values()), SystemSettings.objects.values().get()

    def test_disabled_by_default_and_the_tick_changes_nothing(self):
        settings = SystemSettings.get_solo()
        self.assertEqual(
            (settings.worker_scaling_enabled, settings.worker_scaling_min, settings.worker_scaling_max), (False, 1, 1),
        )
        self.set_state(self.b, OFF)
        before = self.snapshot()
        with patch.object(worker_queue, "lock_queue") as lock:
            worker_scaling.tick()
        lock.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assertIn("ausgeschaltet", self.assertUnavailable())

    def test_states_set_by_hand_are_never_changed(self):
        self.set_state(self.a, OFF)
        self.set_state(self.b, DRAINING)
        self.configure()
        for _ in range(3):
            self.enqueue()
        self.tick(4)
        self.assertEqual(self.states(), {"A": OFF, "B": DRAINING})
        self.assertEqual(self.values(), {"A": 0, "B": 1})
        self.assertIn("nimmt neue Läufe an", " ".join(worker_scaling.overview()["warnings"]))

    def test_worker_switched_off_by_hand_waits_a_tick_and_never_undercuts_the_minimum(self):
        self.configure()
        self.tick()
        self.set_state(self.b, OFF)
        self.assertEqual(self.values()["B"], 1)
        self.later()
        self.assertEqual(self.values()["B"], 0)
        self.set_state(self.a, OFF)
        self.later()
        self.assertEqual(sum(self.values().values()), 1)
        self.assertEqual(self.states(), {"A": OFF, "B": OFF})

    def test_manual_choice_replaces_the_automatic_state(self):
        self.configure()
        self.settle()
        self.set_state(self.b, OFF)
        self.assertFalse(self.b.state_automatic)
        self.configure(low=2)
        self.tick(2)
        self.assertEqual(self.states()["B"], OFF)

    def test_switching_the_scaling_off_restores_normal_operation(self):
        self.worker("C", ADDRESS_C)
        self.set_state(Worker.objects.get(name="C"), OFF)
        self.configure(high=1)
        self.settle()
        self.assertEqual(self.states(), {"A": ACTIVE, "B": OFF, "C": OFF})
        self.configure(enabled=False)
        self.assertUnavailable()
        self.tick()
        self.assertEqual(self.states(), {"A": ACTIVE, "B": ACTIVE, "C": OFF})


class EndpointTests(ScalingTestCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.settle()

    def test_answer_is_flat_and_minimal(self):
        self.assertEqual(self.fetch().json(), {f"worker_{self.a.pk}": 1, f"worker_{self.b.pk}": 0})

    def test_restart_gives_the_same_value_at_once(self):
        self.task(self.a)
        first = self.fetch().content
        import importlib
        import sys

        name = worker_scaling.__name__
        self.addCleanup(sys.modules.__setitem__, name, worker_scaling)
        del sys.modules[name]
        fresh = importlib.import_module(name)
        self.addCleanup(setattr, sys.modules[__package__], "worker_scaling", worker_scaling)
        self.assertIsNot(fresh, worker_scaling)
        self.assertEqual(json.loads(first), fresh.current_values())

    def test_request_reads_only_and_calls_no_worker(self):
        self.enqueue()
        self.enqueue()
        before = (list(Worker.objects.values()), SystemSettings.objects.values().get(),
                  list(WorkerQueueEntry.objects.values()), list(AgentExecutionRun.objects.values()))
        self.get.reset_mock()
        with patch.object(worker_queue, "lock_queue") as lock:
            self.assertEqual(self.fetch().status_code, 200)
        lock.assert_not_called()
        self.get.assert_not_called()
        self.assertEqual(before, (
            list(Worker.objects.values()), SystemSettings.objects.values().get(),
            list(WorkerQueueEntry.objects.values()), list(AgentExecutionRun.objects.values()),
        ))
        for method in (self.client.post, self.client.put, self.client.delete):
            self.assertIn(method(URL, HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, (401, 403, 405))

    def test_errors_never_become_zero(self):
        secret = "geheim.example.org"
        for target, name in (
            (worker_bindings, "hold_reasons"), (worker_selection, "free_slots"),
            (worker_selection, "compatible_workers"), (worker_scaling, "_plan"),
        ):
            for error in (RuntimeError(secret), DatabaseError(secret)):
                worker_scaling._warned.clear()
                with self.subTest(name=name, error=type(error).__name__), \
                        patch.object(target, name, side_effect=error), \
                        self.assertLogs(worker_scaling.logger, "WARNING") as logs:
                    if name == "compatible_workers" and not WorkerQueueEntry.objects.exists():
                        self.enqueue_raw()
                    detail = self.assertUnavailable()
                self.assertNotIn(secret, detail + "".join(logs.output))

    def enqueue_raw(self):
        WorkerQueueEntry.objects.create(run=AgentExecutionRun.objects.create(title="T", status="PENDING"))

    def test_error_for_one_worker_gives_no_partial_answer(self):
        original = worker_bindings.hold_reasons

        def fail(worker):
            if worker.pk == self.a.pk:
                raise RuntimeError
            return original(worker)

        with patch.object(worker_bindings, "hold_reasons", side_effect=fail):
            self.assertUnavailable()

    def test_stale_or_missing_tick_is_an_error(self):
        for checked in (None, timezone.now() - worker_scaling.STALE_AFTER - timedelta(seconds=1),
                        timezone.now() + timedelta(hours=1)):
            with self.subTest(checked=checked):
                SystemSettings.objects.update(worker_scaling_checked_at=checked)
                self.assertIn("Hintergrundtakt", self.assertUnavailable())
        self.tick()
        self.assertEqual(self.fetch().status_code, 200)

    def test_failing_tick_leaves_the_state_stale(self):
        SystemSettings.objects.update(worker_scaling_checked_at=None)
        with patch.object(worker_bindings, "hold_reasons", side_effect=RuntimeError), \
                self.assertLogs("apps.ai_assistant.worker_queue", "ERROR"):
            worker_queue.tick()
        self.assertUnavailable()

    def test_polling_without_values_does_not_flood_the_log(self):
        self.configure(enabled=False)
        with self.assertNoLogs(level="INFO"), self.assertNoLogs("django.request"), self.assertNoLogs("kikokon"), \
                patch("config.middleware.api_errors.record") as record:
            self.assertUnavailable()
        record.assert_not_called()  # Sonst schlüge die Fehlerquote der API Alarm.
        self.configure()
        SystemSettings.objects.update(worker_scaling_checked_at=None)
        with self.assertLogs(level="INFO") as logs, self.assertNoLogs("django.request"), \
                self.assertNoLogs("kikokon"):
            for _ in range(5):
                self.assertUnavailable()
        self.assertEqual([(r.levelname, r.name) for r in logs.records], [("WARNING", worker_scaling.logger.name)])
        later = worker_scaling.time.monotonic() + worker_scaling.WARN_EVERY_SECONDS + 1
        with patch.object(worker_scaling.time, "monotonic", return_value=later), \
                self.assertLogs(worker_scaling.logger, "WARNING"):
            self.assertUnavailable()

    def test_without_registered_worker(self):
        Worker.objects.all().delete()
        self.assertIn("eingetragen", self.assertUnavailable())

    def test_worker_reopened_during_the_calculation_is_never_zero(self):
        original = worker_scaling._plan

        def reopen(settings):
            plan = original(settings)
            Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, state_automatic=False)
            return plan

        with patch.object(worker_scaling, "_plan", side_effect=reopen):
            self.assertEqual(self.values(), {"A": 1, "B": 1})

    def test_requires_exactly_its_own_token(self):
        for token in ("", "falsch", "fälsch", TOKEN + "x"):
            response = self.fetch(token)
            self.assertEqual(response.status_code, 401)
            self.assertNotIn(b"worker_", response.content)
        with override_settings(KIKOKON_METRICS_TOKEN="m" * 40, KIKOKON_API_TOKEN="a" * 40):
            self.assertEqual(self.fetch("m" * 40).status_code, 401)
            self.assertEqual(self.fetch("a" * 40).status_code, 401)
            self.assertEqual(self.client.get("/api/v1/tasks", HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 401)
            self.assertEqual(self.client.get("/api/v1/metrics", HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 401)

    def test_locked_without_configured_token(self):
        with override_settings(KIKOKON_SCALING_TOKEN=""):
            self.assertEqual(self.fetch("").status_code, 401)
            self.assertEqual(self.client.get(URL, HTTP_AUTHORIZATION="Bearer ").status_code, 401)
            self.assertEqual(self.client.get(URL, HTTP_X_KIKOKON_ROLE="ADMIN").status_code, 401)

    def test_token_is_compared_in_constant_time(self):
        with patch.object(worker_scaling.hmac, "compare_digest", return_value=False) as compare:
            self.assertEqual(self.fetch().status_code, 401)
        compare.assert_called_once()


class OverviewTests(ScalingTestCase):
    def overview(self, role="ADMIN"):
        return self.as_role("get", f"{URL}/overview", role)

    def test_admin_sees_values_and_the_field_for_the_cluster(self):
        self.configure()
        self.settle()
        data = self.overview().json()
        self.assertEqual((data["error"], data["token_set"]), ("", True))
        self.assertEqual(data["workers"], [
            {"id": self.a.pk, "name": "A", "key": f"worker_{self.a.pk}", "value": 1},
            {"id": self.b.pk, "name": "B", "key": f"worker_{self.b.pk}", "value": 0},
        ])
        self.assertNotIn(TOKEN, self.overview().content.decode())

    def test_error_is_shown_without_values(self):
        data = self.overview().json()
        self.assertIn("ausgeschaltet", data["error"])
        self.assertEqual(data["workers"], [])

    def test_only_admin(self):
        for role in ("ARCHITECT", "PRODUCT_OWNER", "SECURITY", "OPERATOR", "DEVELOPER"):
            self.assertEqual(self.overview(role).status_code, 403, role)


class LimitTests(ScalingTestCase):
    def put(self, role="ADMIN", **data):
        return self.as_role("put", "/api/v1/settings/", role, data)

    def limits(self):
        settings = SystemSettings.get_solo()
        return settings.worker_scaling_enabled, settings.worker_scaling_min, settings.worker_scaling_max

    def test_invalid_limits_are_refused(self):
        self.configure(low=1, high=1, enabled=False)
        for data in (
            {"worker_scaling_min": 0}, {"worker_scaling_max": 0}, {"worker_scaling_max": 3},
            {"worker_scaling_min": 2}, {"worker_scaling_min": 2, "worker_scaling_max": 1},
            {"worker_scaling_min": 3, "worker_scaling_max": 3},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.put(**data).status_code, 422)
                self.assertEqual(self.limits(), (False, 1, 1))
        self.assertEqual(self.put(worker_scaling_enabled=True, worker_scaling_max=2).status_code, 200)
        self.assertEqual(self.put(worker_scaling_min=2).status_code, 200)
        self.assertEqual(self.put(worker_scaling_max=1).status_code, 422)
        self.assertEqual(self.limits(), (True, 2, 2))

    def test_only_admin_may_change_the_limits(self):
        for role in ("ARCHITECT", "PRODUCT_OWNER", "SECURITY", "OPERATOR", "DEVELOPER"):
            self.assertEqual(self.put(role, worker_scaling_max=2).status_code, 403, role)
        self.assertEqual(self.limits(), (False, 1, 1))
        self.assertEqual(self.put(worker_scaling_max=2).status_code, 200)

    def test_deleted_worker_is_no_dead_end(self):
        self.configure(low=2, high=2)
        self.b.delete()
        self.assertEqual(self.put(ui_polling_seconds=40).status_code, 200)
        self.assertEqual(self.put(worker_scaling_min=2, worker_scaling_max=2, ui_polling_seconds=50).status_code, 200)
        refused = self.put(worker_scaling_min=1)
        self.assertEqual(refused.status_code, 422)
        self.assertIn("eingetragen", refused.json()["detail"])
        self.assertEqual(self.put(worker_scaling_enabled=False).status_code, 200)
        self.assertEqual(self.put(worker_scaling_enabled=True).status_code, 422)
        self.assertEqual(self.put(worker_scaling_min=1, worker_scaling_max=1).status_code, 200)

    def test_without_workers(self):
        Worker.objects.all().delete()
        self.assertEqual(self.put(worker_scaling_enabled=True).status_code, 422)
        self.assertEqual(self.put(worker_scaling_enabled=False).status_code, 200)

    def test_reset_switches_the_scaling_off(self):
        self.configure(low=2, high=2)
        self.assertEqual(self.as_role("post", "/api/v1/settings/reset").status_code, 200)
        self.assertEqual(self.limits(), (False, 1, 1))


class ConcurrentScalingTests(ScalingSetup, RaceSetup, TransactionTestCase):
    """Der Lauf kommt genau in dem Moment, in dem der Wert auf 0 kippt."""

    def setUp(self):
        super().setUp()
        self.configure()
        Worker.objects.filter(pk=self.b.pk).update(
            operating_state=DRAINING, state_automatic=True, state_changed_at=timezone.now() - STEP,
        )
        self.project = Project.objects.create(name="P")
        self.project.workers.add(self.b)

    def test_work_first_then_the_worker_stays_on(self):
        Worker.objects.filter(pk=self.b.pk).update(operating_state=ACTIVE, state_automatic=False)

        def claim():
            return worker_queue.claim_direct_run(WorkerService(self.b), timeout_sec=60)

        self.race(worker_queue, "_direct_target", claim, worker_scaling.tick)
        self.assertTrue(WorkerDirectRun.objects.exists())
        self.later()
        self.tick(2)
        self.assertEqual(self.values()["B"], 1)

    def test_zero_first_then_the_run_waits_and_brings_the_worker_back(self):
        def enqueue():
            return self.enqueue(Task.objects.create(title="T", project=self.project, status="IN_PROGRESS"))

        _, run = self.race(worker_scaling, "_apply", worker_scaling.tick, enqueue)
        self.assertIsInstance(run, AgentExecutionRun)
        run.refresh_from_db()
        self.assertEqual((run.status, self.entry(run).state), ("PENDING", WAITING))
        self.assertEqual(self.states()["B"], OFF)
        self.assertEqual(self.values()["B"], 1)
        self.background.assert_not_called()

    def test_zero_first_then_a_direct_call_is_refused_and_counts_as_demand(self):
        def claim():
            return worker_queue.claim_direct_run(WorkerService(self.b), timeout_sec=60)

        _, refused = self.race(worker_scaling, "_apply", worker_scaling.tick, claim)
        self.assertIsInstance(refused, worker_selection.WorkerClosed)
        self.assertFalse(WorkerDirectRun.objects.exists())
        self.assertEqual(self.values()["B"], 1)


class MigrationTests(TransactionTestCase):
    def test_existing_data_keeps_its_state_and_the_old_version_can_still_insert(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))

        def migrate(app, name):
            executor = MigrationExecutor(connection)
            executor.migrate([(app, name)])
            return executor.loader.project_state([(app, name)]).apps

        old = migrate("ai_assistant", "0042_worker_binding_state").get_model("ai_assistant", "Worker")
        first = old.objects.create(name="A", address=ADDRESS_A, operating_state=OFF)
        current = migrate("ai_assistant", "0043_worker_scaling_state").get_model("ai_assistant", "Worker")
        second = old.objects.create(name="B", address=ADDRESS_B)
        for pk, state in ((first.pk, OFF), (second.pk, ACTIVE)):
            worker = current.objects.get(pk=pk)
            self.assertEqual(
                (worker.operating_state, worker.state_automatic, worker.state_changed_at, worker.wanted_until),
                (state, False, None, None),
            )
        old = migrate("system_settings", "0065_worker_change_check_hours").get_model("system_settings", "SystemSettings")
        old.objects.all().delete()
        current = migrate("system_settings", "0066_worker_scaling").get_model("system_settings", "SystemSettings")
        old.objects.create(pk=1)
        row = current.objects.get(pk=1)
        self.assertEqual(
            (row.worker_scaling_enabled, row.worker_scaling_min, row.worker_scaling_max, row.worker_scaling_checked_at),
            (False, 1, 1, None),
        )
