//! Externe Programme mit Zeitlimit und die Prozesse eines Jobs.

use std::collections::{HashMap, HashSet};
use std::ffi::{OsStr, OsString};
use std::io::{self, Read, Write};
use std::os::fd::OwnedFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Component, Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, PoisonError, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use rustix::fs::{AtFlags, Mode, OFlags};
use rustix::io::Errno;
use rustix::process::{Pid, PidfdFlags, Signal, WaitId, WaitIdOptions, WaitOptions};
use serde::{Deserialize, Serialize};

/// Kennzeichnet alle Prozesse eines Jobs, auch wenn sie dessen Sitzung verlassen
pub const JOB_MARKER: &str = "KIKOKON_JOB_ID";
/// Unterbefehl dieses Programms, der einen Job umschließt: `kikokon-worker job ORDNER PROGRAMM …`
pub const JOB_COMMAND: &str = "job";

/// Schonfrist für eigene Programme am Ende des Workers
const OWN_GRACE: Duration = Duration::from_secs(2);

#[derive(Default)]
pub struct Output {
    pub code: i32,
    pub out: String,
    pub err: String,
}

impl Output {
    pub fn ok(&self) -> bool {
        self.code == 0
    }
}

/// Was der Worker selbst gestartet hat und noch läuft
#[derive(Clone, Default)]
struct Started {
    /// Sitzungen der Programme, die er gerade selbst ausführt
    programs: HashSet<i32>,
    /// Hüllen der Jobs
    wrappers: HashSet<i32>,
}

static STARTED: LazyLock<Mutex<Started>> = LazyLock::new(Mutex::default);

fn started() -> MutexGuard<'static, Started> {
    STARTED.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Programm in eigener Sitzung, damit sich alles beenden lässt, was es startet
pub fn command(program: &str) -> Command {
    let mut command = Command::new("setsid");
    command.arg(program);
    command
}

/// Führt ein Programm aus `command` ohne Eingabe aus. Code 124 bei Zeitüberschreitung, 127, wenn es nicht startet.
/// Danach läuft in dessen Sitzung nichts mehr: Git kann Programme starten, die ein Job in den Klon eingetragen hat.
pub fn run(command: &mut Command, timeout: Duration) -> Output {
    let command = command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let (mut child, session) = {
        // Unter der Sperre: Sonst hielte `of_job` die neue Sitzung kurz für die eines Jobs.
        let mut started = started();
        let child = match command.spawn() {
            Ok(child) => child,
            Err(e) => return Output { code: 127, err: e.to_string(), ..Output::default() },
        };
        let session = child.id().cast_signed();
        started.programs.insert(session);
        (child, session)
    };
    let out = child.stdout.take().map(collect);
    let err = child.stderr.take().map(collect);
    let deadline = Instant::now() + timeout;
    let mut pause = Duration::from_millis(1);
    // Nur nachsehen, nicht abholen: Bis alles aus der Sitzung beendet ist, muss ihre Nummer vergeben bleiben.
    let ended = || Pid::from_raw(session).is_none_or(|id| wait_for(id, WaitIdOptions::NOHANG));
    let in_time = loop {
        if ended() {
            break true;
        }
        if Instant::now() >= deadline {
            break false;
        }
        thread::sleep(pause);
        pause = (pause * 2).min(Duration::from_millis(50));
    };
    end_session(session);
    if !in_time {
        let _ = child.kill();
    }
    let status = collect_child(child, |started| _ = started.programs.remove(&session));
    let code = if in_time { status.and_then(|status| status.code()).unwrap_or(128) } else { 124 };
    // Git kann Hilfsprogramme abkoppeln. Beendete fallen an den Worker, auch wenn gerade kein Job läuft.
    if let Ok((all, started)) = snapshot() {
        reap(&all, &started);
    }
    let text = |reader: Option<Collected>| reader.map(Collected::text).unwrap_or_default();
    let mut result = Output { code, out: text(out), err: text(err) };
    if code == 124 {
        result.err.push_str(&format!("\nZeitlimit von {} s erreicht.", timeout.as_secs()));
    }
    result
}

/// Ist dieses Kind beendet? Es bleibt danach abzuholen, seine Nummer also vergeben.
fn wait_for(child: Pid, how: WaitIdOptions) -> bool {
    loop {
        match rustix::process::waitid(WaitId::Pid(child), WaitIdOptions::EXITED | WaitIdOptions::NOWAIT | how) {
            Ok(found) => return found.is_some(),
            Err(Errno::INTR) => {}
            Err(_) => return true,
        }
    }
}

/// Wartet auf das Ende eines Kindes und holt es unter der Sperre ab, zusammen mit seinem Eintrag in `Started`. Gewartet
/// wird ohne Sperre, sonst hielte ein hängendes Kind den ganzen Worker auf.
fn collect_child(mut child: Child, forget: impl FnOnce(&mut Started)) -> Option<ExitStatus> {
    if let Some(id) = Pid::from_raw(child.id().cast_signed()) {
        wait_for(id, WaitIdOptions::empty());
    }
    let mut started = started();
    let status = child.wait().ok();
    forget(&mut started);
    status
}

fn end_session(session: i32) {
    kill_repeatedly(|| alive(|process| process.session == session), signal_exact);
}

/// Beendet vor dem Ende des Workers die Programme, die er selbst noch ausführt: erst sanft, damit Git Lockdateien und
/// halbe Klone selbst entfernt, dann hart. Die Sperre bleibt bestehen, damit danach keines mehr startet.
pub fn end_own_programs() {
    let guard = started();
    let own = || alive(|process| guard.programs.contains(&process.session));
    own().into_iter().flatten().for_each(|process| signal_exact(process, Signal::TERM));
    let deadline = Instant::now() + OWN_GRACE;
    while Instant::now() < deadline && !own().is_ok_and(|left| left.is_empty()) {
        thread::sleep(Duration::from_millis(20));
    }
    kill_repeatedly(own, signal_exact);
    std::mem::forget(guard);
}

/// Mehrfach, weil ein Prozess zwischen Suche und Signal noch Kinder starten kann. `false`, wenn welche übrig bleiben oder
/// sich nicht feststellen lässt, ob noch welche laufen.
fn kill_repeatedly(find: impl Fn() -> io::Result<Vec<Exact>>, send: impl Sender) -> bool {
    for _ in 0..100 {
        let found = find();
        if found.as_ref().is_ok_and(Vec::is_empty) {
            return true;
        }
        found.into_iter().flatten().for_each(|process| send(process, Signal::KILL));
        thread::sleep(Duration::from_millis(20));
    }
    false
}

