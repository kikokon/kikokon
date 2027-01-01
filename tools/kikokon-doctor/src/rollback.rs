use std::fmt::Write;

use regex_lite::Regex;
use serde::Deserialize;

use crate::{
    bericht,
    config::Config,
    delegate,
    protocol::{Entry, Ergebnis},
    report::Stufe,
};

#[derive(Deserialize)]
struct History {
    result: Stufe,
    reason: String,
    #[serde(default)]
    configured_tag: String,
    running_commit: String,
    current: Option<State>,
    previous: Option<State>,
    level: String,
    migrations: Vec<Migration>,
}

#[derive(Deserialize)]
struct State {
    status: String,
    tag: String,
    commit: String,
    images: std::collections::BTreeMap<String, String>,
}

#[derive(Deserialize)]
struct Migration {
    path: String,
    level: String,
}

pub fn execute(config: &Config, candidate: Option<&str>) -> u8 {
    let json = delegate::rollback_json(config);
    let (code, text) = render(json.as_deref(), candidate, |name| std::env::var(name).ok());
    print!("{text}");
    let message = match code {
        0 => "Prod-Historie geprüft",
        1 => "Warnung zu Migrationen",
        2 => "Image fehlt",
        _ => "Rollback nicht prüfbar → Runbook Zurückrollen",
    };
    let entry = Entry::new("doctor rollback".into(), false, Ergebnis::Ok, code, message.into());
    if config.readonly || config.log.is_none() {
        // Im Wächter ist das Protokoll-Volume nur lesbar.
        if let Ok(line) = serde_json::to_string(&entry) {
            eprintln!("{line}");
        }
    } else {
        crate::log(config, entry);
    }
    code
}

