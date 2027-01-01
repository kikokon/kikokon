//! Zurückspielen einer Sicherung mit Rückweg. Entwurf: `docs/superpowers/specs/2026-12-26-kikokon-doctor-restore-design.md`.

use std::{
    fs::{self, File, OpenOptions},
    io::Read,
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

use crate::{
    checks::db_info,
    config::Config,
    docker::{Docker, Owner, Upload},
    protocol::Ergebnis,
    repair::{Options, Outcome, PG_DUMP, confirmed, failed, find, ready, receive},
};

const DATA_DIR: &str = "/app/data";
const DB_NAME: &str = "db.sqlite3";
/// Name der Prüfkopie neben der Datenbank; das Prüfskript löscht sie wieder.
const PROBE_NAME: &str = "kikokon-restore.teil";
const PG_NAME: &str = "kikokon-restore.dump";
const PG_FILE: &str = "/tmp/kikokon-restore.dump";
const PG_SQL: &str = "/tmp/kikokon-restore.sql";
/// Hilfsdateien von SQLite. Gehören sie nicht zur Datenbank daneben, beschädigen sie diese.
const SIDECARS: [&str; 3] = ["-wal", "-journal", "-shm"];
/// Große Datenbanken arbeiten lange ohne Ausgabe.
const IDLE: Duration = Duration::from_secs(1800);

/// Suche in der entpackten PostgreSQL-Sicherung, die nur eine KIKokon-Datenbank trifft.
const PG_OWN_ROW: &str = "^[0-9]+\tprojects\t";

/// Endet nur bei einer unbeschädigten KIKokon-Datenbank mit 0. Die Prüfkopie wird danach immer gelöscht.
const CHECK_SCRIPT: &str = r#"
import os, sqlite3, sys
name = sys.argv[1]
try:
    db = sqlite3.connect(name)
    ok = db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    ok = ok and db.execute("SELECT count(*) FROM django_migrations WHERE app = 'projects'").fetchone()[0] > 0
    db.close()
finally:
    if name.endswith(".teil"):
        for suffix in ("", "-wal", "-journal", "-shm"):
            if os.path.exists(name + suffix):
                os.remove(name + suffix)
sys.exit(0 if ok else 3)
"#;

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Sqlite,
    Postgres,
}

impl Kind {
    fn engine(self) -> &'static str {
        match self {
            Self::Sqlite => "sqlite",
            Self::Postgres => "postgresql",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Sqlite => "SQLite",
            Self::Postgres => "PostgreSQL",
        }
    }
}

struct Restore<'a> {
    config: &'a Config,
    docker: &'a Docker,
    kind: Kind,
    backend: String,
    postgres: String,
}

