//! `/metrics` im Prometheus-Textformat. Vertrag: `contracts/doctor/metrics.md`.

use std::{
    convert::Infallible,
    io::{self, Read, Write},
    net::{TcpListener, TcpStream},
    path::Path,
    thread,
    time::Duration,
};

use crate::{
    config::Config,
    docker::{Docker, Listed},
    probe::{Probe, database, operations, probe, workers},
};

/// Eine Verbindung nach der anderen: Prometheus fragt selten, und so kann niemand den Wächter mit Verbindungen überlasten.
pub fn serve(config: &Config) -> io::Result<Infallible> {
    let listener = TcpListener::bind(&config.listen)?;
    println!("Wächter lauscht auf {}", listener.local_addr()?);
    loop {
        // Ein Fehler betrifft nur diese eine Verbindung; die Pause verhindert eine Endlosschleife unter Volllast.
        match listener.accept() {
            Ok((stream, _)) => drop(answer(stream, config)),
            Err(_) => thread::sleep(Duration::from_millis(100)),
        }
    }
}

fn answer(mut stream: TcpStream, config: &Config) -> io::Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(2)))?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    let mut request = Vec::new();
    let mut buf = [0; 1024];
    while !request.windows(4).any(|part| part == b"\r\n\r\n") {
        let n = stream.read(&mut buf)?;
        if n == 0 || request.len() > 8192 {
            return Ok(());
        }
        request.extend_from_slice(&buf[..n]);
    }
    let (status, body) = if request.starts_with(b"GET /metrics ") {
        ("200 OK", render(config))
    } else {
        ("404 Not Found", "Nur GET /metrics\n".into())
    };
    write!(
        stream,
        "HTTP/1.1 {status}\r\nContent-Type: text/plain; version=0.0.4; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    )
}

struct Family {
    name: &'static str,
    kind: &'static str,
    help: &'static str,
    /// Labels ohne Klammern (leer = keine) und Wert
    samples: Vec<(String, f64)>,
}

fn render(config: &Config) -> String {
    let docker = config.docker.clone().map(|addr| Docker::new(addr, config.timeout));
    // Gleichzeitig messen, damit hängende Quellen zusammen nur ein Zeitlimit kosten.
    let (health, ui, containers, values, ready) = thread::scope(|scope| {
        let health = scope.spawn(|| config.health_url.as_deref().map(|url| probe(url, config.timeout, true)));
        let ready = scope.spawn(|| config.health_url.as_deref().and_then(|url| database(url, config.timeout)));
        let values = scope.spawn(|| config.health_url.as_deref().and_then(|url| operations(url, config.timeout)));
        let ui = scope.spawn(|| config.ui_url.as_deref().map(|url| probe(url, config.timeout, false)));
        let containers = docker.as_ref().and_then(|docker| docker.list(&config.prefix).ok());
        (
            health.join().unwrap_or(None),
            ui.join().unwrap_or(None),
            containers,
            values.join().unwrap_or(None),
            ready.join().unwrap_or(None),
        )
    });
    format_metrics(config, health, ui, docker.as_ref(), containers, &values.unwrap_or_default(), ready)
}

