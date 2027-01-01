//! Den Merge zuerst in der Objektdatenbank berechnen. Konflikte erreichen den Worktree nie.
use std::collections::BTreeSet;
use std::path::Path;

use crate::git::{entries, git};
use crate::procs::tail;

fn run(cwd: &Path, args: &[&str]) -> Result<String, String> {
    let result = git(cwd, args);
    if result.ok() {
        Ok(result.out)
    } else {
        Err(format!("git {} fehlgeschlagen: {}", args[0], tail(&result.err, 300)))
    }
}

pub fn merge(cwd: &Path, target: &str) -> Result<bool, String> {
    let target = run(cwd, &["rev-parse", "--verify", &format!("{target}^{{commit}}")])?;
    let target = target.trim();
    let status = ["status", "--porcelain", "--untracked-files=all", crate::git::NO_SUBMODULES];
    if git(cwd, &["rev-parse", "--verify", "--quiet", "MERGE_HEAD"]).ok() {
        return Err("Im Worktree läuft bereits ein Merge.".into());
    }
    if !run(cwd, &status)?.is_empty() {
        run(cwd, &["add", "-A"])?;
        run(cwd, &["commit", "-m", "Task-Änderungen vor dem Abgleich sichern"])?;
    }
    let head = run(cwd, &["rev-parse", "HEAD"])?;
    let head = head.trim();
    if !run(cwd, &status)?.is_empty() {
        return Err("Der Worktree ist nach dem Commit noch nicht sauber.".into());
    }
    let base = run(cwd, &["merge-base", head, target])?;
    if base.trim() == target {
        return Ok(true);
    }
    let result = git(cwd, &["merge-tree", "--write-tree", head, target]);
    if result.code == 1 {
        return Ok(false);
    }
    if !result.ok() {
        return Err(format!("Merge fehlgeschlagen: {}", tail(&result.err, 300)));
    }
    let tree = result.out.lines().next().ok_or("Merge-Baum fehlt.")?;
    if migration_conflict(cwd, head, tree)? {
        return Ok(false);
    }
    let commit = if base.trim() == head {
        target.to_owned()
    } else {
        run(cwd, &["commit-tree", tree, "-p", head, "-p", target, "-m", "Zielbranch in Task-Zweig integrieren"])?
    };
    if let Err(error) = run(cwd, &["merge", "--ff-only", "--no-overwrite-ignore", commit.trim()]) {
        run(cwd, &["reset", "--merge", head])
            .map_err(|rollback| format!("{error}. Rücknahme fehlgeschlagen: {rollback}"))?;
        return Err(error);
    }
    Ok(true)
}

fn migration(path: &str) -> Option<(&str, &str)> {
    let (dir, filename) = path.rsplit_once('/')?;
    let name = filename.strip_suffix(".py")?;
    ((dir == "migrations" || dir.ends_with("/migrations")) && !name.starts_with('_')).then_some((dir, name))
}

