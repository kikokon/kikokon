//! Isolierte Worktrees je Task: anlegen, Stand zeigen, verwerfen.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::sync::PoisonError;

use serde_json::{Value, json};

use crate::config::Config;
use crate::git::{self, git, line};
use crate::http::{App, Reply};
use crate::origin;
use crate::procs::tail;
use crate::repo;

const MAX_DIFF: usize = 25_000;

pub struct Task {
    pub repo: PathBuf,
    pub branch: String,
    pub path: PathBuf,
}

pub fn text<'a>(body: &'a Value, key: &str) -> &'a str {
    body[key].as_str().unwrap_or_default().trim()
}

fn valid_branch(branch: &str) -> bool {
    let allowed = |b: u8| b.is_ascii_alphanumeric() || b"._/-".contains(&b);
    (1..=128).contains(&branch.len())
        && branch.bytes().all(allowed)
        && !branch.contains("..")
        && !branch.starts_with(['-', '/', '.'])
}

impl Task {
    pub fn from(config: &Config, body: &Value) -> Result<Self, String> {
        let (slug, branch) = (text(body, "slug"), text(body, "branch"));
        let allowed = |b: u8| b.is_ascii_alphanumeric() || b == b'_' || b == b'-';
        if slug.is_empty() || slug.len() > 64 || !slug.bytes().all(allowed) {
            return Err("Ungültiger slug.".into());
        }
        if branch != format!("ai/{slug}") {
            return Err(format!("Nur der Zweig des Tasks (ai/{slug}) ist erlaubt."));
        }
        let repo = git::repo(config, text(body, "repo_path"))?;
        let path = git::worktree_path(&repo, slug);
        Ok(Task { repo, branch: branch.into(), path })
    }

    pub fn exists(&self) -> bool {
        git::is_worktree_of(&self.repo, &self.path)
    }
}

/// Zielbranch: Angabe des Aufrufers, sonst Standardbranch von origin
pub fn base_branch(repo: &Path, body: &Value) -> String {
    let requested = text(body, "base_branch");
    if valid_branch(requested) {
        return requested.into();
    }
    let head = line(repo, &["symbolic-ref", "--short", "refs/remotes/origin/HEAD"]);
    head.strip_prefix("origin/").unwrap_or("main").into()
}

/// Standardbranch, den origin gerade nennt. Die Angabe im Klon stammt vom Klonen und kann veraltet sein.
fn default_branch(app: &App, repo: &Path) -> Result<String, String> {
    git::audit(repo)?;
    let url = origin::address(app, repo)?;
    let answer = git::remote(app, repo, &url, &["ls-remote", "--symref", &url, "HEAD"], None);
    let answer = answer.map_err(|e| format!("Standardbranch von origin nicht lesbar: {e}"))?;
    let name = answer.lines().find_map(|line| line.strip_prefix("ref: refs/heads/")?.strip_suffix("\tHEAD"));
    name.map(String::from).ok_or_else(|| "origin nennt keinen Standardbranch.".into())
}

pub fn fetch(app: &App, repo: &Path) -> Result<(), String> {
    git::audit(repo)?;
    let url = origin::address(app, repo)?;
    // Adresse und Zuordnung der Zweige stehen im Aufruf, nichts davon kommt aus dem Klon.
    let branches = "+refs/heads/*:refs/remotes/origin/*";
    let fetch = ["fetch", "--prune", "--no-recurse-submodules", "--no-write-fetch-head", &url, branches];
    git::remote(app, repo, &url, &fetch, None).map(drop).map_err(|e| format!("git fetch origin fehlgeschlagen: {e}"))
}

/// Anzahl Commits, die nur links und nur rechts vorkommen
pub fn counts(cwd: &Path, left: &str, right: &str) -> (u64, u64) {
    let text = line(cwd, &["rev-list", "--left-right", "--count", &format!("{left}...{right}")]);
    let mut numbers = text.split_whitespace().map(|n| n.parse().unwrap_or(0));
    (numbers.next().unwrap_or(0), numbers.next().unwrap_or(0))
}

fn unsupported(message: String) -> Reply {
    (200, json!({"supported": false, "exists": false, "message": message}))
}