/// Genau dieser Prozess. Seine Nummer kann nach seinem Ende neu vergeben werden, der Startzeitpunkt passt dann nicht mehr.
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Exact {
    pub pid: i32,
    start: u64,
}

/// Der Prozess, der diese Nummer jetzt trägt
fn exact(pid: i32) -> io::Result<Option<Exact>> {
    Ok(read_process(pid)?.map(|process| Exact { pid, start: process.start }))
}

/// Signale gehen nur über einen Verweis auf genau den gemeinten Prozess. Ohne ihn darf der Worker nicht starten.
pub fn require_pidfd() -> Result<(), String> {
    rustix::process::pidfd_open(rustix::process::getpid(), PidfdFlags::empty())
        .and_then(|own| rustix::process::pidfd_send_signal(own, Signal::CONT))
        .map_err(|e| {
            format!(
                "pidfd nicht verfügbar ({e}). Der Worker braucht Linux ab 5.3, und das Containerprofil muss \
                 pidfd_open und pidfd_send_signal erlauben."
            )
        })
}

/// Schickt einem einzelnen Prozess ein Signal: `signal_exact`, in Tests mit Pausen
trait Sender: Fn(Exact, Signal) + Copy {}
impl<F: Fn(Exact, Signal) + Copy> Sender for F {}

/// Signal nur an diesen Prozess, nie an einen anderen, der inzwischen dieselbe Nummer trägt
fn signal_exact(process: Exact, signal: Signal) {
    let Some(pid) = Pid::from_raw(process.pid) else { return };
    // Der Verweis hält den Prozess fest: Stimmt er danach noch, erreicht das Signal genau ihn. Scheitert etwas davon,
    // geht kein Signal hinaus, und die nächste Suche findet den Prozess wieder.
    if let Ok(held) = rustix::process::pidfd_open(pid, PidfdFlags::empty())
        && let Ok(Some(now)) = exact(process.pid)
        && now.start == process.start
    {
        let _ = rustix::process::pidfd_send_signal(held, signal);
    }
}

/// Ausgabe eines Programms, während sie eintrifft
struct Collected {
    bytes: Arc<Mutex<Vec<u8>>>,
    ended: mpsc::Receiver<()>,
}

fn collect(mut pipe: impl Read + Send + 'static) -> Collected {
    let bytes = Arc::new(Mutex::new(Vec::new()));
    let (sender, ended) = mpsc::channel();
    let target = bytes.clone();
    thread::spawn(move || {
        let mut buffer = vec![0; 64 << 10];
        while let Ok(size @ 1..) = pipe.read(&mut buffer) {
            target.lock().unwrap_or_else(PoisonError::into_inner).extend_from_slice(&buffer[..size]);
        }
        let _ = sender.send(());
    });
    Collected { bytes, ended }
}

impl Collected {
    /// Nach dem Ende des Programms ist alles geschrieben. Hält ein entkommener Prozess die Leitung offen, wartet hier
    /// trotzdem niemand auf ihn.
    fn text(self) -> String {
        let _ = self.ended.recv_timeout(Duration::from_secs(2));
        String::from_utf8_lossy(&self.bytes.lock().unwrap_or_else(PoisonError::into_inner)).into_owned()
    }
}

/// Letzte `limit` Zeichen
pub fn tail(text: &str, limit: usize) -> &str {
    text.char_indices().rev().nth(limit.saturating_sub(1)).map_or(text, |(start, _)| &text[start..])
}

/// Erste `limit` Zeichen
pub fn head(text: &str, limit: usize) -> &str {
    text.char_indices().nth(limit).map_or(text, |(end, _)| &text[..end])
}

pub fn random() -> Result<String, String> {
    let mut bytes = [0; 16];
    std::fs::File::open("/dev/urandom").and_then(|mut file| file.read_exact(&mut bytes)).map_err(|e| e.to_string())?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

/// Ordner, den nur der eigene Benutzer lesen kann
pub fn private_dir(path: &Path) -> std::io::Result<()> {
    std::fs::DirBuilder::new().recursive(true).mode(0o700).create(path)
}

/// Stellt den Ordner eines Jobs wieder her. Ein Job kann ihn gelöscht oder durch einen Verweis ersetzt haben.
pub fn restore_dir(path: &Path) -> io::Result<()> {
    if std::fs::symlink_metadata(path).is_ok_and(|meta| !meta.is_dir()) {
        std::fs::remove_file(path)?;
    }
    private_dir(path)
}

/// Geöffneter Ordner einer Datei und ihr Name darin, ohne unterwegs einem Verweis zu folgen: Jeden Teil des Weges kann ein
/// Job austauschen. Hinter einem Verweis auf /proc/self/environ stünde die Umgebung des Workers.
fn folder_of(path: &Path) -> io::Result<(OwnedFd, &OsStr)> {
    let flags = OFlags::PATH | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let invalid = || io::Error::new(io::ErrorKind::InvalidInput, "kein vollständiger Pfad");
    let (folder, name) = path.parent().zip(path.file_name()).ok_or_else(invalid)?;
    let mut opened = rustix::fs::open("/", flags, Mode::empty())?;
    for part in folder.strip_prefix("/").map_err(|_| invalid())?.components() {
        let Component::Normal(part) = part else { return Err(invalid()) };
        opened = open_at(&opened, part, flags)?;
    }
    Ok((opened, name))
}

fn open_at(folder: &OwnedFd, name: &OsStr, flags: OFlags) -> io::Result<OwnedFd> {
    let flags = flags | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    rustix::fs::openat(folder, name, flags, Mode::from_raw_mode(0o666)).map_err(|error| match error {
        Errno::LOOP | Errno::NOTDIR => io::Error::new(io::ErrorKind::InvalidInput, "Verweis statt Datei oder Ordner"),
        error => error.into(),
    })
}

const NEW: OFlags = OFlags::WRONLY.union(OFlags::CREATE).union(OFlags::EXCL);

/// Legt eine Datei neu an. Was vorher dort lag, etwa eine Pipe oder ein Verweis, wird entfernt.
fn new_file(path: &Path) -> io::Result<std::fs::File> {
    let (folder, name) = folder_of(path)?;
    match rustix::fs::unlinkat(&folder, name, AtFlags::empty()) {
        Ok(()) | Err(Errno::NOENT) => Ok(open_at(&folder, name, NEW)?.into()),
        Err(error) => Err(error.into()),
    }
}

/// Ersetzt eine Datei in einem Schritt. Die Zwischendatei ist immer neu: Unter einem festen Namen könnte ein Job eine Pipe
/// anlegen, an der das Schreiben für immer stehen bliebe.
pub fn replace_file(file: &Path, data: &[u8]) -> io::Result<()> {
    let (folder, name) = folder_of(file)?;
    let fresh = OsString::from(format!("{}.neu", random().map_err(io::Error::other)?));
    let written = open_at(&folder, &fresh, NEW)
        .and_then(|target| std::fs::File::from(target).write_all(data))
        .and_then(|()| Ok(rustix::fs::renameat(&folder, &fresh, &folder, name)?));
    if written.is_err() {
        let _ = rustix::fs::unlinkat(&folder, &fresh, AtFlags::empty());
    }
    written
}

/// Öffnet eine Datei zum Lesen, die ein Job austauschen kann. Nur gewöhnliche zählen: An einer Pipe wartete der Worker für
/// immer.
pub fn open_file(path: &Path) -> io::Result<std::fs::File> {
    let (folder, name) = folder_of(path)?;
    let invalid = || io::Error::new(io::ErrorKind::InvalidInput, "keine gewöhnliche Datei");
    let file = match open_at(&folder, name, OFlags::RDONLY | OFlags::NONBLOCK) {
        Ok(fd) => std::fs::File::from(fd),
        Err(error) => {
            // Bei einem Socket scheitert schon das Öffnen.
            let entry = std::fs::File::from(open_at(&folder, name, OFlags::PATH)?);
            return Err(if entry.metadata()?.is_file() { error } else { invalid() });
        }
    };
    match file.metadata()?.is_file() {
        true => Ok(file),
        false => Err(invalid()),
    }
}

/// Schreibt in eine vorhandene Datei, ohne an einer Pipe zu warten.
pub fn overwrite(path: &Path, data: &[u8]) -> io::Result<()> {
    let flags = OFlags::NONBLOCK.bits().cast_signed();
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true).custom_flags(flags).open(path)?.write_all(data)
}

