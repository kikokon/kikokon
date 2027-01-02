//! KI-Läufe und Prüfläufe. Der Zustand liegt je Job in einem Ordner und übersteht einen Neustart des Workers.

use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{BufRead, BufReader, ErrorKind, Read, Seek, SeekFrom};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::Engine;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::agent::{self, Limits, Transcript, Usage};
use crate::claude;
use crate::config;
use crate::context;
use crate::git;
use crate::http::{App, Reply, fail};
use crate::origin;
use crate::procs::{self, Scope, tail};
use crate::providers;
use crate::worktree::{self, text};

const KEEP_SECONDS: f64 = 7.0 * 86_400.0;
const MAX_OUTPUT: usize = 400_000;
const MAX_FILES: usize = 200;
const MAX_ATTACHMENTS: usize = 50;
const MAX_ATTACHMENT: usize = 25 << 20;
const MAX_ATTACHMENTS_TOTAL: usize = 100 << 20;
/// Was ein Job aus der Umgebung des Workers sieht, dazu kommen die Angaben aus `spawn`. Liste mit Gründen in README.md
const PASSED_ON: &[&str] = &[
    // Grundlagen
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "TZ",
    "CI",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "LC_NUMERIC",
    "LC_TIME",
    "LC_COLLATE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    // Proxy
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    // Zertifikate
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CURL_CA_BUNDLE",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "NODE_USE_SYSTEM_CA",
    "NODE_OPTIONS",
    "GIT_SSL_CAINFO",
    "GIT_SSL_CAPATH",
    "GIT_SSL_CERT",
    "GIT_SSL_KEY",
    "GIT_PROXY_SSL_CAINFO",
    "GIT_PROXY_SSL_CERT",
    "GIT_PROXY_SSL_KEY",
    "SSL_CLIENT_CERT",
    // npm
    "npm_config_registry",
    "npm_config_userconfig",
    "npm_config_cafile",
    "npm_config_proxy",
    "npm_config_https_proxy",
    "npm_config_noproxy",
    "npm_config_nodedir",
    "npm_config_update_notifier",
    "NPM_CONFIG_REGISTRY",
    "NPM_CONFIG_USERCONFIG",
    "NPM_CONFIG_CAFILE",
    "NPM_CONFIG_PROXY",
    "NPM_CONFIG_HTTPS_PROXY",
    "NPM_CONFIG_NOPROXY",
    // pip und uv
    "PIP_CERT",
    "PIP_CLIENT_CERT",
    "PIP_PROXY",
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "PIP_TRUSTED_HOST",
    "PIP_CONFIG_FILE",
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
    "UV_NATIVE_TLS",
    "UV_SYSTEM_CERTS",
    // Rust, Java, Go
    "CARGO_HOME",
    "CARGO_BUILD_JOBS",
    "CARGO_HTTP_CAINFO",
    "CARGO_HTTP_PROXY",
    "RUSTUP_HOME",
    "RUSTUP_TOOLCHAIN",
    "JAVA_HOME",
    "GRADLE_USER_HOME",
    "GOPATH",
    "GOPROXY",
];
/// Nur für Claude Code: eigene Adresse, etwa ein Gateway im Firmennetz
const PASSED_TO_CLAUDE: &[&str] = &["ANTHROPIC_BASE_URL"];
/// So oft wird bei der Leerlauf-Prüfung nach geänderten Dateien gesehen
const FILE_CHECK: Duration = Duration::from_secs(10);

#[derive(Clone, Serialize, Deserialize)]
struct State {
    job_id: String,
    state: String,
    cli: String,
    model: Option<String>,
    timeout_sec: u64,
    idle_exit_sec: u64,
    started_at: f64,
    outcome: Option<String>,
    success: Option<bool>,
    exit_code: Option<i32>,
    error: Option<String>,
    changed_files_count: Option<usize>,
    duration_ms: Option<u64>,
    finished_at: Option<f64>,
    incidents: Option<Vec<Value>>,
    usage: Option<Usage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    output: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    stderr: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    changed_files: Option<Vec<String>>,
    /// Dateien, die das Modell mitbekommen hat (nur lesende Läufe im Haupt-Klon)
    #[serde(default)]
    context: Option<Value>,
    /// Commit, auf dem eine Prüfaufgabe im eigenen Ordner gelaufen ist
    #[serde(default)]
    check_commit: Option<String>,
    /// Die Prüfaufgabe hat Dateien oder HEAD in ihrem Ordner verändert
    #[serde(default)]
    check_dirty: bool,
    /// Nur für den Worker, nie Teil einer Antwort
    internal: Internal,
}

#[derive(Clone, Default, Serialize, Deserialize)]
struct Internal {
    cwd: PathBuf,
    /// Haupt-Klon, zu dem `cwd` gehört
    #[serde(default)]
    repo: PathBuf,
    /// Arbeitet in einem Repo oder Worktree, nicht in einem leeren Ordner
    in_repo: bool,
    /// Prüfaufgabe: `cwd` entsteht erst vor dem Start auf dem neuesten Stand dieses Zielbranches und verschwindet danach.
    #[serde(default)]
    checkout: Option<String>,
    /// Den Ordner der Prüfaufgabe hat dieser Job angelegt, also räumt er ihn auch weg.
    #[serde(default)]
    owns_checkout: bool,
    /// Freigegebene Prüfbefehle einer Prüfaufgabe
    #[serde(default)]
    commands: Vec<String>,
    writes: bool,
    head: String,
    /// Nummer der Hülle. Fassungen vor TW-856 kennen nur sie, auch nach einem Rücksprung.
    #[serde(default)]
    pid: Option<i32>,
    /// Hülle des Jobs. Steht hier, bevor sein Programm startet.
    #[serde(default)]
    wrapper: Option<procs::Exact>,
    model_token: String,
    cancelled: bool,
    /// Der Job wird gerade vorzeitig beendet. Stirbt der Worker dabei, setzt der nächste das fort.
    #[serde(default)]
    ending: Option<End>,
}

struct Job {
    dir: PathBuf,
    state: Mutex<State>,
    changed: Condvar,
    last_activity: Mutex<Instant>,
    provider: Mutex<ProviderState>,
    /// Beendet, aber das Ergebnis ließ sich nicht speichern
    unsaved: AtomicBool,
    /// Prozesse des Jobs lassen sich nicht beenden. Der Worker versucht es weiter.
    stuck: AtomicBool,
    /// Nach einem Neustart ist der Zustand noch nicht lesbar. Der Job kann laufen und belegt deshalb seinen Platz.
    unclear: bool,
}

/// Was der Vermittler vom Modellanbieter hört
pub enum Heard {
    Asked,
    Answering,
    Finished,
    Failed(String),
}

