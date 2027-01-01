"""Eine Konzept-Runde rund um die Wartung (TW-826): ein Thread je Runde, ein Ergebnis, keine Runde geht verloren."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.projects import concept_router
from apps.projects.models import Project, ProjectThread

from . import maintenance, worker_queue
from .models import AgentExecutionRun, Worker, WorkerQueueEntry
from .tests_worker_queue import QueueSetup
from .worker_service import WorkerService


class Restart(BaseException):
    """Der Prozess endet. Anders als ein Fehler schreibt er danach nichts mehr."""


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class ConceptRoundTests(QueueSetup, TestCase):
    """Spielt Uhr, Watchdog und Neustart durch. Der Worker ist anfangs mit einem anderen Lauf belegt."""

    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.start_time = self.now
        self.enterContext(patch.object(timezone, "now", side_effect=lambda: self.now))
        clock = Mock(sleep=self.sleep, monotonic=lambda: self.now.timestamp())
        self.enterContext(patch.object(concept_router, "time", clock))
        self.enterContext(patch.object(worker_queue.time, "sleep", side_effect=self.sleep))
        self.enterContext(patch.object(concept_router, "run_in_background", side_effect=lambda *call: self.threads.append(call)))
        self.execute = self.enterContext(patch.object(WorkerService, "execute_cli", side_effect=self.answer))

    def reset(self, events):
        ProjectThread.objects.all().delete()
        AgentExecutionRun.objects.all().delete()
        maintenance.end()
        Worker.objects.update(operating_state="ACTIVE", reachable=True)
        self.execute.reset_mock()
        self.threads, self.alive, self.parallel, self.reasons = [], False, 0, []
        self.answers, self.asleep = 0, False
        self.start_time, self.last_tick = self.now, self.now
        self.events = sorted(((timedelta(seconds=at), action) for at, action in events), key=lambda event: event[0])
        self.other = self.enqueue("Belegt")
        self.assertEqual(self.other.queue_entry.state, WorkerQueueEntry.State.ASSIGNED)
        self.thread = ProjectThread.objects.create(
            project=Project.objects.create(name="P"), title="Konzept", thread_kind="CONCEPT", ai_provider="worker-agy",
        )

    def answer(self, *, execution_run, **_):
        if self.asleep:
            worker_queue.defer_busy(execution_run.pk, reason="Worker A nicht erreichbar.", offline=True, wake_attempted=True)
            return {"success": False, "busy": True}
        self.answers += 1
        self.during_answer()
        return {"success": True, "output": "Antwort", "model": "m"}

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)
        if self.now - self.start_time > timedelta(hours=6):
            raise AssertionError("Die Runde endet nicht.")
        while self.events and self.now - self.start_time >= self.events[0][0]:
            getattr(self, self.events.pop(0)[1])()
        self.watchdog()
        job = ProjectThread.objects.get(pk=self.thread.pk).concept_job
        self.reasons.append((maintenance.is_active(), job.get("wait_reason", "")))

    def watchdog(self):
        if self.now - self.last_tick < timedelta(seconds=60):
            return
        self.last_tick = self.now
        maintenance.tick()
        before = len(self.threads)
        concept_router.resume_waiting_jobs()
        if self.alive:
            self.parallel += len(self.threads) - before
        worker_queue.dispatch()

    def begin(self):
        maintenance.begin("Umbau")

    def end(self):
        maintenance.end()

    def free(self):
        AgentExecutionRun.objects.filter(pk=self.other.pk).update(status="SUCCESS")

    def switch_off(self):
        self.free()
        Worker.objects.update(operating_state="OFF")

    def switch_on(self):
        Worker.objects.update(operating_state="ACTIVE")

    def fall_asleep(self):
        self.free()
        self.asleep = True

    def wake_up(self):
        self.asleep = False
        Worker.objects.update(reachable=True)

    def free_and_assign(self):
        self.free()
        worker_queue.dispatch()

    def assign_and_begin(self):
        self.free_and_assign()
        self.begin()

    def assign_and_restart(self):
        self.free_and_assign()
        self.restart()

    def restart(self):
        # Die Aufräumschritte beim Verlassen des Threads laufen bei einem echten Abbruch nicht.
        self.killed = (
            list(AgentExecutionRun.objects.all()), list(WorkerQueueEntry.objects.all()),
            ProjectThread.objects.get(pk=self.thread.pk).concept_job,
        )
        raise Restart

    def restore(self):
        runs, entries, job = self.killed
        AgentExecutionRun.objects.all().delete()
        AgentExecutionRun.objects.bulk_create(runs)
        WorkerQueueEntry.objects.bulk_create(entries)
        for model, rows, field in ((AgentExecutionRun, runs, "created_at"), (WorkerQueueEntry, entries, "arrived_at")):
            for row in rows:
                model.objects.filter(pk=row.pk).update(**{field: getattr(row, field)})
        ProjectThread.objects.filter(pk=self.thread.pk).update(concept_job=job)

    def play(self, events, during_answer=lambda: None):
        """Liefert die Zahl der Threads, die nacheinander für die Runde liefen."""
        self.reset(events)
        self.during_answer = during_answer
        while self.events and not self.events[0][0]:
            getattr(self, self.events.pop(0)[1])()
        concept_router._start_job(self.thread.pk, "message", "Frage", "po-test")
        started = 0
        while self.threads:
            fn, *args = self.threads.pop(0)
            started, self.alive = started + 1, True
            try:
                fn(*args)
                self.alive = False
            except Restart:
                self.alive = False
                self.restore()
                for _ in range(30):
                    if self.threads:
                        break
                    self.sleep(10)
        return started

    def test_every_state_around_the_maintenance(self):
        minute = 60
        cases = {
            # Beginn der Wartung in jedem Zustand
            "kommt in der Wartung an": ([(0, "begin"), (5 * minute, "end"), (5 * minute, "free")], 1),
            "wartet": ([(20, "begin"), (5 * minute, "end"), (5 * minute, "free")], 1),
            "zugeteilt": ([(20, "assign_and_begin"), (5 * minute, "end")], 1),
            # Nach dem Ende wartet die Runde noch lange
            "Worker danach belegt": ([(20, "begin"), (5 * minute, "end"), (45 * minute, "free")], 1),
            "Worker danach ausgeschaltet": ([(20, "begin"), (5 * minute, "end"), (6 * minute, "switch_off"), (45 * minute, "switch_on")], 1),
            "kam in der Wartung an, Worker danach belegt": ([(0, "begin"), (5 * minute, "end"), (45 * minute, "free")], 1),
            "zweite Wartung": ([(20, "begin"), (5 * minute, "end"), (15 * minute, "begin"), (30 * minute, "end"), (50 * minute, "free")], 1),
            "Worker danach schlafend": ([(20, "begin"), (5 * minute, "end"), (6 * minute, "fall_asleep"), (45 * minute, "wake_up")], 1),
            # Neustart mittendrin
            "Neustart in der Wartung": ([(20, "begin"), (3 * minute, "restart"), (20 * minute, "end"), (21 * minute, "free")], 2),
            "Neustart nach dem Ende": ([(20, "begin"), (5 * minute, "end"), (15 * minute, "restart"), (45 * minute, "free")], 2),
            "Neustart nach später Ankunft": ([(0, "begin"), (5 * minute, "end"), (15 * minute, "restart"), (45 * minute, "free")], 2),
            "Neustart bei schlafendem Worker": (
                [(20, "begin"), (5 * minute, "end"), (6 * minute, "fall_asleep"), (15 * minute, "restart"), (45 * minute, "wake_up")], 2,
            ),
            "Neustart nach der Zuteilung": ([(20, "begin"), (5 * minute, "end"), (15 * minute, "assign_and_restart")], 2),
        }
        for name, (events, threads) in cases.items():
            with self.subTest(name):
                started = self.play(events)
                self.assertEqual((started, self.parallel), (threads, 0), "Threads der Runde")
                self.assertEqual(self.answers, 1)
                self.thread.refresh_from_db()
                self.assertEqual(self.thread.concept_job["status"], "DONE", self.thread.concept_job)
                self.assertEqual(
                    sorted(self.thread.conversation.values_list("role", "content")),
                    [("ASSISTANT", "Antwort"), ("USER", "Frage")],
                )
                self.assertFalse(WorkerQueueEntry.objects.exists())
                # Der Hinweis auf die Wartung verschwindet spätestens beim nächsten Blick in die Warteschlange.
                outdated = [text for before, (active, text) in zip(self.reasons, self.reasons[1:])
                            if not active and not before[0] and "in Wartung" in text]
                self.assertLessEqual(len(outdated), 1, outdated)

    def test_maintenance_during_the_answer_starts_nothing_twice(self):
        def during_answer():
            self.begin()
            for _ in range(12):
                self.sleep(60)
            self.end()

        self.assertEqual(self.play([(20, "free")], during_answer), 1)
        self.assertEqual(self.parallel, 0)
        self.execute.assert_called_once()
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.concept_job["status"], "DONE")

    def test_replaced_thread_neither_answers_nor_stores_its_result(self):
        """Ein angehaltener Prozess wacht auf, nachdem ein anderer seine Runde übernommen hat."""
        def taken():
            job = {**ProjectThread.objects.get(pk=self.thread.pk).concept_job, "runner": "anderer"}
            ProjectThread.objects.filter(pk=self.thread.pk).update(concept_job=job)
            self.taken_job = job

        self.taken = taken
        for name, events in {
            "wartet": [(20, "begin"), (60, "taken"), (300, "end"), (600, "free")],
            "zugeteilt": [(20, "free_and_assign"), (20, "taken")],
        }.items():
            with self.subTest(name):
                self.play(events)
                self.execute.assert_not_called()
                self.thread.refresh_from_db()
                self.assertEqual(self.thread.concept_job, self.taken_job)
                self.assertFalse(self.thread.conversation.exists())
        with self.subTest("läuft"):
            self.play([(20, "free")], during_answer=taken)
            self.thread.refresh_from_db()
            self.assertEqual(self.thread.concept_job, self.taken_job)
