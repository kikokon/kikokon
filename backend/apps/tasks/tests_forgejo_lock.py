import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

from apps.tasks.services_forgejo import serialize_pr_operations


class ForgejoLockIsolationTests(SimpleTestCase):
    def test_separate_test_process_can_lock_while_this_run_holds_its_lock(self):
        @serialize_pr_operations
        def run_other_test_process():
            return subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import django\n"
                    "django.setup()\n"
                    "from apps.tasks.services_forgejo import serialize_pr_operations\n"
                    "serialize_pr_operations(lambda: None)()\n",
                    "test",
                ],
                cwd=settings.BASE_DIR,
                capture_output=True,
                text=True,
                timeout=30,
            )

        result = run_other_test_process()
        self.assertEqual(result.returncode, 0, result.stderr)
