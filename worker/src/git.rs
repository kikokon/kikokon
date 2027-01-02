//! Git-Aufrufe des Workers, unabhängig von Einstellungen, die ein Job hinterlassen haben könnte.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use crate::config::Config;
use crate::gitproxy::{self, Grants, Push};
use crate::http::App;
use crate::procs::{self, Output, tail};

/// Je Repo läuft höchstens eine verändernde Git-Aktion.
#[derive(Default)]
pub struct Git {
    pub grants: Grants,
    locks: Mutex<HashMap<PathBuf, Arc<Mutex<()>>>>,
}

impl Git {
    pub fn lock(&self, repo: &Path) -> Arc<Mutex<()>> {
        self.locks.lock().unwrap_or_else(PoisonError::into_inner).entry(repo.into()).or_default().clone()
    }
}

/// Einstellungen, die Git ohne Zutun anlegt oder die nur Namen betreffen
const HARMLESS: &[(&str, &[&str])] = &[
    (
        "core",
        &[
            "repositoryformatversion",
            "filemode",
            "bare",
            "logallrefupdates",
            "ignorecase",
            "precomposeunicode",
            "symlinks",
            "autocrlf",
            "eol",
            "safecrlf",
        ],
    ),
    ("extensions", &["objectformat", "refstorage"]),
    ("user", &["name", "email"]),
    ("remote", &["url", "fetch", "tagopt", "prune"]),
    ("branch", &["remote", "merge", "rebase"]),
    ("pull", &["rebase", "ff"]),
];

pub fn clean_environment(command: &mut Command) {
    command.env_clear();
    for name in ["PATH", "HOME"] {
        if let Some(value) = std::env::var_os(name) {
            command.env(name, value);
        }
    }
    command.envs([("LC_ALL", "C.UTF-8"), ("GIT_TERMINAL_PROMPT", "0"), ("GIT_CONFIG_GLOBAL", "/dev/null")]);
}

pub fn git(cwd: &Path, args: &[&str]) -> Output {
    git_env(cwd, args, &[])
}

pub fn git_env(cwd: &Path, args: &[&str], environment: &[(&str, &str)]) -> Output {
    let mut command = procs::command("git");
    clean_environment(command.current_dir(cwd));
    // Eine Abfrage trägt sonst nebenbei Dateizeiten in den Index ein und hält ihn dafür kurz gesperrt.
    command.env("GIT_OPTIONAL_LOCKS", "0");
    for setting in
        ["core.hooksPath=/dev/null", "core.fsmonitor=false", "core.quotePath=false", "diff.autoRefreshIndex=false"]
    {
        command.args(["-c", setting]);
    }
    procs::run(command.args(args).envs(environment.iter().copied()), Duration::from_secs(300))
}

/// Jobs können die Einstellungen des Klons ändern. Umleitungen, fremde Programme oder Filter würden Anmeldung
/// oder Secret-Scan aushebeln und Programme außerhalb eines Jobs starten. Deshalb gibt es dann keinen Netzzugriff, und
/// der Worker fragt keinen Stand mehr ab. Gilt für den Klon und seine Worktrees.
pub fn audit(repo: &Path) -> Result<(), String> {
    let names = git(repo, &["config", "--local", "--list", "--name-only", "-z"]);
    let harmless = |name: &String| {
        let (section, key) = (name.split('.').next().unwrap_or_default(), name.rsplit('.').next().unwrap_or_default());
        HARMLESS.iter().any(|(known, keys)| *known == section && keys.contains(&key))
    };
    let mut foreign: Vec<String> = entries(&names.out).into_iter().filter(|name| !harmless(name)).collect();
    // Auch was keine gewöhnliche Datei ist, gehört dort nicht hin. An einer Pipe bliebe Git stehen.
    let attributes = repo.join(".git/info/attributes");
    if std::fs::symlink_metadata(&attributes).is_ok_and(|meta| !meta.is_file() || meta.len() > 0) {
        foreign.push(".git/info/attributes".into());
    }
    if names.ok() && foreign.is_empty() {
        return Ok(());
    }
    Err(format!("Der Klon enthält Git-Einstellungen, die der Worker nicht zulässt: {}", foreign.join(", ")))
}

