mod bericht;
mod checks;
mod config;
mod delegate;
mod docker;
mod probe;
mod protocol;
mod repair;
mod report;
mod restore;
mod rollback;
mod schwaerzen;
mod stand;
mod update;
mod waechter;

use std::{
    path::{Path, PathBuf},
    process::ExitCode,
};

use clap::{Args, Parser, Subcommand, ValueEnum};

use crate::{
    config::Config,
    docker::Docker,
    protocol::{Entry, Ergebnis, append},
    repair::{Options, Outcome},
    report::{Report, Stufe},
    update::Vergleich,
};

/// Falscher Aufruf oder falsche Konfiguration (`EX_USAGE`), getrennt von den Codes der Prüfung.
const USAGE: u8 = 64;

/// Prüft und repariert eine KIKokon-Installation von außen.
#[derive(Parser)]
#[command(name = "kikokon", version = stand::version())]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

impl Cli {
    fn parse_argv(argv: Vec<std::ffi::OsString>) -> Result<Self, clap::Error> {
        let mut cli = Self::try_parse_from(&argv)?;
        // clap verbraucht ein führendes "--" als Trennzeichen. Django braucht auch dieses Argument.
        if argv.get(3).is_some_and(|arg| arg == "--")
            && let Command::Doctor(Doctor::Runs { args } | Doctor::Locks { args } | Doctor::Automation { args }) =
                &mut cli.command
        {
            args.insert(0, "--".into());
        }
        Ok(cli)
    }
}

#[derive(Subcommand)]
enum Command {
    /// Prüfen und reparieren
    #[command(subcommand)]
    Doctor(Doctor),
    /// Messwerte für Prometheus unter /metrics bereitstellen, nur lesend
    Waechter,
}

