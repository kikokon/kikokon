//! Kleiner Zugriff auf die Docker-Engine-API über Unix-Socket oder lesenden Proxy, ohne Shell und `docker`-Programm.

use std::{
    collections::HashMap,
    fs::File,
    io::{self, BufRead, BufReader, Read, Write},
    net::{Shutdown, TcpStream, ToSocketAddrs},
    os::unix::net::UnixStream,
    path::PathBuf,
    time::Duration,
};

use nix::sys::socket::{getsockopt, sockopt::PeerCredentials};
use serde::Deserialize;

use crate::config::DockerAddr;

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Listed {
    #[serde(rename = "Names")]
    pub names: Vec<String>,
    #[serde(rename = "State")]
    pub state: String,
    #[serde(rename = "Status")]
    pub status: String,
    #[serde(rename = "Health")]
    health: Option<Health>,
    #[serde(rename = "Image", default)]
    pub image: String,
    #[serde(rename = "Labels")]
    labels: Option<HashMap<String, String>>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
struct Health {
    #[serde(rename = "Status", default)]
    status: String,
}

impl Listed {
    pub fn name(&self) -> &str {
        self.names.first().map_or("", |name| name.trim_start_matches('/'))
    }

    pub fn version(&self) -> Option<&str> {
        self.labels.as_ref()?.get("org.opencontainers.image.version").map(String::as_str)
    }

    /// `Some(false)` = laut eigener Prüfung nicht gesund, `None` = keine Prüfung oder noch keine Aussage.
    pub fn healthy(&self) -> Option<bool> {
        match self.health() {
            "unhealthy" => Some(false),
            "healthy" => Some(true),
            _ => None,
        }
    }

    /// Die eigene Prüfung läuft noch.
    pub fn starting(&self) -> bool {
        self.health() == "starting"
    }

    /// Podman und neuere Docker-Versionen nennen die Gesundheit in einem eigenen Feld, ältere Docker-Versionen nur im
    /// Klartext: "Up 3 hours (healthy)", "Up 2 seconds (health: starting)".
    fn health(&self) -> &str {
        match &self.health {
            Some(health) if !matches!(health.status.as_str(), "" | "none") => &health.status,
            _ => {
                let text = self.status.split_once('(').map_or("", |(_, text)| text.trim_end_matches(')'));
                text.trim_start_matches("health: ")
            }
        }
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Details {
    #[serde(rename = "RestartCount")]
    pub restarts: u64,
}

/// Eigentümer und Rechte einer Datei im Container.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Owner {
    pub uid: u64,
    pub gid: u64,
    pub mode: u64,
}

/// Datei für den Container; ohne Quelle wird sie leer angelegt.
pub struct Upload {
    pub name: String,
    pub source: Option<PathBuf>,
}

trait Stream: Read + Write {
    fn start_input(&self) -> io::Result<()>;
}

macro_rules! interactive_stream {
    ($socket:ty) => {
        impl Stream for $socket {
            fn start_input(&self) -> io::Result<()> {
                self.set_read_timeout(None)?;
                let mut writer = self.try_clone()?;
                // Die CLI endet mit dem Docker-Exec, auch wenn stdin noch auf eine Eingabe wartet.
                std::thread::Builder::new().spawn(move || {
                    let _ = io::copy(&mut io::stdin().lock(), &mut writer);
                    let _ = writer.shutdown(Shutdown::Write);
                })?;
                Ok(())
            }
        }
    };
}
interactive_stream!(UnixStream);
interactive_stream!(TcpStream);

type Body = BufReader<Box<dyn Stream>>;

pub struct Docker {
    addr: DockerAddr,
    timeout: Duration,
    geprueft: bool,
}

impl Docker {
    pub fn new(addr: DockerAddr, timeout: Duration) -> Self {
        Self { addr, timeout, geprueft: false }
    }

    /// Für Inhalte, die danach ausgeführt werden: Am anderen Ende jeder Verbindung muss root oder der Aufrufer stehen.
    pub fn nur_gepruefte(self) -> Self {
        Self { geprueft: true, ..self }
    }

    /// Alle Container (auch gestoppte), deren Name mit `prefix` beginnt, nach Namen sortiert.
    pub fn list(&self, prefix: &str) -> Result<Vec<Listed>, String> {
        let mut list: Vec<Listed> = self.json("GET", "/containers/json?all=1", None)?;
        list.retain(|container| container.name().starts_with(prefix));
        list.sort_by(|a, b| a.name().cmp(b.name()));
        Ok(list)
    }

    pub fn inspect(&self, name: &str) -> Result<Details, String> {
        self.json("GET", &format!("/containers/{name}/json"), None)
    }

    /// Umgebung des Containers. Sie enthält Zugangsdaten und dient nur dazu, diese in Texten zu erkennen.
    pub fn env(&self, name: &str) -> Result<Vec<String>, String> {
        #[derive(Deserialize)]
        struct Inspected {
            #[serde(rename = "Config")]
            config: Settings,
        }
        #[derive(Deserialize)]
        struct Settings {
            #[serde(rename = "Env")]
            env: Option<Vec<String>>,
        }
        self.json("GET", &format!("/containers/{name}/json"), None)
            .map(|found: Inspected| found.config.env.unwrap_or_default())
    }

    /// Version und Plattform des Docker-Dienstes.
    pub fn version(&self) -> Result<String, String> {
        #[derive(Deserialize)]
        #[serde(rename_all = "PascalCase")]
        struct Version {
            version: String,
            os: String,
            arch: String,
        }
        self.json("GET", "/version", None).map(|v: Version| format!("Docker {} auf {}/{}", v.version, v.os, v.arch))
    }

    /// Die letzten Zeilen beider Ausgaben. Sie können Zugangsdaten enthalten und dürfen nur geschwärzt weiter.
    pub fn logs(&self, name: &str, lines: usize) -> Result<String, String> {
        let path = format!("/containers/{name}/logs?stdout=1&stderr=1&tail={lines}");
        let (reader, _) = self.send("GET", &path, None, self.timeout)?;
        let mut data = Vec::new();
        reader.take(16 << 20).read_to_end(&mut data).map_err(|error| io_text(&error))?;
        Ok(String::from_utf8_lossy(&unframed(data)).into_owned())
    }

    /// Speicherort von Docker auf dem Docker-Rechner.
    pub fn root_dir(&self) -> Result<String, String> {
        #[derive(Deserialize)]
        struct Info {
            #[serde(rename = "DockerRootDir")]
            root: String,
        }
        self.json("GET", "/info", None).map(|info: Info| info.root)
    }

    /// `action` ist `start`, `restart` oder `stop`.
    pub fn act(&self, name: &str, action: &str) -> Result<(), String> {
        // Docker wartet beim Stoppen bis zu 10 s auf das Ende des Containers und antwortet erst danach.
        let idle = self.timeout + Duration::from_secs(60);
        self.send("POST", &format!("/containers/{name}/{action}"), None, idle).map(drop)
    }

    /// Führt `cmd` ohne Shell im Container aus und schreibt dessen Standardausgabe nach `out`. Die Fehlerausgabe wird
    /// verworfen, weil sie Zugangsdaten enthalten kann. `idle` begrenzt die Wartezeit ohne neue Ausgabe.
    pub fn exec(&self, name: &str, cmd: &[&str], idle: Duration, out: &mut dyn Write) -> Result<i64, String> {
        self.exec_with_stderr(name, cmd, idle, out, &mut io::sink())
    }

    /// Für die Erkennung fehlender Django-Befehle. Fehlerausgaben bleiben im Speicher.
    pub fn exec_with_stderr(
        &self,
        name: &str,
        cmd: &[&str],
        idle: Duration,
        out: &mut dyn Write,
        err: &mut dyn Write,
    ) -> Result<i64, String> {
        let id = self.create_exec(name, cmd, None)?;
        let start = Some(r#"{"Detach":false,"Tty":false}"#);
        let (mut body, _) = self.send("POST", &format!("/exec/{id}/start"), start, idle)?;
        copy_streams(&mut body, out, err).map_err(|error| io_text(&error))?;
        self.exit_code(&id)
    }

    fn create_exec(&self, name: &str, cmd: &[&str], deadline: Option<u128>) -> Result<String, String> {
        #[derive(Deserialize)]
        struct Created {
            #[serde(rename = "Id")]
            id: String,
        }
        let mut create = serde_json::json!({"AttachStdout": true, "AttachStderr": true, "Cmd": cmd});
        if let Some(deadline) = deadline {
            create["AttachStdin"] = true.into();
            create["Env"] = serde_json::json!([format!("KIKOKON_DOCTOR_START_DEADLINE_NS={deadline}")]);
        }
        let Created { id } = self.json("POST", &format!("/containers/{name}/exec"), Some(&create.to_string()))?;
        Ok(id)
    }

    pub fn exec_interactive(&self, name: &str, cmd: &[&str], timeout: Duration) -> Result<u8, String> {
        let now = std::time::SystemTime::now();
        let deadline = now.duration_since(std::time::UNIX_EPOCH).map_err(|e| e.to_string())? + timeout;
        let id = self.create_exec(name, cmd, Some(deadline.as_nanos()))?;
        let remaining = timeout.saturating_sub(now.elapsed().map_err(|e| e.to_string())?);
        if remaining.is_zero() {
            return Err("Zeitlimit erreicht".into());
        }
        let mut stream = self.connect(remaining).map_err(|e| io_text(&e))?;
        let request = r#"{"Detach":false,"Tty":false}"#;
        write!(stream, "POST /exec/{id}/start HTTP/1.1\r\nHost: docker\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{request}", request.len())
            .map_err(|e| io_text(&e))?;
        let (status, mut body, _) = response(stream)?;
        if status != 101 {
            accepted(status)?;
        }
        interactive(
            &mut body,
            &mut io::stdout(),
            &mut io::stderr(),
            Some(|body: &mut Body| body.get_ref().start_input()),
        )
        .map_err(|e| io_text(&e))?;
        u8::try_from(self.exit_code(&id)?).map_err(|_| "Ungültiger Exit-Code von Docker".into())
    }

    fn exit_code(&self, id: &str) -> Result<i64, String> {
        #[derive(Deserialize)]
        struct Finished {
            #[serde(rename = "ExitCode")]
            exit_code: Option<i64>,
        }
        let Finished { exit_code } = self.json("GET", &format!("/exec/{id}/json"), None)?;
        exit_code.ok_or_else(|| "Verbindung zu Docker abgerissen, der Befehl läuft im Container noch".into())
    }

    /// Eigentümer und Rechte einer Datei, `None` = es gibt sie nicht. Auch bei gestopptem Container.
    pub fn owner(&self, name: &str, path: &str) -> Result<Option<Owner>, String> {
        Ok(self.archive(name, path, self.timeout)?.map(|(_, owner, _)| owner))
    }

    /// Schreibt den Inhalt einer Datei nach `out`, `false` = es gibt sie nicht.
    pub fn download(&self, name: &str, path: &str, idle: Duration, out: &mut dyn Write) -> Result<bool, String> {
        let Some((body, _, size)) = self.archive(name, path, idle)? else { return Ok(false) };
        match io::copy(&mut body.take(size), out).map_err(|error| io_text(&error))? {
            copied if copied == size => Ok(true),
            _ => Err("Verbindung zu Docker abgerissen".into()),
        }
    }

    /// Schreibt den Ordner `path` samt Inhalt als Tar-Archiv nach `out`. Auch bei gestopptem Container.
    /// Ein vorzeitiges Ende ist hier nicht erkennbar, nur am fehlenden Abschluss des Archivs.
    pub fn download_dir(&self, name: &str, path: &str, idle: Duration, out: &mut dyn Write) -> Result<(), String> {
        let (mut body, _) = self.send("GET", &format!("/containers/{name}/archive?path={path}"), None, idle)?;
        io::copy(&mut body, out).map(drop).map_err(|error| io_text(&error))
    }

    /// Inhalt einer Datei bis zur Größe `max`.
    pub fn read(&self, name: &str, path: &str, max: u64) -> Result<Vec<u8>, String> {
        let Some((body, _, size)) = self.archive(name, path, self.timeout)? else {
            return Err(format!("{path} fehlt im Container {name}"));
        };
        if size > max {
            return Err(format!("{path} im Container {name} ist zu groß"));
        }
        let mut data = Vec::new();
        body.take(size).read_to_end(&mut data).map_err(|error| io_text(&error))?;
        if data.len() as u64 == size { Ok(data) } else { Err("Verbindung zu Docker abgerissen".into()) }
    }

    /// Legt die Dateien im Ordner `dir` ab und ersetzt vorhandene. Auch bei gestopptem Container.
    pub fn upload(&self, name: &str, dir: &str, files: &[Upload], owner: Owner, idle: Duration) -> Result<(), String> {
        let read = |error: io::Error| format!("Datei nicht lesbar ({})", error.kind());
        let mut parts = Vec::new();
        let mut length = 1024;
        for file in files {
            let source = file.source.as_ref().map(File::open).transpose().map_err(read)?;
            let size = source.as_ref().map(File::metadata).transpose().map_err(read)?.map_or(0, |meta| meta.len());
            if size >= MAX_FILE {
                return Err("Dateien ab 8 GiB werden nicht unterstützt".into());
            }
            length += 512 + size.next_multiple_of(512);
            parts.push((tar_header(&file.name, size, owner), source, size));
        }
        let mut write = |out: &mut dyn Write| -> io::Result<()> {
            for (head, source, size) in &mut parts {
                out.write_all(head)?;
                if let Some(source) = source
                    && io::copy(&mut source.take(*size), out)? != *size
                {
                    return Err(io::ErrorKind::UnexpectedEof.into());
                }
                out.write_all(&[0; 512][..(size.next_multiple_of(512) - *size) as usize])?;
            }
            out.write_all(&[0; 1024])
        };
        let path = format!("/containers/{name}/archive?path={dir}");
        let (status, ..) = self.request("PUT", &path, "application/x-tar", length, &mut write, idle)?;
        accepted(status)
    }

    /// Strom, Eigentümer und Größe der Datei `path`.
    fn archive(&self, name: &str, path: &str, idle: Duration) -> Result<Option<(Body, Owner, u64)>, String> {
        let url = format!("/containers/{name}/archive?path={path}");
        let (status, mut body, _) = self.request("GET", &url, "application/json", 0, &mut |_| Ok(()), idle)?;
        if status == 404 {
            return Ok(None);
        }
        accepted(status)?;
        for _ in 0..MAX_EXTRA {
            let mut head = [0; 512];
            body.read_exact(&mut head).map_err(|error| io_text(&error))?;
            let field = |from: usize, to: usize| {
                let text = std::str::from_utf8(&head[from..to]).ok()?;
                u64::from_str_radix(text.trim_matches(['\0', ' ']), 8).ok()
            };
            let numbers = (field(108, 116), field(116, 124), field(100, 108), field(124, 136));
            let (Some(uid), Some(gid), Some(mode), Some(size)) = numbers else {
                return Err("Docker hat unerwartet geantwortet".into());
            };
            match head[156] {
                b'0' | 0 => return Ok(Some((body, Owner { uid, gid, mode }, size))),
                // Zusatzangaben vor der eigentlichen Datei
                b'x' | b'g' if size <= MAX_EXTRA_SIZE => {
                    let skip = size.next_multiple_of(512);
                    io::copy(&mut body.by_ref().take(skip), &mut io::sink()).map_err(|error| io_text(&error))?;
                }
                b'x' | b'g' => break,
                _ => return Err(format!("{path} ist keine gewöhnliche Datei")),
            }
        }
        Err("Docker hat unerwartet geantwortet".into())
    }

    fn json<T: serde::de::DeserializeOwned>(&self, method: &str, path: &str, body: Option<&str>) -> Result<T, String> {
        let (reader, length) = self.send(method, path, body, self.timeout)?;
        // 16 MiB reichen für jede Containerliste und schützen den Wächter vor einer Endlosantwort.
        let mut data = Vec::new();
        reader.take(16 << 20).read_to_end(&mut data).map_err(|error| io_text(&error))?;
        if length.is_some_and(|length| length != data.len()) {
            return Err("Docker hat unvollständig geantwortet".into());
        }
        serde_json::from_slice(&data).map_err(|_| "Docker hat unerwartet geantwortet".into())
    }

    /// Mit HTTP/1.0 antwortet Docker ohne Chunked-Kodierung und schließt danach die Verbindung.
    fn send(
        &self,
        method: &str,
        path: &str,
        body: Option<&str>,
        idle: Duration,
    ) -> Result<(Body, Option<usize>), String> {
        let body = body.unwrap_or_default().as_bytes();
        let mut write = |out: &mut dyn Write| out.write_all(body);
        let (status, reader, length) =
            self.request(method, path, "application/json", body.len() as u64, &mut write, idle)?;
        accepted(status).map(|()| (reader, length))
    }

    fn request(
        &self,
        method: &str,
        path: &str,
        kind: &str,
        length: u64,
        write: &mut dyn FnMut(&mut dyn Write) -> io::Result<()>,
        idle: Duration,
    ) -> Result<(u16, Body, Option<usize>), String> {
        let head = format!(
            "{method} {path} HTTP/1.0\r\nHost: docker\r\nContent-Type: {kind}\r\nContent-Length: {length}\r\n\r\n"
        );
        let mut stream = self.connect(idle).map_err(|e| io_text(&e))?;
        stream.write_all(head.as_bytes()).and_then(|()| write(&mut stream)).map_err(|e| io_text(&e))?;
        response(stream)
    }

    fn connect(&self, idle: Duration) -> io::Result<Box<dyn Stream>> {
        match &self.addr {
            DockerAddr::Unix(path) => {
                let stream = UnixStream::connect(path)?;
                if self.geprueft {
                    vertrauenswuerdig(&stream)?;
                }
                stream.set_read_timeout(Some(idle))?;
                stream.set_write_timeout(Some(idle))?;
                Ok(Box::new(stream))
            }
            DockerAddr::Tcp(_) if self.geprueft => Err(io::Error::other("Über das Netz nicht erlaubt")),
            DockerAddr::Tcp(host) => {
                let addr = host.to_socket_addrs()?.next().ok_or(io::ErrorKind::AddrNotAvailable)?;
                let stream = TcpStream::connect_timeout(&addr, self.timeout)?;
                stream.set_read_timeout(Some(idle))?;
                stream.set_write_timeout(Some(idle))?;
                Ok(Box::new(stream))
            }
        }
    }
}

/// Fragt die offene Verbindung, nicht den Pfad: Den könnte jemand nach der Prüfung austauschen. Linux nennt den Benutzer, der
/// den Socket zum Lauschen geöffnet hat. Bei Aktivierung durch systemd ist das root oder der Benutzer selbst.
fn vertrauenswuerdig(stream: &UnixStream) -> io::Result<()> {
    // Nicht über rustix: Das scheitert, wenn der Dienst in einem anderen PID-Namensraum läuft (Prozessnummer 0).
    let uid = getsockopt(stream, PeerCredentials)?.uid();
    if [0, rustix::process::geteuid().as_raw()].contains(&uid) {
        return Ok(());
    }
    let text = format!(
        "Der Docker-Dienst läuft unter einem fremden Benutzer (UID {uid}). Bei Docker oder Podman ohne root update als \
         dieser Benutzer aufrufen, mit dem Programm in dessen eigenem Ordner"
    );
    Err(io::Error::other(text))
}

fn response(stream: Box<dyn Stream>) -> Result<(u16, Body, Option<usize>), String> {
    let mut reader = BufReader::new(stream);
    let status = header_line(&mut reader).map_err(|e| io_text(&e))?;
    let mut length = None;
    loop {
        let line = header_line(&mut reader).map_err(|e| io_text(&e))?;
        if line.is_empty() {
            break;
        }
        if let Some((name, value)) = line.split_once(':')
            && name.eq_ignore_ascii_case("content-length")
        {
            length = value.trim().parse().ok();
        }
    }
    let code = status.split(' ').nth(1).and_then(|code| code.parse().ok()).unwrap_or(0);
    Ok((code, reader, length))
}

fn accepted(code: u16) -> Result<(), String> {
    match code {
        200..=299 | 304 => Ok(()),
        403 => Err("Docker-Zugriff nicht freigegeben (HTTP 403)".into()),
        404 => Err("Container nicht gefunden (HTTP 404)".into()),
        // Der Antworttext bleibt weg: Er kann Umgebungswerte enthalten.
        _ => Err(format!("Docker meldet HTTP {code}")),
    }
}

/// Docker schickt vor einer Datei höchstens zwei kurze Zusatzangaben.
const MAX_EXTRA: usize = 16;
const MAX_EXTRA_SIZE: u64 = 1 << 20;

/// Mehr passt nicht in das Größenfeld des Tar-Kopfs.
const MAX_FILE: u64 = 8 << 30;

fn tar_header(name: &str, size: u64, owner: Owner) -> [u8; 512] {
    let mut head = [0; 512];
    let mut put = |at: usize, text: &str| head[at..at + text.len()].copy_from_slice(text.as_bytes());
    put(0, name);
    put(100, &format!("{:07o}", owner.mode & 0o7777));
    put(108, &format!("{:07o}", owner.uid));
    put(116, &format!("{:07o}", owner.gid));
    put(124, &format!("{size:011o}"));
    put(136, &format!("{:011o}", jiff::Timestamp::now().as_second()));
    put(148, "        ");
    put(156, "0");
    put(257, "ustar\x0000");
    let sum: u32 = head.iter().map(|byte| u32::from(*byte)).sum();
    head[148..156].copy_from_slice(format!("{sum:06o}\0 ").as_bytes());
    head
}

fn header_line(reader: &mut impl BufRead) -> io::Result<String> {
    let mut line = String::new();
    if reader.by_ref().take(16 << 10).read_line(&mut line)? == 0 {
        return Err(io::ErrorKind::UnexpectedEof.into());
    }
    Ok(line.trim_end().to_owned())
}

/// Zerlegt den Ausgabestrom von Docker: 1 Byte Kanal, 3 Byte leer, 4 Byte Länge, Daten.
fn copy_streams(body: &mut impl BufRead, out: &mut dyn Write, err: &mut dyn Write) -> io::Result<()> {
    interactive(body, out, err, None::<fn(&mut _) -> io::Result<()>>)
}

fn interactive<R: BufRead>(
    body: &mut R,
    out: &mut dyn Write,
    err: &mut dyn Write,
    mut ready: Option<impl FnOnce(&mut R) -> io::Result<()>>,
) -> io::Result<()> {
    const READY: &[u8] = b"KIKOKON_DOCTOR_READY\n";
    while !body.fill_buf()?.is_empty() {
        let mut head = [0; 8];
        body.read_exact(&mut head)?;
        let length = u64::from(u32::from_be_bytes([head[4], head[5], head[6], head[7]]));
        let mut remaining = length;
        if ready.is_some() && head[0] == 2 && length >= READY.len() as u64 {
            let mut prefix = [0; READY.len()];
            body.read_exact(&mut prefix)?;
            remaining -= prefix.len() as u64;
            if prefix == READY {
                if let Some(start) = ready.take() {
                    start(body)?;
                }
            } else {
                err.write_all(&prefix)?;
            }
        }
        let mut frame = body.by_ref().take(remaining);
        let writer: &mut dyn Write = match head[0] {
            1 => &mut *out,
            2 => &mut *err,
            _ => &mut io::sink(),
        };
        if io::copy(&mut frame, writer)? != remaining {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        writer.flush()?;
    }
    Ok(())
}

/// Entfernt die Rahmen aus einem Log. Container mit Terminal liefern es ohne, dann bleibt es, wie es ist.
fn unframed(data: Vec<u8>) -> Vec<u8> {
    let mut out = Vec::new();
    let mut rest = data.as_slice();
    while let [0..=2, 0, 0, 0, a, b, c, d, body @ ..] = rest {
        let length = u32::from_be_bytes([*a, *b, *c, *d]) as usize;
        let (frame, next) = body.split_at(length.min(body.len()));
        out.extend(frame);
        rest = next;
    }
    if out.is_empty() { data } else { out }
}

fn io_text(error: &io::Error) -> String {
    match error.kind() {
        io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut => "Zeitlimit erreicht".into(),
        io::ErrorKind::PermissionDenied => "Keine Berechtigung (Benutzer in der Gruppe docker? sonst mit sudo)".into(),
        io::ErrorKind::NotFound => "Docker-Socket nicht gefunden".into(),
        io::ErrorKind::ConnectionRefused => "Docker nimmt keine Verbindung an".into(),
        io::ErrorKind::UnexpectedEof => "Verbindung zu Docker abgerissen".into(),
        io::ErrorKind::StorageFull => "Kein Speicherplatz mehr".into(),
        _ => format!("Ein-/Ausgabefehler: {error}"),
    }
}

#[cfg(test)]
mod tests {
    use std::{
        io::{Read, Write},
        net::TcpListener,
        sync::{Arc, Mutex},
        thread,
    };

    use super::*;

    #[test]
    fn interaktiv_bricht_bei_fehlendem_start_ab() {
        struct Timeout;
        impl Read for Timeout {
            fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
                Err(io::ErrorKind::TimedOut.into())
            }
        }
        let mut body = BufReader::new(Timeout);
        let result = interactive(&mut body, &mut io::sink(), &mut io::sink(), Some(|_: &mut _| panic!("zu früh")));
        assert!(matches!(result, Err(error) if error.kind() == io::ErrorKind::TimedOut));
    }

    #[test]
    fn interaktiv_leitet_rueckfrage_und_antwort_weiter() -> io::Result<()> {
        let frames = stream(&[(2, b"KIKOKON_DOCTOR_READY\n(ja) "), (1, b"ok\n")]);
        let mut body = BufReader::new(io::Cursor::new(frames));
        while !header_line(&mut body)?.is_empty() {}
        let mut out = Vec::new();
        let mut err = Vec::new();
        let mut input = Vec::new();
        interactive(
            &mut body,
            &mut out,
            &mut err,
            Some(|_: &mut _| {
                std::io::copy(&mut &b"ja\n"[..], &mut input)?;
                Ok(())
            }),
        )?;
        assert_eq!(err, b"(ja) ");
        assert_eq!(input, b"ja\n");
        assert_eq!(out, b"ok\n");
        Ok(())
    }

    type Log = Arc<Mutex<Vec<String>>>;

    /// Beantwortet Anfragen der Reihe nach mit den rohen Antworten.
    fn stub(answers: Vec<Vec<u8>>) -> (Docker, Log) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap().to_string();
        let log = Log::default();
        let seen = log.clone();
        thread::spawn(move || {
            for answer in answers {
                let (mut stream, _) = listener.accept().unwrap();
                let mut request = Vec::new();
                let mut buf = [0; 4096];
                loop {
                    let n = stream.read(&mut buf).unwrap();
                    request.extend_from_slice(&buf[..n]);
                    let text = String::from_utf8_lossy(&request).into_owned();
                    let Some((head, body)) = text.split_once("\r\n\r\n") else { continue };
                    let length =
                        head.lines().find_map(|l| l.strip_prefix("Content-Length: ")).map_or(0, |v| v.parse().unwrap());
                    if body.len() >= length {
                        seen.lock().unwrap().push(text);
                        break;
                    }
                }
                // Stückweise senden: Antworten kommen nicht immer am Stück an.
                for chunk in answer.chunks(7) {
                    let _ = stream.write_all(chunk);
                    let _ = stream.flush();
                }
            }
        });
        (Docker::new(DockerAddr::Tcp(addr), Duration::from_millis(500)), log)
    }

    fn json(status: u16, body: &str) -> Vec<u8> {
        format!("HTTP/1.0 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}", body.len())
            .into()
    }

    fn stream(frames: &[(u8, &[u8])]) -> Vec<u8> {
        let mut out = b"HTTP/1.1 200 OK\r\nContent-Type: application/vnd.docker.raw-stream\r\n\r\n".to_vec();
        for (kind, data) in frames {
            out.extend([*kind, 0, 0, 0]);
            out.extend((data.len() as u32).to_be_bytes());
            out.extend(*data);
        }
        out
    }

    #[test]
    fn list_filtert_nach_praefix_und_liest_gesundheit() {
        let (docker, log) = stub(vec![json(
            200,
            r#"[{"Names":["/kikokon-frontend"],"State":"running","Status":"Up 3 hours"},
                {"Names":["/anderes-kikokon-x"],"State":"running","Status":"Up 3 hours"},
                {"Names":["/kikokon-backend"],"State":"running","Status":"Up 2 minutes (unhealthy)"}]"#,
        )]);
        let list = docker.list("kikokon-").unwrap();
        assert_eq!(list.iter().map(Listed::name).collect::<Vec<_>>(), ["kikokon-backend", "kikokon-frontend"]);
        assert_eq!(list[0].healthy(), Some(false));
        assert_eq!(list[1].healthy(), None);
        assert!(log.lock().unwrap()[0].starts_with("GET /containers/json?all=1 HTTP/1.0\r\n"));
    }

    #[test]
    fn abgeschnittene_antwort_ist_ein_fehler() {
        let (docker, _) = stub(vec![b"HTTP/1.0 200 OK\r\nContent-Length: 500\r\n\r\n[]".to_vec()]);
        assert!(docker.list("kikokon-").is_err());
    }

    #[test]
    fn haengender_dienst_endet_am_zeitlimit() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = DockerAddr::Tcp(listener.local_addr().unwrap().to_string());
        let start = std::time::Instant::now();
        assert!(Docker::new(addr, Duration::from_millis(200)).list("k").is_err());
        assert!(start.elapsed() < Duration::from_secs(2));
    }

    #[test]
    fn act_meldet_status_ohne_antworttext() {
        let (docker, log) = stub(vec![json(204, ""), json(304, ""), json(500, r#"{"message":"geheim"}"#)]);
        docker.act("kikokon-backend", "restart").unwrap();
        docker.act("kikokon-backend", "start").unwrap();
        let error = docker.act("kikokon-backend", "start").unwrap_err();
        assert!(error.contains("500") && !error.contains("geheim"), "{error}");
        assert!(log.lock().unwrap()[0].starts_with("POST /containers/kikokon-backend/restart HTTP/1.0\r\n"));
    }

    #[test]
    fn exec_trennt_die_django_fehlerausgabe_vom_json() -> io::Result<()> {
        let response = stream(&[(2, b"Unknown command: "), (1, b"{}"), (2, b"'doctor_check_db'\n")]);
        let mut body =
            &response[response.windows(4).position(|w| w == b"\r\n\r\n").ok_or(io::ErrorKind::InvalidData)? + 4..];
        let (mut out, mut err) = (Vec::new(), Vec::new());
        copy_streams(&mut body, &mut out, &mut err)?;
        assert_eq!(out, b"{}");
        assert_eq!(err, b"Unknown command: 'doctor_check_db'\n");
        Ok(())
    }

    #[test]
    fn exec_liefert_nur_die_standardausgabe_und_den_exit_code() {
        let (docker, log) = stub(vec![
            json(201, r#"{"Id":"abc"}"#),
            stream(&[(1, b"eins "), (2, b"passwort=geheim"), (1, b"zwei")]),
            json(200, r#"{"Running":false,"ExitCode":3}"#),
        ]);
        let mut out = Vec::new();
        let code = docker.exec("kikokon-backend", &["python", "-c", "x"], Duration::from_secs(1), &mut out).unwrap();
        assert_eq!((code, out.as_slice()), (3, b"eins zwei".as_slice()));
        assert!(log.lock().unwrap()[0].contains(r#""Cmd":["python","-c","x"]"#));
    }

    #[test]
    fn exec_mit_abgerissenem_strom_ist_ein_fehler() {
        let mut torn = stream(&[(1, b"vollstaendig")]);
        torn.extend([1, 0, 0, 0, 0, 0, 0, 99, b'h']);
        let (docker, _) = stub(vec![json(201, r#"{"Id":"abc"}"#), torn]);
        assert!(docker.exec("k", &["x"], Duration::from_secs(1), &mut Vec::new()).is_err());
    }

    #[test]
    fn inspect_liest_neustarts() {
        let (docker, _) = stub(vec![json(200, r#"{"RestartCount":4,"Config":{"Env":["A=geheim"]}}"#)]);
        assert_eq!(docker.inspect("kikokon-backend").unwrap(), Details { restarts: 4 });
    }
}