/// OpenCode wiederholt bei 429 und 5xx still und wartet auch auf ausbleibende Antworten. Ohne diese Angaben bliebe von
/// einem erschöpften Kontingent nur ein Zeitlimit übrig.
#[derive(Default)]
struct ProviderState {
    note: String,
    /// Erster und letzter Fehler einer Reihe ohne Erfolg dazwischen
    failing: Option<(Instant, Instant)>,
}

impl ProviderState {
    fn note(&mut self, heard: &Heard) {
        match heard {
            Heard::Asked if self.failing.is_none() => {
                self.note = "Noch keine Antwort auf die letzte Anfrage.".into();
            }
            Heard::Asked => {}
            Heard::Answering => {
                *self = Self { note: "Die letzte Antwort ist unvollständig.".into(), failing: None };
            }
            Heard::Finished => self.note.clear(),
            Heard::Failed(error) => {
                let now = Instant::now();
                self.failing = Some((self.failing.map_or(now, |(first, _)| first), now));
                self.note.clone_from(error);
            }
        }
    }
}

pub struct Jobs {
    dir: PathBuf,
    /// Laufende Jobs; beendete liegen nur auf der Platte
    running: Mutex<HashMap<String, Arc<Job>>>,
    /// Der Worker nimmt keine Jobs mehr an. Wechselt nur unter der Sperre von `running`: Ein Job ist entweder schon
    /// eingetragen und darf fertig werden, oder er wird abgelehnt.
    closing: AtomicBool,
    /// Die Frist für laufende Jobs ist um
    interrupted: AtomicBool,
    _lock: File,
}

/// Auftrag nach der Prüfung, bereit zum Start
struct Order {
    program: Vec<String>,
    environment: Vec<(&'static str, String)>,
    /// Abo-Anmeldung, nur für Claude Code
    login: Option<String>,
    prompt: String,
    attachments: Vec<Attachment>,
}

struct Attachment {
    id: String,
    path: PathBuf,
    data: Vec<u8>,
}

fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64()
}

