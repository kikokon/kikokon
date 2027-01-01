//! Konfiguration ausschließlich über Umgebungsvariablen mit dem Präfix KIKOKON_WORKER_.

use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::procs;
use crate::providers::{self, Provider};

pub struct Config {
    pub bind: SocketAddr,
    pub token: String,
    pub roots: Vec<PathBuf>,
    pub host_name: String,
    pub mac: String,
    /// Datei, in der ein Dienst auf dem Rechner die Minuten im Leerlauf zählt, bevor er ihn schlafen legt
    pub idle_file: Option<PathBuf>,
    pub opencode_bin: String,
    pub claude_bin: String,
    /// Anmeldung aus `claude setup-token`; nur Claude Code bekommt sie
    pub claude_token: Option<String>,
    pub providers: Vec<Provider>,
    /// Adresse des Modell-Vermittlers, nur auf diesem Rechner erreichbar
    pub model_bind: SocketAddr,
    pub state_dir: PathBuf,
    /// Grenze für den temporären Ordner eines Jobs; 0 schaltet sie ab
    pub job_tmp_mb: u64,
    /// So lange darf der Modellanbieter ununterbrochen Fehler melden
    pub provider_retry: Duration,
    pub poll: Duration,
    pub kill_grace: Duration,
    /// So lange dürfen laufende Jobs nach SIGTERM noch fertig werden
    pub shutdown_grace: Duration,
    /// Server, von denen geklont wird und die die Anmeldung erhalten
    pub git_hosts: Vec<GitHost>,
    /// Benutzer und Token für diese Server
    pub git_login: Option<(String, String)>,
    pub gitleaks_bin: String,
}

pub struct GitHost {
    pub scheme: String,
    /// `host` oder `host:port`
    pub authority: String,
}

/// `https://host`, `ssh://host` oder ausdrücklich `http://host`, bei Bedarf mit Port, ohne Pfad und Benutzer
fn git_hosts() -> Result<Vec<GitHost>, String> {
    let host = |entry: &str| match entry.split_once("://") {
        Some((scheme @ ("https" | "ssh" | "http"), authority)) if providers::valid_authority(authority) => {
            if scheme == "http" {
                eprintln!("Warnung: {entry} ist unverschlüsselt. Die Anmeldung ist im Netz mitlesbar.");
            }
            Ok(GitHost { scheme: scheme.into(), authority: authority.to_ascii_lowercase() })
        }
        _ => Err(format!("KIKOKON_WORKER_GIT_HOSTS: „{entry}“ ist ungültig (erwartet: https://host).")),
    };
    var("GIT_HOSTS").unwrap_or_default().split_whitespace().map(host).collect()
}

fn var(name: &str) -> Option<String> {
    let value = std::env::var(format!("KIKOKON_WORKER_{name}")).ok()?;
    let value = value.trim();
    (!value.is_empty()).then(|| value.to_string())
}

fn address(name: &str, default: &str) -> Result<SocketAddr, String> {
    let text = var(name).unwrap_or_else(|| default.into());
    text.parse().map_err(|_| format!("KIKOKON_WORKER_{name} ist keine Adresse mit Port: {text}"))
}

pub fn bind() -> Result<SocketAddr, String> {
    address("BIND", "127.0.0.1:8099")
}

fn number(name: &str, default: u32) -> Result<u64, String> {
    let text = var(name).unwrap_or_else(|| default.to_string());
    let parsed = text.parse::<u32>().map(u64::from);
    parsed.map_err(|_| format!("KIKOKON_WORKER_{name} muss eine ganze Zahl ab 0 sein: {text}"))
}

fn millis(name: &str, default: u32) -> Result<Duration, String> {
    number(name, default).map(Duration::from_millis)
}

/// Schreibt eine Probedatei. Rechte allein sagen zu wenig, etwa bei schreibgeschützten Datenträgern.
pub fn check_writable(folder: &Path) -> std::io::Result<()> {
    let probe = folder.join(format!(".schreibprobe-{}", procs::random().map_err(std::io::Error::other)?));
    std::fs::File::create_new(&probe)?;
    std::fs::remove_file(&probe)
}

