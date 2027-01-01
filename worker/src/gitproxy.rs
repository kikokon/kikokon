//! Git-Vermittler: Nur er kennt die Anmeldung am Git-Server. Git selbst erhält die Adresse eines Zugangs auf 127.0.0.1.

use std::collections::HashMap;
use std::future::poll_fn;
use std::io::{self, Read};
use std::pin::pin;
use std::sync::{Arc, Mutex, PoisonError};

use axum::body::{Body, Bytes};
use axum::extract::{Path, Request, State};
use axum::http::{HeaderMap, HeaderName, Method, StatusCode, header};
use axum::response::{IntoResponse, Response};
use base64::Engine;
use futures_core::Stream;
use tokio::sync::mpsc;

use crate::config::Config;
use crate::http::App;
use crate::{procs, providers, proxy};

const PASSED: [HeaderName; 5] = [
    header::CONTENT_TYPE,
    header::CONTENT_LENGTH,
    header::CONTENT_ENCODING,
    header::ACCEPT,
    HeaderName::from_static("git-protocol"),
];

/// Mehr als ein Befehl mit seinen Zusätzen braucht nie so viel.
const MAX_COMMANDS: usize = 64 << 10;

/// Einziger Push, den ein Zugang erlaubt
#[derive(Clone)]
pub struct Push {
    pub commit: String,
    /// `refs/heads/…`
    pub name: String,
}

#[derive(Clone)]
struct Grant {
    /// `https://host/`
    server: String,
    /// Pfad des Repos auf dem Server
    repo: String,
    push: Option<Push>,
}

impl Grant {
    /// Git braucht zum Holen und zum Veröffentlichen je zwei Adressen.
    fn covers(&self, target: &str) -> bool {
        let service = |name: &str| {
            target == format!("{}/{name}", self.repo) || target == format!("{}/info/refs?service={name}", self.repo)
        };
        service("git-upload-pack") || (self.push.is_some() && service("git-receive-pack"))
    }
}

#[derive(Default)]
pub struct Grants(Mutex<HashMap<String, Grant>>);

impl Grants {
    fn all(&self) -> std::sync::MutexGuard<'_, HashMap<String, Grant>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Zugang für einen Git-Aufruf; er endet mit diesem Wert.
pub struct Access<'a> {
    grants: &'a Grants,
    id: String,
    /// Adresse, die Git statt des Servers anspricht
    pub local: String,
    pub server: String,
}

impl Drop for Access<'_> {
    fn drop(&mut self) {
        self.grants.all().remove(&self.id);
    }
}

/// `None`, wenn der Server keine Anmeldung erhält
pub fn open<'a>(app: &'a App, url: &str, push: Option<Push>) -> Result<Option<Access<'a>>, String> {
    let Some(server) = approved_server(&app.config, url) else { return Ok(None) };
    let id = procs::random()?;
    let grants = &app.git.grants;
    let repo = url[server.len()..].trim_end_matches('/').to_string();
    grants.all().insert(id.clone(), Grant { server: server.clone(), repo, push });
    Ok(Some(Access { grants, local: format!("http://{}/git/{id}/", app.config.model_bind), id, server }))
}

/// Server, bei dem sich der Worker anmeldet
pub fn approved_server(config: &Config, url: &str) -> Option<String> {
    config.git_login.as_ref()?;
    let (scheme, rest) = url.split_once("://")?;
    let (authority, _) = rest.split_once('/')?;
    let same = |host: &crate::config::GitHost| {
        host.scheme == scheme && host.scheme != "ssh" && host.authority == authority.to_ascii_lowercase()
    };
    (providers::valid_authority(authority) && config.git_hosts.iter().any(same))
        .then(|| format!("{scheme}://{authority}/"))
}

fn refuse(message: &'static str) -> Response {
    (StatusCode::FORBIDDEN, message).into_response()
}

/// Befehle am Anfang eines Pushs; `None`, solange ihr Ende noch nicht eingetroffen ist
fn commands(mut data: &[u8]) -> Result<Option<Vec<&[u8]>>, &'static str> {
    let mut found = Vec::new();
    while let Some((size, rest)) = data.split_at_checked(4) {
        let size = str::from_utf8(size).ok().and_then(|text| usize::from_str_radix(text, 16).ok());
        match size.ok_or("Unlesbarer Push.")? {
            0 => return Ok(Some(found)),
            size @ 5.. => {
                let Some((line, rest)) = rest.split_at_checked(size - 4) else { return Ok(None) };
                found.push(line);
                data = rest;
            }
            _ => return Err("Unlesbarer Push."),
        }
    }
    Ok(None)
}

/// Erlaubt ist nur der Befehl `<alt> <commit> <name>`, dazu Gits leere Probeanfrage.
fn permitted(commands: &[&[u8]], push: &Push) -> bool {
    let wanted = format!("{} {}", push.commit, push.name);
    commands.iter().all(|line| {
        let command = line.split(|byte| *byte == 0).next().unwrap_or_default();
        let command = command.strip_suffix(b"\n").unwrap_or(command);
        let next = command.iter().position(|byte| *byte == b' ').map(|at| &command[at + 1..]);
        next == Some(wanted.as_bytes())
    })
}

