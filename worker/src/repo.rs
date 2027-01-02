//! Haupt-Klon eines Projekts: bereitstellen, Zustand zeigen, Dateien eines Commits lesen.

use std::path::{Component, Path, PathBuf};
use std::sync::PoisonError;

use serde_json::{Value, json};

use crate::config::Config;
use crate::git::{self, git, line};
use crate::http::{App, Reply, fail};
use crate::origin;
use crate::procs::tail;
use crate::worktree::{base_branch, counts, fetch, text};

const READ_FILES: usize = 8;
const READ_FILE_BYTES: usize = 10_000;
const READ_TOTAL_BYTES: usize = 32_000;
const READABLE: &[&str] = &[
    ".py", ".rs", ".go", ".java", ".kt", ".ts", ".tsx", ".js", ".jsx", ".css", ".json", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".sh", ".md", ".sql", ".j2", ".jinja", ".conf", ".txt", ".html", ".example",
];
const READABLE_NAMES: &[&str] = &["dockerfile", "makefile", "procfile"];
const SECRET_SUFFIXES: &[&str] = &[".pem", ".key", ".p12", ".pfx", ".kdbx", ".sqlite", ".sqlite3", ".db"];
const SECRET_WORDS: &[&str] = &["secret", "credential", "passw", "token"];

/// Klon unter `repo_path`; fehlt er, wird `git_url` dorthin geklont.
pub fn provide(app: &App, body: &Value) -> Result<(PathBuf, bool), String> {
    let url = text(body, "git_url");
    if !url.is_empty() {
        approved(&app.config, url)?;
    }
    let (repo, cloned) = find_or_clone(app, body)?;
    if !url.is_empty() {
        let lock = app.git.lock(&repo);
        let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
        origin::confirm(app, &repo, url)?;
    }
    Ok((repo, cloned))
}

fn find_or_clone(app: &App, body: &Value) -> Result<(PathBuf, bool), String> {
    let raw = text(body, "repo_path");
    if let Ok(repo) = git::repo(&app.config, raw) {
        return Ok((repo, false));
    }
    let target = clone_target(&app.config, raw)?;
    let url = text(body, "git_url");
    if url.is_empty() {
        return Err("Dort liegt kein Git-Repository, und git_url fehlt.".into());
    }
    let scheme = approved(&app.config, url)?;
    let lock = app.git.lock(&target);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    if git::repo(&app.config, raw).is_ok() {
        return Ok((target, false)); // inzwischen von einer anderen Anfrage geklont
    }
    if target.exists() && target.read_dir().map_err(|e| format!("Zielordner nicht lesbar: {e}"))?.next().is_some() {
        return Err("Der Zielordner ist nicht leer und kein Git-Repository.".into());
    }
    let parent = target.parent().ok_or("Ungültiger Zielordner.")?;
    std::fs::create_dir_all(parent).map_err(|e| format!("Zielordner nicht anlegbar: {e}"))?;
    let only_scheme = format!("protocol.{scheme}.allow=always");
    let clone = ["-c", "protocol.allow=never", "-c", &only_scheme, "clone", "--", url, &target.to_string_lossy()];
    git::remote(app, parent, url, &clone, None).map_err(|e| format!("git clone fehlgeschlagen: {e}"))?;
    Ok((target, true))
}

pub fn repo_error(config: &Config, body: &Value, message: String) -> String {
    let raw = text(body, "repo_path");
    let empty = |path: &Path| path.read_dir().is_ok_and(|mut entries| entries.next().is_none());
    if clone_target(config, raw).is_ok_and(|path| !path.exists() || empty(&path)) {
        return format!("Repository unter {raw} noch nicht geklont.");
    }
    message
}

/// Zielordner unterhalb einer freigegebenen Wurzel; Verweise im vorhandenen Teil sind aufgelöst.
fn clone_target(config: &Config, raw: &str) -> Result<PathBuf, String> {
    let error = || format!("repo_path ungültig oder nicht erlaubt: {raw}");
    let path = Path::new(raw);
    if !path.is_absolute() || path.components().any(|part| part == Component::ParentDir) {
        return Err(error());
    }
    let existing = path.ancestors().find(|part| part.exists()).ok_or_else(error)?;
    let rest = path.strip_prefix(existing).map_err(|_| error())?;
    let real = existing.canonicalize().map_err(|_| error())?;
    let target = if rest.as_os_str().is_empty() { real } else { real.join(rest) };
    let below = target == path && config.roots.iter().any(|root| target != *root && target.starts_with(root));
    if below { Ok(target) } else { Err(error()) }
}

