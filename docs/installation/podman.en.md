# Installing KIKokon with Podman

[Deutsch](podman.md) · **English**

This guide takes you from zero to the first login on macOS, Windows or Linux using only Podman and, if you like, on to the first
AI run. Everything runs without root. You do not need Docker, Compose or Watchtower. The script `deploy/podman/kikokon.sh` does the
work, it only calls `podman`. Its messages are in German.

> **What we tested:** the whole procedure with Podman 5.4 on Debian 13 on x86-64, also through the Podman interface that macOS uses.
> On macOS, updating from 0.2.1 to 1.2.0 has been tested successfully. **We have not yet tested the other steps on macOS, nor Windows,
> ARM64 or SELinux.** They follow the Podman documentation. If something does not work, please send us your operating system, `podman version` and the message.

## 1. Prepare Podman

Building the images takes about 20 GB of free space and about 6 GB of memory for Podman.

### macOS

1. Install Podman 5.6 or later with the installer from [podman.io](https://podman.io/docs/installation). Older versions cannot build
   the images on a Mac.
2. In the terminal, create the virtual machine in which Podman works on a Mac:

```bash
podman machine init --cpus 4 --memory 6144 --disk-size 60
podman machine start
podman version
```

If you already have a machine, enlarge it instead: `podman machine stop`, then
`podman machine set --memory 6144 --disk-size 60` and `podman machine start`.

`git` comes with the macOS developer tools. If they are missing, the first call of `git` offers to install them.

### Windows

1. Install Podman following the guide on [podman.io](https://podman.io/docs/installation), it uses WSL 2.
2. In PowerShell, create the machine and switch into it:

```powershell
podman machine init --disk-size 60
podman machine start
podman machine ssh
```

Enter all commands from section 2 onwards in this Linux environment. If `git` or `openssl` is missing there, run
`sudo dnf install -y git openssl`.

### Linux

```bash
podman --version
uname -r
grep "^$USER:" /etc/subuid /etc/subgid
```

We recommend Podman 5.0 or later and kernel 5.13 or later. Podman 4.9, for example in Ubuntu 24.04, should work but is untested. The
third command must show two lines. If they are missing, run
`sudo usermod --add-subuids 200000-265535 --add-subgids 200000-265535 "$USER"`, then `podman system migrate`.

Log in directly as the user that will run KIKokon, not with `su` or `sudo -i`. You also need `git` and `openssl`.

## 2. Build the images

There are no ready-made images for this version yet. You build them from source, for your own processor:

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon
sh deploy/podman/kikokon.sh build
```

The first build takes a few minutes. Run all further commands in the `kikokon` folder as well.

## 3. Start and log in

```bash
sh deploy/podman/kikokon.sh start
```

At the end, the script shows a one-time setup code (`Einrichtungscode`). Open `http://localhost:8080/` and use it to create the admin
account. If you want to see sample data first:

```bash
podman exec kikokon-backend python manage.py seed_demo
```

The script creates the folder `kikokon-config` next to the clone. Its `kikokon.env` holds the generated keys and your settings. Keep
a copy separate from the backups: without `KIKOKON_SECRETS_KEY`, stored credentials can no longer be read. Run `start` again after
every change to the file.

If port 8080 is taken, set another one in `KIKOKON_PORT`. Ports below 1024 are blocked without root.

**To open it for other devices on your network**, only after creating the admin account: set `KIKOKON_BIND_HOST=0.0.0.0` in
`kikokon.env`, add the name or address of the computer to `DJANGO_ALLOWED_HOSTS` and open the port in the firewall. KIKokon speaks
unencrypted HTTP there. Outside your own network, put an [HTTPS proxy](../installation.en.md#310-your-own-https-proxy) in front.

## 4. After restarting the computer

**macOS and Windows:** start the machine first, then the containers. The same commands work in PowerShell.

```bash
podman machine start
podman start --all --filter restart-policy=always
```

**Linux:** set this up once, then everything starts by itself, even without a login:

```bash
systemctl --user enable podman-restart
sudo loginctl enable-linger "$USER"
```

Both start all containers of this user that are meant to run always, not only those of KIKokon.

## 5. Connect Forgejo and a worker (optional)

### Forgejo

Pull requests and AI runs need a [Forgejo](https://forgejo.org/) server. Planning, the board and releases work without one. If you
already have one, set `FORGEJO_BASE_URL` and `FORGEJO_API_TOKEN` in `kikokon.env` and run `start`.

Otherwise the script sets one up. Browser, KIKokon and worker must reach it under the same name. So add the name to your computer once,
on macOS and Linux like this:

```bash
echo "127.0.0.1 kikokon-forgejo" | sudo tee -a /etc/hosts
```

On Windows, add the same line `127.0.0.1 kikokon-forgejo` to `C:\Windows\System32\drivers\etc\hosts` with an editor started as
administrator. Then:

```bash
sh deploy/podman/kikokon.sh forgejo
```

Write down the initial password it shows and use it to log in to `http://kikokon-forgejo:3000/` as `kikokon-admin`. Forgejo then asks
for a new password. Create a repository with a first file there and enter its address as the Git address of the project in KIKokon. The
script has already set up the access for KIKokon and the worker.

The connection is unencrypted but stays on your computer. Checks with Forgejo Actions also need a
[runner](https://forgejo.org/docs/latest/admin/actions/). The script does not set one up.

### Worker

The worker executes AI runs. Without it, planning, the board and releases remain usable. What it can and cannot do yet is described in
[Connecting an AI worker](worker.md) (German). You need a key for a model provider.

Create `../kikokon-config/providers.json` with your provider and your models. It only contains the name of the variable, never the key
itself. Leave `MODELL_SCHLUESSEL` as it is:

```json
{"providers": [{
  "id": "gateway",
  "base_url": "https://modelle.example.org/v1",
  "api_key_env": "MODELL_SCHLUESSEL",
  "models": ["modell-klein", "modell-gross"]
}]}
```

```bash
sh deploy/podman/kikokon.sh worker
```

The first time, the script asks for the model key. With your own Git server it first asks for its address, the account of the worker and
the Git token. Token and key stay invisible while you type. It then builds the worker, connects it to KIKokon and starts both.

After about half a minute, KIKokon shows „Worker: Wach“ (awake) at the top. Two steps remain in the user interface:

1. Register the worker so that it can clone your repositories: *Einstellungen → Worker und Vorschauen → Worker hinzufügen*, address
   `http://kikokon-worker:8099`, *Repo-Wurzel* `/work/repos`. Turn on *Fehlende Repos automatisch anlegen* and *Läuft dauerhaft* and
   select your projects. This command shows the token:

```bash
grep '^WORKER_TOKEN=' ../kikokon-config/kikokon.env
```

You can leave the repository path of a project empty. KIKokon then fills it in below the *Repo-Wurzel*, for example `/work/repos/example`.

2. Create the profile as described in [Connecting an AI worker, step 6](worker.md#6-profil-anlegen) and click *Profil testen*.

**Changing it later:** change models in `providers.json`, then run `worker` again. For a new model key, first run
`podman secret rm kikokon_modell_schluessel`, then the script asks again.

Podman stores these values unencrypted. On a computer shared by several people, use a separate user for KIKokon.

## 6. Update

```bash
sh deploy/podman/kikokon.sh backup
git pull --ff-only
sh deploy/podman/kikokon.sh build
sh deploy/podman/kikokon.sh start
```

With a worker, also run `sh deploy/podman/kikokon.sh worker` afterwards. There are no automatic updates with
Podman.

**Back to the previous version:** `build` keeps the previous images as `vorher`. Replace `FILE` with the backup from before the update:

```bash
podman tag localhost/kikokon-backend:vorher localhost/kikokon-backend:latest
podman tag localhost/kikokon-frontend:vorher localhost/kikokon-frontend:latest
sh deploy/podman/kikokon.sh start
sh deploy/podman/kikokon.sh restore FILE
```

## 7. Back up and restore

The database and all files are in the Podman volume `kikokon_data`, so on macOS and Windows they are inside the machine.
`podman machine rm` deletes them too. This backup puts a copy into `kikokon-config` and briefly stops the backend for it:

```bash
sh deploy/podman/kikokon.sh backup
```

Copy the file to another device as well. On Windows it is still inside the machine. Copy it with `cp` to a folder below
`/mnt/c`, which is drive C.

Restoring replaces the current content. The script backs it up first:

```bash
sh deploy/podman/kikokon.sh restore FILE
```

To restore on a new computer, first copy `kikokon.env` into `kikokon-config` and build the images, then restore. So on Windows, copy
that file out of the machine as well.

**Forgejo** has its own volume and is backed up separately:

```bash
podman stop kikokon-forgejo
podman volume export kikokon_forgejo --output ../kikokon-config/forgejo.tar
podman start kikokon-forgejo
```

To restore it, stop the container and run `podman volume import kikokon_forgejo ../kikokon-config/forgejo.tar`.

## 8. If something does not work

| Message | Cause and remedy |
| :--- | :--- |
| `Cannot connect to Podman` | On macOS and Windows the machine is not running: `podman machine start` |
| The build stops with `Killed` or `signal: 9` | Not enough memory: give the machine more, see section 1 |
| `no space left on device` | Give the machine more space, see section 1 |
| The backend does not respond | `podman logs kikokon-backend` shows the reason |
| `HTTP 400` in the browser | The name in the address bar is missing in `DJANGO_ALLOWED_HOSTS` |
| `address already in use` | Change the port in `KIKOKON_PORT` |
| `kikokon-forgejo` does not open in the browser | The line in the hosts file is missing |
| `subnet ... is already used` | Set another range for `subnet` and `backend_ip` in `deploy/podman/kikokon.sh` |
| The worker cannot be reached | `podman logs kikokon-worker` shows the reason |

**SELinux**, for example on Fedora, Red Hat Enterprise Linux and inside the machine on a Mac, needs no settings here: the script only
uses named volumes and secrets and mounts no folders from the computer. This is not tested yet.

## 9. Remove

This also deletes all data, but not the `kikokon-config` folder:

```bash
podman rm -f kikokon-frontend kikokon-backend
podman volume rm kikokon_data
podman network rm kikokon
```

With a worker, first run `podman rm -f kikokon-worker`, afterwards also `podman volume rm kikokon_worker` and
`podman secret rm kikokon_worker_token kikokon_git_token kikokon_modell_schluessel kikokon_providers`. With Forgejo, first run
`podman rm -f kikokon-forgejo`, then `podman volume rm kikokon_forgejo`. This also deletes your repositories.
