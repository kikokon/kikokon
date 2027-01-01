//! Prüfpunkte von `doctor check`. IDs und Runbook-Anker stehen in `contracts/doctor/README.md`.

use std::{
    io::Write,
    path::Path,
    time::{Duration, Instant},
};

use serde::Deserialize;

use crate::{
    config::{Config, DockerAddr},
    docker::{Docker, Listed},
    probe::{self, Workers, probe},
    report::{
        Punkt, Report,
        Stufe::{self, Fehler, NichtPruefbar, Warnung},
    },
};

/// Dienste, die `restart` und `start` kennen.
pub const DIENSTE: [&str; 3] = ["backend", "frontend", "postgres"];

/// Läuft im Backend-Container und schreibt genau eine JSON-Zeile. Alles andere landet auf der Fehlerausgabe.
const DB_SCRIPT: &str = r#"
import json, os
out = os.dup(1); os.dup2(2, 1)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
info = {"db": "ok", "engine": connection.vendor}
try:
    executor = MigrationExecutor(connection)
    info["offen"] = len(executor.migration_plan(executor.loader.graph.leaf_nodes()))
except Exception:
    info["db"] = "fehler"
os.write(out, json.dumps(info).encode())
"#;

#[derive(Debug, Deserialize)]
pub struct DbInfo {
    db: String,
    pub engine: String,
    offen: Option<u64>,
}

impl DbInfo {
    /// Erreichbar, erwartete Art und keine Migration offen.
    pub fn current(&self, engine: &str) -> bool {
        self.db == "ok" && self.engine == engine && self.offen == Some(0)
    }
}

pub fn db_info(config: &Config, docker: &Docker, container: &str) -> Result<DbInfo, String> {
    // Das Zeitlimit gilt auch im Container, sonst liefe ein hängender Aufruf dort weiter.
    legacy_db(config.python_timeout, |cmd, idle, out| docker.exec(container, cmd, idle, out))
}

fn legacy_db(
    timeout: Duration,
    exec: impl FnOnce(&[&str], Duration, &mut dyn Write) -> Result<i64, String>,
) -> Result<DbInfo, String> {
    let seconds = timeout.as_secs_f64().to_string();
    let mut out = Vec::new();
    let cmd = ["timeout", &seconds, "python", "-c", DB_SCRIPT];
    match exec(&cmd, timeout, &mut out)? {
        0 => serde_json::from_slice(&out).map_err(|_| "Antwort von Python nicht lesbar".into()),
        code => Err(format!("Python endet mit Exit-Code {code}")),
    }
}

pub fn run(config: &Config) -> Report {
    let mut punkte = Vec::new();
    let docker = config.docker.clone().map(|addr| Docker::new(addr, config.timeout));
    let list = match &docker {
        None => Err("nicht konfiguriert (KIKOKON_DOCKER_URL ist leer)".into()),
        Some(docker) => docker.list(&config.prefix),
    };
    match &list {
        Ok(list) => {
            punkte.push(Punkt::ok("docker", "Docker antwortet"));
            containers(config, docker.as_ref(), list, &mut punkte);
        }
        Err(error) => {
            punkte.push(Punkt::neu("docker", NichtPruefbar, error, "Docker-Dienst und Zugriff prüfen", "docker"))
        }
    }
    http(&mut punkte, config, "backend", "KIKOKON_HEALTH_URL", config.health_url.as_deref());
    http(&mut punkte, config, "oberflaeche", "KIKOKON_UI_URL", config.ui_url.as_deref());
    database(config, docker.as_ref(), list.as_deref().unwrap_or_default(), &mut punkte);
    // Nur am lokalen Socket ist das Docker-Verzeichnis auch das Verzeichnis dieses Rechners.
    if let (Some(DockerAddr::Unix(_)), Some(docker), Ok(_)) = (&config.docker, &docker, &list)
        && let Ok(root) = docker.root_dir()
    {
        punkte.push(disk(config, "speicherplatz.docker", Path::new(&root)));
    }
    log_file(config, &mut punkte);
    Report { punkte }
}

/// Reparaturhinweis; im Wächter ohne Schreibrecht führt der Weg über die Container-Verwaltung.
fn hint(config: &Config, action: &str, service: &str) -> String {
    if config.readonly {
        format!("Logs ansehen, dann Container {service} in der Container-Verwaltung neu starten")
    } else if DIENSTE.contains(&service) {
        format!("Logs ansehen, dann: kikokon doctor {action} {service}")
    } else {
        "Logs des Containers ansehen (docker logs)".into()
    }
}