fn valid_id(id: &str) -> bool {
    (8..=64).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

/// `None`, wenn es den Job nicht gibt. Ein Fehler heißt nicht, dass er nicht läuft. Mit `InvalidData` bleibt es dabei: Sein
/// Ordner ist da, der Zustand fehlt aber oder ist beschädigt.
fn load(dir: &Path) -> std::io::Result<Option<State>> {
    let damaged = || Err(std::io::Error::new(ErrorKind::InvalidData, DAMAGED));
    match procs::read_file(&dir.join("state.json")).map(|bytes| serde_json::from_slice::<State>(&bytes)) {
        Ok(Ok(state)) if dir.file_name() == Some(state.job_id.as_ref()) => Ok(Some(state)),
        Ok(_) => damaged(),
        Err(_) if fs::symlink_metadata(dir).is_err_and(|e| e.kind() == ErrorKind::NotFound) => Ok(None),
        Err(e) if matches!(e.kind(), ErrorKind::NotFound | ErrorKind::InvalidInput) => damaged(),
        Err(e) => Err(e),
    }
}

const DAMAGED: &str = "Der Zustand des Jobs fehlt oder ist beschädigt.";

fn read_state(dir: &Path) -> Option<State> {
    load(dir).ok().flatten()
}

impl Jobs {
    pub fn open(state_dir: &Path) -> Result<Self, String> {
        let name = state_dir.display();
        let unwritable = |e: std::io::Error| format!("Zustandsordner {name} {}", config::not_writable(&e));
        let dir = state_dir.join("jobs");
        procs::private_dir(&dir).and_then(|()| config::check_writable(&dir)).map_err(unwritable)?;
        let lock = File::create(state_dir.join("lock")).map_err(unwritable)?;
        lock.try_lock().map_err(|_| format!("Zustandsordner {name}: Ein anderer Worker nutzt ihn bereits."))?;
        Ok(Jobs {
            dir,
            running: Mutex::default(),
            closing: AtomicBool::default(),
            interrupted: AtomicBool::default(),
            _lock: lock,
        })
    }

    /// Auch übernommene Jobs zählen bis zum Abschluss der Aufräumarbeiten.
    pub fn active_count(&self) -> usize {
        locked(&self.running).len()
    }

    /// Lehnt ab jetzt neue Jobs ab und nennt die Zahl der laufenden.
    pub fn close(&self) -> usize {
        let running = locked(&self.running);
        self.closing.store(true, Ordering::SeqCst);
        running.len()
    }

    pub fn closing(&self) -> bool {
        self.closing.load(Ordering::SeqCst)
    }

    /// Beendet alle laufenden Jobs. Die Aufsicht jedes Jobs bemerkt es bei ihrer nächsten Prüfung.
    pub fn interrupt(&self) {
        self.interrupted.store(true, Ordering::SeqCst);
    }

    /// Wartet, bis kein Job mehr läuft und alle Ergebnisse gespeichert sind, soweit das möglich ist.
    pub async fn all_stored(&self) {
        while !locked(&self.running).values().all(|job| job.unclear || job.unsaved.load(Ordering::SeqCst)) {
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    }

    /// Letzter Versuch für Ergebnisse, die sich beim Ende des Jobs nicht speichern ließen
    pub fn store_rest(&self) {
        for job in locked(&self.running).values().filter(|job| job.unsaved.load(Ordering::SeqCst)) {
            let state = locked(&job.state);
            if let Err(error) = job.save(&state) {
                eprintln!("Job {}: Ergebnis geht verloren: {error}", state.job_id);
            }
        }
    }

    pub fn uses_worktree(&self, path: &Path) -> bool {
        locked(&self.running).values().any(|job| job.unclear || locked(&job.state).internal.cwd == path)
    }

    /// Modell des laufenden Jobs, dem dieses Zugangstoken gehört
    pub fn model_for(&self, token: &str) -> Option<String> {
        let running = locked(&self.running);
        running.values().find_map(|job| {
            let state = locked(&job.state);
            (state.state == "RUNNING" && !token.is_empty() && state.internal.model_token == token)
                .then(|| state.model.clone())?
        })
    }

    pub fn note_provider(&self, token: &str, heard: Heard) {
        for job in locked(&self.running).values() {
            if locked(&job.state).internal.model_token == token {
                locked(&job.provider).note(&heard);
            }
        }
    }

    fn remove_old(&self) {
        for entry in fs::read_dir(&self.dir).into_iter().flatten().flatten() {
            let finished = read_state(&entry.path()).and_then(|state| state.finished_at);
            if finished.is_some_and(|at| now() - at > KEEP_SECONDS) {
                remove_tree(&entry.path());
            }
        }
    }
}

impl State {
    fn new(job_id: &str, cli: &str) -> Self {
        Self {
            job_id: job_id.into(),
            state: "RUNNING".into(),
            cli: cli.into(),
            model: None,
            timeout_sec: 0,
            idle_exit_sec: 0,
            started_at: now(),
            outcome: None,
            success: None,
            exit_code: None,
            error: None,
            changed_files_count: None,
            duration_ms: None,
            finished_at: None,
            incidents: None,
            usage: None,
            output: None,
            stderr: None,
            changed_files: None,
            context: None,
            check_commit: None,
            check_dirty: false,
            internal: Internal::default(),
        }
    }
}

impl Job {
    fn new(dir: PathBuf, state: State, unclear: bool) -> Arc<Self> {
        Arc::new(Self {
            dir,
            state: Mutex::new(state),
            changed: Condvar::new(),
            last_activity: Mutex::new(Instant::now()),
            provider: Mutex::default(),
            unsaved: AtomicBool::default(),
            stuck: AtomicBool::default(),
            unclear,
        })
    }

    fn with_provider_note(&self, message: String) -> String {
        match locked(&self.provider).note.as_str() {
            "" => message,
            note => format!("{message} Modellanbieter: {note}"),
        }
    }

    fn save(&self, state: &State) -> std::io::Result<()> {
        procs::replace_file(&self.dir.join("state.json"), &serde_json::to_vec(state)?)
    }

    fn view(&self) -> Reply {
        if self.unclear {
            return fail(500, "Zustand des Jobs nicht lesbar. Der Worker versucht es weiter.");
        }
        let state = locked(&self.state).clone();
        let running = state.state == "RUNNING";
        let (started, cli) = (state.started_at, state.cli.clone());
        let mut view = public(state);
        if running {
            view["elapsed_sec"] = ((now() - started).max(0.0) as u64).into();
            view["idle_sec"] = locked(&self.last_activity).elapsed().as_secs().into();
            view["output_tail"] = tail(&self.output_so_far(&cli), 2000).into();
        }
        (200, view)
    }

    fn output_so_far(&self, cli: &str) -> String {
        let mut bytes = Vec::new();
        let _ = procs::open_file(&self.dir.join("out")).and_then(|mut file| {
            let start = file.metadata()?.len().saturating_sub(256 << 10);
            file.seek(SeekFrom::Start(start))?;
            file.read_to_end(&mut bytes)
        });
        let text = String::from_utf8_lossy(&bytes).into_owned();
        if cli == "verify" { text } else { transcript(cli, text.lines().map(String::from)).progress }
    }
}

fn transcript(cli: &str, lines: impl Iterator<Item = String>) -> Transcript {
    if cli == "claude" { claude::transcript(lines) } else { agent::transcript(lines) }
}

fn public(state: State) -> Value {
    let mut view = json!(state);
    if let Some(fields) = view.as_object_mut() {
        fields.remove("internal");
    }
    view
}

fn find(app: &App, id: &str) -> Option<Reply> {
    if !valid_id(id) {
        return None;
    }
    let running = locked(&app.jobs.running);
    if let Some(job) = running.get(id).cloned() {
        drop(running);
        return Some(job.view());
    }
    // Noch unter der Sperre: Sonst sähe die Abfrage einen Ordner, in dem gerade erst ein Zustand entsteht.
    match load(&app.jobs.dir.join(id)) {
        Ok(state) => state.map(|state| (200, public(state))),
        Err(error) => Some(fail(500, format!("Zustand des Jobs nicht lesbar: {error}"))),
    }
}

pub fn get(app: &App, id: &str) -> Reply {
    find(app, id).unwrap_or_else(|| fail(404, "Unbekannter Job."))
}

pub fn cancel(app: &App, id: &str) -> Reply {
    let job = locked(&app.jobs.running).get(id).cloned();
    let Some(job) = job.filter(|job| !job.unclear) else { return get(app, id) };
    let mut state = locked(&job.state);
    state.internal.cancelled = true;
    if let Err(error) = job.save(&state) {
        eprintln!("Job {id}: Abbruch nicht gespeichert: {error}");
    }
    job.changed.notify_all();
    while state.state == "RUNNING" {
        if job.stuck.load(Ordering::SeqCst) {
            let (status, mut body) = fail(503, STOPPING);
            body["code"] = json!("JOB_STOPPING");
            return (status, body);
        }
        state = job.changed.wait(state).unwrap_or_else(PoisonError::into_inner);
    }
    drop(state);
    job.view()
}

const STOPPING: &str = "Prozesse des Jobs lassen sich noch nicht beenden. Der Worker versucht es weiter.";
const ONE_JOB: &str =
    "Der Worker führt gerade einen anderen Job aus. Mit Abo-Anmeldung läuft nur einer zur selben Zeit.";
const CLOSING: &str = "Der Worker wird beendet und nimmt keine neuen Jobs mehr an.";

fn busy_reply(message: &str) -> Reply {
    let (status, mut body) = fail(409, message);
    body["code"] = json!("WORKER_BUSY");
    (status, body)
}

#[test]
fn busy_reply_has_machine_readable_code() {
    for message in [ONE_JOB, CLOSING] {
        let (status, body) = busy_reply(message);
        assert_eq!(status, 409);
        assert_eq!(body["code"], "WORKER_BUSY");
        assert_eq!((&body["error"], &body["message"]), (&json!(message), &json!(message)));
    }
}

pub fn start(app: &Arc<App>, body: &Value) -> Reply {
    let accepted = |(status, view): Reply| (if status == 200 { 202 } else { status }, view);
    let id = match body.get("job_id") {
        None | Some(Value::Null) => procs::random().unwrap_or_default(),
        Some(id) => id.as_str().unwrap_or_default().to_string(),
    };
    if !valid_id(&id) {
        return fail(400, "Ungültige job_id.");
    }
    if let Some(existing) = find(app, &id) {
        return accepted(existing);
    }
    let dir = app.jobs.dir.join(&id);
    let (state, order) = match check(app, body, &id, &dir) {
        Ok(checked) => checked,
        Err(message) => return fail(400, message),
    };
    // Zwischen Prüfung und Eintragen des Jobs kann ein Merge den Worktree entfernt haben.
    let repo_lock = state.internal.in_repo.then(|| app.git.lock(&state.internal.repo));
    let _guard = repo_lock.as_ref().map(|lock| locked(lock));
    if state.internal.in_repo && state.internal.checkout.is_none() && !state.internal.cwd.is_dir() {
        return fail(409, "Arbeitsordner wurde inzwischen entfernt.");
    }
    let job = Job::new(dir, state, false);
    {
        // Prüfen und Anlegen unter einer Sperre: Dieselbe job_id startet nie zweimal.
        let mut running = locked(&app.jobs.running);
        if running.contains_key(&id) || !matches!(load(&job.dir), Ok(None)) {
            drop(running);
            return accepted(get(app, &id));
        }
        if app.jobs.closing() {
            return busy_reply(CLOSING);
        }
        if app.one_job() && !running.is_empty() {
            return busy_reply(ONE_JOB);
        }
        if let Err(error) = procs::private_dir(&job.dir).and_then(|()| job.save(&locked(&job.state))) {
            remove_tree(&job.dir); // Ein Ordner ohne Zustand gälte als beschädigter Job.
            return fail(500, format!("Job nicht anlegbar: {error}"));
        }
        running.insert(id, job.clone());
    }
    let (app, runner) = (app.clone(), job.clone());
    thread::spawn(move || guarded(&app, &runner, || launch(&app, &runner, order)));
    accepted(job.view())
}

/// Ein unerwarteter Fehler darf keinen Job für immer auf RUNNING lassen.
fn guarded(app: &App, job: &Job, work: impl FnOnce()) {
    if std::panic::catch_unwind(std::panic::AssertUnwindSafe(work)).is_err() {
        let end = End::new("ERROR", "Interner Fehler, siehe Protokoll des Workers.");
        stop_early(app, job, &end);
        finish(app, job, end, None);
    }
}

/// Merkt sich den Ausgang und beendet dann alles, was vom Job läuft.
fn stop_early(app: &App, job: &Job, end: &End) {
    {
        let mut state = locked(&job.state);
        state.internal.ending = Some(end.clone());
        if let Err(error) = job.save(&state) {
            eprintln!("Job {}: Ausgang nicht vorab gespeichert: {error}", state.job_id);
        }
    }
    stop(app, job);
}

/// Kehrt erst zurück, wenn vom Job nichts mehr läuft. Bis dahin bleibt er RUNNING, der Worker sonst aber erreichbar.
fn stop(app: &App, job: &Job) {
    let (id, session) = {
        let state = locked(&job.state);
        (state.job_id.clone(), state.internal.wrapper)
    };
    while !procs::stop_job(Scope { job_id: &id, session, alone: app.one_job() }, app.config.kill_grace) {
        let guard = locked(&job.state);
        if !job.stuck.swap(true, Ordering::SeqCst) {
            eprintln!("Warnung: Prozesse von Job {id} lassen sich nicht beenden. Der Worker versucht es weiter.");
            job.changed.notify_all();
        }
        drop(guard);
        thread::sleep(app.config.poll);
    }
}

fn number(body: &Value, key: &str, default: i64) -> i64 {
    body[key].as_i64().unwrap_or(default)
}

fn check(app: &App, body: &Value, id: &str, dir: &Path) -> Result<(State, Order), String> {
    let cli = text(body, "cli");
    let cwd = text(body, "cwd");
    let mut internal = Internal::default();
    let mut in_worktree = false;
    if cwd.is_empty() {
        internal.cwd = dir.join("leer");
    } else {
        let repo = git::repo(&app.config, text(body, "repo_path"))?;
        internal.cwd = Path::new(cwd).canonicalize().map_err(|_| format!("cwd nicht vorhanden: {cwd}"))?;
        internal.in_repo = true;
        in_worktree = git::is_worktree_of(&repo, &internal.cwd);
        if internal.cwd != repo && !in_worktree {
            return Err("cwd ist weder das Repo noch einer seiner Worktrees.".into());
        }
        // Vor dem Lauf merken, damit eine Änderung danach auffällt. Unbestätigte Adressen lehnt erst der Netzzugriff ab.
        let _ = origin::address(app, &repo);
        if body["check_checkout"] == true && body["read_only"] != false && cli != "verify" && internal.cwd == repo {
            internal.cwd = git::checkout_path(&repo, id);
            internal.checkout = Some(text(body, "base_branch").into());
            internal.commands = agent::check_commands(&body["check_allowed_commands"])?;
        }
        internal.repo = repo;
    }
    let mut named = String::new();
    let mut report = None;
    let mut room = usize::MAX;
    if cli != "verify" && internal.in_repo && !in_worktree && internal.checkout.is_none() {
        let limit = context::limit(body);
        let (files, sent) = context::collect(&internal.cwd, text(body, "prompt"), &body["context_files"], limit)?;
        room = context::room_for_notes(&sent, limit);
        (named, report) = (files, Some(sent));
    } else if body["context_files"].as_array().is_some_and(|files| !files.is_empty()) {
        return Err("context_files braucht das Repository als Arbeitsverzeichnis.".into());
    }
    let mut model = None;
    let mut order = match cli {
        "verify" => {
            let program = verify_program(body)?;
            if !in_worktree {
                return Err("Prüfläufe brauchen den Worktree eines Tasks.".into());
            }
            Order { program, environment: Vec::new(), login: None, prompt: String::new(), attachments: Vec::new() }
        }
        "opencode" => {
            internal.writes = in_worktree && body["read_only"] == false;
            internal.model_token = procs::random()?;
            let chosen = agent::choose_model(&app.config, text(body, "model"))?;
            let order = agent_order(app, body, dir, &chosen, &internal)?;
            model = Some(chosen);
            order
        }
        "claude" => {
            internal.writes = in_worktree && body["read_only"] == false;
            model = Some(text(body, "model").to_string()).filter(|name| !name.is_empty());
            agent_order(app, body, dir, "", &internal)?
        }
        _ => return Err(format!("Der Agent „{cli}“ wird von diesem Worker nicht unterstützt.")),
    };
    if cli == "claude" && internal.checkout.is_none() {
        let notes = claude::repo_notes(&internal.cwd, room);
        order.prompt.insert_str(0, &notes);
        if let Some(report) = &mut report {
            context::report_notes(report, notes.len());
        }
    }
    if !named.is_empty() {
        order.prompt = format!("{}\n\n{named}", order.prompt);
    }
    let state = State {
        model,
        timeout_sec: number(body, "timeout_sec", 180).clamp(10, 14_400).cast_unsigned(),
        idle_exit_sec: number(body, "idle_exit_sec", 0).clamp(0, 3_600).cast_unsigned(),
        context: report,
        internal,
        ..State::new(id, cli)
    };
    Ok((state, order))
}

fn verify_program(body: &Value) -> Result<Vec<String>, String> {
    let commands = body["commands"].as_array().filter(|list| (1..=20).contains(&list.len()));
    let commands = commands.ok_or("commands muss 1 bis 20 Befehle enthalten.")?;
    let mut program: Vec<String> = ["sh", "-c", include_str!("verify.sh"), "verify"].map(String::from).into();
    for command in commands {
        let command = command.as_str().unwrap_or_default();
        if command.trim().is_empty() || command.chars().count() > 500 || command.contains(['\r', '\n', '\0']) {
            return Err("Ein Befehl ist leer, zu lang oder mehrzeilig.".into());
        }
        program.push(command.into());
    }
    Ok(program)
}

fn agent_order(app: &App, body: &Value, dir: &Path, model: &str, internal: &Internal) -> Result<Order, String> {
    let for_claude = text(body, "cli") == "claude";
    if for_claude {
        let problem = claude::problem(&app.config, app.claude.is_some());
        if !problem.is_empty() {
            return Err(problem.into());
        }
    } else if app.opencode.is_none() {
        return Err("OpenCode ist auf diesem Worker nicht installiert oder startet nicht.".into());
    }
    let mut prompt = text(body, "prompt").to_string();
    if prompt.is_empty() {
        return Err("prompt fehlt.".into());
    }
    let effort = text(body, "reasoning_effort");
    if !["", "minimal", "low", "medium", "high", "xhigh"].contains(&effort) {
        return Err("Ungültiger reasoning_effort.".into());
    }
    let attachments = attachments(body, &dir.join("anhang"));
    if !attachments.is_empty() {
        for item in attachments.iter().filter(|item| !item.id.is_empty()) {
            let link = format!("/api/v1/tasks/attachments/{}/file", item.id);
            prompt = prompt.replace(&link, &item.path.to_string_lossy());
        }
        prompt.push_str("\n\nAngehängte Dateien:");
        for item in &attachments {
            prompt.push_str(&format!("\n- {} ({} Byte)", item.path.display(), item.data.len()));
        }
        prompt.push('\n');
    }
    let folder = |name: &str| dir.join(name).to_string_lossy().into_owned();
    let folders = [folder("tmp"), folder("anhang")];
    let limits = Limits {
        read_only: !internal.writes,
        guard: &body["command_guard"],
        folders: &folders,
        commands: &internal.commands,
    };
    if for_claude {
        let choice = claude::Choice { model: text(body, "model"), fallback: text(body, "fallback_model"), effort };
        if [choice.model, choice.fallback].iter().any(|name| !name.is_empty() && !providers::valid_model(name)) {
            return Err("Ungültiger Modellname.".into());
        }
        return Ok(Order {
            program: claude::arguments(&app.config, &choice, &limits),
            environment: claude::environment(&folder("agent")),
            login: app.config.claude_token.clone(),
            prompt,
            attachments,
        });
    }
    let settings = agent::settings(&app.config, model, &internal.model_token, &limits);
    Ok(Order {
        program: agent::arguments(&app.config, model, effort),
        environment: agent::environment(&settings, &folder("agent")),
        login: None,
        prompt,
        attachments,
    })
}

/// Ungültige oder zu große Anhänge werden ausgelassen.
fn attachments(body: &Value, dir: &Path) -> Vec<Attachment> {
    let mut result: Vec<Attachment> = Vec::new();
    let mut total = 0;
    for item in body["attachments"].as_array().into_iter().flatten().take(MAX_ATTACHMENTS) {
        let encoded = text(item, "data_b64");
        if encoded.len() / 4 * 3 > MAX_ATTACHMENT + 3 {
            continue;
        }
        let Ok(data) = base64::engine::general_purpose::STANDARD.decode(encoded) else { continue };
        total += data.len();
        if data.is_empty() || data.len() > MAX_ATTACHMENT || total > MAX_ATTACHMENTS_TOTAL {
            continue;
        }
        let name = text(item, "filename").rsplit(['/', '\\']).next().unwrap_or_default();
        let safe = |c: char| if c.is_alphanumeric() || ".-_".contains(c) { c } else { '_' };
        let name: String = name.chars().take(80).map(safe).collect();
        let path = dir.join(format!("{:02}-{name}", result.len() + 1));
        result.push(Attachment { id: text(item, "id").into(), path, data });
    }
    result
}

/// Der Ordner einer Prüfaufgabe entsteht erst hier, denn das Holen kann dauern und die Anfrage wäre so lange offen.
fn prepare_checkout(app: &App, job: &Job, order: &mut Order) -> Result<(), End> {
    let state = locked(&job.state).clone();
    let Some(base) = &state.internal.checkout else { return Ok(()) };
    let created = || {
        let mut state = locked(&job.state);
        state.internal.owns_checkout = true;
        job.save(&state).map_err(|e| e.to_string())
    };
    let commit = worktree::add_checkout(app, &state.internal.repo, &state.internal.cwd, base, created)
        .map_err(|error| End::new("ERROR", format!("Die Prüfaufgabe bekam nicht den neuesten Stand: {error}")))?;
    if state.cli == "claude" {
        order.prompt.insert_str(0, &claude::repo_notes(&state.internal.cwd, usize::MAX));
    }
    locked(&job.state).check_commit = Some(commit);
    Ok(())
}

/// Hält fest, was eine Prüfaufgabe verändert hat, und entfernt ihren Ordner.
fn close_checkout(app: &App, state: &mut State) -> Result<Vec<String>, String> {
    let cwd = state.internal.cwd.clone();
    let mut files = Vec::new();
    let mut audited = Ok(());
    if let Some(commit) = state.check_commit.as_ref().filter(|_| cwd.is_dir()) {
        audited = git::audit(&cwd);
        let moved = audited.is_ok() && git::line(&cwd, &["rev-parse", "HEAD"]) != *commit;
        files = if audited.is_ok() { git::uncommitted(&cwd) } else { Vec::new() };
        state.check_dirty = moved || !files.is_empty();
        if state.check_dirty {
            let what = if moved { "den Commit gewechselt" } else { "Dateien verändert" };
            let listed = files.iter().take(20).cloned().collect::<Vec<_>>().join(", ");
            state.incidents.get_or_insert_default().push(json!({
                "kind": "CHECK_REPO_MODIFIED", "rule": "check-repo-dirty", "tool": "git", "command": listed, "at": now(),
                "reason": format!("Die Prüfaufgabe hat in ihrem Ordner {what}."),
            }));
        }
    }
    if state.internal.owns_checkout {
        worktree::remove_checkout(app, &state.internal.repo, &cwd, remove_tree);
    }
    audited.map(|()| files)
}

fn launch(app: &App, job: &Job, mut order: Order) {
    match prepare_checkout(app, job, &mut order).and_then(|()| spawn(app, job, &order)) {
        Ok(child) => supervise(app, job, Some(child)),
        Err(end) => finish(app, job, end, None),
    }
}

/// Startet das Programm des Jobs oder nennt den Ausgang, wenn es nicht dazu kommt.
fn spawn(app: &App, job: &Job, order: &Order) -> Result<Child, End> {
    let error = |e: std::io::Error| End::new("ERROR", format!("Start nicht möglich: {e}"));
    let (id, cwd, in_repo, for_claude) = {
        let state = locked(&job.state);
        (state.job_id.clone(), state.internal.cwd.clone(), state.internal.in_repo, state.cli == "claude")
    };
    for folder in ["tmp", "anhang", "agent/home"] {
        procs::private_dir(&job.dir.join(folder)).map_err(error)?;
    }
    procs::private_dir(&cwd).map_err(error)?;
    for item in &order.attachments {
        procs::replace_file(&item.path, &item.data).map_err(error)?;
    }
    procs::replace_file(&job.dir.join("prompt"), order.prompt.as_bytes()).map_err(error)?;
    let head = if in_repo { git::line(&cwd, &["rev-parse", "HEAD"]) } else { String::new() };

    let mut command = Command::new(std::env::current_exe().map_err(error)?);
    command.arg(procs::JOB_COMMAND).arg(&job.dir).args(&order.program);
    command.current_dir(&cwd).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    // Leer beginnen: Was sonst noch in der Umgebung des Workers steht, etwa im selben Secret, geht keinen Job etwas an.
    command.env_clear();
    let extra = if for_claude { PASSED_TO_CLAUDE } else { &[] };
    let passed = PASSED_ON.iter().chain(extra).filter_map(|name| Some((name, std::env::var_os(name)?)));
    let secret = |name: &str| app.config.providers.iter().any(|p| p.key_env.as_deref() == Some(name));
    command.envs(passed.filter(|(name, _)| !secret(name)));
    if let Some(login) = &order.login {
        command.env("CLAUDE_CODE_OAUTH_TOKEN", login);
    }
    command.env("GIT_TERMINAL_PROMPT", "0");
    // Caches (pip, uv, npm …) gehören zum Job und verschwinden mit ihm.
    let temp = job.dir.join("tmp");
    command.envs(["TMPDIR", "TMP", "TEMP"].map(|name| (name, &temp)));
    command.env("XDG_CACHE_HOME", temp.join("cache")).env("npm_config_cache", temp.join("cache/npm"));
    command.envs(order.environment.iter().map(|(name, value)| (name, value)));

    if app.one_job() {
        // Was auch immer zwischen den Jobs entstanden ist: Die Anmeldung gibt es erst, wenn nichts Fremdes mehr läuft.
        if !procs::stop_job(Scope { job_id: &id, session: None, alone: true }, Duration::ZERO) {
            return Err(End::new("ERROR", "Start nicht möglich: Ein fremder Prozess lässt sich nicht beenden."));
        }
    }
    // Start und Vermerk unter einer Sperre, damit ein Abbruch nie dazwischen gerät.
    let mut state = locked(&job.state);
    if let Some(end) = stopped(app, &state) {
        return Err(end);
    }
    let (mut child, wrapper) = procs::spawn_job(&mut command, &id).map_err(error)?;
    (state.internal.pid, state.internal.wrapper) = (Some(wrapper.pid), Some(wrapper));
    state.internal.head = head;
    if let Err(problem) = job.save(&state) {
        (state.internal.pid, state.internal.wrapper) = (None, None);
        procs::discard(child);
        return Err(error(problem));
    }
    // Erst jetzt startet das Programm: Was läuft, findet auch der nächste Worker wieder.
    procs::release(&mut child);
    Ok(child)
}

#[derive(Clone, Serialize, Deserialize)]
struct End {
    outcome: String,
    code: Option<i32>,
    error: String,
}

impl End {
    fn new(outcome: &str, error: impl Into<String>) -> Self {
        Self { outcome: outcome.into(), code: None, error: error.into() }
    }
}

/// Ausgang eines Jobs, der vorzeitig enden soll
fn stopped(app: &App, state: &State) -> Option<End> {
    let (outcome, error) = if state.internal.cancelled {
        ("CANCELLED", "Abgebrochen.")
    } else if app.jobs.interrupted.load(Ordering::SeqCst) {
        ("INTERRUPTED", "Der Worker wurde beendet, bevor der Lauf fertig war.")
    } else {
        return None;
    };
    Some(End::new(outcome, error))
}

fn exit_code(job: &Job) -> Option<i32> {
    String::from_utf8(procs::read_file(&job.dir.join("exit")).ok()?).ok()?.trim().parse().ok()
}

/// Einzige Stelle, an der ein neu gestarteter Worker einen Job übernimmt. Was läuft, erkennt er allein an der gemerkten
/// Hülle. Fehlt sie im Zustand, ist das Programm nie gestartet. Fassungen vor TW-856 merkten sich nur ihre Nummer.
fn adopt(app: &App, job: &Job) {
    let (id, noted, number) = {
        let state = locked(&job.state);
        (state.job_id.clone(), state.internal.wrapper, state.internal.pid)
    };
    let wrapper = loop {
        let found = match (noted, number) {
            (Some(noted), _) => procs::still_there(noted),
            (None, Some(number)) => procs::find_wrappers(&app.jobs.dir)
                .map(|found| found.get(&id).copied().filter(|found| found.pid == number)),
            (None, None) => Ok(None),
        };
        match found {
            Ok(found) => break found,
            Err(_) => thread::sleep(app.config.poll),
        }
    };
    {
        let mut state = locked(&job.state);
        (state.internal.pid, state.internal.wrapper) = (wrapper.map(|wrapper| wrapper.pid), wrapper);
        if noted.is_none()
            && wrapper.is_some()
            && let Err(error) = job.save(&state)
        {
            eprintln!("Job {}: Hülle nicht nachgetragen: {error}", state.job_id);
        }
        // Einen Job, den schon der vorige Worker beenden wollte, nicht erst weiterlaufen lassen.
        let ending = state.internal.cancelled || state.internal.ending.is_some();
        if let Some(wrapper) = wrapper.filter(|_| !ending) {
            procs::wake_wrapper(wrapper);
        }
    }
    supervise(app, job, None);
}

/// Starb der vorige Worker schon beim Anlegen dieses Ordners?
fn never_started(dir: &Path) -> bool {
    let missing = |name: &str| fs::symlink_metadata(dir.join(name)).is_err();
    fs::symlink_metadata(dir).is_ok_and(|meta| meta.is_dir()) && missing("state.json") && missing("prompt")
}

/// Die Hülle in `child` räumt erst `finish` ab. Bis dahin bleibt ihre Prozessnummer und damit die der Sitzung vergeben.
fn supervise(app: &App, job: &Job, child: Option<Child>) {
    let state = locked(&job.state).clone();
    let end = state.internal.ending.clone().unwrap_or_else(|| watch(app, job, &state));
    match end.code {
        None => stop_early(app, job, &end),
        Some(_) => stop(app, job),
    }
    finish(app, job, end, child);
}

const LOST: &str = "Der Lauf ging verloren, etwa durch einen Neustart des Rechners oder eine volle Platte.";

/// Wartet, bis der Job endet oder enden soll.
fn watch(app: &App, job: &Job, state: &State) -> End {
    let session = state.internal.wrapper;
    let scope = Scope { job_id: &state.job_id, session, alone: app.one_job() };
    let idle_limit = Duration::from_secs(state.idle_exit_sec);
    let mut activity = None;
    let mut files = 0;
    let mut files_checked: Option<Instant> = None;
    let mut temp_checked = Instant::now();
    loop {
        if let Some(code) = exit_code(job) {
            return End { code: Some(code), ..End::new(if code == 0 { "OK" } else { "ERROR" }, "") };
        }
        if let Some(end) = stopped(app, &locked(&job.state)) {
            return end;
        }
        let Ok(processes) = procs::of_job(scope) else {
            thread::sleep(app.config.poll);
            continue;
        };
        if session.is_none_or(|wrapper| !processes.pids.contains(&wrapper.pid)) {
            // Zwischen der ersten Abfrage und dieser kann der Lauf regulär geendet haben.
            if exit_code(job).is_some() {
                continue;
            }
            return End::new("INTERRUPTED", LOST);
        }
        if now() - state.started_at > state.timeout_sec as f64 {
            let error = job.with_provider_note(format!("Zeitlimit von {} s erreicht.", state.timeout_sec));
            return End::new("TIMEOUT", error);
        }
        let failing = locked(&job.provider).failing.map_or(Duration::ZERO, |(first, last)| last - first);
        if failing > app.config.provider_retry {
            let error = format!("Abgebrochen: Der Modellanbieter lehnt seit {} s alle Anfragen ab.", failing.as_secs());
            return End::new("ERROR", job.with_provider_note(error));
        }
        let limit = app.config.job_tmp_mb;
        if limit > 0 && temp_checked.elapsed() >= app.config.poll * 10 {
            if disk_usage(&job.dir.join("tmp")) > limit << 20 {
                let error = format!("Beendet: Der temporäre Ordner des Jobs ist größer als {limit} MB.");
                return End::new("ERROR", error);
            }
            temp_checked = Instant::now();
        }
        if !idle_limit.is_zero() && files_checked.is_none_or(|at| at.elapsed() >= FILE_CHECK) {
            files = if state.internal.in_repo { files_signature(&state.internal.cwd) } else { 0 };
            files_checked = Some(Instant::now());
        }
        let size = |name: &str| fs::symlink_metadata(job.dir.join(name)).map_or(0, |m| m.len());
        let current = Some((size("out"), size("err"), processes.cpu_ticks, files));
        let mut last = locked(&job.last_activity);
        if activity != current {
            activity = current;
            *last = Instant::now();
        } else if !idle_limit.is_zero() && last.elapsed() > idle_limit {
            let error = job.with_provider_note(format!("Nach {} s ohne Aktivität beendet.", state.idle_exit_sec));
            return End::new("HUNG", error);
        }
        drop(last);
        let guard = locked(&job.state);
        if !guard.internal.cancelled {
            let _ = job.changed.wait_timeout(guard, app.config.poll);
        }
    }
}

/// Ändert sich, sobald sich eine offene Datei im Worktree ändert
fn files_signature(cwd: &Path) -> u64 {
    let mut hasher = DefaultHasher::new();
    if git::audit(cwd).is_err() {
        return 0;
    }
    for file in git::uncommitted(cwd) {
        let meta = fs::symlink_metadata(cwd.join(&file));
        (file, meta.map(|m| (m.len(), m.mtime(), m.mtime_nsec())).ok()).hash(&mut hasher);
    }
    hasher.finish()
}

/// Löscht einen Ordner samt Inhalt, auch wenn der Job Unterordner schreibgeschützt hat (etwa der Modul-Cache von Go).
fn remove_tree(path: &Path) {
    fn unlock(path: &Path) {
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o700));
        for entry in fs::read_dir(path).into_iter().flatten().flatten() {
            if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                unlock(&entry.path());
            }
        }
    }
    if fs::symlink_metadata(path).is_ok_and(|meta| meta.is_dir()) && fs::remove_dir_all(path).is_err() {
        unlock(path);
        if let Err(error) = fs::remove_dir_all(path) {
            eprintln!("{} nicht gelöscht: {error}", path.display());
        }
    }
}