pub fn restore(config: &Config, docker: &Docker, dir: &Path, file: &Path, options: &Options) -> Outcome {
    // Ein bloßer Name meint eine Datei im Sicherungsordner.
    let file = if file.exists() { file.to_owned() } else { dir.join(file) };
    let kind = match kind_of(&file) {
        Ok(kind) => kind,
        Err(error) => return failed(error),
    };
    let running = match find(config, docker, "backend") {
        Ok(container) => container.state == "running",
        Err(error) => return failed(error),
    };
    let name = |service: &str| format!("{}{service}", config.prefix);
    let job = Restore { config, docker, kind, backend: name("backend"), postgres: name("postgres") };
    // Ohne laufendes Python ist die Art der Datenbank unbekannt; die Prüfung nach dem Start deckt eine Verwechslung auf.
    let info = if running { db_info(config, docker, &job.backend).ok() } else { None };
    if let Some(info) = &info
        && info.engine != kind.engine()
    {
        return failed(format!("Das ist eine {}-Sicherung, KIKokon nutzt hier eine andere Datenbank", kind.label()));
    }
    if kind == Kind::Postgres && !find(config, docker, "postgres").is_ok_and(|container| container.state == "running") {
        return failed(format!("{} läuft nicht. Externe Datenbanken werden dort zurückgespielt", job.postgres));
    }

    let show = file.display();
    let meta = file.metadata();
    let date = meta.as_ref().ok().and_then(|meta| jiff::Timestamp::try_from(meta.modified().ok()?).ok());
    let date = date.map_or("unbekannt".into(), |date| date.strftime("%Y-%m-%d %H:%M UTC").to_string());
    println!("Sicherung: {show} ({} KiB, Datei vom {date})", meta.map_or(0, |meta| meta.len().div_ceil(1024)));
    println!(
        "Ersetzt die {}-Datenbank von KIKokon. Alles, was seit der Sicherung geändert wurde, geht verloren.",
        kind.label()
    );
    println!("Der jetzige Stand wird vorher nach {} gesichert.", dir.display());
    if options.dry_run {
        return (Ergebnis::Ok, "Nur angezeigt".into());
    }
    let checked = match job.check(&file, info.is_some()) {
        Ok(checked) => checked,
        Err(error) => {
            job.clean();
            return failed(error);
        }
    };
    println!(
        "{}",
        if checked {
            "Inhalt geprüft."
        } else {
            "Inhalt nicht vorab prüfbar, weil das Backend nicht richtig läuft."
        }
    );
    if !confirmed(options, "Das Backend steht dabei still, KI-Läufe werden unterbrochen. Fortfahren?") {
        job.clean();
        return (Ergebnis::Abgebrochen, "Nicht bestätigt".into());
    }
    let outcome = job.replace(dir, &file, running);
    job.clean();
    outcome
}

/// Erkennt die Art am Anfang der Datei und abgeschnittene SQLite-Dateien an der Länge im Kopf.
fn kind_of(path: &Path) -> Result<Kind, String> {
    let mut head = Vec::new();
    let file = File::open(path).map_err(|error| match error.kind() {
        std::io::ErrorKind::NotFound => format!("{} nicht gefunden", path.display()),
        kind => format!("{} nicht lesbar ({kind})", path.display()),
    })?;
    let length = file.metadata().map_or(0, |meta| meta.len());
    file.take(100)
        .read_to_end(&mut head)
        .map_err(|error| format!("{} nicht lesbar ({})", path.display(), error.kind()))?;
    if head.starts_with(b"PGDMP") {
        return Ok(Kind::Postgres);
    }
    if !head.starts_with(b"SQLite format 3\0") {
        return Err(format!("{} ist keine Datenbanksicherung", path.display()));
    }
    if head.len() < 100 {
        return Err(format!("{} ist unvollständig", path.display()));
    }
    let page = match u16::from_be_bytes([head[16], head[17]]) {
        1 => 65536,
        size => u64::from(size),
    };
    let pages = u64::from(u32::from_be_bytes([head[28], head[29], head[30], head[31]]));
    // Mit Hilfsdatei daneben darf die Datenbank selbst noch kürzer sein.
    if length < page * pages && !sidecar(path, "-wal").exists() {
        return Err(format!("{} ist unvollständig", path.display()));
    }
    Ok(Kind::Sqlite)
}

fn sidecar(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    name.push(suffix);
    name.into()
}

