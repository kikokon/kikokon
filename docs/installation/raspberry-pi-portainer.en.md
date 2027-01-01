# Installing KIKokon on the Raspberry Pi with Portainer

[Deutsch](raspberry-pi-portainer.md) · **English**

This guide takes you from zero to the first login on a Raspberry Pi with Portainer. The free Community Edition (CE) of Portainer is
enough. You need no registry, no CI and no GitHub account.

There are no ready-made images for this version yet. You therefore build them once in the terminal on the Raspberry Pi. Then you
create KIKokon as a stack in Portainer. It does not work directly from the Git repository: the template for Portainer
expects ready-made images.

> **What is tested:** installation, login, update, backup, restore, way back and removal with Portainer CE 2.45.6 and Docker 29 on a PC
> with x86-64. We created the stack through the Portainer API, not by hand in the web interface. **We have not tested this guide on a real
> Raspberry Pi yet.** If something does not work, please tell us the model, the versions of Docker and Portainer and the message.

## 1. Requirements

- Raspberry Pi 5 with a 64-bit system. KIKokon is in use on a Raspberry Pi 5; only building it yourself and creating the stack are untested there. A Raspberry Pi 4 should work but is not tested.
- 4 GB of memory and about 20 GB of free space, both mainly for building.
- Docker 23 or later ([Docker guide](https://docs.docker.com/engine/install/debian/)) and Portainer CE
  ([Portainer guide](https://docs.portainer.io/start/install-ce/server/docker/linux)).
- `git` and `openssl`.
- The ports `3080` (web interface) and `8008` (backend) are free.

Check in the terminal on the Raspberry Pi:

```bash
uname -m
docker version --format '{{.Server.Version}}'
free -h
df -h /var/lib/docker
sudo ss -ltn | grep -E ':(3080|8008) '
```

The first command must print `aarch64`, the last one must print nothing.

## 2. Build the images

```bash
git clone https://github.com/kikokon/kikokon.git
cd kikokon
docker build --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile -t localhost/kikokon/kikokon-backend:latest backend
docker build -f docker/frontend.Dockerfile -t localhost/kikokon/kikokon-frontend:latest .
docker image ls localhost/kikokon/*
```

This can take a while the first time. At the end, the list shows two images.

## 3. Prepare volumes and values

First create the two volumes. They will hold the database and files:

```bash
MARK=$(openssl rand -hex 16) && for NAME in kikokon_data kikokon_docs; do
  if docker volume create --label "kikokon.created=$MARK" "$NAME" > /dev/null &&
    FOUND=$(docker volume inspect --format '{{index .Labels "kikokon.created"}}' "$NAME") &&
    [ "$FOUND" = "$MARK" ]; then echo "OK: $NAME"; else echo "STOP: $NAME"; fi
done
```

Continue only if both lines start with `OK`. `STOP` means that the volume already existed or that Docker reported an error. An existing
volume stays unchanged, but it may belong to another installation. Then choose other names for both, for example `kikokon2_data` and
`kikokon2_docs`. Use them wherever this guide mentions the names, and run the command again with them.

This command creates the keys and prints all variables. First replace `192.0.2.10` with the address of your Raspberry Pi in your
network. Use the address, not `localhost`:

```bash
PI=192.0.2.10
umask 077
cat > ../kikokon-portainer.env <<EOF
KIKOKON_IMAGE_REGISTRY=localhost/kikokon
BACKEND_UPSTREAM=http://$PI:8008
DJANGO_SECRET_KEY=$(openssl rand -hex 50)
KIKOKON_SECRETS_KEY=$(openssl rand -hex 32)
WEBHOOK_SECRET=$(openssl rand -hex 32)
KIKOKON_DATA_VOLUME=kikokon_data
KIKOKON_DOCS_VOLUME=kikokon_docs
EOF
cat ../kikokon-portainer.env
```

| Variable | Meaning |
| :--- | :--- |
| `KIKOKON_IMAGE_REGISTRY` | Name of the images you built. If it is empty, Docker looks for the images on the internet |
| `BACKEND_UPSTREAM` | The address where the web interface reaches the backend |
| `DJANGO_SECRET_KEY` | Signs the logins |
| `KIKOKON_SECRETS_KEY` | Encrypts stored credentials. Without it they can no longer be read |
| `WEBHOOK_SECRET` | Shared secret for messages from Forgejo |
| `KIKOKON_DATA_VOLUME` | Volume with the database and files |
| `KIKOKON_DOCS_VOLUME` | Volume with generated documents |

Keep a copy of the file separate from the backups. You need no other variables to start with. Leave out `KIKOKON_CONFIG_FILE`:
KIKokon starts without a configuration file.

## 4. Create the stack in Portainer

1. Open the environment in Portainer, then **Stacks** and **Add stack**.
2. Enter `kikokon` as the **Name**.
3. Choose **Web editor** and paste the whole content of `docker-compose.portainer.yml` from the clone. In the terminal,
   `cat docker-compose.portainer.yml` prints it.
4. Under **Environment variables**, switch to **Advanced mode** and paste the lines from section 3.
5. Click **Deploy the stack**.

After about a minute, **Containers** shows `kikokon-backend` and `kikokon-frontend` as **running**.

## 5. Log in and check

1. In Portainer, open the **Logs** of `kikokon-backend` under **Containers** and look for the one-time setup code
   (“Einrichtungscode”). If it is no longer there, this command creates a new one. The old one is then no longer valid:

```bash
docker exec kikokon-backend python manage.py write_protection --setup-code
```

2. Open `http://192.0.2.10:3080/` with your address and create the admin account with the code.
3. Check that everything runs. The answer starts with `{"status": "ok"`:

```bash
curl http://localhost:8008/api/v1/health
```

**Who has access until then?** The web interface and the backend are reachable in the whole network at once. But from another device,
only someone who knows the setup code can create an admin account, and the code is only in the log on the Raspberry Pi. Programs on the
Raspberry Pi itself need no code. So create the account right away. Do not open the ports `3080` and `8008` on your router,
KIKokon speaks unencrypted HTTP there. For access from outside, put an
[HTTPS proxy](../installation.en.md#310-your-own-https-proxy) in front.

## 6. Update

Watchtower cannot fetch images you built yourself. Back up first (section 7), then in the folder `kikokon`:

```bash
docker tag localhost/kikokon/kikokon-backend:latest localhost/kikokon/kikokon-backend:previous
docker tag localhost/kikokon/kikokon-frontend:latest localhost/kikokon/kikokon-frontend:previous
cp docker-compose.portainer.yml ../kikokon-stack-previous.yml
git pull --ff-only
docker build --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile -t localhost/kikokon/kikokon-backend:latest backend
docker build -f docker/frontend.Dockerfile -t localhost/kikokon/kikokon-frontend:latest .
```

**Last updated before version 1.2.0?** Then the stack does not have the names of your volumes yet. This command shows them:

```bash
docker inspect kikokon-backend --format '{{range .Mounts}}{{.Destination}} {{.Name}}{{println}}{{end}}'
```

In the stack, under **Environment variables**, enter the name after `/app/data` as `KIKOKON_DATA_VOLUME` and the one after `/app/docs` as
`KIKOKON_DOCS_VOLUME`. This keeps your data. Do not create new volumes for this.

Then open the stack `kikokon` in Portainer, paste the new content of `docker-compose.portainer.yml` in the **Editor** and click
**Update the stack**. Portainer asks again: leave **Re-pull image and redeploy** switched off there and confirm with **Update**. Otherwise
Docker looks for a registry that does not exist and stops.

**Back to the old state:** keep this order, otherwise the old version starts with the database that was already converted.

1. Stop the backend and put the old images back:

```bash
docker stop kikokon-backend
docker tag localhost/kikokon/kikokon-backend:previous localhost/kikokon/kikokon-backend:latest
docker tag localhost/kikokon/kikokon-frontend:previous localhost/kikokon/kikokon-frontend:latest
```

2. Restore the backup from before the update (section 7), but do not start the backend yet.
3. In Portainer, paste the content of `../kikokon-stack-previous.yml` in the **Editor** of the stack and click **Update the stack**.
   This starts the old version.

## 7. Back up and restore

The database and files are in the volume named in `KIKOKON_DATA_VOLUME`. The backup stops the backend briefly:

```bash
umask 077
FILE=../kikokon-backup-$(date +%F-%H%M%S).tar
docker stop kikokon-backend &&
  docker cp kikokon-backend:/app/data - > "$FILE.part" &&
  tar -tf "$FILE.part" data/db.sqlite3 &&
  mv "$FILE.part" "$FILE" && echo "Done: $FILE"
docker start kikokon-backend
```

The backup is complete only if “Done” and the file name appear at the end. Copy it to another device.

Restoring replaces all current content. Create a new backup first and put the name of the file you want into the first line:

```bash
FILE=../kikokon-backup-DATE.tar
tar -tf "$FILE" data/db.sqlite3 &&
  docker stop kikokon-backend &&
  docker run --rm --volumes-from kikokon-backend --entrypoint find localhost/kikokon/kikokon-backend:latest /app/data -mindepth 1 -delete &&
  docker cp - kikokon-backend:/app < "$FILE" && echo "Done"
```

When “Done” appears, start KIKokon again:

```bash
docker start kikokon-backend
```

If restoring stops with an error, do not start KIKokon yet. Fix the cause and run the commands again, the backup file stays unchanged.

## 8. Connect Forgejo and a worker (optional)

Pull requests and AI runs need a [Forgejo](https://forgejo.org/) server. Enter `FORGEJO_BASE_URL` and `FORGEJO_API_TOKEN` in the stack
under **Environment variables**. A worker also needs `WORKER_HOST` and `WORKER_TOKEN`, the steps are in
[Connecting an AI worker](worker.md) (German). After every change, click **Update the stack**, without **Re-pull image**.

## 9. With your own registry

If you have your own registry with CI, you do not build on the Raspberry Pi, and Watchtower can fetch new images by itself if you [switch it on](../installation.en.md#313-automatic-updates-and-container-permissions). The
[installation guide, section 3.5](../installation.en.md#35-option-b-portainer-with-your-own-registry) describes this way.

## 10. When something does not work

| Message | Cause and fix |
| :--- | :--- |
| `address already in use` or `port is already allocated` | Another service uses `3080` or `8008`. The last command in section 1 shows the used port |
| The build stops with `Killed` or `signal: 9` | Not enough memory: stop other containers while building |
| `no space left on device` | Not enough space. `docker system df` shows what uses it |
| `required variable … is missing a value` | The named variable is missing in the stack. New installation: section 3. If KIKokon already ran here and a volume name is missing: section 6, do not create new volumes |
| `external volume … not found` | The volume does not exist. New installation: section 3. Existing one: enter the right name, see section 6 |
| `pull access denied` or `manifest unknown` | `KIKOKON_IMAGE_REGISTRY` is missing, the images are not built or **Re-pull image** was switched on |
| `HTTP 400` in the browser | You open KIKokon under a name of your own such as `kikokon.example.org`. Add `DJANGO_ALLOWED_HOSTS=lan,kikokon.example.org` with your name to the stack |
| The web interface shows `502` | The backend is not running yet, or `BACKEND_UPSTREAM` does not contain the address of the Raspberry Pi |
| `kikokon-backend` keeps restarting | The reason is in the log of the container in Portainer |
| Password forgotten or account locked | [Lost access](../installation.en.md#312-lost-access) |

## 11. Remove

Open the stack `kikokon` in Portainer and click **Delete this stack**. The data stays in the volume. Only these commands also delete
the data and the images. Delete only the volumes named in your stack. If yours have other names, use those:

```bash
docker volume rm kikokon_data kikokon_docs kikokon_doctor
docker image rm localhost/kikokon/kikokon-backend:latest localhost/kikokon/kikokon-frontend:latest
docker image rm localhost/kikokon/kikokon-backend:previous localhost/kikokon/kikokon-frontend:previous
```

The last command reports an error if you never updated. What remains is the folder `kikokon`, your backups,
`kikokon-stack-previous.yml` and `kikokon-portainer.env` with the keys. Delete them by hand when you no longer need them.