pub fn read_file(path: &Path) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    open_file(path)?.read_to_end(&mut bytes)?;
    Ok(bytes)
}

/// Sperrt Umgebung, Speicher und offene Dateien dieses Prozesses für andere Prozesse desselben Benutzers.
pub fn hide_from_jobs() -> Result<(), String> {
    rustix::process::set_dumpable_behavior(rustix::process::DumpableBehavior::NotDumpable)
        .map_err(|e| format!("Schutz des Prozesses nicht möglich: {e}"))
}

/// Hülle um einen Job in eigener Sitzung. Der Code landet erst nach dem Ende in `exit`. Eine Shell an dieser Stelle
/// trüge die Anmeldung des Agenten lesbar in ihrer Umgebung.
///
/// Verwaiste Prozesse des Jobs fallen an die Hülle zurück, auch aus eigener Sitzung und ohne Kennung. Deshalb bleibt sie,
/// bis der letzte beendet ist: So sind sie an ihrer Abstammung zu erkennen, auch wenn mehrere Jobs laufen.
///
/// Das Programm startet erst nach der Freigabe (`release`). Endet der Worker vorher, schließt sich die Eingabe, und die
/// Hülle endet, ohne etwas gestartet zu haben.
pub fn run_job() -> Result<(), String> {
    hide_from_jobs()?;
    adopt_orphans()?;
    rustix::process::setsid().map_err(|e| e.to_string())?;
    if io::stdin().read_exact(&mut [0]).is_err() {
        return Ok(());
    }
    let mut args = std::env::args_os().skip(2);
    let dir = PathBuf::from(args.next().ok_or("Ordner fehlt.")?);
    let program = args.next().ok_or("Programm fehlt.")?;
    let run = || -> std::io::Result<i32> {
        let create = |name: &str| new_file(&dir.join(name));
        let mut errors = create("err")?;
        let mut command = Command::new(&program);
        command.args(args).stdin(open_file(&dir.join("prompt"))?).stdout(create("out")?);
        // Eigene Gruppe: `kill 0` in einem Skript des Jobs beendete sonst auch die Hülle.
        command.process_group(0);
        match command.stderr(errors.try_clone()?).spawn() {
            Ok(child) => loop {
                match rustix::process::wait(WaitOptions::empty()) {
                    Ok(Some((pid, status))) if pid.as_raw_nonzero().get() == child.id().cast_signed() => {
                        let signal = || 128 + status.terminating_signal().unwrap_or(0);
                        break Ok(status.exit_status().unwrap_or_else(signal));
                    }
                    Ok(_) | Err(Errno::INTR) => {}
                    Err(error) => break Err(error.into()),
                }
            },
            Err(error) => {
                writeln!(errors, "{}: {error}", program.to_string_lossy())?;
                Ok(127)
            }
        }
    };
    let code = run().map_err(|e| e.to_string())?;
    let save = || replace_file(&dir.join("exit"), code.to_string().as_bytes());
    // Auch bei voller Platte bleibt die Hülle, bis der letzte Nachkomme beendet ist, und versucht es bis dahin weiter.
    let mut saved = save();
    loop {
        match rustix::process::wait(if saved.is_ok() { WaitOptions::empty() } else { WaitOptions::NOHANG }) {
            Ok(Some(_)) | Err(Errno::INTR) => {}
            Ok(None) => {
                thread::sleep(Duration::from_secs(1));
                saved = save();
            }
            Err(_) => return saved.or_else(|_| save()).map_err(|e| e.to_string()),
        }
    }
}

/// Verwaiste Nachkommen dieses Prozesses werden seine Kinder statt die von PID 1.
pub fn adopt_orphans() -> Result<(), String> {
    rustix::process::set_child_subreaper(Pid::from_raw(1)).map_err(|e| e.to_string())
}

pub struct JobProcesses {
    pub pids: Vec<i32>,
    pub cpu_ticks: u64,
    /// Sitzung des Jobs, sofern ihre Nummer noch ihm gehört
    session: Option<i32>,
}

