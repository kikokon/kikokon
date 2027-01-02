# Installing KIKokon

[Deutsch](installation.md) · **English**

This guide takes you from a clean machine to a running KIKokon instance. It fully covers the profiles **`entwicklung`**
(development on your own PC) and **`heimserver`** (a Docker host in your own network, such as a Raspberry Pi 5 or any Linux
server) and gives an overview of the profile **`organisation`**. You can choose between **SQLite** (default) and
**PostgreSQL** (section 3.3); every backend image contains both drivers.

All addresses in this guide are placeholders (`example.org`). Your own values belong in private files **outside** the
repository, never in a commit. Profile names, stage names and log messages are German because the software uses them that way.

| Profile | Use | Sign-in | Default stage |
| :--- | :--- | :--- | :--- |
| `entwicklung` | Local development, backend and frontend straight from the source code | Sign-in or API token for reading | `test` |
| `heimserver` | Permanent operation in your own network as a container stack | First-time setup creates an admin account, write protection is on afterwards (default) | `produktion` |
| `organisation` | Public bodies and companies behind an OAuth proxy with TLS | Mandatory sign-in (proxy or API token) | `produktion` |

Configuration always follows the same order of precedence:
**environment variable > private YAML file (`KIKOKON_CONFIG_FILE`) > profile > neutral default.**
Empty environment variables count as not set. The profile values are in
[`backend/config/profiles.py`](../backend/config/profiles.py), the template for the private file is
[`deploy/config.example.yaml`](../deploy/config.example.yaml).

---

## 1. Get the source code

```bash
git clone https://git.example.org/example-org/kikokon.git
cd kikokon
```

Replace the address with the repository you get KIKokon from. All further commands start in the root directory of the clone.

---

## 2. Profile `entwicklung` (your own PC)

### 2.1 Requirements

| Tool | Version | Note |
| :--- | :--- | :--- |
| Git | current | |
| Python | **3.12** | The lockfile is generated for Python 3.12; other versions are not supported. On Debian/Ubuntu also install the package `python3.12-venv`. |
| Node.js | **22** (with npm 10) | |
| Ollama | optional | Only for local AI features, default address `http://127.0.0.1:11434` |

Linux, macOS and Windows are supported. In Windows PowerShell use `npm.cmd` instead of `npm` if the execution policy blocks
`.ps1` scripts.

### 2.2 Set up and start the backend

```bash
cd backend
python3.12 -m venv venv
# Linux/macOS:
source venv/bin/activate
# Windows (PowerShell):
#   py -3.12 -m venv venv
#   .\venv\Scripts\Activate.ps1

python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Without further settings the profile `entwicklung` applies. The SQLite database is created at `backend/data/db.sqlite3`, and a
random Django key is stored in `backend/data/.django_secret_key` on the first start (both paths are ignored by Git).

Check it in a second terminal:

```bash
curl http://127.0.0.1:8000/api/v1/health
# {"status": "ok", ..., "profile": "entwicklung", "stage": "test", ...}
```

The notice `WEBHOOK_SECRET ist nicht gesetzt …` at startup is expected in this profile. To test incoming webhooks locally, set
`WEBHOOK_SECRET` or `WEBHOOK_SECRET_OPTIONAL=true`.

### 2.3 Set up and start the frontend

```bash
cd frontend
npm ci --legacy-peer-deps
npm run dev
```

The frontend runs at <http://localhost:3000> and forwards `/api` to `127.0.0.1:8000`. The API documentation is at
<http://localhost:8000/api/v1/docs>.

On Windows, `start-pc-dev.bat` (or `start-pc-dev.ps1`) starts both services in their own windows once `backend/venv` with its
dependencies and `frontend/node_modules` exist.

### 2.4 Demo data (optional)

```bash
cd backend
python manage.py seed_demo
```

Creates a neutral demo project with an application, stages, feature threads, tasks and users. Running it again creates no
duplicates. Without this command KIKokon starts empty.

### 2.5 Your own values (optional)

For Forgejo, Ollama on another machine or a worker:

```bash
mkdir -p ~/.config/kikokon
cp deploy/config.example.yaml ~/.config/kikokon/config.yaml
# Edit the file: KIKOKON_PROFILE: entwicklung, KIKOKON_STAGE: test, and your own addresses
export KIKOKON_CONFIG_FILE=~/.config/kikokon/config.yaml
```

Restart the backend afterwards. Set tokens (`FORGEJO_API_TOKEN` etc.) only as environment variables.

### 2.6 Checks

```bash
(cd backend && python manage.py check && python manage.py test)
(cd frontend && npm run verify)
```

---

## 3. Profile `heimserver` (Docker host in your own network)

The stack consists of the backend (Django/Gunicorn), the frontend (nginx) and optionally Watchtower. The images run on `linux/arm64`
(with a 64-bit operating system) and `linux/amd64`. KIKokon is tested on a Raspberry Pi 5. A Raspberry Pi 4 with a
64-bit system should work but has not been tested.

**Option A is currently recommended:** build the images from source yourself. This works on `linux/amd64` and `linux/arm64`.

- **Option A – Build the images on the server** (recommended, no registry needed).
- **Option B – Portainer with your own container registry** (images come from your own CI, updates via Watchtower).
- **Option 0 – Ready-made images** (no build, updates via Watchtower). Only possible if they exist
  in the version from `backend/VERSION`. For the image check and installer, go straight to
  [section 3.4](#34-option-0-ready-made-images-from-ghcrio).

`KIKOKON_IMAGE_REGISTRY` sets where the images come from, `KIKOKON_IMAGE_TAG` sets the version. **If `KIKOKON_IMAGE_REGISTRY` is empty,
`ghcr.io/kikokon` applies, which is option 0.** For option A always enter a name of your own, otherwise Watchtower may replace your
images with older ones.

**Git server:** Use your own Forgejo, the bundled Forgejo or GitHub. Section 3.4 describes the installer and the limits of each option. Planning, boards and releases also work without a Git server.

**Podman instead of Docker:** there is a [separate guide](installation/podman.en.md), without root and without Compose.

**Portainer without a registry, for example on the Raspberry Pi:** see [Raspberry Pi with Portainer](installation/raspberry-pi-portainer.en.md).

### 3.1 Requirements

- 64-bit Linux with Docker Engine and the Compose plugin (`docker compose version` reports v2.20 or newer; older versions do
  not support the optional PostgreSQL service).
- At least 4 GB of RAM for building on the device (Raspberry Pi with 2 GB: create a swap file).
- Free port `80` for options 0 and A (frontend, bound to `127.0.0.1` by default; the backend is only reachable through the
  frontend proxy), or `3080` and `8008` for option B.
- Git.

### 3.2 Create private files

All your own values live outside the clone, for example in `/opt/kikokon-config`:

```bash
sudo mkdir -p /opt/kikokon-config
sudo chown "$USER" /opt/kikokon-config
chmod 700 /opt/kikokon-config
cp deploy/compose.env.example  /opt/kikokon-config/kikokon.env
cp deploy/config.example.yaml  /opt/kikokon-config/config.yaml
chmod 600 /opt/kikokon-config/kikokon.env
```

**Generate secrets** and enter them in `kikokon.env` (a separate value for each):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # WEBHOOK_SECRET, KIKOKON_SECRETS_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
```