/// Belegter Platz eines Ordners in Byte
fn disk_usage(path: &Path) -> u64 {
    let size = |entry: fs::DirEntry| match entry.metadata() {
        Ok(meta) if meta.is_dir() => disk_usage(&entry.path()),
        Ok(meta) => meta.blocks() * 512,
        Err(_) => 0,
    };
    fs::read_dir(path).into_iter().flatten().flatten().map(size).sum()
}

/// Vom beendeten Job bleibt nur das Ergebnis.
fn remove_work(dir: &Path) {
    for name in ["tmp", "anhang", "leer", "agent"] {
        remove_tree(&dir.join(name));
    }
    for name in ["prompt", "out", "err", "exit"] {
        let _ = fs::remove_file(dir.join(name));
    }
}

/// Ein Absturz kann Arbeitsordner beendeter Jobs und Zwischenstände des Secret-Scans hinterlassen.
fn remove_leftovers(app: &App) {
    for entry in fs::read_dir(&app.config.state_dir).into_iter().flatten().flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with("scan-") {
            remove_tree(&entry.path());
        } else if name.starts_with("index-") {
            let _ = fs::remove_file(entry.path());
        }
    }
    for entry in fs::read_dir(&app.jobs.dir).into_iter().flatten().flatten() {
        if read_state(&entry.path()).is_some_and(|state| state.state == "DONE") {
            remove_work(&entry.path());
        }
    }
}

