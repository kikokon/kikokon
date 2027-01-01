"""TW-467: Docker-Basisimages und CI-Actions müssen unveränderlich sein."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest import skipUnless

from django.test import SimpleTestCase
import yaml
from config.private_markers import private_only

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts/ci_build_pins.py'


@skipUnless((ROOT / 'docker/backend.Dockerfile').is_file(), 'Repository-Dateien fehlen')
class BuildPinTests(SimpleTestCase):
    def test_dockerfiles_and_workflows_are_pinned(self):
        result = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pin_check_also_works_in_public_export_without_git(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'scripts').mkdir()
            exported_script = root / 'scripts/ci_build_pins.py'
            shutil.copyfile(SCRIPT, exported_script)
            (root / 'Dockerfile').write_text('FROM node:22\n')
            result = subprocess.run([sys.executable, str(exported_script)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn('FROM ohne SHA256-Digest', result.stderr)

    def test_pin_check_rejects_mutable_references(self):
        spec = importlib.util.spec_from_file_location('ci_build_pins', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        dockerfile = Path('docker/test.Dockerfile')
        workflow = Path('.forgejo/workflows/test.yml')
        self.assertEqual(len(module.violations(dockerfile, 'FROM node:20\nRUN npm install\n')), 2)
        self.assertEqual(len(module.violations(dockerfile, 'RUN npm \\\n    install\n')), 1)
        self.assertEqual(len(module.violations(workflow, '- uses: actions/checkout@v4\nimage: node:22\n')), 2)
        self.assertEqual(len(module.violations(workflow, '- uses:\n    actions/checkout@v4\n')), 1)
        self.assertEqual(module.violations(dockerfile, f'FROM --platform=$BUILDPLATFORM node:20@sha256:{"a" * 64} AS build\nRUN npm ci\n'), [])
        self.assertEqual(module.violations(workflow, f'- uses: actions/checkout@{"a" * 40} # v4\n'), [])
        self.assertEqual(len(module.violations(Path('docker/docker-compose.yml'), 'image: nickfedor/watchtower:latest')), 1)

    def test_only_the_locally_built_worker_base_needs_no_digest(self):
        spec = importlib.util.spec_from_file_location('ci_build_pins', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        worker = Path('worker/Dockerfile.claude')
        self.assertEqual(module.violations(worker, 'FROM kern\n'), [])
        self.assertEqual(len(module.violations(worker, 'FROM debian:trixie\n')), 1)
        self.assertEqual(len(module.violations(Path('docker/test.Dockerfile'), 'FROM kern\n')), 1)

    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_ci_checks_pins_and_preserves_multiarch_builds(self):
        jobs = yaml.safe_load((ROOT / '.forgejo/workflows/ci-cd.yml').read_text())['jobs']
        self.assertIn('python3 scripts/ci_build_pins.py', [line for step in jobs['backend-tests']['steps'] for line in step.get('run', '').splitlines()])
        for job in ('build-hotfix', 'build-and-push'):
            builds = [step for step in jobs[job]['steps'] if step.get('run') == 'node scripts/ci_build_image.mjs']
            self.assertEqual(len(builds), 2)
            for step in builds:
                self.assertEqual(step['env']['PLATFORMS'], 'linux/amd64,linux/arm64')
        audit = '\n'.join(step.get('run', '') for step in jobs['security-audit']['steps'])
        self.assertIn('--require-hashes -r .forgejo/requirements-audit.lock', audit)
        self.assertIn('npm ci --prefix .forgejo/audit-npm', audit)
        lock = (ROOT / '.forgejo/requirements-audit.lock').read_text().replace('\\\n', '')
        for line in lock.splitlines():
            if line and not line.startswith('#'):
                self.assertRegex(line, r'^[\w.-]+==\S+\s+--hash=sha256:[0-9a-f]{64}')
        npm_lock = json.loads((ROOT / '.forgejo/audit-npm/package-lock.json').read_text())
        for name, package in npm_lock['packages'].items():
            if name:
                self.assertRegex(package['integrity'], r'^sha512-')

    def test_build_tools_use_checked_downloads(self):
        for name in ('ci_docker_tools.sh', 'install-worker-python.sh'):
            path = ROOT / 'scripts' / name
            result = subprocess.run(['bash', '-n', str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        docker_tools = (ROOT / 'scripts/ci_docker_tools.sh').read_text()
        self.assertRegex(docker_tools, r'BUILDX_VERSION=v\d+\.\d+\.\d+')
        self.assertRegex(docker_tools, r'DOCKER_CLI_VERSION=\d+\.\d+\.\d+')
        self.assertEqual(len(re.findall(r'buildx_sha=[0-9a-f]{64}', docker_tools)), 2)
        self.assertEqual(len(re.findall(r'docker_sha=[0-9a-f]{64}', docker_tools)), 2)
        self.assertIn('sha256sum -c -', docker_tools)
