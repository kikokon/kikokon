"""Test-Runner für KIKokon: parallele Testprozesse mit eigenem Datenverzeichnis.

Mit ``manage.py test --parallel`` teilen sich sonst alle Prozesse ``settings.DATA_DIR`` und damit
Sperrdateien wie ``.forgejo-pr.lock`` (``serialize_pr_operations``). Zwei Tests, die gleichzeitig
eine PR-Freigabe prüfen, bekämen dann fälschlich „Eine PR-Freigabe oder ein Merge läuft bereits.“
"""
import atexit
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import runner as django_runner

_worker_dirs = []


def _init_worker(*args, **kwargs):
    django_runner._init_worker(*args, **kwargs)
    tmp = TemporaryDirectory(prefix=f"threadweaver-test-w{django_runner._worker_id}-")
    _worker_dirs.append(tmp)
    atexit.register(tmp.cleanup)
    settings.DATA_DIR = Path(tmp.name)


class ParallelTestSuite(django_runner.ParallelTestSuite):
    init_worker = _init_worker


class TestRunner(django_runner.DiscoverRunner):
    parallel_test_suite = ParallelTestSuite