fn read_text(path: PathBuf) -> String {
    procs::read_file(&path).map(|bytes| String::from_utf8_lossy(&bytes).into_owned()).unwrap_or_default()
}

fn finish(app: &App, job: &Job, mut end: End, child: Option<Child>) {
    if let Some(child) = child {
        procs::collect_wrapper(child);
    }
    let mut state = locked(&job.state).clone();
    let (output, mut error) = if state.cli == "verify" {
        let failed = if end.outcome == "ERROR" { "Ein Prüfbefehl ist fehlgeschlagen." } else { "" };
        (read_text(job.dir.join("out")), failed.to_string())
    } else {
        let out = procs::open_file(&job.dir.join("out")).and_then(|file| Ok((file.metadata()?.mtime(), file)));
        let written = out.as_ref().ok().map(|(at, _)| *at);
        let lines = out.map(|(_, file)| BufReader::new(file).lines().map_while(Result::ok));
        let transcript = lines.map(|lines| transcript(&state.cli, lines)).unwrap_or_default();
        // Letzte Ausgabe statt jetzt: Nach einem Neustart des Workers kann der Lauf länger zurückliegen.
        if let Some(at) = written {
            app.quota.note(&transcript.limits, at);
        }
        state.incidents = Some(transcript.incidents);
        state.usage = transcript.usage;
        state.model = transcript.model.or(state.model);
        if matches!(end.outcome.as_str(), "TIMEOUT" | "HUNG") && !transcript.retrying.is_empty() {
            end.error.push_str(&format!(" Modellanbieter: {}", transcript.retrying));
        }
        (transcript.text, transcript.error)
    };
    let stderr = tail(read_text(job.dir.join("err")).trim(), 4000).to_string();
    if !end.error.is_empty() {
        error = end.error;
    } else if error.is_empty() && end.code != Some(0) {
        error = if stderr.is_empty() { "Der Agent endete mit einem Fehler.".into() } else { stderr.clone() };
    } else if error.is_empty() && output.trim().is_empty() {
        error = "Der Agent hat keine Antwort geliefert.".into();
    }
    let mut success = end.outcome == "OK" && end.code == Some(0) && !output.trim().is_empty();
    let checked = if state.internal.checkout.is_some() { close_checkout(app, &mut state) } else { Ok(Vec::new()) };
    let audited = if state.internal.writes { git::audit(&state.internal.cwd) } else { Ok(()) };
    let writes = state.internal.writes && audited.is_ok();
    let untouched = if state.internal.in_repo { origin::unchanged(app, &state.internal.repo) } else { Ok(()) };
    let (changed, checked) = checked.map_or_else(|error| (Vec::new(), Err(error)), |files| (files, Ok(())));
    if let Err(message) = audited.and(checked).and(untouched) {
        (success, error) = (false, message);
    }
    let mut files = if writes { git::uncommitted(&state.internal.cwd) } else { changed };
    if writes && !state.internal.head.is_empty() {
        let range = ["diff", "--name-only", "-z", "--no-renames", &state.internal.head, "HEAD"];
        files.extend(git::entries(&git::git(&state.internal.cwd, &range).out));
        files.sort();
        files.dedup();
    }
    state.changed_files_count = Some(files.len());
    files.truncate(MAX_FILES);
    state.changed_files = Some(files);
    state.output = Some(tail(&output, MAX_OUTPUT).into());
    state.stderr = Some(stderr);
    state.outcome = Some(end.outcome);
    state.exit_code = end.code;
    state.success = Some(success);
    state.error = (!success && !error.is_empty()).then_some(error);
    state.finished_at = Some(now());
    state.duration_ms = Some(((now() - state.started_at).max(0.0) * 1000.0) as u64);
    state.state = "DONE".into();
    state.internal.model_token.clear();
    state.internal.ending = None;

    let id = state.job_id.clone();
    // Unter einer Sperre, sonst könnte ein gleichzeitiger Abbruch das Ergebnis mit dem alten Zustand überschreiben.
    let mut current = locked(&job.state);
    *current = state;
    while let Err(error) = procs::restore_dir(&job.dir).and_then(|()| job.save(&current)) {
        // Bis es gelingt, ist das Ergebnis aus dem Speicher abrufbar.
        if !job.unsaved.swap(true, Ordering::SeqCst) {
            eprintln!("Job {id}: Ergebnis noch nicht gespeichert, weiterer Versuch folgt: {error}");
        }
        drop(current);
        job.changed.notify_all();
        thread::sleep(app.config.poll);
        current = locked(&job.state);
    }
    drop(current);
    remove_work(&job.dir);
    locked(&app.jobs.running).remove(&id);
    job.changed.notify_all();
}

