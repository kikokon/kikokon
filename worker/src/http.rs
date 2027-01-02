//! HTTP-Schnittstelle: Anmeldung, Protokollversion und Verteilung auf die Fachmodule.

use std::sync::Arc;

use axum::Router;
use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, Path, Query, Request, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use serde_json::{Value, json};
use subtle::ConstantTimeEq;
use tokio::sync::oneshot;

use crate::config::Config;
use crate::git::Git;
use crate::jobs::{self, Jobs};
use crate::origin::Origins;
use crate::{agent, claude, procs, proxy, publish, repo, worktree};

const PROTOCOL: &str = "1";
/// Anhänge kommen als Base64 im Auftrag
const MAX_JOB_BODY: usize = 150 << 20;
const PROTOCOL_HEADER: &str = "x-kikokon-worker-protocol";

pub type Reply = (u16, Value);

pub struct App {
    pub config: Config,
    /// Beim Start ermittelt, damit der Status sofort antwortet
    pub opencode: Option<String>,
    pub claude: Option<String>,
    pub jobs: Jobs,
    pub git: Git,
    pub origins: Origins,
    pub quota: claude::Quota,
    /// Verbindung zu den Modellanbietern
    pub client: ureq::Agent,
}

impl App {
    pub fn new(config: Config) -> Result<Self, String> {
        let jobs = Jobs::open(&config.state_dir)?;
        claude::check(&config)?;
        Ok(App {
            opencode: agent::version(&config),
            claude: claude::version(&config),
            jobs,
            git: Git::default(),
            quota: claude::Quota::default(),
            origins: Origins::open(&config),
            client: proxy::client(),
            config,
        })
    }

    /// Mit Abo-Anmeldung läuft höchstens ein Job, damit nach jedem alle übrigen Prozesse beendet werden können.
    pub fn one_job(&self) -> bool {
        self.config.claude_token.is_some()
    }

    fn authorized(&self, headers: &HeaderMap) -> bool {
        let value = headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()).unwrap_or_default();
        let given = match value.split_once(' ') {
            Some((scheme, token)) if scheme.eq_ignore_ascii_case("bearer") => token.trim(),
            _ => "",
        };
        !self.config.token.is_empty() && bool::from(given.as_bytes().ct_eq(self.config.token.as_bytes()))
    }

    fn status(&self) -> Value {
        let mut capabilities = vec![
            "jobs",
            "verify",
            "read_only",
            "model",
            "idle_exit",
            "command_guard",
            "cancel",
            "worktree_sync",
            "context_files",
            "keep_head",
            "check_checkout",
        ];
        if self.opencode.is_some() {
            capabilities.push("opencode");
        }
        if claude::problem(&self.config, self.claude.is_some()).is_empty() {
            capabilities.push("claude");
        }
        let login = self.config.claude_token.is_some();
        json!({
            "is_awake": true, "host": self.config.host_name, "mac": self.config.mac,
            "active_jobs": self.jobs.active_count(), "shutting_down": self.jobs.closing(),
            "agent_version": env!("CARGO_PKG_VERSION"), "protocol_version": PROTOCOL, "capabilities": capabilities,
            "opencode_installed": self.opencode.is_some(), "opencode_version": self.opencode.as_deref().unwrap_or(""),
            "claude_installed": self.claude.is_some(), "claude_version": self.claude.as_deref().unwrap_or(""),
            "claude_authenticated": login, "claude_auth_info": if login { "Abo-Token des Betreibers" } else { "" },
            "codex_installed": false, "agy_installed": false, "gemini_installed": false,
            "quota": self.quota.report(),
        })
    }
}

pub fn fail(status: u16, message: impl Into<String>) -> Reply {
    let message = message.into();
    (status, json!({"success": false, "error": message, "message": message}))
}

fn respond((status, body): Reply) -> Response {
    let status = StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
    (status, [(header::CONTENT_TYPE, "application/json; charset=utf-8")], body.to_string()).into_response()
}

async fn auth(State(app): State<Arc<App>>, request: Request, next: Next) -> Response {
    // Der Status ohne gültiges Token wird im Handler gekürzt.
    if request.uri().path() == "/status" || app.authorized(request.headers()) {
        next.run(request).await
    } else {
        respond(fail(401, "Token fehlt oder ist falsch."))
    }
}

async fn status(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    respond((200, if app.authorized(&headers) { app.status() } else { json!({"is_awake": true}) }))
}

/// Setzt den Leerlaufzähler des Rechners zurück. Der Inhalt der Anfrage zählt nicht, wie beim Python-Agenten.
async fn wake(State(app): State<Arc<App>>) -> Response {
    blocking(move || {
        // In dieselbe Datei schreiben, nicht ersetzen: Im Container ist sie einzeln eingebunden.
        let result = app.config.idle_file.as_ref().map_or(Ok(()), |file| procs::overwrite(file, b"0\n"));
        if let Err(error) = &result {
            eprintln!("Warnung: Leerlaufzähler nicht zurückgesetzt: {error}");
        }
        (if result.is_ok() { 200 } else { 500 }, json!({"success": result.is_ok()}))
    })
    .await
}