fn valid_tag(value: &str) -> bool {
    Regex::new(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$").is_ok_and(|re| re.is_match(value))
}

fn valid_commit(value: &str) -> bool {
    value.len() == 40 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

impl State {
    fn describe(&self, label: &str, text: &mut String) -> Option<()> {
        let status = match self.status.as_str() {
            "CONFIRMED" => "bestätigt",
            "UNVERIFIED" => "unbestätigt (UNVERIFIED)",
            "PENDING" => "unbestätigt (PENDING)",
            _ => return None,
        };
        let _ = writeln!(text, "{label} ({status})");
        if valid_commit(&self.commit) {
            let _ = writeln!(text, "  Commit {}", self.commit);
        }
        if valid_tag(&self.tag) {
            let _ = writeln!(text, "  Tag {}", self.tag);
        }
        if !self.images.is_empty() {
            let pattern = Regex::new(r"^[a-zA-Z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[a-f0-9]{64}$").ok()?;
            for name in ["backend", "frontend"] {
                let image = self.images.get(name).filter(|image| pattern.is_match(image))?;
                let _ = writeln!(text, "  {name} {image}");
            }
        }
        Some(())
    }
}

impl History {
    fn describe(&self) -> Option<(u8, String)> {
        let mut text = String::new();
        if let Some(current) = &self.current {
            current.describe("Aktueller Prod-Stand", &mut text)?;
        }
        if let Some(previous) = &self.previous {
            previous.describe("Voriger Prod-Stand", &mut text)?;
        }
        let code = match self.result {
            Stufe::Ok | Stufe::Warnung => {
                let current = self.current.as_ref()?;
                let previous = self.previous.as_ref()?;
                if current.status == "PENDING" || previous.status == "PENDING" {
                    return None;
                }
                if self.level.is_empty() {
                    if current.status != "CONFIRMED"
                        || previous.status != "CONFIRMED"
                        || current.images.is_empty()
                        || current.images == previous.images
                        || previous.images.is_empty()
                    {
                        return None;
                    }
                    text.push_str(
                        "Digestpaar laut Prod-Historie. Registry und laufende Pins vor der Freigabe prüfen.\n",
                    );
                } else {
                    if !valid_tag(&previous.tag) || !matches!(self.level.as_str(), "NONE" | "ADDITIVE" | "WARN") {
                        return None;
                    }
                    let _ = writeln!(text, "Beide Images in der Registry vorhanden. Migrationen {}", self.level);
                    for migration in &self.migrations {
                        if !matches!(migration.level.as_str(), "WARN" | "ADDITIVE")
                            || !migration.path.bytes().all(|b| b.is_ascii_alphanumeric() || b"/_.-".contains(&b))
                        {
                            return None;
                        }
                        let _ = writeln!(text, "  {} {}", migration.level, migration.path);
                    }
                }
                if self.result == Stufe::Warnung {
                    text.push_str("Warnung: Schema-Verträglichkeit prüfen und ausdrücklich bestätigen.\n");
                    1
                } else {
                    0
                }
            }
            Stufe::Fehler => {
                text.push_str("Image fehlt in der Registry.\n");
                2
            }
            Stufe::NichtPruefbar => {
                if matches!(
                    self.reason.as_str(),
                    "Registry nicht erreichbar."
                        | "Datenbank nicht erreichbar."
                        | "Laufender Commit und Prod-Historie stimmen nicht überein."
                        | "Vollständiges Digestpaar fehlt."
                        | "Prod-Deployment ausstehend."
                        | "Keine eindeutige aktive Prod-Stage."
                        | "Keine Prod-Historie."
                        | "Kein abweichender Prod-Stand belegt."
                        | "Deployment-Verfahren hat gewechselt."
                        | "Digest-Deployment unbestätigt."
                        | "Deployment-Konfiguration ungültig."
                ) {
                    let _ = writeln!(text, "{}", self.reason);
                }
                3
            }
        };
        Some((code, text))
    }
}

fn render(json: Option<&str>, candidate: Option<&str>, env: impl Fn(&str) -> Option<String>) -> (u8, String) {
    let history = json.and_then(|data| serde_json::from_str::<History>(data).ok());
    let (code, mut text) = history.as_ref().and_then(History::describe).unwrap_or((3, String::new()));
    let tag = env("KIKOKON_IMAGE_TAG")
        .filter(|tag| valid_tag(tag))
        .or_else(|| history.as_ref().map(|h| h.configured_tag.clone()).filter(|tag| valid_tag(tag)));
    if let Some(tag) = tag {
        let _ = writeln!(text, "Eingestellter Tag {tag}");
    }
    let running = history
        .as_ref()
        .map(|h| h.running_commit.clone())
        .filter(|sha| valid_commit(sha))
        .or_else(|| env("CI_COMMIT_SHA").filter(|sha| valid_commit(sha)));
    if let Some(sha) = running {
        let _ = writeln!(text, "Laufender Commit {sha}");
    }
    if code == 3 {
        text.push_str("Rollback nicht prüfbar.\n");
        if history.as_ref().is_none_or(|h| h.previous.is_none()) {
            text.push_str("Rollback-Ziel unbekannt.\n");
            if let Some(tag) = candidate.filter(|tag| valid_tag(tag)) {
                let _ = writeln!(text, "Tag {tag} (unbelegter Kandidat)");
            }
        }
    }
    let _ = writeln!(text, "\nRunbook – {}", bericht::abschnitt("zurueckrollen"));
    (code, text)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rollback_digestpaar_und_ausstehender_versuch() {
        let state = |digit: &str| {
            serde_json::json!({
                "status":"CONFIRMED", "commit":"", "tag":"",
                "images": {
                    "backend":format!("example.org:5000/backend@sha256:{}", digit.repeat(64)),
                    "frontend":format!("example.org:5000/frontend@sha256:{}", digit.repeat(64))
                }
            })
        };
        let mut json = serde_json::json!({
            "result":"ok", "reason":"", "running_commit":"", "level":"", "migrations":[],
            "current":state("a"), "previous":state("b")
        });
        let (code, text) = render(Some(&json.to_string()), None, |_| None);
        assert_eq!(code, 0);
        assert_eq!(text.matches("@sha256:").count(), 4);
        json["current"]["status"] = "PENDING".into();
        json["result"] = "nicht_pruefbar".into();
        let (code, text) = render(Some(&json.to_string()), None, |_| None);
        assert_eq!(code, 3);
        assert!(text.contains("unbestätigt (PENDING)"));
    }

    #[test]
    fn rollback_ohne_quelle_zeigt_nur_umgebung_und_anleitung() {
        let (code, text) = render(None, None, |name| (name == "CI_COMMIT_SHA").then(|| "a".repeat(40)));
        assert_eq!(code, 3);
        assert!(text.contains(&"a".repeat(40)));
        assert!(text.contains("Rollback-Ziel unbekannt"));
        assert!(text.contains("Zurückrollen"));
    }

    #[test]
    fn rollback_unerreichbare_datenbank_zeigt_tag_aus_dem_backend() {
        let json = serde_json::json!({
            "result":"nicht_pruefbar", "reason":"Datenbank nicht erreichbar.",
            "configured_tag":"v2", "running_commit":"", "level":"", "migrations":[],
            "current":null, "previous":null
        });
        let (code, text) = render(Some(&json.to_string()), None, |_| None);
        assert_eq!(code, 3);
        assert!(text.contains("Eingestellter Tag v2"));
        assert!(text.contains("Datenbank nicht erreichbar"));
    }

    #[test]
    fn rollback_watchtower_zeigt_warnung_und_unbestaetigte_tags() {
        let json = serde_json::json!({
            "result": "warnung", "reason": "", "running_commit": "", "level": "WARN",
            "current": {"status": "UNVERIFIED", "commit": "a".repeat(40), "tag": "v2", "images": {}},
            "previous": {"status": "UNVERIFIED", "commit": "b".repeat(40), "tag": "v1", "images": {}},
            "migrations": [{"path":"app/migrations/0002.py","level":"WARN"}]
        });
        let (code, text) = render(Some(&json.to_string()), None, |_| None);
        assert_eq!(code, 1);
        assert!(text.contains("v2") && text.contains("v1"));
        assert!(text.contains("Aktueller Prod-Stand (unbestätigt (UNVERIFIED))"));
        assert!(text.contains("Voriger Prod-Stand (unbestätigt (UNVERIFIED))"));
        assert!(text.contains("0002.py") && text.contains("WARN"));
    }

    #[test]
    fn rollback_ungueltige_antwort_und_ungueltiger_tag_bleiben_vertraulich() {
        let value = ["test", "wert"].join(" ");
        let (code, text) = render(Some(&value), Some(&value), |_| Some(value.clone()));
        assert_eq!(code, 3);
        assert!(!text.contains(&value));
        assert!(text.contains("Zurückrollen"));
    }
}
