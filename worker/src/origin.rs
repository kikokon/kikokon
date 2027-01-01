//! Adresse, die zu einem Klon gehört. Sie kommt aus dem Auftrag (`git_url`), nicht aus dem Klon: Dort könnte ein Job sie
//! auf ein anderes Repo umstellen, für das die Anmeldung des Workers auch gilt.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};

use aws_lc_rs::hmac;
use base64::Engine;
use base64::engine::general_purpose::STANDARD;

use crate::config::Config;
use crate::git::{self, git};
use crate::gitproxy;
use crate::http::App;

const CHANGED: &str = "Die Adresse von origin wurde im Klon geändert. Der Worker holt und veröffentlicht dort nichts, bis ein \
                       Auftrag mit git_url sie wieder herstellt.";
pub const UNCONFIRMED: &str = "Die Adresse dieses Klons ist noch nicht durch einen Auftrag mit git_url bestätigt. Bitte den \
                           Worktree neu vorbereiten.";

/// Übersteht einen Neustart in einer Datei. Jobs können sie ändern, aber nicht mit dem Token des Workers unterschreiben.
pub struct Origins {
    key: hmac::Key,
    file: PathBuf,
    known: Mutex<HashMap<String, String>>,
}

impl Origins {
    pub fn open(config: &Config) -> Self {
        let key = hmac::Key::new(hmac::HMAC_SHA256, format!("origin\0{}", config.token).as_bytes());
        let file = config.state_dir.join("origins.json");
        let saved: HashMap<String, [String; 2]> =
            crate::procs::read_file(&file).ok().and_then(|data| serde_json::from_slice(&data).ok()).unwrap_or_default();
        let genuine = |(repo, [url, tag]): (String, [String; 2])| {
            let tag = STANDARD.decode(tag).ok()?;
            hmac::verify(&key, signed(&repo, &url).as_bytes(), &tag).ok()?;
            Some((repo, url))
        };
        let known = Mutex::new(saved.into_iter().filter_map(genuine).collect());
        Origins { key, file, known }
    }

    fn get(&self, repo: &Path) -> Option<String> {
        self.known.lock().unwrap_or_else(PoisonError::into_inner).get(&*repo.to_string_lossy()).cloned()
    }

    fn remember(&self, repo: &Path, url: &str) -> Result<(), String> {
        let mut known = self.known.lock().unwrap_or_else(PoisonError::into_inner);
        known.insert(repo.to_string_lossy().into(), url.into());
        let tag = |repo: &str, url: &str| STANDARD.encode(hmac::sign(&self.key, signed(repo, url).as_bytes()));
        let saved: HashMap<&String, [String; 2]> =
            known.iter().map(|(repo, url)| (repo, [url.clone(), tag(repo, url)])).collect();
        serde_json::to_vec(&saved)
            .map_err(std::io::Error::other)
            .and_then(|data| crate::procs::replace_file(&self.file, &data))
            .map_err(|e| format!("Adresse des Klons nicht gespeichert: {e}"))
    }
}

fn signed(repo: &str, url: &str) -> String {
    format!("{repo}\0{url}")
}

fn configured(repo: &Path) -> Vec<String> {
    git(repo, &["config", "--local", "--get-all", "remote.origin.url"]).out.lines().map(String::from).collect()
}

/// Merkt sich die Adresse aus dem Auftrag und stellt sie im Klon ein.
pub fn confirm(app: &App, repo: &Path, url: &str) -> Result<(), String> {
    if app.origins.get(repo).as_deref() != Some(url) {
        app.origins.remember(repo, url)?;
    }
    if configured(repo) != [url] && git::audit(repo).is_ok() {
        let result = git(repo, &["config", "--local", "--replace-all", "remote.origin.url", url]);
        if !result.ok() {
            return Err(format!("Adresse des Klons nicht einstellbar: {}", result.err.trim()));
        }
    }
    Ok(())
}

/// Adresse zum Holen und Veröffentlichen. Ohne Auftrag gilt die des Klons nur, wenn dort keine Anmeldung eingesetzt wird.
pub fn address(app: &App, repo: &Path) -> Result<String, String> {
    let now = configured(repo);
    match (app.origins.get(repo), now.as_slice()) {
        (Some(url), [only]) if *only == url => Ok(url),
        (None, [only]) if gitproxy::approved_server(&app.config, only).is_some() => Err(UNCONFIRMED.into()),
        (None, [only]) => app.origins.remember(repo, only).map(|()| only.clone()),
        (None, []) => Err("Der Klon hat kein origin.".into()),
        _ => Err(CHANGED.into()),
    }
}

/// Hat jemand die Adresse geändert, seit der Worker sie kennt?
pub fn unchanged(app: &App, repo: &Path) -> Result<(), String> {
    if app.origins.get(repo).is_none_or(|url| configured(repo) == [url]) { Ok(()) } else { Err(CHANGED.into()) }
}
