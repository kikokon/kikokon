# Changelog

All notable changes to KIKokon are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The version number is defined once in [`backend/VERSION`](backend/VERSION); the app shows it in its
version badge and the release images carry it as `org.opencontainers.image.version`.

## [Unreleased]

## [1.2.1] - 2027-01-02

From this version on, concept chats, help, planning and checks can no longer search the web on the worker. Paste or attach what
the AI should know from there. Runs that change code are not affected.

### Security

- TW-886: In read-only runs (check tasks, analyses) the AI programs of both workers no longer get web tools, sub-agents or
  MCP servers. Approved check commands can still use the network. Refused attempts that the worker can see appear as incidents
  on the run. Claude Code and Codex no longer apply settings from the checked repository in these runs; its `CLAUDE.md` or
  `AGENTS.md` still counts. If the worker finds that the lock is not possible, the run does not start and names the reason.
  For `agy` the command guard now also takes effect in writing runs. After a finished run the worker compares whether
  `agy` asked the guard for every call; otherwise the run counts as failed. Once the worker is updated, it replaces the
  older hook entry itself.
- TW-887: "Determine affected files" can no longer change the task's working copy, even if the model tries to write. This also
  holds after waiting in the queue or a restart. If no suitable worker supports read-only runs, the analysis does not start and
  names the reason.

### Fixed

- TW-907: The button for promoting a release stays locked until the comparison with the version in the code is finished. Before, it was free
  for a moment after assigning a version number, and a click at that time could get lost.
- TW-888: Check tasks on the container worker read the newest commit of the target branch in a folder of their own, and the
  result names that commit. Clones and other tasks stay untouched. Check tasks only go to workers that support this. A
  result that does not name its commit no longer counts. Of all commands the container worker runs only the approved check
  commands, and it refuses a target branch it cannot use instead of reading another one.
- TW-889: An empty repository path now follows the repository root of the worker, so new projects work on the container worker
  without editing the path. A relative path or one outside that root is refused with a message at the field. Existing paths
  stay as they are. Errors in the repository assignment appear as a message instead of HTTP 500.
- TW-890: The worker status no longer claims that AI programs are installed when the worker has not reported them. Such values
  are now unknown.
- TW-896: The Compose templates pass on every setting the backend reads, for example `WORKER_MAC`, `REGISTRY_*`, `CORS_ALLOWED_ORIGINS` and
  `KIKOKON_METRICS_TOKEN`. Before, such entries had no effect. Empty values count as not set. Watchtower can sign in to a private
  registry with `REPO_USER` and `REPO_PASS`. The Forgejo token is now only used for the registry of Forgejo itself; a registry at
  another address needs `REGISTRY_TOKEN`.
- TW-905: The tests of the install script also run on macOS. External contribution, public pull request 2. The check of pull requests
  on GitHub no longer fails because of the owner of the checked-out files.
- TW-895: Before the first promotion of a release without a version number (`DRAFT-…` or another free name) to production, KIKokon asks for one. You can take the next
  patch, minor or major version or enter your own, also in the release plan. A number must be free and not lower than
  the highest one deployed, except for hotfixes. The same applies when you create or edit a
  release. Once deployed to production, a release keeps its number and tag. Going ahead without a number needs a confirmation, which is noted at the release.
  If the number differs from the version in the code (`backend/VERSION` or `VERSION`), a warning appears. Suggested and assigned
  numbers are now always the same.

## [1.2.0] - 2027-01-02

Versions 1.0 and 1.1 were used internally only and never published.

### Added

- TW-883: A new [guide](docs/installation/raspberry-pi-portainer.en.md) covers the installation on a Raspberry Pi with Portainer CE,
  without a registry: build the images, create the stack, log in, update, back up and restore.
- TW-657: `GIT_SERVER` selects the Git server. The default is `forgejo`, so existing installations stay as they are. With a wrong
  setting KIKokon still starts; connecting, cloning, publishing, sync and merge refuse with the reason before
  anything is pushed. `github` only covers the functions listed under TW-670 and TW-671.
- TW-659: `kikokon doctor check` reports a wrong or incomplete `GIT_SERVER` setting, without showing any value.

- TW-661: The compose template can run a bundled Forgejo (`COMPOSE_PROFILES=forgejo`). It is off by default, keeps its data
  in its own volume and is never updated automatically.
- TW-662: `deploy/install.sh` can set up this bundled Forgejo and connect KIKokon to it, with an admin account, an organization
  and an access token. If a step fails, nothing is left behind.
- TW-663: `deploy/install.sh` also sets up PostgreSQL, bundled or on an existing server. The bundled Forgejo then gets its own
  database there. An existing server is checked first and never changed by the installer.
- TW-664: `kikokon doctor backup` also backs up the repositories and the database of the bundled Forgejo, which stops for a
  short time. If only this part fails, the KIKokon backup still counts.
- TW-669: With `GIT_SERVER` set, KIKokon refuses a repository address that does not belong to this Git server when you create
  or edit a project or an application. Addresses saved earlier stay as they are.
- TW-670: First step towards GitHub as a Git server: KIKokon signs in with a fine-grained token and checks address, access and
  the write role of the account before it saves a repository. Apart from the sync in TW-671, all other Git functions stay locked with
  `GIT_SERVER=github`.
- TW-671: With GitHub, KIKokon syncs issues and milestones of a project. Pull requests and merges are prepared, but stay locked
  until KIKokon can read the check results.

