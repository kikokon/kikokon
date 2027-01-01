<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/01-Logo/KIKokon-mit-Claim-EN-dark.svg">
    <img src="docs/brand/01-Logo/KIKokon-mit-Claim-EN-light.svg" alt="KIKokon – Many Threads. One Solution." width="420">
  </picture>
</p>

<p align="center"><strong>Many Threads. One Solution.</strong></p>

<p align="center"><b>English</b> · <a href="README.de.md">Deutsch</a></p>

KIKokon is a self-hosted platform for the whole software lifecycle, from the first idea to the release.
AI agents implement tasks in an isolated sandbox and open pull requests; people stay in charge and decide
through code review, CI and the release approval what actually ships.

> **Built with AI:** KIKokon's code and documentation were written entirely with AI models. Every larger change is
> reviewed by a different AI model and by automated tests. A person decides what goes in and what is published. The code
> as a whole has not been independently reviewed by people. Please use KIKokon with care and start with data that does not
> matter.

<p align="center">
  <img src="docs/screenshots/kikokon/readme-taskboard.png" alt="KIKokon task board with neutral demo data" width="900">
</p>

## Quick start

You need a 64-bit Linux or macOS host (on Windows: WSL 2) with Docker Engine and the Compose plugin
(`docker compose version` v2.20 or newer), free port `80` (bound to `127.0.0.1` by default; the backend is only
reached through the frontend proxy), and `git` and `openssl`.
The stack uses SQLite; nothing else has to be installed.

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon

# Secrets live outside the clone and are never committed.
cat > ../kikokon.env <<EOF
WEBHOOK_SECRET=$(openssl rand -hex 32)
DJANGO_SECRET_KEY=$(openssl rand -hex 50)
KIKOKON_IMAGE_REGISTRY=local/kikokon
EOF