fn format_metrics(
    config: &Config,
    health: Option<Probe>,
    ui: Option<Probe>,
    docker: Option<&Docker>,
    containers: Option<Vec<Listed>>,
    values: &serde_json::Value,
    ready: Option<bool>,
) -> String {
    let volume = config.log.as_deref().and_then(Path::parent).and_then(|dir| rustix::fs::statvfs(dir).ok());

    let sources = |values: [(&str, bool); 4]| {
        values.into_iter().map(|(source, on)| (format!("source=\"{source}\""), f64::from(u8::from(on)))).collect()
    };
    let up = |probe: &Option<Probe>| plain(probe.as_ref().map(|probe| f64::from(u8::from(probe.result.is_ok()))));
    let seconds = |probe: &Option<Probe>| plain(probe.as_ref().map(|probe| probe.elapsed.as_secs_f64()));
    let list = containers.as_deref().unwrap_or_default();
    let worker = &values["worker_online"];
    let disabled = match worker {
        serde_json::Value::Bool(_) => Some(0.0),
        serde_json::Value::String(state) if state == "disabled" => Some(1.0),
        _ => None,
    };
    let workers = workers(values);
    let families = [
        Family {
            name: "kikokon_source_configured",
            kind: "gauge",
            help: "Quelle ist eingerichtet",
            samples: sources([
                ("health", config.health_url.is_some()),
                ("ui", config.ui_url.is_some()),
                ("docker", docker.is_some()),
                ("volume", config.log.is_some()),
            ]),
        },
        Family {
            name: "kikokon_source_available",
            kind: "gauge",
            help: "Quelle liefert Werte",
            samples: sources([
                ("health", health.is_some()),
                ("ui", ui.is_some()),
                ("docker", containers.is_some()),
                ("volume", volume.is_some()),
            ]),
        },
        Family { name: "kikokon_health_up", kind: "gauge", help: "Backend antwortet mit ok", samples: up(&health) },
        Family {
            name: "kikokon_health_response_seconds",
            kind: "gauge",
            help: "Dauer der Backend-Abfrage",
            samples: seconds(&health),
        },
        Family {
            name: "kikokon_database_up",
            kind: "gauge",
            help: "Backend erreicht die Datenbank",
            samples: plain(ready.map(|ok| f64::from(u8::from(ok)))),
        },
        Family { name: "kikokon_ui_up", kind: "gauge", help: "Oberfläche antwortet", samples: up(&ui) },
        Family {
            name: "kikokon_ui_response_seconds",
            kind: "gauge",
            help: "Dauer der Abfrage der Oberfläche",
            samples: seconds(&ui),
        },
        Family {
            name: "kikokon_container_running",
            kind: "gauge",
            help: "Container läuft",
            samples: if containers.is_some() { running(config, list) } else { vec![] },
        },
        Family {
            name: "kikokon_container_healthy",
            kind: "gauge",
            help: "Eigene Prüfung des Containers bestanden",
            samples: per_container(list, |container| container.healthy().map(|ok| f64::from(u8::from(ok)))),
        },
        Family {
            name: "kikokon_container_restarts_total",
            kind: "counter",
            help: "Neustarts seit dem Anlegen des Containers",
            samples: per_container(list, |container| {
                docker?.inspect(container.name()).ok().map(|details| details.restarts as f64)
            }),
        },
        Family {
            name: "kikokon_log_volume_size_bytes",
            kind: "gauge",
            help: "Größe des Dateisystems mit dem Protokoll",
            samples: plain(
                volume.as_ref().map(|stat| ((stat.f_blocks - stat.f_bfree + stat.f_bavail) * stat.f_frsize) as f64),
            ),
        },
        Family {
            name: "kikokon_log_volume_free_bytes",
            kind: "gauge",
            help: "Freier Platz im Dateisystem mit dem Protokoll",
            samples: plain(volume.as_ref().map(|stat| (stat.f_bavail * stat.f_frsize) as f64)),
        },
        Family {
            name: "kikokon_worker_online",
            kind: "gauge",
            help: "Worker ist erreichbar",
            samples: plain(worker.as_bool().map(|online| f64::from(u8::from(online)))),
        },
        Family {
            name: "kikokon_worker_disabled",
            kind: "gauge",
            help: "Worker ist deaktiviert",
            samples: plain(disabled),
        },
        Family {
            name: "kikokon_workers_configured",
            kind: "gauge",
            help: "Eingerichtete Worker",
            samples: plain(workers.as_ref().map(|workers| workers.configured as f64)),
        },
        Family {
            name: "kikokon_workers_reachable",
            kind: "gauge",
            help: "Erreichbare Worker",
            samples: plain(workers.as_ref().map(|workers| workers.reachable as f64)),
        },
        Family {
            name: "kikokon_workers_sleeping",
            kind: "gauge",
            help: "Ohne Arbeit schlafende oder absichtlich ausgeschaltete Worker",
            samples: plain(workers.as_ref().map(|workers| workers.sleeping as f64)),
        },
        Family {
            name: "kikokon_oldest_run_age_seconds",
            kind: "gauge",
            help: "Alter des ältesten laufenden KI-Laufs",
            samples: plain(values["oldest_run_age_seconds"].as_u64().map(|age| age as f64)),
        },
        Family {
            name: "kikokon_api_error_rate",
            kind: "gauge",
            help: "Anteil der API-Antworten mit HTTP 5xx",
            samples: plain(values["api_error_rate"].as_f64().filter(|rate| (0.0..=1.0).contains(rate))),
        },
    ];
    let mut out = String::new();
    for Family { name, kind, help, samples } in families.iter().filter(|family| !family.samples.is_empty()) {
        out += &format!("# HELP {name} {help}\n# TYPE {name} {kind}\n");
        for (labels, value) in samples {
            let labels = if labels.is_empty() { String::new() } else { format!("{{{labels}}}") };
            out += &format!("{name}{labels} {value}\n");
        }
    }
    out
}