pub async fn handle(State(app): State<Arc<App>>, Path((id, _)): Path<(String, String)>, request: Request) -> Response {
    let Some(grant) = app.git.grants.all().get(&id).cloned() else { return refuse("Zugang abgelaufen.") };
    let (parts, body) = request.into_parts();
    let target = parts.uri.path_and_query().map_or("", |p| p.as_str());
    let target = target.strip_prefix(&format!("/git/{id}/")).unwrap_or_default();
    if !grant.covers(target) {
        return refuse("Dieser Weg ist nicht freigegeben.");
    }
    let url = format!("{}{target}", grant.server);
    let post = parts.method == Method::POST;
    let mut stream = pin!(body.into_data_stream());
    let mut start = Vec::new();
    if let Some(push) = grant.push.as_ref().filter(|_| target.ends_with("/git-receive-pack")) {
        loop {
            match commands(&start) {
                Ok(Some(list)) if permitted(&list, push) => break,
                Ok(None) if start.len() < MAX_COMMANDS => {}
                _ => return refuse("Dieser Push ist nicht freigegeben."),
            }
            match poll_fn(|context| stream.as_mut().poll_next(context)).await {
                Some(Ok(chunk)) => start.extend_from_slice(&chunk),
                _ => return refuse("Unvollständiger Push."),
            }
        }
    }
    let (sender, receiver) = mpsc::channel(8);
    let sent = tokio::task::spawn_blocking(move || {
        let body = Incoming { chunks: receiver, current: start.into() };
        forward(&app, &url, &parts.headers, post.then_some(body))
    });
    while let Some(chunk) = poll_fn(|context| stream.as_mut().poll_next(context)).await {
        if sender.send(chunk.map_err(io::Error::other)).await.is_err() {
            break;
        }
    }
    drop(sender);
    sent.await.unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response())
}

/// Inhalt einer Anfrage, während sie noch eintrifft
struct Incoming {
    chunks: mpsc::Receiver<io::Result<Bytes>>,
    current: Bytes,
}

impl Read for Incoming {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        while self.current.is_empty() {
            match self.chunks.blocking_recv() {
                Some(chunk) => self.current = chunk?,
                None => return Ok(0),
            }
        }
        let size = buffer.len().min(self.current.len());
        buffer[..size].copy_from_slice(&self.current.split_to(size));
        Ok(size)
    }
}

fn forward(app: &App, url: &str, headers: &HeaderMap, body: Option<Incoming>) -> Response {
    let (user, token) = app.config.git_login.as_ref().map_or(("", ""), |(user, token)| (user, token));
    let login = base64::engine::general_purpose::STANDARD.encode(format!("{user}:{token}"));
    let mut builder = axum::http::Request::builder().uri(url).header(header::AUTHORIZATION, format!("Basic {login}"));
    for name in PASSED {
        if let Some(value) = headers.get(&name) {
            builder = builder.header(name, value);
        }
    }
    let answer = match body {
        Some(body) => builder
            .method(Method::POST)
            .body(ureq::SendBody::from_owned_reader(body))
            .map_err(ureq::Error::from)
            .and_then(|request| app.client.run(request)),
        None => builder.body(()).map_err(ureq::Error::from).and_then(|request| app.client.run(request)),
    };
    let answer = match answer {
        Ok(answer) => answer,
        Err(error) => {
            eprintln!("Git-Server: {error}");
            return (StatusCode::BAD_GATEWAY, "Der Git-Server ist nicht erreichbar.").into_response();
        }
    };
    let status = answer.status();
    if !status.is_success() {
        // Eine Fehlerseite könnte die Anmeldung wiederholen. 401 ließe Git nach einem Kennwort fragen.
        return if status == StatusCode::UNAUTHORIZED { StatusCode::FORBIDDEN } else { status }.into_response();
    }
    let kind = answer.headers().get(header::CONTENT_TYPE).cloned();
    let mut response = Body::into_response(proxy::stream(answer.into_body().into_reader()));
    if let Some(kind) = kind {
        response.headers_mut().insert(header::CONTENT_TYPE, kind);
    }
    response
}

#[cfg(test)]
mod tests {
    use super::*;

    fn allowed(data: &str) -> bool {
        let push = Push { commit: "c".repeat(40), name: "refs/heads/ai/x".into() };
        commands(data.as_bytes()).is_ok_and(|list| list.is_some_and(|list| permitted(&list, &push)))
    }

    fn line(text: &str) -> String {
        format!("{:04x}{text}", text.len() + 4)
    }

    #[test]
    fn reading_access_never_covers_a_push() {
        let grant = Grant { server: "https://git.example.org/".into(), repo: "x.git".into(), push: None };
        assert!(grant.covers("x.git/info/refs?service=git-upload-pack"));
        for target in
            ["x.git/info/refs?service=git-receive-pack", "x.git/git-receive-pack", "x.git/info/refs", "x.git/HEAD"]
        {
            assert!(!grant.covers(target), "{target}");
        }
    }

    #[test]
    fn only_the_announced_push_is_permitted() {
        let (old, new) = ("a".repeat(40), "c".repeat(40));
        let good = line(&format!("{old} {new} refs/heads/ai/x\0 report-status\n"));
        assert!(allowed(&format!("{good}0000PACK")));
        assert!(allowed("0000"));
        let bad = [
            format!("{old} {new} refs/heads/main\0"),
            format!("{old} {} refs/heads/ai/x\0", "0".repeat(40)),
            format!("{old} {new} refs/heads/ai/x2\0"),
            "push-cert\0".into(),
        ];
        for text in bad {
            assert!(!allowed(&format!("{}0000", line(&text))), "{text}");
            assert!(!allowed(&format!("{good}{}0000", line(&text))), "{text}");
        }
        for text in ["", "00", "zzzz", "0001", "0003", &good, &good[..60]] {
            assert!(!allowed(text), "{text}");
        }
    }
}