docker compose --env-file ../kikokon.env -f docker/docker-compose.yml up -d --build
```

This builds the images from source (10–20 minutes on a Raspberry Pi). `local/kikokon` is only a name for them; it keeps Docker
from loading images from the internet instead.

Planning, board and releases work on their own. Pull requests, merges and AI runs need a [Forgejo](https://forgejo.org/)
server: your own or the bundled one. An [installer](docs/installation.en.md#installer-for-a-new-installation) sets up KIKokon and,
if you like, this Forgejo. It needs [ready-made images](docs/installation.en.md#34-option-0-ready-made-images-from-ghcrio) of this version.
With GitHub, KIKokon can only connect repositories and sync issues and milestones so far.

Check that it runs, read the one-time setup code from the backend log, optionally load the neutral demo project
and open [http://localhost/](http://localhost/):

```bash
curl http://localhost/api/v1/health               # {"status": "ok", ...}
docker logs kikokon-backend                       # shows the one-time setup code
docker exec kikokon-backend python manage.py seed_demo
```

On the first visit, the web UI walks you through creating the admin account (username, password and the one-time
setup code from the backend log). Write protection is enabled automatically afterwards. API tokens can never be
created anonymously.

Sign in before opening the [API documentation](http://localhost/api/v1/docs).
API reads require a session or token even when write protection is disabled. See [scripts and status checks](docs/installation.en.md#311-scripts-and-status-checks) for public endpoints and API tokens.
By default the frontend listens only on `127.0.0.1:80`. Once the admin account is set up, add
`KIKOKON_BIND_HOST=0.0.0.0` (or a specific LAN address) to `../kikokon.env` and re-run `up -d` to expose the
web UI to other devices on your network.

**Podman instead of Docker:** [Installing KIKokon with Podman](docs/installation/podman.en.md), without root and without Compose.

**Raspberry Pi with Portainer:** [Installing KIKokon on the Raspberry Pi with Portainer](docs/installation/raspberry-pi-portainer.en.md), without a registry.

**Next steps:** [docs/installation.en.md](docs/installation.en.md) covers Raspberry Pi, Portainer, PostgreSQL, updates and
backups (German: [docs/installation.md](docs/installation.md)).

## Features

- **Projects, threads and tasks:** Threads bundle what belongs together. Project goals and architecture rules are passed on
  to every task and every AI run.
- **AI agents in a sandbox:** A separate worker implements tasks in their own Git worktree and opens a pull request. It runs
  OpenCode with any provider that offers an OpenAI-compatible API, or Claude Code with your own subscription. The worker is
  new; so far we have only used it in trials: [status and limits](docs/installation/worker.md) (German).
- **Humans decide:** Review, CI and test results are visible on the task. Merged work stays in review until the product owner
  approves a release for a stage.
- **Releases and stages:** Release plans, test and production stages, rollback to an earlier release and a readable change
  report for end users.
- **Knowledge next to the task:** Code map, specifications, whiteboard and documentation.
- **Quality and compliance:** Components and vulnerabilities, records of processing activities and a service desk that
  [ticket systems can feed via webhook](docs/bedienung/ticketsysteme.md).
- **Operations:** `kikokon doctor` checks the installation from the outside, backs up the database and restores it. As a
  watcher it supplies [metrics and alerts](deploy/waechter/README.md).
- **Self-hosted and open:** Django and React, SQLite or PostgreSQL, on a Raspberry Pi as well as on a server; integrates with
  Forgejo and Forgejo Actions.

The user interface is currently in German.

## Documentation

The [documentation start page](docs/README.md) lists everything. The installation guide is available in English, the other
pages are in German:

| You want to … | Start here |
| :--- | :--- |
| get to know KIKokon | [First steps](docs/einstieg/erste-schritte.md), [from idea to release](docs/einstieg/ablauf.md) |
| set it up | [Installation (English)](docs/installation.en.md), [AI worker](docs/installation/worker.md), [OpenShift](openshift/README.md) |
| work with it | [Roles and permissions](docs/bedienung/rollen.md), [search](docs/bedienung/suche.md), [notifications](docs/bedienung/benachrichtigungen.md) |
| operate it | [KIKokon does not respond](docs/betrieb/runbook-kikokon-reagiert-nicht.md), [diagnosis and monitoring](deploy/waechter/README.md) |
| develop it | [Architecture](docs/mitentwickeln/architektur.md), [development and maintenance](docs/mitentwickeln/entwicklung.md) |

## Contributing

Contributions are welcome: bug reports, documentation fixes and pull requests. Workflow, code style,
tests and the DCO sign-off are described in [CONTRIBUTING.md](CONTRIBUTING.md) (English and German),
manual work in an IDE in [docs/mitentwickeln/tasks-von-hand.md](docs/mitentwickeln/tasks-von-hand.md). Templates for
[issues](.github/ISSUE_TEMPLATE/) and [pull requests](.github/pull_request_template.md) and the required
reviewers in [CODEOWNERS](.github/CODEOWNERS) live under `.github/`. How maintainers take over external
pull requests is explained in [docs/mitentwickeln/beitraege-uebernehmen.md](docs/mitentwickeln/beitraege-uebernehmen.md).
Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md). Questions and ideas are welcome in
[GitHub Discussions](https://github.com/kikokon/kikokon/discussions); changes per release are listed in
[CHANGELOG.md](CHANGELOG.md).

Before opening a pull request, run the checks locally:

```bash
(cd backend && python manage.py check && python manage.py test)
(cd frontend && npm ci --legacy-peer-deps && npm run verify)
```

## Security

Please report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), never as a public issue.
Tokens and secrets belong in environment variables only; the templates in `deploy/` contain placeholders.

## License

The source code is licensed under the [EUPL 1.2](LICENSE). The name, logo and brand assets are excluded
from the EUPL, see [NOTICE](NOTICE) and the [trademark policy](TRADEMARKS.md). The [brand kit](docs/brand/README.md)
contains the brand assets and the font license. Third-party licenses are listed in
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## Support KIKokon

KIKokon is developed in spare time. Financial support will soon be possible via GitHub Sponsors; the
*Sponsor* button appears in the repository as soon as the profile is activated. Contributions go towards

- AI quotas for implementing and reviewing tasks,
- test hardware (e.g. ARM64 single-board computers),
- development time for maintenance, security updates and documentation.

Bug reports, documentation improvements and pull requests are just as valuable, see
[CONTRIBUTING.md](CONTRIBUTING.md).
