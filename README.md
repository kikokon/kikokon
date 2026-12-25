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

<p align="center">
  <img src="docs/screenshots/kikokon/readme-taskboard.png" alt="KIKokon task board with neutral demo data" width="900">
</p>

## Quick start

You need a 64-bit Linux or macOS host (on Windows: WSL 2) with Docker Engine and the Compose plugin
(`docker compose version` v2.20 or newer), free ports `80` and `8000`, and `git` and `openssl`.
The stack uses SQLite; nothing else has to be installed.

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon

# Secrets live outside the clone and are never committed.
cat > ../kikokon.env <<EOF
WATCHTOWER_API_TOKEN=$(openssl rand -hex 32)
WEBHOOK_SECRET=$(openssl rand -hex 32)
DJANGO_SECRET_KEY=$(openssl rand -hex 50)
EOF

docker compose --env-file ../kikokon.env -f docker/docker-compose.yml up -d
```

This pulls the multi-arch images (`linux/amd64`, `linux/arm64`) from `ghcr.io/kikokon`. To build the images
from source instead, add `--build` to the last command (10–20 minutes on a Raspberry Pi).

Check that it runs, load the neutral demo project and open [http://localhost/](http://localhost/):

```bash
curl http://localhost:8000/api/v1/health          # {"status": "ok", ...}
docker exec kikokon-backend python manage.py seed_demo
```

The API documentation is at [http://localhost:8000/api/v1/docs](http://localhost:8000/api/v1/docs).
Before other devices in your network can reach the instance, turn on write protection under
*Einstellungen › Schreibschutz der API* (settings › API write protection).

**Next steps:** [docs/INSTALLATION.md](docs/INSTALLATION.md) covers PostgreSQL, the private configuration
file, Raspberry Pi 4/5, Portainer, updates via Watchtower, backups and local development without Docker.
The optional AI worker for agent runs, builds and previews is described in [docs/worker-setup.md](docs/worker-setup.md).

## Features

- **Projects, threads and tasks:** Feature threads bundle user stories and tasks; project goals and
  architecture rules are passed on to every task and every AI run.
- **AI agents in a sandbox:** Claude Code, Codex, Gemini or local models via Ollama work in their own
  Git worktree on a separate worker host and open a pull request. Runs are asynchronous and logged with prompt history.
- **Humans decide:** Review, CI results and test metrics are visible on the task; merged pull requests
  stay in review until the product owner approves a release for a stage.
- **Releases and stages:** Release plans, test and production stages, rollback to an earlier release
  and a plain-language change report for end users.
- **Code map and specifications:** Repository overview, specifications, whiteboard and documentation
  next to the tasks they belong to.
- **Quality and compliance:** SBOM and vulnerability overview, records of processing activities and a service desk that any ticket system can feed via webhook.
- **Self-hosted and open:** Django and React, SQLite or PostgreSQL, runs on a Raspberry Pi as well as on
  a server; integrates with Forgejo and its Actions.

The user interface is currently in German.

### Connecting ticket systems via webhook

Any ticket system or service desk can talk to KIKokon via webhook. Incoming tickets show up under
`/servicedesk`; KIKokon creates a development task for each one and recognises repeated deliveries of
the same ticket ID (no duplicate task). The generic JSON adapter is the default:

```bash
curl -X POST https://kikokon.example.org/api/v1/servicedesk/webhook/generic \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: $WEBHOOK_SECRET" \
  -d '{
        "external_ticket_id": "TICKET-2026-0042",
        "title": "Export fails for umlauts",
        "description": "The CSV export aborts with HTTP 500.",
        "reporter": {"email": "reporter@example.org"},
        "priority": "high",
        "type": "incident"
      }'
```

- Endpoint: `POST /api/v1/servicedesk/webhook/{adapter}`, protected by the `X-Webhook-Secret` header
  (same value as `WEBHOOK_SECRET`).
- The generic adapter also accepts `ticket_id`/`id`, `subject`/`summary`, `body`/`message`,
  `severity`/`priority` and `metadata` as prefilled context, so any ticket system's webhook
  configuration can usually map its fields directly.
- Adapters for a specific format can be added as a module in `backend/apps/servicedesk/adapters/optional/`
  (list `ADAPTERS`); they are then reachable at `/api/v1/servicedesk/webhook/<id>`.
  `GET /api/v1/servicedesk/adapters` lists all registered adapters with example payloads.

## Documentation

| Topic | Document |
| :--- | :--- |
| Installation (SQLite, PostgreSQL, Raspberry Pi, Portainer) | [docs/INSTALLATION.md](docs/INSTALLATION.md) |
| AI worker | [docs/worker-setup.md](docs/worker-setup.md) |
| Operation, CI, public export and maintenance (German) | [README.de.md](README.de.md) |
| Container templates and environment variables | [deploy/compose.env.example](deploy/compose.env.example), [openshift/README.md](openshift/README.md) |
| Brand kit | [docs/brand/README.md](docs/brand/README.md) |
| Architecture decisions (ADRs, German) | [docs/entscheidungen/](docs/entscheidungen/README.md) |

## Contributing

Contributions are welcome: bug reports, documentation fixes and pull requests. Workflow, code style,
tests and the DCO sign-off are described in [CONTRIBUTING.md](CONTRIBUTING.md) (English and German),
manual work in an IDE in [docs/CONTRIBUTING-manuell.md](docs/CONTRIBUTING-manuell.md). Templates for
[issues](.github/ISSUE_TEMPLATE/) and [pull requests](.github/pull_request_template.md) and the required
reviewers in [CODEOWNERS](.github/CODEOWNERS) live under `.github/`. How maintainers take over external
pull requests is explained in [docs/BEITRAEGE_UEBERNEHMEN.md](docs/BEITRAEGE_UEBERNEHMEN.md).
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