#[derive(Subcommand)]
enum Doctor {
    /// Hängende Läufe anzeigen oder bearbeiten
    #[command(disable_help_flag = true)]
    Runs {
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
    /// Sperren anzeigen oder lösen
    #[command(disable_help_flag = true)]
    Locks {
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
    /// Automatikstatus anzeigen, pausieren oder fortsetzen
    #[command(disable_help_flag = true)]
    Automation {
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
    /// Gesamtdiagnose, ändert nichts
    Check {
        /// Ausgabe als JSON
        #[arg(long)]
        json: bool,
    },
    /// Datenbank prüfen
    #[command(subcommand)]
    Db(Db),
    /// Prüfergebnis, Logs und passende Anleitung geschwärzt in einem Text ausgeben, z. B. für eine KI
    Bericht,
    /// Prod-Historie und Rückweg prüfen, Anleitung ausgeben
    Rollback {
        /// Unbelegter Kandidat für den Notfall ohne Datenbank
        #[arg(long)]
        tag: Option<String>,
    },
    /// Einen Container neu starten
    Restart {
        dienst: Dienst,
        #[command(flatten)]
        change: Change,
    },
    /// Einen gestoppten Container starten
    Start {
        dienst: Dienst,
        #[command(flatten)]
        change: Change,
    },
    /// Die Datenbank und ein mitgeliefertes Forgejo in KIKOKON_BACKUP_DIR sichern
    Backup {
        #[command(flatten)]
        change: Change,
    },
    /// Dieses Programm durch das aus dem Wächter-Container ersetzen, das bisherige bleibt daneben liegen
    Update {
        #[command(flatten)]
        change: Change,
    },
    /// Eine Sicherung zurückspielen, vorher den jetzigen Stand sichern
    Restore {
        /// Pfad oder Name einer Datei in KIKOKON_BACKUP_DIR
        datei: PathBuf,
        #[command(flatten)]
        change: Change,
    },
}

#[derive(Subcommand)]
enum Db {
    /// Integrität der Datenbank lesend prüfen
    Check {
        /// Ausgabe als JSON
        #[arg(long)]
        json: bool,
    },
}

#[derive(Args)]
struct Change {
    /// Nur anzeigen, was passieren würde
    #[arg(long)]
    dry_run: bool,
    /// Ohne Rückfrage ausführen
    #[arg(long)]
    yes: bool,
}

#[derive(Clone, Copy, ValueEnum)]
enum Dienst {
    Backend,
    Frontend,
    Postgres,
}

impl Dienst {
    fn name(self) -> &'static str {
        match self {
            Self::Backend => "backend",
            Self::Frontend => "frontend",
            Self::Postgres => "postgres",
        }
    }
}

fn main() -> ExitCode {
    let cli = match Cli::parse_argv(std::env::args_os().collect()) {
        Ok(cli) => cli,
        Err(error) => {
            let _ = error.print();
            return if error.use_stderr() { USAGE.into() } else { ExitCode::SUCCESS };
        }
    };
    let config = match Config::from_env() {
        Ok(config) => config,
        Err(error) => {
            eprintln!("Konfiguration ungültig. {error}");
            return USAGE.into();
        }
    };
    let code = match cli.command {
        Command::Waechter => match waechter::serve(&config) {
            Ok(never) => match never {},
            Err(error) => {
                eprintln!("Wächter kann nicht auf {} lauschen: {error}", config.listen);
                2
            }
        },
        Command::Doctor(Doctor::Check { json }) => {
            let report = checks::run(&config);
            let vergleich = vergleichen(&config, &report);
            check(&config, json, "doctor check", report, Some(vergleich))
        }
        Command::Doctor(Doctor::Db(Db::Check { json })) => {
            check(&config, json, "doctor db check", checks::integrity(&config), None)
        }
        Command::Doctor(Doctor::Runs { args }) => delegate::execute(&config, "runs", &args),
        Command::Doctor(Doctor::Locks { args }) => delegate::execute(&config, "locks", &args),
        Command::Doctor(Doctor::Automation { args }) => delegate::execute(&config, "automation", &args),
        Command::Doctor(Doctor::Rollback { tag }) => rollback::execute(&config, tag.as_deref()),
        Command::Doctor(Doctor::Bericht) => {
            print!("{}", bericht::erstellen(&config));
            eprintln!("Bitte vor dem Weitergeben durchlesen: Namen und Inhalte erkennt das Schwärzen nicht.");
            log(&config, Entry::new("doctor bericht".into(), false, Ergebnis::Ok, 0, "Bericht ausgegeben".into()));
            0
        }
        Command::Doctor(Doctor::Restart { dienst, change }) => {
            let command = format!("doctor restart {}", dienst.name());
            change_with(&config, command, &change, |docker, options| {
                repair::container(&config, docker, "restart", dienst.name(), options)
            })
        }
        Command::Doctor(Doctor::Start { dienst, change }) => {
            let command = format!("doctor start {}", dienst.name());
            change_with(&config, command, &change, |docker, options| {
                repair::container(&config, docker, "start", dienst.name(), options)
            })
        }
        Command::Doctor(Doctor::Backup { change }) => with_backup_dir(&config, |dir| backup(&config, dir, &change)),
        Command::Doctor(Doctor::Update { change }) => {
            change_with(&config, "doctor update".into(), &change, |_, options| update::update(&config, options))
        }
        Command::Doctor(Doctor::Restore { datei, change }) => with_backup_dir(&config, |dir| {
            change_with(&config, "doctor restore".into(), &change, |docker, options| {
                restore::restore(&config, docker, dir, &datei, options)
            })
        }),
    };
    code.into()
}

fn with_backup_dir(config: &Config, action: impl FnOnce(&Path) -> u8) -> u8 {
    match &config.backup_dir {
        None if !config.readonly => {
            eprintln!("KIKOKON_BACKUP_DIR ist nicht gesetzt (vorhandener Ordner für Sicherungen).");
            USAGE
        }
        dir => action(dir.as_deref().unwrap_or("".as_ref())),
    }
}

/// Sichert KIKokon und danach ein mitgeliefertes Forgejo. Beides steht einzeln im Protokoll: Scheitert Forgejo, gilt die
/// Sicherung von KIKokon trotzdem.
fn backup(config: &Config, dir: &Path, change: &Change) -> u8 {
    let stamp = repair::stamp();
    let code = change_with(config, "doctor backup".into(), change, |docker, options| {
        repair::backup(config, docker, dir, &stamp, options)
    });
    let docker = config.docker.as_ref().map(|addr| Docker::new(addr.clone(), config.timeout));
    let bundled = docker.filter(|_| !config.readonly).map(|docker| repair::has_forgejo(config, &docker));
    if code != 0 {
        if let Some(Ok(true)) = bundled {
            eprintln!("Auch Forgejo wurde nicht gesichert.");
        }
        return code;
    }
    // Lässt sich die Containerliste nicht lesen, meldet die Sicherung den Fehler.
    if let None | Some(Ok(false)) = bundled {
        return code;
    }
    change_with(config, "doctor backup forgejo".into(), change, |docker, options| {
        repair::backup_forgejo(config, docker, dir, &stamp, options)
    })
}

/// Antwortet Docker nicht, steht der Grund schon im Befund.
fn vergleichen(config: &Config, report: &Report) -> Vergleich {
    let docker = report.punkte.iter().find(|punkt| punkt.id == "docker" && punkt.stufe != Stufe::Ok);
    docker.map_or_else(|| update::vergleichen(config), |p| Vergleich::NichtVergleichbar(p.meldung.clone()))
}

/// Der Vergleich ist nur ein Hinweis. Er zählt weder für die Stufe noch für den Exit-Code.
fn check(config: &Config, json: bool, command: &str, report: Report, vergleich: Option<Vergleich>) -> u8 {
    if json {
        let mut out = report.json();
        if let Some(vergleich) = &vergleich {
            out["programm"] = vergleich.json();
        }
        println!("{out:#}");
    } else {
        print!("{}{}", report.text(), vergleich.map(|vergleich| vergleich.text()).unwrap_or_default());
    }
    let count = |stufe| report.punkte.iter().filter(|punkt| punkt.stufe == stufe).count();
    let message = match report.stufe() {
        Stufe::Ok => "Alle Punkte ok".into(),
        _ => format!(
            "{} Fehler, {} Warnungen, {} nicht prüfbar",
            count(Stufe::Fehler),
            count(Stufe::Warnung),
            count(Stufe::NichtPruefbar)
        ),
    };
    // Das Ergebnis beschreibt den Aufruf: Eine Prüfung mit Befund ist trotzdem gelaufen, der Befund steht im Exit-Code.
    log(config, Entry::new(command.into(), false, Ergebnis::Ok, report.exit_code(), message));
    report.exit_code()
}

fn change_with(
    config: &Config,
    command: String,
    change: &Change,
    action: impl FnOnce(&Docker, &Options) -> Outcome,
) -> u8 {
    if config.readonly {
        eprintln!("Dieses Programm läuft hier nur lesend. Reparaturen sind auf dem Docker-Rechner möglich.");
        return 2;
    }
    if config.log.is_none() {
        eprintln!("KIKOKON_DOCTOR_LOG ist nicht gesetzt. Ohne Protokoll wird nichts geändert.");
        return USAGE;
    }
    let options = Options { dry_run: change.dry_run, yes: change.yes };
    let (result, message) = match &config.docker {
        Some(addr) => action(&Docker::new(addr.clone(), config.timeout), &options),
        None => (Ergebnis::Fehler, "Docker ist nicht konfiguriert".into()),
    };
    let code = match result {
        Ergebnis::Ok => 0,
        Ergebnis::Fehler => 2,
        Ergebnis::Abgebrochen => 4,
    };
    if result == Ergebnis::Fehler {
        eprintln!("{message}")
    } else {
        println!("{message}")
    }
    log(config, Entry::new(command, options.dry_run, result, code, message));
    code
}

/// Ein Schreibfehler hält eine Reparatur nicht auf: Gerade bei voller Platte wird sie gebraucht.
fn log(config: &Config, entry: Entry) {
    if config.readonly {
        return;
    }
    match &config.log {
        None => eprintln!("Hinweis: KIKOKON_DOCTOR_LOG ist nicht gesetzt, der Aufruf wird nicht protokolliert."),
        Some(path) => {
            if let Err(error) = append(path, entry) {
                eprintln!("Achtung: Protokoll nicht geschrieben ({}).", error.kind());
            }
        }
    }
}
