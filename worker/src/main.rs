//! Kern-Worker für KIKokon. Schnittstelle: contracts/worker/openapi.yaml

mod agent;
mod claude;
mod config;
mod context;
mod git;
mod gitproxy;
mod http;
mod jobs;
mod origin;
mod procs;
mod providers;
mod proxy;
mod publish;
mod repo;
mod scan;
mod shutdown;
mod sync;
mod worktree;

use std::process::ExitCode;
use std::sync::Arc;

fn main() -> ExitCode {
    let result = match std::env::args().nth(1).as_deref() {
        Some("healthcheck") => healthcheck(),
        Some(procs::JOB_COMMAND) => procs::run_job(),
        _ => start(),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("Fehler: {error}");
            ExitCode::from(2)
        }
    }
}

/// Zustandsprüfung des Containers. Eine Shell an dieser Stelle trüge alle Geheimnisse lesbar in ihrer Umgebung.
fn healthcheck() -> Result<(), String> {
    let mut address = config::bind()?;
    if address.ip().is_unspecified() {
        address.set_ip(std::net::Ipv4Addr::LOCALHOST.into());
    }
    let answer = proxy::client().get(format!("http://{address}/status")).call().map_err(|e| e.to_string())?;
    if answer.status().is_success() { Ok(()) } else { Err(format!("Status {}", answer.status())) }
}

fn start() -> Result<(), String> {
    // Jobs laufen unter demselben Benutzer. Ohne diese Sperre könnten sie Token und Schlüssel aus /proc lesen.
    procs::hide_from_jobs()?;
    procs::require_pidfd()?;
    let config = config::Config::from_env()?;
    config::prepare_home();
    let app = Arc::new(http::App::new(config)?);
    // Beendet ein Job seine eigene Hülle, fallen seine verwaisten Prozesse an den Worker und lassen sich noch beenden.
    procs::adopt_orphans()?;
    let runtime = tokio::runtime::Runtime::new().map_err(|e| e.to_string())?;
    let signals = {
        let _context = runtime.enter();
        shutdown::Signals::listen()?
    };
    jobs::resume(&app)?;
    let result = runtime.block_on(async {
        let (stop, stopped) = tokio::sync::oneshot::channel();
        // Der Vermittler bleibt bis zuletzt erreichbar: Jobs brauchen ihr Modell, ein offener Push seinen Git-Zugang.
        tokio::select! {
            result = http::serve(app.clone(), stopped) => result,
            result = proxy::serve(app.clone()) => result,
            () = shutdown::run(&app, signals, stop) => Ok(()),
        }
    });
    procs::end_own_programs();
    // Auf abgebrochene Anfragen wartet niemand mehr.
    runtime.shutdown_background();
    result
}