fn containers(config: &Config, docker: Option<&Docker>, list: &[Listed], punkte: &mut Vec<Punkt>) {
    for service in &config.expected {
        let name = format!("{}{service}", config.prefix);
        if !list.iter().any(|container| container.name() == name) {
            let step = "Stack neu ausrollen (docker compose up -d oder Portainer)";
            punkte.push(Punkt::neu(format!("container.{name}"), Fehler, format!("{name} fehlt"), step, "container"));
        }
    }
    for container in list {
        let name = container.name();
        let service = name.strip_prefix(&config.prefix).unwrap_or(name);
        let id = format!("container.{name}");
        let schwere = if config.expected.iter().any(|expected| expected == service) { Fehler } else { Warnung };
        // Neustarts zählt nur `inspect`; über den Socket-Proxy ist es gesperrt, dann fehlt nur diese Angabe.
        let restarts = docker.and_then(|docker| docker.inspect(name).ok()).map(|details| details.restarts);
        let count = restarts.map(|n| format!("{n} Neustarts")).unwrap_or_default();
        let just_started = container.status.starts_with("Up") && container.status.contains("second");
        punkte.push(
            if container.state == "restarting" || (container.state == "running" && restarts > Some(0) && just_started) {
                let text = format!(
                    "{name} startet immer wieder neu ({})",
                    if count.is_empty() { &container.status } else { &count }
                );
                Punkt::neu(id, schwere, text, "Ursache steht am Ende der Logs (docker logs)", "container")
            } else if container.state != "running" {
                let text = format!("{name} läuft nicht ({})", container.state);
                Punkt::neu(id, schwere, text, hint(config, "start", service), "container")
            } else if container.healthy() == Some(false) {
                let text = format!("{name} läuft, besteht aber seine eigene Prüfung nicht");
                Punkt::neu(id, schwere, text, hint(config, "restart", service), "container")
            } else {
                Punkt::ok(
                    id,
                    format!("{name} läuft ({})", [container.status.as_str(), &count].join(", ").trim_end_matches(", ")),
                )
            },
        );
    }
}

fn http(punkte: &mut Vec<Punkt>, config: &Config, id: &'static str, variable: &str, url: Option<&str>) {
    let Some(url) = url else {
        let step = format!("{variable} setzen");
        punkte.push(Punkt::neu(id, NichtPruefbar, "nicht konfiguriert", step, "konfiguration"));
        return;
    };
    let probe = probe(url, config.timeout, id == "backend");
    punkte.push(match probe.result {
        Ok(()) => Punkt::ok(id, format!("antwortet in {} ms", probe.elapsed.as_millis())),
        Err(error) => {
            let service = if id == "backend" { "backend" } else { "frontend" };
            Punkt::neu(id, Fehler, error, hint(config, "restart", service), id)
        }
    });
}

pub fn integrity(config: &Config) -> Report {
    let mut out = Vec::new();
    let timeout = config.python_timeout;
    let seconds = timeout.as_secs().to_string();
    // Auch im Wächter ist nur dieser feste, lesende Aufruf möglich. Der Proxy kann exec sperren.
    let cmd = ["timeout", &seconds, "python", "manage.py", "doctor_db", "check", "--json"];
    let code = config.docker.clone().and_then(|addr| {
        let docker = Docker::new(addr, config.timeout);
        docker.exec(&format!("{}backend", config.prefix), &cmd, timeout, &mut out).ok()
    });
    integrity_report(code.unwrap_or(3), &out)
}

fn integrity_report(code: i64, out: &[u8]) -> Report {
    #[derive(Deserialize)]
    struct Status {
        version: u8,
        exit_code: u8,
        stufe: Stufe,
    }

    // Nur feste Meldungen ausgeben, auch bei ungültigen oder vertraulichen Werkzeugausgaben.
    let status = serde_json::from_slice::<Status>(out).ok();
    let id = "db_integritaet";
    let punkt = match status {
        Some(Status { version: 1, exit_code: 0, stufe: Stufe::Ok }) if code == 0 => {
            Punkt::ok(id, "Integritätsprüfung bestanden")
        }
        Some(Status { version: 1, exit_code: 2, stufe: Fehler }) if code == 2 => {
            Punkt::neu(id, Fehler, "Datenbank beschädigt", "Sicherung prüfen", "db-integritaet")
        }
        _ => Punkt::neu(
            id,
            NichtPruefbar,
            "Integritätsprüfung nicht möglich",
            "Datenbank und Prüfwerkzeug prüfen",
            "db-integritaet",
        ),
    };
    Report { punkte: vec![punkt] }
}

