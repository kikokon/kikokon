//! Geordnetes Ende: SIGTERM (Container, Kubernetes) oder SIGINT (Strg+C) gibt laufenden Jobs eine Frist.

use std::time::Duration;

use tokio::signal::unix::{Signal, SignalKind, signal};
use tokio::sync::oneshot;
use tokio::time::{sleep, timeout};

use crate::http::App;

/// So lange darf das Speichern unterbrochener Jobs höchstens dauern. Teil der Rechnung in README.md, „Beenden“
const STORE_LIMIT: Duration = Duration::from_secs(10);
/// Für Antworten, die am Ende der Frist noch unterwegs sind
const ANSWER_LIMIT: Duration = Duration::from_secs(1);

pub struct Signals {
    terminate: Signal,
    interrupt: Signal,
}

impl Signals {
    /// Ab hier beendet keines der beiden Signale den Worker mehr von selbst.
    pub fn listen() -> Result<Self, String> {
        let listen = |kind| signal(kind).map_err(|e| format!("Signale nicht nutzbar: {e}"));
        Ok(Signals { terminate: listen(SignalKind::terminate())?, interrupt: listen(SignalKind::interrupt())? })
    }

    async fn next(&mut self) {
        tokio::select! {
            _ = self.terminate.recv() => {}
            _ = self.interrupt.recv() => {}
        }
    }
}

/// Wartet auf ein Signal und kehrt zurück, wenn der Worker enden darf. Dann liegt jedes Ergebnis auf der Platte.
pub async fn run(app: &App, mut signals: Signals, stop_http: oneshot::Sender<()>) {
    signals.next().await;
    let grace = app.config.shutdown_grace;
    let count = app.jobs.close();
    eprintln!("Der Worker wird beendet. Laufende Jobs: {count}, Frist: {} s.", grace.as_secs());
    let mut hurry = std::pin::pin!(async {
        tokio::select! {
            () = sleep(grace) => {}
            () = signals.next() => {}
        }
    });
    let in_time = tokio::select! {
        biased;
        () = app.jobs.all_stored() => true,
        () = &mut hurry => false,
    };
    if !in_time {
        app.jobs.interrupt();
        let limit = app.config.poll + app.config.kill_grace + STORE_LIMIT;
        if timeout(limit, app.jobs.all_stored()).await.is_err() {
            eprintln!("Warnung: Nicht alle Jobs ließen sich in {} s beenden.", limit.as_secs());
        }
    }
    app.jobs.store_rest();
    // Offene Anfragen, etwa ein Push, dürfen den Rest der Frist nutzen. Sind alle beantwortet, endet `http::serve`.
    let _ = stop_http.send(());
    if in_time {
        hurry.await;
    } else {
        sleep(ANSWER_LIMIT).await;
    }
}