pub fn prepare(app: &App, body: &Value) -> Reply {
    if let Err(message) = repo::provide(app, body) {
        return unsupported(message);
    }
    let task = match Task::from(&app.config, body) {
        Ok(task) => task,
        Err(message) => return unsupported(message),
    };
    let lock = app.git.lock(&task.repo);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    if let Err(message) = fetch(app, &task.repo) {
        if message == origin::UNCONFIRMED {
            return (
                200,
                json!({"supported": false, "exists": false, "message": message, "code": "ORIGIN_UNCONFIRMED"}),
            );
        }
        return unsupported(message);
    }
    let base = base_branch(&task.repo, body);
    if !task.exists()
        && let Err(message) = add(&task, &base)
    {
        return unsupported(format!("Worktree konnte nicht angelegt werden: {message}"));
    }
    let mut view = view(&task, &base);
    view["message"] = format!("Worktree bereit ({} auf Basis von origin/{base}).", task.branch).into();
    (200, view)
}

/// Legt für eine Prüfaufgabe einen eigenen Ordner auf dem neuesten Stand des Zielbranches an und nennt dessen Commit.
/// `created` läuft, sobald der Ordner diesem Job gehört.
pub fn add_checkout(
    app: &App,
    repo: &Path,
    path: &Path,
    base: &str,
    created: impl FnOnce() -> Result<(), String>,
) -> Result<String, String> {
    let lock = app.git.lock(repo);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    // Nie stillschweigend einen anderen Zweig prüfen: Nur eine leere Angabe meint den Standardbranch.
    let base = if base.is_empty() { default_branch(app, repo)? } else { base.into() };
    let start = format!("refs/remotes/origin/{base}");
    if !git(repo, &["check-ref-format", &start]).ok() {
        return Err(format!("Ungültiger Zielbranch: {base}"));
    }
    fetch(app, repo)?;
    let folder = path.parent().ok_or("Kein Ordner für Prüfaufgaben.")?;
    std::fs::create_dir_all(folder).map_err(|e| e.to_string())?;
    git(repo, &["worktree", "prune"]);
    // Scheitert, wenn dort schon etwas liegt. Was der Job nicht angelegt hat, räumt er auch nicht weg.
    std::fs::create_dir(path).map_err(|e| format!("Ordner {} nicht anlegbar: {e}", path.display()))?;
    created()?;
    let result = git(repo, &["worktree", "add", "--detach", &path.to_string_lossy(), &start]);
    let head = line(path, &["rev-parse", "HEAD"]);
    if result.ok() && !head.is_empty() { Ok(head) } else { Err(tail(result.err.trim(), 300).into()) }
}

pub fn remove_checkout(app: &App, repo: &Path, path: &Path, remove_tree: impl Fn(&Path)) {
    let lock = app.git.lock(repo);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    remove_tree(path);
    git(repo, &["worktree", "prune"]);
}

fn add(task: &Task, base: &str) -> Result<(), String> {
    let folder = task.path.parent().ok_or("Kein Ordner für Worktrees.")?;
    std::fs::create_dir_all(folder).map_err(|e| e.to_string())?;
    // Einträge zu gelöschten Ordnern blockieren sonst den Zweig.
    git(&task.repo, &["worktree", "prune"]);
    let known = |name: String| git(&task.repo, &["show-ref", "--verify", "--quiet", &name]).ok();
    let path = task.path.to_string_lossy();
    let start = if known(format!("refs/remotes/origin/{}", task.branch)) { &task.branch } else { base };
    let start = format!("origin/{start}");
    let result = if known(format!("refs/heads/{}", task.branch)) {
        git(&task.repo, &["worktree", "add", &path, &task.branch])
    } else {
        git(&task.repo, &["worktree", "add", "--no-track", "-b", &task.branch, &path, &start])
    };
    if result.ok() { Ok(()) } else { Err(tail(result.err.trim(), 300).into()) }
}

pub fn status(app: &App, body: &Value) -> Reply {
    match Task::from(&app.config, body) {
        Ok(task) if body.get("merge_head").is_some() => {
            let lock = app.git.lock(&task.repo);
            let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
            if !task.path.exists() {
                return (200, json!({"supported": true, "exists": false}));
            }
            if !task.exists() {
                return unsupported("Worktree konnte nicht zugeordnet werden.".into());
            }
            match merge_status(&task.path, text(body, "merge_head")) {
                Ok(status) => (200, status),
                Err(message) => unsupported(message),
            }
        }
        Ok(task) => (200, view(&task, &base_branch(&task.repo, body))),
        Err(message) => unsupported(repo::repo_error(&app.config, body, message)),
    }
}

