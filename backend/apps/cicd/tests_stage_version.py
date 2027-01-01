"""Einordnung von :staging zu den Versionen: Basis-Release, Änderungen, Tasks offener Releases, laufender Build."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease
from apps.tasks.models import Task
from config.test_client import ApiReader

FORGEJO = "http://forgejo.test"
BASE, HOTFIX, STAGING, MAIN = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


def merge(number, target="main"):
    return {"commit": {"message": f"Merge pull request 'Titel' (#{number}) from ai/x into {target}\n\nText"}}


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
class StageVersionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.app = Application.objects.create(name="Portal", git_url=f"{FORGEJO}/team/portal.git")
        self.project = Project.objects.create(name="Portal")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        now = timezone.now()
        self.prod = self.release("DRAFT-1", status="DEPLOYED_PROD", prod_commit_sha=BASE, deployed_prod_at=now - timedelta(days=2))
        BuildRun.objects.create(application=self.app, commit_sha=STAGING, branch="main", status="SUCCESS")
        self.head = MAIN
        self.statuses = [{"context": "build", "status": "pending", "updated_at": now.isoformat()}]
        self.compares = {
            (STAGING, BASE): [],
            (BASE, STAGING): [merge(11), {"commit": {"message": "feat: x"}}, merge(12), merge(13, target="feature")],
            (STAGING, MAIN): [merge(14), {"commit": {"message": "fix: y"}}],
        }
        self.calls = []
        for target in ("apps.cicd.services.requests.get", "apps.git_server.forgejo.pulls.requests.get"):
            patcher = patch(target, side_effect=self.fake_get)
            patcher.start()
            self.addCleanup(patcher.stop)

    def release(self, version, **fields):
        return ProjectRelease.objects.create(application=self.app, version=version, title=version, **fields)

    def task(self, release, number=None, **fields):
        return Task.objects.create(
            title="T", project=self.project, release=release, forgejo_pr_number=number, forgejo_pr_merged=number is not None, **fields)

    def fake_get(self, url, **kwargs):
        self.calls.append(url)
        resp = MagicMock(status_code=200)
        if url.endswith("/branches/main"):
            resp.json.return_value = {"commit": {"id": self.head}}
        elif url.endswith("/status"):
            resp.json.return_value = {"statuses": self.statuses}
        elif "/actions/" in url:
            resp.json.return_value = {"workflow_runs": []}
        else:
            older, newer = url.rsplit("/", 1)[1].split("...")
            commits = self.compares.get((older, newer))
            if commits is None:
                resp.status_code = 404
            else:
                resp.json.return_value = {"total_commits": len(commits), "commits": commits}
        return resp

    def load(self, query=None):
        res = self.client.get(f"/api/v1/cicd/staging-version?{query or f'project_id={self.project.id}'}")
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_counts_merged_prs_since_prod_and_shares_of_open_releases(self):
        rel = self.release("DRAFT-2")
        self.task(rel, 5)  # schon vor dem Prod-Stand gemergt
        self.task(rel, 12)
        self.task(rel, 14)  # gemergt, aber neuer als :staging
        self.task(rel)
        self.task(rel, status="WONT_DO")
        self.task(self.release("DRAFT-3"), 14)
        for query in (f"project_id={self.project.id}", f"application_id={self.app.id}"):
            data = self.load(query)
            self.assertEqual(
                (data["base_version"], data["base_on_prod"], data["exact"], data["change_count"], data["change_unit"]),
                ("DRAFT-1", True, False, 2, "PR"),
            )
            self.assertEqual(data["releases"], [{"version": "DRAFT-2", "title": "DRAFT-2", "contained": 2, "total": 4}])
            self.assertEqual(data["build_state"], "RUNNING")

    def test_exact_release_commit_shows_only_the_version(self):
        ProjectRelease.objects.filter(pk=self.prod.pk).update(prod_commit_sha=STAGING)
        self.head = STAGING
        data = self.load()
        self.assertEqual((data["base_version"], data["exact"], data["build_state"]), ("DRAFT-1", True, ""))

    def test_hotfix_not_contained_in_staging_falls_back_to_the_release_before(self):
        self.release("1.0.1", status="DEPLOYED_PROD", prod_commit_sha=HOTFIX, deployed_prod_at=timezone.now())
        self.compares[(STAGING, HOTFIX)] = [{"commit": {"message": "hotfix"}}]
        data = self.load()
        self.assertEqual((data["base_version"], data["base_on_prod"]), ("DRAFT-1", False))

    def test_commits_are_named_as_such_without_pull_requests(self):
        self.compares[(BASE, STAGING)] = [{"commit": {"message": "direkt gepusht"}}] * 3
        data = self.load()
        self.assertEqual((data["change_count"], data["change_unit"]), (3, "COMMIT"))

    def test_build_state_distinguishes_running_failed_and_missing_builds(self):
        self.statuses = [{"context": "build", "status": "pending", "updated_at": (timezone.now() - timedelta(hours=5)).isoformat()}]
        self.assertEqual(self.load()["build_state"], "NONE")
        cache.clear()
        BuildRun.objects.create(application=self.app, commit_sha=MAIN, branch="main", status="FAILURE")
        self.assertEqual(self.load()["build_state"], "FAILED")

    def test_unreachable_forgejo_leaves_fields_empty_and_is_not_asked_again(self):
        with patch("apps.cicd.services.requests.get", side_effect=requests.ConnectionError) as get:
            for _ in range(2):
                data = self.load()
                self.assertEqual((data["base_version"], data["releases"], data["build_state"]), ("", [], ""))
            self.assertEqual(get.call_count, 2)  # main-Stand und CI-Status, je einmal

    def test_missing_ci_status_keeps_the_version(self):
        self.head = STAGING
        plain = self.fake_get

        def without_status(url, **kwargs):
            return MagicMock(status_code=500) if url.endswith("/status") else plain(url, **kwargs)

        with patch("apps.git_server.forgejo.pulls.requests.get", side_effect=without_status):
            data = self.load()
        self.assertEqual((data["base_version"], data["stage_update_failed"]), ("DRAFT-1", False))

    def test_second_call_uses_the_cache(self):
        self.load()
        self.assertEqual(sum(url.endswith(f"/commits/{MAIN}/status") for url in self.calls), 1)
        before = len(self.calls)
        self.load()
        self.assertEqual(len(self.calls), before)
