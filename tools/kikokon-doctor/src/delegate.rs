use crate::{
    config::Config,
    docker::Docker,
    protocol::{Entry, Ergebnis},
};

const RUNBOOK: &str = "Python-Umgebung startet nicht → Runbook";

pub fn rollback_json(config: &Config) -> Option<String> {
    if config.readonly {
        return None;
    }
    let docker = Docker::new(config.docker.clone()?, config.timeout);
    let mut out = Vec::new();
    let code = docker
        .exec(
            &format!("{}backend", config.prefix),
            &["python", "manage.py", "doctor_rollback", "--json"],
            config.python_timeout,
            &mut out,
        )
        .ok()?;
    if code != 0 {
        return None;
    }
    String::from_utf8(out).ok()
}

pub fn execute(config: &Config, name: &str, args: &[String]) -> u8 {
    if !config.readonly && config.log.is_none() {
        eprintln!("KIKOKON_DOCTOR_LOG ist nicht gesetzt. Django-Befehle brauchen ein Protokoll.");
        return crate::USAGE;
    }
    run(config, name, args, |cmd| {
        let addr = config.docker.as_ref().ok_or("Docker ist nicht konfiguriert")?;
        let docker = Docker::new(addr.clone(), config.timeout);
        docker.exec_interactive(&format!("{}backend", config.prefix), cmd, config.python_timeout)
    })
}

fn run(config: &Config, name: &str, args: &[String], exec: impl FnOnce(&[&str]) -> Result<u8, String>) -> u8 {
    if config.readonly {
        eprintln!("Dieses Programm läuft hier nur lesend. Django-Befehle sind auf dem Docker-Rechner möglich.");
        return 2;
    }
    let django = format!("doctor_{name}");
    let mut cmd = vec!["python", "manage.py", &django];
    cmd.extend(args.iter().map(String::as_str));
    let (code, message) = match exec(&cmd) {
        Err(error) => {
            eprintln!("{error}\n{RUNBOOK}");
            (2, RUNBOOK)
        }
        Ok(code @ (124 | 126 | 127)) => {
            eprintln!("{RUNBOOK}");
            (code, RUNBOOK)
        }
        Ok(code) => (code, "Django-Befehl beendet"),
    };
    let result = match code {
        0 => Ergebnis::Ok,
        4 => Ergebnis::Abgebrochen,
        _ => Ergebnis::Fehler,
    };
    let command = masked_command(name, args);
    crate::log(config, Entry::new(command, args.iter().any(|arg| arg == "--dry-run"), result, code, message.into()));
    code
}

fn masked_command(name: &str, args: &[String]) -> String {
    let mut command = format!("doctor {name}");
    for arg in args {
        let masked = match arg.as_str() {
            "--dry-run" | "--force" | "--yes" | "--abort" | "--reset" | "--release" | "--token" | "--password"
            | "status" | "pause" | "resume" | "--help" => arg,
            _ if arg.starts_with("--abort=") => "--abort=***",
            _ if arg.starts_with("--reset=") => "--reset=***",
            _ if arg.starts_with("--release=") => "--release=***",
            _ if arg.starts_with("--password=") => "--password=***",
            _ if arg.starts_with("--token=") => "--token=***",
            _ => "***",
        };
        if command.len() + masked.len() > 1024 {
            command.push_str(" …");
            break;
        }
        command.push(' ');
        command.push_str(masked);
    }
    command
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Cli, Command, Doctor};
    use clap::Parser;

    #[test]
    fn erfolg_protokolliert_ohne_rohdaten() -> Result<(), Box<dyn std::error::Error>> {
        let path = std::env::temp_dir().join(format!("delegate-ok-{}.jsonl", std::process::id()));
        let config = Config { log: Some(path.clone()), ..Config::from_lookup(|_| None)? };
        let value = ["test", "wert"].join(" ");
        let args = ["--release".into(), value.clone(), "--force".into()];
        assert_eq!(run(&config, "locks", &args, |_| Ok(0)), 0);
        let line = std::fs::read_to_string(&path)?;
        std::fs::remove_file(path)?;
        assert!(!line.contains(&value));
        let entry: serde_json::Value = serde_json::from_str(&line)?;
        assert_eq!(entry["result"], "ok");
        assert_eq!(entry["exit_code"], 0);
        assert_eq!(entry["command"], "doctor locks --release *** --force");
        Ok(())
    }

    #[test]
    fn waechter_und_freie_befehle_gesperrt() -> Result<(), String> {
        let config = Config::from_lookup(|_| None)?;
        let config = Config { readonly: true, ..config };
        for (name, action) in [("runs", "--abort"), ("locks", "--release"), ("automation", "pause")] {
            assert_eq!(run(&config, name, &[action.into()], |_| panic!("Django darf nicht starten")), 2);
        }
        assert!(Cli::try_parse_from(["kikokon", "doctor", "sh", "-c", "status"]).is_err());
        Ok(())
    }

    #[test]
    fn startfehler_und_maskierte_argumente_im_protokoll() -> Result<(), Box<dyn std::error::Error>> {
        let path = std::env::temp_dir().join(format!("delegate-{}.jsonl", std::process::id()));
        let config = Config { log: Some(path.clone()), ..Config::from_lookup(|_| None)? };
        let value = ["test", "wert"].join(" ");
        let args = ["--token".into(), value.clone(), format!("--password={value}"), "--dry-run".into()];
        assert_eq!(run(&config, "runs", &args, |_| Err("Zeitlimit erreicht".into())), 2);
        let line = std::fs::read_to_string(&path)?;
        std::fs::remove_file(path)?;
        assert!(!line.contains(&value));
        let entry: serde_json::Value = serde_json::from_str(&line)?;
        assert_eq!(entry["result"], "fehler");
        assert_eq!(entry["message"], "Python-Umgebung startet nicht → Runbook");
        assert_eq!(entry["dry_run"], true);
        assert_eq!(entry["command"], "doctor runs --token *** --password=*** --dry-run");
        Ok(())
    }

    #[test]
    fn django_reicht_argumente_und_exit_code_durch() -> Result<(), Box<dyn std::error::Error>> {
        let config = Config::from_lookup(|_| None)?;
        for (name, args) in [
            ("runs", vec!["--abort", "ID", "--dry-run"]),
            ("locks", vec!["--release", "worktree:ü ; $()", "--force", "--", ""]),
            ("automation", vec!["pause", "--dry-run"]),
            ("runs", vec!["--help"]),
            ("locks", vec!["--", "--help"]),
        ] {
            let argv = ["kikokon", "doctor", name].into_iter().chain(args.iter().copied()).map(Into::into).collect();
            let cli = Cli::parse_argv(argv)?;
            let Command::Doctor(doctor) = cli.command else { panic!("doctor erwartet") };
            let (command, forwarded) = match doctor {
                Doctor::Runs { args } => ("runs", args),
                Doctor::Locks { args } => ("locks", args),
                Doctor::Automation { args } => ("automation", args),
                _ => panic!("Django-Befehl erwartet"),
            };
            let code = run(&config, command, &forwarded, |cmd| {
                let django = format!("doctor_{name}");
                assert_eq!(cmd, ["python", "manage.py", &django].into_iter().chain(args).collect::<Vec<_>>());
                Ok(4)
            });
            assert_eq!(code, 4);
        }
        Ok(())
    }
}