**Example `kikokon.env`:**

```dotenv
# Option A: any name of your own without a trailing slash. The template says ghcr.io/kikokon, which is only for option 0.
KIKOKON_IMAGE_REGISTRY=local/kikokon
KIKOKON_IMAGE_TAG=latest

KIKOKON_PROFILE=heimserver
KIKOKON_CONFIG_FILE=/app/data/config.yaml

# Default: local only (127.0.0.1:80). Change it to 0.0.0.0 only after the first-time setup,
# so that other devices in the network can reach the web UI.
KIKOKON_BIND_HOST=127.0.0.1

FORGEJO_BASE_URL=https://git.example.org
FORGEJO_API_TOKEN=

WEBHOOK_SECRET=<random-value>
KIKOKON_SECRETS_KEY=<random-value-at-least-32-characters>
DJANGO_SECRET_KEY=<random-value-at-least-50-characters>
```

Empty values (such as `FORGEJO_API_TOKEN=`) are allowed; the feature then stays off.

**Example `config.yaml` (shortened, full template: `deploy/config.example.yaml`):**

```yaml
KIKOKON_PROFILE: heimserver
KIKOKON_STAGE: produktion

DJANGO_ALLOWED_HOSTS:
  - localhost
  - 127.0.0.1
  - kikokon.example.org          # name or address of the server in your network

CORS_ALLOWED_ORIGINS:
  - https://kikokon.example.org

FORGEJO_BASE_URL: https://git.example.org
REGISTRY_BASE_URL: ""          # only for option B or container stages
REGISTRY_NAMESPACE: ""

DEPLOY_ALLOWED_HOSTS:
  - watchtower

# Optional worker (see docs/installation/worker.md); otherwise leave empty
WORKER_HOST: ""
WORKER_MAC: ""
WORKER_BROADCAST: ""
```

Leave placeholders you do not need empty, or remove them. Credentials do **not** belong in `config.yaml` but in `kikokon.env`
or the Portainer environment variables.

### 3.3 Choose a database

You choose once during installation; moving from SQLite to PostgreSQL later is possible (section 3.8). If in doubt, start with
SQLite.

| | **SQLite** (default) | **PostgreSQL** |
| :--- | :--- | :--- |
| Suited for | Home server, one person or a small team, Raspberry Pi | Several people working at the same time, organisations, large amounts of data |
| Setup | nothing to do | three values in `kikokon.env` |
| Additional service | none | container `kikokon-postgres` (`postgres:16`, pinned by digest, no published port) |
| Data location | `db.sqlite3` in the volume `kikokon_data` | volume `kikokon_pgdata` (name can be changed with `KIKOKON_PGDATA_VOLUME`) |
| Backup before migrations at startup | automatic: copy of the file to `/app/data/backups/`, restored if a migration fails | no copy; every migration runs in a transaction, run `pg_dump` yourself before updates (section 3.7) |
| Additional memory | – | one container, about 20–30 MB of RAM when idle, more under load |

The profile `heimserver` works with both databases; PostgreSQL is intended for the profile `organisation`. This guide describes
PostgreSQL for `docker/docker-compose.yml`; the Portainer template of option B (`docker-compose.portainer.yml`) uses SQLite.

**SQLite:** Leave `COMPOSE_PROFILES`, `POSTGRES_PASSWORD` and `DATABASE_URL` empty in `kikokon.env`. Continue with section 3.4.

**PostgreSQL:** Generate a separate password (URL-safe characters only, hence `token_urlsafe`):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # POSTGRES_PASSWORD
```

and add it to `kikokon.env`, using the same password in both places:

```dotenv
COMPOSE_PROFILES=postgres
POSTGRES_PASSWORD=<postgres-password>
DATABASE_URL=postgresql://kikokon:<postgres-password>@postgres:5432/kikokon
```

`COMPOSE_PROFILES=postgres` enables the service `kikokon-postgres` for all `docker compose` commands that use this env file
(same as `docker compose --profile postgres …`). With automatic updates (section 3.13) write
`COMPOSE_PROFILES=postgres,updates`. At startup the backend waits until the database is ready and creates all
tables on the first start. The password is written to the empty volume on the first start; changing it in `kikokon.env` later
does not change it in the database. Then continue with section 3.4; the commands are the same for both databases.

**Your own PostgreSQL server:** Add options after the database name, for example
`?sslmode=verify-full&sslrootcert=/app/data/db-ca.pem&connect_timeout=10`. Any other option stops the start with a message.
`sslmode` accepts `disable`, `allow`, `prefer`, `require`, `verify-ca` and `verify-full`; only `verify-full` checks both the
certificate and the host name. `connect_timeout` is a whole number of seconds. Write special characters in user and password
URL-encoded, for example `%40` for `@`, `%23` for `#` and `%25` for `%`. A value is only decoded if all of it is validly encoded;
a password such as `50%word` stays as it is.

