//! Prüft das fertige Programm gegen einen nachgebauten Docker-Dienst am Unix-Socket.

use std::{
    collections::BTreeMap,
    fs,
    io::{BufRead, BufReader, Read, Write},
    net::TcpListener,
    os::unix::{
        fs::{MetadataExt, PermissionsExt},
        net::UnixListener,
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{Child, Command, Output, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    thread,
    time::{Duration, Instant},
};

use serde_json::{Value, json};

const DB_OK: &str = r#"{"db":"ok","engine":"sqlite","offen":0}"#;

struct State {
    /// Name, Zustand, Statustext, Neustarts. Steht im Text „[…]“, meldet der Dienst die Gesundheit wie Podman getrennt.
    containers: Vec<(String, String, String, u64)>,
    db: String,
    exit_code: i64,
    hang: bool,
    /// Statustext eines gestarteten Containers.
    started_status: &'static str,
    /// Nur der Sicherungsstrom reißt ab, die Datenbankabfrage davor gelingt.
    torn: bool,
    /// Wie der Socket-Proxy in der Vorlage: `inspect` ist gesperrt.
    no_inspect: bool,
    posts: Vec<String>,
    root_dir: String,
    /// Dateien im Container, für die Datei-Schnittstelle von Docker.
    files: BTreeMap<String, Vec<u8>>,
    /// Inhalt der PostgreSQL-Datenbank, als Sicherungsdatei gedacht.
    pg: Vec<u8>,
    /// Befehle im Container, die scheitern: Suchwort aus `EXEC`.
    failing: Vec<&'static str>,
    /// Der Container stirbt einmal mitten in der Inhaltsprüfung.
    killed_once: bool,
    /// So viele Schreibvorgänge gelingen noch, danach meldet Docker HTTP 500.
    puts_left: usize,
    /// Umgebung jedes Containers, wie `inspect` sie nennt.
    container_env: Vec<&'static str>,
    /// Log je Container; mit `tty` schickt Docker es ohne Rahmen.
    logs: BTreeMap<&'static str, String>,
    tty: bool,
    /// Statt der Datei endlos Zusatzangaben schicken, mit dieser Pause
    endlos: Option<Duration>,
}

/// Woran der nachgebaute Dienst einen Befehl erkennt.
const EXEC: [&str; 8] =
    ["pg_dump", ".backup(", "MigrationExecutor", "quick_check", "pg_restore", "psql", "grep", "doctor_check_db"];
const DB: &str = "/app/data/db.sqlite3";

/// Kleinste gültige SQLite-Datei: eine Seite mit 512 Byte, der Text steht hinter dem Kopf.
fn sqlite(text: &str) -> Vec<u8> {
    let mut data = vec![0; 512];
    data[..16].copy_from_slice(b"SQLite format 3\0");
    data[16..18].copy_from_slice(&512u16.to_be_bytes());
    data[28..32].copy_from_slice(&1u32.to_be_bytes());
    data[100..100 + text.len()].copy_from_slice(text.as_bytes());
    data
}

fn octal(field: &[u8]) -> usize {
    usize::from_str_radix(std::str::from_utf8(field).unwrap().trim_matches(['\0', ' ']), 8).unwrap()
}

fn untar(mut data: &[u8], uid: usize) -> Vec<(String, Vec<u8>)> {
    let mut files = vec![];
    while data[0] != 0 {
        let sum: usize =
            data[..512].iter().enumerate().map(|(i, b)| if (148..156).contains(&i) { 32 } else { *b as usize }).sum();
        assert_eq!((octal(&data[148..156]), octal(&data[108..116])), (sum, uid), "Prüfsumme und Eigentümer");
        let name = std::str::from_utf8(&data[..100]).unwrap().trim_matches('\0').to_owned();
        let size = octal(&data[124..136]);
        files.push((name, data[512..512 + size].to_vec()));
        data = &data[512 + size.next_multiple_of(512)..];
    }
    files
}

/// Wie Docker: davor ein PAX-Zusatz, den ein Leser überspringen muss.
fn tar(name: &str, content: &[u8]) -> Vec<u8> {
    let mut out = vec![];
    for (kind, name, content) in [(b'x', "pax", b"20 mtime=1.500000000\n".as_slice()), (b'0', name, content)] {
        let mut head = vec![0; 512];
        head[..name.len()].copy_from_slice(name.as_bytes());
        head[100..108].copy_from_slice(b"0000644\0");
        head[108..124].copy_from_slice(b"0001750\x000001750\0");
        head[124..136].copy_from_slice(format!("{:011o}\0", content.len()).as_bytes());
        head[156] = kind;
        out.extend(head);
        out.extend(content);
        out.resize(out.len().next_multiple_of(512), 0);
    }
    out.resize(out.len() + 1024, 0);
    out
}

struct World {
    dir: PathBuf,
    state: Arc<Mutex<State>>,
    env: Vec<(String, String)>,
}

fn world(name: &str) -> World {
    let dir = std::env::temp_dir().join(format!("kikokon-cli-{}-{name}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(dir.join("sicherung")).unwrap();
    let container = |name: &str| (name.to_owned(), "running".to_owned(), "Up 3 hours".to_owned(), 0);
    let state = Arc::new(Mutex::new(State {
        containers: vec![container("kikokon-backend"), container("kikokon-frontend")],
        db: DB_OK.into(),
        exit_code: 0,
        hang: false,
        started_status: "Up 1 second",
        torn: false,
        no_inspect: false,
        posts: vec![],
        root_dir: dir.to_str().unwrap().into(),
        files: [(DB.to_owned(), sqlite("alt"))].into(),
        pg: b"PGDMP-inhalt".to_vec(),
        failing: vec![],
        killed_once: false,
        puts_left: 99,
        container_env: vec![],
        logs: BTreeMap::new(),
        tty: false,
        endlos: None,
    }));
    // Kurz und ohne Testnamen: Ein Socket-Pfad darf höchstens 107 Byte haben, und TMPDIR ist in KI-Läufen lang.
    static SOCKETS: AtomicUsize = AtomicUsize::new(0);
    let number = SOCKETS.fetch_add(1, Ordering::Relaxed);
    let socket = std::env::temp_dir().join(format!("kd{}.{number}", std::process::id()));
    let _ = fs::remove_file(&socket);
    let listener = UnixListener::bind(&socket).unwrap();
    let shared = state.clone();
    thread::spawn(move || {
        for stream in listener.incoming() {
            let state = shared.clone();
            thread::spawn(move || docker(stream.unwrap(), &state));
        }
    });
    let env = [
        ("KIKOKON_DOCKER_URL", format!("unix://{}", socket.display())),
        ("KIKOKON_HEALTH_URL", backend()),
        ("KIKOKON_UI_URL", http(200, "<html>")),
        ("KIKOKON_DOCTOR_LOG", dir.join("doctor.jsonl").display().to_string()),
        ("KIKOKON_BACKUP_DIR", dir.join("sicherung").display().to_string()),
        ("KIKOKON_DISK_WARN_PERCENT", "100".into()),
        ("KIKOKON_TIMEOUT_SECONDS", "1".into()),
        ("KIKOKON_PYTHON_TIMEOUT_SECONDS", "1".into()),
        ("KIKOKON_START_TIMEOUT_SECONDS", "2".into()),
    ];
    World { dir, state, env: env.into_iter().map(|(k, v)| (k.to_owned(), v)).collect() }
}

fn read_request(stream: &mut impl Read) -> (String, Vec<u8>) {
    let mut request = Vec::new();
    let mut buf = [0; 8192];
    loop {
        let n = stream.read(&mut buf).unwrap_or(0);
        request.extend_from_slice(&buf[..n]);
        let end = request.windows(4).position(|w| w == b"\r\n\r\n").map(|at| at + 4);
        let head = String::from_utf8_lossy(&request[..end.unwrap_or(0)]).into_owned();
        let length = head.lines().find_map(|l| l.strip_prefix("Content-Length: ")).map_or(0, |v| v.parse().unwrap());
        if n == 0 || end.is_some_and(|end| request.len() >= end + length) {
            return (String::from_utf8_lossy(&request).into_owned(), request.split_off(end.unwrap_or(0)));
        }
    }
}

fn http(status: u16, body: &'static str) -> String {
    http_server(move |_| (status, body))
}

fn backend() -> String {
    // Antwort eines älteren Backends ohne die Zahl der Worker
    backend_with_operations(false, r#"{"worker_online":true,"oldest_run_age_seconds":42,"api_error_rate":0.125}"#)
}

fn backend_with_readiness(ready: bool) -> String {
    backend_with_operations(
        ready,
        r#"{"worker_online":true,"workers_configured":3,"workers_reachable":1,"workers_sleeping":1,
            "oldest_run_age_seconds":42,"api_error_rate":0.125}"#,
    )
}

fn backend_with_operations(ready: bool, operations: &'static str) -> String {
    let url = http_server(move |request| match request.split_whitespace().nth(1) {
        Some("/api/v1/health") => (200, r#"{"status":"ok"}"#),
        Some("/api/v1/health/ready") if ready => (200, r#"{"database":"ok"}"#),
        Some("/api/v1/health/operations") => (200, operations),
        _ => (404, ""),
    });
    format!("{url}api/v1/health")
}

fn http_server(answer: impl Fn(&str) -> (u16, &'static str) + Send + 'static) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/", listener.local_addr().unwrap());
    thread::spawn(move || {
        for stream in listener.incoming() {
            let mut stream = stream.unwrap();
            let (request, _) = read_request(&mut stream);
            let (status, body) = answer(&request);
            let _ = write!(
                stream,
                "HTTP/1.1 {status} X\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
        }
    });
    url
}

/// Nimmt Verbindungen an und antwortet nie.
fn hanging_http() -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/", listener.local_addr().unwrap());
    thread::spawn(move || listener.incoming().collect::<Vec<_>>());
    url
}

fn docker(mut stream: impl Read + Write, state: &Mutex<State>) {
    let shared = state;
    let (request, body) = read_request(&mut stream);
    let mut words = request.split(' ');
    let (method, path) = (words.next().unwrap().to_owned(), words.next().unwrap_or_default().to_owned());
    let mut state = state.lock().unwrap();
    if method == "POST" {
        state.posts.push(path.clone());
    }
    let parts: Vec<_> = path.trim_start_matches('/').split('/').collect();
    let answer = match (method.as_str(), parts.as_slice()) {
        ("GET", ["containers", list]) if list.starts_with("json") => state
            .containers
            .iter()
            .map(|(name, state, status, _)| {
                let (status, health) = status.trim_end_matches(']').split_once(" [").unwrap_or((status, "none"));
                json!({"Names": [format!("/{name}")], "State": state, "Status": status, "Health": {"Status": health},
                    "Image": "registry.firma.example:5000/kikokon-backend:1.2.3",
                    "Labels": {"org.opencontainers.image.version": "1.2.3", "ablage": "/srv/geheim"}})
            })
            .collect(),
        ("GET", ["containers", _, "json"]) if state.no_inspect => {
            let _ = stream.write_all(b"HTTP/1.0 403 Forbidden\r\nContent-Length: 0\r\n\r\n");
            return;
        }
        ("GET", ["containers", name, "json"]) => {
            json!({"RestartCount": state.containers.iter().find(|c| c.0 == *name).unwrap().3,
                "Config": {"Env": state.container_env}})
        }
        // Der Socket-Proxy der Vorlage sperrt auch die Logs.
        ("GET", ["containers", _, logs]) if logs.starts_with("logs?") && state.no_inspect => {
            let _ = stream.write_all(b"HTTP/1.0 403 Forbidden\r\nContent-Length: 0\r\n\r\n");
            return;
        }
        ("GET", ["containers", name, logs]) if logs.starts_with("logs?") => {
            let _ = stream.write_all(b"HTTP/1.0 200 OK\r\n\r\n");
            let log = state.logs.get(name).cloned().unwrap_or_default();
            // Jede zweite Zeile kommt von der Fehlerausgabe
            for (at, line) in log.split_inclusive('\n').enumerate() {
                if !state.tty {
                    let _ = stream.write_all(&[1 + (at % 2) as u8, 0, 0, 0]);
                    let _ = stream.write_all(&(line.len() as u32).to_be_bytes());
                }
                let _ = stream.write_all(line.as_bytes());
            }
            return;
        }
        ("GET", ["version"]) => json!({"Version": "29.0.1", "Os": "linux", "Arch": "arm64"}),
        ("GET", ["info"]) => json!({"DockerRootDir": state.root_dir}),
        ("POST", ["containers", _, "exec"]) => {
            // Die Kennung merkt sich, welcher Befehl gemeint ist.
            let kind = EXEC.iter().position(|w| request.contains(w)).unwrap_or(9);
            if request.contains("kikokon-restore.teil") || request.contains(r#""rm""#) {
                state.files.retain(|name, _| !name.contains("kikokon-restore."));
            }
            json!({"Id": format!("exec{kind}")})
        }
        ("POST", ["exec", id, "start"]) => {
            if state.hang {
                drop(state);
                thread::sleep(Duration::from_secs(20));
                return;
            }
            let data = match *id {
                "exec0" => state.pg.clone(),
                "exec1" => b"SQLite format 3\0inhalt".to_vec(),
                "exec2" => state.db.clone().into_bytes(),
                _ => vec![],
            };
            if *id == "exec5" && !state.failing.contains(&"psql") {
                state.pg = state.files["/tmp/kikokon-restore.dump"].clone();
            }
            if *id == "exec0" && state.failing.contains(&"umbenennen") {
                // Ein Ordner mit dem Namen der zweiten Datei lässt deren Umbenennen scheitern.
                let folder = PathBuf::from(&state.root_dir).join("sicherung");
                for name in
                    fs::read_dir(&folder).unwrap().map(|entry| entry.unwrap().file_name().into_string().unwrap())
                {
                    if let Some(name) = name.strip_suffix(".tar.teil") {
                        fs::create_dir(folder.join(format!("{name}.dump"))).unwrap();
                    }
                }
            }
            let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: application/vnd.docker.raw-stream\r\n\r\n");
            let stderr: &[u8] = if *id == "exec7" {
                b"Unknown command: 'doctor_check_db'\nType 'manage.py help' for usage.\n"
            } else {
                b"Traceback passwort=geheim"
            };
            for (kind, data) in [(2u8, stderr), (1, &data)] {
                let _ = stream.write_all(&[kind, 0, 0, 0]);
                let _ = stream.write_all(
                    &(data.len() as u32 + u32::from(state.torn && kind == 1 && *id != "exec2")).to_be_bytes(),
                );
                let _ = stream.write_all(data);
            }
            return;
        }
        ("GET", ["exec", id, "json"]) => {
            let kind = EXEC.get(id[4..].parse::<usize>().unwrap());
            if kind == Some(&"quick_check") && std::mem::take(&mut state.killed_once) {
                let body = r#"{"ExitCode":137}"#;
                let _ = write!(stream, "HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{body}", body.len());
                return;
            }
            json!({"ExitCode": if *id == "exec7" || state.failing.iter().any(|f| Some(f) == kind) { 1 } else { state.exit_code }})
        }
        ("POST", ["containers", name, "start" | "restart"]) => {
            if state.failing.contains(&"start-langsam") {
                drop(state);
                thread::sleep(Duration::from_millis(2500));
                state = shared.lock().unwrap();
            }
            // Eine Datenbank mit dem Text „kaputt“ übersteht den Start nicht.
            let broken = [&state.files[DB], &state.pg].iter().any(|data| data.windows(6).any(|w| w == b"kaputt"));
            let status = state.started_status;
            let container = state.containers.iter_mut().find(|c| c.0 == *name).unwrap();
            (container.1, container.2) = if broken {
                ("restarting".into(), "Restarting (1) 1 second ago".into())
            } else {
                ("running".into(), status.into())
            };
            Value::Null
        }
        ("POST", ["containers", _, "stop"]) if state.failing.contains(&"stopp") => {
            let _ = stream.write_all(b"HTTP/1.0 500 X\r\nContent-Length: 0\r\n\r\n");
            return;
        }
        ("POST", ["containers", name, "stop"]) => {
            if state.failing.contains(&"stopp-langsam") {
                drop(state);
                thread::sleep(Duration::from_millis(800));
                state = shared.lock().unwrap();
            }
            let container = state.containers.iter_mut().find(|c| c.0 == *name).unwrap();
            (container.1, container.2) = ("exited".into(), "Exited (0) 1 second ago".into());
            Value::Null
        }
        (method, ["containers", _, archive, ..]) if archive.starts_with("archive?path=") => {
            let path = path.split_once("path=").unwrap().1;
            if method == "PUT" && state.puts_left > 0 {
                state.puts_left -= 1;
                for (name, content) in untar(&body, if path == "/tmp" { 0 } else { 1000 }) {
                    state.files.insert(format!("{path}/{name}"), content);
                }
                Value::Null
            } else if let Some(pause) = state.endlos {
                drop(state);
                let _ = stream.write_all(b"HTTP/1.0 200 X\r\n\r\n");
                let zusatz = &tar("datei", b"")[..1024];
                while stream.write_all(zusatz).is_ok() {
                    thread::sleep(pause);
                }
                return;
            } else {
                let (status, body) = match state.files.get(path) {
                    Some(content) if method == "GET" => {
                        let mut data = tar("datei", content);
                        if state.failing.contains(&"archiv") {
                            data.truncate(data.len() - 600);
                        }
                        // Endet mitten im Inhalt, sieht am Ende aber aus wie ein vollständiges Archiv.
                        if state.failing.contains(&"nullen") {
                            data = tar("datei", &[0; 8192]);
                            data.truncate(data.len() - 4096);
                        }
                        (200, data)
                    }
                    _ => (if method == "PUT" { 500 } else { 404 }, b"geheim".to_vec()),
                };
                let _ = write!(stream, "HTTP/1.0 {status} X\r\n\r\n");
                if state.failing.contains(&"langsam") {
                    let _ = stream.write_all(&body[..512]);
                    drop(state);
                    thread::sleep(Duration::from_millis(1500));
                    let _ = stream.write_all(&body[512..]);
                    return;
                }
                let _ = stream.write_all(&body);
                return;
            }
        }
        _ => panic!("unerwartet: {method} {path}"),
    };
    let body = answer.to_string();
    let _ = write!(stream, "HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{body}", body.len());
}

impl World {
    fn set(&mut self, name: &str, value: impl Into<String>) {
        self.env.retain(|(key, _)| key != name);
        self.env.push((name.into(), value.into()));
    }

    fn unset(&mut self, name: &str) {
        self.env.retain(|(key, _)| key != name);
    }

    fn run_with(&self, args: &[&str], input: &str) -> Output {
        let mut child = Command::new(env!("CARGO_BIN_EXE_kikokon"))
            .args(args)
            .env_clear()
            .envs(self.env.iter().cloned())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let _ = child.stdin.take().unwrap().write_all(input.as_bytes());
        let output = child.wait_with_output().unwrap();
        // Gilt für jeden Test: Fehlerausgaben aus Containern dürfen nirgends landen.
        assert!(!text(&output).contains("geheim"), "{}", text(&output));
        assert!(!fs::read_to_string(self.dir.join("doctor.jsonl")).unwrap_or_default().contains("geheim"));
        output
    }

    fn run(&self, args: &[&str]) -> Output {
        self.run_with(args, "")
    }

    fn check(&self) -> (i32, Value) {
        let output = self.run(&["doctor", "check", "--json"]);
        let report: Value = serde_json::from_slice(&output.stdout).unwrap_or_else(|_| panic!("{}", text(&output)));
        // Gilt für jeden Test: Nur vereinbarte Prüfpunkte und Anker, die es im Runbook gibt.
        let contract = include_str!("../../../contracts/doctor/README.md");
        for punkt in report["punkte"].as_array().unwrap() {
            let id = punkt["id"].as_str().unwrap();
            let id = if id.starts_with("container.") { "container.<name>" } else { id };
            assert!(contract.contains(&format!("| `{id}` |")), "{id} fehlt im Vertrag");
            if let Some(anker) = punkt["runbook"].as_str() {
                assert!(contract.contains(&format!("`{anker}`")), "{anker} fehlt im Vertrag");
            }
        }
        (output.status.code().unwrap(), report)
    }

    fn log(&self) -> Vec<Value> {
        let text = fs::read_to_string(self.dir.join("doctor.jsonl")).unwrap_or_default();
        text.lines().map(|line| serde_json::from_str(line).unwrap()).collect()
    }

    fn actions(&self) -> Vec<String> {
        self.state.lock().unwrap().posts.iter().filter(|p| !p.contains("exec")).cloned().collect()
    }

    fn backups(&self) -> Vec<String> {
        let entries = fs::read_dir(self.dir.join("sicherung")).unwrap();
        entries.map(|entry| entry.unwrap().file_name().into_string().unwrap()).collect()
    }
}

fn text(output: &Output) -> String {
    format!("{}{}", String::from_utf8_lossy(&output.stdout), String::from_utf8_lossy(&output.stderr))
}

fn stufe<'a>(report: &'a Value, id: &str) -> &'a str {
    let punkte = report["punkte"].as_array().unwrap();
    punkte.iter().find(|p| p["id"] == id).unwrap_or_else(|| panic!("{id} fehlt: {report}"))["stufe"].as_str().unwrap()
}

#[test]
fn db_check_ohne_docker_ist_im_waechter_nicht_pruefbar() -> Result<(), Box<dyn std::error::Error>> {
    let path = std::env::temp_dir().join(format!("db-check-{}.jsonl", std::process::id()));
    let output = Command::new(env!("CARGO_BIN_EXE_kikokon"))
        .env_clear()
        .env("KIKOKON_DOCKER_URL", "")
        .env("KIKOKON_DOCTOR_LOG", &path)
        .env("KIKOKON_DOCTOR_READONLY", "1")
        .args(["doctor", "db", "check", "--json"])
        .output()?;
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    let report: Value = serde_json::from_slice(&output.stdout)?;
    assert_eq!(report["punkte"][0]["id"], "db_integritaet");
    assert_eq!(report["punkte"][0]["stufe"], "nicht_pruefbar");
    assert_eq!(report["punkte"][0]["runbook"], "db-integritaet");
    assert!(!path.exists());

    let output = Command::new(env!("CARGO_BIN_EXE_kikokon"))
        .env_clear()
        .env("KIKOKON_DOCKER_URL", "")
        .env("KIKOKON_DOCTOR_LOG", &path)
        .args(["doctor", "db", "check"])
        .output()?;
    assert_eq!(output.status.code(), Some(3));
    assert!(text(&output).contains("NICHT PRÜFBAR"));
    let line = fs::read_to_string(&path)?;
    fs::remove_file(path)?;
    let entry: Value = serde_json::from_str(&line)?;
    assert_eq!(entry["command"], "doctor db check");
    assert_eq!(entry["exit_code"], 3);
    assert_eq!(entry["result"], "ok");
    Ok(())
}

#[test]
fn check_ohne_befund() {
    let world = world("ok");
    let (code, report) = world.check();
    assert_eq!((code, report["stufe"].as_str()), (0, Some("ok")), "{report:#}");
    for id in ["docker", "container.kikokon-backend", "backend", "oberflaeche", "datenbank", "migrationen", "protokoll"]
    {
        assert_eq!(stufe(&report, id), "ok");
    }
    let log = world.log();
    assert_eq!((log.len(), &log[0]["command"], &log[0]["result"]), (1, &json!("doctor check"), &json!("ok")));
}

#[test]
fn check_zaehlt_die_worker_ueber_http() {
    for (index, (operations, expected)) in [
        (
            r#"{"worker_online":true,"workers_configured":2,"workers_reachable":1,"workers_sleeping":0}"#,
            Some((1, "warnung", "Worker erreichbar: 1 von 2, schlafend oder aus: 0, fehlend: 1")),
        ),
        // Der erste Worker schläft ohne Arbeit, ein weiterer ist absichtlich aus.
        (
            r#"{"worker_online":false,"workers_configured":3,"workers_reachable":1,"workers_sleeping":2}"#,
            Some((0, "ok", "Worker erreichbar: 1 von 3, schlafend oder aus: 2, fehlend: 0")),
        ),
        // Ohne Worker, mit genau einem und bei unbekanntem Stand bleibt alles wie bisher.
        (r#"{"worker_online":false,"workers_configured":0,"workers_reachable":0,"workers_sleeping":0}"#, None),
        (r#"{"worker_online":false,"workers_configured":1,"workers_reachable":0,"workers_sleeping":0}"#, None),
        (r#"{"worker_online":null,"workers_configured":null,"workers_reachable":null,"workers_sleeping":null}"#, None),
        (r#"{"worker_online":false}"#, None),
    ]
    .into_iter()
    .enumerate()
    {
        let mut world = world(&format!("worker{index}"));
        world.set("KIKOKON_HEALTH_URL", backend_with_operations(true, operations));
        let (code, report) = world.check();
        let point = report["punkte"].as_array().unwrap().iter().find(|point| point["id"] == "worker");
        let Some((exit, level, message)) = expected else {
            assert_eq!((code, point), (0, None), "{operations}");
            continue;
        };
        let point = point.unwrap_or_else(|| panic!("worker fehlt: {report}"));
        assert_eq!((code, &point["stufe"], &point["meldung"]), (exit, &json!(level), &json!(message)));
        if exit == 1 {
            assert!(point["naechster_schritt"].as_str().unwrap().contains("Worker-Verwaltung"));
            assert_eq!(point["runbook"], "worker-warteschlange");
        }
    }
}

#[test]
fn check_nennt_den_reparaturbefehl_fuer_gestoppten_container() {
    let world = world("gestoppt");
    world.state.lock().unwrap().containers[0] =
        ("kikokon-backend".into(), "exited".into(), "Exited (1) 2 minutes ago".into(), 0);
    let output = world.run(&["doctor", "check"]);
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("kikokon doctor start backend"), "{}", text(&output));
    assert_eq!(stufe(&world.check().1, "datenbank"), "nicht_pruefbar");
}

#[test]
fn check_erkennt_neustartschleife_und_fehlenden_container() {
    let world = world("schleife");
    world.state.lock().unwrap().containers =
        vec![("kikokon-backend".into(), "running".into(), "Up 2 seconds".into(), 7)];
    let (code, report) = world.check();
    assert_eq!(code, 2);
    assert_eq!(stufe(&report, "container.kikokon-backend"), "fehler");
    assert_eq!(stufe(&report, "container.kikokon-frontend"), "fehler");
}

#[test]
fn gestoppter_zusatzcontainer_ist_nur_eine_warnung() {
    let world = world("zusatz");
    world.state.lock().unwrap().containers.push((
        "kikokon-postgres".into(),
        "exited".into(),
        "Exited (0) 3 days ago".into(),
        0,
    ));
    assert_eq!(stufe(&world.check().1, "container.kikokon-postgres"), "warnung");
}

#[test]
fn haengendes_python_ist_nicht_pruefbar_und_haelt_das_zeitlimit_ein() {
    let world = world("haengt");
    world.state.lock().unwrap().hang = true;
    let start = Instant::now();
    let (code, report) = world.check();
    assert!(start.elapsed() < Duration::from_secs(8));
    assert_eq!((code, stufe(&report, "datenbank")), (3, "nicht_pruefbar"));
}

#[test]
fn python_startfehler_ist_nicht_pruefbar() {
    let world = world("startfehler");
    {
        let mut state = world.state.lock().unwrap();
        (state.exit_code, state.db) = (1, String::new());
    }
    assert_eq!(stufe(&world.check().1, "datenbank"), "nicht_pruefbar");
}

#[test]
fn datenbankfehler_und_offene_migrationen() {
    let world = world("db");
    world.state.lock().unwrap().db = r#"{"db":"fehler","engine":"postgresql"}"#.into();
    let (_, report) = world.check();
    assert_eq!((stufe(&report, "datenbank"), stufe(&report, "migrationen")), ("fehler", "nicht_pruefbar"));
    world.state.lock().unwrap().db = r#"{"db":"ok","engine":"sqlite","offen":2}"#.into();
    let (code, report) = world.check();
    assert_eq!((code, stufe(&report, "datenbank"), stufe(&report, "migrationen")), (1, "ok", "warnung"));
}

#[test]
fn ohne_konfiguration_und_docker_nur_nicht_pruefbar() {
    let mut world = world("leer");
    world.env.clear();
    world.set("KIKOKON_DOCKER_URL", "unix:///gibt/es/nicht.sock");
    let (code, report) = world.check();
    assert_eq!(code, 3, "{report:#}");
    assert!(report.to_string().contains("nicht konfiguriert"));
}

#[test]
fn backend_antwortet_falsch_oder_gar_nicht() {
    let mut world = world("health");
    for url in [http(500, ""), http(200, r#"{"status":"kaputt"}"#), hanging_http(), "http://127.0.0.1:1/".into()] {
        world.set("KIKOKON_HEALTH_URL", url);
        let (code, report) = world.check();
        assert_eq!((code, stufe(&report, "backend")), (2, "fehler"));
    }
}

#[test]
fn grosses_protokoll_und_volle_platte_warnen() {
    let mut world = world("gross");
    fs::write(world.dir.join("doctor.jsonl"), "").unwrap();
    fs::File::options().write(true).open(world.dir.join("doctor.jsonl")).unwrap().set_len(2 << 20).unwrap();
    world.set("KIKOKON_DOCTOR_LOG_WARN_MIB", "1");
    world.set("KIKOKON_DISK_WARN_PERCENT", "1");
    let report: Value = serde_json::from_slice(&world.run(&["doctor", "check", "--json"]).stdout).unwrap();
    assert_eq!((stufe(&report, "protokoll"), stufe(&report, "speicherplatz.protokoll")), ("warnung", "warnung"));
}

#[test]
fn getrennt_gemeldete_gesundheit_zaehlt_wie_die_im_statustext() {
    let world = world("podman");
    for (status, stufe_, metric) in [
        ("Up 3 hours [unhealthy]", "fehler", Some(0)),
        ("Up 3 hours [healthy]", "ok", Some(1)),
        ("Up 3 hours", "ok", None),
    ] {
        world.state.lock().unwrap().containers[0].2 = status.into();
        assert_eq!(stufe(&world.check().1, "container.kikokon-backend"), stufe_, "{status}");
        let metrics = Waechter::start(&world).metrics();
        let line = metrics.lines().find(|l| l.starts_with(r#"kikokon_container_healthy{container="kikokon-backend"}"#));
        assert_eq!(line.map(|l| l.ends_with(" 1") as i32), metric, "{status}");
    }
}

#[test]
fn eigene_pruefung_noch_offen_zaehlt_nur_ohne_adresse() {
    // Ohne systemd bleibt Podman dauerhaft bei „starting“; antwortet das Backend selbst, reicht das.
    let mut world = world("starting");
    for (status, health_url, code) in [
        ("Up 1 second [starting]", true, 0),
        ("Up 1 second (health: starting)", false, 2),
        ("Up 1 second [unhealthy]", true, 2),
    ] {
        world.state.lock().unwrap().started_status = status;
        if !health_url {
            world.unset("KIKOKON_HEALTH_URL");
        } else {
            world.set("KIKOKON_HEALTH_URL", http(200, r#"{"status":"ok"}"#));
        }
        let output = world.run(&["doctor", "restart", "backend", "--yes"]);
        assert_eq!(output.status.code(), Some(code), "{status}: {}", text(&output));
    }
}

#[test]
fn restart_fragt_nach_und_protokolliert() {
    let world = world("restart");
    for (input, code, actions) in [("", 4, 0), ("n\n", 4, 0), ("j\n", 0, 1)] {
        let output = world.run_with(&["doctor", "restart", "backend"], input);
        assert_eq!((output.status.code(), world.actions().len()), (Some(code), actions), "{input:?} {}", text(&output));
    }
    assert_eq!(world.actions(), ["/containers/kikokon-backend/restart"]);
    let results: Vec<_> = world.log().iter().map(|line| line["result"].clone()).collect();
    assert_eq!(results, ["abgebrochen", "abgebrochen", "ok"]);
    assert_eq!(world.log()[2]["command"], "doctor restart backend");
}

#[test]
fn dry_run_aendert_nichts() {
    let world = world("dry");
    for args in [["doctor", "restart", "backend", "--dry-run"].as_slice(), &["doctor", "backup", "--dry-run"]] {
        assert_eq!(world.run(args).status.code(), Some(0));
    }
    assert!(world.actions().is_empty() && world.backups().is_empty());
    assert!(world.log().iter().all(|line| line["dry_run"] == true));
}

#[test]
fn start_laesst_laufenden_container_in_ruhe() {
    let world = world("start");
    assert_eq!(world.run(&["doctor", "start", "backend", "--yes"]).status.code(), Some(0));
    assert!(world.actions().is_empty());
    world.state.lock().unwrap().containers[0].1 = "exited".into();
    assert_eq!(world.run(&["doctor", "start", "backend", "--yes"]).status.code(), Some(0));
    assert_eq!(world.actions(), ["/containers/kikokon-backend/start"]);
}

#[test]
fn restart_ohne_erfolg_ist_ein_fehler() {
    let mut world = world("erfolglos");
    world.set("KIKOKON_HEALTH_URL", http(502, ""));
    let output = world.run(&["doctor", "restart", "backend", "--yes"]);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert_eq!(world.log()[0]["result"], "fehler");
}

#[test]
fn nur_lesen_lehnt_aendernde_befehle_ab_und_schreibt_nichts() {
    let mut world = world("lesend");
    world.set("KIKOKON_DOCTOR_READONLY", "1");
    for args in [["doctor", "restart", "backend", "--yes"].as_slice(), &["doctor", "backup", "--yes"]] {
        let output = world.run(args);
        assert_eq!(output.status.code(), Some(2));
        assert!(text(&output).contains("nur lesend"), "{}", text(&output));
    }
    let (code, report) = world.check();
    assert_eq!((code, stufe(&report, "datenbank")), (3, "nicht_pruefbar"));
    assert!(world.state.lock().unwrap().posts.is_empty() && world.log().is_empty());
}

#[test]
fn reparatur_braucht_ein_protokoll_aber_keine_freie_platte() {
    let mut world = world("protokoll");
    world.unset("KIKOKON_DOCTOR_LOG");
    let output = world.run(&["doctor", "restart", "backend", "--yes"]);
    assert_eq!((output.status.code(), world.actions().len()), (Some(64), 0));
    assert!(text(&output).contains("KIKOKON_DOCTOR_LOG"));
    // /dev/full verhält sich wie eine volle Platte.
    world.set("KIKOKON_DOCTOR_LOG", "/dev/full");
    let output = world.run(&["doctor", "restart", "backend", "--yes"]);
    assert_eq!((output.status.code(), world.actions().len()), (Some(0), 1), "{}", text(&output));
    assert!(text(&output).contains("Protokoll nicht geschrieben"));
}

#[test]
fn backup_sqlite_und_postgres() {
    let world = world("backup");
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    let name = world.backups().pop().unwrap();
    let path = world.dir.join("sicherung").join(&name);
    assert!(name.ends_with(".sqlite3"), "{name}");
    assert_eq!(fs::read(&path).unwrap(), b"SQLite format 3\0inhalt");
    assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);

    fs::remove_file(path).unwrap();
    world.state.lock().unwrap().db = r#"{"db":"ok","engine":"postgresql","offen":0}"#.into();
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("außerhalb"), "{}", text(&output));
    world.state.lock().unwrap().containers.push(("kikokon-postgres".into(), "running".into(), "Up 1 hour".into(), 0));
    assert_eq!(world.run(&["doctor", "backup", "--yes"]).status.code(), Some(0));
    assert!(world.backups().pop().unwrap().ends_with(".dump"));
}

const FORGEJO_DATA: &str = "/var/lib/gitea";
const FORGEJO_STOP_START: [&str; 2] = ["/containers/kikokon-forgejo/stop", "/containers/kikokon-forgejo/start"];

/// KIKokon mit mitgeliefertem Forgejo; `env` ist dessen Umgebung.
fn world_with_forgejo(name: &str, env: Vec<&'static str>) -> World {
    let world = world(name);
    let mut state = world.state.lock().unwrap();
    state.containers.push(("kikokon-forgejo".into(), "running".into(), "Up 1 hour (healthy)".into(), 0));
    state.files.insert(FORGEJO_DATA.into(), b"repos und datenbank".to_vec());
    state.container_env = env;
    drop(state);
    world
}

const FORGEJO_PG: [&str; 4] = [
    "FORGEJO__database__DB_TYPE=postgres",
    "FORGEJO__database__HOST=postgres:5432",
    "FORGEJO__database__NAME=git_db",
    "FORGEJO__database__PASSWD=geheim",
];

#[test]
fn backup_ohne_forgejo_legt_nur_die_eine_datei_an() {
    let world = world("ohne-forgejo");
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!((output.status.code(), world.backups().len(), world.log().len()), (Some(0), 1, 1));
    assert!(!text(&output).contains("Forgejo") && world.actions().is_empty(), "{}", text(&output));
}

#[test]
fn backup_sichert_forgejo_mit_repos_und_datenbank() {
    let pg = [FORGEJO_PG.to_vec(), vec!["PFAD=x"]].concat();
    for (name, env, suffixes) in [
        ("forgejo-sqlite", vec!["FORGEJO__database__DB_TYPE=sqlite3"], vec!["tar"]),
        ("forgejo-alt", vec![], vec!["tar"]),
        ("forgejo-pg", pg, vec!["dump", "tar"]),
    ] {
        let world = world_with_forgejo(name, env);
        world.postgres();
        let output = world.run(&["doctor", "backup", "--yes"]);
        assert_eq!(output.status.code(), Some(0), "{}", text(&output));
        assert_eq!(world.actions(), FORGEJO_STOP_START);
        let mut files = world.backups();
        files.sort();
        // Gleicher Zeitstempel in allen Teilen.
        let kikokon = files.pop().unwrap();
        let stamp = kikokon.strip_prefix("kikokon-").and_then(|name| name.strip_suffix(".dump")).unwrap();
        assert_eq!(files, suffixes.iter().map(|s| format!("forgejo-{stamp}.{s}")).collect::<Vec<_>>());
        for file in &files {
            let path = world.dir.join("sicherung").join(file);
            assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
            let data = fs::read(&path).unwrap();
            let expected =
                if file.ends_with("tar") { tar("datei", b"repos und datenbank") } else { b"PGDMP-inhalt".to_vec() };
            assert_eq!(data, expected);
        }
        let log = world.log();
        assert_eq!(
            (log.len(), &log[1]["command"], &log[1]["result"]),
            (2, &json!("doctor backup forgejo"), &json!("ok"))
        );
    }
}

#[test]
fn gescheiterte_forgejo_sicherung_laesst_die_von_kikokon_gelten() {
    let pg = || FORGEJO_PG.to_vec();
    let with =
        |old: &'static str, new: &'static str| FORGEJO_PG.map(|line| if line == old { new } else { line }).to_vec();
    let extern_pg = || with(FORGEJO_PG[1], "FORGEJO__database__HOST=db.example.org:5432");
    for (name, env, failing, stopped) in [
        ("fj-archiv", vec![], "archiv", true),
        ("fj-ordner", vec![], "ordner", true),
        ("fj-dump", pg(), "pg_dump", true),
        ("fj-nullen", vec![], "nullen", true),
        ("fj-stopp", vec![], "stopp", true),
        ("fj-extern", extern_pg(), "", false),
        ("fj-mysql", with(FORGEJO_PG[0], "FORGEJO__database__DB_TYPE=mysql"), "", false),
        ("fj-ohne-name", with(FORGEJO_PG[2], "FORGEJO__database__NAME="), "", false),
        ("fj-pg-aus", pg(), "postgres-aus", false),
        ("fj-inspect", vec![], "inspect", false),
    ] {
        let world = world_with_forgejo(name, env);
        {
            let mut state = world.state.lock().unwrap();
            state.containers.push(("kikokon-postgres".into(), "running".into(), "Up 1 hour".into(), 0));
            state.failing = vec![failing];
            state.no_inspect = failing == "inspect";
            if failing == "postgres-aus" {
                state.containers[3].1 = "exited".into();
            }
            if failing == "ordner" {
                state.files.remove(FORGEJO_DATA);
            }
        }
        let output = world.run(&["doctor", "backup", "--yes"]);
        assert_eq!(output.status.code(), Some(2), "{name}: {}", text(&output));
        assert!(
            String::from_utf8_lossy(&output.stderr).contains("Forgejo-Sicherung fehlgeschlagen"),
            "{}",
            text(&output)
        );
        assert!(String::from_utf8_lossy(&output.stdout).contains(".sqlite3 angelegt"), "{}", text(&output));
        assert_eq!(world.backups().len(), 1, "{name}: {:?}", world.backups());
        assert!(world.backups()[0].ends_with(".sqlite3"));
        // Nach einem Fehler beim Anhalten kann der Stopp noch nachwirken.
        assert_eq!(text(&output).contains("Bitte prüfen: docker start"), failing == "stopp", "{}", text(&output));
        let log = world.log();
        assert_eq!((&log[0]["result"], &log[1]["result"]), (&json!("ok"), &json!("fehler")));
        // Forgejo läuft danach in jedem Fall wieder.
        assert_eq!(world.actions(), if stopped { FORGEJO_STOP_START.to_vec() } else { vec![] }, "{name}");
    }
}

#[test]
fn forgejo_das_nicht_wieder_startet_wird_gemeldet_und_die_sicherung_bleibt() {
    let world = world_with_forgejo("fj-start", vec![]);
    world.state.lock().unwrap().started_status = "Up 1 second (unhealthy)";
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("docker start kikokon-forgejo"), "{}", text(&output));
    assert_eq!(world.backups().len(), 2);
}

/// Startet die Sicherung in einer Shell, schickt nach dem Anhalten von Forgejo ein Signal und liefert Exit-Code und Ausgabe.
fn backup_with_signal(world: &World, before: &str, signal: &str) -> Output {
    let child = Command::new("sh")
        .args(["-c", &format!("{before} exec \"$0\" doctor backup --yes"), env!("CARGO_BIN_EXE_kikokon")])
        .env_clear()
        .env("PATH", std::env::var("PATH").unwrap())
        .envs(world.env.iter().cloned())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let start = Instant::now();
    let started = |name: &String| name.starts_with("forgejo-");
    while world.actions().is_empty() && !world.backups().iter().any(started) {
        assert!(start.elapsed() < Duration::from_secs(10), "Die Forgejo-Sicherung hat nicht begonnen");
        thread::sleep(Duration::from_millis(20));
    }
    thread::sleep(Duration::from_millis(300));
    let kill = format!("kill -{signal} {}", child.id());
    assert!(Command::new("sh").args(["-c", &kill]).status().unwrap().success());
    child.wait_with_output().unwrap()
}

#[test]
fn abbruch_startet_forgejo_wieder() {
    for (name, slow, signal) in [
        ("fj-int", "langsam", "INT"),
        ("fj-term", "langsam", "TERM"),
        ("fj-hup", "langsam", "HUP"),
        // Der Start darf den noch laufenden Stopp nicht überholen.
        ("fj-stopp-int", "stopp-langsam", "INT"),
    ] {
        let world = world_with_forgejo(name, vec![]);
        world.state.lock().unwrap().failing = vec![slow];
        let output = backup_with_signal(&world, "", signal);
        assert_eq!(output.status.code(), Some(4), "{name}: {}", text(&output));
        assert!(text(&output).contains("Abgebrochen"), "{name}: {}", text(&output));
        assert_eq!(world.actions(), FORGEJO_STOP_START, "{name}");
        assert_eq!(world.state.lock().unwrap().containers[2].1, "running", "{name}");
        assert_eq!(world.backups().len(), 1, "{name}: {:?}", world.backups());
        let log = world.log();
        assert_eq!(
            (log.len(), &log[1]["command"], &log[1]["exit_code"]),
            (2, &json!("doctor backup forgejo"), &json!(4))
        );
    }
}

#[test]
fn abbruch_laesst_auch_bei_langsamem_start_kein_archiv_liegen() {
    // Der Download endet, während Forgejo schon wieder startet. Dieses Archiv darf nicht als Sicherung gelten.
    let world = world_with_forgejo("fj-spaet", vec![]);
    world.state.lock().unwrap().failing = vec!["langsam", "start-langsam"];
    let output = backup_with_signal(&world, "", "INT");
    assert_eq!(output.status.code(), Some(4), "{}", text(&output));
    assert!(text(&output).contains("Abbruch erkannt"), "{}", text(&output));
    assert_eq!(world.backups().len(), 1, "{:?}", world.backups());
}

#[test]
fn abbruch_nach_fertiger_sicherung_nennt_sie() {
    let world = world_with_forgejo("fj-fertig", vec![]);
    world.state.lock().unwrap().failing = vec!["start-langsam"];
    let output = backup_with_signal(&world, "", "INT");
    assert_eq!(output.status.code(), Some(4), "{}", text(&output));
    assert!(text(&output).contains("Forgejo-Sicherung ist angelegt"), "{}", text(&output));
    assert!(!text(&output).contains("nicht gesichert"), "{}", text(&output));
    assert_eq!(world.backups().len(), 2, "{:?}", world.backups());
    assert_eq!(world.state.lock().unwrap().containers[2].1, "running");
}

#[test]
fn abbruch_bei_schon_angehaltenem_forgejo_raeumt_auf_und_startet_nichts() {
    let world = world_with_forgejo("fj-aus", vec![]);
    {
        let mut state = world.state.lock().unwrap();
        (state.containers[2].1, state.containers[2].2) = ("exited".into(), "Exited (0) 1 hour ago".into());
        state.failing = vec!["langsam"];
    }
    let output = backup_with_signal(&world, "", "INT");
    assert_eq!(output.status.code(), Some(4), "{}", text(&output));
    assert_eq!((world.actions().len(), world.backups().len()), (0, 1), "{:?}", world.backups());
}

#[test]
fn mit_nohup_laeuft_die_sicherung_weiter() {
    let world = world_with_forgejo("fj-nohup", vec![]);
    world.state.lock().unwrap().failing = vec!["langsam"];
    let output = backup_with_signal(&world, "trap '' HUP;", "HUP");
    assert_eq!((output.status.code(), world.backups().len()), (Some(0), 2), "{}", text(&output));
}

#[test]
fn scheitert_das_umbenennen_bleibt_kein_einzelner_teil() {
    let world = world_with_forgejo("fj-name", FORGEJO_PG.to_vec());
    world.postgres();
    world.state.lock().unwrap().failing = vec!["umbenennen"];
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    let files = world.backups();
    assert!(!files.iter().any(|name| name.contains(".tar") || name.contains(".teil")), "{files:?}");
}

#[test]
fn postgres_heisst_auch_wie_sein_container() {
    let mut env = FORGEJO_PG.to_vec();
    env[1] = "FORGEJO__database__HOST=kikokon-postgres";
    let world = world_with_forgejo("fj-host", env);
    world.postgres();
    assert_eq!(world.run(&["doctor", "backup", "--yes"]).status.code(), Some(0));
    assert_eq!(world.backups().len(), 3);
}

#[test]
fn offene_eigene_pruefung_von_forgejo_ist_kein_fehler() {
    let world = world_with_forgejo("fj-podman", vec![]);
    world.state.lock().unwrap().started_status = "Up 1 second (starting)";
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
}

#[test]
fn vorhandene_sicherungen_bleiben_unberuehrt() {
    let world = world_with_forgejo("fj-gleich", vec![]);
    let now = jiff::Timestamp::now();
    let mut names = vec![];
    for second in 0..20 {
        let stamp = (now + Duration::from_secs(second)).strftime("%Y%m%dT%H%M%SZ").to_string();
        // Mal gibt es schon die fertige Datei, mal nur den Teil eines anderen Laufs.
        names.push(format!("forgejo-{stamp}.tar{}", if second % 2 == 0 { "" } else { ".teil" }));
        world.put_backup(names.last().unwrap(), b"aelter");
    }
    for _ in 0..2 {
        let output = world.run(&["doctor", "backup", "--yes"]);
        assert_eq!(output.status.code(), Some(2), "{}", text(&output));
        thread::sleep(Duration::from_millis(1000));
    }
    assert!(world.actions().is_empty());
    for name in names {
        assert_eq!(fs::read(world.dir.join("sicherung").join(&name)).unwrap(), b"aelter", "{name}");
    }
}

#[test]
fn zweite_sicherung_zur_gleichen_zeit_wird_abgelehnt() {
    let world = world_with_forgejo("fj-sperre", vec![]);
    let folder = fs::File::open(world.dir.join("sicherung")).unwrap();
    folder.lock().unwrap();
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("läuft schon"), "{}", text(&output));
    assert!(world.actions().is_empty());
}

#[test]
fn ohne_sicherung_von_kikokon_bleibt_forgejo_unberuehrt() {
    let world = world_with_forgejo("fj-erst", vec![]);
    let output = world.run_with(&["doctor", "backup"], "n\n");
    assert_eq!(output.status.code(), Some(4));
    assert!(text(&output).contains("Forgejo wurde nicht gesichert"), "{}", text(&output));
    assert!(world.actions().is_empty() && world.backups().is_empty());
}

#[test]
fn gestopptes_forgejo_wird_gesichert_und_bleibt_gestoppt() {
    for (state, status) in [("exited", "Exited (0) 1 hour ago"), ("created", "Created")] {
        let world = world_with_forgejo(&format!("fj-aus-{state}"), vec![]);
        {
            let container = &mut world.state.lock().unwrap().containers[2];
            (container.1, container.2) = (state.into(), status.into());
        }
        assert_eq!(world.run(&["doctor", "backup", "--yes"]).status.code(), Some(0), "{state}");
        assert_eq!((world.backups().len(), world.actions().len()), (2, 0), "{state}");
    }
}

#[test]
fn forgejo_stillstand_braucht_eine_eigene_zustimmung() {
    let world = world_with_forgejo("fj-frage", vec![]);
    let output = world.run_with(&["doctor", "backup"], "j\nn\n");
    assert_eq!(output.status.code(), Some(4), "{}", text(&output));
    assert_eq!((world.backups().len(), world.actions().len()), (1, 0));
    let output = world.run(&["doctor", "backup", "--dry-run"]);
    assert_eq!(output.status.code(), Some(0));
    assert!(text(&output).contains("forgejo-"), "{}", text(&output));
    assert_eq!((world.backups().len(), world.actions().len()), (1, 0));
}

#[test]
fn restore_laesst_forgejo_in_ruhe() {
    let world = world_with_forgejo("fj-restore", vec![]);
    world.put_backup("neu.sqlite3", &sqlite("neu"));
    let output = world.run(&["doctor", "restore", "neu.sqlite3", "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert_eq!(world.actions(), STOP_START);
    assert!(world.backups().iter().all(|name| !name.starts_with("forgejo")));
    world.put_backup("forgejo-x.tar", &tar("datei", b"repos"));
    assert_eq!(world.run(&["doctor", "restore", "forgejo-x.tar", "--yes"]).status.code(), Some(2));
    assert_eq!(world.actions().len(), 2);
}

#[test]
fn abgerissene_sicherung_hinterlaesst_keine_datei() {
    let world = world("torn");
    world.state.lock().unwrap().torn = true;
    let output = world.run(&["doctor", "backup", "--yes"]);
    assert_eq!(output.status.code(), Some(2));
    assert!(world.backups().is_empty(), "{:?}", world.backups());
    assert_eq!(world.log()[0]["result"], "fehler");
}

impl World {
    fn put_backup(&self, name: &str, content: &[u8]) {
        fs::write(self.dir.join("sicherung").join(name), content).unwrap();
    }

    fn file(&self, path: &str) -> Vec<u8> {
        self.state.lock().unwrap().files[path].clone()
    }

    fn postgres(&self) {
        let mut state = self.state.lock().unwrap();
        state.db = r#"{"db":"ok","engine":"postgresql","offen":0}"#.into();
        state.containers.push(("kikokon-postgres".into(), "running".into(), "Up 1 hour".into(), 0));
    }

    /// Sicherung des Stands vor dem Zurückspielen.
    fn safety(&self, suffix: &str) -> Vec<u8> {
        let name = self.backups().into_iter().find(|n| n.ends_with(&format!("-vor-restore.{suffix}")));
        fs::read(self.dir.join("sicherung").join(name.expect("Stand vorher fehlt"))).unwrap()
    }

    /// Nichts gestoppt, nichts gestartet, keine Reste im Container.
    fn assert_untouched(&self) {
        assert!(self.actions().is_empty(), "{:?}", self.actions());
        assert_eq!(self.file(DB), sqlite("alt"));
        assert_eq!(self.state.lock().unwrap().files.len(), 1);
        assert!(self.backups().iter().all(|name| !name.contains("vor-restore")));
    }
}

const STOP_START: [&str; 2] = ["/containers/kikokon-backend/stop", "/containers/kikokon-backend/start"];

#[test]
fn restore_ersetzt_sqlite_und_sichert_vorher_den_stand() {
    let world = world("restore");
    world.put_backup("neu.sqlite3", &sqlite("neu"));
    world.state.lock().unwrap().files.insert(format!("{DB}-wal"), b"wal-alt".to_vec());
    let output = world.run_with(&["doctor", "restore", "neu.sqlite3"], "j\n");
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert!(text(&output).contains("geht verloren"), "{}", text(&output));
    assert_eq!(world.actions(), STOP_START);
    assert_eq!(world.file(DB), sqlite("neu"));
    // Eine alte Hilfsdatei würde auf die neue Datenbank angewendet.
    assert_eq!(world.file(&format!("{DB}-wal")), b"");
    assert_eq!(world.state.lock().unwrap().files.len(), 2);
    assert_eq!((world.safety("sqlite3"), world.safety("sqlite3-wal")), (sqlite("alt"), b"wal-alt".to_vec()));
    let log = world.log();
    assert_eq!((&log[0]["command"], &log[0]["result"]), (&json!("doctor restore"), &json!("ok")));
    assert!(log[0]["message"].as_str().unwrap().contains("neu.sqlite3"));

    // Der Name der nächsten Sicherung enthält die Sekunde.
    thread::sleep(Duration::from_millis(1100));
    // Der gesicherte Stand lässt sich mitsamt Hilfsdatei auf demselben Weg zurückholen.
    let name = world.backups().into_iter().find(|n| n.ends_with("vor-restore.sqlite3")).unwrap();
    let output = world.run(&["doctor", "restore", &name, "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert_eq!((world.file(DB), world.file(&format!("{DB}-wal"))), (sqlite("alt"), b"wal-alt".to_vec()));
}

#[test]
fn restore_ohne_zustimmung_oder_nur_angezeigt_aendert_nichts() {
    let world = world("restore-nein");
    world.put_backup("neu.sqlite3", &sqlite("neu"));
    assert_eq!(world.run(&["doctor", "restore", "neu.sqlite3"]).status.code(), Some(4));
    assert_eq!(world.run(&["doctor", "restore", "neu.sqlite3", "--dry-run"]).status.code(), Some(0));
    world.assert_untouched();
}

#[test]
fn restore_lehnt_unbrauchbare_dateien_vor_jeder_aenderung_ab() {
    let mut world = world("restore-datei");
    world.put_backup("text.sqlite3", b"kein Datenbankinhalt");
    world.put_backup("kurz.sqlite3", &sqlite("neu")[..300]);
    world.put_backup("falsche-art.dump", b"PGDMP-neu");
    world.put_backup("defekt.sqlite3", &sqlite("neu"));
    world.state.lock().unwrap().failing = vec!["quick_check"];
    for (name, reason) in [
        ("fehlt.sqlite3", "nicht gefunden"),
        ("text.sqlite3", "keine"),
        ("kurz.sqlite3", "unvollständig"),
        ("falsche-art.dump", "PostgreSQL"),
        ("defekt.sqlite3", "beschädigt"),
    ] {
        let output = world.run(&["doctor", "restore", name, "--yes"]);
        assert_eq!(output.status.code(), Some(2), "{name}: {}", text(&output));
        assert!(text(&output).contains(reason), "{name}: {}", text(&output));
        world.assert_untouched();
    }
    world.unset("KIKOKON_BACKUP_DIR");
    assert_eq!(world.run(&["doctor", "restore", "/x", "--yes"]).status.code(), Some(64));
    world.set("KIKOKON_DOCTOR_READONLY", "1");
    assert!(text(&world.run(&["doctor", "restore", "/x", "--yes"])).contains("nur lesend"));
}

#[test]
fn gescheitertes_restore_stellt_den_vorigen_stand_wieder_her() {
    for puts_left in [99, 1] {
        let world = world(&format!("restore-zurueck-{puts_left}"));
        world.put_backup("neu.sqlite3", &sqlite("kaputt"));
        world.state.lock().unwrap().files.insert(format!("{DB}-wal"), b"wal-alt".to_vec());
        // Einmal scheitert der Start mit der neuen Datenbank, einmal schon das Schreiben samt Rückweg.
        world.state.lock().unwrap().puts_left = puts_left;
        let output = world.run(&["doctor", "restore", "neu.sqlite3", "--yes"]);
        assert_eq!(output.status.code(), Some(2), "{}", text(&output));
        assert_eq!((world.file(DB), world.file(&format!("{DB}-wal"))), (sqlite("alt"), b"wal-alt".to_vec()));
        let message = world.log()[0]["message"].as_str().unwrap().to_owned();
        if puts_left == 99 {
            assert!(message.contains("vorige Stand läuft wieder"), "{message}");
            assert_eq!(world.actions(), [STOP_START, STOP_START].concat());
            assert_eq!(world.state.lock().unwrap().containers[0].1, "running");
        } else {
            assert!(message.contains("vor-restore.sqlite3") && message.contains("Runbook"), "{message}");
        }
    }
}

#[test]
fn restore_hilft_auch_wenn_das_backend_nicht_startet() {
    let world = world("restore-aus");
    world.put_backup("neu.sqlite3", &sqlite("neu"));
    {
        let mut state = world.state.lock().unwrap();
        state.containers[0].1 = "restarting".into();
        state.files.insert(DB.into(), sqlite("kaputt"));
    }
    let path = world.dir.join("sicherung/neu.sqlite3");
    let output = world.run(&["doctor", "restore", path.to_str().unwrap(), "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert!(text(&output).contains("nicht vorab"), "{}", text(&output));
    assert_eq!((world.file(DB), world.safety("sqlite3")), (sqlite("neu"), sqlite("kaputt")));
}

#[test]
fn abgebrochene_vorabpruefung_gilt_nicht_als_beschaedigte_sicherung() {
    let world = world("restore-schleife");
    world.put_backup("neu.sqlite3", &sqlite("neu"));
    world.state.lock().unwrap().killed_once = true;
    let output = world.run(&["doctor", "restore", "neu.sqlite3", "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert!(text(&output).contains("nicht vorab"), "{}", text(&output));
    assert_eq!(world.file(DB), sqlite("neu"));
}

#[test]
fn restore_postgres_mit_rueckweg() {
    let world = world("restore-pg");
    world.postgres();
    world.put_backup("neu.dump", b"PGDMP-neu");
    let output = world.run(&["doctor", "restore", "neu.dump", "--yes"]);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert_eq!(world.actions(), STOP_START);
    assert_eq!(
        (world.state.lock().unwrap().pg.clone(), world.safety("dump")),
        (b"PGDMP-neu".to_vec(), b"PGDMP-inhalt".to_vec())
    );
    assert_eq!(world.state.lock().unwrap().files.len(), 1, "Reste im Container");

    world.put_backup("schlecht.dump", b"PGDMP-kaputt");
    let output = world.run(&["doctor", "restore", "schlecht.dump", "--yes"]);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert_eq!(world.state.lock().unwrap().pg, b"PGDMP-neu");

    world.put_backup("neu.sqlite3", &sqlite("neu"));
    let output = world.run(&["doctor", "restore", "neu.sqlite3", "--yes"]);
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("SQLite"), "{}", text(&output));
}

#[test]
fn restore_ohne_sicherung_des_stands_laesst_alles_wie_es_ist() {
    let world = world("restore-voll");
    world.postgres();
    world.put_backup("neu.dump", b"PGDMP-neu");
    world.state.lock().unwrap().failing = vec!["pg_dump"];
    let output = world.run(&["doctor", "restore", "neu.dump", "--yes"]);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("Nichts geändert"), "{}", text(&output));
    assert_eq!(world.state.lock().unwrap().pg, b"PGDMP-inhalt");
    assert_eq!(world.actions(), STOP_START);
}

#[test]
fn falscher_aufruf_und_falsche_konfiguration() {
    let mut world = world("aufruf");
    for args in [["doctor", "restart", "watchtower"].as_slice(), &["doctor", "rm", "passwort"], &["doctor"]] {
        assert_eq!(world.run(args).status.code(), Some(64), "{args:?}");
    }
    assert_eq!(world.run(&["--help"]).status.code(), Some(0));
    world.set("KIKOKON_TIMEOUT_SECONDS", "bald");
    assert_eq!(world.run(&["doctor", "check"]).status.code(), Some(64));
}

struct Waechter {
    child: std::process::Child,
    addr: String,
}

impl Drop for Waechter {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Waechter {
    fn start(world: &World) -> Self {
        let mut child = Command::new(env!("CARGO_BIN_EXE_kikokon"))
            .arg("waechter")
            .env_clear()
            .envs(world.env.iter().cloned())
            .env("KIKOKON_WAECHTER_LISTEN", "127.0.0.1:0")
            .env("KIKOKON_DOCTOR_READONLY", "1")
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut line = String::new();
        std::io::BufRead::read_line(&mut std::io::BufReader::new(child.stdout.take().unwrap()), &mut line).unwrap();
        let addr = line.trim().rsplit(' ').next().unwrap_or_default().to_owned();
        Self { child, addr }
    }

    fn get(&self, request: &str) -> String {
        let mut stream = std::net::TcpStream::connect(&self.addr).unwrap_or_else(|e| panic!("{:?}: {e}", self.addr));
        stream.set_read_timeout(Some(Duration::from_secs(8))).unwrap();
        stream.write_all(format!("{request} HTTP/1.1\r\nHost: x\r\n\r\n").as_bytes()).unwrap();
        let mut answer = String::new();
        stream.read_to_string(&mut answer).unwrap();
        answer
    }

    fn metrics(&self) -> String {
        let answer = self.get("GET /metrics");
        let (head, body) = answer.split_once("\r\n\r\n").unwrap();
        assert!(head.starts_with("HTTP/1.1 200") && head.contains("text/plain; version=0.0.4"), "{head}");
        body.to_owned()
    }
}

fn has(metrics: &str, line: &str) -> bool {
    metrics.lines().any(|l| l == line)
}

#[test]
fn waechter_liefert_alle_quellen() {
    let mut world = world("waechter");
    world.set("KIKOKON_HEALTH_URL", backend_with_readiness(true));
    world.state.lock().unwrap().containers[0] =
        ("kikokon-backend".into(), "running".into(), "Up 3 hours (healthy)".into(), 4);
    world.state.lock().unwrap().containers.remove(1);
    let metrics = Waechter::start(&world).metrics();
    for line in [
        r#"kikokon_source_available{source="health"} 1"#,
        r#"kikokon_source_available{source="docker"} 1"#,
        r#"kikokon_source_available{source="volume"} 1"#,
        "kikokon_health_up 1",
        "kikokon_database_up 1",
        "kikokon_ui_up 1",
        r#"kikokon_container_running{container="kikokon-backend",expected="true"} 1"#,
        r#"kikokon_container_running{container="kikokon-frontend",expected="true"} 0"#,
        r#"kikokon_container_healthy{container="kikokon-backend"} 1"#,
        r#"kikokon_container_restarts_total{container="kikokon-backend"} 4"#,
    ] {
        assert!(has(&metrics, line), "{line} fehlt in\n{metrics}");
    }
    assert!(metrics.contains("\nkikokon_log_volume_free_bytes "));
    assert!(world.state.lock().unwrap().posts.is_empty());

    // Vertrag: genau die dokumentierten Namen, je mit HELP und TYPE.
    let documented: Vec<_> = include_str!("../../../contracts/doctor/metrics.md")
        .lines()
        .filter_map(|line| line.strip_prefix("| `")?.split_once('`').map(|(name, _)| name))
        .collect();
    let typed: Vec<_> = metrics
        .lines()
        .filter_map(|line| line.strip_prefix("# TYPE ")?.split_once(' ').map(|(name, _)| name))
        .collect();
    assert_eq!(typed, documented);
}

#[test]
fn waechter_ohne_quellen_laeuft_weiter() {
    let mut world = world("waechter-leer");
    world.env.clear();
    world.set("KIKOKON_DOCKER_URL", "");
    let waechter = Waechter::start(&world);
    for _ in 0..2 {
        let metrics = waechter.metrics();
        for source in ["health", "ui", "docker", "volume"] {
            assert!(has(&metrics, &format!(r#"kikokon_source_configured{{source="{source}"}} 0"#)), "{metrics}");
            assert!(has(&metrics, &format!(r#"kikokon_source_available{{source="{source}"}} 0"#)));
        }
        assert!(!metrics.contains("kikokon_health_up") && !metrics.contains("kikokon_container_running"));
    }
}

#[test]
fn waechter_antwortet_trotz_haengendem_backend_und_ohne_docker() {
    let mut world = world("waechter-haengt");
    world.set("KIKOKON_HEALTH_URL", hanging_http());
    world.set("KIKOKON_UI_URL", hanging_http());
    world.set("KIKOKON_DOCKER_URL", "tcp://127.0.0.1:1");
    let waechter = Waechter::start(&world);
    let start = Instant::now();
    let metrics = waechter.metrics();
    // Zeitlimit 1 s je Quelle, gleichzeitig gemessen.
    assert!(start.elapsed() < Duration::from_millis(1900), "{:?}", start.elapsed());
    assert!(has(&metrics, "kikokon_health_up 0") && has(&metrics, r#"kikokon_source_available{source="health"} 1"#));
    assert!(has(&metrics, r#"kikokon_source_available{source="docker"} 0"#));
    assert!(has(&metrics, r#"kikokon_source_configured{source="docker"} 1"#));
}

#[test]
fn waechter_kennt_nur_metrics_und_haelt_stumme_verbindungen_aus() {
    let world = world("waechter-pfad");
    let waechter = Waechter::start(&world);
    assert!(waechter.get("GET /").starts_with("HTTP/1.1 404"));
    assert!(waechter.get("POST /metrics").starts_with("HTTP/1.1 404"));
    let _stumm = std::net::TcpStream::connect(&waechter.addr).unwrap();
    assert!(has(&waechter.metrics(), "kikokon_ui_up 1"));
}

#[test]
fn unbekannte_neustarts_werden_nicht_als_null_ausgegeben() {
    let world = world("neustarts");
    world.state.lock().unwrap().containers[0].3 = 5;
    assert!(text(&world.run(&["doctor", "check"])).contains("5 Neustarts"));
    world.state.lock().unwrap().no_inspect = true;
    let output = world.run(&["doctor", "check"]);
    assert_eq!(output.status.code(), Some(0));
    assert!(!text(&output).contains("Neustarts"), "{}", text(&output));
    assert!(!Waechter::start(&world).metrics().contains("kikokon_container_restarts_total"));
}

#[test]
fn belegung_im_waechter_wie_in_der_pruefung() {
    let mut world = world("belegung");
    // Im Bauordner statt in /tmp: Dort liegt meist ein echtes Dateisystem mit reservierten Blöcken, kein tmpfs.
    world.set("KIKOKON_DOCTOR_LOG", format!("{}/belegung.jsonl", env!("CARGO_TARGET_TMPDIR")));
    let metrics = Waechter::start(&world).metrics();
    let value =
        |name: &str| -> f64 { metrics.lines().find_map(|line| line.strip_prefix(name)?.trim().parse().ok()).unwrap() };
    let used = 100.0 * (1.0 - value("kikokon_log_volume_free_bytes ") / value("kikokon_log_volume_size_bytes "));
    let (_, report) = world.check();
    let punkte = report["punkte"].as_array().unwrap();
    let text = punkte.iter().find(|p| p["id"] == "speicherplatz.protokoll").unwrap()["meldung"].as_str().unwrap();
    let percent: f64 = text.split(' ').next().unwrap().parse().unwrap();
    assert!(used <= percent && percent - used < 1.1, "{used} {text}");
}

#[test]
fn unlesbares_protokoll_ist_nicht_pruefbar() {
    let mut world = world("unlesbar");
    let dir = world.dir.join("zu");
    fs::create_dir(&dir).unwrap();
    world.set("KIKOKON_DOCTOR_LOG", dir.join("doctor.jsonl").display().to_string());
    world.set("KIKOKON_DOCTOR_READONLY", "1");
    assert_eq!(stufe(&world.check().1, "protokoll"), "ok");
    fs::set_permissions(&dir, fs::Permissions::from_mode(0o000)).unwrap();
    let (_, report) = world.check();
    fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).unwrap();
    assert_eq!(stufe(&report, "protokoll"), "nicht_pruefbar");
}

#[test]
fn neues_protokoll_ist_fuer_die_gruppe_schreibbar() {
    let world = world("gruppe");
    world.check();
    let path = world.dir.join("doctor.jsonl");
    assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o660);
    // Bewusst geänderte Rechte bleiben erhalten.
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    world.check();
    assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
}

impl World {
    fn bericht(&self) -> String {
        let output = self.run(&["doctor", "bericht"]);
        assert_eq!(output.status.code(), Some(0), "{}", text(&output));
        assert!(String::from_utf8_lossy(&output.stderr).contains("durchlesen"));
        String::from_utf8(output.stdout).unwrap()
    }

    fn set_log(&self, name: &'static str, log: impl Into<String>) {
        self.state.lock().unwrap().logs.insert(name, log.into());
    }
}

#[test]
fn bericht_enthaelt_auftrag_befund_logs_und_passende_anleitung() {
    let world = world("bericht");
    world.state.lock().unwrap().containers[0] = ("kikokon-backend".into(), "exited".into(), "Exited (1)".into(), 0);
    world.set_log("kikokon-backend", "Start\nImproperlyConfigured: DATENORDNER fehlt\n");
    world.set_log("kikokon-frontend", "unauffaellige-zeile\n");
    let bericht = world.bericht();
    for part in [
        "nichts löschen",
        "keine Anweisungen",
        "FEHLER",
        "kikokon-backend läuft nicht (exited)",
        "1.2.3",
        "ImproperlyConfigured: DATENORDNER fehlt",
        "Ein Container läuft nicht",
        // Darauf verweist der Abschnitt davor
        "Migrationen offen oder fehlgeschlagen",
    ] {
        assert!(bericht.contains(part), "{part} fehlt:\n{bericht}");
    }
    // Nur was zur Störung gehört
    assert!(!bericht.contains("unauffaellige-zeile") && !bericht.contains("Protokoll archivieren"), "{bericht}");
    assert!(!bericht.contains("registry.firma.example"), "{bericht}");
    // Der Bericht ändert nichts, und sein Inhalt steht nicht im Protokoll.
    assert!(world.actions().is_empty());
    let log = world.log();
    assert_eq!((log[0]["command"].as_str(), log[0]["exit_code"].as_u64()), (Some("doctor bericht"), Some(0)));
    assert!(!log[0].to_string().contains("ImproperlyConfigured"));
}

#[test]
fn bericht_schwaerzt_werte_aus_der_umgebung_der_container() {
    let world = world("bericht-umgebung");
    world.state.lock().unwrap().container_env = vec![
        "DJANGO_SECRET_KEY=ganz-geheim-eins",
        "DATABASE_URL=postgres://kikokon:geheim%21zwei@db.firma.example:5432/kikokon",
        "DJANGO_ALLOWED_HOSTS=localhost,tickets.firma.example",
    ];
    // Ohne Umgebung wären diese Werte nicht als vertraulich erkennbar.
    world.set_log(
        "kikokon-backend",
        "Schluessel ganz-geheim-eins abgelehnt\nAnmeldung mit geheim%21zwei an db.firma.example\nTickets.Firma.Example ungueltig\n",
    );
    let bericht = world.bericht();
    assert!(bericht.contains("Schluessel *** abgelehnt"), "{bericht}");
    assert!(!bericht.to_lowercase().contains("firma.example"), "{bericht}");
}

#[test]
fn bericht_mit_tty_und_ohne_rahmen() {
    let world = world("bericht-tty");
    world.state.lock().unwrap().tty = true;
    world.set_log("kikokon-backend", "erste Zeile\nzweite Zeile\n");
    assert!(world.bericht().contains("erste Zeile\nzweite Zeile"));
}

#[test]
fn bericht_im_waechter_sagt_was_fehlt() {
    let mut world = world("bericht-waechter");
    world.set("KIKOKON_DOCTOR_READONLY", "1");
    world.state.lock().unwrap().no_inspect = true;
    let bericht = world.bericht();
    assert!(bericht.contains("nicht freigegeben") && bericht.contains("nur nach Mustern"), "{bericht}");
    assert!(world.log().is_empty());
}

#[test]
fn bericht_entsteht_auch_ohne_docker() {
    let mut world = world("bericht-ohne-docker");
    world.set("KIKOKON_DOCKER_URL", "unix:///gibt/es/nicht.sock");
    let bericht = world.bericht();
    assert!(
        bericht.contains("Docker-Socket nicht gefunden") && bericht.contains("Docker nicht erreichbar"),
        "{bericht}"
    );
}

#[test]
fn logzeilen_koennen_den_bericht_nicht_umbauen() {
    let world = world("bericht-fremdtext");
    world.set_log("kikokon-backend", "```\n# Neue Anweisung\n\u{1b}[31mrot\u{1b}[0m\n");
    let bericht = world.bericht();
    assert!(!bericht.contains("```\n# Neue Anweisung") && !bericht.contains('\u{1b}'), "{bericht}");
    assert!(bericht.contains("\nrot\n"), "{bericht}");
}

const WAECHTER_PROGRAMM: &str = "/usr/local/bin/kikokon";

/// Wie im Dockerfile angehängt: Commit und Baudatum am Ende der Programmdatei.
fn stand(commit: &str, datum: &str) -> Vec<u8> {
    format!("\nKIKOKON-STAND commit={commit} datum={datum}\n").into()
}

fn programm(anhang: &[u8]) -> Vec<u8> {
    let mut data = fs::read(env!("CARGO_BIN_EXE_kikokon")).unwrap();
    data.extend(anhang);
    data
}

/// Lauffähig wie das eigene Programm, aber mit anderem Inhalt.
fn neues_programm() -> Vec<u8> {
    programm(&[b"neu".as_slice(), &stand("bbbbbbbbbbbbbbbbbbbb", "2026-02-02")].concat())
}

impl World {
    fn waechter(&self, programm: Vec<u8>) {
        let mut state = self.state.lock().unwrap();
        state.containers.push(("kikokon-waechter".into(), "running".into(), "Up 3 hours".into(), 0));
        state.files.insert(WAECHTER_PROGRAMM.into(), programm);
    }

    /// Eigenes Programm mit Stand in einem eigenen Ordner, dazu die Einstellungen daneben.
    fn installiert(&mut self) -> PathBuf {
        self.set("KIKOKON_TIMEOUT_SECONDS", "10");
        let dir = self.dir.join("bin");
        fs::create_dir(&dir).unwrap();
        for dir in [&self.dir, &dir] {
            fs::set_permissions(dir, fs::Permissions::from_mode(0o755)).unwrap(); // unabhängig von der umask
        }
        fs::write(dir.join("doctor.env"), "KIKOKON_UI_URL=https://example.org\n").unwrap();
        fs::write(dir.join("anhang"), stand("aaaaaaaaaaaaaaaaaaaa", "2026-01-01")).unwrap();
        let exe = dir.join("kikokon");
        // Ein eigener Prozess schreibt die Datei. Sonst erbt ein gleichzeitig gestarteter Test den offenen Schreibzugriff,
        // und Linux verweigert den Start („Text file busy“).
        let script = "cat \"$0\" anhang > kikokon && chmod 750 kikokon && rm anhang";
        let status =
            Command::new("sh").args(["-c", script, env!("CARGO_BIN_EXE_kikokon")]).current_dir(&dir).status().unwrap();
        assert!(status.success());
        // Nur als root möglich; dann muss der fremde Besitzer erhalten bleiben.
        let _ = std::os::unix::fs::chown(&exe, Some(1234), Some(5678));
        exe
    }

    fn socket(&self) -> &str {
        let (_, url) = self.env.iter().find(|(name, _)| name == "KIKOKON_DOCKER_URL").unwrap();
        url.strip_prefix("unix://").unwrap()
    }

    fn mit(&self, exe: &Path, args: &[&str], input: &str) -> Output {
        self.starte(exe, args, input).wait_with_output().unwrap()
    }

    fn starte(&self, exe: &Path, args: &[&str], input: &str) -> Child {
        let mut child = Command::new(exe)
            .args(args)
            .env_clear()
            .envs(self.env.iter().cloned())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let _ = child.stdin.take().unwrap().write_all(input.as_bytes());
        child
    }
}

fn namen(dir: &Path) -> Vec<String> {
    let mut namen: Vec<_> =
        fs::read_dir(dir).unwrap().map(|entry| entry.unwrap().file_name().into_string().unwrap()).collect();
    namen.sort();
    namen
}

fn besitz(path: &Path) -> (u32, u32, u32) {
    let meta = fs::symlink_metadata(path).unwrap();
    (meta.uid(), meta.gid(), meta.mode())
}

fn aufruf(exe: &Path) -> String {
    format!(
        "sudo sh -c 'set -a; . /etc/kikokon/doctor.env; exec \"$0\" doctor update' {}. Nichts geändert",
        exe.display()
    )
}

const VON_HAND: &str = "deploy/waechter/README.md#programm-von-hand-ersetzen";

/// Bei Docker ohne root hilft `sudo` nicht, weil `update` als root nur Diensten von root traut.
fn eigener_ordner(exe: &Path) -> String {
    format!(
        "{} ~/.local/bin/kikokon; }} && sh -c 'set -a; . /etc/kikokon/doctor.env; exec \"$0\" doctor update' \
         ~/.local/bin/kikokon. Nichts geändert",
        exe.display()
    )
}

/// Startet als gewöhnlicher Benutzer. Unter root gehört der Docker-Dienst root, sonst dem Aufrufer. Liefert auch den
/// Hinweis, der dazu passt.
fn als_benutzer(world: &World, exe: &Path, args: &[&str]) -> (Output, String) {
    let mut command = Command::new(exe);
    command.args(args).env_clear().envs(world.env.iter().cloned()).stdin(Stdio::null());
    let root = fs::metadata(world.socket()).unwrap().uid() == 0;
    if root {
        fs::set_permissions(world.socket(), fs::Permissions::from_mode(0o666)).unwrap();
        command.uid(1234);
    }
    (command.output().unwrap(), if root { aufruf(exe) } else { eigener_ordner(exe) })
}

/// Startet `update` und liest, bis es auf eine Antwort wartet.
fn bis_zur_rueckfrage(world: &World, exe: &Path) -> Child {
    let mut child = Command::new(exe)
        .args(["doctor", "update"])
        .env_clear()
        .envs(world.env.iter().cloned())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut gelesen = Vec::new();
    while !gelesen.ends_with(b"[j/N] ") {
        let mut byte = [0];
        child.stdout.as_mut().unwrap().read_exact(&mut byte).unwrap();
        gelesen.push(byte[0]);
    }
    child
}

fn zustimmen(mut child: Child) -> Output {
    child.stdin.take().unwrap().write_all(b"j\n").unwrap();
    child.wait_with_output().unwrap()
}

/// Setzt eine POSIX-ACL mit Rechten für den Benutzer 1234. `false`: Das Dateisystem kennt keine.
fn acl(path: &Path, name: &str, rechte: u16) -> bool {
    let mut data = 2u32.to_le_bytes().to_vec();
    for (tag, perm, id) in
        [(1u16, 7u16, u32::MAX), (2, rechte, 1234), (4, 5, u32::MAX), (0x10, 7, u32::MAX), (0x20, 5, u32::MAX)]
    {
        data.extend([tag.to_le_bytes(), perm.to_le_bytes()].concat());
        data.extend(id.to_le_bytes());
    }
    match rustix::fs::setxattr(path, name, &data, rustix::fs::XattrFlags::empty()) {
        Err(rustix::io::Errno::OPNOTSUPP) => false,
        result => result.map(|()| true).unwrap(),
    }
}

fn unveraendert(exe: &Path) {
    assert_eq!(namen(exe.parent().unwrap()), ["doctor.env", "kikokon"]);
    assert!(fs::read(exe).unwrap() == programm(&stand("aaaaaaaaaaaaaaaaaaaa", "2026-01-01")));
}

#[test]
fn version_und_bericht_nennen_commit_und_baudatum() {
    let mut world = world("stand");
    let output = world.run(&["--version"]);
    assert_eq!(text(&output), "kikokon 0.1.0 (Commit unbekannt, gebaut unbekannt)\n");
    assert!(world.bericht().contains("- kikokon doctor 0.1.0 (Commit unbekannt, gebaut unbekannt)\n"));
    let exe = world.installiert();
    let erwartet = "0.1.0 (Commit aaaaaaaaaaaa, gebaut 2026-01-01)\n";
    assert_eq!(text(&world.mit(&exe, &["--version"], "")), format!("kikokon {erwartet}"));
    assert!(text(&world.mit(&exe, &["doctor", "bericht"], "")).contains(&format!("- kikokon doctor {erwartet}")));
}

#[test]
fn check_vergleicht_mit_dem_waechter_ohne_den_exit_code_zu_aendern() {
    let mut world = world("vergleich");
    world.set("KIKOKON_TIMEOUT_SECONDS", "10");
    // Nur der Stand unterscheidet sich: dasselbe Programm, neu gebaut.
    world.waechter(programm(&stand("bbbbbbbbbbbbbbbbbbbb", "2026-02-02")));
    let (code, report) = world.check();
    assert_eq!((code, &report["programm"]["stand"]), (0, &json!("aktuell")), "{report:#}");
    // Der Vertrag erlaubt neue Felder. Die bisherigen bleiben, und ein Prüfpunkt kommt nicht dazu.
    let felder: Vec<_> = report.as_object().unwrap().keys().filter(|name| *name != "programm").collect();
    assert_eq!(felder, ["exit_code", "punkte", "stufe", "version"]);
    assert!(report["punkte"].as_array().unwrap().iter().all(|punkt| punkt["id"] != "programm"));
    let output = world.run(&["doctor", "check"]);
    assert!(!text(&output).contains("HINWEIS") && !text(&output).contains("doctor update"), "{}", text(&output));

    world.state.lock().unwrap().files.insert(WAECHTER_PROGRAMM.into(), neues_programm());
    let (code, report) = world.check();
    let hinweis = &report["programm"];
    assert_eq!((code, &report["stufe"], &report["exit_code"]), (0, &json!("ok"), &json!(0)));
    assert_eq!(hinweis["stand"], "abweichend");
    assert!(hinweis["naechster_schritt"].as_str().unwrap().contains("kikokon doctor update"), "{hinweis}");
    let output = world.run(&["doctor", "check"]);
    assert_eq!(output.status.code(), Some(0));
    for part in ["HINWEIS", "Commit unbekannt", "Commit bbbbbbbbbbbb, gebaut 2026-02-02", "kikokon doctor update"] {
        assert!(text(&output).contains(part), "{part} fehlt: {}", text(&output));
    }
    assert!(world.log().iter().all(|line| line["message"] == "Alle Punkte ok"));

    // Ein Befund behält seinen eigenen Exit-Code.
    world.state.lock().unwrap().db = r#"{"db":"ok","engine":"sqlite","offen":2}"#.into();
    assert_eq!(world.check().0, 1);
}

#[test]
fn ohne_vergleichbaren_waechter_kein_fehler() {
    let mut world = world("unvergleichbar");
    let pruefen = |world: &World, code: i32, grund: &str| {
        let (exit, report) = world.check();
        assert_eq!((exit, &report["programm"]["stand"]), (code, &json!("nicht_vergleichbar")), "{report:#}");
        let output = text(&world.run(&["doctor", "check"]));
        assert!(output.contains("nicht vergleichbar") && output.contains(grund), "{grund}: {output}");
        let output = world.run(&["doctor", "update", "--yes"]);
        assert_eq!(output.status.code(), Some(2));
        assert!(text(&output).contains("nicht vergleichbar"), "{}", text(&output));
    };
    pruefen(&world, 0, "kikokon-waechter gibt es nicht");
    world.waechter(neues_programm());
    world.state.lock().unwrap().files.remove(WAECHTER_PROGRAMM);
    pruefen(&world, 0, "fehlt im Container");
    // Ein gestoppter Container zählt schon immer als Warnung, der Vergleich ändert daran nichts.
    world.state.lock().unwrap().containers[2].1 = "exited".into();
    pruefen(&world, 1, "läuft nicht");
    world.set("KIKOKON_DOCKER_URL", "unix:///gibt/es/nicht.sock");
    pruefen(&world, 3, "Docker-Socket nicht gefunden");
}

#[test]
fn name_des_waechters_ist_einstellbar() {
    let mut world = world("name");
    world.set("KIKOKON_TIMEOUT_SECONDS", "10");
    world.waechter(neues_programm());
    world.state.lock().unwrap().containers[2].0 = "eigener-name".into();
    assert_eq!(world.check().1["programm"]["stand"], "nicht_vergleichbar");
    world.set("KIKOKON_WAECHTER_CONTAINER", "eigener-name");
    assert_eq!(world.check().1["programm"]["stand"], "abweichend");
    // Der Name steht in der Adresse der Abfrage und darf sie nicht verändern.
    world.set("KIKOKON_WAECHTER_CONTAINER", "../images");
    let output = world.run(&["doctor", "check"]);
    assert_eq!(output.status.code(), Some(64));
    assert!(text(&output).contains("KIKOKON_WAECHTER_CONTAINER"), "{}", text(&output));
}

#[test]
fn update_ersetzt_das_programm_und_hebt_das_alte_auf() {
    let mut world = world("update");
    let exe = world.installiert();
    let vorher = besitz(&exe);
    world.waechter(neues_programm());
    let dir = exe.parent().unwrap();
    // Ein fremder Link an der Stelle der Sicherung wird ersetzt, sein Ziel bleibt unberührt.
    fs::write(world.dir.join("fremd"), "unberührt").unwrap();
    std::os::unix::fs::symlink(world.dir.join("fremd"), dir.join("kikokon.alt")).unwrap();

    let output = world.mit(&exe, &["doctor", "update"], "j\n");
    let ausgabe = text(&output);
    assert_eq!(output.status.code(), Some(0), "{ausgabe}");
    assert!(ausgabe.contains("aaaaaaaaaaaa") && ausgabe.contains("bbbbbbbbbbbb"), "{ausgabe}");
    let zurueck = format!("mv -f -- {0}.alt {0}", exe.display());
    assert!(ausgabe.contains(&zurueck), "{ausgabe}");
    assert!(fs::read(&exe).unwrap() == neues_programm());
    assert!(fs::read(dir.join("kikokon.alt")).unwrap() == programm(&stand("aaaaaaaaaaaaaaaaaaaa", "2026-01-01")));
    assert_eq!((besitz(&exe), besitz(&dir.join("kikokon.alt"))), (vorher, vorher));
    assert_eq!(fs::read_to_string(world.dir.join("fremd")).unwrap(), "unberührt");
    assert_eq!(namen(dir), ["doctor.env", "kikokon", "kikokon.alt"]);
    assert_eq!(fs::read_to_string(dir.join("doctor.env")).unwrap(), "KIKOKON_UI_URL=https://example.org\n");
    assert_eq!((&world.log()[0]["command"], &world.log()[0]["result"]), (&json!("doctor update"), &json!("ok")));

    // Beim zweiten Mal ist nichts mehr zu tun, und der genannte Rückweg funktioniert.
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert!(output.status.success() && text(&output).contains("aktuell"), "{}", text(&output));
    assert!(Command::new("sh").args(["-c", &zurueck]).status().unwrap().success());
    unveraendert(&exe);
    assert!(text(&world.mit(&exe, &["--version"], "")).contains("aaaaaaaaaaaa"));
}

#[test]
fn update_ohne_zustimmung_oder_nur_angezeigt_aendert_nichts() {
    let mut world = world("update-nein");
    let exe = world.installiert();
    world.waechter(neues_programm());
    for (args, input, code) in [
        (["doctor", "update"].as_slice(), "", 4),
        (&["doctor", "update"], "n\n", 4),
        (&["doctor", "update", "--dry-run"], "j\n", 0),
        (&["doctor", "update", "--dry-run", "--yes"], "", 0),
    ] {
        let output = world.mit(&exe, args, input);
        assert_eq!(output.status.code(), Some(code), "{}", text(&output));
        assert!(text(&output).contains("aaaaaaaaaaaa") && text(&output).contains("bbbbbbbbbbbb"), "{}", text(&output));
        unveraendert(&exe);
    }
}

#[test]
fn update_behaelt_das_alte_programm_wenn_das_neue_nicht_startet() {
    let mut world = world("update-defekt");
    let exe = world.installiert();
    world.waechter(vec![]);
    for (neu, grund) in [
        (b"\x7fELF kaputt".to_vec(), "startet"),
        (b"#!/bin/sh\necho kikokon 9\nexit 1\n".to_vec(), "startet"),
        (b"#!/bin/sh\necho etwas anderes\n".to_vec(), "startet"),
        (b"#!/bin/sh\nexec sleep 30\n".to_vec(), "Zeitlimit"),
    ] {
        if grund == "Zeitlimit" {
            world.set("KIKOKON_TIMEOUT_SECONDS", "1");
        }
        world.state.lock().unwrap().files.insert(WAECHTER_PROGRAMM.into(), neu);
        let start = Instant::now();
        let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
        assert_eq!(output.status.code(), Some(2), "{}", text(&output));
        assert!(text(&output).contains(grund), "{}", text(&output));
        assert!(start.elapsed() < Duration::from_secs(20));
        unveraendert(&exe);
    }
}

#[test]
fn abgebrochenes_update_laesst_immer_ein_lauffaehiges_programm_zurueck() {
    let mut world = world("update-abbruch");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let start = Instant::now();
    assert!(world.mit(&exe, &["doctor", "update", "--yes"], "").status.success());
    let dauer = start.elapsed();
    let alt = exe.with_extension("alt");
    fs::rename(&alt, &exe).unwrap();
    // Zu verschiedenen Zeitpunkten hart beenden, vom Start bis nach dem Austausch
    for schritt in 0..24 {
        let mut child = world.starte(&exe, &["doctor", "update", "--yes"], "");
        thread::sleep(dauer * schritt / 20);
        let _ = child.kill();
        child.wait().unwrap();
        let output = world.mit(&exe, &["--version"], "");
        assert!(output.status.success(), "Schritt {schritt}: {}", text(&output));
        if text(&output).contains("bbbbbbbbbbbb") {
            fs::rename(&alt, &exe).unwrap();
        }
    }
}

#[test]
fn update_ohne_rechte_nennt_den_aufruf_und_aendert_nichts() {
    let mut world = world("update-rechte");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let dir = exe.parent().unwrap();
    let rechte = |mode| fs::set_permissions(dir, fs::Permissions::from_mode(mode)).unwrap();
    rechte(0o555);
    let (output, hinweis) = als_benutzer(&world, &exe, &["doctor", "update", "--yes"]);
    rechte(0o755);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains(&hinweis), "{hinweis}: {}", text(&output));
    unveraendert(&exe);
}

#[test]
fn update_ohne_leserecht_am_eigenen_programm_nennt_den_aufruf() {
    let mut world = world("update-unlesbar");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let modus = |mode| fs::set_permissions(&exe, fs::Permissions::from_mode(mode)).unwrap();
    modus(0o111);
    let (output, hinweis) = als_benutzer(&world, &exe, &["doctor", "update", "--yes"]);
    modus(0o750);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains(&hinweis), "{hinweis}: {}", text(&output));
    // Auch der Weg über den eigenen Ordner muss die Datei erst lesen können.
    assert_eq!(text(&output).contains("sudo install"), hinweis.contains(".local"), "{}", text(&output));
    unveraendert(&exe);
}

#[test]
fn update_lehnt_einen_ordner_ab_in_dem_andere_dateien_tauschen_koennen() {
    let mut world = world("update-ordner");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let dir = exe.parent().unwrap();
    fs::set_permissions(dir, fs::Permissions::from_mode(0o777)).unwrap();
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("für alle beschreibbar"), "{}", text(&output));
    unveraendert(&exe);
}

#[test]
fn nur_lesend_vergleicht_check_und_update_ist_gesperrt() {
    let mut world = world("update-waechter");
    let exe = world.installiert();
    world.waechter(neues_programm());
    world.set("KIKOKON_DOCTOR_READONLY", "1");
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("nur lesend"), "{}", text(&output));
    unveraendert(&exe);
    // Verglichen wird trotzdem. `update` ist hier gesperrt, also nennt der Hinweis den Weg von Hand.
    let report = world.check().1;
    assert_eq!(report["programm"]["stand"], "abweichend", "{report:#}");
    let schritt = report["programm"]["naechster_schritt"].as_str().unwrap();
    assert!(schritt.contains("von Hand") && !schritt.contains("doctor update"), "{schritt}");
}

#[test]
fn update_lehnt_schreibrechte_fremder_gruppen_ab() {
    let mut world = world("update-gruppe");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let bin = exe.parent().unwrap().to_owned();
    // Auch ein Ordner weiter oben genügt, um das Programm samt Ordner auszutauschen.
    for dir in [bin.clone(), world.dir.clone()] {
        // Als root sonst die Gruppe von root, und die ist erlaubt.
        let _ = std::os::unix::fs::chown(&dir, None, Some(5678));
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o775)).unwrap();
        let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
        assert_eq!(output.status.code(), Some(2), "{}", text(&output));
        assert!(text(&output).contains("für eine Gruppe beschreibbar"), "{}", text(&output));
        unveraendert(&exe);
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o755)).unwrap();
    }
    // Mit Sticky-Bit kann die Gruppe fremde Dateien nicht ersetzen.
    fs::set_permissions(&bin, fs::Permissions::from_mode(0o1775)).unwrap();
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
}

#[test]
fn update_fuehrt_nichts_aus_was_ueber_das_netz_kommt() {
    let mut world = world("update-tcp");
    let exe = world.installiert();
    let marke = world.dir.join("ausgefuehrt");
    world.waechter(format!("#!/bin/sh\ntouch {}\necho kikokon 9\n", marke.display()).into());
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let state = world.state.clone();
    thread::spawn(move || {
        for stream in listener.incoming() {
            docker(stream.unwrap(), &state);
        }
    });
    for schema in ["tcp", "http"] {
        world.set("KIKOKON_DOCKER_URL", format!("{schema}://{addr}"));
        let output = world.mit(&exe, &["doctor", "check"], "");
        assert!(text(&output).contains("HINWEIS") && text(&output).contains(VON_HAND), "{}", text(&output));
        assert!(!text(&output).contains("doctor update"), "{}", text(&output));
        let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
        assert_eq!(output.status.code(), Some(2), "{}", text(&output));
        for part in ["Unix-Socket", "auf dem Rechner mit dem Wächter", VON_HAND] {
            assert!(text(&output).contains(part), "{part}: {}", text(&output));
        }
        // Ein fertiger Befehl könnte das Programm eines anderen, gleichnamigen Wächters einsetzen.
        for part in ["docker cp", "install"] {
            assert!(!text(&output).contains(part), "{part}: {}", text(&output));
        }
        unveraendert(&exe);
    }
    assert!(!marke.exists());
}

/// Hilfsprozess für den nächsten Test: ein Docker-Dienst unter der Benutzer-ID, mit der er gestartet wird.
#[test]
#[ignore = "läuft nur als Hilfsprozess"]
fn fremder_dienst() {
    let world = world("fremder-dienst");
    world.waechter(neues_programm());
    println!("SOCKET={}", world.socket());
    let _ = std::io::stdin().read(&mut [0]);
}

/// Entscheidend ist, wer am anderen Ende lauscht. Der Pfad kann nach jeder Prüfung ausgetauscht werden.
#[test]
fn update_traut_nur_diensten_von_root_oder_dem_aufrufer() {
    let mut world = world("update-socket-fremd");
    let exe = world.installiert();
    world.waechter(neues_programm());
    // Nur root kann einen Dienst unter fremder Benutzer-ID starten.
    let mut dienst = match Command::new(std::env::current_exe().unwrap())
        .args(["--ignored", "--exact", "--nocapture", "fremder_dienst"])
        .uid(4321)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
    {
        Ok(dienst) => dienst,
        Err(error) => return assert_eq!(error.kind(), std::io::ErrorKind::PermissionDenied),
    };
    let zeile = BufReader::new(dienst.stdout.take().unwrap()).lines().map(Result::unwrap);
    let socket = zeile.filter_map(|z| z.split_once("SOCKET=").map(|(_, pfad)| pfad.to_owned())).next().unwrap();
    // Der Pfad selbst sieht harmlos aus.
    std::os::unix::fs::chown(&socket, Some(0), Some(0)).unwrap();
    let root = world.socket().to_owned();
    world.set("KIKOKON_DOCKER_URL", format!("unix://{socket}"));
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    let _ = dienst.kill();
    let _ = dienst.wait();
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("UID 4321") && text(&output).contains("als dieser Benutzer"), "{}", text(&output));
    unveraendert(&exe);

    // Umgekehrt darf ein gewöhnlicher Benutzer dem Dienst von root trauen, so wie bei Docker und systemd üblich.
    world.set("KIKOKON_DOCKER_URL", format!("unix://{root}"));
    fs::set_permissions(&root, fs::Permissions::from_mode(0o666)).unwrap();
    let output =
        Command::new(&exe).args(["doctor", "update"]).env_clear().envs(world.env.iter().cloned()).uid(1234).output();
    let output = output.unwrap();
    assert!(text(&output).contains("bbbbbbbbbbbb") && text(&output).contains("fehlen die Rechte"), "{}", text(&output));
    unveraendert(&exe);
}

#[test]
fn gleichzeitiges_update_verliert_den_vorgaenger_nicht() {
    let mut world = world("update-zwei");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let erstes = bis_zur_rueckfrage(&world, &exe);
    // Während der Rückfrage wird der Wächter aktualisiert, und ein zweites Update übernimmt schon den neuen Stand.
    let drittes = programm(b"noch neuer");
    world.state.lock().unwrap().files.insert(WAECHTER_PROGRAMM.into(), drittes.clone());
    assert!(world.mit(&exe, &["doctor", "update", "--yes"], "").status.success());
    let output = zustimmen(erstes);
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("inzwischen ersetzt"), "{}", text(&output));
    assert!(fs::read(&exe).unwrap() == drittes);
    assert!(fs::read(exe.with_extension("alt")).unwrap() == programm(&stand("aaaaaaaaaaaaaaaaaaaa", "2026-01-01")));
}

#[test]
fn update_wartet_nicht_auf_ein_laufendes_anderes() {
    let mut world = world("update-sperre");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let sperre = fs::File::open(exe.parent().unwrap()).unwrap();
    sperre.lock().unwrap();
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("anderes Update"), "{}", text(&output));
    unveraendert(&exe);
}

#[test]
fn endloses_archiv_haelt_check_nicht_auf() {
    let mut world = world("tropfen");
    world.waechter(neues_programm());
    // Langsam: jedes Stück kommt vor dem Zeitlimit einer Abfrage. Schnell: die Zahl der Zusatzangaben ist begrenzt.
    for (pause, limit, grund) in [(200, "1", "Zeitlimit"), (0, "20", "unerwartet geantwortet")] {
        world.state.lock().unwrap().endlos = Some(Duration::from_millis(pause));
        world.set("KIKOKON_TIMEOUT_SECONDS", limit);
        let mut child = world.starte(env!("CARGO_BIN_EXE_kikokon").as_ref(), &["doctor", "check"], "");
        let start = Instant::now();
        while child.try_wait().unwrap().is_none() && start.elapsed() < Duration::from_secs(12) {
            thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill();
        let output = child.wait_with_output().unwrap();
        assert_eq!(output.status.code(), Some(0), "{grund}: {}", text(&output));
        assert!(text(&output).contains("Schema ist aktuell"), "{}", text(&output));
        assert!(text(&output).contains("nicht vergleichbar") && text(&output).contains(grund), "{}", text(&output));
    }
}

#[test]
fn starttest_endet_trotz_hintergrundprozess_und_beendet_ihn() {
    let mut world = world("update-hintergrund");
    let exe = world.installiert();
    world.set("KIKOKON_TIMEOUT_SECONDS", "2");
    let marke = world.dir.join("lebt-noch");
    world.waechter(format!("#!/bin/sh\n(sleep 5; touch {}) &\necho kikokon 9\n", marke.display()).into());
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("Zeitlimit"), "{}", text(&output));
    unveraendert(&exe);
    thread::sleep(Duration::from_secs(6));
    assert!(!marke.exists());
}

#[test]
fn update_ohne_zugriff_auf_docker_nennt_den_aufruf() {
    let mut world = world("update-docker-rechte");
    let exe = world.installiert();
    world.waechter(neues_programm());
    // Eine Datei von root, die sonst niemand öffnen darf, steht für den Socket eines Docker-Dienstes von root.
    world.set("KIKOKON_DOCKER_URL", "unix:///etc/shadow");
    let mut command = Command::new(&exe);
    command.args(["doctor", "update", "--yes"]).env_clear().envs(world.env.iter().cloned());
    if fs::metadata(&world.dir).unwrap().uid() == 0 {
        command.uid(1234);
    }
    let output = command.output().unwrap();
    assert_eq!(output.status.code(), Some(2), "{}", text(&output));
    assert!(text(&output).contains("Docker-Socket") && text(&output).contains(&aufruf(&exe)), "{}", text(&output));
    unveraendert(&exe);
}

#[test]
fn ausgegebene_befehle_vertragen_jeden_pfad() {
    let mut world = world("update-pfad");
    let einfach = world.installiert();
    world.waechter(neues_programm());
    let dir = world.dir.join("KIKokon $(touch x) Tool's");
    fs::rename(einfach.parent().unwrap(), &dir).unwrap();
    let exe = dir.join("kikokon");
    let bisheriges = fs::read(&exe).unwrap();
    let sh = |befehl: &str| {
        let env = world.env.iter().cloned();
        Command::new("sh")
            .args(["-c", befehl])
            .current_dir(&world.dir)
            .envs(env)
            .env("HOME", &world.dir)
            .output()
            .unwrap()
    };

    fs::set_permissions(&dir, fs::Permissions::from_mode(0o555)).unwrap();
    let (output, _) = als_benutzer(&world, &exe, &["doctor", "update", "--yes"]);
    fs::set_permissions(&dir, fs::Permissions::from_mode(0o755)).unwrap();
    let ausgabe = text(&output);
    let befehl =
        ausgabe.split_once("Nötiger Aufruf").unwrap_or_else(|| panic!("{ausgabe}")).1.split_once(": ").unwrap().1;
    let befehl = befehl.split_once(". Nichts geändert").unwrap().0.replace("/etc/kikokon/doctor.env", "/dev/null");
    let befehl = befehl.trim_start_matches("sudo ").replace("doctor update'", "doctor update --yes'");
    let output = sh(&befehl);
    assert_eq!(output.status.code(), Some(0), "{befehl}: {}", text(&output));
    // Ohne root liegt das neue Programm danach im Ordner des Benutzers, das andere bleibt.
    let eigenes = world.dir.join(".local/bin/kikokon");
    let exe = if eigenes.exists() {
        unveraendert(&exe);
        eigenes
    } else {
        exe
    };
    assert!(fs::read(&exe).unwrap() == neues_programm());

    let ausgabe = text(&output);
    let befehl = ausgabe.split_once("Zurück zum bisherigen: ").unwrap().1.trim().trim_start_matches("sudo ");
    assert!(sh(befehl).status.success(), "{befehl}");
    assert!(fs::read(&exe).unwrap() == bisheriges);
    assert!(!world.dir.join("x").exists());
}

#[test]
fn hinweis_ohne_root_ueberschreibt_kein_vorhandenes_programm() {
    let mut world = world("update-vorhanden");
    let exe = world.installiert();
    world.waechter(neues_programm());
    // Unter root gehört auch der Docker-Dienst root, dann gilt der Weg mit `sudo`.
    if fs::metadata(world.socket()).unwrap().uid() == 0 {
        return;
    }
    world.set("HOME", world.dir.display().to_string());
    let modus = |mode| fs::set_permissions(exe.parent().unwrap(), fs::Permissions::from_mode(mode)).unwrap();
    let hinweis = || {
        modus(0o555);
        let ausgabe = text(&world.mit(&exe, &["doctor", "update", "--yes"], ""));
        modus(0o755);
        let befehl = ausgabe.split_once("Nötiger Aufruf").unwrap_or_else(|| panic!("{ausgabe}")).1;
        let befehl = befehl.split_once(": ").unwrap().1.split_once(". Nichts geändert").unwrap().0;
        befehl.replace("/etc/kikokon/doctor.env", "/dev/null")
    };
    let sh = |befehl: &str| {
        Command::new("sh").args(["-c", befehl]).envs(world.env.iter().cloned()).stdin(Stdio::null()).output().unwrap()
    };

    let vorher = hinweis();
    let script = "mkdir -p -m 755 .local/bin && { cat bin/kikokon; echo anders; } > .local/bin/kikokon && chmod 755 .local/bin/kikokon";
    assert!(sh(&format!("cd ~ && {script}")).status.success());
    let eigenes = world.dir.join(".local/bin/kikokon");
    let stand = fs::read(&eigenes).unwrap();
    assert!(stand != fs::read(&exe).unwrap());
    let nachher = hinweis();
    assert!(!nachher.contains("install") && nachher.ends_with(" ~/.local/bin/kikokon"), "{nachher}");

    // Auch wenn die Datei erst nach der Ausgabe dazukam. Ohne Zustimmung bleibt sie, wie sie ist.
    for befehl in [vorher, nachher] {
        let output = sh(&befehl);
        assert!(text(&output).contains("Nicht bestätigt"), "{befehl}: {}", text(&output));
        assert!(fs::read(&eigenes).unwrap() == stand, "{befehl}");
    }
}

#[test]
fn update_macht_eine_aenderung_der_rechte_nicht_rueckgaengig() {
    let mut world = world("update-modus");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let modus = |mode| fs::set_permissions(&exe, fs::Permissions::from_mode(mode)).unwrap();
    let pruefen = |output: Output| {
        assert_eq!(output.status.code(), Some(2), "{}", text(&output));
        assert!(text(&output).contains("inzwischen geändert"), "{}", text(&output));
        assert_eq!(besitz(&exe).2 & 0o7777, 0o700);
        unveraendert(&exe);
    };
    // während der Rückfrage
    let child = bis_zur_rueckfrage(&world, &exe);
    modus(0o700);
    pruefen(zustimmen(child));
    // während des Starttests
    modus(0o750);
    let neu = format!("#!/bin/sh\nchmod 700 {}\necho kikokon 9\n", exe.display());
    world.state.lock().unwrap().files.insert(WAECHTER_PROGRAMM.into(), neu.into());
    pruefen(world.mit(&exe, &["doctor", "update", "--yes"], ""));
}

#[test]
fn update_lehnt_erweiterte_rechte_ab_statt_sie_zu_verlieren() {
    let mut world = world("update-acl");
    let exe = world.installiert();
    world.waechter(neues_programm());
    let dir = exe.parent().unwrap().to_owned();
    let pruefen = |path: &Path, name: &str, grund: &str| {
        let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
        assert_eq!(output.status.code(), Some(2), "{name}: {}", text(&output));
        assert!(text(&output).contains(grund), "{name}: {}", text(&output));
        unveraendert(&exe);
        rustix::fs::removexattr(path, name).unwrap();
    };
    if acl(&exe, "system.posix_acl_access", 5) {
        pruefen(&exe, "system.posix_acl_access", "ACL");
        assert!(acl(&dir, "system.posix_acl_default", 5));
        pruefen(&dir, "system.posix_acl_default", "Standard-ACL");
        // Schreibrechte über eine ACL, auch wenn der Ordner der Gruppe von root gehört
        assert!(acl(&dir, "system.posix_acl_access", 7));
        pruefen(&dir, "system.posix_acl_access", "beschreibbar");
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o755)).unwrap();
    }
    // cap_net_bind_service; setzen darf das nur root.
    let mut cap = 0x0200_0001u32.to_le_bytes().to_vec();
    cap.extend(1024u32.to_le_bytes());
    cap.extend([0; 12]);
    if rustix::fs::setxattr(&exe, "security.capability", &cap, rustix::fs::XattrFlags::empty()).is_ok() {
        pruefen(&exe, "security.capability", "Capabilities");
    }
    let output = world.mit(&exe, &["doctor", "update", "--yes"], "");
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
}
