//! Ändernde Befehle: feste Aktionen mit Rückfrage und Protokoll.

use std::{
    fs::{self, File, OpenOptions},
    io::{self, BufRead, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::Path,
    thread,
    time::{Duration, Instant},
};

use crate::{
    checks::db_info,
    config::Config,
    docker::{Docker, Listed},
    probe::probe,
    protocol::Ergebnis,
};

pub const PG_DUMP: [&str; 6] = ["pg_dump", "-U", "kikokon", "-d", "kikokon", "--format=custom"];

pub struct Options {
    pub dry_run: bool,
    pub yes: bool,
}

/// Ergebnis samt festem Text für Ausgabe und Protokoll.
pub type Outcome = (Ergebnis, String);

pub fn failed(text: impl Into<String>) -> Outcome {
    (Ergebnis::Fehler, text.into())
}

pub fn find(config: &Config, docker: &Docker, service: &str) -> Result<Listed, String> {
    let name = format!("{}{service}", config.prefix);
    let list = docker.list(&config.prefix)?;
    list.into_iter().find(|container| container.name() == name).ok_or_else(|| format!("Container {name} gibt es nicht"))
}

/// Nur `j`, `ja`, `y` oder `yes` gilt als Zustimmung, auch ein Ende der Eingabe bricht ab.
pub fn confirmed(options: &Options, question: &str) -> bool {
    if options.yes {
        return true;
    }
    print!("{question} [j/N] ");
    let _ = io::stdout().flush();
    let mut answer = String::new();
    let read = io::stdin().lock().read_line(&mut answer);
    println!();
    read.is_ok() && matches!(answer.trim().to_lowercase().as_str(), "j" | "ja" | "y" | "yes")
}

pub fn container(config: &Config, docker: &Docker, action: &str, service: &str, options: &Options) -> Outcome {
    let container = match find(config, docker, service) {
        Ok(container) => container,
        Err(error) => return failed(error),
    };
    let name = container.name();
    if action == "start" && container.state == "running" {
        return (Ergebnis::Ok, format!("{name} läuft bereits"));
    }
    println!("{name}: {action} (Zustand jetzt: {})", container.state);
    if options.dry_run {
        return (Ergebnis::Ok, "Nur angezeigt".into());
    }
    let question = match service {
        "backend" => "Laufende KI-Läufe und Migrationen werden dabei unterbrochen. Fortfahren?",
        "postgres" => "Das Backend verliert dabei kurz die Datenbank. Fortfahren?",
        _ => "Fortfahren?",
    };
    if !confirmed(options, question) {
        return (Ergebnis::Abgebrochen, "Nicht bestätigt".into());
    }
    if let Err(error) = docker.act(name, action) {
        return failed(error);
    }
    match wait_ready(config, docker, service) {
        Ok(()) => (Ergebnis::Ok, format!("{name} läuft")),
        Err(error) => failed(format!("{name} ist nach {} s nicht bereit: {error}", config.start_timeout.as_secs())),
    }
}

/// Container läuft, besteht seine eigene Prüfung und der Dienst antwortet, soweit konfiguriert.
pub fn ready(config: &Config, docker: &Docker, service: &str) -> Result<(), String> {
    let container = find(config, docker, service)?;
    if container.state != "running" {
        return Err(format!("Zustand {}", container.state));
    }
    if container.healthy() == Some(false) {
        return Err("eigene Prüfung noch nicht bestanden".into());
    }
    // Antwortet der Dienst selbst, muss die eigene Prüfung nicht mehr abgewartet werden: Podman führt sie nur mit systemd aus.
    match (service, &config.health_url, &config.ui_url) {
        ("backend", Some(url), _) => probe(url, config.timeout, true).result,
        ("frontend", _, Some(url)) => probe(url, config.timeout, false).result,
        _ if container.starting() => Err("eigene Prüfung läuft noch".into()),
        _ => Ok(()),
    }
}

fn wait_ready(config: &Config, docker: &Docker, service: &str) -> Result<(), String> {
    let deadline = Instant::now() + config.start_timeout;
    loop {
        match ready(config, docker, service) {
            Err(error) if Instant::now() >= deadline => return Err(error),
            Err(_) => thread::sleep(Duration::from_millis(500)),
            Ok(()) => return Ok(()),
        }
    }
}

/// Zieht im laufenden Betrieb eine geprüfte Kopie und gibt sie auf der Standardausgabe aus.
const SQLITE_SCRIPT: &str = r#"
import os, shutil, sqlite3, sys, tempfile
out = os.dup(1); os.dup2(2, 1)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
from django.conf import settings
name = str(settings.DATABASES["default"]["NAME"])
with tempfile.TemporaryDirectory(dir=os.path.dirname(name)) as folder:
    copy = os.path.join(folder, "copy.sqlite3")
    source, target = sqlite3.connect(name), sqlite3.connect(copy)
    source.backup(target)
    ok = target.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    target.close()
    if not ok:
        sys.exit(3)
    with open(copy, "rb") as data, os.fdopen(out, "wb") as stream:
        shutil.copyfileobj(data, stream)
"#;

pub fn backup(config: &Config, docker: &Docker, dir: &Path, options: &Options) -> Outcome {
    let backend = match find(config, docker, "backend") {
        Ok(container) if container.state == "running" => container,
        Ok(_) => return failed("Backend läuft nicht. Sicherung dann laut Runbook mit docker cp"),
        Err(error) => return failed(error),
    };
    let info = match db_info(config, docker, backend.name()) {
        Ok(info) => info,
        Err(_) => return failed("Python-Umgebung startet nicht. Sicherung dann laut Runbook"),
    };
    let (container, cmd, suffix, magic): (_, &[&str], _, &[u8]) = match info.engine.as_str() {
        "sqlite" => (backend, &["python", "-c", SQLITE_SCRIPT], "sqlite3", b"SQLite format 3\0"),
        "postgresql" => match find(config, docker, "postgres") {
            Ok(container) if container.state == "running" => (container, &PG_DUMP, "dump", b"PGDMP"),
            _ => return failed("Die Datenbank liegt außerhalb dieses Stacks und wird dort gesichert"),
        },
        _ => return failed("Unbekannte Datenbank"),
    };
    let file = format!("kikokon-{}.{suffix}", jiff::Timestamp::now().strftime("%Y%m%dT%H%M%SZ"));
    println!("Sicherung nach {}", dir.join(&file).display());
    if options.dry_run {
        return (Ergebnis::Ok, "Nur angezeigt".into());
    }
    if !confirmed(options, "Die Datei enthält alle Daten von KIKokon. Fortfahren?") {
        return (Ergebnis::Abgebrochen, "Nicht bestätigt".into());
    }
    // Erst nach vollständigem Empfang bekommt die Datei ihren endgültigen Namen.
    let part = dir.join(format!("{file}.teil"));
    let result = receive(docker, container.name(), cmd, magic, &part)
        .and_then(|size| fs::rename(&part, dir.join(&file)).map(|()| size).map_err(|error| error.to_string()));
    match result {
        Ok(size) => (Ergebnis::Ok, format!("Sicherung {file} angelegt ({} KiB)", size.div_ceil(1024))),
        Err(error) => {
            let _ = fs::remove_file(&part);
            failed(format!("Sicherung fehlgeschlagen: {error}"))
        }
    }
}

pub fn receive(docker: &Docker, container: &str, cmd: &[&str], magic: &[u8], part: &Path) -> Result<u64, String> {
    let open = OpenOptions::new().write(true).create_new(true).mode(0o600).open(part);
    let mut file = open.map_err(|error| format!("Zielordner nicht beschreibbar ({})", error.kind()))?;
    // Große Datenbanken brauchen vor dem ersten Byte einige Minuten für Kopie und Prüfung.
    let code = docker.exec(container, cmd, Duration::from_secs(1800), &mut file)?;
    if code != 0 {
        return Err(format!("Exit-Code {code}"));
    }
    file.sync_all().map_err(|error| error.kind().to_string())?;
    let mut head = vec![0; magic.len()];
    let read = File::open(part).and_then(|mut file| file.read_exact(&mut head));
    if read.is_err() || head != magic {
        return Err("Inhalt ist keine Datenbanksicherung".into());
    }
    file.metadata().map(|meta| meta.len()).map_err(|error| error.kind().to_string())
}