/// Übernimmt nach einem Neustart die Jobs, die noch laufen oder inzwischen geendet haben.
pub fn resume(app: &Arc<App>) -> Result<(), String> {
    app.jobs.remove_old();
    remove_leftovers(app);
    let unreadable = |e: std::io::Error| format!("Ordner {} nicht lesbar: {e}", app.jobs.dir.display());
    let wrappers = procs::find_wrappers(&app.jobs.dir).map_err(|e| format!("Jobhüllen nicht lesbar: {e}"))?;
    let mut ids: HashSet<_> = wrappers.keys().filter(|id| valid_id(id)).cloned().collect();
    for entry in fs::read_dir(&app.jobs.dir).map_err(unreadable)? {
        let name = entry.map_err(unreadable)?.file_name();
        let Some(id) = name.to_str().filter(|id| valid_id(id)).map(String::from) else { continue };
        ids.insert(id);
    }
    for id in ids {
        let wrapper = wrappers.get(&id).copied();
        let Err(error) = take_over(app, &id, wrapper) else { continue };
        eprintln!("Warnung: Zustand von Job {id} nicht lesbar: {error}. Der Worker versucht es weiter.");
        let unclear = Job::new(app.jobs.dir.join(&id), State::new(&id, ""), true);
        locked(&app.jobs.running).insert(id.clone(), unclear);
        let app = app.clone();
        thread::spawn(move || {
            while take_over(&app, &id, wrapper).is_err() {
                thread::sleep(app.config.poll);
            }
        });
    }
    let app = app.clone();
    thread::spawn(move || {
        loop {
            thread::sleep(Duration::from_secs(3600));
            app.jobs.remove_old();
        }
    });
    Ok(())
}