/// Nur betroffene Apps prüfen. Migrationen werden als Git-Blobs gelesen und nie ausgeführt.
fn migration_conflict(cwd: &Path, head: &str, tree: &str) -> Result<bool, String> {
    let changes = entries(&run(cwd, &["diff", "--name-only", "--no-renames", "-z", head, tree])?);
    let dirs: BTreeSet<_> = changes.iter().filter_map(|path| migration(path).map(|(dir, _)| dir)).collect();
    for dir in dirs {
        let files = entries(&run(
            cwd,
            &["--literal-pathspecs", "ls-tree", "-z", "--name-only", tree, "--", &format!("{dir}/")],
        )?);
        let names: BTreeSet<_> = files.iter().filter_map(|path| migration(path).map(|(_, name)| name)).collect();
        let mut numbers = BTreeSet::new();
        let mut leaves = names.clone();
        for name in &names {
            let number = name.split('_').next().unwrap_or_default();
            if number.bytes().all(|b| b.is_ascii_digit()) && !numbers.insert(number.trim_start_matches('0')) {
                return Ok(true);
            }
            let source = run(cwd, &["show", &format!("{tree}:{dir}/{name}.py")])?;
            let source =
                source.lines().map(|line| line.split('#').next().unwrap_or_default()).collect::<Vec<_>>().join("\n");
            let Some((_, deps)) = source.split_once("dependencies") else { continue };
            let deps = deps.split(']').next().unwrap_or_default();
            let app = dir.rsplit('/').nth(1);
            let mut values = deps.split(['\'', '"']).skip(1).step_by(2);
            while let Some(label) = values.next() {
                let Some(parent) = values.next() else { break };
                if app.is_none() || app == Some(label) {
                    leaves.remove(parent);
                }
            }
        }
        if leaves.len() > 1 {
            return Ok(true);
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde::Deserialize;
    use std::collections::BTreeMap;
    use std::fs;

    #[derive(Deserialize)]
    struct Case {
        name: String,
        target: BTreeMap<String, Option<String>>,
        #[serde(default)]
        open: BTreeMap<String, String>,
        result: String,
    }

    #[test]
    fn shared_worker_cases() -> Result<(), String> {
        let cases: Vec<Case> = serde_json::from_str(include_str!("../sync_cases.json")).map_err(|e| e.to_string())?;
        for case in cases {
            let repo = Repo::new()?;
            repo.write("file", "base")?;
            repo.write(".gitignore", "cache")?;
            repo.commit()?;
            let before = repo.run(&["rev-parse", "HEAD"])?;
            repo.run(&["checkout", "--detach", &before])?;
            for (file, value) in &case.target {
                if let Some(data) = value {
                    repo.write(file, data)?;
                    repo.run(&["add", "-f", file])?;
                } else {
                    repo.run(&["rm", file])?;
                }
            }
            repo.commit()?;
            repo.run(&["update-ref", "refs/remotes/origin/stable", "HEAD"])?;
            repo.run(&["checkout", "task"])?;
            for (file, data) in &case.open {
                repo.write(file, data)?;
            }
            if case.name == "index.lock" {
                repo.write(".git/index.lock", "")?;
            }
            let outcome = match merge(&repo.0, "origin/stable") {
                Ok(true) => "success",
                Ok(false) => "conflict",
                Err(_) => "error",
            };
            assert_eq!(outcome, case.result, "{}", case.name);
            assert!(!repo.0.join(".git/MERGE_HEAD").exists());
            if outcome != "error" {
                assert_eq!(repo.run(&["status", "--porcelain"])?, "");
            }
            if outcome == "success" {
                repo.run(&["merge-base", "--is-ancestor", "origin/stable", "HEAD"])?;
                for (file, value) in &case.target {
                    let path = repo.0.join(file);
                    if let Some(data) = value {
                        assert_eq!(fs::read_to_string(path).map_err(|e| e.to_string())?, *data);
                    } else {
                        assert!(!path.exists());
                    }
                }
            } else {
                let parent = if case.name == "index.lock" { "HEAD" } else { "HEAD^" };
                assert_eq!(repo.run(&["rev-parse", parent])?, before);
                if !case.open.contains_key("file") {
                    assert_eq!(repo.run(&["show", "HEAD:file"])?, "base");
                }
            }
            for (file, data) in case.open {
                assert_eq!(fs::read_to_string(repo.0.join(file)).map_err(|e| e.to_string())?, data);
            }
        }
        Ok(())
    }

    #[test]
    fn clean_merge_preserves_both_sides() -> Result<(), String> {
        let repo = Repo::new()?;
        repo.write("task", "local")?;
        repo.commit()?;
        repo.target("base", "remote")?;
        assert!(merge(&repo.0, "origin/stable")?);
        assert_eq!(repo.run(&["show", "HEAD:task"])?, "local");
        assert_eq!(repo.run(&["show", "HEAD:base"])?, "remote");
        assert_eq!(repo.run(&["rev-parse", "HEAD^2"])?, repo.run(&["rev-parse", "origin/stable"])?);
        Ok(())
    }

    #[test]
    fn conflict_keeps_previously_open_files_and_clean_index() -> Result<(), String> {
        let repo = Repo::new()?;
        repo.write("file", "local")?;
        repo.commit()?;
        repo.target("file", "remote")?;
        repo.write("open", "saved")?;
        let before = repo.run(&["rev-parse", "HEAD"])?;
        assert!(!merge(&repo.0, "origin/stable")?);
        assert_eq!(repo.run(&["rev-parse", "HEAD^"])?, before);
        assert_eq!(repo.run(&["show", "HEAD:open"])?, "saved");
        assert_eq!(repo.run(&["show", "HEAD:file"])?, "local");
        assert_eq!(repo.run(&["status", "--porcelain"])?, "");
        assert!(repo.run(&["rev-parse", "--verify", "MERGE_HEAD"]).is_err());
        Ok(())
    }

    #[test]
    fn migration_collisions_leave_head_untouched() -> Result<(), String> {
        for other in ["0002_other", "0003_other"] {
            let repo = Repo::new()?;
            repo.write("app/migrations/0001_init.py", "dependencies = []")?;
            repo.commit()?;
            let data = "dependencies = [('app', '0001_init')]";
            repo.write("app/migrations/0002_task.py", data)?;
            repo.commit()?;
            repo.target(&format!("app/migrations/{other}.py"), data)?;
            let before = repo.run(&["rev-parse", "HEAD"])?;
            assert!(!merge(&repo.0, "origin/stable")?);
            assert_eq!(repo.run(&["rev-parse", "HEAD"])?, before);
            assert_eq!(repo.run(&["status", "--porcelain"])?, "");
        }
        Ok(())
    }

    #[test]
    fn linear_migrations_and_other_apps_merge_without_cli() -> Result<(), String> {
        let repo = Repo::new()?;
        repo.write("app/migrations/0001_init.py", "dependencies = []")?;
        repo.commit()?;
        repo.write("other/migrations/0002_task.py", "dependencies = []")?;
        repo.commit()?;
        repo.target("app/migrations/0002_target.py", "dependencies = (('app', '0001_init'),)")?;
        assert!(merge(&repo.0, "origin/stable")?);
        Ok(())
    }

    #[test]
    fn missing_target_keeps_uncommitted_changes() -> Result<(), String> {
        let repo = Repo::new()?;
        repo.write("local", "work")?;
        assert!(merge(&repo.0, "origin/stable").is_err());
        assert_eq!(repo.run(&["status", "--porcelain"])?, "?? local");
        Ok(())
    }

    #[test]
    fn blocked_checkout_keeps_ignored_files() -> Result<(), String> {
        let repo = Repo::new()?;
        repo.write(".gitignore", "cache")?;
        repo.commit()?;
        repo.target("cache", "remote")?;
        repo.write("cache", "local")?;
        let before = repo.run(&["rev-parse", "HEAD"])?;
        assert!(merge(&repo.0, "origin/stable").is_err());
        assert_eq!(repo.run(&["rev-parse", "HEAD"])?, before);
        assert_eq!(fs::read_to_string(repo.0.join("cache")).map_err(|e| e.to_string())?, "local");
        Ok(())
    }

    struct Repo(std::path::PathBuf);

    impl Drop for Repo {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    impl Repo {
        fn new() -> Result<Self, String> {
            let path = std::env::temp_dir().join(crate::procs::random()?);
            fs::create_dir(&path).map_err(|e| e.to_string())?;
            let repo = Self(path);
            repo.run(&["init", "-q", "-b", "task"])?;
            repo.run(&["config", "user.name", "test"])?;
            repo.run(&["config", "user.email", "test@example.org"])?;
            repo.run(&["commit", "--allow-empty", "-m", "basis"])?;
            Ok(repo)
        }

        fn run(&self, args: &[&str]) -> Result<String, String> {
            let output = crate::git::git(&self.0, args);
            if output.ok() { Ok(output.out.trim().into()) } else { Err(output.err) }
        }

        fn write(&self, name: &str, data: &str) -> Result<(), String> {
            let file = self.0.join(name);
            fs::create_dir_all(file.parent().ok_or("Dateipfad fehlt")?).map_err(|e| e.to_string())?;
            fs::write(file, data).map_err(|e| e.to_string())
        }

        fn commit(&self) -> Result<(), String> {
            self.run(&["add", "-A"])?;
            self.run(&["commit", "-m", "update"])?;
            Ok(())
        }

        fn target(&self, name: &str, data: &str) -> Result<(), String> {
            self.run(&["checkout", "--detach", "HEAD^"])?;
            self.write(name, data)?;
            self.run(&["add", "-f", name])?;
            self.commit()?;
            self.run(&["update-ref", "refs/remotes/origin/stable", "HEAD"])?;
            self.run(&["checkout", "task"])?;
            Ok(())
        }
    }
}