/// Datei aus /proc. `None`, wenn es den Prozess nicht mehr gibt. Jeder andere Fehler heißt nicht, dass er nicht läuft.
fn read_proc(pid: i32, name: &str) -> io::Result<Option<Vec<u8>>> {
    match std::fs::read(format!("/proc/{pid}/{name}")) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(e) if e.kind() == io::ErrorKind::NotFound || e.raw_os_error() == Some(Errno::SRCH.raw_os_error()) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

/// Trägt der Prozess eine passende Kennung? Gesperrte Umgebungen, etwa die der Hülle, zählen als ohne Kennung.
fn has_marker(pid: i32, wanted: impl Fn(&[u8]) -> bool) -> io::Result<bool> {
    let env = match read_proc(pid, "environ") {
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => None,
        read => read?,
    };
    let start = format!("{JOB_MARKER}=");
    let id = |entry: &[u8]| entry.strip_prefix(start.as_bytes()).is_some_and(&wanted);
    Ok(env.is_some_and(|env| env.split(|b| *b == 0).any(id)))
}

/// Ordner des Jobs, den dieser Prozess als Hülle umschließt. Ihre Umgebung ist gesperrt, die Aufrufzeile nicht.
fn wrapped_dir(pid: i32) -> io::Result<Option<PathBuf>> {
    let line = match read_proc(pid, "cmdline") {
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => return Ok(None),
        line => line?.unwrap_or_default(),
    };
    let mut args = line.split(|b| *b == 0).skip(1);
    let wrapper = args.next() == Some(JOB_COMMAND.as_bytes());
    Ok(args.next().filter(|_| wrapper).map(|dir| OsStr::from_bytes(dir).into()))
}

/// Der gemerkte Prozess, solange es ihn gibt. Nach seinem Ende kann seine Nummer jemand anderem gehören.
pub fn still_there(process: Exact) -> io::Result<Option<Exact>> {
    match exact(process.pid) {
        // Gesperrt ist mit der Einhängeoption hidepid nur, was jemand anderem gehört.
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => Ok(None),
        now => Ok(now?.filter(|now| now.start == process.start)),
    }
}

fn own_program(pid: i32, executable: &Path) -> io::Result<bool> {
    match std::fs::read_link(format!("/proc/{pid}/exe")) {
        Ok(path) => {
            let bytes = path.as_os_str().as_bytes();
            Ok(bytes.strip_suffix(b" (deleted)").unwrap_or(bytes) == executable.as_os_str().as_bytes())
        }
        // hide_from_jobs sperrt auch exe. Dann Aufrufpfad und den auf 15 Bytes begrenzten Kernelnamen vergleichen.
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => {
            let name = executable.file_name().unwrap_or_default().as_bytes();
            let comm = read_proc(pid, "comm")?.unwrap_or_default();
            let line = read_proc(pid, "cmdline")?.unwrap_or_default();
            Ok(comm.strip_suffix(b"\n") == Some(&name[..name.len().min(15)])
                && line.split(|b| *b == 0).next() == Some(executable.as_os_str().as_bytes()))
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound || e.raw_os_error() == Some(Errno::SRCH.raw_os_error()) => {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

/// Pro Job zählt die älteste Hülle: Ein Nachahmer aus dem Job startete erst nach ihr.
pub fn find_wrappers(jobs: &Path) -> io::Result<HashMap<String, Exact>> {
    let executable = std::env::current_exe()?;
    let mut found = HashMap::<String, Exact>::new();
    for (pid, process) in processes()? {
        if process.session != pid || process.zombie {
            continue;
        }
        let Some(dir) = wrapped_dir(pid)? else { continue };
        let Some(id) = dir.file_name().and_then(OsStr::to_str) else { continue };
        if dir == jobs.join(id)
            && own_program(pid, &executable)?
            && found.get(id).is_none_or(|old| process.start < old.start)
        {
            found.insert(id.into(), Exact { pid, start: process.start });
        }
    }
    Ok(found)
}

/// Startet die Hülle des Jobs und wartet auf deren eigene Sitzung. Vorher ist sie in /proc nicht verlässlich zu erkennen,
/// auch nicht an der Kennung: Sie fehlt, während ein Programm das nächste lädt. Der Job gälte dann als verloren.
/// Bei einem Fehler läuft nichts. Sonst wartet die Hülle auf `release`: Bis dahin muss vermerkt sein, welcher Prozess sie
/// ist, denn nur daran findet ein neu gestarteter Worker sie wieder.
pub fn spawn_job(command: &mut Command, job_id: &str) -> io::Result<(Child, Exact)> {
    let (mut child, pid) = {
        // Unter der Sperre: Sonst hielte ein anderer Job, der gerade endet, die neue Hülle für einen verwaisten Prozess.
        let mut started = started();
        let child = command.env(JOB_MARKER, job_id).stdin(Stdio::piped()).spawn()?;
        let pid = child.id().cast_signed();
        started.wrappers.insert(pid);
        (child, pid)
    };
    let deadline = Instant::now() + Duration::from_secs(10);
    let own_session = || rustix::process::getsid(Pid::from_raw(pid)).is_ok_and(|id| Some(id) == Pid::from_raw(pid));
    while matches!(child.try_wait(), Ok(None)) && Instant::now() < deadline {
        if own_session()
            && let Ok(Some(wrapper)) = exact(pid)
        {
            return Ok((child, wrapper));
        }
        thread::sleep(Duration::from_millis(1));
    }
    discard(child);
    Err(io::Error::other("Die Hülle des Jobs startet nicht."))
}

/// Gibt den Start des Programms frei. Scheitert das, ist die Hülle schon beendet und das Programm nie gestartet.
pub fn release(child: &mut Child) {
    if let Some(mut go) = child.stdin.take() {
        let _ = go.write_all(b"1");
    }
}

/// Beendet eine Hülle ohne Freigabe. Außer ihr läuft vom Job noch nichts.
pub fn discard(mut child: Child) {
    let _ = child.kill();
    collect_wrapper(child);
}

/// Räumt die beendete Hülle ab. Erst dann kann ihre Nummer neu vergeben werden, auch an die nächste Hülle. Vorher muss
/// `stop_job` gelungen sein, sonst wartet dieser Aufruf auf eine Hülle, die noch läuft.
pub fn collect_wrapper(child: Child) {
    let pid = child.id().cast_signed();
    collect_child(child, |started| _ = started.wrappers.remove(&pid));
}

/// Endete der Worker mitten im Beenden eines Jobs, blieb dessen Hülle angehalten zurück.
pub fn wake_wrapper(wrapper: Exact) {
    signal_exact(wrapper, Signal::CONT);
}

/// Woran die Prozesse eines Jobs zu erkennen sind
#[derive(Clone, Copy)]
pub struct Scope<'a> {
    pub job_id: &'a str,
    /// Erster Prozess der Sitzung, im Betrieb die Hülle
    pub session: Option<Exact>,
    /// Neben diesem Job läuft kein anderer. Dann endet mit ihm auch, was sich keinem Job zuordnen lässt.
    pub alone: bool,
}

struct Process {
    parent: i32,
    session: i32,
    stopped: bool,
    zombie: bool,
    ticks: u64,
    /// Startzeitpunkt seit dem Start des Rechners
    start: u64,
}

/// `None`, wenn es den Prozess nicht mehr gibt
fn read_process(pid: i32) -> io::Result<Option<Process>> {
    let Some(stat) = read_proc(pid, "stat")? else { return Ok(None) };
    let unreadable = || io::Error::new(io::ErrorKind::InvalidData, format!("/proc/{pid}/stat nicht lesbar"));
    parse_stat(&stat).map(Some).ok_or_else(unreadable)
}

fn parse_stat(stat: &[u8]) -> Option<Process> {
    // Der Programmname steht in Klammern und darf beliebige Bytes enthalten.
    let end = stat.iter().rposition(|b| *b == b')')?;
    let fields: Vec<&str> = std::str::from_utf8(&stat[end + 1..]).ok()?.split_whitespace().collect();
    if fields.len() < 20 {
        return None;
    }
    let number = |index: usize| fields.get(index).and_then(|f| f.parse::<u64>().ok()).unwrap_or(0);
    let id = |index: usize| i32::try_from(number(index)).unwrap_or(0);
    // Endet nur der Haupt-Thread, meldet der Kernel schon „Z“, während die übrigen Threads weiterlaufen.
    let zombie = fields[0] == "Z" && number(17) <= 1;
    let (ticks, start) = (number(11) + number(12), number(19));
    Some(Process { parent: id(1), session: id(3), stopped: fields[0] == "T", zombie, ticks, start })
}

/// Alle Prozesse oder ein Fehler, nie eine unvollständige Liste
fn processes() -> io::Result<HashMap<i32, Process>> {
    let mut all = HashMap::new();
    for entry in std::fs::read_dir("/proc")? {
        let Some(pid) = entry?.file_name().to_str().and_then(|name| name.parse().ok()) else { continue };
        match read_process(pid) {
            Ok(Some(process)) => _ = all.insert(pid, process),
            Ok(None) => {}
            // Mit der Einhängeoption hidepid sind Prozesse anderer Benutzer gesperrt. Die eigenen sind es nie.
            Err(e) if e.kind() == io::ErrorKind::PermissionDenied => {}
            Err(e) => return Err(e),
        }
    }
    match all.contains_key(&std::process::id().cast_signed()) {
        true => Ok(all),
        false => Err(io::Error::other("/proc zeigt den Worker selbst nicht")),
    }
}

/// Alle Prozesse und was davon der Worker selbst gestartet hat. Unter der Sperre, damit während des Lesens nichts davon
/// startet oder endet: Es gälte sonst als verwaist.
fn snapshot() -> io::Result<(HashMap<i32, Process>, Started)> {
    let started = started();
    Ok((processes()?, started.clone()))
}

/// Laufende Prozesse, auf die `wanted` zutrifft
fn alive(wanted: impl Fn(&Process) -> bool) -> io::Result<Vec<Exact>> {
    let all = processes()?;
    let found = all.iter().filter(|(_, process)| !process.zombie && wanted(process));
    Ok(found.map(|(&pid, process)| Exact { pid, start: process.start }).collect())
}

/// Vorfahren eines Prozesses, der nächste zuerst
fn ancestors<'a>(all: &'a HashMap<i32, Process>, process: &Process) -> impl Iterator<Item = i32> + use<'a> {
    // Wer später startete als sein Kind, trägt nur die Nummer des inzwischen beendeten Vorfahren.
    let older = move |pid: i32, start: u64| all.get(&pid).filter(|parent| parent.start <= start).map(|p| (pid, p));
    let first = older(process.parent, process.start);
    // Die Grenze schützt vor Kreisen, falls sich Prozessnummern während des Lesens ändern.
    std::iter::successors(first, move |(_, child)| older(child.parent, child.start)).map(|(pid, _)| pid).take(all.len())
}

/// Räumt beendete Prozesse ab, die an den Worker gefallen sind. Eigene Programme und Hüllen holt ihr Aufrufer ab.
fn reap(all: &HashMap<i32, Process>, started: &Started) {
    let own = std::process::id().cast_signed();
    let own_session = all.get(&own).map(|process| process.session);
    for (&pid, process) in all.iter().filter(|(_, process)| process.zombie && process.parent == own) {
        let kept = Some(process.session) == own_session || started.programs.contains(&process.session);
        if !kept && !started.wrappers.contains(&pid) {
            let _ = rustix::process::waitpid(Pid::from_raw(pid), WaitOptions::NOHANG);
        }
    }
}

/// Lebende Prozesse eines Jobs: gleiche Sitzung, Kennung in der Umgebung oder Nachkomme der Hülle. Läuft nur ein Job zur
/// selben Zeit, kommt dazu, was ohne Hülle an den Worker gefallen ist. Sonst bliebe unklar, wem es gehört.
pub fn of_job(scope: Scope) -> io::Result<JobProcesses> {
    let (all, started) = snapshot()?;
    members(scope, &all, &started)
}

fn members(scope: Scope, all: &HashMap<i32, Process>, started: &Started) -> io::Result<JobProcesses> {
    let own = std::process::id().cast_signed();
    let own_session = all.get(&own).map(|process| process.session);
    // Die Hülle führt die Sitzung ihres Jobs an. Bei jeder Suche neu prüfen: Eine übernommene Hülle holt der Worker nicht
    // selbst ab, ihre Nummer kann also jederzeit an einen fremden Prozess gehen. Fehlt der erste Prozess, ist auch offen,
    // wem die Sitzung gehört. Die eigenen Hüllen fehlen nie: Sie bleiben bis zum Abschluss des Jobs abzuholen.
    let session = scope.session.filter(|first| all.get(&first.pid).is_some_and(|now| now.start == first.start));
    let session = session.map(|first| first.pid).filter(|id| {
        let other_job =
            || wrapped_dir(*id).ok().flatten().is_some_and(|dir| dir.file_name() != Some(OsStr::new(scope.job_id)));
        *id > 1 && Some(*id) != own_session && !started.programs.contains(id) && !other_job()
    });
    // Der nächste bekannte Vorfahr entscheidet.
    let descends = |pid: i32, process: &Process| {
        let foreign = Some(process.session) != own_session && !started.programs.contains(&process.session);
        let decide = |id: i32| match id {
            _ if session == Some(id) => Some(true),
            _ if started.wrappers.contains(&id) || started.programs.contains(&id) => Some(false),
            _ if id == own => Some(foreign && scope.alone),
            _ => None,
        };
        std::iter::once(pid).chain(ancestors(all, process)).find_map(decide).unwrap_or(false)
    };
    reap(all, started);
    let mut found = JobProcesses { pids: Vec::new(), cpu_ticks: 0, session };
    for (&pid, process) in all.iter().filter(|(_, process)| !process.zombie) {
        let in_session = session == Some(process.session);
        let marked = || has_marker(pid, |id| id == scope.job_id.as_bytes());
        if pid != own && (in_session || descends(pid, process) || marked()?) {
            found.pids.push(pid);
            found.cpu_ticks += process.ticks;
        }
    }
    Ok(found)
}

/// Prozesse, die an den Worker gefallen sind und zu keinem Job nachweislich gehören
fn strays(all: &HashMap<i32, Process>, started: &Started) -> Vec<i32> {
    let own = std::process::id().cast_signed();
    let own_session = all.get(&own).map(|process| process.session);
    let marked = |pid: i32| has_marker(pid, |_| true).unwrap_or(false);
    let stray = |pid: i32, process: &Process| {
        let known = Some(process.session) == own_session
            || started.programs.contains(&process.session)
            || started.wrappers.contains(&pid);
        process.parent == own && !process.zombie && !known && !marked(pid)
    };
    all.iter().filter(|(pid, process)| stray(**pid, process)).map(|(pid, _)| *pid).collect()
}

/// Beendet alle Prozesse eines Jobs: erst sanft, nach der Schonfrist hart. `false`, wenn nach begrenzter Zeit noch welche
/// laufen, etwa weil ein Dateisystem sie im Kernel festhält. Dann darf der Job nicht als beendet gelten.
pub fn stop_job(scope: Scope, grace: Duration) -> bool {
    let ended = end_job(scope, grace, signal_exact);
    // Wer erst beim Beenden seiner Eltern an den Worker fiel, wird hier noch abgeräumt.
    if let Ok((all, started)) = snapshot() {
        reap(&all, &started);
        for pid in if scope.alone { Vec::new() } else { strays(&all, &started) } {
            let name = read_proc(pid, "comm").ok().flatten().unwrap_or_default();
            let name = String::from_utf8_lossy(&name);
            eprintln!("Warnung: Prozess {pid} ({}) läuft ohne Zuordnung zu einem Job weiter.", name.trim());
        }
    }
    ended
}

fn end_job(scope: Scope, grace: Duration, send: impl Sender) -> bool {
    let deadline = Instant::now() + grace;
    // Die Hülle endet zuletzt, sonst verlören ihre Nachkommen das Merkmal, an dem sie zu erkennen sind. Angehalten kann sie
    // kein Programm mehr starten und keinen Code mehr melden.
    // Bleibt unklar, was läuft, dann auch kein Signal: Es könnte die Hülle vor ihren Nachkommen treffen.
    let Ok((_, leader)) = targets(scope) else { return false };
    if let Some(leader) = leader {
        send(leader, Signal::STOP);
        let limit = Instant::now() + Duration::from_secs(1);
        let runs = || matches!(read_process(leader.pid), Ok(Some(p)) if !p.stopped && !p.zombie);
        while runs() && Instant::now() < limit {
            thread::sleep(Duration::from_millis(1));
        }
    }
    let others = || targets(scope).map(|(others, _)| others);
    others().into_iter().flatten().for_each(|process| send(process, Signal::TERM));
    while !others().is_ok_and(|left| left.is_empty()) && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(50));
    }
    let all = || targets(scope).map(|(others, leader)| others.into_iter().chain(leader).collect());
    // Lässt sich ein Nachkomme nicht beenden, bleibt auch die Hülle: Ohne sie wäre er beim nächsten Versuch nicht mehr
    // zu erkennen, und der Job gälte als beendet. Zweimal suchen, solange sie noch da ist: Einer einzelnen Suche kann ein
    // Prozess entgehen, dessen Elternprozess währenddessen endet.
    kill_repeatedly(others, send) && kill_repeatedly(others, send) && kill_repeatedly(all, send)
}

