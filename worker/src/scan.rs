//! Secret-Scan mit gitleaks. Regeln und Ausnahmen kommen aus dem Zielbranch, nie aus dem Worktree.

use std::path::Path;
use std::time::Duration;

use serde_json::{Value, json};

use crate::git::{self, git, git_env, line};
use crate::http::App;
use crate::procs::{self, tail};

const FOUND: i32 = 3;
const DEFAULT_RULES: &str = "[extend]\nuseDefault = true\n";
const IDENTITY: [(&str, &str); 4] = [
    ("GIT_AUTHOR_NAME", "KIKokon Secret-Scan"),
    ("GIT_AUTHOR_EMAIL", "secret-scan@example.org"),
    ("GIT_COMMITTER_NAME", "KIKokon Secret-Scan"),
    ("GIT_COMMITTER_EMAIL", "secret-scan@example.org"),
];

pub struct Scan {
    /// `clean`, `findings`, `error` oder `unavailable`
    pub state: &'static str,
    pub message: String,
    pub findings: Vec<Value>,
}

impl Scan {
    fn failed(state: &'static str, message: String) -> Self {
        Scan { state, message, findings: Vec::new() }
    }

    pub fn clean(&self) -> bool {
        self.state == "clean"
    }

    /// Antwort; ein Fund heißt je nach Fundort `current` oder `history`.
    pub fn view(&self, found: &'static str) -> Value {
        let state = if self.state == "findings" { found } else { self.state };
        json!({"state": state, "message": self.message, "findings": self.findings})
    }

    pub fn lines(&self) -> String {
        let line = |f: &Value| {
            let text = |key: &str| f[key].as_str().unwrap_or_default().to_string();
            format!("- {}:{} (Commit {}, Regel {}, Wert ***)", text("file"), f["line"], text("commit7"), text("rule"))
        };
        match self.findings.is_empty() {
            true => self.message.clone(),
            false => self.findings.iter().map(line).collect::<Vec<_>>().join("\n"),
        }
    }
}

/// Prüft jeden Commit in `from..to`.
pub fn commits(app: &App, repo: &Path, base: &str, from: &str, to: &str) -> Scan {
    let range = format!("{from}..{to}");
    let folder = match procs::random() {
        Ok(name) => app.config.state_dir.join(format!("scan-{name}")),
        Err(error) => return Scan::failed("error", error),
    };
    // Ein unlesbarer Bereich darf nicht als „ohne Fund“ gelten.
    if from.is_empty() || to.is_empty() || !git(repo, &["rev-list", "--count", &range]).ok() {
        return Scan::failed("error", "Der zu prüfende Stand ist nicht lesbar.".into());
    }
    let result = run(app, repo, base, &range, &folder);
    let _ = std::fs::remove_dir_all(folder);
    result.unwrap_or_else(|e| Scan::failed("error", format!("Secret-Scan nicht möglich: {e}")))
}

fn run(app: &App, repo: &Path, base: &str, range: &str, folder: &Path) -> std::io::Result<Scan> {
    procs::private_dir(folder)?;
    let from_base = |name: &str| git(repo, &["cat-file", "blob", &format!("origin/{base}:{name}")]);
    let rules = from_base(".gitleaks.toml");
    procs::replace_file(&folder.join("regeln.toml"), if rules.ok() { &rules.out } else { DEFAULT_RULES }.as_bytes())?;
    procs::replace_file(&folder.join(".gitleaksignore"), from_base(".gitleaksignore").out.as_bytes())?;
    let report = folder.join("bericht.json");
    let mut command = procs::command(&app.config.gitleaks_bin);
    git::clean_environment(&mut command);
    command.args(["git", "--no-banner", "--log-level=error", "--redact=100", "--ignore-gitleaks-allow"]);
    command.args(["--report-format=json", &format!("--exit-code={FOUND}")]);
    command.arg("--report-path").arg(&report).arg("--config").arg(folder.join("regeln.toml"));
    command.arg("--gitleaks-ignore-path").arg(folder);
    // `--text`: Attribute aus dem Worktree dürfen keine Datei als binär ausblenden.
    command.arg(format!("--log-opts=--text --no-textconv --no-ext-diff {range}"));
    // Das .git-Verzeichnis als Quelle: Im Worktree würde gitleaks eine dortige .gitleaksignore beachten.
    let result = procs::run(command.arg(repo.join(".git")), Duration::from_secs(300));
    if result.code == 127 {
        return Ok(Scan::failed("unavailable", "gitleaks ist auf diesem Worker nicht installiert.".into()));
    }
    let found: Option<Vec<Value>> = procs::read_file(&report).ok().and_then(|text| serde_json::from_slice(&text).ok());
    Ok(match (result.code, found) {
        (0, Some(found)) if found.is_empty() => Scan { state: "clean", message: String::new(), findings: Vec::new() },
        (FOUND, Some(found)) if !found.is_empty() => {
            Scan { state: "findings", message: String::new(), findings: found.iter().take(50).map(finding).collect() }
        }
        (code, _) => {
            Scan::failed("error", format!("gitleaks endete mit Code {code}: {}", tail(result.err.trim(), 300)))
        }
    })
}

fn finding(item: &Value) -> Value {
    let commit = item["Commit"].as_str().unwrap_or_default();
    json!({
        "commit": commit, "commit7": procs::head(commit, 7), "file": item["File"], "line": item["StartLine"],
        "rule": item["RuleID"], "value": "***",
    })
}

/// Prüft einen Dateistand so, als käme er in einem einzigen Commit auf den Abzweigpunkt.
pub fn tree(app: &App, repo: &Path, base: &str, merge_base: &str, tree: &str) -> Scan {
    let probe = git_env(repo, &["commit-tree", tree, "-p", merge_base, "-m", "secret-scan"], &IDENTITY);
    commits(app, repo, base, merge_base, probe.out.trim())
}

/// Aktueller Stand des Worktrees samt offener Dateien, ohne dessen Index zu verändern
pub fn open_tree(app: &App, cwd: &Path) -> Result<String, String> {
    let index = line(cwd, &["rev-parse", "--path-format=absolute", "--git-path", "index"]);
    let copy = app.config.state_dir.join(format!("index-{}", procs::random()?));
    procs::read_file(Path::new(&index))
        .and_then(|data| procs::replace_file(&copy, &data))
        .map_err(|e| format!("Index nicht lesbar: {e}"))?;
    let name = copy.to_string_lossy();
    let environment = [("GIT_INDEX_FILE", name.as_ref())];
    let added = git_env(cwd, &["add", "-A"], &environment);
    let tree = git_env(cwd, &["write-tree"], &environment);
    let _ = std::fs::remove_file(&copy);
    if added.ok() && tree.ok() {
        Ok(tree.out.trim().into())
    } else {
        Err(format!("Stand des Worktrees nicht ermittelbar: {}", tail(added.err.trim(), 300)))
    }
}