fn database(config: &Config, docker: Option<&Docker>, list: &[Listed], punkte: &mut Vec<Punkt>) {
    let name = format!("{}backend", config.prefix);
    let running = list.iter().any(|container| container.name() == name && container.state == "running");
    let mut report = match docker {
        _ if config.readonly => {
            unavailable("Nur auf dem Docker-Rechner prüfbar", "Datenbank laut Runbook prüfen", "datenbank")
        }
        Some(docker) if running => {
            db_points(config.python_timeout, |cmd, idle, out, err| docker.exec_with_stderr(&name, cmd, idle, out, err))
        }
        _ => unavailable("Backend-Container läuft nicht", "Zuerst das Backend starten", "python-startet-nicht"),
    };
    if let Some(url) = &config.health_url {
        apply_readiness(&mut report, probe::database(url, config.timeout));
        apply_workers(&mut report, probe::operations(url, config.timeout).as_ref().and_then(probe::workers));
    }
    punkte.extend(report.punkte);
}

fn apply_readiness(report: &mut Report, ready: Option<bool>) {
    let Some(point) = report.punkte.iter_mut().find(|point| point.id == "datenbank") else { return };
    match ready {
        Some(false) => {
            *point = Punkt::neu("datenbank", Fehler, "Datenbank antwortet nicht", "Verbindung prüfen", "datenbank")
        }
        Some(true) if point.stufe == NichtPruefbar => *point = Punkt::ok("datenbank", "Datenbank antwortet"),
        _ => {}
    }
}

/// Django prüft nur den ersten Worker. Ab zwei Workern gilt die Zählung des Backends, auch im Wächter.
fn apply_workers(report: &mut Report, workers: Option<Workers>) {
    let Some(Workers { configured: configured @ 2.., reachable, sleeping, missing, token_rejected }) = workers else {
        return;
    };
    let mut text =
        format!("Worker erreichbar: {reachable} von {configured}, schlafend oder aus: {sleeping}, fehlend: {missing}");
    let point = if token_rejected > 0 {
        text += &format!(", Token passt nicht: {token_rejected}");
        let step = "In den Einstellungen unter Worker-Verwaltung das Token prüfen";
        Punkt::neu("worker", Warnung, text, step, "konfiguration")
    } else if missing == 0 {
        Punkt::ok("worker", text)
    } else {
        let step = "In den Einstellungen unter Worker-Verwaltung die nicht erreichbaren Worker prüfen";
        Punkt::neu("worker", Warnung, text, step, "worker-warteschlange")
    };
    match report.punkte.iter_mut().find(|old| old.id == "worker") {
        Some(old) => *old = point,
        None => report.punkte.push(point),
    }
}

fn unavailable(text: &str, step: &str, anker: &'static str) -> Report {
    let punkte = ["datenbank", "migrationen"].map(|id| Punkt::neu(id, NichtPruefbar, text, step, anker)).into();
    Report { punkte }
}

fn db_points(
    timeout: Duration,
    mut exec: impl FnMut(&[&str], Duration, &mut dyn Write, &mut dyn Write) -> Result<i64, String>,
) -> Report {
    let start = Instant::now();
    let seconds = timeout.as_secs().to_string();
    let cmd = ["timeout", &seconds, "python", "manage.py", "doctor_check_db", "--json"];
    let mut out = Vec::new();
    let mut err = Vec::new();
    let result = exec(&cmd, timeout, &mut out, &mut err);
    if let Ok(code @ 0..=3) = result {
        if code == 1
            && out.is_empty()
            && err.split(|b| *b == b'\n').any(|line| line == b"Unknown command: 'doctor_check_db'")
        {
            let remaining = timeout.saturating_sub(start.elapsed());
            if !remaining.is_zero()
                && let Ok(info) = legacy_db(remaining, |cmd, idle, out| exec(cmd, idle, out, &mut std::io::sink()))
            {
                return legacy_points(info);
            }
        } else if let Some(report) = django_points(&out, code) {
            return report;
        }
    }
    unavailable("Python-Umgebung startet nicht", "Logs des Backends ansehen", "python-startet-nicht")
}

