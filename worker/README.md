# Kern-Worker für KIKokon

Schlanker Worker als Container: führt KI-Läufe mit [OpenCode](https://github.com/anomalyco/opencode) und Prüfläufe in
isolierten Git-Worktrees aus und veröffentlicht Task-Zweige nach einem Secret-Scan. Die Schnittstelle steht im
[Vertrag](../contracts/worker/README.md).

## Starten

Die [Installationsanleitung](../docs/installation/worker.md) beschreibt den Betrieb mit Compose und die
konfigurierbaren Ports. Für einen einzelnen Worker mit lokalem Zugriff geht auch `docker run`.

Setze `KIKOKON_WORKER_TOKEN`, `KIKOKON_WORKER_GIT_HOSTS`, `KIKOKON_WORKER_GIT_USER` und `KIKOKON_WORKER_GIT_TOKEN`
in der Umgebung. Modellschlüssel wie `MODELL_SCHLUESSEL` setzt du ausschließlich in der Prozessumgebung auf dem Worker.
In Dateien steht nur der Variablenname.

```bash
docker build -t kikokon-worker worker
docker run -d --name kikokon-worker \
  -e KIKOKON_WORKER_TOKEN -e KIKOKON_WORKER_GIT_HOSTS -e KIKOKON_WORKER_GIT_USER -e KIKOKON_WORKER_GIT_TOKEN \
  -e MODELL_SCHLUESSEL -e KIKOKON_WORKER_PROVIDERS_FILE=/etc/kikokon/providers.json \
  --read-only --tmpfs /tmp:size=1g --cap-drop ALL --security-opt no-new-privileges \
  --stop-timeout 45 \
  -v kikokon-worker:/work -v "$PWD/providers.json:/etc/kikokon/providers.json:ro" \
  -p 127.0.0.1:8100:8099 kikokon-worker
```

Läuft KIKokon auf einem anderen Rechner, muss der veröffentlichte Port von dort erreichbar sein. Der Worker spricht
nur HTTP. Außerhalb des eigenen Netzes gehört ein TLS-Proxy davor.

## Images

| Image | Inhalt | Größe (x86-64) | Wofür |
|---|---|---|---|
| `Dockerfile` | Worker, OpenCode, gitleaks, Git, Bash | rund 720 MB | Standard: KI-Läufe und Prüfläufe ohne Laufzeitumgebung |
| `Dockerfile.werkzeuge` | zusätzlich Python 3.12, Node 22, npm und C/C++-Compiler | rund 1,3 GB | Prüfläufe mit `pip` oder `npm`, auch für KIKokon selbst |
| `Dockerfile.claude` | Claude Code für das eigene Abo, auf einem der beiden anderen Images | zusätzlich rund 0,5 GB | siehe [Claude Code mit eigenem Abo](#claude-code-mit-eigenem-abo) |

```bash
docker build -t kikokon-worker worker
docker build -t kikokon-worker:werkzeuge --build-context kern=docker-image://kikokon-worker -f worker/Dockerfile.werkzeuge worker
```

Die Images baust du selbst. Die Variante mit Claude Code darf nicht weitergegeben werden.

Alle starten gleich. Für andere Sprachen ein eigenes Image ableiten:

```dockerfile
FROM kikokon-worker
USER root
RUN apt-get update && apt-get install -y --no-install-recommends default-jdk-headless && rm -rf /var/lib/apt/lists/*
USER 10001:10001
```

Alle Images laufen auch auf älteren x86-64-Prozessoren ohne AVX (geprüft mit einer emulierten Nehalem-CPU).

## Benutzer und Datenträger

Der Worker läuft als Benutzer 10001 oder mit einer beliebigen anderen Benutzer-ID in der Gruppe 0, wie OpenShift sie vergibt.
Das Wurzelverzeichnis darf schreibgeschützt sein. Beschreibbar sein müssen nur `/work` und `/tmp`.

- `/work` darf leer sein. `home`, `repos` und `state` legt der Worker beim Start an.
- Kann er in einen Ordner aus `REPO_ROOTS` oder in `STATE_DIR` nicht schreiben, endet er mit Code 2. Die Meldung nennt den Ordner,
  die Benutzer-ID und die Gruppe. Beim Home-Ordner bleibt es bei einer Warnung.
- **Beim Aktualisieren beachten:** Der Worker prüft das beim Start mit einer kurzlebigen Probedatei. Ältere Versionen starteten
  auch mit einer nur lesbaren Repo-Wurzel. Solche Ordner beschreibbar machen oder aus `REPO_ROOTS` nehmen.
- Die Benutzer-ID muss nicht in `/etc/passwd` stehen. OpenSSH verlangt das eigentlich, deshalb bekommt es im Image dafür einen
  eigenen Eintrag unter `$HOME/.passwd`. `/etc/passwd` bleibt unverändert und nicht beschreibbar.
- Wechselt die Benutzer-ID bei einem vorhandenen Datenträger, gehören Klone und Zustand noch der alten. Dann den Besitzer
  der Dateien ändern oder mit einem leeren Datenträger beginnen.

## Modellanbieter

Anbieter werden nur hier eingetragen, nicht in KIKokon. Erwartet wird eine OpenAI-kompatible Adresse
(`/chat/completions`). `api_key_env` nennt die Umgebungsvariable mit dem Schlüssel; ohne Schlüssel entfällt die Angabe.

```json
{"providers": [{
  "id": "gateway",
  "base_url": "https://modelle.example.org/v1",
  "api_key_env": "MODELL_SCHLUESSEL",
  "models": ["modell-klein", "modell-gross"]
}]}
```

Für Google Gemini gibt es eine solche Schnittstelle fertig:

```json
{"id": "google", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
 "api_key_env": "GOOGLE_SCHLUESSEL", "models": ["name-des-modells"]}
```

Zusatzfelder wie die „thought signatures“ von Gemini gibt der Worker unverändert weiter, und OpenCode schickt sie zurück.
Schlüssel gehören in die Umgebung des Workers, nicht in eine Datei: Eine Datei könnten Jobs lesen, die Umgebung nicht.

`GET /models` meldet daraus `gateway/modell-klein` und `gateway/modell-gross`. Welches ein Job nutzt, steht im Auftrag und
kommt aus dem KIKokon-Profil; ohne Angabe gilt das erste. Andere Modelle werden mit 400 abgelehnt.

OpenCode erhält weder Adresse noch Schlüssel. Es spricht mit einem Vermittler im Worker, und zwar mit einem Token, das nur
während des Jobs und nur für dessen Modell gilt.

## Claude Code mit eigenem Abo

Für den eigenen Worker und eigene, vertrauenswürdige Repos. Es gibt kein fertiges Image, und ein selbst gebautes gehört in
keine öffentliche Registry: Beim Bau wird das unveränderte Programm von Anthropic geladen, und es gelten deren Bedingungen.
Zuerst entstehen die beiden Images aus [Images](#images), dann dieses:

```bash
docker build -t kikokon-worker:claude --build-context kern=docker-image://kikokon-worker:werkzeuge \
  -f worker/Dockerfile.claude worker
```

Die Anmeldung erzeugt der Nutzer selbst mit `claude setup-token` und setzt sie als `KIKOKON_WORKER_CLAUDE_TOKEN` nur
in der Prozessumgebung auf dem Worker. Bei `docker run` die Option `-e KIKOKON_WORKER_CLAUDE_TOKEN` ergänzen.
KIKokon erfährt nur, dass es sie gibt. OpenCode bleibt daneben nutzbar.

- **Ein Job zur selben Zeit.** Einen zweiten lehnt der Worker mit 409 ab. Vor jedem Job beendet er, was sonst noch läuft.
- **Keine Einstellungen aus Dateien**, weder aus dem Repo noch aus dem Home-Ordner: keine Hooks, MCP-Server oder Skills. Die
  `CLAUDE.md` im Arbeitsordner gibt der Worker als Text mit, gekennzeichnet als Inhalt des Repos und höchstens 64 KB.
- **Werkzeuge:** Dateien, Befehle, Websuche und Unteragenten. Werkzeuge, die Aufträge in der Cloud anlegen, sind abgeschaltet.
- **Erschöpftes Kontingent:** Der Lauf endet sofort und nennt die Zeit bis zum Zurücksetzen. KIKokon startet ihn danach neu.
  Den zuletzt gemeldeten Stand zeigt `/status` im Feld `quota`, bis der Worker neu startet.
- **Lesbares Programm:** Kann der Worker die Programmdatei lesen, startet er nicht. Dann wäre auch die Anmeldung im laufenden
  Programm lesbar.

**Neue Version:** Nummer und Prüfsummen (aus `manifest.json` der Version) im Dockerfile ändern, bauen und die
Diebstahl-Proben laufen lassen. Ohne deren Erfolg nicht einsetzen:

```bash
TEST_CLAUDE=1 python3 worker/tests/run_container.py kikokon-worker:claude
```

Sie nutzen eine erfundene Anmeldung und ein Attrappen-Modell, versuchen den Diebstahl über Befehle, eingebaute Werkzeuge,
Einstellungen und Absturz und prüfen, dass nichts übrig bleibt.

## Einstellungen

Alle beginnen mit `KIKOKON_WORKER_`.

| Variable | Standard | Bedeutung |
|---|---|---|
| `TOKEN` | leer | Token, mit dem sich KIKokon anmeldet. Ohne Token lehnt der Worker alles außer `/status` ab |
| `BIND` | `127.0.0.1:8099`, im Image `0.0.0.0:8099` | Adresse der Schnittstelle |
| `REPO_ROOTS` | `/work/repos` | Ordner für Klone, mehrere durch `:` getrennt |
| `STATE_DIR` | `/work/state` | Zustand der Jobs; gehört genau einem Worker |
| `PROVIDERS_FILE` | leer | Datei mit den Modellanbietern |
| `GIT_HOSTS` | leer | Freigegebene Server, durch Leerzeichen getrennt: `https://host`, `ssh://host`, ausdrücklich auch `http://host` |
| `GIT_USER`, `GIT_TOKEN` | `git`, leer | Anmeldung per http(s), nur an freigegebene Server |
| `HOST_NAME`, `MAC` | `kikokon-worker`, leer | Anzeige in KIKokon |
| `IDLE_FILE` | leer | Datei mit dem Leerlaufzähler eines Dienstes, der den Rechner schlafen legt. `POST /wake` setzt sie auf `0`. Im Container muss sie eingebunden und für den Benutzer des Workers beschreibbar sein. Leer: `/wake` meldet Erfolg und ändert nichts |
| `MODEL_BIND` | `127.0.0.1:8098` | Adresse des Vermittlers für Modelle und Git, nur auf dem eigenen Rechner |
| `CLAUDE_TOKEN` | leer | Anmeldung aus `claude setup-token`, nur für das Image mit Claude Code |
| `OPENCODE_BIN`, `GITLEAKS_BIN`, `CLAUDE_BIN` | `opencode`, `gitleaks`, `/usr/local/bin/claude` | Programme |
| `JOB_TMP_MB` | `2048` | Grenze für den temporären Ordner eines Jobs in MB; darüber endet der Job mit einem Fehler. `0` schaltet sie ab |
| `PROVIDER_RETRY_SEC` | `90` | Meldet der Modellanbieter länger ohne Unterbrechung Fehler (etwa 429 oder 503), endet der Job mit dessen Meldung |
| `JOB_POLL_MS`, `KILL_GRACE_MS` | `1000`, `5000` | Abstand der Prüfung laufender Jobs, Schonfrist beim Beenden |
| `SHUTDOWN_GRACE_SEC` | `20` | So viele Sekunden dürfen laufende Jobs fertig werden, wenn der Worker beendet wird. `0` bricht sie sofort ab |

## Umgebung der Jobs

Ein Job beginnt mit leerer Umgebung. Aus der Umgebung des Workers bekommt er nur diese Variablen, sofern sie gesetzt sind.
Alles andere, etwa weitere Einträge aus demselben Secret, sieht er nicht.

| Wofür | Variablen |
|---|---|
| Grundlagen: Programme finden, Home-Ordner für Git, SSH und Caches, Sprache | `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TERM`, `TZ`, `CI`, `LANG`, `LANGUAGE`, `LC_ALL`, `LC_CTYPE`, `LC_MESSAGES`, `LC_NUMERIC`, `LC_TIME`, `LC_COLLATE`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME` |
| Proxy | `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, auch kleingeschrieben |
| Zertifikate | `SSL_CERT_FILE`, `SSL_CERT_DIR`, `CURL_CA_BUNDLE`, `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`, `NODE_USE_SYSTEM_CA`, `NODE_OPTIONS`, `GIT_SSL_CAINFO`, `GIT_SSL_CAPATH`, `GIT_SSL_CERT`, `GIT_SSL_KEY`, `GIT_PROXY_SSL_CAINFO`, `GIT_PROXY_SSL_CERT`, `GIT_PROXY_SSL_KEY`, `SSL_CLIENT_CERT` |
| npm | `npm_config_…` mit `registry`, `userconfig`, `cafile`, `proxy`, `https_proxy`, `noproxy` (auch großgeschrieben), dazu `npm_config_nodedir` und `npm_config_update_notifier` aus dem Image |
| pip und uv | `PIP_CERT`, `PIP_CLIENT_CERT`, `PIP_PROXY`, `PIP_INDEX_URL`, `PIP_EXTRA_INDEX_URL`, `PIP_TRUSTED_HOST`, `PIP_CONFIG_FILE`, `UV_DEFAULT_INDEX`, `UV_INDEX_URL`, `UV_NATIVE_TLS`, `UV_SYSTEM_CERTS` |
| Rust, Java, Go | `CARGO_HOME`, `CARGO_BUILD_JOBS`, `CARGO_HTTP_CAINFO`, `CARGO_HTTP_PROXY`, `RUSTUP_HOME`, `RUSTUP_TOOLCHAIN`, `JAVA_HOME`, `GRADLE_USER_HOME`, `GOPATH`, `GOPROXY` |
| nur Claude Code | `ANTHROPIC_BASE_URL` |

Der Worker setzt selbst dazu:

- **jeder Job:** `KIKOKON_JOB_ID`, `GIT_TERMINAL_PROMPT=0` und die Ordner des Jobs in `TMPDIR`, `TMP`, `TEMP`, `XDG_CACHE_HOME`,
  `npm_config_cache`.
- **OpenCode:** `OPENCODE_…` und eigene `XDG_…`-Ordner. Sein Zugang zum Modell steht in `OPENCODE_CONFIG_CONTENT`. Den
  Schlüssel des Anbieters bekommt es nicht.
- **Claude Code:** die Anmeldung in `CLAUDE_CODE_OAUTH_TOKEN`, eigene Ordner in `HOME` und `CLAUDE_CONFIG_DIR` und Schalter,
  die Einstellungen und Aktualisierungen abstellen.

**Beim Aktualisieren beachten:** Andere Variablen aus der Umgebung des Containers oder aus `ENV` eines eigenen Image kamen
früher im Job an, jetzt nicht mehr. Braucht ein Prüfbefehl eine davon, setze sie im Befehl selbst. Zugangsdaten in einer Proxy-
oder Index-Adresse sind für Jobs lesbar.

## Beenden

Bei SIGTERM oder SIGINT nimmt der Worker keine neuen Jobs mehr an (409, `WORKER_BUSY`) und meldet `shutting_down` im Status.

- Laufende Jobs dürfen bis zum Ende der Frist (`KIKOKON_WORKER_SHUTDOWN_GRACE_SEC`) fertig werden. Status und Jobs bleiben abrufbar.
  Bei Frist `0` bricht der Worker sie sofort ab.
- Was danach noch läuft, bricht er samt allen Prozessen ab. Es endet als `INTERRUPTED`. Ein zweites Signal kürzt die Frist ab.
- Ohne laufende Jobs endet er sofort. Offene Anfragen, etwa ein Push, beantwortet er vorher noch, höchstens bis zum Ende der Frist.
- **Das gilt auch außerhalb von Containern.** Früher liefen Jobs dort nach SIGTERM weiter, und der Worker übernahm sie nach dem
  Neustart. Jetzt enden sie spätestens nach der Frist. Übernommen werden sie nur noch, wenn der Worker abstürzt oder mit SIGKILL endet.

Die Umgebung muss länger warten als der Worker, sonst beendet sie ihn mitten in der Frist. Rechne mit der Frist plus
`KILL_GRACE_MS` (5 s) plus 20 Sekunden. Darin stecken höchstens 1 s bis zur nächsten Prüfung (`JOB_POLL_MS`), 10 s zum Speichern,
1 s für letzte Antworten, 4 s zum Beenden eigener Git-Aufrufe und 4 s Reserve. Beim Standard endet der Worker also nach
spätestens 41 Sekunden. Wer `JOB_POLL_MS` erhöht, rechnet die Differenz dazu.

| Umgebung | Einstellung | bei 20 s Frist | bei 1 h Frist |
|---|---|---|---|
| Kubernetes, OpenShift | `terminationGracePeriodSeconds` (ohne Angabe 30) | 45 | 3625 |
| Docker Compose | `stop_grace_period` (ohne Angabe 10 s) | `45s` | `3625s` |
| `docker run`, `docker stop` | `--stop-timeout` (ohne Angabe 10) | 45 | 3625 |

KI-Läufe dauern oft länger als 20 Sekunden. Wer sie beim Aktualisieren nicht verlieren will, erhöht beide Werte.
Das Ergebnis liegt in `STATE_DIR`. KIKokon kann es nur abholen, wenn der Worker mit demselben Datenträger wieder startet.

## Fähigkeiten im Status

`capabilities` nennt `jobs`, `verify`, `read_only`, `model`, `idle_exit`,
`command_guard` und:

- `cancel`: `POST /jobs/{job_id}/cancel` beendet einen laufenden Job.
- `check_checkout`: Prüfaufgaben lesen den neuesten Stand des Zielbranches in einem eigenen Ordner, siehe „Prüfaufgaben“.
- `keep_head`: Beim Vorbereiten bleibt ein vorhandener Worktree auf seinem Stand, wenn das Backend es verlangt.
- `opencode`: OpenCode ist startbar. Einzelheiten stehen in `opencode_installed` und `opencode_version`.
- `claude`: Claude Code ist installiert und angemeldet.

## Prüfaufgaben

Vor jeder Prüfaufgabe im Repo holt der Worker `origin` und legt neben dem Klon einen eigenen Ordner unter `.kikokon-checkouts` auf
`origin/<Zielbranch>` an. Das Ergebnis nennt unter `check_commit`, welcher Commit geprüft wurde. Danach ist der Ordner wieder weg,
auch nach Abbruch, Zeitlimit oder Neustart des Workers. Der Klon und die Worktrees anderer Tasks bleiben unberührt. Lässt sich
der Stand nicht holen, startet kein Modell.

- Verändert der Lauf Dateien in seinem Ordner, meldet der Worker das als Zwischenfall (`check_dirty`).
- Der Lauf darf nur die freigegebenen Prüfbefehle aus den Einstellungen ausführen (`check_allowed_commands`), ohne Freigabe keine.
  Hinter einem Befehl sind weitere Angaben erlaubt, bei `npm` nicht. `manage.py …` gilt für `python` und `python3`. In einen
  Unterordner wechselt der Lauf mit `cd`, etwa `cd frontend && npm run verify`.
- Ein Prüfbefehl mit anderen Zeichen als Buchstaben, Ziffern, Leerzeichen und `_ . / : = @ + -` ist hier nicht möglich. Der
  Worker lehnt die Prüfaufgabe dann mit dem Grund ab.
- Den Berichtsordner gibt es nur auf dem Python-Worker.

## Schutz

- Kein Root, keine Capabilities, kein Docker im Container.
- Token und Schlüssel verlassen den Speicher des Worker-Prozesses nicht, und dessen Umgebung ist für andere Prozesse gesperrt.
  Auch Git erhält das Token nicht: Es spricht mit einem Vermittler im Worker. Dessen Zugang gilt für einen Aufruf und ein
  Repo, beim Push nur für den geprüften Commit auf dem Task-Zweig.
- Die Anbieterdatei schreibgeschützt einbinden (`:ro`), sonst könnte ein Job eine fremde Adresse eintragen.
- Lesende Läufe können weder Dateien ändern noch Befehle ausführen, außer den freigegebenen Befehlen einer Prüfaufgabe. Web, Unteragenten und MCP-Server sind dort gesperrt, auch
  wenn `command_guard` abgeschaltet ist. Ein Versuch erscheint als Zwischenfall. Gesperrte Namen je Programm:
  [read_only_locks.json](../contracts/worker/tests/read_only_locks.json). Das Netz des Containers bleibt offen. Schreiben geht nur im Worktree eines Tasks.
- `git push`, `sudo`, Container-Befehle und Dateizugriffe außerhalb des Worktrees sind für den Agenten gesperrt und erscheinen
  als Zwischenfall im Job. `command_guard` kann die Sperren lockern, `git push` bleibt immer gesperrt.
- Meldet der Worker einen Job als beendet, läuft davon nichts mehr, auch wenn mehrere Jobs laufen. Prozesse in eigener Sitzung
  und mit geleerter Umgebung erkennt er an ihrer Abstammung: Sie fallen an die Hülle ihres Jobs zurück, nicht an PID 1.
- Lässt sich ein Prozess nicht beenden, etwa weil ihn ein ausgefallenes Netzlaufwerk im Kernel festhält, bleibt der Job
  `RUNNING`, und der Worker versucht es weiter, auch nach einem Neustart. Ein Abbruch antwortet dann mit 503 (`JOB_STOPPING`).
  Andere Jobs laufen normal, mit Abo-Anmeldung startet bis dahin aber kein neuer. Verschwindet der Prozess nie, hilft ein
  Neustart des Rechners. Danach meldet der Worker den Job als beendet.
- Lässt sich der Exit-Code nicht speichern, etwa bei voller Platte, bleibt der Job `RUNNING`, bis es gelingt, sein letzter Prozess
  endet oder das Zeitlimit greift.
- Das Programm eines Jobs startet erst, wenn im Zustandsordner steht, welcher Prozess seine Hülle ist. Nach einem Neustart
  erkennt der Worker laufende Jobs allein daran. Stirbt er vorher oder scheitert das Speichern, startet das Programm nicht.
- Lässt sich ein Ergebnis nicht speichern, ist es trotzdem abrufbar, und der Worker versucht es weiter. Erst danach ist der
  Platz des Jobs wieder frei.
- Ist der Zustand eines Jobs beim Start des Workers nicht lesbar, versucht er es im Hintergrund weiter, bis es gelingt. Bis
  dahin belegt der Job seinen Platz: Mit Abo-Anmeldung nimmt der Worker solange keinen neuen an. Abfragen und Abbruch
  beantwortet er mit 500, nicht mit 404. Dauert das an, hilft nur, die Datei `jobs/<job_id>/state.json` im Zustandsordner
  wieder lesbar zu machen.
- Fehlt der Zustand eines Jobs beim Start oder ist er beschädigt, beendet der Worker, was von ihm noch läuft, und meldet ihn
  als fehlgeschlagen. Solange der Worker läuft, gilt sein eigener Stand, nicht der auf der Platte.
- In den Ordnern der Jobs folgt der Worker keinem Verweis und wartet an keiner Pipe. Ein Job kann ihm so weder dessen eigene
  Umgebung als Ausgabe unterschieben noch ihn aufhalten.
- Ein Signal geht nur an genau den Prozess, der gemeint war, nicht an einen anderen mit neu vergebener Nummer. Voraussetzung ist
  Linux ab 5.3 und ein Containerprofil, das `pidfd_open` und `pidfd_send_signal` erlaubt. Die Standardprofile von Docker und
  Podman tun das. Fehlt es, startet der Worker nicht und nennt den Grund.
- Lässt sich `/proc` nicht lesen, gilt das nicht als „nichts läuft“: Der Worker prüft erneut, bevor er etwas meldet.
- Jeder Job hat einen eigenen temporären Ordner (`TMPDIR`) auch für die Caches von pip, uv und npm. Er wird nach dem Job
  gelöscht, auch nach Abbruch, Zeitlimit oder Neustart des Workers.
- OpenCode-Einstellungen aus dem Repo, dem Home-Ordner oder früheren Läufen wirken nicht.
- Kein Commit und kein Push ohne Secret-Scan. Regeln (`.gitleaks.toml`, `.gitleaksignore`) zählen nur aus dem Zielbranch.
- Hat ein Job die Git-Einstellungen des Klons verändert, meldet der Worker den Lauf als fehlgeschlagen, verweigert Abfragen und
  Netzzugriff und nennt die Einstellung. Sonst könnte Git dabei Programme starten, die der Job eingetragen hat. Vor dem
  Veröffentlichen gilt das auch für eingebettete Repos.
- Geklont, geholt und veröffentlicht wird nur bei der Adresse aus dem Auftrag (`git_url`). Ändert ein Job `origin`, gilt der Lauf
  als fehlgeschlagen, und der Worker holt und veröffentlicht nichts, bis der nächste Auftrag mit `git_url` die Adresse wieder
  herstellt. Der Worker merkt sie sich unterschrieben im Zustandsordner. Fehlt der Vermerk nach einem Neustart oder wurde
  `KIKOKON_WORKER_TOKEN` gewechselt, genügt es, den Worktree neu vorzubereiten.

## Grenzen

- **Jobs laufen unter demselben Benutzer wie der Worker.** Token und Schlüssel können sie nicht lesen: weder aus Umgebung,
  Speicher und offenen Dateien des Dienstes noch aus Dateien. Lesen oder ändern können sie aber Klone, Worktrees und Zustand
  anderer Jobs, und sie können den Worker beenden. Auch ihren eigenen gespeicherten Zustand können sie gültig fälschen. Bei
  einem Neustart glaubt der Worker ihm. Repos, die sich nicht vertrauen, gehören in getrennte Worker.
- Beendet ein Job seine eigene Hülle, gilt er als unterbrochen. **Lücke:** Was er vorher in eine eigene Sitzung mit geleerter
  Umgebung abgekoppelt hat, lässt sich dann keinem Job mehr zuordnen. Können mehrere Jobs laufen, lässt der Worker solche
  Prozesse in Ruhe, denn sie könnten auch zu etwas anderem gehören, und nennt sie nach jedem Job im Protokoll („ohne Zuordnung zu
  einem Job“). Im Container enden sie mit dem Container. Mit Abo-Anmeldung läuft nur ein Job zur selben Zeit. Dort
  beendet der Worker mit jedem Job alles, was an ihn gefallen ist. Nach einem Neustart des Workers findet er ohne Hülle nur
  noch Prozesse mit der Kennung des Jobs. Stürzt er außerhalb eines Containers ab und beendet der Job
  danach noch seine Hülle, bleibt so ein Prozess auch dort unentdeckt.
- Was ein Job von einem anderen Dienst starten lässt, etwa über `systemd-run`, `at` oder Docker, stammt nicht von ihm ab. Der
  Worker findet es nicht und beendet es nicht. Im Container gibt es solche Dienste nicht.
- Laufen mehrere Jobs gleichzeitig, kann ein Job das Zugangstoken eines anderen für den Modell-Vermittler lesen und dessen
  Modell mitnutzen, solange dieser läuft. Ebenso kann er den Lesezugang zum Repo nutzen, das der Worker gerade klont oder holt.
  Den Schlüssel, andere Modelle oder andere Zweige erreicht er damit nicht.
- Die Sperren für Befehle prüfen deren Text. Ein Skript kann sie umgehen. Den Zielbranch deshalb zusätzlich auf dem Git-Server
  schützen und dem Token nur die nötigsten Rechte geben.
- SSH-Schlüssel liegen als Datei im Container und sind für Jobs lesbar. Wo möglich, https mit Token verwenden.
- Eine Shell per `docker exec` trägt alle Geheimnisse lesbar in ihrer Umgebung. Nicht öffnen, während Jobs laufen.
- Jobs haben Netzzugang. Wer ihn begrenzen will, muss das am Container-Netz tun.
- Der Secret-Scan übergeht, was gitleaks von Haus aus übergeht, etwa Bilder, `.bin`, `node_modules` und Lock-Dateien.
- `allowed_containers` hat keine Wirkung, der Worker hat kein Docker. `fallback_model` wirkt nur bei Claude Code.
- Bei Claude Code wehrt das Programm selbst seine Lese-Werkzeuge ab, wenn sie auf den eigenen Prozess zielen. Der Kernel hält
  sie dort nicht auf. Deshalb sind die Proben nach jeder neuen Version Pflicht.
- Mit Abo-Anmeldung trägt die Umgebung einer Shell per `docker exec` auch diese Anmeldung.
- Eine Build-Prüfung vor dem Push (`build_check`) und Git LFS werden nicht unterstützt.
- Stürzt der Worker ab oder endet er mit SIGKILL, laufen seine Jobs nur außerhalb eines Containers weiter; nach dem Neustart
  übernimmt er sie. Im Container enden sie mit ihm (`INTERRUPTED`). Für SIGTERM gilt [Beenden](#beenden).
- Was ein Job direkt nach `/tmp` statt nach `TMPDIR` schreibt, bleibt bis zum Neustart des Containers liegen. Deshalb hat
  `/tmp` im Beispiel oben eine feste Größe.
- Die Größe des temporären Ordners wird in Abständen geprüft. Ein Job kann die Grenze kurz überschreiten.

## Entwickeln

Voraussetzung: Linux, Rust, Python 3.12 mit PyYAML, Git, OpenSSL und gitleaks.

```bash
cd worker
cargo clippy --all-targets -- -D warnings && cargo build
python3 tests/run.py target/debug/kikokon-worker --parallel 6   # Vertragstests und eigene Tests
cargo deny check && python3 tests/sbom.py                 # Schwachstellen und Lizenzen, Komponentenliste
docker build -t kikokon-worker . && python3 tests/run_container.py kikokon-worker
TEST_USER=1000680000:0 python3 tests/run_container.py kikokon-worker   # nur mit fremder Benutzer-ID
TEST_TOOLS=1 python3 tests/run_container.py kikokon-worker:werkzeuge   # lädt je ein Paket von PyPI und npm
TEST_CLAUDE=1 python3 tests/run_container.py kikokon-worker:claude      # Diebstahl-Proben mit erfundener Anmeldung
```

`tests/run.py` nutzt Attrappen für OpenCode, Claude Code und das Modell, alles auf 127.0.0.1. Mit `OPENCODE_REAL_BIN=/pfad/opencode` laufen
zusätzlich Tests mit dem echten OpenCode, weiterhin gegen ein Attrappen-Modell.

`run_container.py` läuft zweimal: mit dem Benutzer des Images und mit einer fremden Benutzer-ID auf einem leeren Datenträger.

Bei Änderungen an `worker/` oder `contracts/worker/` laufen die Tests in der CI, samt Diebstahl-Proben.
Die Proben brauchen dort kein Docker (`TEST_DIRECT=1`). Auf `main` baut die CI danach das schlanke Image für beide Architekturen
und prüft es mit `scripts/ci_worker_image.sh`: Zugangsdaten, private Bezüge, Claude Code und den Start mit fremder Benutzer-ID.
Alle Tests am fertigen Image laufen nur mit dem Aufruf oben.

Fremde Bestandteile und ihre Lizenzen: [THIRD_PARTY.md](THIRD_PARTY.md), maschinenlesbar in [sbom.cdx.json](sbom.cdx.json).