/// Satzende für einen Ordner, in den der Worker nicht schreiben kann
pub fn not_writable(error: &std::io::Error) -> String {
    let (user, group) = (rustix::process::getuid().as_raw(), rustix::process::getgid().as_raw());
    format!(
        "ist nicht beschreibbar: {error}. Der Worker läuft als Benutzer {user}, Gruppe {group}. \
         Einer von beiden muss dort schreiben dürfen."
    )
}

/// Legt den Home-Ordner an, denn ein neuer Datenträger ist leer. Ohne ihn läuft der Worker weiter, nur einzelne
/// Programme können dann scheitern.
pub fn prepare_home() {
    let home = PathBuf::from(std::env::var_os("HOME").unwrap_or_default());
    if !home.is_absolute() {
        return;
    }
    if let Err(error) = std::fs::create_dir_all(&home).and_then(|()| check_writable(&home)) {
        eprintln!("Warnung: Home-Ordner {} {}", home.display(), not_writable(&error));
    }
}

fn repo_roots() -> Result<Vec<PathBuf>, String> {
    let text = var("REPO_ROOTS").unwrap_or_else(|| "/work/repos".into());
    let root = |entry: &str| {
        let path = Path::new(entry);
        if !path.is_absolute() || path.parent().is_none() {
            return Err(format!("KIKOKON_WORKER_REPO_ROOTS: „{entry}“ ist nicht erlaubt."));
        }
        std::fs::create_dir_all(path)
            .and_then(|()| check_writable(path))
            .and_then(|()| path.canonicalize())
            .map_err(|e| format!("KIKOKON_WORKER_REPO_ROOTS: „{entry}“ {}", not_writable(&e)))
    };
    text.split(':').map(root).collect()
}

/// Mit aufgelösten Verweisen: Jeder, der später auf dem Weg liegt, stammt nicht vom Betreiber. Lässt sich der Ordner nicht
/// anlegen, nennt `Jobs::open` den Grund.
fn state_dir() -> PathBuf {
    let path = PathBuf::from(var("STATE_DIR").unwrap_or_else(|| "/work/state".into()));
    let _ = crate::procs::private_dir(&path);
    path.canonicalize().unwrap_or(path)
}

impl Config {
    pub fn from_env() -> Result<Self, String> {
        let token = var("TOKEN").unwrap_or_default();
        if token.is_empty() {
            eprintln!("Warnung: Kein Token gesetzt. Der Worker lehnt alle geschützten Anfragen ab.");
        }
        let model_bind = address("MODEL_BIND", "127.0.0.1:8098")?;
        if !model_bind.ip().is_loopback() {
            return Err("KIKOKON_WORKER_MODEL_BIND muss eine Adresse dieses Rechners sein (127.0.0.1).".into());
        }
        Ok(Config {
            model_bind,
            git_hosts: git_hosts()?,
            git_login: var("GIT_TOKEN").map(|token| (var("GIT_USER").unwrap_or_else(|| "git".into()), token)),
            gitleaks_bin: var("GITLEAKS_BIN").unwrap_or_else(|| "gitleaks".into()),
            state_dir: state_dir(),
            job_tmp_mb: number("JOB_TMP_MB", 2048)?,
            provider_retry: Duration::from_secs(number("PROVIDER_RETRY_SEC", 90)?),
            poll: millis("JOB_POLL_MS", 1000)?,
            kill_grace: millis("KILL_GRACE_MS", 5000)?,
            shutdown_grace: Duration::from_secs(number("SHUTDOWN_GRACE_SEC", 20)?),
            bind: bind()?,
            token,
            roots: repo_roots()?,
            host_name: var("HOST_NAME").unwrap_or_else(|| "kikokon-worker".into()),
            mac: var("MAC").unwrap_or_default(),
            idle_file: var("IDLE_FILE").map(PathBuf::from),
            claude_bin: var("CLAUDE_BIN").unwrap_or_else(|| "/usr/local/bin/claude".into()),
            claude_token: var("CLAUDE_TOKEN"),
            opencode_bin: var("OPENCODE_BIN").unwrap_or_else(|| "opencode".into()),
            providers: var("PROVIDERS_FILE").map_or(Ok(Vec::new()), |file| providers::load(&file))?,
        })
    }
}
