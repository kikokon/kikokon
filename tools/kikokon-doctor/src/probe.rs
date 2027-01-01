//! Erreichbarkeit von Backend und Oberfläche per HTTP(S).

use std::time::{Duration, Instant};

use serde_json::Value;
use ureq::{
    Body,
    http::Response,
    tls::{RootCerts, TlsConfig},
};

pub struct Probe {
    /// Meldungen nennen nie die Adresse, sie könnte Zugangsdaten enthalten.
    pub result: Result<(), String>,
    pub elapsed: Duration,
}

/// Mit `health` muss die Antwort zusätzlich `"status": "ok"` enthalten.
pub fn probe(url: &str, timeout: Duration, health: bool) -> Probe {
    let start = Instant::now();
    let result = request(url, timeout, health);
    Probe { result, elapsed: start.elapsed() }
}

fn request(url: &str, timeout: Duration, health: bool) -> Result<(), String> {
    let response = get(url, timeout)?;
    if !health {
        return Ok(());
    }
    let body = json(response)?;
    if body["status"] == "ok" { Ok(()) } else { Err("meldet nicht „ok“".into()) }
}

pub fn operations(health_url: &str, timeout: Duration) -> Option<Value> {
    let response = get(&health_path(health_url, "operations"), timeout).ok()?;
    json(response).ok()
}

/// Zahl der Worker laut Betriebswerten, `None` bei einem älteren Backend oder unbekanntem Stand.
pub struct Workers {
    pub configured: u64,
    pub reachable: u64,
    pub sleeping: u64,
    pub missing: u64,
    /// Antworten, lehnen das Token aber ab. 0 bei einem Backend, das die Zahl noch nicht nennt.
    pub token_rejected: u64,
}

pub fn workers(values: &Value) -> Option<Workers> {
    let number = |name: &str| values[name].as_u64();
    let (configured, reachable) = (number("workers_configured")?, number("workers_reachable")?);
    let sleeping = number("workers_sleeping")?;
    let missing = configured.checked_sub(reachable)?.checked_sub(sleeping)?;
    let token_rejected = number("workers_token_rejected").unwrap_or(0);
    Some(Workers { configured, reachable, sleeping, missing, token_rejected })
}

pub fn database(health_url: &str, timeout: Duration) -> Option<bool> {
    let response = agent(timeout)
        .get(health_path(health_url, "ready"))
        .config()
        .http_status_as_error(false)
        .build()
        .call()
        .ok()?;
    let status = response.status().as_u16();
    readiness(status, &json(response).ok()?)
}

fn readiness(status: u16, body: &Value) -> Option<bool> {
    match (status, body["database"].as_str()) {
        (200, Some("ok")) => Some(true),
        (503, Some("down")) => Some(false),
        _ => None,
    }
}

fn health_path(health_url: &str, path: &str) -> String {
    let base = health_url.split(['?', '#']).next().unwrap_or_default().trim_end_matches('/');
    format!("{base}/{path}")
}

fn agent(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(timeout))
        .proxy(None)
        .tls_config(TlsConfig::builder().root_certs(RootCerts::PlatformVerifier).build())
        .build()
        .into()
}

fn get(url: &str, timeout: Duration) -> Result<Response<Body>, String> {
    agent(timeout).get(url).call().map_err(|error| describe(&error))
}

fn json(mut response: Response<Body>) -> Result<Value, String> {
    let body = response.body_mut().read_to_string().map_err(|error| describe(&error))?;
    serde_json::from_str(&body).map_err(|_| "Antwort ist kein JSON".to_owned())
}

fn describe(error: &ureq::Error) -> String {
    match error {
        ureq::Error::StatusCode(code) => format!("HTTP {code}"),
        ureq::Error::Timeout(_) => "Zeitlimit erreicht".into(),
        ureq::Error::HostNotFound => "Name nicht auflösbar".into(),
        ureq::Error::BadUri(_) => "Adresse ungültig".into(),
        ureq::Error::Tls(_) | ureq::Error::Rustls(_) => "TLS-Fehler (Zertifikat prüfen)".into(),
        _ => "keine Verbindung".into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn datenbankstatus_nur_bei_passender_antwort() {
        for (status, body, expected) in [
            (200, json!({"database": "ok"}), Some(true)),
            (503, json!({"database": "down"}), Some(false)),
            (503, json!({"detail": "proxy"}), None),
            (404, json!({}), None),
            (200, json!({"database": "down"}), None),
            (503, json!({"database": "ok"}), None),
        ] {
            assert_eq!(readiness(status, &body), expected);
        }
    }
}