### 3.4 Option 0: Ready-made images from ghcr.io

**Check first** that both images exist for your version. If one of the commands fails, continue with option A. Older images do not match
this guide.

```bash
docker manifest inspect "ghcr.io/kikokon/kikokon-backend:$(cat backend/VERSION)" > /dev/null && echo Backend: ok
docker manifest inspect "ghcr.io/kikokon/kikokon-frontend:$(cat backend/VERSION)" > /dev/null && echo Frontend: ok
```

The images are built by `.github/workflows/release-images.yml` for a version tag in the public repository and scanned with Trivy.

#### Installer for a new installation

The installer uses the version in `backend/VERSION`. Skip the manual setup in sections 3.2 and 3.3.

For a new installation with ready-made images, one script is enough. It only needs Docker with Compose (v2.20 or newer)
and `openssl`:

```bash
deploy/install.sh
```

The script (its messages are in German)

1. checks the requirements and stops before changing anything if something is missing,
2. asks whether it should also install its own Forgejo. Without an answer it uses your existing server and asks for its address
   and token (both may stay empty and can be added later). Then you choose the database, SQLite without an answer,
3. generates all secrets and writes them to `kikokon.env` next to the clone, readable only by you,
4. pulls the images, starts KIKokon, waits for its first answer and tells you the next step.

The script does not turn on automatic updates; section 3.13 explains how to do that afterwards.

If it finds an existing installation (env file, data volume or container), it changes nothing. If the start fails, for example
because port `80` is in use, fix the cause and run the script again: it continues with the same secrets.

For the bundled Forgejo (Compose v2.29 or newer) the script asks for the name or address of this computer, a port, an admin account and an organization.
It creates both together with an access token and connects KIKokon. The initial password is shown once on the screen. Forgejo is
then reachable in your whole network over HTTP, that is without encryption; registration is off. If the setup fails, the script
removes the new Forgejo again. Webhooks and CI are up to you afterwards; in the webhook, the address of KIKokon is
`http://backend:8000/api/v1/cicd/forgejo-webhook`. If the password is lost, this command sets a new one, which the admin changes at the next login:

```bash
docker exec -it kikokon-forgejo forgejo admin user change-password --username <name> --password <new-password>
```

There are two ways to use PostgreSQL. Bundled, the script starts the service `kikokon-postgres` and generates the passwords. For an
existing server (version 14 or newer), first create an empty UTF-8 database there with its own user as the owner. Names may
contain letters, digits, `_` and `-`, the password also `. ~ ! * + =`. A server on the same machine has to accept connections from
the Docker networks. The script checks the connection before it sets anything up and changes nothing on the server itself. The bundled Forgejo uses the same kind of
database, always with its own database and user. If the setup of Forgejo on an existing server fails, empty its database before the
next attempt.

Use `--env-file FILE` for a different location, and `--registry ADDRESS` and `--tag VERSION` for different images.
For all later commands in this guide, such as opening KIKokon to your network, run this line in the clone:

```bash
export KIKOKON_COMPOSE="docker compose --env-file ../kikokon.env -f docker/docker-compose.yml"
```

##### Choose the Git server

| Option | For whom | Choice in the installer |
| :--- | :--- | :--- |
| Existing Forgejo | You already run Forgejo | no answer, then address and token |
| Bundled Forgejo | You have no Git server yet | install Forgejo as well |
| GitHub | connect repositories, sync issues and milestones, AI runs disabled | configure manually with `GIT_SERVER=github` |

- **One address for everyone:** Browser, KIKokon and worker reach the bundled Forgejo at the same address (`FORGEJO_BASE_URL`), so
  do not use `localhost`. It is meant for your own network only. If you want to reach it from outside, you set up router, proxy
  and HTTPS yourself.
- **CI is optional:** A runner for Forgejo is not included. Without CI, the worker runs the check commands of the project before
  each merge. You need a [worker](installation/worker.md) (German) for this, the installer does not set one up. Enter the check
  commands when you create the project: [check run without CI](betrieb/prueflauf-ohne-ci.md) (German).
- **Webhooks:** `WEBHOOK_SECRET` is in `kikokon.env`; section 3.6 explains how to add it to Forgejo. With the profile
  `organisation`, KIKokon does not start without `WEBHOOK_SECRET`: [requirements](installation/organisation.md) (German).
