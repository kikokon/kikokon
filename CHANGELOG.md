# Changelog

All notable changes to KIKokon are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The version number is defined once in `backend/VERSION`; the app shows it in its
version badge and the release images carry it as `org.opencontainers.image.version`.

## [Unreleased]

### Security

- TW-736: Backend images no longer contain a Django key or log files. Older images, including 0.1.0 and 0.2.0, did, and an
  installation without its own `DJANGO_SECRET_KEY` took that key over. This affects every Portainer stack from an older template,
  even with the variable set, because the template did not pass it on. If you started with one of them, set your own key now:
  [Change the Django key](docs/INSTALLATION.en.md#39-change-the-django-key). Everybody has to sign in again once; stored
  credentials stay readable. The build now stops if an image contains such files, KIKokon logs a note when it uses the key from
  the data folder, and the Portainer template passes `DJANGO_SECRET_KEY` to the backend. A key you already set there takes effect for the first time.
  A placeholder `<…>` left over from the example file counts as not set.

### Fixed

- TW-739: CI restarts BuildKit before retrying after a registry timeout, exports the build cache only after the image push,
  and no longer fails when the cache export fails. Each image imports one cache source instead of two.

- TW-729: When a build notification is missing, KIKokon checks the latest matching Forgejo
  push for a successful image job and reports whether the job is running or waiting for a runner.
  CI retries transient image push failures once, even when BuildKit ends with a generic error.

- TW-618: KIKokon confirms the Git address of an existing clone once when the Rust worker
  reports `ORIGIN_UNCONFIRMED`, then retries worktree preparation. Each worker needs its
  own clone. Python agent checks now distinguish a missing repository from a missing worktree,
  including after a restart.

- TW-738: The inventory sync only uses the inventory repository from the settings and no longer looks for an application with
  a fixed name. If the setting is empty, the sync says so.
- TW-738: The installation guide now says which Raspberry Pi KIKokon is tested on (Raspberry Pi 5).

### Added

- TW-734: The public documentation now has a [start page](docs/README.md) and is sorted by what you want to do: get started,
  install, use, operate, develop. New pages cover the first steps, the container worker, notifications, ticket systems and the
  roadmap, and there is an English [installation guide](docs/INSTALLATION.en.md). The READMEs are shorter. Internal task
  numbers are gone from these pages.
- TW-734: The public compose template passes `WORKER_HOST` and `WORKER_TOKEN` to the backend. Without them, the container
  worker could not be connected.
- TW-734: The public export also stops on images and long Base64 blocks embedded in any text file, not only in HTML, SVG,
  Markdown, XML and CSS. With `--run-tests`, the tests run in a copy, so generated keys and logs no longer reach the archive.
- TW-620: The database queue assigns jobs in worker order, preferring reachable workers
  and waking eligible sleepers when needed. Restarts preserve worktree assignments
  and release slots held by abandoned concept runs.
- TW-733: The public export now stops on images, PDFs, fonts and archives that nobody has approved. Path and
  SHA-256 must be listed; a changed file needs a new approval. Internal decisions, concepts, plans and old
  screenshots are no longer exported. New: an [architecture overview](docs/mitentwickeln/architektur.md) and a guide for
  [old worker variable names](docs/installation/alte-variablennamen.md).
- TW-640: When the worker is disconnected via `manage.py doctor_worker disconnect`, `/api/v1/ai/worker/status`,
  `/worker/wake` and `/worker/sleep` now report `disconnected: true` (including while sleeping or unreachable, and
  `false` when no worker is configured). The top header persistently displays a warning badge ("Getrennt"), a
  warning-colored status dot on narrow viewports, and an accessible notice (via keyboard, screen reader, touch and
  hover) explaining how to reconnect on the backend console while keeping Wake and Sleep unchanged.
- The Python worker now syncs task branches locally with their target branch using Git. Only conflicts,
  including competing Django migrations, require AI assistance. Automation approves its own published
  commit once CI passes. Repositories without CI use the existing verification and merge rules.
- Both Docker Compose templates support optional backend log forwarding to Graylog or Syslog.
  Forwarding is off by default. The sender redacts credentials before truncating long messages
  and stack traces. [Setup guide in German](docs/betrieb/LOG_WEITERLEITUNG.md)
- Database backup with one command: `kikokon doctor backup` creates a consistent copy of the SQLite or PostgreSQL
  database while KIKokon keeps running. SQLite copies pass an integrity check before they are kept; existing
  backups are never deleted.
- Restore with one command: `kikokon doctor restore` checks the backup, asks for confirmation, saves the current
  state, replaces the database and waits until KIKokon runs again. If that fails, the previous state is restored.
- `kikokon doctor`, a small standalone program that checks containers, backend, user interface, database,
  migrations and disk space from the outside. After confirmation it starts or restarts containers; every call
  is logged.
- Read-only watcher container with metrics for Prometheus, alert rules and a Grafana dashboard, with examples
  for Docker Compose, Portainer and OpenShift, and a runbook for outages (German).
- Metrics for Prometheus on AI runs: incidents, questions, follow-up tasks, run results and halted automation runs with
  their reason, plus a Grafana dashboard. Numbers only, behind a separate read-only token (`KIKOKON_METRICS_TOKEN`); off by default.
- Administrators see "Applications" in the menu. The role profile dialog can add further menu items to a role; roles without
  such a setting keep their menu.
- Short links open items straight from the address bar: `/TW-123`, `/TH-12`, `/DRAFT-13` or `/v1.4.0`. Projects and
  applications can have an optional short key, for example `/KASSE` or `/KASSE/DRAFT-13`. A renamed draft release
  stays reachable under its old draft name.
- The prompt and audit history can also show all incidents from AI runs, including acknowledged ones, filtered by
  project, release or task.
- A missing application can be created directly from the project dialog and is linked to the project right away.
- A failed CI job can report its failed tests and a short, redacted log excerpt to KIKokon (`scripts/ci_report_failure.py`).
  The automation run shows them for exactly that commit and passes them to the AI for the fix. The guide is in German:
  [docs/betrieb/ci-fehler-melden.md](docs/betrieb/ci-fehler-melden.md).
- The license notices of a project open the component list, filtered to the affected packages and with the reason. Packages
  without license information whose license was checked by hand no longer count, as long as name and version match exactly.
- `kikokon doctor bericht` prints a report for getting help from a colleague or any AI assistant: check results, versions,
  recent log lines, the matching runbook sections and a ready-made question (German). Passwords, tokens and addresses are
  redacted on a best-effort basis; the program itself sends nothing.
- The worker can clone new repositories from your own Forgejo over plain HTTP if the administrator allows its exact host and
  port on the worker (`TW_GIT_HTTP_HOSTS`). Off by default; all other HTTP addresses stay blocked.
- `kikokon doctor` and the watcher container also work with Podman. The guide lists the supported platforms and what
  has been tested on each (German).
- AI runs on repositories with a `Cargo.lock` get the Rust packages prepared by the worker, so `cargo` works without network
  access. Build results stay out of the worktree. If Rust is missing on the worker, the run continues with a note.
- Concept chat: pick files and folders of the project repository by hand (up to 8). They go to the AI first in every round.
  The chat lists which files the AI actually received in the last round and which chosen ones could not be read.
- Concept chat: the AI can request missing files of the project repository by path or by words from the file name. KIKokon
  loads them and asks the same question again, at most twice per message; administrators can lower the limit or turn it off.
- Concept chat: "Mit mehr Kontext wiederholen" asks the last question again with added files and replaces the old answer
  once the new one is there. The old answer stays in the prompt history.

### Changed

- TW-726: The settings page is split into areas on three levels (my settings, roles, application), each with its own
  address below `/settings`. Search jumps to a setting. Saving sends only changed values from all areas, unsaved input
  survives switching areas and background refreshes, and KIKokon asks before leaving the page or restoring defaults.
- TW-711: Projects can now configure path-based test scopes (`test_scopes`, ADMIN-only with audit log) with path patterns,
  check commands, neutral files (e.g. `CHANGELOG.md`), and cross-reference files. During AI runs (automation and dialog),
  only the check commands of the parts affected by the actual worktree diff against the task base are executed and required;
  unconfigured projects, CI, check tasks demanding full suites, and repos without CI keep running all commands. Both the
  Python agent and Rust worker include old and new paths on renames in `/worktree/status` (`--no-renames`).
- TW-709: The configured AI implementation timeout (`automation_run_timeout_minutes`, up to 120 minutes) now applies
  consistently to dialog runs, AI branch sync runs, and automation runs, while refinement and other short runs keep
  their own limits. The backend enforces the configured limit as default and upper bound, the dialog displays the
  active limit, stale-run detection (including `kikokon doctor`) respects each run's own limit plus reserve, and
  timed-out runs show a clear message with next steps and whether changes remain in the worktree at the task, in AI
  runs, and on automation halts.
- TW-635: AI runs for KIKokon now run the full Django backend test suite in parallel (`python manage.py test --parallel auto`),
  which makes the suite much faster. The worker evaluates parallel test logs with the
  same sandbox rules, keeps aborts without test names as failures until a full green suite runs, and allows a serial fallback
  if the sandbox blocks parallel worker processes.
- The test stage shows which release it is based on, how many changes have been added since and which open releases it already
  contains tasks from. While a new build is running, it no longer warns that the stage is outdated.
- The release and thread filters on the task board offer closed entries only while "Closed" is ticked. Threads are sorted
  by number.

### Fixed

- The new columns `sync_ci_required` (tasks) and `test_scopes` (projects) now have database defaults, so the
  previous version can still create tasks and projects after a rollback.
- TW-720: Bounded `worker_online` in `GET /api/v1/health/operations` on PostgreSQL when the database is frozen or
  unresponsive with `CLI_WORKER_ENABLED=True`. `operations()` now checks `database_ready()` once upfront, skips
  database-backed worker and oldest-run queries when unready (returning `worker_online: null` as unknown, or `"disabled"`
  when the worker is disabled), runs PostgreSQL worker checks in at most one bounded background probe per process (1s
  wait) that always closes its Django DB connection, keeps `/api/v1/health` responsive, preserves `false` for real
  worker outages, and recovers automatically without restart.
- TW-642: Bounded `oldest_run_age_seconds` in `GET /api/v1/health/operations` when the database is unresponsive or
  frozen. The check now reuses `database_ready()` before querying, runs PostgreSQL queries in a single bounded
  background probe per process (at most one active probe, closing connections on completion), returns HTTP 200 with
  `oldest_run_age_seconds: null` within ~2 seconds while preserving `worker_online` and `api_error_rate`, keeps
  `/api/v1/health` responsive, and recovers automatically without a restart once the database responds again.
- TW-641: Fixed a race condition between overlap analysis completion (`store_analysis_result`) and state refresh
  (`refresh_running_state`) where a stale in-memory task could overwrite a finished `DONE` touch surface with `FAILED`
  or halt automation between run completion and result persistence. Both paths now reload and guard the task under a
  transaction lock, parse finished `SUCCESS` runs directly, ignore stale or already-processed runs, trigger
  `pending_start` at most once, and run quota-fallback restarts and pending starts outside the lock.
- TW-639: Minor AI-run incidents no longer escalate to severe when they negate data changes ("Keine Datenänderung" / "Keine Datenänderungen", optionally with "oder Nacharbeit [nötig/erforderlich]" and no restriction in the same sentence), mention "Secret" only inside class, test or source file names (e.g. `SecretFinding`, `test_secret_scan_reports_line`, `secret_scan.py`), or reference files inside the task's own worker-reported worktree (consistent on re-read in automation, API and halt messages). Worker-proven sandbox skips now also recognize "übersprangen", "übersprang" and "überspringen", and the incident section end matcher bounds marker repetitions to avoid backtracking on long lines.
- TW-711 / TW-709: Timed-out AI runs no longer discard reported failed tests or worker-reported parallel test errors;
  automation now halts with `TESTS_FAILED` regardless of `automation_require_test_evidence`, while green test lines on
  a timed-out run still never count as test evidence. The AI dialog now shows the refinement limit (`15:00`) for active
  refinement runs, including after reopening the dialog.
- TW-708: When a worker cannot check a worktree, task and release automation now explain how to retry or
  confirm the merge manually. After a merge in Forgejo, KIKokon checks the worktree in the background
  and removes it only if it is idle, clean and has no commits beyond the merged PR head. The Python agent
  now checks the same conditions as the Rust worker and coordinates cleanup with new job starts.
- TW-678: Before merging, KIKokon checks the protected worktree for open changes and local commits missing from the
  pull request. The automation run offers to publish the update and waits for checks on the new commit. Manual merges
  require confirmation if changes are missing or the worker cannot be reached. A running AI job blocks both actions.
- Concept chat: files for the AI are now chosen by the new message first and by the history second. Named files, folders
  and services are always included, rare names count more, test files are read only on request, Rust files are supported.
- Projects can be saved with the statuses "Idea" and "In operation" and with the portfolio priority "Strategic" again.
  Editing a project no longer resets its budget, priority, intake data or pause state.
- Click dummies of type "images" no longer ask the AI to start a browser, which its guardrails block. Check tasks whose
  description asks for a change to a repository file show a hint before they start.
- Text links in automation, pipeline and release panels are at least 44 px high on phones.
- Concept chat: a round no longer fails when the project repository is missing on the worker. The worker now really tries to
  clone it first; if that fails, the AI answers without the code and the chat shows the reason given by the worker.
- If linking applications fails while creating a project, saving again no longer creates the project twice.
- Repositories chosen as related applications in a concept chat now reach the AI. They were cut off when the prompt was too
  long. The chat shows what was passed on in the last round, and questions about data structures prefer the data model files.
- AI runs test with the tools a project actually uses. A test tool that only appears in the task description no longer stops
  the automation run, and plans from a concept no longer name tools the repository does not use.
- Backend tests of a pull request also run under the conditions of an AI run (no network, no local servers, own temp folder),
  so false alarms caused by the sandbox show up in CI instead of stopping the next AI run.
- Saving a feature thread in the edit dialog no longer deletes its documentation, runbook and training material, and no
  longer lifts a pause. The API now changes only the fields it receives.
- The documentation dialog shows the saved state when it is opened again, including the switch for the public handbook.
- The tests of `kikokon doctor` also work with the long temp paths of AI runs; CI now checks them with a path of that length.
- The report of a failed CI test run shows the failed tests again. Sample findings printed by our own tests are no longer
  mistaken for vulnerabilities.
- Check tasks are told where to put their reports, so the AI no longer triggers an incident by looking up the folder.
  Listing all environment variables is now blocked there without exception.
- AI runs with many tests blocked by the sandbox are rated as minor even if the report shortens or summarises the list of tests.
- Attempts an AI run corrected itself, such as a mistyped test command, count as minor incidents. A collapsed list after the
  incident section is no longer read as part of the last incident.
- Rust tests blocked by the sandbox are recognised even if a message from `cargo` lands in the middle of a test name.
- Existing tests that fail in an AI run only because the sandbox blocks sockets no longer stop the automation run. The worker
  proves this from the log of the run; the incident stays visible as minor, and the merge still needs a green CI.
- The guardrails for AI runs check the target files of file changes made by Codex: only files inside the task's own worktree are
  allowed. The content is no longer mistaken for a shell command.
- Check tasks no longer report failed tests and severe incidents that came from our own test suite calling npm. Identical
  incidents are listed once with their number.
- Vulnerabilities found by the CI audit appear in the vulnerability list again. Since roles are enforced, the CI could only
  report the counts, so a project showed a finding that the list did not contain.
- Validation errors from the API are shown as readable text instead of `[object Object]`.
- The documented manual PostgreSQL restore now empties the database first. Before, tables added after the backup
  stayed behind and could break the next migration.
- The UI audit (`npm run audit:ui`) works again now that reading the API requires a login. It signs in with a throwaway account
  and also covers a filled inbox and running and halted automation runs.
  Its browser container runs without network access, so the audit also works inside AI runs.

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
- Architecture decision records and a roadmap rewritten from the current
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
