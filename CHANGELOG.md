# Changelog

All notable changes to KIKokon are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The version number is defined once in [`backend/VERSION`](backend/VERSION); the app shows it in its
version badge and the release images carry it as `org.opencontainers.image.version`.

## [Unreleased]

## [0.2.0] - 2026-12-25

### Added

- Notifications for automation halts and other events, sent in the background, with channels for
  web push, e-mail (SMTP), MQTT and generic webhooks, a settings page and a delivery log.
- SBOM component list for projects and applications; the CVE view also shows medium and low findings
  from the CI audit.
- Incidents from AI runs are visible and can be turned into follow-up tasks; guardrails stop AI runs on
  the worker from running commands outside their own task.
- CI failures can be analysed inside KIKokon: masked job log excerpt, fed into the rework, a secret scan
  before publishing and a guided clean-up of a feature branch's history.
- Central overview of all automation runs and dashboard status cards for automation, AI runs, queue and
  releases.
- Release history stores the end-user change report and the process diagram.
- Comments can optionally be passed to the AI implementation as additional context.
- Automation runs use a default skill (test-driven development) when a task has none.
- Architecture decision records under `docs/entscheidungen/` and a roadmap rewritten from the current
  backlog, with an age check in the export.
- Build profile from the worker is shown in the project.

### Changed

- The service desk accepts any ticket system through a generic webhook instead of naming one product.
- The instance time zone is configured centrally instead of being fixed in the frontend.
- Remaining transition code from the KIKokon rename and duplicate image builds were removed.

### Fixed

- Tasks can no longer be moved out of a release that is already rolled out.
- Overlap decisions are saved atomically.
- The build gate check survives a restart of the worker agent.
- Resuming an automation run no longer overwrites newer commits on the task branch.
- Backend tests no longer depend on the `.git` file of a worktree.

## [0.1.0] - 2026-12-23

First public release.

### Added

- Projects, feature threads, user stories and tasks; project goals and architecture rules are passed on
  to every task and every AI run.
- AI agents (Claude Code, Codex, Gemini or local models via Ollama) implement tasks asynchronously in their
  own Git worktree on a separate worker host and open a pull request; every run is logged with its prompt history.
- Human review: CI results and test metrics on the task; merged pull requests stay in review until the
  product owner approves a release for a stage.
- Release plans, test and production stages, rollback to an earlier release and a plain-language change
  report for end users.
- Code map, specifications, whiteboard, SBOM and vulnerability overview, records of processing
  activities and a service desk.
- Self-hosting with Docker Compose or Portainer on SQLite or PostgreSQL, multi-arch images
  (`linux/amd64`, `linux/arm64`) on `ghcr.io/kikokon` with SBOM and Trivy scan.
- Community files: [Code of Conduct](CODE_OF_CONDUCT.md), [contributing guide](CONTRIBUTING.md),
  [security policy](SECURITY.md), issue and pull request templates.

[Unreleased]: https://github.com/kikokon/kikokon/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/kikokon/kikokon/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/kikokon/kikokon/releases/tag/v0.1.0