/// Protokoll der Adresse, wenn der Server freigegeben ist
fn approved<'a>(config: &Config, url: &'a str) -> Result<&'a str, String> {
    let error = "git_url ist ungültig oder ihr Server ist nicht freigegeben (KIKOKON_WORKER_GIT_HOSTS).";
    let (scheme, rest) = url.split_once("://").ok_or(error)?;
    let (server, path) = rest.split_once('/').ok_or(error)?;
    let authority = match server.split_once('@') {
        // Bei ssh gehört der Benutzer zur Adresse, Zugangsdaten nie.
        Some((user, host)) if scheme == "ssh" && user.bytes().all(|b| b.is_ascii_alphanumeric()) => host,
        Some(_) => return Err("Zugangsdaten gehören nicht in git_url.".into()),
        None => server,
    };
    let known = config.git_hosts.iter().any(|h| h.scheme == scheme && h.authority == authority.to_ascii_lowercase());
    if !known || path.is_empty() || path.contains(|c: char| c.is_whitespace() || c.is_control() || "?#".contains(c)) {
        return Err(error.into());
    }
    Ok(scheme)
}

pub fn ensure(app: &App, body: &Value) -> Reply {
    match provide(app, body) {
        Ok((path, cloned)) => {
            let message = if cloned { "Repository geklont." } else { "Repository ist vorhanden." };
            (200, json!({"success": true, "cloned": cloned, "repo_path": path.to_string_lossy(), "message": message}))
        }
        Err(message) => fail(400, message),
    }
}

/// Holt den aktuellen Stand und liefert Meldung und Zielbranch.
fn refresh(app: &App, repo: &Path, body: &Value) -> (Result<(), String>, String) {
    let lock = app.git.lock(repo);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    (fetch(app, repo), base_branch(repo, body))
}

pub fn health(app: &App, body: &Value) -> Reply {
    let repo = match git::audited_repo(&app.config, text(body, "repo_path")) {
        Ok(repo) => repo,
        Err(message) => return (200, json!({"supported": false, "message": message})),
    };
    let (fetched, base) = refresh(app, &repo, body);
    let remote = format!("origin/{base}");
    let (ahead, behind) = counts(&repo, &base, &remote);
    let log = line(&repo, &["log", "--oneline", "--max-count=30", &format!("{remote}..{base}")]);
    let mut worktrees = Vec::new();
    let mut warnings = Vec::new();
    for block in git(&repo, &["worktree", "list", "--porcelain", "-z"]).out.split("\0\0") {
        let field = |name: &str| block.split('\0').find_map(|entry| entry.strip_prefix(name));
        let (Some(path), Some(branch)) = (field("worktree "), field("branch refs/heads/")) else { continue };
        if !branch.starts_with("ai/") || !git::is_worktree_of(&repo, Path::new(path)) {
            continue;
        }
        let cwd = Path::new(path);
        if let Err(message) = git::audit(cwd) {
            warnings.push(format!("{branch}: {message}"));
            continue;
        }
        let open = git::uncommitted(cwd);
        let mut files = git::entries(&git(cwd, &["diff", "--name-only", "-z", &format!("{remote}...HEAD")]).out);
        files.extend(open.iter().cloned());
        files.sort();
        files.dedup();
        let (ahead, behind) = counts(cwd, "HEAD", &remote);
        worktrees.push(json!({
            "path": path, "branch": branch, "ahead": ahead, "behind": behind, "uncommitted": open.len(), "files": files.len(),
        }));
    }
    if let Err(message) = &fetched {
        warnings.push(message.clone());
    }
    if ahead > 0 {
        warnings.push(format!("Lokales {base} hat {ahead} Commit(s), die auf origin fehlen."));
    }
    let view = json!({
        "supported": true, "base_branch": base, "fetched": fetched.is_ok(), "local_ahead": ahead, "local_behind": behind,
        "unpushed_commits": log.lines().collect::<Vec<_>>(), "worktrees": worktrees, "ok": warnings.is_empty(),
        "warnings": warnings,
    });
    (200, view)
}

pub fn file_tree(app: &App, body: &Value) -> Reply {
    let repo = match git::audited_repo(&app.config, text(body, "repo_path")) {
        Ok(repo) => repo,
        Err(message) => return fail(400, repo_error(&app.config, body, message)),
    };
    let limit = usize::try_from(body["max_files"].as_i64().unwrap_or(5000).clamp(100, 50_000)).unwrap_or(5000);
    let (fetched, base) = refresh(app, &repo, &Value::Null);
    let commit = line(&repo, &["rev-parse", "--verify", "--quiet", &format!("origin/{base}^{{commit}}")]);
    let tree = git(&repo, &["ls-tree", "-r", "-l", "-z", "--full-tree", &commit]);
    let mut files: Vec<(String, u64)> = git::entries(&tree.out)
        .iter()
        .filter_map(|entry| {
            // Modus, Art, Objekt und Größe, dann nach einem Tabulator der Pfad
            let (meta, path) = entry.split_once('\t')?;
            let mut meta = meta.split_whitespace().skip(1);
            (meta.next() == Some("blob"))
                .then(|| (path.to_string(), meta.nth(1).and_then(|s| s.parse().ok()).unwrap_or(0)))
        })
        .collect();
    files.sort();
    let total = files.len();
    files.truncate(limit);
    let message = match tree.ok() {
        true => format!("{} von {total} Datei(en) aus origin/{base} gelesen.", files.len()),
        false => format!("Dateibaum nicht lesbar: {}", tail(tree.err.trim(), 200)),
    };
    let files: Vec<Value> = files.iter().map(|(path, size)| json!({"path": path, "size": size})).collect();
    let view = json!({
        "supported": true, "success": tree.ok(), "fetched": fetched.is_ok(), "base_branch": base, "commit_sha": commit,
        "total_tracked_files": total, "truncated": files.len() < total, "files": files, "message": message,
    });
    (200, view)
}

