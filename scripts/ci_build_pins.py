#!/usr/bin/env python3
"""Check immutable build references in repository Dockerfiles and workflows."""
import os
import re
import subprocess
import sys
from pathlib import Path


DIGEST = re.compile(r"\S+@sha256:[0-9a-f]{64}$")
ACTION_SHA = re.compile(r"\S+@[0-9a-f]{40}$")
# Lokal aus diesem Repo gebaute Images, die ein Dockerfile über --build-context erhält; dafür gibt es keinen Digest.
LOCAL_BASES = {('worker/Dockerfile.claude', 'kern')}
DOCKER_FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE)
YAML_REFERENCE = re.compile(r"^\s*(?:-\s*)?(uses|image)\s*:\s*([^#]*)")


def violations(path: Path, content: str) -> list[str]:
    dockerfile = 'dockerfile' in path.name.lower() or 'containerfile' in path.name.lower()
    workflow = path.suffix in {'.yaml', '.yml'} and (
        'workflows' in path.parts or path.name == 'forgejo-minimal-ci.yml'
    )
    compose = path.name in {'docker-compose.yml', 'docker-compose.portainer.yml'}
    errors = []
    stages = set()
    lines = iter(enumerate(content.splitlines(), 1))
    for number, line in lines:
        if line.lstrip().startswith('#'):
            continue
        if dockerfile:
            while line.endswith('\\'):
                _, continuation = next(lines, (0, ''))
                line = line[:-1] + ' ' + continuation
            match = DOCKER_FROM.match(line)
            if match:
                base, stage = match.groups()
                if not (DIGEST.fullmatch(base) or base in stages or (path.as_posix(), base) in LOCAL_BASES):
                    errors.append(f'{path}:{number}: FROM ohne SHA256-Digest')
                elif stage:
                    stages.add(stage)
            if re.search(r'\bnpm\s+install\b', line):
                errors.append(f'{path}:{number}: npm ci statt npm install erforderlich')
        if workflow or compose:
            match = YAML_REFERENCE.match(line)
            if not match:
                continue
            key, value = match.groups()
            value = value.strip().strip('"\'')
            if workflow and key == 'uses' and not ACTION_SHA.fullmatch(value):
                errors.append(f'{path}:{number}: uses ohne vollständige Commit-SHA')
            if key == 'image' and (workflow or value.startswith('nickfedor/watchtower')):
                if not DIGEST.fullmatch(value):
                    errors.append(f'{path}:{number}: Image ohne SHA256-Digest')
    return errors


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    if (root / '.git').exists():
        files = subprocess.check_output(
            ['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=root
        ).decode().split('\0')
    else:
        # Der öffentliche Quellcodeexport enthält keine Git-Historie.
        files = []
        for directory, subdirs, filenames in os.walk(root):
            subdirs[:] = [name for name in subdirs if name not in {'node_modules', '.venv', 'venv', 'dist', '__pycache__'}]
            files.extend(str((Path(directory) / name).relative_to(root)) for name in filenames)
    errors = []
    for name in sorted(set(filter(None, files))):
        path = Path(name)
        if not (
            'dockerfile' in path.name.lower() or 'containerfile' in path.name.lower()
            or path.suffix in {'.yaml', '.yml'}
        ):
            continue
        if (root / path).is_file():
            errors.extend(violations(path, (root / path).read_text(encoding='utf-8')))
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        return 1
    print('Build-Pins geprüft: Dockerfiles, Actions und CI-Images sind gepinnt.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