/// Feste Texte aus `contracts/doctor/git-server.json`. Andere gibt der doctor nicht aus.
const GIT_SERVER_FEHLER: [&str; 7] = [
    "FORGEJO_API_TOKEN ist im Backend nicht konfiguriert.",
    "FORGEJO_BASE_URL ist nicht konfiguriert.",
    "GIT_SERVER ist github, aber GITHUB_API_BASE_URL ist nicht konfiguriert.",
    "GIT_SERVER ist github, aber GITHUB_API_TOKEN ist nicht konfiguriert.",
    "Mit GitHub lassen sich bisher nur Repos verbinden und Issues abgleichen.",
    "GIT_SERVER hat einen unbekannten Wert. Erlaubt sind forgejo und github.",
    "GIT_SERVER ist github, aber GITHUB_API_BASE_URL ist keine gültige https-Adresse.",
];

#[derive(Deserialize)]
struct DjangoReport {
    version: u8,
    exit_code: u8,
    stufe: Stufe,
    punkte: Vec<DjangoPoint>,
    /// Weitere Punkte neuerer Backends, nicht in Stufe und Exit-Code enthalten.
    #[serde(default)]
    zusatz: Vec<DjangoPoint>,
    // Eigenes Feld statt eines neuen Textes, damit ältere Doctor-Fassungen den Bericht weiter annehmen.
    #[serde(default)]
    worker_token_rejected: bool,
}

#[derive(Deserialize)]
struct DjangoPoint {
    id: String,
    stufe: Stufe,
    meldung: String,
    naechster_schritt: Option<String>,
    runbook: Option<String>,
}

fn django_points(out: &[u8], code: i64) -> Option<Report> {
    let input: DjangoReport = serde_json::from_slice(out).ok()?;
    let ids = ["datenbank", "migrationen", "secrets_key", "worker", "laeufe", "sperren"];
    if input.version != 1
        || input.punkte.len() != ids.len()
        || !ids.iter().all(|id| input.punkte.iter().any(|point| point.id == *id))
    {
        return None;
    }
    let mut report = Report { punkte: input.punkte.into_iter().map(DjangoPoint::checked).collect::<Option<_>>()? };
    if report.stufe() != input.stufe || report.exit_code() != input.exit_code || i64::from(input.exit_code) != code {
        return None;
    }
    report.punkte.extend(input.zusatz.into_iter().find(|point| point.id == "git_server").map(|point| {
        point.checked().unwrap_or_else(|| {
            let step = "Git-Server-Einstellung prüfen";
            Punkt::neu("git_server", NichtPruefbar, "Antwort des Backends unbekannt", step, "konfiguration")
        })
    }));
    if input.worker_token_rejected
        && let Some(point) = report.punkte.iter_mut().find(|point| point.id == "worker" && point.stufe == Warnung)
    {
        *point = Punkt::neu("worker", Warnung, "Worker-Token passt nicht", "Worker-Token prüfen", "konfiguration");
    }
    Some(report)
}