/// Nur Text- und Quelldateien, nie etwas, das nach Zugangsdaten aussieht
fn readable(path: &str) -> bool {
    let parts: Vec<&str> = path.split('/').collect();
    let name = parts.last().map(|name| name.to_lowercase()).unwrap_or_default();
    let ends = |list: &[&str]| list.iter().any(|suffix| name.ends_with(suffix));
    let secret = name == ".env"
        || (name.starts_with(".env.") && name != ".env.example")
        || name.strip_prefix("id_").is_some_and(|rest| rest.bytes().all(|b| b.is_ascii_alphanumeric()))
        || ends(SECRET_SUFFIXES)
        || SECRET_WORDS.iter().any(|word| name.contains(word));
    !parts.iter().any(|part| ["", ".", "..", "node_modules"].contains(part))
        && !secret
        && (ends(READABLE) || READABLE_NAMES.contains(&name.as_str()))
}

fn valid_commit(sha: &str, lengths: std::ops::RangeInclusive<usize>) -> bool {
    lengths.contains(&sha.len()) && sha.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn read_files(app: &App, body: &Value) -> Reply {
    let repo = match git::audited_repo(&app.config, text(body, "repo_path")) {
        Ok(repo) => repo,
        Err(message) => return fail(400, message),
    };
    let commit = text(body, "commit_sha");
    if !valid_commit(commit, 40..=40) {
        return fail(400, "commit_sha fehlt oder ist ungültig.");
    }
    let mut paths: Vec<&str> = body["paths"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    paths.truncate(READ_FILES);
    paths.retain(|path| readable(path));
    if paths.is_empty() {
        return fail(400, "Es sind nur versionierte Text- und Quelldateien ohne Zugangsdaten erlaubt.");
    }
    let mut left = READ_TOTAL_BYTES;
    let mut files = Vec::new();
    for path in paths {
        let blob = git(&repo, &["cat-file", "blob", &format!("{commit}:{path}")]);
        if !blob.ok() || blob.out.contains('\0') || left == 0 {
            continue;
        }
        let end = blob.out.floor_char_boundary(READ_FILE_BYTES.min(left));
        left -= end;
        files.push(json!({"path": path, "content": &blob.out[..end], "truncated": end < blob.out.len()}));
    }
    (200, json!({"success": true, "commit_sha": commit, "files": files}))
}

pub fn changes_since(app: &App, body: &Value) -> Reply {
    let repo = match git::audited_repo(&app.config, text(body, "repo_path")) {
        Ok(repo) => repo,
        Err(message) => return (200, json!({"supported": false, "success": false, "message": message})),
    };
    let since = text(body, "since_commit");
    if !since.is_empty() && !valid_commit(since, 7..=64) {
        return fail(400, "Ungültiger Commit.");
    }
    let (fetched, base) = refresh(app, &repo, body);
    let main = line(&repo, &["rev-parse", "--verify", "--quiet", &format!("origin/{base}^{{commit}}")]);
    let found = !since.is_empty() && git(&repo, &["cat-file", "-e", &format!("{since}^{{commit}}")]).ok();
    let mut files = Vec::new();
    let mut success = !main.is_empty();
    let mut message = "Aktueller Stand von origin ermittelt.".to_string();
    if !success {
        message = format!("Der Branch {base} ist auf origin nicht vorhanden.");
    } else if found {
        let diff = git(&repo, &["diff", "--name-only", "--no-renames", "-z", since, &main]);
        success = diff.ok();
        files = git::entries(&diff.out);
        files.sort();
        message = format!("{} geänderte Datei(en) seit {since}.", files.len());
    } else if !since.is_empty() {
        message = format!("Commit {since} ist im Repository nicht vorhanden.");
    }
    let view = json!({
        "supported": true, "success": success, "fetched": fetched.is_ok(), "base_branch": base, "since_commit": since,
        "main_commit": main, "commit_found": found, "changed_files": files, "message": message,
    });
    (200, view)
}
