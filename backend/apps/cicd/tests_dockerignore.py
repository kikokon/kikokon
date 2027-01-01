"""TW-442: Docker-Kontexte dürfen keine lokale Konfiguration enthalten."""
from pathlib import Path

from django.test import SimpleTestCase
import yaml
from config.private_markers import private_only


REPO_ROOT = Path(__file__).resolve().parents[3]


class DockerIgnoreTests(SimpleTestCase):
    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_build_contexts_have_dockerignore(self):
        workflow = yaml.safe_load(
            (REPO_ROOT / '.forgejo/workflows/ci-cd.yml').read_text(encoding='utf-8')
        )
        for job_name in ('build-and-push', 'build-hotfix'):
            steps = workflow['jobs'][job_name]['steps']
            contexts = set()
            for index, step in enumerate(steps):
                if step.get('run') != 'node scripts/ci_build_image.mjs':
                    continue
                contexts.add(step['env']['BUILD_CONTEXT'])
                context = REPO_ROOT / step['env']['BUILD_CONTEXT']
                with self.subTest(job=job_name, context=context):
                    ignore = context / '.dockerignore'
                    self.assertTrue(ignore.is_file(), f'{ignore} fehlt')
                    rules = ignore.read_text(encoding='utf-8').splitlines()
                    for rule in (
                        '**/.env*', '!**/.env*.example', '**/*.sqlite3',
                        '**/db', '**/media', '**/data', '**/.git',
                        '**/node_modules', '**/venv', '**/__pycache__',
                        '**/tests', '**/fixtures', '**/*.pem', '**/*.key',
                        '**/config.yaml', '**/config.*.yaml', '**/*.private.yaml',
                    ):
                        self.assertIn(rule, rules, f'{ignore}: {rule} fehlt')
                    # Eine Dockerfile-spezifische Ignore-Datei hätte Vorrang.
                    dockerfile = REPO_ROOT / step['env']['DOCKERFILE']
                    self.assertFalse(dockerfile.with_suffix('.Dockerfile.dockerignore').exists())
                    self.assertIn('RUN test ! -e /app/.env', dockerfile.read_text(encoding='utf-8'))
                    preceding_steps = '\n'.join(s.get('run', '') for s in steps[:index])
                    probe = 'backend/.env' if context != REPO_ROOT else 'frontend/.env'
                    self.assertIn(f'> {probe}', preceding_steps)
            self.assertEqual(contexts, {'backend', '.'})

    def test_compose_uses_the_same_contexts(self):
        for name in ('docker-compose.yml', 'docker-compose.dev.yml'):
            compose = yaml.safe_load((REPO_ROOT / 'docker' / name).read_text(encoding='utf-8'))
            for service in compose['services'].values():
                if 'build' not in service:
                    continue
                build = service['build']
                context = (REPO_ROOT / 'docker' / build['context']).resolve()
                dockerfile = (context / build['dockerfile']).resolve()
                expected = REPO_ROOT / 'backend' if dockerfile.name == 'backend.Dockerfile' else REPO_ROOT
                with self.subTest(compose=name, dockerfile=dockerfile.name):
                    self.assertTrue(dockerfile.is_file())
                    self.assertEqual(context, expected)
                    self.assertTrue((context / '.dockerignore').is_file())