- **New version:** Forgejo is never updated automatically. The [runbook](betrieb/runbook-kikokon-reagiert-nicht.md#forgejo-version)
  (German) describes the change.

##### Prepare an existing PostgreSQL

As an administrator on the database server, with your own passwords:

```sql
CREATE ROLE kikokon LOGIN PASSWORD '<password>';
CREATE DATABASE kikokon OWNER kikokon ENCODING 'UTF8' TEMPLATE template0;
REVOKE ALL ON DATABASE kikokon FROM PUBLIC;
```

With the bundled Forgejo, run the same three commands again with the name `forgejo` and a different password.

Continue with section 3.6.

#### Manual setup

Set `KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon` in `kikokon.env` (this is the template's default) and run from the root directory
of the clone:

```bash
export KIKOKON_COMPOSE="docker compose --env-file /opt/kikokon-config/kikokon.env -f docker/docker-compose.yml"

# 1. Pull the images instead of building them
$KIKOKON_COMPOSE pull backend frontend

# 2.–4. As in option A: create the containers, copy config.yaml, start
$KIKOKON_COMPOSE up --no-start
docker cp /opt/kikokon-config/config.yaml kikokon-backend:/app/data/config.yaml
$KIKOKON_COMPOSE up -d
```

For Portainer follow section 3.5 without the build step and set `KIKOKON_IMAGE_REGISTRY=ghcr.io/kikokon`. Get new
versions with `$KIKOKON_COMPOSE pull` and `$KIKOKON_COMPOSE up -d`, or automatically as described in section 3.13. Checks and notes are the same as in option A.

### 3.4a Option A: Build and start with Docker Compose

`kikokon.env` must contain `KIKOKON_IMAGE_REGISTRY=local/kikokon`. Then, from the root directory of the clone:

```bash
export KIKOKON_COMPOSE="docker compose --env-file /opt/kikokon-config/kikokon.env -f docker/docker-compose.yml"

# 1. Build the images (10–20 minutes on a Raspberry Pi)
$KIKOKON_COMPOSE build

# 2. Create the containers and the data volume without starting them
$KIKOKON_COMPOSE up --no-start

# 3. Copy the private configuration into the data volume
docker cp /opt/kikokon-config/config.yaml kikokon-backend:/app/data/config.yaml

# 4. Start
$KIKOKON_COMPOSE up -d
```

Step 3 is needed because with `KIKOKON_CONFIG_FILE` set the backend does not start while the file is missing (error message
`Konfigurationsdatei KIKOKON_CONFIG_FILE nicht gefunden`). To start without a file, leave `KIKOKON_CONFIG_FILE` empty in
`kikokon.env`.

The backend runs the migrations at startup. With SQLite it first copies the database file to `/app/data/backups/` (the seven
most recent copies are kept). With PostgreSQL the log says `PostgreSQL aktiv: kein Datei-Backup`; see section 3.7 for backups.

**Check:**

```bash
curl http://localhost/api/v1/health
# {"status": "ok", ..., "profile": "heimserver", "stage": "produktion", ...}
curl -I http://localhost/
docker logs kikokon-backend   # one-time setup code ("Einrichtungscode") for the first start
```

Then open `http://localhost/` in a browser and create the admin account with a password, using the one-time setup code from the
backend log. Only after that, if you want to open the web UI to your network, set `KIKOKON_BIND_HOST=0.0.0.0` in `kikokon.env`
and run `$KIKOKON_COMPOSE up -d` again. Demo data is optional:

```bash
docker exec kikokon-backend python manage.py seed_demo
```

**Notes on option A:**

- `docker/docker-compose.yml` sets `OLLAMA_BASE_URL=http://host.docker.internal:11434` (Ollama on the same host). If Ollama
  runs elsewhere, change the value in an override file of your own; environment values take precedence over `config.yaml`.
- Watchtower cannot pull locally built images from a registry. To update in option A:

  ```bash
  git pull --ff-only
  $KIKOKON_COMPOSE up -d --build
  ```

  With PostgreSQL, create a backup with `pg_dump` before every update (section 3.7).

- To change the configuration, copy `config.yaml` again with `docker cp` and run `docker restart kikokon-backend`.

### 3.5 Option B: Portainer with your own registry

Without a registry, follow [Raspberry Pi with Portainer](installation/raspberry-pi-portainer.en.md).

You need a container registry (for example the package registry of your own Forgejo instance) to which your CI pushes the images
`kikokon-backend` and `kikokon-frontend` for `linux/arm64` and `linux/amd64`. Or build and push them once yourself:

```bash
docker buildx build --platform linux/amd64,linux/arm64 --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile \
  -t registry.example.org/example-org/kikokon-backend:latest --push backend
docker buildx build --platform linux/amd64,linux/arm64 -f docker/frontend.Dockerfile \
  -t registry.example.org/example-org/kikokon-frontend:latest --push .
```

Then:

1. Put `config.yaml` (section 3.2) into the data volume or on the host as a read-only bind mount. Do this **before the first start
   and before an update**: if `KIKOKON_CONFIG_FILE` is set and the file is missing, the backend does not start.
   Create the two volumes yourself first, as in [Raspberry Pi with Portainer, section 3](installation/raspberry-pi-portainer.en.md#3-prepare-volumes-and-values).
2. In Portainer, create a stack under **Stacks › Add stack** with the content of `docker-compose.portainer.yml`.
3. Under **Environment variables** enter the values from `kikokon.env` (or upload the file with “Load variables from .env
   file”). Option B also needs:
   - `KIKOKON_IMAGE_REGISTRY=registry.example.org/example-org`
   - `KIKOKON_DATA_VOLUME` and `KIKOKON_DOCS_VOLUME` with exactly the names you created in step 1. Existing stacks enter their
     [current names](installation/raspberry-pi-portainer.en.md#6-update) here and keep their data
   - `BACKEND_UPSTREAM=http://kikokon.example.org:8008` (address of the backend as seen from the frontend container; the
     backend runs in the host network on port `8008` so that Wake-on-LAN packets reach the LAN).
4. **Deploy the stack**. Check with `curl http://kikokon.example.org:8008/api/v1/health`; the web UI is on port `3080`.

With `COMPOSE_PROFILES=updates` and `WATCHTOWER_API_TOKEN` (section 3.13) Watchtower checks for new images every 5 minutes and installs them. KIKokon
restarts and is briefly unavailable. Only containers with the label `com.centurylinklabs.watchtower.enable=true` are updated.

**The most important backend variables:**

| Variable | Meaning |
| :--- | :--- |
| `KIKOKON_PROFILE` | Profile: `entwicklung`, `heimserver` or `organisation` |
| `KIKOKON_STAGE` | Stage: `test`, `staging` or `produktion` |
| `KIKOKON_CONFIG_FILE` | Path to the private YAML file |
| `GIT_SERVER` | `forgejo` (default). With a wrong value KIKokon still starts, only the Git functions refuse and name the reason. With `github` you can only connect repositories and sync issues and milestones so far. The settings page "Verbindungen" shows the server, the reason and which values are set |
| `GITHUB_API_BASE_URL`, `GITHUB_API_TOKEN` | Only with `GIT_SERVER=github`: https address of the GitHub API (with GitHub Enterprise ending in `/api/v3`) and a fine-grained token with access to the repositories. Permissions: read Metadata, write Contents, Pull requests and Issues, read Actions and Commit statuses |
| `FORGEJO_BASE_URL` | Address of your Forgejo instance |
| `REGISTRY_BASE_URL`, `REGISTRY_NAMESPACE` | Address and namespace of the container registry |
| `REGISTRY_USERNAME`, `REGISTRY_TOKEN` | Login for this registry. Empty: the namespace and, for the registry of Forgejo, `FORGEJO_API_TOKEN`. Any other registry needs its own token |
| `REGISTRY_ALLOWED_HOSTS` | Additional hosts images may come from |
| `WORKER_HOST`, `WORKER_TOKEN` | Address and token of the AI worker |
| `WORKER_ALLOWED_URLS` | Addresses of further workers KIKokon may contact, separated by commas, for example `http://worker-1.example.org:8100`. Empty: the list from the YAML file (`KIKOKON_CONFIG_FILE`), without one only the worker from `WORKER_HOST` ([details](installation/worker.md#5-kikokon-den-worker-nennen), German) |
| `WORKER_MAC`, `WORKER_BROADCAST` | only for a worker that is woken via Wake-on-LAN |
| `WATCHTOWER_API_URL`, `WATCHTOWER_API_TOKEN` | Address and token of Watchtower |
| `WATCHTOWER_IMAGES` | Only for test stages with their own Watchtower: images KIKokon has updated there, separated by commas. It does not affect the automatic updates of KIKokon |
| `DEPLOY_ALLOWED_HOSTS` | Additional hosts that may deploy a stage |
| `CORS_ALLOWED_ORIGINS` | Other web addresses that may call the API in the browser. Usually empty |
| `KIKOKON_METRICS_TOKEN` | Read-only token for a monitoring system that queries `/api/v1/health/operations` |
| `PI_DIAGNOSE_URL`, `PI_DIAGNOSE_TOKEN` | Address and token of the read-only host diagnosis (`deploy/pi-diagnose/README.md`) |
| `WEBHOOK_SECRET` | Shared secret for all incoming webhooks |
| `WEBHOOK_SECRET_OPTIONAL` | `true` allows webhooks without a secret, for local development only. Has no effect through the Compose templates |

`deploy/compose.env.example` lists every variable of the Compose templates with an explanation (German). Empty values count as not set: the
YAML file, the profile and the defaults then apply.

### 3.6 After the installation (all options)

1. **First-time setup and write protection (on by default):** When you first open the web UI, a dialog guides you through
   creating the admin account (username, password and, when accessing it through a proxy or the network, the one-time setup code
   from `docker logs kikokon-backend` or
   `docker exec kikokon-backend python manage.py write_protection --setup-code`). Write protection is switched on automatically
   afterwards. Reading and changing data requires signing in or an API token. Reading requires it even when write protection is
   switched off.
   With options 0 and A, port `80` is opened to your network only by `KIKOKON_BIND_HOST=0.0.0.0` in `kikokon.env` (after the
   setup); the backend (port `8000`) stays internal behind the frontend proxy.
   Lost password or locked account: section 3.12.
2. **Webhooks:** Store the same `WEBHOOK_SECRET` in three places: in `kikokon.env` or the Portainer variables, in Forgejo as the
   repository secret `WEBHOOK_SECRET` for the CI, and in the header `X-Webhook-Secret` of the webhooks from Forgejo and ticket
   systems. Preferably do this before the rollout: without a secret KIKokon answers incoming webhooks with HTTP `401` and logs a
   warning at startup. The webhooks under `/api/v1/cicd/` also accept a signature instead of that header:
   `X-Hub-Signature-256` with HMAC-SHA256 over the body, keyed with `WEBHOOK_SECRET`. One valid proof is enough.
   Your CI can report failed tests itself so that
   automatic runs know them: [reporting CI errors](betrieb/ci-fehler-melden.md) (German).
3. **Optional worker** for AI runs: [connecting the AI worker](installation/worker.md) (German).
4. **Backup:** see section 3.7.

### 3.7 Back up the database

**Easiest with `kikokon doctor`** ([setup](../deploy/waechter/README.md#auf-dem-docker-rechner),
[supported platforms](../deploy/waechter/README.md#plattformen) including Podman; both German):

```bash
kikokon doctor backup
```

The command backs up SQLite or the bundled PostgreSQL to the folder `KIKOKON_BACKUP_DIR` while KIKokon keeps running. The file
contains all KIKokon data but not `config.yaml`; back that up as shown below. Old backups are not deleted. Keep copies on another
device as well, otherwise they are lost if the disk fails.

A bundled Forgejo is backed up as well and stops for a short time while this happens. Its files are called `forgejo-<date>…`. The
[runbook](betrieb/runbook-kikokon-reagiert-nicht.md#forgejo-zurueckspielen) (German) explains how to restore them.

Restore (replaces the current content, but saves it first and brings it back if something goes wrong):

```bash
kikokon doctor restore kikokon-<date>.sqlite3
```

Details are in the [runbook](betrieb/runbook-kikokon-reagiert-nicht.md#zurueckspielen) (German).

**Without `kikokon doctor`:**

The volume `kikokon_data` always contains `config.yaml`, the startup backups and, with SQLite, the database. Back it up in both
cases:

```bash
docker cp kikokon-backend:/app/data ./kikokon-data-$(date +%F)
```

**SQLite:** This includes the database (`db.sqlite3`). For a copy that is guaranteed to be consistent, run
`$KIKOKON_COMPOSE stop backend` before and `$KIKOKON_COMPOSE start backend` after it. To restore, stop the backend, copy the file
back with `docker cp ./kikokon-data-<date>/db.sqlite3 kikokon-backend:/app/data/db.sqlite3` and start it.

**PostgreSQL:** The database is in the volume `kikokon_pgdata` and is backed up with `pg_dump` (consistent while running):

```bash
docker exec kikokon-postgres pg_dump -U kikokon -d kikokon --format=custom > kikokon-pg-$(date +%F).dump
```

Restore (replaces the current content):

```bash
$KIKOKON_COMPOSE stop backend
docker exec kikokon-postgres psql -U kikokon -d kikokon -c "DROP SCHEMA public CASCADE" \
  -c "CREATE SCHEMA public AUTHORIZATION pg_database_owner" -c "GRANT USAGE ON SCHEMA public TO PUBLIC"
docker exec -i kikokon-postgres pg_restore -U kikokon -d kikokon --no-owner < kikokon-pg-<date>.dump
$KIKOKON_COMPOSE start backend
```

**Migrations at startup:** With SQLite the backend copies the file before every migration run and restores the copy if a
migration fails. With PostgreSQL there is no such copy: every migration runs in its own transaction and is rolled back completely
if it fails; migrations of the same run that already succeeded stay in place. So create a `pg_dump` backup before every update
and, if necessary, restore it together with the previous image version.

### 3.8 Move from SQLite to PostgreSQL

Transfers all data of an existing SQLite installation (`docker/docker-compose.yml`) to a new PostgreSQL service. The SQLite file
stays unchanged and is your way back. This takes a few minutes for small installations. Export and import must run with the same
program version, so do **not** update beforehand.

Set `KIKOKON_COMPOSE` as in section 3.4. The count for checking is needed twice:

```bash
ZAEHLUNG='from django.apps import apps; skip = {"contenttypes.ContentType", "auth.Permission", "sessions.Session"}; [print(m._meta.label, m._base_manager.count()) for m in apps.get_models() if m._meta.label not in skip]'
```

1. **Stop and back up** (`kikokon.env` is still unchanged, i.e. SQLite):

   ```bash
   $KIKOKON_COMPOSE stop frontend backend
   docker cp kikokon-backend:/app/data ./kikokon-data-vor-umzug-$(date +%F)
   ```

2. **Export and count.** Django creates content types, permissions and sessions in the new database itself, so they are left out
   (this ends all sign-in sessions):

   ```bash
   $KIKOKON_COMPOSE run --rm -T --no-deps --entrypoint python backend manage.py dumpdata \
     --natural-foreign --natural-primary \
     --exclude contenttypes --exclude auth.permission --exclude sessions \
     --output /app/data/umzug-sqlite.json
   $KIKOKON_COMPOSE run --rm -T --no-deps --entrypoint python backend manage.py shell --no-imports -c "$ZAEHLUNG" > zaehlung-sqlite.txt
   ```

3. **Switch on PostgreSQL:** Set `COMPOSE_PROFILES`, `POSTGRES_PASSWORD` and `DATABASE_URL` in `kikokon.env` as described in
   section 3.3.

4. **Create the database and load the data:**

   ```bash
   $KIKOKON_COMPOSE up -d --wait postgres
   $KIKOKON_COMPOSE run --rm -T --entrypoint python backend manage.py migrate --noinput
   $KIKOKON_COMPOSE run --rm -T --entrypoint python backend manage.py loaddata /app/data/umzug-sqlite.json
   ```

   At the end `loaddata` reports `Installed <n> object(s) from 1 fixture(s)`.

5. **Check** before you release the stack again:

   ```bash
   $KIKOKON_COMPOSE run --rm -T --entrypoint python backend manage.py shell --no-imports -c "$ZAEHLUNG" > zaehlung-postgres.txt
   diff zaehlung-sqlite.txt zaehlung-postgres.txt && echo "Same counts"
   $KIKOKON_COMPOSE up -d
   curl http://localhost/api/v1/health                      # HTTP 200, "status": "ok"
   docker logs kikokon-backend 2>&1 | grep "PostgreSQL aktiv"
   ```

   `diff` must not show any differences (lines such as `projects.Project …`, `tasks.Task …`, `auth.User …`). Then sign in with a
   browser and save a change. Passwords, tokens and stored credentials are carried over unchanged, provided
   `KIKOKON_SECRETS_KEY` is the same.

6. **Clean up:** The export file contains all data as plain JSON. Delete it after a successful check and create a first PostgreSQL
   backup (section 3.7):

   ```bash
   docker exec kikokon-backend rm /app/data/umzug-sqlite.json
   ```

**Way back:** As long as nobody has worked with it since the move, clear the three values in `kikokon.env` again, run
`$KIKOKON_COMPOSE up -d` and `docker stop kikokon-postgres`; the backend then uses the unchanged SQLite file again. Changes made
in PostgreSQL in the meantime are not in it.

### 3.9 Change the Django key

KIKokon uses `DJANGO_SECRET_KEY` to sign sessions and to encrypt the start parameters of waiting AI runs. Without a value of your
own, the key is in the file `.django_secret_key` in the data volume, and a note appears in the log at startup.

**Consequences:** Everybody has to sign in again once, and waiting AI runs fail. Stored credentials stay readable because they only
depend on `KIKOKON_SECRETS_KEY`. Do not change that value at the same time.

1. **Back up** as described in section 3.7.
2. **No running or waiting AI runs:** the last line of the output must be `0`; otherwise wait.

   ```bash
   docker exec kikokon-backend python manage.py shell --no-imports -c "from apps.ai_assistant.models import AgentExecutionRun as R; print(R.objects.filter(status='PENDING').count())"
   ```

3. **Create a new value** and enter it as `DJANGO_SECRET_KEY` in `kikokon.env` or in the Portainer variables of the stack. The
   compose file of a Portainer stack needs the line `DJANGO_SECRET_KEY` from the current template.

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(50))"
   ```

4. **Recreate the backend:** a plain restart does not pick up the value. In Portainer update the stack, otherwise:

   ```bash
   $KIKOKON_COMPOSE up -d backend
   ```

5. **Check:** sign in again. The note about `.django_secret_key` no longer appears in the log.

**Way back:** Clear `DJANGO_SECRET_KEY` and repeat step 4. KIKokon then uses the file in the data volume again.

### 3.10 Your own HTTPS proxy

The web UI and the API share one address. With plain HTTP and no proxy of your own there is nothing to configure. If your own
reverse proxy with HTTPS sits in front:

1. The proxy passes the public `Host` on unchanged.
2. In `kikokon.env` or the Portainer variables, enter the public address with scheme and port, separate several addresses with
   commas, and restrict the cookies to HTTPS:

   ```dotenv
   CSRF_TRUSTED_ORIGINS=https://kikokon.example.org
   SESSION_COOKIE_SECURE=true
   CSRF_COOKIE_SECURE=true
   ```

3. Leave `SECURE_PROXY_SSL_HEADER_ENABLED` empty if your proxy points to the bundled frontend, which is the usual setup. `true` only
   has an effect if a trusted proxy talks to the backend directly, sets `X-Forwarded-Proto` itself and nobody else can reach the
   backend.
4. Recreate the backend, sign in and save a change.

If KIKokon answers with HTTP `403` when you save in the browser, the address is usually wrong: scheme, name and port must match the
address in the browser exactly.

### 3.11 Scripts and status checks

Readable without signing in: `/api/v1/health`, `/api/v1/health/ready` and `/api/v1/health/operations` for monitoring and
`/api/v1/auth/status` for the sign-in status. Metrics and preview shares each require their own token,
webhooks the webhook secret. Everything else needs a
session or an API token: HTTP `401` without signing in, HTTP `403` with insufficient rights.

An admin creates an API token under *Einstellungen › Schreibschutz der API* (settings, write protection of the API) with the
smallest suitable role ([roles and permissions](bedienung/rollen.md), German). For writes the API requires
`Content-Type: application/json`, otherwise it answers with HTTP `415`. Send `{}` for empty calls.

```bash
curl -fsS http://localhost/api/v1/health
curl -fsS http://localhost/api/v1/tasks -H "Authorization: Bearer $TOKEN"
curl -fsS -X POST http://localhost/api/v1/tasks -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"title":"Test"}'
```

### 3.12 Lost access

Accounts, tokens and data are kept in all of these steps. Replace `admin` with your own username.

```bash
# Show the current state
docker exec kikokon-backend python manage.py write_protection
# Unlock a locked account
docker exec kikokon-backend python manage.py write_protection --unlock admin
# Set a new password (asks for it)
docker exec -it kikokon-backend python manage.py changepassword admin
```

Without access to the Docker host, use the container console in Portainer for the same commands.

`KIKOKON_WRITE_PROTECTION=off` does not restore lost access: reading, accounts, tokens and the check commands of the worker still
require signing in. It only lets everyone who can reach KIKokon make the other changes without signing in. It is meant for problems
with write protection itself; clear the value again right afterwards and recreate the backend.

---

### 3.13 Automatic updates and container permissions

**Automatic updates** are done by Watchtower. It needs the Docker socket and therefore has full control of the machine. That is why it
only starts if you switch it on in `kikokon.env` (in Portainer under **Environment variables**):

```dotenv
# Keep other profiles, e.g. postgres,updates or postgres,forgejo,updates
COMPOSE_PROFILES=updates
WATCHTOWER_API_TOKEN=<random-value>
```

Watchtower then looks for new images every 5 minutes. Run `$KIKOKON_COMPOSE up -d` or update the stack in Portainer. If Watchtower was already running, add `COMPOSE_PROFILES=updates`
**before** the next update. Without it a running Watchtower stays for the time being but does not start again after `docker compose down`.
If a token is set and Watchtower cannot be reached, the backend log says so one minute after startup. If the images are in a private registry, enter the
username in `REPO_USER` and a read-only token in `REPO_PASS`. Leave both empty for the public images. To switch it off, remove the entry
and run `docker rm -f kikokon-watchtower` (Portainer: `watchtower`).

**Permissions:** backend and frontend work without root, the backend as user `10001`, the frontend as `101`. At the first start the files in
the data volume are handed over to user `10001`. Going back to an older version is still possible. Later
starts only adjust what is new, such as files copied with `docker cp`.

- If the permissions cannot be changed, KIKokon still starts, but as root, and says so in the log. For a data folder of your own on the
  host: `sudo chown -R 10001:0 <folder>`.
- Files named in `KIKOKON_CONFIG_FILE`, `KIKOKON_PROXY_SECRET_FILE` and `KIKOKON_SECRETS_KEY_FILE` may still be readable by root only, as
  long as the path is set as an environment variable. Restart the backend after changing such a file.
- Nothing changes on OpenShift, where KIKokon has always run with an assigned user ID.

## 4. Notes on the profile `organisation`

The profile `organisation` is meant for public bodies and companies and only starts with a complete, secure configuration. If a
required value is missing, startup stops with `ImproperlyConfigured` and a list of everything that is missing. The binding
requirements are in [docs/installation/organisation.md](installation/organisation.md), the manifests in
[openshift/README.md](../openshift/README.md) (both German).

The most important points:

- **Database:** PostgreSQL via `DATABASE_URL` (your own server or the service from section 3.3). The driver is part of every
  backend image built from `requirements.lock`; you do not need a build of your own.
- **Sign-in:** mandatory (`STRICT_AUTH`). Users come through an OAuth or reverse proxy whose addresses are listed in
  `KIKOKON_TRUSTED_PROXIES`, or use a fixed `KIKOKON_API_TOKEN` (at least 32 characters). With a proxy, a shared secret is
  also mandatory, provided as a file via `KIKOKON_PROXY_SECRET_FILE` ([secure path](installation/organisation.md#6-sicherer-weg-vom-anmelde-proxy-zum-backend), German).
  Roles from headers are not accepted.
  Users without a mapped group or an account of their own get no access
  ([access and role](installation/organisation.md#5-zugang-und-rolle-bei-der-anmeldung-über-den-proxy), German).
- **TLS:** only reachable via HTTPS behind the proxy; secure cookies are always on, `CORS_ALLOWED_ORIGINS` only with
  `https://`.
- **Secrets:** `DJANGO_SECRET_KEY` and `WEBHOOK_SECRET` (at least 32 characters each) from a secret; the key for stored
  credentials only as a file via `KIKOKON_SECRETS_KEY_FILE`.
- **Switched off:** automatic merge and Wake-on-LAN. CLI workers are off until you
  [switch them on](installation/organisation.md#4-worker-bewusst-einschalten) (German).
- **Ticket system:** connected through `backend/apps/servicedesk/` (one adapter per system).
- `DJANGO_ALLOWED_HOSTS` without `*` and not only `localhost`.

To try the profile without a cluster, set the values from the table in `docs/installation/organisation.md` as environment
variables; `python manage.py check` lists everything that is missing.

---

## 5. Troubleshooting

| Message / behaviour | Cause and remedy |
| :--- | :--- |
| `pip install` stops with `No matching distribution` or hash errors | Wrong Python version. Use Python 3.12 (`python --version` in the activated venv). |
| `ensurepip is not available` when creating the venv | Install the package `python3.12-venv` (Debian/Ubuntu). |
| `npm ci` reports peer conflicts | Add `--legacy-peer-deps`. |
| `Konfigurationsdatei KIKOKON_CONFIG_FILE nicht gefunden` | Check the path in `KIKOKON_CONFIG_FILE`; the file must exist at this path inside the container (section 3.4a, step 3). |
| `Watchtower antwortet nicht` in the backend log | Watchtower is not running, updates do not arrive by themselves: section 3.13. Without automatic updates leave `WATCHTOWER_API_TOKEN` empty. |
| `KIKokon läuft weiter als root` in the backend log | The permissions of the data folder could not be changed, for example on a network share: section 3.13. |
| `No such image: kikokon-backend:latest` or `invalid reference format` when starting Compose | `KIKOKON_IMAGE_REGISTRY` ends with `/`, or `--env-file` is missing. |
| `manifest unknown` when pulling from `ghcr.io/kikokon/…` | `KIKOKON_IMAGE_TAG` is not a published version; use `latest` or a version without a leading `v` (such as `1.2.3`). |
| `Bad Request (400)` in the browser | The host name is missing in `DJANGO_ALLOWED_HOSTS`. Without a value of your own, the compose templates allow IP addresses, names without a dot, `.local`, `.lan`, `.internal`, `.home.arpa` and the addresses from `CSRF_TRUSTED_ORIGINS`. Add other names like this: `DJANGO_ALLOWED_HOSTS=lan,kikokon.example.org`. |
| Webhooks answer with `401` | `WEBHOOK_SECRET` is missing or differs from the one in Forgejo. |
| Backend does not start after an update, the log shows `Django-Migration fehlgeschlagen` | SQLite: the backend has already restored the last backup. PostgreSQL: the failed migration has been rolled back; if necessary restore the last `pg_dump` backup (section 3.7). In both cases start the previous image version and report the error. |
| `container kikokon-postgres is unhealthy`, the log of `kikokon-postgres` shows `POSTGRES_PASSWORD ist leer` | Set `POSTGRES_PASSWORD` in `kikokon.env` (section 3.3). |
| Backend log shows `could not translate host name "postgres"` or `Connection refused` | `DATABASE_URL` points to the service `postgres`, but the profile is not active: set `COMPOSE_PROFILES=postgres` in `kikokon.env`. |
| Backend log shows `password authentication failed for user "kikokon"` | The password in `DATABASE_URL` differs from the one the volume `kikokon_pgdata` was created with. |
| `Error loading the 'postgresql' module` or `No module named 'psycopg'` | Old, self-built image without the driver: rebuild the image from the current state (`$KIKOKON_COMPOSE build`). |

---

## 6. Uninstall

```bash
$KIKOKON_COMPOSE down        # removes the containers, data stays in the volume
```

Delete the data volume (default name `kikokon_data`, can be changed with `KIKOKON_DATA_VOLUME`) and, with PostgreSQL, the volume
`kikokon_pgdata` (`KIKOKON_PGDATA_VOLUME`) only when you have a backup; `docker compose … down -v` deletes them irreversibly.