/// Prüft die Einstellungen eingebetteter Repos. `git add` fragt deren Stand mit deren eigenen Einstellungen ab.
pub fn audit_nested(cwd: &Path) -> Result<(), String> {
    for entry in entries(&git(cwd, &["ls-files", "--stage", "-z"]).out) {
        let Some((meta, path)) = entry.split_once('\t') else { continue };
        let nested = cwd.join(path);
        if meta.starts_with("160000 ") && nested.join(".git").exists() {
            audit(&nested).and_then(|()| audit_nested(&nested)).map_err(|error| format!("{path}: {error}"))?;
        }
    }
    Ok(())
}

/// Aufruf mit Netzzugriff auf `url`. Freigegebene Server erreicht Git über den Vermittler, der die Anmeldung einsetzt.
pub fn remote(app: &App, cwd: &Path, url: &str, args: &[&str], push: Option<Push>) -> Result<String, String> {
    let access = gitproxy::open(app, url, push)?;
    let mut settings = vec!["http.followRedirects=false".to_string(), "credential.helper=".into()];
    if let Some(access) = &access {
        settings.push(format!("url.{}.insteadOf={}", access.local, access.server));
    }
    let mut all: Vec<&str> = settings.iter().flat_map(|setting| ["-c", setting.as_str()]).collect();
    all.extend(args);
    let result = git(cwd, &all);
    if result.ok() {
        return Ok(result.out);
    }
    let error = access.as_ref().map_or(result.err.clone(), |access| result.err.replace(&access.local, &access.server));
    Err(tail(error.trim(), 400).into())
}

/// Ausgabe eines Aufrufs ohne Zeilenende; leer bei einem Fehler
pub fn line(cwd: &Path, args: &[&str]) -> String {
    let result = git(cwd, args);
    if result.ok() { result.out.trim().to_string() } else { String::new() }
}

/// Einträge einer Ausgabe mit `-z`
pub fn entries(text: &str) -> Vec<String> {
    text.split('\0').filter(|entry| !entry.is_empty()).map(String::from).collect()
}

/// Unterprojekte haben eigene Einstellungen, die niemand prüft. Verglichen wird nur ihr Commit.
pub const NO_SUBMODULES: &str = "--ignore-submodules=dirty";

/// Offene Dateien; bei Umbenennungen der neue Name. Vorher gehört `audit` aufgerufen.
pub fn uncommitted(cwd: &Path) -> Vec<String> {
    let result = git(cwd, &["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", NO_SUBMODULES]);
    entries(&result.out).iter().filter_map(|entry| entry.get(3..)).map(String::from).collect()
}

/// Haupt-Klon unterhalb einer freigegebenen Wurzel, mit aufgelösten Verweisen
pub fn repo(config: &Config, raw: &str) -> Result<PathBuf, String> {
    let error = || format!("repo_path ungültig oder nicht erlaubt: {raw}");
    let path = Path::new(raw).canonicalize().map_err(|_| error())?;
    let allowed = config.roots.iter().any(|root| path != *root && path.starts_with(root));
    let git_dir = path.join(".git");
    if !allowed || !git_dir.is_dir() || git_dir.canonicalize().ok().as_ref() != Some(&git_dir) {
        return Err(error());
    }
    Ok(path)
}

/// Wie `repo`, aber nur mit unveränderten Einstellungen
pub fn audited_repo(config: &Config, raw: &str) -> Result<PathBuf, String> {
    let repo = repo(config, raw)?;
    audit(&repo)?;
    Ok(repo)
}

pub fn worktree_path(repo: &Path, slug: &str) -> PathBuf {
    let name = repo.file_name().unwrap_or_default().to_string_lossy();
    repo.with_file_name(".kikokon-worktrees").join(format!("{name}-{slug}"))
}

/// Eigener Ordner einer Prüfaufgabe, getrennt von den Worktrees der Tasks
pub fn checkout_path(repo: &Path, job_id: &str) -> PathBuf {
    let name = repo.file_name().unwrap_or_default().to_string_lossy();
    repo.with_file_name(".kikokon-checkouts").join(format!("{name}-check-{job_id}"))
}

/// Gehört der Ordner nachweislich als Worktree zu diesem Repo?
pub fn is_worktree_of(repo: &Path, path: &Path) -> bool {
    path.parent() == Some(&repo.with_file_name(".kikokon-worktrees"))
        && path.canonicalize().is_ok_and(|real| real == path)
        && Path::new(&line(path, &["rev-parse", "--show-toplevel"])) == path
        && Path::new(&line(path, &["rev-parse", "--path-format=absolute", "--git-common-dir"])) == repo.join(".git")
}