- TW-748: `deploy/install.sh` sets up a new installation with Docker Compose. It checks the requirements, generates
  the secrets, starts KIKokon and names the next step. Existing installations are detected and stay unchanged
  ([installation guide](docs/installation.en.md#installer-for-a-new-installation)).

- TW-877: KIKokon and the worker can be installed with Podman alone, without root, Docker or Compose. One
  [guide](docs/installation/podman.en.md) covers macOS, Windows and Linux, and `deploy/podman/kikokon.sh` builds, starts, backs up and
  restores. It can also set up a local Forgejo. Tested on Linux, not yet on macOS and Windows. The Dockerfiles now name the registry of their base images, because Podman
  does not resolve short names by itself. Existing Docker and Portainer installations do not change.

### Changed

- TW-884: The Portainer template no longer contains the old project name. **Existing Portainer stacks** must set `KIKOKON_DATA_VOLUME` and
  `KIKOKON_DOCS_VOLUME` to their current volume names before they use the new template; the
  [guide](docs/installation/raspberry-pi-portainer.en.md#6-update) shows how to find them. Without them the stack does not start, and the
  data stays untouched. On OpenShift the data PVC is now called `kikokon-data`.
- After switching to another Forgejo server or repository, a stored pull request or issue number is used only if its saved address
  belongs to the configured repository, or if the entry names the task ID or uses the branch of the task. A repository that was
  renamed or moved to another owner on the same Forgejo is recognised by the redirect of its old name. Otherwise KIKokon
  leaves the entry unchanged and says how to link it again. This covers reading and merging pull requests, closing issues,
  milestones and webhooks. Tasks without a saved address work as before. Webhook events without a repository are only matched by
  task ID, and those for a pull request are rejected if the task has a repository. Limit: a newly installed
  server under the same address with the same repository name cannot be told apart.
- The pull request that brings a hotfix back to `main` is recognised after a rename or a move by the release ID in its description.
  The same path on another server no longer lifts the lock for production.
- A release uses its stored milestone only if the title matches its version. Otherwise KIKokon looks for the milestone by title or
  creates it, so switching to GitHub and back no longer touches or closes somebody else's milestone. A draft milestone is renamed
  with its release. If a released version is renamed, a new milestone is created and the old one stays as it is.
- The issue import names issues it skips because their number is already linked to a task under another server address.

- TW-665: The installation guide explains how to choose a Git server, prepare an existing PostgreSQL and work without CI. The
  runbook describes how to move the bundled Forgejo to a new major version and back with the backup.

- TW-658: The settings page "Verbindungen" shows the selected Git server, which of its values are set (never the values) and,
  if the configuration is wrong, the reason. Only administrators can see it.

- TW-777: The manual pull request, previews of pull requests, the repository name on a worker and the release pages use the
  common Git server interface and also support GitHub. An existing release page is updated instead of being created twice.
  With GitHub, a missing tag is created only on the commit that runs in production. GitHub stays locked until KIKokon can read its checks.

- TW-776: Files of a repository are read through the common Git server interface, which also supports GitHub: code map, design
  guides and implementation templates, inventory, check catalogs, plan checks, the migration check before a rollback, the
  roadmap draft and the pull requests of APEX exports. Paths that lead out of the repository are rejected, and error
  messages contain neither file contents nor tokens. Large Forgejo repositories are now listed completely up to 10,000 entries.
  If the Git server stops answering, the check before a rollback ends with the reason instead of a list of unread files.
  The migration check and the roadmap draft stay locked with GitHub until KIKokon can read its checks.

- TW-775: Test deployments of a release, hotfix branches, the back-merge pull request of a hotfix and the version shown for
  `:staging` use the common Git server interface and also work with GitHub. If the server cannot be reached, KIKokon stops
  the deployment check, hotfix or back-merge and shows the reason; the version display stays empty. Hotfixes with GitHub stay locked until KIKokon can read its checks.

- TW-774: Approving, merging, automation, release runs and the project overview reach the Git server through the common
  interface instead of calling Forgejo directly, so they also work with GitHub pull requests. If the server cannot report
  the check state, KIKokon shows the reason, never treats the state as green and stops the automation at once. The
  automatic project status now shows the real CI state of open pull requests instead of always "none". GitHub stays
  locked until KIKokon can read its checks. A GitHub pull request whose target branch changed after the approval is not merged.

### Security

- TW-876: The compose templates no longer accept every host name. By default they allow IP addresses, names without a dot, local
  endings such as `.local` and the addresses in `CSRF_TRUSTED_ORIGINS`. **If you open KIKokon under another domain**, set
  `DJANGO_ALLOWED_HOSTS=lan,kikokon.example.org` with your own name before you update, otherwise it answers with HTTP 400. A value you
  already set there now applies with every template. Log lines for failed logins and browser messages contain no control characters,
  and browser messages are limited to 120 per minute and process (`KIKOKON_CLIENT_LOG_PER_MINUTE`).
- TW-875: The development server (`npm run dev`, `start-pc-dev`) now tells the backend who is calling. Before, other devices on the same network counted as local and could create the first admin account without the setup code. The development Compose file listens only on the local machine and no longer ships a fixed `DJANGO_SECRET_KEY`. Its sessions end once with the update. Production setups are not affected.
- TW-869: Failed logins and wrong setup codes no longer make the server wait. Instead, KIKokon limits attempts across all server
  processes and answers 429 with the remaining seconds. A browser that has signed in before keeps its own counter, so an attacker cannot
  lock out its user. Admins change the limits under "Sicherheit und Konten".

### Changed

- TW-871: With Docker Compose and Podman the backend and frontend no longer run as root. At startup the backend adjusts the permissions of
  an existing data volume once; going back to an older version still works. Watchtower and its access to the Docker socket are now the
  Compose profile `updates`. **Existing installations with automatic updates:** set `COMPOSE_PROFILES=updates` before the next
  `docker compose up` or stack update (with PostgreSQL `postgres,updates`), otherwise updates stop (docs/installation.md, section 3.13).

### Fixed

- TW-870: The secret scan now also runs on macOS. It detects operating system and architecture, downloads the matching gitleaks build and
  checks its checksum. Unknown systems, a Bash older than 4.4 and a scanner that does not start are refused with a clear message, so the
  scan never reports success without having scanned.
- TW-743: Runs waiting for the same sleeping worker now share one wake attempt per interval instead of one each, and checks of open jobs
  follow the same limit. A worker that was switched off on purpose is no longer woken by these checks. A run whose worktree preparation times
  out three times in a row on a reachable worker ends as failed with a clear reason instead of being retried forever. Both limits can be
  changed in the worker settings.
- TW-807: A check run in the worktree is no longer treated as interrupted when its preparation (waking the worker, reading the worktree) or
  the start request takes longer than a minute. The preparation may take at most three minutes; after that the run fails with a clear reason.
  A run whose backend really stopped is still detected as before.
- TW-744: For repositories without CI, "Erneut prüfen und fortsetzen" now starts exactly one new check run after a failed one. A check run that
  is still waiting for its worker ends as failed after 180 minutes (new setting), and a check run for a newer commit replaces it. A check run
  that has started is never stopped, and a merge still needs a passed check run for exactly that commit.
- TW-819: With several workers, an AI run only goes to a worker that has the chosen agent installed. It waits for that worker or wakes it,
  even if another one is free. If no allowed worker has the agent, the run says which agent is missing and what to do, and fails after the
  maximum waiting time instead of waiting forever. A project that is assigned to certain workers now uses only those for every AI call,
  including calls without a repository such as planning and grooming; before, some of them went to the first worker. Automatic scaling follows the same rule, and the worker management shows the agents of
  each worker. With a single worker, or with workers that do not report their agents, nothing changes.
- TW-873: The privacy scan now checks file type changes with `--changed`, including symlinks replaced by regular files.
- TW-872: Codex audits now recognize a final verdict after a separate introduction. Earlier verdicts still invalidate the audit.
- TW-656: The CI/CD webhooks accept `X-Hub-Signature-256` as a real HMAC-SHA256 signature, checked before the JSON body is
  read. Before, KIKokon compared this header with the secret itself, so signed calls always got `401`. No webhook accepts the
  plain secret in `X-Hub-Signature-256` any more; send it in `X-Webhook-Secret`, which works as before. Non-ASCII
  values no longer cause a server error. Pull requests and merges with GitHub stay locked (TW-671).
- TW-808: Tasks use the repository path of the main application first again, then the path of the project. If both are set and differ, the project card shows a hint. A task whose worktree still lies in the project's repository stays there until it is cleaned up. A missing path no longer demands a confirmation when merging, and a missing "Repo-Wurzel" on the worker is named in the message.
- TW-806: If a worker's stored token can no longer be read or its address is not approved, KIKokon names the worker and the remedy instead of answering with a server error. Such a worker counts as not reachable and automatic scaling prefers the others. Other workers keep working, and the worker guide explains how to change a token.

## [0.2.1] - 2027-01-01

### Security

- TW-853: In the `organisation` profile only the login proxy and the fixed API token count. A Django session no longer gives access to
  the API, files or images, `/admin` answers 404 and the password login answers 403 without checking an account. The bundled nginx never
  forwarded `/admin`, so this needed direct access to the backend. **If you relied on a password or `/admin` as emergency access there,
  read "Portal ausgefallen" in `docs/installation/organisation.md` before updating.** The same applies to any other profile with `STRICT_AUTH=true`. Without it, nothing
  changes.
- TW-863: With oauth2-proxy at the root and below a path of one address, the session of the root also counted below the path when both used the same
  cookie secret, at the latest after signing out there. With different secrets, a large session below the path could not sign in at all. Below a path
  the cookie now has its own name. **Upgrade note:** with Compose, everyone below a path signs in once more. On OpenShift with a path, set
  `OAUTH2_PROXY_COOKIE_NAME: "_oauth2_proxy_pfad"` in your config map. The path in the exceptions of oauth2-proxy is now taken literally: a dot
  no longer stands for any character. Without a path nothing changes.
- TW-863: Images added to a change request in the service desk are now uploaded with the task. If an upload to an existing task fails, the image stays in
  the dialog and can be sent again, each one on its own. After an unclear answer such as a 502, KIKokon first checks whether the image is already
  stored. If not, the image stays open in the dialog and only its own button uploads it again, so it is not added twice. The same now applies to the
  ticket simulator, which also keeps the chosen project when the list reloads. Clicking a notification only reuses a window of the same installation, also when other applications or installations
  share the address, and otherwise opens a new one. A 403 with `detail` from another server is no longer shown as a message of KIKokon, and the default error page of nginx
  gives a neutral message with status and time. For this, every 403 of the API now carries `"app": "kikokon"`.
- TW-853: A portal user `[citizen]` never gets access or an account, whatever its identifier and roles say. A bracket inside brackets
  makes the whole role list unreadable, so it gives no role. Write an opening bracket inside a value as `&#40;`, also in
  `KIKOKON_PROXY_GROUP_ROLES`.
- TW-796: History and logs now always name the signed-in user. Many endpoints took the name from the freely settable header
  `X-KIKokon-User`; it now counts only in open operation without sign-in. Actions through an API token are marked with the
  token's name, for example `anna (API-Token „CI“)`, never with its value.
  **Upgrade note:** Existing entries stay unchanged and no migration is needed. New entries by scripts and AI tools that use a token
  show the token's creator and name instead of the name from their header, or instead of no name. Give each tool its own token with
  a clear name. Scripts that compare names in the API must expect the suffix. The filter "started by" finds a person's runs
  including those through tokens; usage statistics list tokens separately. With sign-in, code review ignores the parameter
  `username`: whoever approved the architecture, in person or through a token, can no longer approve the code under another name.
  Without a second person the thread stays in peer review and is not completed.
  Sign-in, roles, workers and webhooks are unchanged ([details, German](docs/bedienung/rollen.md#wer-im-verlauf-steht)).

- TW-794: A sign-in proxy in front of the frontend can now pass the user to the backend safely. nginx still clears all identity
  headers by default and forwards them only with `KIKOKON_LOGIN_PROXY_ENABLED=true`. The backend accepts the user only from an
  address in `KIKOKON_TRUSTED_PROXIES` and with the shared secret from `KIKOKON_PROXY_SECRET_FILE`, which the proxy sends in
  `X-KIKokon-Proxy-Secret`. If only one of the two is right, the request is rejected with HTTP 403. `X-Forwarded-Role` is still
  never used. The OpenShift example no longer trusts the pod network by default, `docker/docker-compose.login-proxy.yml` adds the
  settings for Compose, and `docker/login-proxy-probe.sh` checks the headers with the real nginx.
  **Upgrade note, only if `KIKOKON_TRUSTED_PROXIES` is set:** In the profile `organisation`, the backend no longer starts without
  the secret. Set it up before upgrading, or clear `KIKOKON_TRUSTED_PROXIES` if you only use the API token. On OpenShift, also apply
  the new `backend-deployment.yaml`, which mounts the secret. Before going back to an older backend, first switch off
  `KIKOKON_LOGIN_PROXY_ENABLED`, because older versions check only the address. In the other profiles,
  the address alone still works when the proxy calls the backend directly, and KIKokon logs a warning at every start. Installations
  without a sign-in proxy are unchanged ([setup, German](docs/installation/organisation.md#6-sicherer-weg-vom-anmelde-proxy-zum-backend)).

- TW-793: Sign-in through a trusted proxy now rejects accounts that are locked in KIKokon, users with neither a mapped group nor
  a role in their own account, and every user while the account cannot be checked. This also applies to reading. The interface
  shows the reason.
  **Upgrade note, only if `KIKOKON_TRUSTED_PROXIES` is set and the proxy sends `X-Forwarded-User`:** Until now, unknown users
  got the role DEVELOPER. Before upgrading, map their groups in `KIKOKON_PROXY_GROUP_ROLES` or create an account with the same
  name and a role. In the profile `organisation`, the mapped group now decides instead of the role in the account, so an
  account without a mapped group loses access; `KIKOKON_PROXY_ROLE_SOURCE=profile` restores the previous order. Without a group
  mapping the account still decides. The other profiles keep the previous order. A group mapping without any
  valid role stops startup when groups decide; single unusable entries and an empty mapping are logged as warnings. User names
  containing commas, control characters, invisible characters, special spaces or compatibility letters are rejected.
  Password sign-in, API tokens, workers and webhooks without this proxy header are unchanged
  ([details, German](docs/installation/organisation.md#5-zugang-und-rolle-bei-der-anmeldung-über-den-proxy)).

- TW-736: Backend images no longer contain a Django key or log files. Images 0.1.0 and 0.2.0 did, and an installation without
  its own `DJANGO_SECRET_KEY` took that key over
  ([change the Django key](docs/installation.en.md#39-change-the-django-key)). The build now stops if an image contains such files, KIKokon logs a note when it uses the key from
  the data folder, and the Portainer template passes `DJANGO_SECRET_KEY` to the backend.
  A placeholder `<…>` left over from the example file counts as not set.

### Added

- TW-826: Maintenance for all of KIKokon. A product owner or admin switches it on with a reason, next to the emergency stop or in the
  promote dialog. Nothing new starts, running work finishes, and queued work keeps its place. A notice on every page shows what is still
  open and when KIKokon is ready for the promote. Merges and worktree cleanup pause, promote and rollback still work. Maintenance only ends
  by hand, with a reminder after a configurable number of hours. `kikokon doctor automation pause` now sets the same lock.
- TW-848: When a filter or portal in front of KIKokon blocks a request, the message now says so and gives the time, instead of a generic error. This covers
  any 403 that KIKokon did not send, block pages with HTTP 200 and foreign error pages. What you typed stays in the form, a 403 from KIKokon still shows its own text, and a 502
  while the backend restarts is handled as before. The organisation guide has a checklist for whoever runs the portal (filter, time limit, upload size, methods, session).
  The login test stack also covers two installations below different paths of one address, and `tests/login/browser.mjs` checks all pages in a real browser.
  Push notifications no longer use the subscription of another installation at the root of the same address, and saved full links to own images
  and tasks open below the path and keep their way back. If an image cannot be uploaded with a new task, the dialog stays open with the images still
  missing, and saving again does not create a second task. When the portal bridge refuses the first request, the page shows its reason.
- TW-827: `kikokon doctor check` shows a hint when the program on the Docker host differs from the one in the watchdog container. Exit code and
  alerts stay the same. `kikokon doctor update` replaces it after a confirmation, checks first that the new program starts, and keeps the old
  one as `kikokon.alt`; `--dry-run` only shows what it would do. `kikokon --version` and `kikokon doctor bericht` name commit and build date.
  Programs installed before this change need one last manual copy ([guide, German](deploy/waechter/README.md#programm-aktualisieren)).
- TW-847: The portal bridge and the Compose and OpenShift templates, including oauth2-proxy, read the same `KIKOKON_BASE_PATH`. `/portal-abmelden` and
  `/oauth2/` are then below the path, and the portal's own sign-out address stays at its root. Cookies set below the path are valid only there, never with a
  cookie domain, so a browser can be signed in to several installations at one address. Requests without the path keep cookies for the whole address, and
  health checks, workers and webhooks that call KIKokon directly are unchanged. The settings show a hint when the base URL for links in notifications lacks the path.
  The guide now separates the portal address (`CSRF_TRUSTED_ORIGINS`) from the target address (`DJANGO_ALLOWED_HOSTS`). `docker-compose.login-proxy.yml`
  now passes `DJANGO_ALLOWED_HOSTS` to the backend, always together with `localhost` for the health check. If it is empty, all hosts are still allowed.
  **If it is already in your `.env`, it takes effect with this update, even without a path:** list every host name under which the proxy or other
  services call the backend, otherwise they get HTTP 400. **If you apply the new `openshift/oauth2-proxy.example.yaml`,
  first add `KIKOKON_BASE_PATH: ""` to your `kikokon-config`; without that key the new pods do not start.** That template now sets `OAUTH2_PROXY_API_ROUTES` and
  `OAUTH2_PROXY_SKIP_AUTH_ROUTES` in the deployment, so move your own changes there from the config map. Without a path, the sign-in, cookies and addresses
  stay the same ([guide](docs/installation/organisation.md#11-unter-einem-unterpfad), German).
  The bridge now rejects roles sent in two header lines in every case; two incomplete ones could otherwise form a valid role. **Upgrade note:**
  a portal must not put a space after a comma in `X-PVP-ROLES`. In the `organisation` profile, an unknown `KIKOKON_API_TOKEN_ROLE` now stops the
  start with a message instead of counting as `DEVELOPER`. The new `docker/docker-compose.organisation.yml` mounts the required key file and passes the
  emergency token on; without it the documented Compose calls did not start in this profile. An installation whose departments overlap with this one is
  no longer offered as a choice when its entry contains `*`.
- TW-828: The audit in the AI studio takes its verdict from the answer and no longer shows "APPROVED" by itself. Unless the answer starts with one plain
  verdict line and never repeats or contradicts it, or if a file did not reach the model completely, the result is "Nicht prüfbar" (not assessable).
  Audits run in the background, survive a page change and show which files the model got and what was cut. For every reading run in a repository, the worker sends the files named in the request first and in full, up to
  a limit in the settings; symbolic links, paths outside the repository and files with credentials are never sent. **Update the worker**: with an
  older one, an audit of repository files always ends as "Nicht prüfbar". The task and the project of an audit must belong together.
- TW-773: An ADMIN can delete a worker in the settings, after a confirmation with its name. If KIKokon refuses, for example because a task is
  still bound to the worker, the reason appears next to it. Unsaved entries for another worker stay.
- TW-846: The web interface can run below a path such as `https://portal.example.org/org.example.kikokon-t/`. Set `KIKOKON_BASE_PATH` on the
  frontend container; it takes effect at start, with the same image. Pages, files, API calls, short links, push notifications and browser settings
  then stay below that path, and two installations at one address keep their browser settings apart. An invalid path stops the start with a message.
  Requests without the path still work, so workers, webhooks and health checks are not affected. Without the setting nothing changes, and
  existing browser settings are kept ([guide](docs/installation/organisation.md#11-unter-einem-unterpfad), German).
- TW-795: Templates for oauth2-proxy (Compose and OpenShift) let an organisation sign people in through Keycloak, Entra ID or a portal
  that uses OIDC, without changing code. Claim names are configurable, including separate claims for first and last name. Webhooks
  and the health check stay reachable without a login and still need their own proof. Without the templates, only
  installations behind a sign-in proxy change: With `KIKOKON_LOGIN_PROXY_ENABLED=true`, writing without a sign-in or token is refused in
  every profile, and with `KIKOKON_PROXY_IDENTITY_HEADERS=true`, a request without `X-Forwarded-Subject` is always refused
  ([guide](docs/installation/organisation.md#10-anmeldung-mit-oauth2-proxy), German).
- TW-811: All compose templates pass `WORKER_ALLOWED_URLS` to the backend, so further workers can be approved without a YAML
  file. If it is empty, nothing changes ([connecting a worker](docs/installation/worker.md#5-kikokon-den-worker-nennen), German).
- TW-811: The Rust worker answers `POST /wake` like the Python agent and resets the idle counter of a service that puts the
  machine to sleep. The new setting `KIKOKON_WORKER_IDLE_FILE` names the counter file; without it, there is nothing to reset.
- TW-813: With several workers, KIKokon now notices when any of them fails, not only the first. `/api/v1/health/operations`
  also returns how many workers are configured, reachable and sleeping (numbers only, no names or addresses), and
  `kikokon doctor check` reports for example 1 of 2 reachable and points to the worker management. Workers that sleep without
  work or are switched off on purpose, by hand or by automatic scaling, do not count as an outage. If a run is waiting and none of the workers suitable for it can be
  reached, all of those count as missing. The watcher provides three new metrics and the
  alert `KIKokonWorkerFehlen`; `KIKokonWorkerOffline` now applies only to a single worker. To receive the alert, update the watcher and copy the
  updated `kikokon.rules.yml` ([monitoring workers](deploy/waechter/README.md#worker-und-warteschlange-überwachen)).
  `worker_online` is unchanged, and older and newer watchers and backends work together. `kikokon doctor check` also no longer reports
  "Python-Umgebung startet nicht" when the first worker is switched off on purpose.

- TW-796: New switch **Einzelbetrieb** for people who work alone (settings, **Allgemein**, default off, only `ADMIN` when signed in or
  through an ADMIN token). When on, the person who approved the architecture of a thread may also approve its peer review, so no second person checks it.
  All other checks and locks stay. Each such approval is listed with name and time in the history of the thread, now shown in the thread
  dialog, and the acceptance protocol no longer claims a second person. Switching on or off is recorded with the name.
  When off, only the message changes: it now says where to find the switch. The migration only adds a column with a default, so going back stays possible
  ([details, German](docs/bedienung/rollen.md#wer-im-verlauf-steht)).
- TW-809: Automation runs, the release plan and the test stage name a CI job that has been waiting for a runner for too long, for example
  because the machine is asleep. The time is a new setting (15 minutes by default). They also show when updating the test stage failed
  or its services do not answer after the start; that CI job is now red instead of silently green. Every CI job has a time limit, so a hanging build ends by itself.
  "Restart CI" no longer mistakes a run of another workflow for its own, and red checks of other workflows still count.
- TW-849: `KIKOKON_PROXY_ORGANISATIONS` accepts one pattern for all departments of an organisation. `OKZ=TEST-*` covers
  `ROLE(OKZ=TEST-ABT01)`, but not `TEST`, `TESTX` or `TESTX-ABT01`. The star is allowed only at the end, after `-`, `.` or `/`. A star in a
  person's role is never a pattern. With roles in several departments the highest one counts. Entries for other installations accept the same
  pattern, and departments of one organisation are never offered as a choice. Exact values and `OKZ=*` work as before.
  **Upgrade note:** A value ending in such a separator and a star used to be compared literally and is now a pattern. Any other star in a value,
  such as `TEST*` or `&#42;`, now stops the start with a message that names the setting. In the list of other installations such an entry
  is no longer offered and has to be corrected before the list can be saved again.
- TW-854: Behind a portal or sign-in proxy, the HTTPS rules now apply and people with very long role lists get in. With
  `KIKOKON_LOGIN_PROXY_ENABLED=true`, nginx passes `X-Forwarded-Proto` on (only `http` or `https`), and the bridge sets it itself.
  Behind `oauth2-proxy` this needs a web server in front that sets the header. KIKokon reads up to 32767 characters of roles
  with `KIKOKON_PROXY_GROUP_FORMAT=parameters`; longer lists give no access (HTTP 403), and above the header limits (64 KiB at the bridge) the answer is HTTP 431 with an explanation. The OpenShift template of the bridge now also has the network policy for the backend, the
  180 s timeout and no service account token. Without a sign-in proxy all limits stay, and a forwarded `X-Forwarded-Proto` has no
  effect, now also under `/media/`. HSTS is now off by default in the `organisation` profile, because it
  applies to the whole host, which behind a portal belongs to the portal. Through the bundled nginx, the old default of one year with subdomains
  reached browsers only with files under `/media/`, if the server in front sent `X-Forwarded-Proto: https`. If KIKokon has an address of its own, set `SECURE_HSTS_SECONDS`; the minimum of 3600 is gone, so you can start
  with a short time. **Upgrade note:** If you set `SECURE_HSTS_SECONDS` yourself and want subdomains covered as before, also set
  `SECURE_HSTS_INCLUDE_SUBDOMAINS=true`. Before applying the new bridge template, enter other
  services that call the backend, such as KEDA, Prometheus or a CI, in its network policy
  ([limits of portal, WAF and router, German](docs/installation/organisation.md#https-und-lange-rollenlisten)).
- TW-831: With sign-in through a proxy, the header shows the organisation of this installation, and people who are entitled to several
  organisations can switch. An `ADMIN` enters the other installations in the settings (**Verbindungen**): role parameter, display name and
  address, only `https://` (`http://localhost` for tests). KIKokon offers only organisations that a person's roles name; others are not
  mentioned, not even in the API. Someone without access here is forwarded if there is exactly one other organisation and can choose if there are several.
  Forwarding happens at most once and only to addresses from the settings. KIKokon asks before switching if text, numbers or dates may be unsaved.
  Needs `KIKOKON_PROXY_GROUP_FORMAT=parameters`; the list is empty by default, and without a proxy nothing changes. The migration only adds
  two columns with a default, so going back stays possible
  ([setup, German](docs/installation/organisation.md#9-organisation-anzeigen-und-wechseln)).
- TW-830: KIKokon can sign people in through a portal that uses the PVP R-Profil. `KIKOKON_PROXY_INPUT=pvp` reads user, permanent ID, name and
  roles from the `X-PVP-…` headers. A bridge from the frontend image goes in front: it only accepts the portal, by client certificate or
  fixed addresses, discards identity headers from anyone else and does not start without such a check. Default is unchanged
  ([setup](docs/installation/organisation.md#8-portal-im-pvp-r-profil), German).
- TW-829: With sign-in through a proxy, KIKokon can read roles with a parameter in brackets, such as `ROLE(OKZ=TEST-01)`. Only what a
  person is authorised for counts, not where they come from: a role applies only if its parameter names an organisation of this
  installation. Roles without a parameter need an explicit entry `ROLE()`. Unreadable text gives no role. Off by default; switch it
  on with `KIKOKON_PROXY_GROUP_FORMAT=parameters` and `KIKOKON_PROXY_ORGANISATIONS`
  ([details, German](docs/installation/organisation.md#rollen-mit-zusatz-in-klammern)).
- TW-797: With sign-in through a proxy, the interface can show the readable name and e-mail, sign out at the proxy and assign
  accounts by an unchanging ID instead of the name. A new name keeps the account, and someone else with the same name does not get it.
  When the sign-in expires, a notice appears, unsaved input stays on the page and work continues after signing in again.
  User switching and password sign-in are hidden. Accounts can be created on the first visit; they have no password and no role of
  their own. Everything is off by default: `KIKOKON_PROXY_IDENTITY_HEADERS`, `KIKOKON_PROXY_CREATE_ACCOUNTS` and `KIKOKON_PROXY_LOGOUT_URL`.
  **Upgrade note:** Without a sign-in proxy nothing changes. With one, names and accounts work as before until you set
  `KIKOKON_PROXY_IDENTITY_HEADERS=true`; the notice about an expired sign-in works right away. User names from the proxy with more than 150
  characters are now rejected. Before switching on, the proxy must set the three new headers itself and drop them from the browser, and
  existing accounts must be linked in the account settings or with `manage.py proxy_accounts`. Unlinked accounts are then
  refused. Link all administrators first; only a proxy group with the role `ADMIN` links an administrator's account automatically. Update the frontend together with the backend, because only the new nginx
  configuration clears and forwards these headers. The migration only adds an empty column, so going back stays possible
  ([setup, German](docs/installation/organisation.md#7-name-e-mail-kennung-und-abmelden)).
- TW-769: Optional OpenShift templates let the cluster switch each worker on and off with KEDA (Custom Metrics Autoscaler): one
  `ScaledObject` per worker with 0 or 1 replicas and a separate secret for `KIKOKON_SCALING_TOKEN`. If KIKokon cannot be reached,
  nothing changes: running workers stay on. By default the cluster only starts workers and never stops one (from KEDA 2.18.0; older
  versions ignore this setting and do stop workers that KIKokon reports as not needed), because KEDA 2.20.0 to 2.21.0
  can stop a running worker during a longer outage; `PAUSE_SCALE_IN=false` turns on stopping as well. Volumes are always kept. Without these templates all workers run permanently as before.
  Not yet tested on a real cluster; Red Hat does not list the `metrics-api` trigger as supported
  ([setup, waiting times and troubleshooting](openshift/README.md#worker-automatisch-skalieren)).

- TW-768: KIKokon can calculate which workers are needed and report 0 or 1 per worker, so that a cluster can switch them on and off.
  An ADMIN turns this on in the worker settings (**Automatisches Skalieren**, default off) and sets a minimum and maximum.
  Workers that still hold work, bindings or unpublished changes always stay on, even above the maximum. Surplus workers are
  drained, checked again after at least one minute and only then reported as 0; waiting runs bring them back. States set by
  hand are never changed. `GET /api/v1/worker-scaling` needs its own read-only token (`KIKOKON_SCALING_TOKEN`) and answers any
  uncertainty with HTTP 503, never with 0. The reasons why a worker is still needed now include running APEX and container jobs.

- TW-767: A task is released from its worker once it is finished or merged and the worker has confirmed that the worktree
  is gone. KIKokon records per task whether its worktree holds unpublished changes and when that was last checked;
  an unknown or expired state counts as "yes" (new setting for its validity, default 24 hours). The worker management lists
  why a worker is still needed, and switching it off by hand shows what stays on it. After a merge, a worktree that is
  clean, published and not used by a preview is cleaned up in the background, **including files ignored by Git such as `.env`**;
  sleeping workers are never woken for this. Tasks finished without a merge keep their worktree until someone discards it
  in the task, which now asks for confirmation and names what is lost. The worktree of a deleted task stays listed as an old worktree until it is discarded; if a new task reuses
  its number, the entry is dropped without deleting anything. An ADMIN can drop such an entry without contacting the worker.

- TW-766: An ADMIN can drain a worker or switch it off on purpose in the worker settings (default: normal operation).
  A draining worker takes no new runs and finishes running and bound ones. A worker that is switched off is never woken
  and raises no outage alert. Switching off is refused while work is open, and runs without an accepting worker wait with
  a clear reason (settings page, worker management).

- TW-762: Workers can be marked as always on (**Läuft dauerhaft** in the worker settings, default off). KIKokon then polls them
  every minute even without waiting work, never sends them wake-up packets, refuses to put them to sleep, and shows
  "nicht erreichbar" instead of "S3". The header and other status displays use the result of this poll, so a frozen worker does
  not slow down the application; temperature and tool versions are not shown for these workers. The new metric `kikokon_worker_always_on` and the alert
  `KIKokonDauerhafterWorkerAusgefallen` report an outage per worker after five minutes. To receive the alert, copy the updated
  `kikokon.rules.yml` ([monitoring workers](deploy/waechter/README.md#worker-und-warteschlange-überwachen)).
  Other workers behave as before.

- TW-760: The profile `organisation` can use workers when the operator sets `ORGANISATION_WORKER_ENABLED=True`. The default stays
  off. The backend then starts only with `WORKER_TOKEN` and `WORKER_ALLOWED_URLS`, and error messages name the variable to check,
  never its value. Wake-on-LAN and automatic merge stay off, and sign-in stays mandatory
  ([workers in organisations](docs/installation/organisation.md#4-worker-bewusst-einschalten)).

- TW-761: OpenShift templates for workers. Each worker gets its own StatefulSet with one pod, volume, service, token and
  NetworkPolicy: only the backend reaches the worker, and the worker reaches only DNS, the Git server and the model gateway.
  The guide covers the first worker, its entry in KIKokon, the model profile and further workers
  ([workers on OpenShift](openshift/README.md#4-worker)). Not yet tested on a real cluster.
- TW-745: The automation overview and the worker profile selection show how much quota the AI accounts have left, with reset
  time and age of the report. Codex reports percentages for its 5-hour and weekly windows, Claude Code reports its state
  during runs, and Google Antigravity only appears after a recognised quota pause. The worker settings define how often a worker asks
  Codex (default 10 minutes, 0 = off). The worker agent must be updated for this; older workers keep working.
- TW-759: The worker image is built for amd64 and arm64, by CI on `main` and with each release as
  `ghcr.io/kikokon/kikokon-worker`. A failure does not stop the other images. The worker runs with any user ID in group 0, a
  read-only root file system and an empty volume under `/work`: it creates missing folders at startup and exits with a clear
  message if it cannot write to them. SSH works without an entry in `/etc/passwd`. Before each push, CI checks the image for
  credentials and private references. The variant with Claude Code is never published
  ([build it yourself](worker/README.md#claude-code-mit-eigenem-abo)).
  **When upgrading:** every folder in `KIKOKON_WORKER_REPO_ROOTS` must be writable for the worker. It checks this at startup
  with a short-lived test file and now exits with code 2 where it used to start, for example with a read-only mounted folder.

- TW-765: The Rust worker shuts down cleanly. On SIGTERM or SIGINT it refuses new jobs and lets running ones finish until a
  deadline (`KIKOKON_WORKER_SHUTDOWN_GRACE_SEC`, 20 seconds by default, `0` aborts them at once). Jobs that are still running
  then end as `INTERRUPTED`. This changes how a worker outside a container behaves: jobs used to survive SIGTERM and were
  picked up after the restart; now they end after the deadline and only survive a crash or SIGKILL.
  `/status` reports `shutting_down`. The container must be allowed to stop for longer than the deadline
  ([shutting down](worker/README.md#beenden)).

- TW-628: Administrators manage workers in the settings (**Worker-Verwaltung**): add and edit them, change their order and set
  token, number of parallel runs, repository root, Wake-on-LAN and projects. Each worker shows its capabilities and models.
  After a change of address the token has to be entered again.

- TW-616: Each worker has its own token. It is stored encrypted, sent only to that worker's address and only if this address
  is approved. A new address removes the stored token. `rotate_secrets_key` also re-encrypts worker tokens.
  The first worker keeps using `WORKER_TOKEN` as long as it has no token of its own and its address matches `WORKER_HOST`.

- TW-615: When upgrading, the worker configured so far becomes the first entry in the list of workers, with its address, token
  and Wake-on-LAN data. Invalid values are skipped with a note in the log, and a list that already has entries stays as it is.
  Without a suitable `KIKOKON_SECRETS_KEY` the token is not copied.

- TW-629: The automation overview shows each worker's availability, occupied slots, active runs
  and queued jobs. The shared queue explains why each job is waiting. Users can filter by project,
  application and release while keeping the original queue positions and slot counts. The overview
  and dashboard show why runs halted, and the queue shows waiting messages. Credentials, web
  addresses and absolute paths are masked in these messages.

- TW-730: Administrators can enable automatic cloning of missing Forgejo repositories per worker
  and start a clone manually for each eligible project. Existing workers start with the setting
  enabled and new workers start with it disabled. Only the selected worker clones the repository
  using its own Git credentials. Saving projects or applications does not start a clone.

- TW-734: The public documentation now has a [start page](docs/README.md) and is sorted by what you want to do: get started,
  install, use, operate, develop. New pages cover the first steps, the container worker, notifications, ticket systems and the
  roadmap, and there is an English [installation guide](docs/installation.en.md). The READMEs are shorter. Internal task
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
  screenshots are no longer exported. New: an [architecture overview](docs/mitentwickeln/architektur.md).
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
  and stack traces. [Setup guide in German](docs/betrieb/log-weiterleitung.md)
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

- TW-737: The message after "Merge freigeben" now starts with what was merged and names the tasks. Tasks without a pull request are only
  counted, and real obstacles are listed with task key and reason.
- TW-851: The release history shows the most recently deployed release first, with date and time of the promote instead of the target date.
  Texts and tasks are collapsed, texts are shown as Markdown, and the copied changelog uses the same order and dates.
- TW-820: In the `organisation` profile no AI run starts on a worker that is signed in with a subscription or account, or whose
  kind of access cannot be read from its status. The worker management shows the reason. After changing the access, save the
  worker to have it checked again; this is required for a sleeping or scaled-down worker. Test
  runs without a model are not affected, and other profiles are unchanged. The migration only adds a column with a default.
  **Upgrade note:** In this profile, workers with `KIKOKON_WORKER_CLAUDE_TOKEN` stop taking AI runs. The Python agent is refused
  when Claude or Gemini is signed in, when Codex, Gemini CLI or `agy` is installed, or when Claude Code is installed and
  `claude_auth_info` is not empty (any text counts, including "not signed in" or a check in progress). Use the Rust worker with an
  API key or gateway
  ([organisation profile, German](docs/installation/organisation.md#4-worker-bewusst-einschalten)).
- TW-763: `DATABASE_URL` accepts `sslmode`, `sslrootcert` and `connect_timeout`, and user and password may be URL-encoded
  (`%40` for `@`). **Check before updating:** a password that contains `%` followed by two hex digits as plain text must now be
  written with `%25` instead of `%`. If any `%` in the value is not a valid code, the value stays unchanged as before.
  `sslmode`, `sslrootcert` and `connect_timeout` used to be ignored and now take effect: a strict `sslmode` prevents the start
  if the server does not offer matching TLS.
  Unknown options, a `#` part and addresses that are neither PostgreSQL nor `sqlite:` now stop the start with a message
  without credentials; previously they were ignored or KIKokon silently used SQLite. If the settings cannot be read, the
  container stops before the SQLite backup, so restarts no longer push out older backups.
- The upgrade notes for early versions are gone from the documentation. The installation guide now covers your own HTTPS proxy,
  scripts with an API token and lost access. Markdown files under `docs/` now have lowercase names with hyphens, checked by a test.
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

- TW-778: In the table of automation runs, column titles, buttons and other words are no longer split in the middle on wide screens.
  Only names too long for their column still break; if needed, the table scrolls sideways on wider screens.
- TW-821: Approving the architecture of a thread again, for example after its phase was reset, now voids an existing code approval.
  The history names who had approved the code and when, and the code has to be approved again, so one person can no longer
  hold both approvals that way. A documentation run that was still in progress no longer completes such a thread.
- TW-795: A Django admin session takes its role only from its own account, no longer from an older account whose name differs just in
  upper and lower case. With a sign-in proxy, an unknown value in `KIKOKON_PROXY_IDENTITY_HEADERS` stops the start instead of silently switching the check of the ID off.
  A webhook secret with special characters in the request is refused with 401 instead of an error 500.
- TW-857: A worker that answers but rejects KIKokon's token no longer counts as reachable. The overview, worker management, health values and
  `kikokon doctor check` say that the token does not match, and runs wait or go to another worker. The Python agent reports a wrong token only
  after its next update, and `kikokon doctor` needs its new version to show the message; an older one reports that the worker agent does not answer. With
  automatic scaling, a replacement now starts only after the previous worker has gone to 0, so switching no longer exceeds the maximum.
  If a worker that is unreachable or was switched off by hand still holds work and thereby keeps a replacement from starting, the scaling
  settings name it and what to do. An encoded space at either end of `sslrootcert` in `DATABASE_URL` is now kept.
- TW-779: When a job is cancelled, the Rust worker first signals the job's whole process group at once and then the remaining
  processes, parents before children, also when it has to kill them after the grace period. Previously a shell could still
  start its next command if its child ended first. After a restart, the worker no longer signals processes that have since
  been given the process number of an old job.
- TW-772: If you start an AI rework by hand while an automation run is halted, continuing now evaluates that rework first, whatever step
  the run was halted in, including publishing, CI and merging. A failed or cancelled rework or a new incident halts the automation run again,
  and it waits for a rework that is still running. The same applies when it resumes on its own after a quota reset. Consents only cover the
  run they were given for. If several runs or a run started outside the halt could be meant, the automation run halts, lists them and asks
  before it evaluates the newest one. "Continue" on a release run follows the same rules instead of replacing the rework with a new attempt.
  Only "Start implementation again", chosen by hand, replaces a finished rework. A rework only counts while the task may be implemented:
  without an open release or repository path, or reserved for developers, the automation run stays halted. AI runs that never opened the
  repository of the task do not count as a rework. If the halt has changed since you opened the page, actions on the task or release run
  are rejected and the page shows the current halt. API callers can send the new optional field `halt_ref`; without it, "Continue" never
  confirms a list of reworks.
- TW-794: Follow-up to sign-in through a proxy. `docker/docker-compose.login-proxy.yml` now passes `KIKOKON_PROXY_ROLE_SOURCE` to the
  backend; empty still means the default of the profile. Rejected sign-ins are logged with name and reason, at most once per minute and
  case, without groups, secret or tokens. User names that look like the label of an API token are rejected.
  **Upgrade note, only with a sign-in proxy:** Only a comma separates groups in `X-Forwarded-Groups`. A proxy that sends `;` must
  switch to commas, otherwise the groups no longer match. The guide now explains which group names to map, and that locking an account does
  not end its API tokens: revoke them as well
  ([details, German](docs/installation/organisation.md#5-zugang-und-rolle-bei-der-anmeldung-über-den-proxy)).

- TW-758: The OpenShift templates now start. The health probes send a host that `DJANGO_ALLOWED_HOSTS` permits, the first
  start may take up to ten minutes, and nginx uses only port 8080 where port 80 is forbidden. Compose and Portainer keep
  port 80. The example configuration sets `CSRF_TRUSTED_ORIGINS`, and `openshift/container-probe.sh` checks both images
  under the same restrictions. Not yet tested on a real cluster.

- TW-740: Automation no longer stops when tests only skipped themselves because the sandbox blocks sockets. It continues if
  the run reports no failures and the worker confirms exactly this number of skipped tests. The run shows the number; CI or
  the verification run still has to execute these tests before a merge.

- TW-858: Forms in the settings always fit into their card, also in a narrow window. Selected projects wrap into the next line instead of
  being cut off on the right; this applies to all multiple selections with chips.
- TW-739: CI restarts BuildKit before retrying after a registry timeout, exports the build cache only after the image push,
  and no longer fails when the cache export fails. Each image imports one cache source instead of two.

- TW-780: After a merge, an automation run for a release starts the next task only when the image is built and no other check of that commit
  is red or still running. Before, a finished image build could override a red check from another workflow. A later green commit
  containing the merge still ends the halt, and apps that only send build reports are unchanged.
  If Forgejo refuses the CI status and it is unclear whether the app has a CI, the run stops and you confirm once per run.
- TW-729: When a build notification is missing, KIKokon checks the latest matching Forgejo
  push for a successful image job and reports whether the job is running or waiting for a runner.
  CI retries transient image push failures once, even when BuildKit ends with a generic error.

- TW-810: If the worker list cannot be loaded, the settings offer "Erneut laden". Unsaved entries for a worker are no longer lost without a
  question when you switch to another settings area or leave the page. An entered token is not stored anywhere before saving.
- TW-855: If the backend stops exactly while it starts an AI run, the run is no longer lost. KIKokon saves the job before sending it and asks the
  same worker after the restart: a running job is followed as usual, an unknown one ends as "not started". If the worker never answers,
  the slot becomes free after the run's time limit plus five minutes. Runs that the previous version was starting during the update are
  checked with the worker in the same way, including the steps that follow a run, such as the overlap analysis. If the start data of such
  a run cannot be read, the run ends with a warning instead of a success. Until the worker has confirmed a start, no other run or
  verification of the same task starts, even on a worker with several slots.
- TW-747: When a worker does not confirm the start of an AI run, its slot stays occupied even if the database is locked at that moment. If
  the worker does not know the job, KIKokon waits three minutes for a delayed start request before it gives the slot to the next run.
  KIKokon now saves the job before it sends it, also for verification runs, so a cleanup during a database lock cannot free the slot.
  Only one thread finishes a run, and the two records of a verification run end together, so a database error cannot block a slot.
  A thread that lost its run to another one no longer saves or processes anything. A locked database no longer turns a successful
  result into a failure: the run stays open and KIKokon fetches the result again. Reports, comments, attachments and follow-up tasks are
  saved together with the result, so they do not appear twice.
- TW-822: Merging is no longer blocked by "überlappende Tasks" whose merge commit is already part of the pull request, for example after a
  promotion set a new completion date on old tasks. KIKokon asks the Git server whether that commit is an ancestor of the current pull request head and
  keeps the answer for this head. If this cannot be proven, the block stays, and the message gives the reason.
- TW-618: KIKokon confirms the Git address of an existing clone once when the Rust worker
  reports `ORIGIN_UNCONFIRMED`, then retries worktree preparation. Each worker needs its
  own clone. Python agent checks now distinguish a missing repository from a missing worktree,
  including after a restart.

- TW-814: The task list shows the newest tasks first again, also with `limit`, `offset` and page by page. Without a release it
  was sorted by the random internal ID, so lists that show only the first entries, such as "Aktuelle Tasks", showed arbitrary ones.
  The plan order within a release is unchanged, and the workers in `/api/v1/metrics` follow their configured order.
- TW-856: When a worker reports a job as finished, nothing of it is still running. Both workers now also end processes that a job
  detached into their own session with an empty environment, even while other jobs run. A job's program only starts
  once its process is noted on disk, so a crash or a full disk at that moment leaves nothing behind. A result that cannot be
  saved is retried, after which the next job can start. Named pipes in a job's folder no longer hold up either worker,
  and links there no longer make a worker show its own environment as the output of the job. A job that deletes or damages its stored
  state is still ended completely and never started twice. The Python agent now ends background processes after successful jobs too.
  If a process cannot be ended, the job stays running, a cancel request is answered with 503 and the worker keeps trying.
  KIKokon then keeps the run open and names the way out, a restart of the worker machine.
  Both workers now need Linux 5.3 or later and refuse to start if a container profile blocks `pidfd_open` or `pidfd_send_signal`.
  A job that was already being cancelled or stopped no longer continues after a restart of the worker.
  In the Rust worker, jobs start with an empty environment and only see a fixed list of variables, and signals never
  reach another process that was given a reused number. **Upgrade note:** If a check command needs another variable from
  the environment of the worker container, set it in the command. The list is in `worker/README.md`. Update the worker to get this.
- TW-738: The inventory sync only uses the inventory repository from the settings and no longer looks for an application with
  a fixed name. If the setting is empty, the sync says so.
- TW-812: With PostgreSQL, answers from `@bedrock` and `@azure` in the team stream are no longer lost because the model name is too long
  to store. Longer names from your own settings are shortened.
- TW-738: The installation guide now says which Raspberry Pi KIKokon is tested on (Raspberry Pi 5).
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
