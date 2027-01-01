//! Modell-Vermittler: Nur er kennt Adresse und Schlüssel der Anbieter. OpenCode meldet sich mit einem Token,
//! das nur während des Jobs und nur für dessen Modell gilt.

use std::io::{self, Read};
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;

use axum::Router;
use axum::body::{Body, Bytes};
use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{HeaderMap, HeaderName, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::{any, post};
use serde_json::{Value, json};
use tokio::sync::mpsc;

use crate::gitproxy;
use crate::http::App;
use crate::jobs::Heard;
use crate::providers::Provider;

/// Lange Gespräche mit Bildern
const MAX_REQUEST: usize = 64 << 20;
const MAX_ERROR: u64 = 64 << 10;

struct Chunks(mpsc::Receiver<io::Result<Bytes>>);

impl futures_core::Stream for Chunks {
    type Item = io::Result<Bytes>;

    fn poll_next(mut self: Pin<&mut Self>, context: &mut Context) -> Poll<Option<Self::Item>> {
        self.0.poll_recv(context)
    }
}

fn fail(status: StatusCode, message: &str) -> Response {
    let body = json!({"error": {"message": message, "type": "kikokon_worker"}}).to_string();
    (status, [(header::CONTENT_TYPE, "application/json")], body).into_response()
}

async fn chat(State(app): State<Arc<App>>, Path(provider): Path<String>, headers: HeaderMap, body: Bytes) -> Response {
    let token =
        headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()).and_then(|v| v.strip_prefix("Bearer "));
    let token = token.unwrap_or_default().to_owned();
    let Some(allowed) = app.jobs.model_for(&token) else {
        return fail(StatusCode::UNAUTHORIZED, "Kein laufender Job zu diesem Zugang.");
    };
    let model = serde_json::from_slice::<Value>(&body).ok().and_then(|v| v["model"].as_str().map(String::from));
    if model.is_none_or(|model| format!("{provider}/{model}") != allowed) {
        return fail(StatusCode::FORBIDDEN, "Dieses Modell ist für den Job nicht freigegeben.");
    }
    let sent = tokio::task::spawn_blocking(move || match app.config.providers.iter().find(|p| p.id == provider) {
        Some(provider) => forward(&app, provider, &token, &body),
        None => fail(StatusCode::FORBIDDEN, "Unbekannter Anbieter."),
    });
    sent.await.unwrap_or_else(|_| fail(StatusCode::INTERNAL_SERVER_ERROR, "Interner Fehler im Worker."))
}

/// Meldet das Ende der Antwort, auch wenn OpenCode die Verbindung vorher schließt.
struct Answer<R> {
    reader: R,
    app: Arc<App>,
    token: String,
    failed: bool,
}

impl<R: Read> Read for Answer<R> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        self.reader.read(buffer).inspect_err(|error| {
            self.failed = true;
            self.app.jobs.note_provider(&self.token, Heard::Failed(format!("Verbindung abgebrochen: {error}")));
        })
    }
}

impl<R> Drop for Answer<R> {
    fn drop(&mut self) {
        if !self.failed {
            self.app.jobs.note_provider(&self.token, Heard::Finished);
        }
    }
}

fn forward(app: &Arc<App>, provider: &Provider, token: &str, body: &[u8]) -> Response {
    app.jobs.note_provider(token, Heard::Asked);
    let mut request =
        app.client.post(format!("{}/chat/completions", provider.base_url)).content_type("application/json");
    if let Some(key) = &provider.key {
        request = request.header("Authorization", format!("Bearer {key}"));
    }
    let answer = match request.send(body) {
        Ok(answer) => answer,
        Err(error) => {
            eprintln!("Anbieter {}: {error}", provider.id);
            app.jobs.note_provider(token, Heard::Failed("Nicht erreichbar.".into()));
            return fail(StatusCode::BAD_GATEWAY, "Der Modellanbieter ist nicht erreichbar.");
        }
    };
    let status = answer.status();
    let kept: Vec<_> = [header::CONTENT_TYPE, header::RETRY_AFTER, HeaderName::from_static("retry-after-ms")]
        .into_iter()
        .filter_map(|name| answer.headers().get(&name).cloned().map(|value| (name, value)))
        .collect();
    let mut reader = answer.into_body().into_reader();
    let body = if status.is_success() {
        app.jobs.note_provider(token, Heard::Answering);
        stream(Answer { reader, app: app.clone(), token: token.into(), failed: false })
    } else {
        // Manche Anbieter wiederholen den Schlüssel in der Fehlermeldung.
        let mut text = Vec::new();
        let _ = reader.by_ref().take(MAX_ERROR).read_to_end(&mut text);
        let mut text = String::from_utf8_lossy(&text).into_owned();
        if let Some(key) = &provider.key {
            text = text.replace(key.as_str(), "***");
        }
        let short = format!("HTTP {}: {}", status.as_u16(), error_message(&text));
        eprintln!("Anbieter {}: {short}", provider.id);
        app.jobs.note_provider(token, Heard::Failed(short));
        Body::from(text)
    };
    let mut response = (status, body).into_response();
    response.headers_mut().remove(header::CONTENT_TYPE);
    response.headers_mut().extend(kept);
    response
}

/// Kurze Meldung aus der Fehlerantwort; Google verpackt sie zusätzlich in eine Liste.
fn error_message(text: &str) -> String {
    let value: Value = serde_json::from_str(text).unwrap_or_default();
    let found = ["/error/message", "/0/error/message"].iter().find_map(|path| value.pointer(path)?.as_str());
    found.unwrap_or(text).split_whitespace().collect::<Vec<_>>().join(" ").chars().take(400).collect()
}

pub fn stream(mut reader: impl Read + Send + 'static) -> Body {
    let (sender, receiver) = mpsc::channel(8);
    tokio::task::spawn_blocking(move || {
        let mut buffer = vec![0; 16 << 10];
        loop {
            let chunk = match reader.read(&mut buffer) {
                Ok(0) => return,
                Ok(size) => Ok(Bytes::copy_from_slice(&buffer[..size])),
                Err(error) => Err(error),
            };
            // Endet mit dem Lesefehler oder sobald OpenCode die Verbindung schließt.
            let last = chunk.is_err();
            if sender.blocking_send(chunk).is_err() || last {
                return;
            }
        }
    });
    Body::from_stream(Chunks(receiver))
}

pub fn client() -> ureq::Agent {
    // Bereits gesetzt ist kein Fehler.
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
    let tls = ureq::tls::TlsConfig::builder().root_certs(ureq::tls::RootCerts::PlatformVerifier).build();
    ureq::Agent::config_builder()
        .tls_config(tls)
        .http_status_as_error(false)
        // Eine Weiterleitung würde den Schlüssel an einen anderen Server geben.
        .max_redirects(0)
        .max_redirects_will_error(false)
        .timeout_connect(Some(Duration::from_secs(20)))
        .timeout_recv_response(Some(Duration::from_secs(600)))
        .build()
        .into()
}

pub async fn serve(app: Arc<App>) -> Result<(), String> {
    let bind = app.config.model_bind;
    let listener = tokio::net::TcpListener::bind(bind).await.map_err(|e| format!("Vermittler {bind}: {e}"))?;
    let router = Router::new()
        .route("/{provider}/chat/completions", post(chat).layer(DefaultBodyLimit::max(MAX_REQUEST)))
        .route("/git/{id}/{*path}", any(gitproxy::handle))
        .fallback(async || fail(StatusCode::NOT_FOUND, "Dieser Weg ist nicht freigegeben."))
        .with_state(app);
    axum::serve(listener, router).await.map_err(|e| e.to_string())
}
