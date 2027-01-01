//! Veröffentlichen eines Task-Zweigs: nie ohne Secret-Scan, nie über fremde Commits hinweg.

use std::path::Path;
use std::sync::PoisonError;

use serde_json::{Value, json};

use crate::git::{self, git, line};
use crate::gitproxy::Push;
use crate::http::{App, Reply};
use crate::origin;
use crate::procs::tail;
use crate::scan::{self, Scan};
use crate::worktree::{Task, base_branch, counts, fetch, text};

const MAX_REMOTE_COMMITS: &str = "--max-count=20";

/// Abbruch mit Meldung und weiteren Feldern der Antwort
struct Stop(Value);

impl From<String> for Stop {
    fn from(message: String) -> Self {
        Stop(json!({"message": message}))
    }
}

impl From<&str> for Stop {
    fn from(message: &str) -> Self {
        message.to_string().into()
    }
}

fn answer(result: Result<Value, Stop>) -> Reply {
    let success = result.is_ok();
    let mut view = result.unwrap_or_else(|stop| stop.0);
    view["success"] = success.into();
    view["pushed"] = success.into();
    (200, view)
}

fn step(cwd: &Path, name: &str, args: &[&str]) -> Result<String, String> {
    let result = git(cwd, args);
    if result.ok() { Ok(result.out.trim().into()) } else { Err(format!("{name}: {}", tail(result.err.trim(), 300))) }
}

fn is_ancestor(cwd: &Path, older: &str, newer: &str) -> bool {
    git(cwd, &["merge-base", "--is-ancestor", older, newer]).ok()
}

struct Branch<'a> {
    app: &'a App,
    task: Task,
    base: String,
    /// Stand des Zweigs auf origin; leer, wenn es ihn dort nicht gibt
    remote: String,
}

impl<'a> Branch<'a> {
    fn open(app: &'a App, body: &Value) -> Result<Self, Stop> {
        let task = Task::from(&app.config, body)?;
        if !task.exists() {
            return Err("Kein Worktree für diesen Task vorhanden.".into());
        }
        fetch(app, &task.repo)?;
        if line(&task.path, &["symbolic-ref", "--short", "HEAD"]) != task.branch {
            return Err(format!("Der Worktree steht nicht auf {}.", task.branch).into());
        }
        let base = base_branch(&task.repo, body);
        let reference = format!("refs/remotes/origin/{}^{{commit}}", task.branch);
        let remote = line(&task.repo, &["rev-parse", "--verify", "--quiet", &reference]);
        Ok(Branch { app, task, base, remote })
    }

    fn head(&self) -> Result<String, String> {
        step(&self.task.path, "Aktueller Commit nicht lesbar", &["rev-parse", "HEAD"])
    }

    fn merge_base(&self) -> Result<String, String> {
        let base = format!("origin/{}", self.base);
        step(&self.task.path, &format!("Kein gemeinsamer Stand mit {base}"), &["merge-base", "HEAD", &base])
    }

    fn message(&self, body: &Value) -> String {
        let message = text(body, "commit_message");
        if message.is_empty() { format!("feat: Änderungen aus {}", self.task.branch) } else { message.into() }
    }

    /// Bringt genau diesen Commit auf den Task-Zweig, wenn origin noch den zuvor gelesenen Stand hat.
    fn push(&self, commit: &str) -> Result<(), String> {
        let name = format!("refs/heads/{}", self.task.branch);
        let lease = format!("--force-with-lease={name}:{}", self.remote);
        git::audit(&self.task.repo)?;
        let order = format!("{commit}:{name}");
        let push = Push { commit: commit.into(), name };
        let url = origin::address(self.app, &self.task.repo)?;
        git::remote(self.app, &self.task.path, &url, &["push", &lease, &url, &order], Some(push))
            .map_err(|e| format!("Push von {} fehlgeschlagen: {e}", self.task.branch))?;
        // Bei einem Push an eine Adresse trägt Git den neuen Stand nicht selbst ein.
        git(&self.task.repo, &["update-ref", &format!("refs/remotes/origin/{}", self.task.branch), commit]);
        Ok(())
    }