async fn models(State(app): State<Arc<App>>, Query(query): Query<Vec<(String, String)>>) -> Response {
    let cli = query.iter().find(|(key, _)| key == "cli").map_or("", |(_, value)| value);
    let view = match cli {
        "claude" => Some(claude::models(&app.config, app.claude.is_some())),
        _ => agent::models(&app.config, app.opencode.is_some(), cli),
    };
    respond(view.map_or_else(|| fail(400, "Unbekannter Agent."), |view| (200, view)))
}

/// Führt Arbeit mit Dateien, Git oder Prozessen außerhalb der HTTP-Threads aus.
async fn blocking(work: impl FnOnce() -> Reply + Send + 'static) -> Response {
    let reply = tokio::task::spawn_blocking(work).await;
    respond(reply.unwrap_or_else(|_| fail(500, "Interner Fehler, siehe Protokoll des Workers.")))
}

type Handler = fn(&App, &Value) -> Reply;

async fn call(app: Arc<App>, body: Bytes, handler: Handler) -> Response {
    match serde_json::from_slice::<Value>(&body) {
        Ok(value) if value.is_object() => blocking(move || handler(&app, &value)).await,
        _ => respond(fail(400, "Der Inhalt ist kein JSON-Objekt.")),
    }
}

async fn start_job(State(app): State<Arc<App>>, headers: HeaderMap, body: Bytes) -> Response {
    if headers.get(PROTOCOL_HEADER).is_some_and(|v| v.as_bytes() != PROTOCOL.as_bytes()) {
        return respond(fail(409, "Worker und Backend haben unterschiedliche Stände (Protokollversion)."));
    }
    match serde_json::from_slice::<Value>(&body) {
        Ok(value) if value.is_object() => blocking(move || jobs::start(&app, &value)).await,
        _ => respond(fail(400, "Der Inhalt ist kein JSON-Objekt.")),
    }
}

async fn get_job(State(app): State<Arc<App>>, Path(id): Path<String>) -> Response {
    blocking(move || jobs::get(&app, &id)).await
}

async fn cancel_job(State(app): State<Arc<App>>, Path(id): Path<String>) -> Response {
    blocking(move || jobs::cancel(&app, &id)).await
}

fn router(app: Arc<App>) -> Router {
    let mut router = Router::new()
        .route("/status", get(status))
        .route("/wake", post(wake))
        .route("/models", get(models))
        .route("/jobs", post(start_job).layer(DefaultBodyLimit::max(MAX_JOB_BODY)))
        .route("/jobs/{id}", get(get_job))
        .route("/jobs/{id}/cancel", post(cancel_job));
    let actions: [(&str, Handler); 13] = [
        ("/worktree/sync", publish::sync),
        ("/worktree/prepare", worktree::prepare),
        ("/worktree/status", worktree::status),
        ("/worktree/discard", worktree::discard),
        ("/worktree/cleanup-merged", worktree::cleanup_merged),
        ("/worktree/publish", publish::publish),
        ("/worktree/squash", publish::squash),
        ("/worktree/secret-scan", publish::secret_scan),
        ("/repo/ensure", repo::ensure),
        ("/repo/health", repo::health),
        ("/repo/file-tree", repo::file_tree),
        ("/repo/read-files", repo::read_files),
        ("/repo/changes-since", repo::changes_since),
    ];
    for (path, handler) in actions {
        router = router
            .route(path, post(async move |State(app): State<Arc<App>>, body: Bytes| call(app, body, handler).await));
    }
    router
        .fallback(async || respond(fail(404, "Unbekannter Pfad.")))
        .method_not_allowed_fallback(async || respond(fail(405, "Methode nicht erlaubt.")))
        .layer(middleware::from_fn_with_state(app.clone(), auth))
        .with_state(app)
}

/// Endet nach `stop`, sobald alle offenen Anfragen beantwortet sind.
pub async fn serve(app: Arc<App>, stop: oneshot::Receiver<()>) -> Result<(), String> {
    let bind = app.config.bind;
    let listener = tokio::net::TcpListener::bind(bind).await.map_err(|e| format!("{bind}: {e}"))?;
    let stopped = async move {
        let _ = stop.await;
    };
    axum::serve(listener, router(app)).with_graceful_shutdown(stopped).await.map_err(|e| e.to_string())
}

#[test]
fn idle_worker_reports_zero_active_jobs() -> Result<(), String> {
    let (app, root) = worktree::tests::test_app()?;
    let status = app.status();
    app.jobs.close();
    let closing = app.status();
    drop(app);
    std::fs::remove_dir_all(root).map_err(|e| e.to_string())?;
    assert_eq!(status["active_jobs"], 0);
    assert_eq!((&status["shutting_down"], &closing["shutting_down"]), (&json!(false), &json!(true)));
    Ok(())
}