/// Prozesse des Jobs ohne seine Hülle und die Hülle. Eltern stehen vor Kindern: Endete ein Kind vor seiner Shell, startete
/// sie noch den nächsten Befehl.
fn targets(scope: Scope) -> io::Result<(Vec<Exact>, Option<Exact>)> {
    let (all, started) = snapshot()?;
    let JobProcesses { mut pids, session, .. } = members(scope, &all, &started)?;
    pids.sort_by_cached_key(|pid| ancestors(&all, &all[pid]).count());
    let exact = |pid: i32| Exact { pid, start: all[&pid].start };
    let (leader, others): (Vec<i32>, Vec<i32>) = pids.into_iter().partition(|pid| session == Some(*pid));
    Ok((others.into_iter().map(exact).collect(), leader.first().copied().map(exact)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shell(script: &str) -> (Output, Duration) {
        let began = Instant::now();
        let output = run(command("sh").args(["-c", script]), Duration::from_secs(300));
        (output, began.elapsed())
    }

    #[test]
    fn nothing_started_by_a_program_outlives_it() {
        let (output, _) = shell("sleep 30 & echo $!; set -m; sleep 30 & echo $!");
        let pids: Vec<i32> = output.out.lines().map(|line| line.parse().unwrap()).collect();
        assert_eq!(pids.len(), 2);
        let all = processes().unwrap();
        assert!(pids.iter().all(|pid| all.get(pid).is_none_or(|process| process.zombie)));
    }

    #[test]
    fn the_number_of_a_session_stays_taken_until_all_its_processes_ended() {
        let done = std::sync::atomic::AtomicBool::new(false);
        let released = thread::scope(|scope| {
            let watch = scope.spawn(|| {
                let mut released = 0;
                while !done.load(std::sync::atomic::Ordering::SeqCst) {
                    let programs = started().programs.clone();
                    for member in alive(|process| programs.contains(&process.session)).unwrap() {
                        let session = |pid| read_process(pid).unwrap().map(|process| (process.start, process.session));
                        let Some((_, first)) = session(member.pid) else { continue };
                        // Lebt das Mitglied auch danach noch, fehlte der erste Prozess zu früh.
                        let gone = programs.contains(&first) && session(first).is_none();
                        released += usize::from(gone && session(member.pid) == Some((member.start, first)));
                    }
                }
                released
            });
            for _ in 0..10 {
                assert!(shell("for i in $(seq 150); do sleep 600 & done").0.ok());
            }
            done.store(true, std::sync::atomic::Ordering::SeqCst);
            watch.join().unwrap()
        });
        assert_eq!(released, 0);
    }

    #[test]
    fn an_escaped_process_cannot_hold_up_the_worker() {
        let (output, took) = shell("echo da; setsid -f sleep 120");
        assert_eq!(output.out, "da\n");
        assert!(took < Duration::from_secs(60), "{took:?}");
    }

    /// Job wie in `jobs`, nur ohne Hülle. Auch nach einem gescheiterten Test bleibt davon nichts übrig.
    struct TestJob {
        id: String,
        child: Child,
    }

    impl TestJob {
        /// Kehrt zurück, sobald alle `count` Prozesse laufen.
        fn start(id: String, command: &mut Command, count: usize) -> Self {
            let job = TestJob { child: spawn_job(command, &id).unwrap().0, id };
            until(|| members_of(job.scope()).len() == count);
            job
        }

        fn shell(script: &str, count: usize) -> Self {
            Self::start(random().unwrap(), Command::new("setsid").args(["sh", "-c", script]), count)
        }

        fn session(&self) -> i32 {
            self.child.id().cast_signed()
        }

        fn scope(&self) -> Scope<'_> {
            Scope { job_id: &self.id, session: exact(self.session()).unwrap(), alone: false }
        }
    }

    impl Drop for TestJob {
        fn drop(&mut self) {
            end_job(self.scope(), Duration::ZERO, signal_exact);
            let mut started = started();
            let _ = self.child.wait();
            started.wrappers.remove(&self.session());
        }
    }

    /// Wartet auf ein Ereignis, das sicher eintritt. Die Frist beendet nur einen kaputten Test.
    fn until(done: impl Fn() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(120);
        while !done() {
            assert!(Instant::now() < deadline, "Ereignis bleibt aus");
            thread::sleep(Duration::from_millis(2));
        }
    }

    fn runs(pid: i32) -> bool {
        read_process(pid).unwrap().is_some_and(|process| !process.zombie)
    }

    fn members_of(scope: Scope) -> Vec<i32> {
        of_job(scope).unwrap().pids
    }

    fn folder() -> PathBuf {
        let folder = std::env::temp_dir().join(random().unwrap());
        private_dir(&folder).unwrap();
        folder
    }

    /// Beendet einen Job aus zwanzig Shells mit je einem `sleep`, auf das ein Folgebefehl wartet, und zählt die
    /// ausgeführten Folgebefehle. Nach jedem einzelnen Signal bekommt die Shell alle Zeit, darauf zu reagieren: So zählt
    /// nur die Reihenfolge, nicht die Rechnerlast. Eine zufällige fiele nur in einem von einer Million Läufen nicht auf.
    fn follow_up_commands(start: &str, before: &str, grace: Duration) -> usize {
        let folder = folder();
        let shell = format!("sleep 600; echo > {}/$n; sleep 600", folder.display());
        let script = format!("{before} for n in $(seq 20); do export n; {start} sh -c '{shell}' & done; wait");
        let job = TestJob::shell(&script, 41);
        let files = || std::fs::read_dir(&folder).unwrap().count();
        let slowly = |process: Exact, signal| {
            if process.pid == job.session() || (signal == Signal::TERM && !before.is_empty()) {
                return signal_exact(process, signal);
            }
            let all = processes().unwrap();
            let parent = all.get(&process.pid).map_or(0, |process| process.parent);
            // Nur die zwanzig Shells sind Kinder der äußeren und haben selbst eines mit Folgebefehl.
            let waiting = all.get(&parent).is_some_and(|process| process.parent == job.session());
            let before = files();
            signal_exact(process, signal);
            until(|| !runs(process.pid));
            until(|| !waiting || !runs(parent) || files() > before);
        };
        end_job(job.scope(), grace, slowly);
        drop(job);
        let count = files();
        std::fs::remove_dir_all(folder).unwrap();
        count
    }

    #[test]
    fn no_shell_of_a_cancelled_job_starts_its_next_command() {
        assert_eq!(follow_up_commands("", "", Duration::from_secs(60)), 0);
    }

    #[test]
    fn no_shell_that_ignores_the_first_signal_starts_its_next_command() {
        for start in ["", "setsid"] {
            assert_eq!(follow_up_commands(start, "trap '' TERM;", Duration::ZERO), 0, "{start}");
        }
    }

    #[test]
    fn a_shell_in_its_own_session_ends_before_its_children() {
        assert_eq!(follow_up_commands("setsid", "", Duration::from_secs(60)), 0);
    }

    #[test]
    fn processes_in_their_own_group_or_session_end_with_the_job() {
        let job = TestJob::shell("setsid sleep 600 & setsid sh -c 'sleep 600 & wait' & sleep 600 & wait", 5);
        let all = processes().unwrap();
        let sessions: HashSet<i32> = members_of(job.scope()).iter().map(|pid| all[pid].session).collect();
        assert_eq!(sessions.len(), 3);
        let began = Instant::now();
        stop_job(job.scope(), Duration::from_secs(60));
        assert!(began.elapsed() < Duration::from_secs(60), "erst hart beendet");
        assert!(members_of(job.scope()).is_empty());
    }

    #[test]
    fn other_jobs_and_the_worker_never_get_a_signal() {
        let folder = folder();
        std::fs::write(folder.join(JOB_COMMAND), "sleep 600 & wait").unwrap();
        // Eine Hülle ist an ihrer Aufrufzeile zu erkennen: PROGRAMM job ORDNER.
        let id = random().unwrap();
        let mut wrapper = Command::new("setsid");
        wrapper.args(["sh", JOB_COMMAND]).arg(folder.join(&id)).current_dir(&folder);
        let other = TestJob::start(id, &mut wrapper, 2);
        // Programm, das der Worker gerade selbst ausführt, wie in `run`
        let own = TestJob::start(random().unwrap(), command("sleep").arg("600"), 1);
        started().programs.insert(own.session());

        let hard = TestJob::shell("trap '' TERM; sleep 600 & wait", 2);
        stop_job(hard.scope(), Duration::ZERO);
        assert!(members_of(hard.scope()).is_empty());
        let job = TestJob::shell("sleep 600 & wait", 2);
        stop_job(job.scope(), Duration::from_secs(60));
        assert!(members_of(job.scope()).is_empty());
        // Nach einem Neustart kann die gemerkte Nummer jemand anderem gehören.
        let worker = rustix::process::getsid(None).unwrap().as_raw_nonzero().get();
        for stale in [-1, 0, 1, worker, own.session(), other.session()] {
            let start = read_process(stale).unwrap().map_or(0, |process| process.start);
            let scope = Scope { session: Some(Exact { pid: stale, start }), ..job.scope() };
            assert!(members_of(scope).is_empty(), "{stale}");
            end_job(scope, Duration::ZERO, |process, _| panic!("Signal an {process:?}"));
        }
        assert_eq!((members_of(other.scope()).len(), runs(own.session())), (2, true));

        stop_job(other.scope(), Duration::from_secs(60));
        assert!(members_of(other.scope()).is_empty());
        started().programs.remove(&own.session());
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_process_with_a_reused_number_gets_no_signal() {
        let job = TestJob::shell("exec sleep 600", 1);
        let pid = job.session();
        let start = read_process(pid).unwrap().unwrap().start;
        // Die Liste stammt von einem früheren Prozess mit derselben Nummer.
        signal_exact(Exact { pid, start: start - 1 }, Signal::KILL);
        thread::sleep(Duration::from_millis(300));
        assert!(runs(pid));
        signal_exact(Exact { pid, start }, Signal::KILL);
        until(|| !runs(pid));
    }

    #[test]
    fn a_number_reused_before_the_next_search_gets_no_signal() {
        let stranger = TestJob::shell("sleep 600 & wait", 2);
        let Exact { pid, start } = exact(stranger.session()).unwrap().unwrap();
        // Die gemerkte Hülle trug dieselbe Nummer und ist nicht mehr da.
        let scope = Scope { job_id: "weg", session: Some(Exact { pid, start: start - 1 }), alone: false };
        assert!(members_of(scope).is_empty());
        assert!(end_job(scope, Duration::ZERO, |process, _| panic!("Signal an {process:?}")));
        assert_eq!(members_of(stranger.scope()).len(), 2);
    }

    #[test]
    fn a_session_whose_wrapper_is_gone_belongs_to_nobody_known() {
        // Nach dem Ende einer übernommenen Hülle bekam ein fremder Dienst ihre Nummer, und dessen erster Prozess endete.
        let mut first = Command::new("setsid");
        first.args(["sh", "-c", "sleep 600 > /dev/null & echo $!"]).stdout(Stdio::piped());
        // Unter der Sperre: Sonst holt ein anderer Test den beendeten Prozess als verwaist ab (`reap`).
        let lock = started();
        let first = first.spawn().unwrap();
        let pid = first.id().cast_signed();
        let output = first.wait_with_output();
        drop(lock);
        let stranger = String::from_utf8(output.unwrap().stdout).unwrap().trim().parse().unwrap();
        let scope = Scope { job_id: "weg", session: Some(Exact { pid, start: 1 }), alone: false };
        let ended = end_job(scope, Duration::ZERO, signal_exact);
        let survived = runs(stranger);
        signal_exact(exact(stranger).unwrap().unwrap_or(Exact { pid: stranger, start: 0 }), Signal::KILL);
        assert!(ended && survived);
    }

    #[test]
    fn a_wrapper_outlives_what_cannot_be_ended_and_the_attempt_is_limited() {
        let job = TestJob::shell("env -i setsid sleep 600 & wait", 2);
        let stuck = |process: Exact, signal| {
            if process.pid == job.session() {
                signal_exact(process, signal);
            }
        };
        let began = Instant::now();
        assert!(!end_job(job.scope(), Duration::ZERO, stuck));
        assert!(began.elapsed() < Duration::from_secs(300));
        assert_eq!(members_of(job.scope()).len(), 2);
        assert!(end_job(job.scope(), Duration::ZERO, signal_exact));
        assert!(members_of(job.scope()).is_empty());
    }

    #[test]
    fn a_program_name_may_contain_any_bytes() {
        let rest = b") Z 7 1 9 0 -1 0 0 0 0 0 3 4 0 0 20 0 THREADS 0 42 0";
        let stat = |threads: &str| {
            let rest = String::from_utf8_lossy(rest).replace("THREADS", threads);
            [b"5 (a) \xff\n(b", rest.as_bytes()].concat()
        };
        let process = parse_stat(&stat("1")).unwrap();
        assert_eq!((process.parent, process.session, process.ticks, process.start), (7, 9, 7, 42));
        assert!(process.zombie);
        assert!(!parse_stat(&stat("2")).unwrap().zombie);
        assert!(parse_stat(b"5 (abgeschnitten) S 7").is_none());
    }

    #[test]
    fn a_younger_process_is_no_ancestor() {
        let process = |parent, start| Process { parent, session: 0, stopped: false, zombie: false, ticks: 0, start };
        let all = HashMap::from([(1, process(0, 0)), (5, process(1, 10)), (6, process(5, 10)), (7, process(6, 9))]);
        assert_eq!(ancestors(&all, &all[&6]).collect::<Vec<_>>(), [5, 1]);
        assert_eq!(ancestors(&all, &all[&7]).count(), 0);
    }

    #[test]
    fn a_started_job_is_visible_at_once() {
        let missed = |thread: usize| {
            let start = |number: usize| {
                let id = format!("sichtbar-{thread}-{number}");
                // Lange genug für jede Rechnerlast: Ein schon beendeter Prozess fehlte zu Recht.
                let (mut child, first) = spawn_job(Command::new("setsid").args(["sleep", "600"]), &id).unwrap();
                let scope = Scope { job_id: &id, session: Some(first), alone: false };
                let visible = members_of(scope).contains(&first.pid);
                let alive = runs(first.pid);
                child.kill().unwrap();
                collect_wrapper(child);
                (!visible).then(|| format!("{id}: läuft {alive}"))
            };
            (0..400).filter_map(start).collect::<Vec<_>>()
        };
        let threads: Vec<_> = (0..16).map(|number| thread::spawn(move || missed(number))).collect();
        let missed: Vec<_> = threads.into_iter().flat_map(|thread| thread.join().unwrap()).collect();
        assert!(missed.is_empty(), "nicht gefunden: {missed:?}");
    }
}