/// Beobachtet einen Job des vorigen Workers weiter, falls er noch nicht beendet ist. Ein Fehler heißt, dass das noch unklar
/// ist.
fn take_over(app: &Arc<App>, id: &str, wrapper: Option<procs::Exact>) -> std::io::Result<()> {
    let dir = app.jobs.dir.join(id);
    let state = match load(&dir) {
        Ok(Some(state)) => (state.state == "RUNNING").then_some(state),
        Ok(None) if wrapper.is_none() => None,
        Err(error) if error.kind() != ErrorKind::InvalidData => return Err(error),
        _ => {
            if wrapper.is_none() && never_started(&dir) {
                remove_tree(&dir);
                None
            } else {
                // Ohne brauchbaren Zustand lässt sich ein Job nicht weiterführen, nur beenden.
                let mut state = State::new(id, "");
                (state.internal.wrapper, state.internal.ending) = (wrapper, Some(End::new("ERROR", DAMAGED)));
                Some(state)
            }
        }
    };
    let mut running = locked(&app.jobs.running);
    running.remove(id);
    if let Some(state) = state {
        let job = Job::new(dir, state, false);
        running.insert(id.into(), job.clone());
        let app = app.clone();
        thread::spawn(move || guarded(&app, &job, || adopt(&app, &job)));
    }
    Ok(())
}
