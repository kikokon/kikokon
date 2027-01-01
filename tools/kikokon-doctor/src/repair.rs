//! Ändernde Befehle: feste Aktionen mit Rückfrage und Protokoll.

use std::{
    fs::{self, File, OpenOptions},
    io::{self, BufRead, Read, Seek, SeekFrom, Write},
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    process::exit,
    sync::{Arc, Mutex},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

use signal_hook::{
    consts::{SIGHUP, SIGINT, SIGTERM},
    iterator::{Handle, Signals},
};

use crate::{
    checks::db_info,
    config::Config,
    docker::{Docker, Listed},
    probe::probe,
    protocol::{Entry, Ergebnis, append},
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

/// Gemeinsamer Zeitstempel aller Teile einer Sicherung.
pub fn stamp() -> String {
    jiff::Timestamp::now().strftime("%Y%m%dT%H%M%SZ").to_string()
}

pub fn backup(config: &Config, docker: &Docker, dir: &Path, stamp: &str, options: &Options) -> Outcome {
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
    let file = format!("kikokon-{stamp}.{suffix}");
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

/// Neue Datei, die nur ihr Besitzer lesen darf.
fn create(part: &Path) -> Result<File, String> {
    let open = OpenOptions::new().read(true).write(true).create_new(true).mode(0o600).open(part);
    open.map_err(|error| format!("Zielordner nicht beschreibbar ({})", error.kind()))
}

pub fn receive(docker: &Docker, container: &str, cmd: &[&str], magic: &[u8], part: &Path) -> Result<u64, String> {
    let mut file = create(part)?;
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

/// Daten-Volume des mitgelieferten Forgejo: Repos, Einstellungen und bei SQLite die Datenbank.
const FORGEJO_DATA: &str = "/var/lib/gitea";

/// Ob zu diesem Stack ein mitgeliefertes Forgejo gehört.
pub fn has_forgejo(config: &Config, docker: &Docker) -> Result<bool, String> {
    let name = format!("{}forgejo", config.prefix);
    Ok(docker.list(&config.prefix)?.iter().any(|container| container.name() == name))
}

/// Hält Forgejo kurz an, damit Repos und Datenbank zusammenpassen, und startet es in jedem Fall wieder.
pub fn backup_forgejo(config: &Config, docker: &Docker, dir: &Path, stamp: &str, options: &Options) -> Outcome {
    let failure = |error: String| failed(format!("Forgejo-Sicherung fehlgeschlagen: {error}"));
    // Eine zweite Sicherung sähe das angehaltene Forgejo und würde mitlesen, während es schon wieder startet.
    let folder = File::open(dir);
    if !options.dry_run && !folder.as_ref().is_ok_and(|folder| folder.try_lock().is_ok()) {
        return failure("Im Sicherungsordner läuft schon eine, oder er ist nicht lesbar".into());
    }
    let forgejo = match find(config, docker, "forgejo") {
        Ok(forgejo) => forgejo,
        Err(error) => return failure(error),
    };
    let name = forgejo.name();
    let database = match forgejo_database(config, docker, name) {
        Ok(database) => database,
        Err(error) => return failure(error),
    };
    let mut files = vec![format!("forgejo-{stamp}.tar")];
    files.extend(database.as_ref().map(|_| format!("forgejo-{stamp}.dump")));
    let shown = files.join(" und ");
    println!("Forgejo-Sicherung nach {}: {shown}", dir.display());
    if options.dry_run {
        return (Ergebnis::Ok, "Nur angezeigt".into());
    }
    if files.iter().any(|file| dir.join(file).exists() || dir.join(format!("{file}.teil")).exists()) {
        return failure("Eine Datei mit diesem Zeitstempel gibt es schon. Bitte noch einmal versuchen".into());
    }
    let running = !matches!(forgejo.state.as_str(), "exited" | "stopped" | "created" | "dead");
    if running && !confirmed(options, "Forgejo steht dabei still, je nach Größe der Repos einige Minuten. Fortfahren?")
    {
        return (Ergebnis::Abgebrochen, "Forgejo nicht gesichert: Nicht bestätigt".into());
    }
    let targets = files.iter().map(|file| dir.join(file)).collect();
    let done = Arc::new(Mutex::new(false));
    let busy = done.lock();
    let (guard, abort) = match finish_on_abort(config, running.then(|| name.to_owned()), targets, done.clone()) {
        Ok(started) => started,
        Err(error) => return failure(format!("Abbruch lässt sich nicht abfangen ({})", error.kind())),
    };
    let stopped = if running {
        println!("{name} wird angehalten.");
        docker.act(name, "stop")
    } else {
        Ok(())
    };
    drop(busy);
    let unclear = stopped.is_err();
    let saved = stopped.and_then(|()| save_forgejo(config, docker, dir, name, &files, database.as_deref(), &done));
    let started = if running {
        docker.act(name, "start").and_then(|()| {
            // Podman führt die eigene Prüfung ohne systemd nie aus. Dann genügt, dass der Container läuft.
            wait_ready(config, docker, "forgejo").or_else(|error| match find(config, docker, "forgejo") {
                Ok(container) if container.state == "running" && container.starting() => Ok(()),
                _ => Err(error),
            })
        })
    } else {
        Ok(())
    };
    guard.close();
    // Läuft gerade ein Abbruch, beendet er das Programm. Sonst kämen zwei verschiedene Ergebnisse heraus.
    let _ = abort.join();
    let (mut result, mut text) = match saved {
        Ok(size) => (Ergebnis::Ok, format!("Forgejo-Sicherung {shown} angelegt ({} KiB)", size.div_ceil(1024))),
        Err(error) => failure(error),
    };
    if let Err(error) = started {
        result = Ergebnis::Fehler;
        text += &format!(". Achtung: {name} läuft nicht wieder ({error}). Bitte prüfen: docker start {name}");
    } else if unclear {
        text += &format!(". {name} könnte verspätet noch anhalten. Bitte prüfen: docker start {name}");
    }
    (result, text)
}

/// Räumt nach Strg+C, `kill` oder einer abgerissenen SSH-Verbindung auf und beendet das Programm.
///
/// `stopped` ist der von uns angehaltene Container, er startet wieder. `done` sagt, ob die Sicherung fertig ist. Die Sperre
/// daran bleibt bis zum Ende des Programms, damit daneben kein Archiv mehr fertig wird.
fn finish_on_abort(
    config: &Config,
    stopped: Option<String>,
    targets: Vec<PathBuf>,
    done: Arc<Mutex<bool>>,
) -> io::Result<(Handle, JoinHandle<()>)> {
    // Mit `nohup` soll die Sicherung das Ende der Sitzung überleben.
    let status = fs::read_to_string("/proc/self/status").unwrap_or_default();
    let ignored = status.lines().find_map(|line| u64::from_str_radix(line.strip_prefix("SigIgn:")?.trim(), 16).ok());
    let wanted = [SIGINT, SIGTERM, SIGHUP].into_iter().filter(|signal| ignored.unwrap_or(0) >> (signal - 1) & 1 == 0);
    let mut signals = Signals::new(wanted)?;
    let guard = signals.handle();
    let config = config.clone();
    let abort = thread::spawn(move || {
        if signals.forever().next().is_none() {
            return;
        }
        // Nach einem Verbindungsabbruch gibt es kein Terminal mehr, `eprintln!` bräche dann ab.
        let _ = writeln!(io::stderr(), "Abbruch erkannt. Bitte warten, es wird aufgeräumt.");
        // Ein Start während des Anhaltens ginge ins Leere, der Container wäre danach trotzdem aus.
        let done = done.lock();
        let finished = done.as_ref().is_ok_and(|done| **done);
        let started = match (&stopped, &config.docker) {
            (Some(name), Some(addr)) => Docker::new(addr.clone(), config.timeout).act(name, "start"),
            _ => Ok(()),
        };
        let saved = if finished { "Die Forgejo-Sicherung ist angelegt" } else { "Forgejo nicht gesichert" };
        let (mut result, mut code, mut text) = (Ergebnis::Abgebrochen, 4, format!("Abgebrochen: {saved}"));
        if let Some(name) = &stopped {
            text += &match started {
                Ok(()) => format!(". {name} startet wieder"),
                Err(error) => {
                    (result, code) = (Ergebnis::Fehler, 2);
                    format!(". Achtung: {name} startet nicht ({error}). Bitte prüfen: docker start {name}")
                }
            };
        }
        let _ = writeln!(io::stderr(), "{text}");
        if let Some(log) = &config.log {
            let _ = append(log, Entry::new("doctor backup forgejo".into(), false, result, code, text));
        }
        // Erst jetzt löschen: Bis hierher kann der Hauptteil noch eine Datei angelegt haben.
        for target in targets {
            let _ = fs::remove_file(target.with_added_extension("teil"));
            if !finished {
                // Dass es sie vorher nicht gab, ist unter der Sperre des Ordners geprüft.
                let _ = fs::remove_file(target);
            }
        }
        exit(code.into());
    });
    Ok((guard, abort))
}

/// Name der Datenbank im mitgelieferten PostgreSQL, `None` = SQLite im Daten-Volume.
fn forgejo_database(config: &Config, docker: &Docker, name: &str) -> Result<Option<String>, String> {
    let env = docker.env(name)?;
    let value = |key: &str| env.iter().find_map(|line| line.strip_prefix(&format!("FORGEJO__database__{key}=")));
    if matches!(value("DB_TYPE"), None | Some("" | "sqlite3")) {
        return Ok(None);
    }
    let postgres = format!("{}postgres", config.prefix);
    let host = value("HOST").unwrap_or_default();
    let host = host.strip_suffix(":5432").unwrap_or(host);
    if value("DB_TYPE") != Some("postgres") || (host != "postgres" && host != postgres) {
        return Err(
            "Die Datenbank von Forgejo liegt außerhalb dieses Stacks. Anleitung im Runbook, Abschnitt Forgejo".into()
        );
    }
    if !find(config, docker, "postgres")?.state.eq("running") {
        return Err(format!("{postgres} läuft nicht"));
    }
    value("NAME").filter(|name| !name.is_empty()).map(|name| Some(name.to_owned())).ok_or("Datenbankname fehlt".into())
}

/// Alle Teile oder keiner: Erst wenn alles vollständig da ist, bekommen die Dateien ihren endgültigen Namen.
fn save_forgejo(
    config: &Config,
    docker: &Docker,
    dir: &Path,
    name: &str,
    files: &[String],
    database: Option<&str>,
    done: &Mutex<bool>,
) -> Result<u64, String> {
    let part = |file: &String| dir.join(format!("{file}.teil"));
    let save = || {
        let mut size = receive_dir(docker, name, FORGEJO_DATA, &part(&files[0]))?;
        if let Some(database) = database {
            let cmd = ["pg_dump", "-U", "kikokon", "-d", database, "--format=custom"];
            size += receive(docker, &format!("{}postgres", config.prefix), &cmd, b"PGDMP", &part(&files[1]))?;
        }
        // Nach einem Abbruch wartet dieser Schritt, bis das Programm endet.
        let mut done = done.lock().map_err(|_| "Interner Fehler")?;
        for file in files {
            fs::rename(part(file), dir.join(file)).map_err(|error| error.to_string())?;
        }
        *done = true;
        Ok(size)
    };
    let result = save();
    if result.is_err() {
        // Dass es keine dieser Dateien vorher gab, ist unter der Sperre geprüft.
        for file in files {
            let _ = fs::remove_file(part(file));
            let _ = fs::remove_file(dir.join(file));
        }
    }
    result
}

fn receive_dir(docker: &Docker, container: &str, path: &str, part: &Path) -> Result<u64, String> {
    let mut file = create(part)?;
    docker.download_dir(container, path, Duration::from_secs(1800), &mut file)?;
    file.sync_all().map_err(|error| error.kind().to_string())?;
    let size = file.metadata().map_err(|error| error.kind().to_string())?.len();
    file.seek(SeekFrom::Start(0)).map_err(|error| error.kind().to_string())?;
    if complete_tar(&mut file, size) { Ok(size) } else { Err("Archiv unvollständig".into()) }
}

/// Geht alle Einträge durch. Ein abgerissenes Archiv kann zufällig mit Nullen enden, deshalb genügt ein Blick auf das Ende nicht.
fn complete_tar(file: &mut (impl Read + Seek), length: u64) -> bool {
    let mut at = 0;
    let mut large = None;
    loop {
        let mut head = [0; 512];
        if file.read_exact(&mut head).is_err() {
            return false;
        }
        at += 512;
        if head == [0; 512] {
            // Zum Abschluss gehören zwei leere Blöcke, und davor steht mindestens ein Eintrag.
            return at > 512 && file.read_exact(&mut head).is_ok() && head == [0; 512];
        }
        let text = std::str::from_utf8(&head[124..136]).unwrap_or_default();
        let Ok(mut size) = u64::from_str_radix(text.trim_matches(['\0', ' ']), 8) else { return false };
        if head[156] == b'x' && size < 1 << 20 {
            // Ab 8 GiB steht die Größe nur in den Zusatzangaben vor dem Eintrag.
            let mut extra = vec![0; size as usize];
            if file.read_exact(&mut extra).is_err() {
                return false;
            }
            large = pax_size(&extra);
            if file.seek(SeekFrom::Current((size.next_multiple_of(512) - size) as i64)).is_err() {
                return false;
            }
        } else {
            size = large.take().unwrap_or(size);
            if size > length {
                return false;
            }
            let Ok(skip) = i64::try_from(size.next_multiple_of(512)) else { return false };
            if at + size > length || file.seek(SeekFrom::Current(skip)).is_err() {
                return false;
            }
        }
        at += size.next_multiple_of(512);
    }
}

/// Größe aus den Zusatzangaben. Jeder Satz ist `<Länge> <Name>=<Wert>\n`, ein Dateiname kann also nicht als Größe gelten.
fn pax_size(mut extra: &[u8]) -> Option<u64> {
    let mut size = None;
    while let Some(space) = extra.iter().position(|byte| *byte == b' ') {
        let length: usize = std::str::from_utf8(&extra[..space]).ok()?.parse().ok()?;
        let record = extra.get(space + 1..length)?;
        if let Some(value) = record.strip_prefix(b"size=") {
            size = std::str::from_utf8(value).ok()?.trim_end().parse().ok();
        }
        extra = &extra[length..];
    }
    size
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(kind: u8, size: &str, data: &[u8]) -> Vec<u8> {
        let mut out = vec![0; 512];
        out[0] = b'n';
        out[124..124 + size.len()].copy_from_slice(size.as_bytes());
        out[156] = kind;
        out.extend(data);
        out.resize(out.len().next_multiple_of(512), 0);
        out
    }

    fn complete(parts: &[Vec<u8>], length: Option<u64>) -> bool {
        let data = parts.concat();
        let length = length.unwrap_or(data.len() as u64);
        complete_tar(&mut io::Cursor::new(data), length)
    }

    #[test]
    fn nur_vollstaendige_archive_gelten() {
        let (dir, file, end) = (entry(b'5', "0", b""), entry(b'0', "00000001130", &[0; 600]), vec![0; 1024]);
        assert!(complete(&[dir.clone(), file.clone(), end.clone()], None));
        assert!(!complete(&[], None));
        assert!(!complete(std::slice::from_ref(&end), None));
        assert!(!complete(&[dir.clone(), file.clone()], None));
        assert!(!complete(&[dir.clone(), file.clone(), vec![0; 512]], None));
        assert!(!complete(&[dir, file[..1024].to_vec()], None));
        assert!(!complete(&[entry(b'0', "kaputt", b""), end], None));
    }

    #[test]
    fn sehr_grosse_dateien_nennen_ihre_groesse_in_den_zusatzangaben() {
        let pax = |text: &str| entry(b'x', &format!("{:o}", text.len()), text.as_bytes());
        let (file, end) = (entry(b'0', "0", &[7; 1024]), vec![0; 1024]);
        assert!(complete(&[pax("13 size=1024\n"), file.clone(), end.clone()], None));
        assert!(!complete(&[pax("20 size=99999999999\n"), file.clone(), end.clone()], None));
        let small = entry(b'0', "00000002000", &[7; 1024]);
        assert!(complete(&[pax("18 path=ä size=7\n"), small, end.clone()], None));
        assert!(complete(&[pax("7 a=ä\n13 size=1024\n"), file.clone(), end.clone()], None));
        assert!(!complete(&[pax("99 size=1024\n"), file.clone(), end.clone()], None));
        assert!(!complete(&[pax("29 size=18446744073709551615\n"), file, end], None));
    }
}