fn plain(value: Option<f64>) -> Vec<(String, f64)> {
    value.map(|value| (String::new(), value)).into_iter().collect()
}

/// Erwartete Dienste erscheinen auch dann (mit 0), wenn ihr Container ganz fehlt.
fn running(config: &Config, list: &[Listed]) -> Vec<(String, f64)> {
    let expected: Vec<_> = config.expected.iter().map(|service| format!("{}{service}", config.prefix)).collect();
    let missing = expected.iter().filter(|name| !list.iter().any(|container| container.name() == *name));
    list.iter()
        .map(|container| (container.name(), container.state == "running"))
        .chain(missing.map(|name| (name.as_str(), false)))
        .map(|(name, on)| {
            let expected = expected.iter().any(|expected| expected == name);
            (format!("container=\"{name}\",expected=\"{expected}\""), f64::from(u8::from(on)))
        })
        .collect()
}

/// Docker erlaubt in Containernamen nur `[a-zA-Z0-9_.-]`, deshalb brauchen die Labels keine Maskierung.
fn per_container(list: &[Listed], value: impl Fn(&Listed) -> Option<f64>) -> Vec<(String, f64)> {
    list.iter().filter_map(|c| Some((format!("container=\"{}\"", c.name()), value(c)?))).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn datenbankausfall_bei_erreichbarem_backend() -> Result<(), String> {
        let config = Config::from_lookup(|name| (name == "KIKOKON_DOCKER_URL").then(String::new))?;
        for (ready, expected) in
            [(Some(true), Some("kikokon_database_up 1")), (Some(false), Some("kikokon_database_up 0")), (None, None)]
        {
            let health = Probe { result: Ok(()), elapsed: Duration::ZERO };
            let metrics = format_metrics(&config, Some(health), None, None, None, &json!({}), ready);
            assert!(metrics.lines().any(|line| line == "kikokon_health_up 1"));
            assert_eq!(metrics.lines().find(|line| line.starts_with("kikokon_database_up ")), expected);
        }
        Ok(())
    }

    #[test]
    fn betriebswerte_im_prometheus_format() -> Result<(), String> {
        let config = Config::from_lookup(|name| (name == "KIKOKON_DOCKER_URL").then(String::new))?;
        let metrics = format_metrics(
            &config,
            None,
            None,
            None,
            None,
            &json!({
                "worker_online": true,
                "workers_configured": 3,
                "workers_reachable": 1,
                "workers_sleeping": 1,
                "oldest_run_age_seconds": 42,
                "api_error_rate": 0.125,
                "user": "po-test\n# TYPE injected counter"
            }),
            None,
        );
        assert!(
            metrics.ends_with(concat!(
                "# HELP kikokon_worker_online Worker ist erreichbar\n",
                "# TYPE kikokon_worker_online gauge\n",
                "kikokon_worker_online 1\n",
                "# HELP kikokon_worker_disabled Worker ist deaktiviert\n",
                "# TYPE kikokon_worker_disabled gauge\n",
                "kikokon_worker_disabled 0\n",
                "# HELP kikokon_workers_configured Eingerichtete Worker\n",
                "# TYPE kikokon_workers_configured gauge\n",
                "kikokon_workers_configured 3\n",
                "# HELP kikokon_workers_reachable Erreichbare Worker\n",
                "# TYPE kikokon_workers_reachable gauge\n",
                "kikokon_workers_reachable 1\n",
                "# HELP kikokon_workers_sleeping Ohne Arbeit schlafende oder absichtlich ausgeschaltete Worker\n",
                "# TYPE kikokon_workers_sleeping gauge\n",
                "kikokon_workers_sleeping 1\n",
                "# HELP kikokon_oldest_run_age_seconds Alter des ältesten laufenden KI-Laufs\n",
                "# TYPE kikokon_oldest_run_age_seconds gauge\n",
                "kikokon_oldest_run_age_seconds 42\n",
                "# HELP kikokon_api_error_rate Anteil der API-Antworten mit HTTP 5xx\n",
                "# TYPE kikokon_api_error_rate gauge\n",
                "kikokon_api_error_rate 0.125\n"
            )),
            "{metrics}"
        );
        assert!(!metrics.contains("po-test") && !metrics.contains("injected"));
        Ok(())
    }

    #[test]
    fn fehlende_betriebswerte_und_echte_nullwerte() -> Result<(), String> {
        let config = Config::from_lookup(|name| match name {
            "KIKOKON_DOCKER_URL" => Some(String::new()),
            "KIKOKON_HEALTH_URL" => Some("https://example.org/api/v1/health".into()),
            _ => None,
        })?;
        for (values, expected) in [
            (json!(null), vec![]),
            (json!({}), vec![]),
            (json!({"worker_online": null, "oldest_run_age_seconds": null, "api_error_rate": null}), vec![]),
            (json!({"worker_online": "disabled"}), vec!["kikokon_worker_disabled 1"]),
            (
                json!({"worker_online": false, "oldest_run_age_seconds": 0, "api_error_rate": 0}),
                vec![
                    "kikokon_worker_online 0",
                    "kikokon_worker_disabled 0",
                    "kikokon_oldest_run_age_seconds 0",
                    "kikokon_api_error_rate 0",
                ],
            ),
            (
                json!({"workers_configured": 0, "workers_reachable": 0, "workers_sleeping": 0}),
                vec!["kikokon_workers_configured 0", "kikokon_workers_reachable 0", "kikokon_workers_sleeping 0"],
            ),
            // Unvollständige oder unmögliche Zahlen gelten als unbekannt.
            (json!({"workers_configured": 2, "workers_reachable": 1}), vec![]),
            (json!({"workers_configured": 2, "workers_reachable": 2, "workers_sleeping": 1}), vec![]),
            (json!({"workers_configured": "po-test", "workers_reachable": -1, "workers_sleeping": null}), vec![]),
            (json!({"worker_online": "po-test", "oldest_run_age_seconds": -1, "api_error_rate": 2}), vec![]),
        ] {
            let health = Probe { result: Ok(()), elapsed: Duration::ZERO };
            let metrics = format_metrics(&config, Some(health), None, None, None, &values, None);
            assert!(metrics.lines().any(|line| line == r#"kikokon_source_available{source="health"} 1"#));
            let samples: Vec<_> = metrics
                .lines()
                .filter(|line| {
                    line.starts_with("kikokon_worker")
                        || line.starts_with("kikokon_oldest_")
                        || line.starts_with("kikokon_api_")
                })
                .collect();
            assert_eq!(samples, expected);
            assert!(!metrics.contains("po-test"));
        }
        Ok(())
    }
}