/// Nur lokale Git-Abfragen, ohne Fetch, Index-Aktualisierung oder Übertragung des Diffs.
fn merge_status(cwd: &Path, pr: &str) -> Result<Value, String> {
    if !matches!(pr.len(), 40 | 64) || !pr.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err("Ungültiger PR-Stand.".into());
    }
    git::audit(cwd)?;
    let head = line(cwd, &["rev-parse", "HEAD"]);
    let open = git(
        cwd,
        &[
            "--no-optional-locks",
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
            "--no-renames",
            git::NO_SUBMODULES,
        ],
    );
    if head.is_empty() || !open.ok() {
        return Err("Worktree-Stand nicht lesbar.".into());
    }
    let uncommitted: Vec<_> =
        git::entries(&open.out).into_iter().filter_map(|entry| entry.get(3..).map(String::from)).collect();
    let mut files: BTreeSet<_> = uncommitted.iter().cloned().collect();
    let relation = if head.eq_ignore_ascii_case(pr) {
        "equal"
    } else if git(cwd, &["merge-base", "--is-ancestor", &head, pr]).ok() {
        "behind"
    } else {
        let diff =
            git(cwd, &["diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "--no-renames", pr, "HEAD"]);
        if diff.ok() {
            files.extend(git::entries(&diff.out));
        }
        "unpushed"
    };
    Ok(json!({
        "supported": true, "exists": true, "head_sha": head, "remote_relation": relation,
        "uncommitted_files": uncommitted, "changed_files": files,
    }))
}

fn changed_files_parts(cwd: &Path, from: &str) -> (Option<Vec<String>>, Option<Vec<String>>) {
    let diff = git(cwd, &["diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "--no-renames", from, "HEAD"]);
    let status =
        git(cwd, &["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", git::NO_SUBMODULES]);
    let committed = diff.ok().then(|| git::entries(&diff.out));
    let open = status
        .ok()
        .then(|| git::entries(&status.out).iter().filter_map(|entry| entry.get(3..)).map(String::from).collect());
    (committed, open)
}

fn view(task: &Task, base: &str) -> Value {
    let mut view = json!({
        "supported": true, "exists": false, "branch": task.branch, "base_branch": base,
        "worktree_path": task.path.to_string_lossy(), "has_changes": false, "changed_files": [],
        "changed_files_available": true, "uncommitted_files": [],
        "ahead": 0, "behind": 0, "pushed": false, "diff_stat": "", "diff": "", "diff_truncated": false,
        "message": "Noch kein Worktree für diesen Task.",
    });
    if !task.exists() {
        let found = std::fs::symlink_metadata(&task.path);
        if !found.is_err_and(|error| error.kind() == std::io::ErrorKind::NotFound) {
            view["unclear"] = true.into();
            view["message"] = "Am Platz des Worktrees liegt etwas, das nicht nachweislich zu diesem Repo gehört oder nicht lesbar ist.".into();
        }
        return view;
    }
    let cwd = &task.path;
    if let Err(message) = git::audit(cwd) {
        view["exists"] = true.into();
        view["changed_files_available"] = false.into();
        view["message"] = message.into();
        return view;
    }
    let base_ref = format!("origin/{base}");
    // Gegen den Abzweigpunkt vergleichen, sonst erscheinen neuere Commits des Zielbranches als gelöschte Zeilen.
    let merge_base = line(cwd, &["merge-base", "HEAD", &base_ref]);
    let from = if merge_base.is_empty() { &base_ref } else { &merge_base };
    let diff = |args: &[&str]| {
        git(cwd, &[&["diff", "--no-ext-diff", "--no-textconv", git::NO_SUBMODULES], args, &[from.as_str()]].concat())
            .out
    };
    let (committed, open) = changed_files_parts(cwd, from);
    let changed_files_available = committed.is_some() && open.is_some();
    let files: BTreeSet<String> = match (&committed, &open) {
        (Some(c), Some(o)) => c.iter().chain(o.iter()).cloned().collect(),
        _ => BTreeSet::new(),
    };
    let open_files = open.as_deref().unwrap_or(&[]);
    let (ahead, behind) = counts(cwd, "HEAD", &base_ref);
    let head = line(cwd, &["rev-parse", "HEAD"]);
    let remote = line(cwd, &["rev-parse", "--verify", "--quiet", &format!("refs/remotes/origin/{}", task.branch)]);
    let full = diff(&[]);
    let short: String = full.chars().take(MAX_DIFF).collect();
    let mut message = if changed_files_available {
        format!("{} geänderte Datei(en) gegenüber {base_ref} ({})", files.len(), task.branch)
    } else {
        format!("Geänderte Dateien gegenüber {base_ref} ({}) nicht vollständig ermittelbar", task.branch)
    };
    if !open_files.is_empty() {
        message.push_str(&format!(", {} davon noch nicht committet", open_files.len()));
    }
    if behind > 0 {
        message.push_str(&format!(", {behind} Commit(s) hinter {base_ref}"));
    }
    let has_known_changes =
        !files.is_empty() || committed.as_ref().is_some_and(|c| !c.is_empty()) || !open_files.is_empty() || ahead > 0;
    view["exists"] = true.into();
    view["has_changes"] = has_known_changes.into();
    view["pushed"] = (!head.is_empty() && remote == head && open.as_ref().is_some_and(Vec::is_empty)).into();
    view["changed_files"] = json!(files);
    view["changed_files_available"] = changed_files_available.into();
    view["uncommitted_files"] = json!(open_files);
    view["ahead"] = ahead.into();
    view["behind"] = behind.into();
    view["head_sha"] = head.into();
    view["diff_stat"] = diff(&["--stat"]).trim().into();
    view["diff_truncated"] = (short.len() < full.len()).into();
    view["diff"] = short.into();
    view["message"] = format!("{message}.").into();
    view
}

pub fn cleanup_merged(app: &App, body: &Value) -> Reply {
    let result = Task::from(&app.config, body).and_then(|task| {
        let lock = app.git.lock(&task.repo);
        let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
        if !task.exists() || app.jobs.uses_worktree(&task.path) {
            return Err("Worktree fehlt oder wird noch verwendet.".into());
        }
        discard_merged(&task, text(body, "merge_head"))
    });
    match result {
        Ok(()) => (200, json!({"success": true})),
        Err(message) => (200, json!({"success": false, "message": message})),
    }
}

fn discard_merged(task: &Task, pr_head: &str) -> Result<(), String> {
    let status = merge_status(&task.path, pr_head)?;
    if !matches!(status["remote_relation"].as_str(), Some("equal" | "behind"))
        || status["uncommitted_files"] != json!([])
    {
        return Err("Worktree enthält noch lokale Änderungen.".into());
    }
    let removed = git(&task.repo, &["worktree", "remove", &task.path.to_string_lossy()]);
    if !removed.ok() {
        return Err("Worktree konnte nicht sicher entfernt werden.".into());
    }
    let branch = format!("refs/heads/{}", task.branch);
    let deleted = git(&task.repo, &["update-ref", "-d", &branch, text(&status, "head_sha")]);
    if !deleted.ok() {
        return Err("Lokaler Zweig konnte nicht sicher entfernt werden.".into());
    }
    Ok(())
}

pub fn discard(app: &App, body: &Value) -> Reply {
    let answer = |success: bool, message: &str| (200, json!({"success": success, "message": message}));
    let task = match Task::from(&app.config, body) {
        Ok(task) => task,
        Err(message) => return answer(false, &message),
    };
    let lock = app.git.lock(&task.repo);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    if task.path.exists() {
        if !task.exists() {
            return answer(false, "Der Ordner gehört nicht als Worktree zu diesem Repo.");
        }
        let result = git(&task.repo, &["worktree", "remove", "--force", &task.path.to_string_lossy()]);
        if !result.ok() {
            return answer(false, &format!("Worktree nicht entfernt: {}", tail(result.err.trim(), 300)));
        }
    }
    git(&task.repo, &["worktree", "prune"]);
    if git(&task.repo, &["show-ref", "--verify", "--quiet", &format!("refs/heads/{}", task.branch)]).ok() {
        let result = git(&task.repo, &["branch", "-D", &task.branch]);
        if !result.ok() {
            return answer(false, &format!("Zweig nicht entfernt: {}", tail(result.err.trim(), 300)));
        }
    }
    answer(true, &format!("Worktree und lokaler Zweig {} verworfen.", task.branch))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[test]
    fn missing_repo_is_distinguishable_from_rejected_path() -> Result<(), String> {
        let (app, root) = test_app()?;
        let path = root.join("missing");
        let body = json!({"repo_path": path, "branch": "ai/test", "slug": "test"});
        let expected = format!("Repository unter {} noch nicht geklont.", path.display());
        assert_eq!(status(&app, &body).1["message"], expected);
        assert_eq!(repo::file_tree(&app, &body).1["message"], expected);
        let rejected = json!({"repo_path": root, "branch": "ai/test", "slug": "test"});
        assert_ne!(status(&app, &rejected).1["message"], expected);
        drop(app);
        std::fs::remove_dir_all(root).map_err(|e| e.to_string())
    }

    pub(crate) fn test_app() -> Result<(App, PathBuf), String> {
        use crate::config::GitHost;
        use std::time::Duration;

        let root = std::env::temp_dir().join(crate::procs::random()?);
        let repo = root.join("repo");
        std::fs::create_dir_all(&repo).map_err(|e| e.to_string())?;
        let address = std::net::SocketAddr::from((std::net::Ipv4Addr::LOCALHOST, 0));
        let app = App::new(Config {
            bind: address,
            model_bind: address,
            token: crate::procs::random()?,
            roots: vec![root.clone()],
            host_name: String::new(),
            mac: String::new(),
            idle_file: None,
            opencode_bin: "true".into(),
            claude_bin: String::new(),
            claude_token: None,
            providers: vec![],
            state_dir: root.join("state"),
            job_tmp_mb: 0,
            provider_retry: Duration::ZERO,
            poll: Duration::ZERO,
            kill_grace: Duration::ZERO,
            shutdown_grace: Duration::ZERO,
            git_hosts: vec![GitHost { scheme: "https".into(), authority: "example.org".into() }],
            git_login: Some(("po-test".into(), crate::procs::random()?)),
            gitleaks_bin: String::new(),
        })?;
        Ok((app, root))
    }

    #[test]
    fn prepare_marks_only_an_unconfirmed_clone_on_a_server_with_login() -> Result<(), String> {
        let (app, root) = test_app()?;
        let repo = root.join("repo");
        let body = json!({"repo_path": repo, "slug": "test", "branch": "ai/test"});
        assert!(prepare(&app, &body).1.get("code").is_none());
        assert!(git(&repo, &["init", "-q"]).ok());
        let url = "https://example.org/team/demo.git";
        assert!(git(&repo, &["remote", "add", "origin", url]).ok());
        let (_, reply) = prepare(&app, &body);
        assert_eq!(reply["supported"], false);
        assert_eq!(reply["code"], "ORIGIN_UNCONFIRMED");
        let (_, ensured) = repo::ensure(&app, &json!({"repo_path": repo, "git_url": url}));
        assert_eq!(ensured["success"], true);
        assert_eq!(ensured["cloned"], false);
        assert_eq!(origin::address(&app, &repo)?, url);
        assert!(git(&repo, &["remote", "set-url", "origin", "https://example.org/team/other.git"]).ok());
        let (_, changed) = prepare(&app, &body);
        assert!(changed.get("code").is_none());
        assert!(changed["message"].as_str().is_some_and(|text| text.contains("geändert")));
        drop(app);
        std::fs::remove_dir_all(root).map_err(|e| e.to_string())
    }

    #[test]
    fn discard_merged_rechecks_head_and_files_before_removal() -> Result<(), String> {
        let repo = std::env::temp_dir().join(crate::procs::random()?);
        std::fs::create_dir(&repo).map_err(|error| error.to_string())?;
        let task = Task { path: repo.join("tree"), branch: "ai/test".into(), repo };
        let commit =
            ["-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "--allow-empty", "-m", "test"];
        assert!(git(&task.repo, &["init", "-q"]).ok());
        assert!(git(&task.repo, &commit).ok());
        let head = line(&task.repo, &["rev-parse", "HEAD"]);
        assert!(git(&task.repo, &["worktree", "add", "-b", &task.branch, &task.path.to_string_lossy()]).ok());
        let open = task.path.join("open");
        std::fs::write(&open, "test").map_err(|error| error.to_string())?;
        assert!(discard_merged(&task, &head).is_err());
        assert!(open.exists());
        std::fs::remove_file(open).map_err(|error| error.to_string())?;
        assert!(git(&task.path, &commit).ok());
        assert!(discard_merged(&task, &head).is_err());
        assert!(task.path.exists());
        let current = line(&task.path, &["rev-parse", "HEAD"]);
        discard_merged(&task, &current)?;
        assert!(!task.path.exists());
        assert!(!git(&task.repo, &["show-ref", "--verify", &format!("refs/heads/{}", task.branch)]).ok());
        std::fs::remove_dir_all(task.repo).map_err(|error| error.to_string())
    }

    #[test]
    fn merge_status_compares_with_pr_and_includes_open_files() -> Result<(), String> {
        let cwd = std::env::temp_dir().join(crate::procs::random()?);
        std::fs::create_dir(&cwd).map_err(|error| error.to_string())?;
        let run = |args: &[&str]| {
            let result = git(&cwd, args);
            if result.ok() { Ok(result.out.trim().to_owned()) } else { Err(result.err) }
        };
        run(&["init", "-q"])?;
        run(&["config", "user.name", "test"])?;
        run(&["config", "user.email", "test@example.org"])?;
        run(&["commit", "--allow-empty", "-m", "basis"])?;
        let pr = run(&["rev-parse", "HEAD"])?;
        std::fs::write(cwd.join("a"), "1").map_err(|error| error.to_string())?;
        run(&["add", "a"])?;
        run(&["commit", "-m", "update"])?;
        let current = run(&["rev-parse", "HEAD"])?;
        let status = merge_status(&cwd, &pr)?;
        assert_eq!(status["changed_files"], json!(["a"]));
        assert_eq!(status["uncommitted_files"], json!([]));
        std::fs::write(cwd.join("b"), "2").map_err(|error| error.to_string())?;
        assert_eq!(merge_status(&cwd, &current)?["uncommitted_files"], json!(["b"]));
        run(&["checkout", "--detach", &pr])?;
        assert_eq!(merge_status(&cwd, &current)?["remote_relation"], "behind");
        std::fs::remove_dir_all(cwd).map_err(|error| error.to_string())
    }

    #[test]
    fn view_changed_files_includes_new_deleted_renamed_old_and_new_and_untracked() -> Result<(), String> {
        let root = std::env::temp_dir().join(crate::procs::random()?);
        let origin = root.join("origin.git");
        let repo = root.join("repo");
        std::fs::create_dir_all(&root).map_err(|error| error.to_string())?;
        let run = |cwd: &Path, args: &[&str]| {
            let result = git(cwd, args);
            if result.ok() { Ok(result.out.trim().to_owned()) } else { Err(result.err) }
        };
        run(&root, &["init", "--bare", "-q", "-b", "main", &origin.to_string_lossy()])?;
        run(&root, &["clone", "-q", &origin.to_string_lossy(), &repo.to_string_lossy()])?;
        run(&repo, &["config", "user.name", "test"])?;
        run(&repo, &["config", "user.email", "test@example.org"])?;
        std::fs::create_dir_all(repo.join("frontend")).map_err(|error| error.to_string())?;
        std::fs::create_dir_all(repo.join("backend")).map_err(|error| error.to_string())?;
        std::fs::write(repo.join("frontend/move_commit.ts"), "export const a = 1;\n")
            .map_err(|error| error.to_string())?;
        std::fs::write(repo.join("frontend/move_staged.ts"), "export const b = 2;\n")
            .map_err(|error| error.to_string())?;
        std::fs::write(repo.join("backend/remove_me.py"), "x = 1\n").map_err(|error| error.to_string())?;
        run(&repo, &["add", "."])?;
        run(&repo, &["commit", "-q", "-m", "init"])?;
        run(&repo, &["push", "-q", "origin", "main"])?;

        let repo = repo.canonicalize().map_err(|error| error.to_string())?;
        let wt = git::worktree_path(&repo, "tw-711");
        if let Some(parent) = wt.parent() {
            std::fs::create_dir_all(parent).map_err(|error| error.to_string())?;
        }
        run(&repo, &["worktree", "add", "-q", "-b", "ai/tw-711", &wt.to_string_lossy(), "origin/main"])?;
        run(&wt, &["mv", "frontend/move_commit.ts", "backend/move_commit.ts"])?;
        run(&wt, &["rm", "-q", "backend/remove_me.py"])?;
        std::fs::write(wt.join("backend/added.py"), "y = 2\n").map_err(|error| error.to_string())?;
        run(&wt, &["add", "."])?;
        run(&wt, &["commit", "-q", "-m", "changes"])?;
        run(&wt, &["mv", "frontend/move_staged.ts", "backend/move_staged.ts"])?;
        std::fs::write(wt.join("frontend/untracked.tsx"), "export const U = () => null;\n")
            .map_err(|error| error.to_string())?;

        let task = Task { path: wt, branch: "ai/tw-711".into(), repo };
        let status = view(&task, "main");
        assert_eq!(status["changed_files_available"], json!(true));
        assert_eq!(
            status["changed_files"],
            json!([
                "backend/added.py",
                "backend/move_commit.ts",
                "backend/move_staged.ts",
                "backend/remove_me.py",
                "frontend/move_commit.ts",
                "frontend/move_staged.ts",
                "frontend/untracked.tsx",
            ])
        );
        std::fs::remove_dir_all(root).map_err(|error| error.to_string())
    }

    #[test]
    fn view_marks_changed_files_unavailable_when_git_diff_or_status_fails() -> Result<(), String> {
        let root = std::env::temp_dir().join(crate::procs::random()?);
        let origin = root.join("origin.git");
        let repo = root.join("repo");
        std::fs::create_dir_all(&root).map_err(|error| error.to_string())?;
        let run = |cwd: &Path, args: &[&str]| {
            let result = git(cwd, args);
            if result.ok() { Ok(result.out.trim().to_owned()) } else { Err(result.err) }
        };
        run(&root, &["init", "--bare", "-q", "-b", "main", &origin.to_string_lossy()])?;
        run(&root, &["clone", "-q", &origin.to_string_lossy(), &repo.to_string_lossy()])?;
        run(&repo, &["config", "user.name", "test"])?;
        run(&repo, &["config", "user.email", "test@example.org"])?;
        std::fs::write(repo.join("base.txt"), "base\n").map_err(|error| error.to_string())?;
        run(&repo, &["add", "."])?;
        run(&repo, &["commit", "-q", "-m", "init"])?;
        run(&repo, &["push", "-q", "origin", "main"])?;

        let repo = repo.canonicalize().map_err(|error| error.to_string())?;
        let wt = git::worktree_path(&repo, "tw-711-err");
        if let Some(parent) = wt.parent() {
            std::fs::create_dir_all(parent).map_err(|error| error.to_string())?;
        }
        run(&repo, &["worktree", "add", "-q", "-b", "ai/tw-711-err", &wt.to_string_lossy(), "origin/main"])?;
        std::fs::write(wt.join("committed.py"), "x = 1\n").map_err(|error| error.to_string())?;
        run(&wt, &["add", "."])?;
        run(&wt, &["commit", "-q", "-m", "commit"])?;
        std::fs::write(wt.join("untracked.tsx"), "export const A = 1;\n").map_err(|error| error.to_string())?;

        let task = Task { path: wt.clone(), branch: "ai/tw-711-err".into(), repo };

        // Fall 1: git diff schlägt fehl (unbekannter Basisbranch), git status hat noch eine Datei
        let diff_failed = view(&task, "fehlt");
        assert_eq!(diff_failed["changed_files_available"], json!(false));
        assert_eq!(diff_failed["changed_files"], json!([]));
        assert_eq!(diff_failed["has_changes"], json!(true));

        // Fall 2: git status schlägt fehl (beschädigter Worktree-Index), git diff würde noch committed.py liefern
        let git_dir = PathBuf::from(run(&wt, &["rev-parse", "--path-format=absolute", "--git-dir"])?);
        std::fs::write(git_dir.join("index"), b"corrupt-index").map_err(|error| error.to_string())?;
        let status_failed = view(&task, "main");
        assert_eq!(status_failed["changed_files_available"], json!(false));
        assert_eq!(status_failed["changed_files"], json!([]));
        assert_eq!(status_failed["has_changes"], json!(true));

        std::fs::remove_dir_all(root).map_err(|error| error.to_string())
    }
}