impl DjangoPoint {
    // Nur die festen Texte von doctor_check_db und dezimale Anzahlen dürfen den Container verlassen.
    fn checked(self) -> Option<Punkt> {
        let message = self.meldung.as_str();
        let count = |prefix| message.strip_prefix(prefix).is_some_and(|n| n.parse::<u64>().is_ok());
        let (step, anchor) = match (self.id.as_str(), self.stufe, message) {
            ("datenbank", Stufe::Ok, "Datenbank antwortet")
            | ("migrationen", Stufe::Ok, "Schema ist aktuell")
            | ("secrets_key", Stufe::Ok, "ja")
            | ("worker", Stufe::Ok, "Worker-Agent erreichbar" | "Worker absichtlich ausgeschaltet")
            | ("laeufe", Stufe::Ok, "Keine hängenden Läufe")
            | ("sperren", Stufe::Ok, "Keine verwaisten Migrationssperren")
            | ("git_server", Stufe::Ok, "Git-Server: forgejo")
                if self.naechster_schritt.is_none() && self.runbook.is_none() =>
            {
                return Some(Punkt::ok(self.id, self.meldung));
            }
            ("datenbank", Fehler, "Datenbank antwortet nicht")
            | ("migrationen", NichtPruefbar, "Datenbank antwortet nicht") => ("Verbindung prüfen", "datenbank"),
            ("migrationen", Fehler, "Migrationsstand nicht lesbar") => ("Migrationen prüfen", "migrationen"),
            ("migrationen", Fehler, _) if count("Offene Migrationen: ") => ("Migrationen prüfen", "migrationen"),
            ("secrets_key", Warnung, "nein") => ("Schlüsselkonfiguration prüfen", "konfiguration"),
            ("worker", Warnung, "Worker-Agent antwortet nicht") => ("Worker-Agent prüfen", "backend"),
            ("worker", NichtPruefbar, "Worker nicht erreichbar") => ("Worker-Konfiguration prüfen", "konfiguration"),
            ("laeufe", Warnung, _) if count("Hängende Läufe: ") => ("Läufe prüfen", "backend"),
            ("sperren", Warnung, _) if count("Verwaiste Migrationssperren: ") => ("Sperren prüfen", "migrationen"),
            ("worker" | "laeufe" | "sperren", NichtPruefbar, "Datenbankabfrage fehlgeschlagen") => {
                ("Datenbank prüfen", "datenbank")
            }
            ("git_server", Fehler, text) if GIT_SERVER_FEHLER.contains(&text) => {
                ("Git-Server-Einstellung prüfen", "konfiguration")
            }
            _ => return None,
        };
        (self.naechster_schritt.as_deref() == Some(step) && self.runbook.as_deref() == Some(anchor))
            .then(|| Punkt::neu(self.id, self.stufe, self.meldung, step, anchor))
    }
}

fn legacy_points(info: DbInfo) -> Report {
    let mut punkte = Vec::new();
    let engine = match info.engine.as_str() {
        "sqlite" => "sqlite",
        "postgresql" => "postgresql",
        _ => "Datenbank",
    };
    if info.db != "ok" {
        let step = "Datenbank-Container, Verbindung und Speicherplatz prüfen";
        punkte.push(Punkt::neu("datenbank", Fehler, format!("{engine} antwortet nicht"), step, "datenbank"));
        punkte.push(Punkt::neu("migrationen", NichtPruefbar, "Datenbank antwortet nicht", step, "datenbank"));
        return Report { punkte };
    }
    punkte.push(Punkt::ok("datenbank", format!("{engine} antwortet")));
    punkte.push(match info.offen {
        Some(0) => Punkt::ok("migrationen", "Schema ist aktuell"),
        Some(n) => {
            let step = "Datenbank sichern (kikokon doctor backup), dann: kikokon doctor restart backend";
            Punkt::neu("migrationen", Warnung, format!("{n} Migrationen offen"), step, "migrationen")
        }
        None => Punkt::neu("migrationen", NichtPruefbar, "Keine Angabe", "Logs des Backends ansehen", "migrationen"),
    });
    Report { punkte }
}

/// Belegter Anteil in Prozent wie bei `df`, dazu freie Bytes.
pub fn usage(path: &Path) -> std::io::Result<(u64, u64)> {
    let stat = rustix::fs::statvfs(path)?;
    let used = stat.f_blocks.saturating_sub(stat.f_bfree);
    let usable = used + stat.f_bavail;
    let percent = if usable == 0 { 0 } else { (used * 100).div_ceil(usable) };
    Ok((percent, stat.f_bavail * stat.f_frsize))
}

fn disk(config: &Config, id: &'static str, path: &Path) -> Punkt {
    let step = "Alte Images aufräumen, Sicherungen auslagern";
    match usage(path) {
        Err(_) => Punkt::neu(id, NichtPruefbar, "Verzeichnis nicht lesbar", "Pfad und Rechte prüfen", "speicherplatz"),
        Ok((percent, free)) => {
            let text = format!("{percent} % belegt, {} MiB frei", free >> 20);
            match percent {
                98.. => Punkt::neu(id, Fehler, text, step, "speicherplatz"),
                _ if percent >= config.disk_warn_percent => Punkt::neu(id, Warnung, text, step, "speicherplatz"),
                _ => Punkt::ok(id, text),
            }
        }
    }
}