    /// Commits auf origin, die im Worktree fehlen, verhindern den Push.
    fn diverged(&self, detail: &str) -> Stop {
        let range = format!("HEAD..{}", self.remote);
        let log = line(&self.task.path, &["log", MAX_REMOTE_COMMITS, "--format=%H%x09%s", &range]);
        let commits: Vec<(&str, &str)> = log.lines().filter_map(|entry| entry.split_once('\t')).collect();
        let list: Vec<String> = commits.iter().map(|(sha, subject)| format!("- {} {subject}", &sha[..12])).collect();
        Stop(json!({
            "branch_diverged": true, "branch": self.task.branch, "remote_sha": self.remote,
            "remote_only_commits": commits.iter().map(|(sha, subject)| json!({"sha": sha, "subject": subject})).collect::<Vec<_>>(),
            "message": format!(
                "{} hat auf origin Commits, die im Worktree fehlen, und der Worktree hat eigene. Nichts gepusht.{detail}\n\
                 Nur auf origin:\n{}", self.task.branch, list.join("\n")),
        }))
    }
}

fn blocked(scan: &Scan, found: &'static str) -> Stop {
    let reason = match (scan.state, found) {
        ("findings", "history") => {
            "Der aktuelle Stand ist sauber, aber ein früherer Commit enthält mögliche Zugangsdaten. Nichts gepusht. \
             Abhilfe: Commits zusammenfassen."
        }
        ("findings", _) => "Mögliche Zugangsdaten im aktuellen Stand. Kein Commit, kein Push.",
        _ => "Ohne Secret-Scan wird nichts gepusht.",
    };
    Stop(json!({"secret_scan": scan.view(found), "message": format!("{reason}\n{}", scan.lines())}))
}

pub fn sync(app: &App, body: &Value) -> Reply {
    let result = try_sync(app, body).unwrap_or_else(|stop| stop.0);
    (200, result)
}

fn try_sync(app: &App, body: &Value) -> Result<Value, Stop> {
    let lock = app.git.lock(&git::repo(&app.config, text(body, "repo_path"))?);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    let branch = Branch::open(app, body)?;
    let cwd = &branch.task.path;
    if branch.base != text(body, "base_branch") || branch.base == branch.task.branch {
        return Err("Ungültiger Zielbranch für den Abgleich.".into());
    }
    if !branch.remote.is_empty() && !is_ancestor(cwd, &branch.remote, &branch.head()?) {
        return Err(branch.diverged(""));
    }
    git::audit_nested(cwd)?;
    let target = format!("refs/remotes/origin/{}", branch.base);
    let base = branch.merge_base()?;
    let scan = scan::tree(app, &branch.task.repo, &branch.base, &base, &scan::open_tree(app, cwd)?);
    if !scan.clean() {
        return Err(blocked(&scan, "current"));
    }
    let success = crate::sync::merge(cwd, &target)?;
    let head = branch.head()?;
    Ok(
        json!({"success": success, "conflict": !success, "head_sha": head, "has_changes": head != line(cwd, &["rev-parse", &target])}),
    )
}

pub fn publish(app: &App, body: &Value) -> Reply {
    answer(try_publish(app, body))
}

