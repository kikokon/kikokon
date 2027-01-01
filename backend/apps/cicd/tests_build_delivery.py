import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
import yaml

from apps.cicd.models import BuildRun
from apps.projects.models import Project
from config.private_markers import private_only

ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 40
SECRET = os.urandom(16).hex()


def node_env(**env):
    return {
        **os.environ, "IMAGE_PREFIX": "example.org/team", "WEBHOOK_SECRET": SECRET,
        "COMMIT_SHA": SHA, "BRANCH_NAME": "main", "KIKOKON_API_URL": "https://example.org/api/v1",
        "RUN_URL": "https://example.org/a/b/actions/runs/42", **env,
    }


def node(script, **env):
    return subprocess.run(
        ["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True,
        env=node_env(**env), timeout=10,
    )


def notify(results, kind="staging"):
    return node("""
        const results = JSON.parse(process.env.RESULTS);
        globalThis.fetch = async (url, options) => {
            console.log(options.body);
            const status = results.shift();
            if (typeof status === 'string') throw new DOMException(process.env.WEBHOOK_SECRET, status);
            return {ok: status === 200, status};
        };
        const {sendBuild} = await import('./scripts/ci_notify_build.mjs');
        process.exitCode = await sendBuild(process.env.KIND, async ms => console.log('pause', ms));
    """, RESULTS=json.dumps(results), KIND=kind, RES_BUILD="failure")


class DeliveryTests(TestCase):
    @override_settings(WEBHOOK_SECRET=SECRET)
    def test_processed_timeout_then_success_only_creates_and_wakes_once(self):
        Project.objects.filter(is_self=True).update(is_self=False)
        Project.objects.create(name="po-test", is_self=True)
        # Der Fetch-Stub erhält die Antwort erst nach der Verarbeitung durch den Django-Testclient.
        script = """
            import {createInterface} from 'node:readline';
            import {sendBuild} from './scripts/ci_notify_build.mjs';
            const replies = createInterface({input: process.stdin})[Symbol.asyncIterator]();
            globalThis.fetch = async (url, options) => {
                console.log(options.body);
                const {value} = await replies.next();
                if (value === 'timeout') throw new DOMException('', 'TimeoutError');
                return {status: Number(value), ok: value === '200'};
            };
            process.exitCode = await sendBuild('staging', async () => {});
            process.stdin.destroy();
        """
        with patch("apps.ai_assistant.release_automation.on_build_reported") as wake, subprocess.Popen(
            ["node", "--input-type=module", "-e", script], cwd=ROOT, env=node_env(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            for reply in ("timeout", "200"):
                body = process.stdout.readline()
                response = self.client.post("/api/v1/cicd/webhook", body, content_type="application/json",
                                            headers={"X-Webhook-Secret": SECRET})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(BuildRun.objects.filter(commit_sha=SHA, status="SUCCESS").count(), 1)
                print(reply, file=process.stdin, flush=True)
            self.assertEqual(process.wait(timeout=10), 0, process.stderr.read())
            wake.assert_called_once()


class RetryTests(SimpleTestCase):
    def test_delivery_backoff_limit_and_redaction(self):
        result = notify(["TimeoutError", "NetworkError", 503, 502, 500])
        self.assertEqual(result.returncode, 1)
        log = result.stdout + result.stderr
        self.assertNotIn(SECRET, log)
        self.assertEqual(log.count("Dauer"), 5)
        self.assertIn("HTTP 500", log)
        pauses = [int(line.split()[1]) for line in log.splitlines() if line.startswith("pause ")]
        self.assertEqual(len(pauses), 4)
        self.assertEqual(pauses, sorted(set(pauses)))
        self.assertLessEqual(sum(pauses) + 50000, 120000)

    def test_client_error_stops_immediately(self):
        result = notify([429, 200])
        self.assertEqual(result.returncode, 1)
        self.assertIn("HTTP 429", result.stderr + result.stdout)
        self.assertNotIn("pause", result.stdout)

    def test_failure_notification_retries_without_ever_reporting_success(self):
        result = notify([503, 200], "failure")
        self.assertEqual(result.returncode, 0, result.stderr)
        bodies = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        self.assertEqual([(b["status"], b["failed_job"]) for b in bodies],
                         [("FAILURE", "build-and-push")] * 2)

    def build(self, pushes, caches=(), **env):
        return node("""
            const {buildImage} = await import('./scripts/ci_build_image.mjs');
            const push = JSON.parse(process.env.PUSHES);
            const cache = JSON.parse(process.env.CACHES);
            async function build(args) {
                const pushing = args.includes('--push');
                const exporting = args.includes('--cache-to');
                console.log(pushing ? 'push' : exporting ? 'export' : 'cache', JSON.stringify(args));
                if (exporting && process.env.EXPORT_ERROR) return {code: 1, output: process.env.EXPORT_ERROR};
                const error = (pushing ? push : cache).shift();
                return {code: pushing && error ? 1 : 0, output: error || ''};
            }
            process.exitCode = await buildImage(build, async () => {}, async () => { console.log('stop'); return 0; });
        """, PUSHES=json.dumps(pushes), CACHES=json.dumps(caches), BUILD_CONTEXT=".",
            DOCKERFILE="docker/frontend.Dockerfile", BUILD_ARGS=f"VITE_APP_COMMIT={SHA}",
            CACHE_FROM="type=registry,ref=example.org/team/image:buildcache", TAGS="example.org/team/image:staging",
            PLATFORMS="linux/amd64,linux/arm64", **env)

    def test_timeout_restarts_buildkit_before_the_second_attempt(self):
        timeout = "failed to push: failed to authorize: DeadlineExceeded"
        cache_timeout = "ERROR: failed to configure registry cache importer: context deadline exceeded"
        for pushes, caches, steps in (
            ([timeout, ""], [""], ["cache", "push", "stop", "push"]),
            ([""], [cache_timeout, ""], ["cache", "stop", "cache", "push"]),
            (["failed to push: HTTP 502", ""], [""], ["cache", "push", "push"]),
        ):
            with self.subTest(steps=steps):
                result = self.build(pushes, caches)
                self.assertEqual(result.returncode, 0, result.stderr)
                words = [line.split(" ")[0] for line in result.stdout.splitlines()]
                self.assertEqual([word for word in words if word in ("cache", "push", "stop")], steps)

    def test_cache_export_follows_the_push_and_cannot_fail_the_build(self):
        target = "type=registry,ref=example.org/team/image:buildcache,mode=max"
        for error in ("", "failed to authorize: DeadlineExceeded: context deadline exceeded"):
            with self.subTest(error=error):
                result = self.build([""], CACHE_TO=target, EXPORT_ERROR=error)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = [line.split(" ", 1) for line in result.stdout.splitlines() if line.startswith(("push ", "export "))]
                self.assertEqual([name for name, _ in calls], ["push", "export"])
                self.assertNotIn("--cache-to", calls[0][1])
                self.assertIn(target, calls[1][1])
                self.assertNotIn("--tag", calls[1][1])
                self.assertIn("Zeitüberschreitung" if error else "erledigt", result.stdout)
        failed = self.build(["failed to push: denied"], CACHE_TO=target)
        self.assertEqual(failed.returncode, 1)
        self.assertNotIn("export [", failed.stdout)

    def test_upload_retries_only_once(self):
        timeout = (
            "#41 ERROR: failed to push registry.example.org/x:staging: failed to authorize: "
            "DeadlineExceeded: context deadline exceeded\n"
            "#42 ERROR: error writing layer blob: context canceled\n"
            "failed to push registry.example.org/x:staging: failed to authorize: "
            "DeadlineExceeded: context deadline exceeded\n"
            "ERROR: failed to build: failed to solve: DeadlineExceeded: context deadline exceeded"
        )
        for error in (timeout, "failed to push: failed to authorize: DeadlineExceeded",
                      "failed to push: connection reset by peer", "failed to push: HTTP 503"):
            for second in ("", error):
                with self.subTest(error=error, second=second):
                    result = self.build([error, second])
                    self.assertEqual(result.returncode, int(bool(second)), result.stderr)
                    self.assertEqual(result.stdout.count("push ["), 2)
                    self.assertIn("Dauer", result.stdout + result.stderr)

    def test_build_and_authentication_failures_stop(self):
        for error in ("#41 ERROR: RUN npm ci: context deadline exceeded\n"
                      "ERROR: failed to build: failed to solve: DeadlineExceeded: context deadline exceeded",
                      "failed to push: denied\nfailed to push: HTTP 503",
                      "failed to push: connection reset by peer\nfailed to push: unauthorized",
                      "failed to push: HTTP 401 Unauthorized",
                      "failed to push: failed to authorize: 403 Forbidden"):
            with self.subTest(error=error):
                result = self.build([error, ""])
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout.count("push ["), 1)

    def test_push_error_before_long_buildx_output(self):
        result = node("""
            import childProcess from 'node:child_process';
            import {EventEmitter} from 'node:events';
            import {syncBuiltinESMExports} from 'node:module';
            import {PassThrough} from 'node:stream';
            let attempts = 0;
            childProcess.spawn = () => {
                const child = new EventEmitter();
                child.stdin = new PassThrough();
                child.stdout = new PassThrough();
                child.stderr = new PassThrough();
                queueMicrotask(() => {
                    if (++attempts === 1) {
                        child.stderr.write('#41 ERROR: failed to ');
                        child.stderr.write('push: context deadline exceeded\\n');
                        child.stdout.write('progress\\n'.repeat(9000));
                    }
                    child.emit('close', attempts === 1 ? 1 : 0);
                });
                return child;
            };
            syncBuiltinESMExports();
            const {buildImage} = await import('./scripts/ci_build_image.mjs');
            process.exitCode = await buildImage(undefined, async () => {}, async () => 0);
            console.log('attempts', attempts);
        """, CACHE_READY="false", BUILD_CONTEXT=".", DOCKERFILE="docker/frontend.Dockerfile",
            PLATFORMS="linux/amd64,linux/arm64", TAGS="example.org/team/image:staging")
        self.assertEqual(result.returncode, 0)
        self.assertIn("attempts 2", result.stdout)
        self.assertIn("Zeitüberschreitung", result.stdout)

    def test_cache_timeout_twice_then_build_without_cache(self):
        error = "ERROR: failed to configure registry cache importer: context deadline exceeded"
        result = self.build([""], [error, error])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("cache ["), 2)
        self.assertIn("ohne Cache", result.stdout)
        self.assertNotIn("--cache-from", result.stdout.split("push [")[1])

    def test_cache_connection_recovers_and_push_reuses_it(self):
        result = self.build(["failed to push: HTTP 502", ""], [
            "#4 ERROR: failed to configure registry cache importer: connection refused", "",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("cache ["), 2)
        self.assertIn("mit Cache", result.stdout)
        pushes = [json.loads(line[5:]) for line in result.stdout.splitlines() if line.startswith("push ")]
        self.assertEqual(len(pushes), 2)
        self.assertEqual(pushes[0], pushes[1])
        self.assertIn("--cache-from", pushes[0])

    def test_buildx_progress_reports_nonfatal_cache_error(self):
        error = "#5 ERROR: failed to configure registry cache importer: context deadline exceeded"
        result = self.build([""], [error, error])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("cache ["), 2)
        self.assertIn("Zeitüberschreitung", result.stdout)

    def test_backend_push_uses_the_cache_decision_from_before_the_doctor(self):
        result = node("""
            const {buildImage} = await import('./scripts/ci_build_image.mjs');
            process.exitCode = await buildImage(async args => {
                console.log(JSON.stringify(args));
                return {code: 0, output: ''};
            });
        """, CACHE_FROM="type=registry,ref=example.org/team/image:buildcache", CACHE_READY="false",
            BUILD_CONTEXT="backend", DOCKERFILE="docker/backend.Dockerfile", PLATFORMS="linux/amd64,linux/arm64",
            TAGS="example.org/team/image:staging")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--cache-from", result.stdout)
        self.assertIn("ohne Cache", result.stdout)

    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_success_notification_depends_on_both_images(self):
        jobs = yaml.safe_load((ROOT / ".forgejo/workflows/ci-cd.yml").read_text())["jobs"]
        self.assertEqual(jobs["notify-staging"]["needs"], "build-and-push")
        self.assertNotIn("always()", jobs["notify-staging"]["if"])
        for job in ("build-and-push", "build-hotfix"):
            steps = jobs[job]["steps"]
            builds = [step for step in steps if step.get("run") == "node scripts/ci_build_image.mjs"]
            self.assertEqual(len(builds), 2)
            self.assertFalse(any(step.get("continue-on-error") for step in builds))
            if job == "build-hotfix":
                self.assertGreater(len(steps), steps.index(builds[-1]) + 1)
                self.assertIn("ci_notify_build.mjs", steps[-1]["run"])