impl Restore<'_> {
    /// `true`, wenn der ganze Inhalt geprüft wurde. Bei PostgreSQL liegt das fertige SQL danach im Container bereit.
    fn check(&self, file: &Path, python: bool) -> Result<bool, String> {
        let damaged = || format!("{} ist beschädigt oder keine Sicherung von KIKokon", file.display());
        match self.kind {
            Kind::Sqlite if !python => Ok(false),
            Kind::Sqlite => {
                let owner = self.owner()?;
                let sent = self.send_sqlite(file, PROBE_NAME, owner);
                // Auch nach einem Abbruch beim Schreiben: Das Skript räumt die Reste weg.
                let code =
                    self.exec(&self.backend, &["python", "-c", CHECK_SCRIPT, &format!("{DATA_DIR}/{PROBE_NAME}")]);
                sent.map_err(|error| format!("Prüfkopie nicht geschrieben: {error}"))?;
                match code {
                    Ok(0) => Ok(true),
                    // Fehler aus dem Skript selbst; alles andere heißt, dass der Container nicht durchhielt.
                    Ok(1 | 3) => Err(damaged()),
                    _ => Ok(false),
                }
            }
            Kind::Postgres => {
                if self.prepare_postgres(file)? != 0 {
                    return Err(damaged());
                }
                match self.exec(&self.postgres, &["grep", "-q", "-m1", "-E", PG_OWN_ROW, PG_SQL])? {
                    0 => Ok(true),
                    _ => Err(damaged()),
                }
            }
        }
    }

    fn replace(&self, dir: &Path, file: &Path, was_running: bool) -> Outcome {
        println!("Backend stoppen ...");
        let stopped = self.docker.act(&self.backend, "stop");
        let safety = stopped.and_then(|()| self.save(dir));
        let safety = match safety {
            Ok(safety) => safety,
            Err(error) => {
                let back = if was_running { self.docker.act(&self.backend, "start") } else { Ok(()) };
                let back = back.err().map_or(String::new(), |error| format!(". Backend startet nicht: {error}"));
                return failed(format!("Nichts geändert, der jetzige Stand ließ sich nicht sichern: {error}{back}"));
            }
        };
        println!("Jetziger Stand gesichert: {}", safety.display());
        println!("Datenbank ersetzen und Backend starten ...");
        let short = |path: &Path| path.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let error = match self.install(file, true).and_then(|()| self.come_up()) {
            Ok(()) => {
                let text = format!("{} zurückgespielt, KIKokon läuft. Stand davor: {}", short(file), short(&safety));
                return (Ergebnis::Ok, text);
            }
            Err(error) => error,
        };
        println!("Gescheitert ({error}). Vorigen Stand zurückspielen ...");
        let back = self.docker.act(&self.backend, "stop").and_then(|()| self.install(&safety, false));
        // Auch wenn das Schreiben scheiterte: Vielleicht läuft KIKokon trotzdem.
        let up = self.come_up();
        match (back, up) {
            (Ok(()), Ok(())) => failed(format!("Zurückspielen gescheitert: {error}. Der vorige Stand läuft wieder")),
            (Ok(()), Err(_)) if !was_running => failed(format!(
                "Zurückspielen gescheitert: {error}. Der vorige Stand ist wieder da und läuft wie vorher nicht"
            )),
            (Err(second), _) | (_, Err(second)) => failed(format!(
                "Zurückspielen gescheitert: {error}. Rückweg gescheitert: {second}. Voriger Stand: {}, weiter laut Runbook",
                short(&safety)
            )),
        }
    }

    /// Sichert den Stand bei gestopptem Backend, bei SQLite samt Hilfsdateien.
    fn save(&self, dir: &Path) -> Result<PathBuf, String> {
        let suffix = if self.kind == Kind::Sqlite { "sqlite3" } else { "dump" };
        let stamp = jiff::Timestamp::now().strftime("%Y%m%dT%H%M%SZ");
        let target = dir.join(format!("kikokon-{stamp}-vor-restore.{suffix}"));
        let part = sidecar(&target, ".teil");
        let saved = match self.kind {
            Kind::Postgres => receive(self.docker, &self.postgres, &PG_DUMP, b"PGDMP", &part)
                .map(drop)
                .inspect_err(|_| drop(fs::remove_file(&part))),
            Kind::Sqlite => {
                let mut created = Vec::new();
                let saved = self.save_sqlite(&target, &part, &mut created);
                saved.inspect_err(|_| created.iter().for_each(|path| drop(fs::remove_file(path))))
            }
        };
        let saved = saved.and_then(|()| fs::rename(&part, &target).map_err(|error| error.kind().to_string()));
        saved.map(|()| target)
    }

    fn save_sqlite(&self, target: &Path, part: &Path, created: &mut Vec<PathBuf>) -> Result<(), String> {
        for suffix in ["-wal", "-journal", ""] {
            let path = if suffix.is_empty() { part.to_owned() } else { sidecar(target, suffix) };
            let open = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&path);
            let mut out = open.map_err(|error| format!("Zielordner nicht beschreibbar ({})", error.kind()))?;
            created.push(path.clone());
            let found =
                self.docker.download(&self.backend, &format!("{DATA_DIR}/{DB_NAME}{suffix}"), IDLE, &mut out)?;
            out.sync_all().map_err(|error| error.kind().to_string())?;
            let empty = out.metadata().map_or(0, |meta| meta.len()) == 0;
            if !suffix.is_empty() && empty {
                let _ = fs::remove_file(&path);
            } else if !found {
                return Err("Im Backend gibt es keine SQLite-Datenbank".into());
            }
        }
        Ok(())
    }

    /// `prepared`: Bei PostgreSQL liegt das SQL aus der Prüfung schon im Container.
    fn install(&self, file: &Path, prepared: bool) -> Result<(), String> {
        match self.kind {
            Kind::Sqlite => self.send_sqlite(file, DB_NAME, self.owner()?),
            Kind::Postgres => {
                if !prepared && self.prepare_postgres(file)? != 0 {
                    return Err("Sicherung nicht lesbar".into());
                }
                // Eine Transaktion: Scheitert ein Schritt, bleibt die Datenbank unverändert. Das Schema wird ganz geleert,
                // sonst blieben Tabellen stehen, die erst nach der Sicherung dazukamen.
                let cmd = [
                    "psql",
                    "-X",
                    "-q",
                    "-U",
                    "kikokon",
                    "-d",
                    "kikokon",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "--single-transaction",
                    "-c",
                    "SET lock_timeout = '30s'",
                    "-c",
                    "DROP SCHEMA public CASCADE",
                    "-c",
                    "CREATE SCHEMA public AUTHORIZATION pg_database_owner",
                    "-c",
                    "GRANT USAGE ON SCHEMA public TO PUBLIC",
                    "-f",
                    PG_SQL,
                ];
                match self.exec(&self.postgres, &cmd)? {
                    0 => Ok(()),
                    code => Err(format!("psql endet mit Exit-Code {code}")),
                }
            }
        }
    }

    /// Schreibt Datenbank und Hilfsdateien. Hilfsdateien, die nur im Container liegen, werden geleert.
    fn send_sqlite(&self, file: &Path, name: &str, owner: Owner) -> Result<(), String> {
        let mut files = Vec::new();
        for suffix in SIDECARS {
            let local = sidecar(file, suffix);
            let name = format!("{name}{suffix}");
            // `-shm` baut SQLite immer selbst neu auf.
            if suffix != "-shm" && local.exists() {
                files.push(Upload { name, source: Some(local) });
            } else if self.docker.owner(&self.backend, &format!("{DATA_DIR}/{name}"))?.is_some() {
                files.push(Upload { name, source: None });
            }
        }
        files.push(Upload { name: name.into(), source: Some(file.to_owned()) });
        self.docker.upload(&self.backend, DATA_DIR, &files, owner, IDLE)
    }

    fn owner(&self) -> Result<Owner, String> {
        let owner = self.docker.owner(&self.backend, &format!("{DATA_DIR}/{DB_NAME}"))?;
        owner.ok_or_else(|| "Im Backend gibt es keine SQLite-Datenbank".into())
    }

    /// Wandelt die Sicherung in SQL um und liefert den Exit-Code. Dabei liest `pg_restore` die ganze Datei und bemerkt Schäden.
    fn prepare_postgres(&self, file: &Path) -> Result<i64, String> {
        let files = [Upload { name: PG_NAME.into(), source: Some(file.to_owned()) }];
        self.docker.upload(&self.postgres, "/tmp", &files, Owner { uid: 0, gid: 0, mode: 0o600 }, IDLE)?;
        self.exec(&self.postgres, &["pg_restore", "--no-owner", "-f", PG_SQL, PG_FILE])
    }

    /// Startet das Backend und wartet, bis es mit aktuellem Schema auf der richtigen Datenbank läuft.
    fn come_up(&self) -> Result<(), String> {
        self.docker.act(&self.backend, "start")?;
        let deadline = Instant::now() + self.config.start_timeout;
        loop {
            let state = find(self.config, self.docker, "backend")?.state;
            if state != "running" {
                // Nicht weiter warten: Jeder Neustart verdrängt eine der automatischen Sicherungen im Container.
                return Err("Backend startet damit nicht".into());
            }
            let state = ready(self.config, self.docker, "backend").and_then(|()| {
                let info = db_info(self.config, self.docker, &self.backend)?;
                info.current(self.kind.engine()).then_some(()).ok_or_else(|| "Datenbank oder Schema passt nicht".into())
            });
            match state {
                Ok(()) => break,
                Err(error) if Instant::now() >= deadline => return Err(error),
                Err(_) => thread::sleep(Duration::from_millis(500)),
            }
        }
        if self.kind == Kind::Sqlite {
            let live = format!("{DATA_DIR}/{DB_NAME}");
            if self.exec(&self.backend, &["python", "-c", CHECK_SCRIPT, &live])? != 0 {
                return Err("Datenbank ist beschädigt".into());
            }
        }
        Ok(())
    }

    fn exec(&self, container: &str, cmd: &[&str]) -> Result<i64, String> {
        self.docker.exec(container, cmd, IDLE, &mut std::io::sink())
    }

    fn clean(&self) {
        let probe = ["", "-wal", "-journal", "-shm"].map(|suffix| format!("{DATA_DIR}/{PROBE_NAME}{suffix}"));
        let _ = match self.kind {
            Kind::Sqlite => self.exec(&self.backend, &["rm", "-f", &probe[0], &probe[1], &probe[2], &probe[3]]),
            Kind::Postgres => self.exec(&self.postgres, &["rm", "-f", PG_FILE, PG_SQL]),
        };
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Command;

    const ROWS: [(&str, &str, bool); 3] =
        [("projects", "0001_initial", true), ("auth", "0001_initial", false), ("shop_projects", "0001_initial", false)];

    fn dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("kikokon-herkunft-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn fremde_sqlite_datenbank_faellt_durch() {
        let dir = dir("sqlite");
        for (app, name, own) in ROWS {
            let file = dir.join(format!("{app}.sqlite3"));
            let create = "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); \
                c.execute('create table django_migrations(id integer primary key, app text, name text)'); \
                c.execute('insert into django_migrations(app, name) values (?, ?)', sys.argv[2:]); c.commit()";
            let run = |args: &[&str]| Command::new("python3").arg("-c").args(args).status().unwrap().code();
            let path = file.to_str().unwrap();
            assert_eq!(run(&[create, path, app, name]), Some(0));
            assert_eq!(run(&[CHECK_SCRIPT, path]), Some(if own { 0 } else { 3 }), "{app}");
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn fremde_postgres_sicherung_faellt_durch() {
        let dir = dir("postgres");
        for (app, name, own) in ROWS {
            let file = dir.join(app);
            let copy = "COPY public.django_migrations (id, app, name, applied) FROM stdin;";
            std::fs::write(&file, format!("{copy}\n12\t{app}\t{name}\t2026-01-01 00:00:00+00\n\\.\n")).unwrap();
            let found = Command::new("grep").args(["-q", "-m1", "-E", PG_OWN_ROW]).arg(&file).status().unwrap();
            assert_eq!(found.success(), own, "{app}");
        }
        std::fs::remove_dir_all(dir).unwrap();
    }
}
