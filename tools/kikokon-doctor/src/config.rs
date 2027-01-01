//! Konfiguration ausschließlich aus `KIKOKON_*`-Umgebungsvariablen.

use std::{path::PathBuf, time::Duration};

#[derive(Debug, Clone, PartialEq)]
pub enum DockerAddr {
    Unix(PathBuf),
    Tcp(String),
}

#[derive(Debug, Clone)]
pub struct Config {
    pub health_url: Option<String>,
    pub ui_url: Option<String>,
    pub docker: Option<DockerAddr>,
    pub prefix: String,
    /// Dienste, die laufen müssen; ihr Fehlen ist ein Fehler.
    pub expected: Vec<String>,
    pub log: Option<PathBuf>,
    pub log_warn_mib: u64,
    pub disk_warn_percent: u64,
    pub backup_dir: Option<PathBuf>,
    pub timeout: Duration,
    pub python_timeout: Duration,
    pub start_timeout: Duration,
    pub readonly: bool,
    pub listen: String,
    /// Container, mit dessen Programm sich dieses vergleicht
    pub waechter: String,
}

impl Config {
    pub fn from_env() -> Result<Self, String> {
        Self::from_lookup(|name| std::env::var(name).ok())
    }

    pub fn from_lookup(get: impl Fn(&str) -> Option<String>) -> Result<Self, String> {
        let text = |name: &str| get(name).map(|value| value.trim().to_owned()).filter(|value| !value.is_empty());
        let number = |name: &str, default: u64, max: u64| match text(name) {
            None => Ok(default),
            Some(value) => match value.parse() {
                Ok(n) if (1..=max).contains(&n) => Ok(n),
                _ => Err(format!("{name}: ganze Zahl von 1 bis {max} erwartet")),
            },
        };
        // Nicht gesetzt = üblicher Socket, bewusst leer = keine Docker-Quelle (z. B. OpenShift).
        let docker = match get("KIKOKON_DOCKER_URL").as_deref().map(str::trim) {
            None => Some(DockerAddr::Unix("/var/run/docker.sock".into())),
            Some("") => None,
            Some(url) => Some(docker_addr(url)?),
        };
        Ok(Self {
            health_url: text("KIKOKON_HEALTH_URL"),
            ui_url: text("KIKOKON_UI_URL"),
            docker,
            prefix: text("KIKOKON_CONTAINER_PREFIX").unwrap_or_else(|| "kikokon-".into()),
            expected: text("KIKOKON_CONTAINERS")
                .unwrap_or_else(|| "backend,frontend".into())
                .split(',')
                .map(|name| name.trim().to_owned())
                .filter(|name| !name.is_empty())
                .collect(),
            log: text("KIKOKON_DOCTOR_LOG").map(Into::into),
            log_warn_mib: number("KIKOKON_DOCTOR_LOG_WARN_MIB", 10, 1_000_000)?,
            disk_warn_percent: number("KIKOKON_DISK_WARN_PERCENT", 85, 100)?,
            backup_dir: text("KIKOKON_BACKUP_DIR").map(Into::into),
            timeout: Duration::from_secs(number("KIKOKON_TIMEOUT_SECONDS", 5, 300)?),
            python_timeout: Duration::from_secs(number("KIKOKON_PYTHON_TIMEOUT_SECONDS", 60, 3600)?),
            start_timeout: Duration::from_secs(number("KIKOKON_START_TIMEOUT_SECONDS", 120, 3600)?),
            readonly: match text("KIKOKON_DOCTOR_READONLY").as_deref() {
                None | Some("0") => false,
                Some("1") => true,
                Some(_) => return Err("KIKOKON_DOCTOR_READONLY: 0 oder 1 erwartet".into()),
            },
            listen: text("KIKOKON_WAECHTER_LISTEN").unwrap_or_else(|| "0.0.0.0:9109".into()),
            waechter: match text("KIKOKON_WAECHTER_CONTAINER") {
                None => "kikokon-waechter".into(),
                Some(name) if container_name(&name) => name,
                Some(_) => return Err("KIKOKON_WAECHTER_CONTAINER: Name eines Containers erwartet".into()),
            },
        })
    }
}

/// Wie Docker selbst. Der Name steht in der Adresse der Abfrage und darf sie nicht verändern.
fn container_name(name: &str) -> bool {
    name.starts_with(|c: char| c.is_ascii_alphanumeric())
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
}

fn docker_addr(url: &str) -> Result<DockerAddr, String> {
    if let Some(path) = url.strip_prefix("unix://") {
        return Ok(DockerAddr::Unix(path.into()));
    }
    let host = url.strip_prefix("tcp://").or_else(|| url.strip_prefix("http://"));
    match host.map(|host| host.trim_end_matches('/')) {
        Some(host) if !host.is_empty() && !host.contains('/') => Ok(DockerAddr::Tcp(host.into())),
        _ => Err("KIKOKON_DOCKER_URL: unix://PFAD, tcp://HOST:PORT oder http://HOST:PORT erwartet".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(vars: &[(&str, &str)]) -> Result<Config, String> {
        Config::from_lookup(|name| vars.iter().find(|(key, _)| *key == name).map(|(_, value)| value.to_string()))
    }

    #[test]
    fn standardwerte_sind_neutral() {
        let config = config(&[]).unwrap();
        assert_eq!(config.health_url, None);
        assert_eq!(config.log, None);
        assert_eq!(config.docker, Some(DockerAddr::Unix("/var/run/docker.sock".into())));
        assert_eq!(config.expected, ["backend", "frontend"]);
        assert!(!config.readonly);
    }

    #[test]
    fn leere_docker_adresse_schaltet_die_quelle_ab() {
        assert_eq!(config(&[("KIKOKON_DOCKER_URL", "")]).unwrap().docker, None);
    }

    #[test]
    fn docker_proxy_als_tcp_oder_http() {
        for url in ["tcp://proxy:2375", "http://proxy:2375/"] {
            let config = config(&[("KIKOKON_DOCKER_URL", url)]).unwrap();
            assert_eq!(config.docker, Some(DockerAddr::Tcp("proxy:2375".into())));
        }
        assert!(config(&[("KIKOKON_DOCKER_URL", "https://proxy")]).unwrap_err().contains("KIKOKON_DOCKER_URL"));
    }

    #[test]
    fn ungueltige_werte_nennen_die_variable() {
        for (name, value) in [
            ("KIKOKON_DISK_WARN_PERCENT", "viel"),
            ("KIKOKON_DISK_WARN_PERCENT", "101"),
            ("KIKOKON_TIMEOUT_SECONDS", "0"),
            ("KIKOKON_DOCTOR_READONLY", "vielleicht"),
            ("KIKOKON_WAECHTER_CONTAINER", "a/../b"),
            ("KIKOKON_WAECHTER_CONTAINER", "..?x"),
        ] {
            assert!(config(&[(name, value)]).unwrap_err().contains(name), "{name}={value}");
        }
    }
}
