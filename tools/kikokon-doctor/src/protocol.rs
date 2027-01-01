//! Protokolldatei (JSON Lines), Vertrag: `contracts/doctor/protokoll.example.jsonl`.

use std::{
    fs::{OpenOptions, Permissions},
    io::{self, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::Path,
};

use serde::Serialize;

pub const MAX_LINE: usize = 4096;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Ergebnis {
    Ok,
    Fehler,
    Abgebrochen,
}

#[derive(Debug, Serialize)]
pub struct Entry {
    pub ts: String,
    pub source: &'static str,
    pub command: String,
    pub dry_run: bool,
    pub result: Ergebnis,
    pub exit_code: u8,
    pub message: String,
}

impl Entry {
    pub fn new(command: String, dry_run: bool, result: Ergebnis, exit_code: u8, message: String) -> Self {
        let ts = jiff::Timestamp::now().strftime("%Y-%m-%dT%H:%M:%SZ").to_string();
        Self { ts, source: "rust", command, dry_run, result, exit_code, message }
    }
}

/// Öffnet, hängt genau eine Zeile mit einem Schreibaufruf an und schließt wieder. So lässt sich die Datei jederzeit verschieben.
pub fn append(path: &Path, mut entry: Entry) -> io::Result<()> {
    let mut line = serde_json::to_string(&entry)?;
    while line.len() >= MAX_LINE {
        // Mindestens so viele Zeichen streichen, wie die Zeile zu lang ist; ein Zeichen belegt höchstens 6 Byte.
        let excess = (line.len() + 1 - MAX_LINE).div_ceil(6);
        let keep = entry.message.chars().count().saturating_sub(excess);
        entry.message = entry.message.chars().take(keep).collect();
        line = serde_json::to_string(&entry)?;
    }
    line.push('\n');
    let new = !path.exists();
    let mut file = OpenOptions::new().append(true).create(true).mode(0o660).open(path)?;
    if new {
        // Unabhängig von der umask: Alle in der Gruppe sollen protokollieren können, nicht nur der erste Aufrufer.
        file.set_permissions(Permissions::from_mode(0o660))?;
    }
    file.write_all(line.as_bytes())
}

#[cfg(test)]
mod tests {
    use std::collections::HashSet;

    use super::*;

    fn temp(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("kikokon-protocol-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir.join("doctor.jsonl")
    }

    fn entry(message: &str) -> Entry {
        Entry::new("doctor check".into(), false, Ergebnis::Ok, 0, message.into())
    }

    fn lines(path: &Path) -> Vec<serde_json::Value> {
        std::fs::read_to_string(path).unwrap().lines().map(|line| serde_json::from_str(line).unwrap()).collect()
    }

    #[test]
    fn felder_und_typen_wie_in_der_beispieldatei() {
        let path = temp("felder");
        append(&path, entry("Alle Punkte ok")).unwrap();
        let shape = |value: &serde_json::Value| -> HashSet<(String, std::mem::Discriminant<serde_json::Value>)> {
            value.as_object().unwrap().iter().map(|(k, v)| (k.clone(), std::mem::discriminant(v))).collect()
        };
        // dry_run true/false haben dieselbe Discriminant (Bool)
        for line in include_str!("../../../contracts/doctor/protokoll.example.jsonl").lines() {
            assert_eq!(shape(&serde_json::from_str(line).unwrap()), shape(&lines(&path)[0]));
        }
        let ts = lines(&path)[0]["ts"].as_str().unwrap().to_owned();
        assert!(ts.len() == 20 && ts.ends_with('Z'), "{ts}");
    }

    #[test]
    fn haengt_an_und_legt_nach_dem_verschieben_neu_an() {
        let path = temp("verschieben");
        append(&path, entry("eins")).unwrap();
        append(&path, entry("zwei")).unwrap();
        assert_eq!(lines(&path).len(), 2);
        std::fs::rename(&path, path.with_extension("alt")).unwrap();
        append(&path, entry("drei")).unwrap();
        assert_eq!(lines(&path)[0]["message"], "drei");
    }

    #[test]
    fn kuerzt_lange_texte_auf_4_kib_und_bleibt_gueltig() {
        let path = temp("lang");
        // Umlaute und Anführungszeichen: Mehrbyte-Zeichen und JSON-Escapes zählen mit.
        append(&path, entry(&"ä\"\n".repeat(5000))).unwrap();
        let raw = std::fs::read(&path).unwrap();
        assert!(raw.len() <= MAX_LINE && raw.len() > MAX_LINE - 16, "{}", raw.len());
        assert!(lines(&path)[0]["message"].as_str().unwrap().starts_with("ä\"\nä"));
    }
}