fn try_publish(app: &App, body: &Value) -> Result<Value, Stop> {
    if !text(body, "build_check").is_empty() {
        return Err("Eine Build-Prüfung unterstützt dieser Worker nicht.".into());
    }
    let lock = app.git.lock(&git::repo(&app.config, text(body, "repo_path"))?);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    let branch = Branch::open(app, body)?;
    let (cwd, remote) = (&branch.task.path, branch.remote.as_str());
    let mut note = String::new();
    let mut merge = false;
    let head = branch.head()?;
    if !remote.is_empty() && !is_ancestor(cwd, remote, &head) {
        if is_ancestor(cwd, &head, remote) {
            step(cwd, "Worktree nicht auf den neueren Stand vorgespult", &["merge", "--ff-only", remote])?;
            note = format!(" Vorher auf den neueren Stand {} vorgespult.", &remote[..12]);
        } else if body["merge_remote"] == true {
            merge = true;
        } else {
            return Err(branch.diverged(""));
        }
    }

    git::audit_nested(cwd)?;
    let merge_base = branch.merge_base()?;
    let scan = scan::tree(app, &branch.task.repo, &branch.base, &merge_base, &scan::open_tree(app, cwd)?);
    if !scan.clean() {
        return Err(blocked(&scan, "current"));
    }
    if !git::uncommitted(cwd).is_empty() {
        step(cwd, "git add fehlgeschlagen", &["add", "-A"])?;
        step(cwd, "Commit fehlgeschlagen", &["commit", "-m", &branch.message(body)])?;
    }
    if merge {
        if let Err(message) = step(cwd, " Einarbeiten nicht möglich", &["merge", "--no-edit", "--no-ff", remote]) {
            git(cwd, &["merge", "--abort"]);
            return Err(branch.diverged(&message));
        }
        note = format!(" Stand {} von origin eingearbeitet.", &remote[..12]);
    }

    let head = branch.head()?;
    let target = format!("origin/{}", branch.base);
    let (ahead, behind) = counts(cwd, &head, &target);
    if ahead == 0 {
        return Err(format!("Keine Änderungen gegenüber {target}.").into());
    }
    let scan = scan::commits(app, &branch.task.repo, &branch.base, &branch.merge_base()?, &head);
    if !scan.clean() {
        return Err(blocked(&scan, "history"));
    }
    branch.push(&head)?;
    let name = &branch.task.branch;
    Ok(json!({
        "branch": name, "base_branch": branch.base, "head_sha": head, "ahead": ahead, "behind": behind,
        "message": format!("{name} gepusht ({ahead} Commit(s), {behind} hinter {target}).{note}"),
    }))
}

pub fn squash(app: &App, body: &Value) -> Reply {
    answer(try_squash(app, body))
}

fn try_squash(app: &App, body: &Value) -> Result<Value, Stop> {
    let lock = app.git.lock(&git::repo(&app.config, text(body, "repo_path"))?);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    let branch = Branch::open(app, body)?;
    let (cwd, remote, name) = (&branch.task.path, branch.remote.as_str(), &branch.task.branch);
    if *name == branch.base {
        return Err("Der Zielbranch wird nie zusammengefasst.".into());
    }
    if !git::uncommitted(cwd).is_empty() {
        return Err("Im Worktree liegen offene Änderungen. Erst veröffentlichen oder verwerfen.".into());
    }
    let expected = text(body, "expected_head");
    if !expected.is_empty() && expected != remote {
        return Err("Der Zweig auf origin hat sich inzwischen geändert.".into());
    }
    let head = branch.head()?;
    if !remote.is_empty() && !is_ancestor(cwd, remote, &head) {
        return Err(branch.diverged(""));
    }
    let merge_base = branch.merge_base()?;
    let count = counts(cwd, &head, &merge_base).0;
    if count == 0 {
        return Err(format!("Keine Commits gegenüber origin/{}.", branch.base).into());
    }
    let tree = format!("{head}^{{tree}}");
    let commit = ["commit-tree", &tree, "-p", &merge_base, "-m", &branch.message(body)];
    let squashed = step(cwd, "Zusammenfassen fehlgeschlagen", &commit)?;
    let scan = scan::commits(app, &branch.task.repo, &branch.base, &merge_base, &squashed);
    if !scan.clean() {
        return Err(blocked(&scan, "current"));
    }
    branch.push(&squashed)?;
    let updated = git(cwd, &["reset", "--keep", &squashed]).ok();
    let note = if updated { "" } else { " Der Worktree steht noch auf dem alten Stand." };
    Ok(json!({
        "branch": name, "base_branch": branch.base, "old_head": head, "head_sha": squashed, "squashed_commits": count,
        "worktree_updated": updated,
        "message": format!("{count} Commit(s) von {name} zusammengefasst und gepusht, Inhalt unverändert.{note}"),
    }))
}

pub fn secret_scan(app: &App, body: &Value) -> Reply {
    let scan = || -> Result<Value, Stop> {
        let branch = Branch::open(app, body)?;
        let head = branch.head()?;
        let tree = format!("{head}^{{tree}}");
        let scan = scan::tree(app, &branch.task.repo, &branch.base, &branch.merge_base()?, &tree);
        Ok(json!({"supported": true, "head_sha": head, "base_branch": branch.base, "current": scan.view("current")}))
    };
    match scan() {
        Ok(view) => (200, view),
        Err(Stop(view)) => (200, json!({"supported": false, "message": view["message"]})),
    }
}