fn log_file(config: &Config, punkte: &mut Vec<Punkt>) {
    let Some(path) = &config.log else {
        let step = "KIKOKON_DOCTOR_LOG setzen; ohne Protokoll sind Reparaturen gesperrt";
        punkte.push(Punkt::neu("protokoll", NichtPruefbar, "nicht konfiguriert", step, "konfiguration"));
        return;
    };
    let parent = path.parent().filter(|parent| !parent.as_os_str().is_empty()).unwrap_or(Path::new("."));
    punkte.push(disk(config, "speicherplatz.protokoll", parent));
    let mib = match path.metadata() {
        Ok(meta) => meta.len() >> 20,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => 0,
        Err(_) => {
            let step = "Rechte am Protokollordner prüfen";
            punkte.push(Punkt::neu("protokoll", NichtPruefbar, "nicht lesbar", step, "protokoll-archivieren"));
            return;
        }
    };
    punkte.push(if mib >= config.log_warn_mib {
        let text = format!("Protokoll ist {mib} MiB groß (Schwelle {} MiB)", config.log_warn_mib);
        Punkt::neu("protokoll", Warnung, text, "Protokoll archivieren", "protokoll-archivieren")
    } else {
        Punkt::ok("protokoll", format!("{mib} MiB"))
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::time::Duration;

    #[test]
    fn datenbank_ueber_http_ohne_docker() {
        for (ready, expected) in [(Some(true), Stufe::Ok), (Some(false), Fehler), (None, NichtPruefbar)] {
            let mut report = unavailable("Kein Docker", "Prüfen", "datenbank");
            apply_readiness(&mut report, ready);
            assert_eq!(report.punkte[0].stufe, expected);
            assert_eq!(report.punkte[1].stufe, NichtPruefbar);
            assert_eq!(report.exit_code(), if expected == Fehler { 2 } else { 3 });
        }
    }

    #[test]
    fn db_check_uebernimmt_nur_bestaetigte_befunde() {
        let secret = ["test", "wert", "42"].join("-");
        for (code, level, expected) in
            [(0, "ok", 0), (2, "fehler", 2), (3, "nicht_pruefbar", 3), (124, "fehler", 3), (2, "ok", 3)]
        {
            let input = json!({"version":1,"exit_code":code,"stufe":level,"detail":secret});
            let report = integrity_report(code, input.to_string().as_bytes());
            assert_eq!(report.exit_code(), expected);
            assert!(!report.text().contains(&secret));
            assert!(!report.json().to_string().contains(&secret));
        }
        assert_eq!(integrity_report(2, secret.as_bytes()).exit_code(), 3);
    }

    fn django_report() -> serde_json::Value {
        json!({
            "version": 1, "stufe": "warnung", "exit_code": 1,
            "punkte": [
                {"id":"datenbank","stufe":"ok","meldung":"Datenbank antwortet"},
                {"id":"migrationen","stufe":"ok","meldung":"Schema ist aktuell"},
                {"id":"secrets_key","stufe":"ok","meldung":"ja"},
                {"id":"worker","stufe":"nicht_pruefbar","meldung":"Worker nicht erreichbar",
                 "naechster_schritt":"Worker-Konfiguration prüfen","runbook":"konfiguration"},
                {"id":"laeufe","stufe":"warnung","meldung":"Hängende Läufe: 2",
                 "naechster_schritt":"Läufe prüfen","runbook":"backend"},
                {"id":"sperren","stufe":"warnung","meldung":"Verwaiste Migrationssperren: 1",
                 "naechster_schritt":"Sperren prüfen","runbook":"migrationen"}
            ]
        })
    }

    #[test]
    fn django_befunde_auch_bei_exit_eins() {
        let expected = django_report();
        let timeout = Duration::from_secs(5);
        let report = db_points(timeout, |cmd, idle, out, _| {
            assert_eq!(cmd, ["timeout", "5", "python", "manage.py", "doctor_check_db", "--json"]);
            assert_eq!(idle, timeout);
            out.write_all(expected.to_string().as_bytes()).map_err(|e| e.to_string())?;
            Ok(1)
        });
        assert_eq!(report.json(), expected);
    }

    #[test]
    fn django_uebernimmt_auch_ok_fehler_und_nicht_pruefbar() {
        let mut input = django_report();
        let points = &mut input["punkte"];
        points[4] = json!({"id":"laeufe","stufe":"ok","meldung":"Keine hängenden Läufe"});
        points[5] = json!({"id":"sperren","stufe":"ok","meldung":"Keine verwaisten Migrationssperren"});
        for (code, level) in [(3, "nicht_pruefbar"), (0, "ok"), (2, "fehler")] {
            if code == 0 {
                input["punkte"][3] = json!({"id":"worker","stufe":"ok","meldung":"Worker-Agent erreichbar"});
            }
            if code == 2 {
                input["punkte"][1] = json!({
                    "id":"migrationen","stufe":"fehler","meldung":"Offene Migrationen: 1",
                    "naechster_schritt":"Migrationen prüfen","runbook":"migrationen"
                });
            }
            input["exit_code"] = json!(code);
            input["stufe"] = json!(level);
            let report = db_points(Duration::from_secs(5), |_, _, out, _| {
                out.write_all(input.to_string().as_bytes()).map_err(|e| e.to_string())?;
                Ok(code)
            });
            assert_eq!(report.json(), input);
        }
    }

    fn mit_zusatz(zusatz: serde_json::Value) -> Report {
        let mut input = django_report();
        input["zusatz"] = zusatz;
        db_points(Duration::from_secs(5), |_, _, out, _| {
            out.write_all(input.to_string().as_bytes()).map_err(|e| e.to_string())?;
            Ok(1)
        })
    }

    #[test]
    fn git_server_steht_als_eigener_punkt_im_bericht() {
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../contracts/doctor/git-server.json");
        let contract: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let ok = json!({"id":"git_server","stufe":"ok","meldung":contract["ok"]});
        let report = mit_zusatz(json!([ok]));
        assert_eq!((report.exit_code(), &report.json()["punkte"][6]), (1, &ok));
        let errors = contract["fehler"].as_array().unwrap();
        assert_eq!(errors.len(), GIT_SERVER_FEHLER.len());
        for error in errors {
            let point = json!({
                "id":"git_server","stufe":"fehler","meldung":error,
                "naechster_schritt":contract["naechster_schritt"],"runbook":contract["runbook"]
            });
            let report = mit_zusatz(json!([point]));
            assert_eq!((report.exit_code(), &report.json()["punkte"][6]), (2, &point));
        }
    }

    #[test]
    fn unbekannter_zusatz_bleibt_vertraulich_und_verdeckt_nichts() {
        let secret = ["test", "wert", "42"].join("-");
        let report = mit_zusatz(json!([
            {"id":"git_server","stufe":"ok","meldung":secret},
            {"id":"datenbank","stufe":"fehler","meldung":secret},
            {"id":secret,"stufe":"fehler","meldung":secret}
        ]));
        assert_eq!(report.punkte.len(), 7);
        assert_eq!((report.punkte[6].id.as_ref(), report.punkte[6].stufe), ("git_server", NichtPruefbar));
        assert!(!report.json().to_string().contains(&secret));
        // Ein älteres Backend nennt den Git-Server nicht.
        assert_eq!(mit_zusatz(json!([])).punkte.len(), 6);
    }

    #[test]
    fn absichtlich_ausgeschalteter_worker_ist_kein_abbruch() {
        let mut input = django_report();
        input["punkte"][3] = json!({"id":"worker","stufe":"ok","meldung":"Worker absichtlich ausgeschaltet"});
        let report = db_points(Duration::from_secs(5), |_, _, out, _| {
            out.write_all(input.to_string().as_bytes()).map_err(|e| e.to_string())?;
            Ok(1)
        });
        assert_eq!(report.json(), input);
    }

    #[test]
    fn falsches_worker_token_ist_eine_warnung() {
        let mut input = django_report();
        // Den Text kennt auch ein älterer Doctor. Den Grund nennt das eigene Feld.
        input["punkte"][3] = json!({"id":"worker","stufe":"warnung","meldung":"Worker-Agent antwortet nicht",
            "naechster_schritt":"Worker-Agent prüfen","runbook":"backend"});
        let points = |input: &serde_json::Value| {
            db_points(Duration::from_secs(5), |_, _, out, _| {
                out.write_all(input.to_string().as_bytes()).map_err(|e| e.to_string())?;
                Ok(1)
            })
        };
        assert_eq!(points(&input).json(), input);
        input["worker_token_rejected"] = json!(true);
        let report = points(&input);
        let worker = |report: &Report| report.json()["punkte"][3].clone();
        let expected = json!({"id":"worker","stufe":"warnung","meldung":"Worker-Token passt nicht",
            "naechster_schritt":"Worker-Token prüfen","runbook":"konfiguration"});
        assert_eq!(worker(&report), expected);

        // Mehrere Worker: Die Zählung ersetzt den Punkt, der Grund bleibt. Ein älteres Backend nennt ihn nicht.
        for (rejected, message, step) in [
            (json!(1), ", Token passt nicht: 1", "das Token prüfen"),
            (json!(null), "", "die nicht erreichbaren Worker prüfen"),
        ] {
            let mut report = points(&input);
            let values = json!({"workers_configured":2,"workers_reachable":1,"workers_sleeping":0,
                "workers_token_rejected":rejected});
            apply_workers(&mut report, probe::workers(&values));
            let point = worker(&report);
            let text = format!("Worker erreichbar: 1 von 2, schlafend oder aus: 0, fehlend: 1{message}");
            assert_eq!((&point["stufe"], &point["meldung"]), (&json!("warnung"), &json!(text)));
            assert!(point["naechster_schritt"].as_str().unwrap().ends_with(step), "{point}");
        }
    }

    #[test]
    fn unvollstaendige_oder_abgebrochene_pruefung_ist_nicht_pruefbar() {
        let mut partial = django_report();
        partial["punkte"][5] = partial["punkte"][4].clone();
        for (code, input) in [(1, partial), (2, django_report()), (124, django_report())] {
            let report = db_points(Duration::from_secs(5), |cmd, _, out, _| {
                assert_eq!(cmd[4], "doctor_check_db");
                out.write_all(input.to_string().as_bytes()).map_err(|e| e.to_string())?;
                Ok(code)
            });
            assert_eq!(report.exit_code(), 3);
            assert_eq!(report.punkte.len(), 2);
        }
    }

    #[test]
    fn nur_unbekannter_befehl_nutzt_alten_weg() {
        let mut calls = 0;
        let report = db_points(Duration::from_secs(5), |cmd, idle, out, err| {
            calls += 1;
            if calls == 1 {
                assert_eq!(cmd[4], "doctor_check_db");
                err.write_all(b"Unknown command: 'doctor_check_db'\nType 'manage.py help' for usage.\n")
                    .map_err(|e| e.to_string())?;
                return Ok(1);
            }
            assert_eq!(cmd[3], "-c");
            assert!(idle <= Duration::from_secs(5));
            out.write_all(br#"{"db":"ok","engine":"sqlite","offen":2}"#).map_err(|e| e.to_string())?;
            Ok(0)
        });
        assert_eq!(calls, 2);
        assert_eq!(report.exit_code(), 1);
        assert_eq!(report.json()["punkte"][1]["id"], "migrationen");

        let report = db_points(Duration::from_secs(5), |cmd, _, _, _| {
            assert_eq!(cmd[4], "doctor_check_db");
            Ok(1)
        });
        assert_eq!(report.exit_code(), 3);
    }

    #[test]
    fn keine_vertraulichen_texte_in_der_ausgabe() {
        let secret = ["test", "wert", "42"].join("-");
        for field in ["id", "meldung", "naechster_schritt", "runbook"] {
            let mut input = django_report();
            input["punkte"][3][field] = json!(secret);
            let report = db_points(Duration::from_secs(5), |_, _, out, err| {
                err.write_all(secret.as_bytes()).map_err(|e| e.to_string())?;
                out.write_all(input.to_string().as_bytes()).map_err(|e| e.to_string())?;
                Ok(1)
            });
            assert_eq!(report.exit_code(), 3);
            assert!(!report.text().contains(&secret));
            assert!(!report.json().to_string().contains(&secret));
        }
        let report = db_points(Duration::from_secs(5), |cmd, _, out, err| {
            if cmd[3] == "-c" {
                out.write_all(json!({"db":"ok","engine":secret,"offen":0}).to_string().as_bytes())
                    .map_err(|e| e.to_string())?;
                return Ok(0);
            }
            err.write_all(b"Unknown command: 'doctor_check_db'\n").map_err(|e| e.to_string())?;
            Ok(1)
        });
        assert!(!report.text().contains(&secret));
        assert!(!report.json().to_string().contains(&secret));
    }
}
