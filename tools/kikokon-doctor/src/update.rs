//! Vergleicht dieses Programm mit dem im Wächter-Container und übernimmt es auf Wunsch von dort.

use std::{
    env,
    fs::{self, File, Metadata, OpenOptions},
    io::{self, Read, Write},
    os::unix::{
        fs::{MetadataExt, OpenOptionsExt, PermissionsExt, fchown},
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{self, Command, ExitStatus, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

use rustix::{
    fs::{Access, access, getxattr},
    io::Errno,
    process::{Pid, Signal, WaitId, WaitIdOptions, geteuid, kill_process_group, waitid},
};
use serde_json::{Value, json};

use crate::{
    config::{Config, DockerAddr},
    docker::Docker,
    protocol::Ergebnis,
    repair::{Options, Outcome, confirmed, failed},
    stand::{EIGENES, Stand, trennen},
};

/// Ort des Programms im Wächter-Image
const PFAD: &str = "/usr/local/bin/kikokon";
/// Das Programm hat wenige MiB. Die Grenze schützt nur vor einer unsinnig großen Datei.
const MAX: u64 = 128 << 20;

pub enum Vergleich {
    Aktuell,
    Abweichend { hier: Stand, dort: Stand, schritt: String },
    NichtVergleichbar(String),
}

pub fn vergleichen(config: &Config) -> Vergleich {
    let docker = config.docker.clone().map(|addr| Docker::new(addr, config.timeout));
    match laden(config, docker).and_then(|dort| {
        let hier = eigenes().map_err(|error| format!("Eigenes Programm nicht lesbar ({})", error.kind()))?;
        Ok((hier, dort))
    }) {
        Err(grund) => Vergleich::NichtVergleichbar(grund),
        Ok((hier, dort)) => match (trennen(&hier), trennen(&dort)) {
            ((a, _), (b, _)) if a == b => Vergleich::Aktuell,
            ((_, hier), (_, dort)) => {
                let schritt = match &config.docker {
                    Some(DockerAddr::Unix(_)) if !config.readonly => "Aktualisieren mit: kikokon doctor update".into(),
                    _ => VON_HAND.into(),
                };
                Vergleich::Abweichend { hier, dort, schritt }
            }
        },
    }
}

/// Für Docker über das Netz und nur lesenden Betrieb. Kein fertiger Befehl: Er könnte einen anderen Wächter mit demselben Namen erreichen.
const VON_HAND: &str = "Das Programm muss auf dem Rechner mit dem Wächter geholt und von Hand ersetzt werden, siehe \
     https://github.com/kikokon/kikokon/blob/main/deploy/waechter/README.md#programm-von-hand-ersetzen";

/// Pfad als ein Wort für die Shell
fn shell(pfad: &Path) -> String {
    let text = pfad.display().to_string();
    if text.bytes().all(|b| b.is_ascii_alphanumeric() || b"/._+-".contains(&b)) {
        return text;
    }
    format!("'{}'", text.replace('\'', r"'\''"))
}

impl Vergleich {
    fn meldung(&self) -> String {
        match self {
            Self::Aktuell => "Gleiches Programm wie im Wächter-Container".into(),
            Self::Abweichend { hier, dort, .. } => {
                format!("Dieses Programm ({hier}) weicht vom Programm im Wächter-Container ab ({dort})")
            }
            Self::NichtVergleichbar(grund) => format!("nicht vergleichbar: {grund}"),
        }
    }

    pub fn text(&self) -> String {
        let zeile = format!("{:<15} {:<28} {}\n", "HINWEIS", "programm", self.meldung());
        match self {
            Self::Aktuell => String::new(),
            Self::Abweichend { schritt, .. } => {
                format!("{zeile}{:<15} → {schritt} (Runbook #programm-aktualisieren)\n", "")
            }
            Self::NichtVergleichbar(_) => zeile,
        }
    }

    pub fn json(&self) -> Value {
        let stand = match self {
            Self::Aktuell => "aktuell",
            Self::Abweichend { .. } => "abweichend",
            Self::NichtVergleichbar(_) => "nicht_vergleichbar",
        };
        let mut out = json!({"stand": stand, "meldung": self.meldung()});
        if let Self::Abweichend { schritt, .. } = self {
            out["naechster_schritt"] = schritt.as_str().into();
            out["runbook"] = "programm-aktualisieren".into();
        }
        out
    }
}

fn eigenes() -> io::Result<Vec<u8>> {
    fs::read(EIGENES)
}

/// Holt das Programm aus dem Wächter-Container. Das Zeitlimit gilt für alles zusammen: Eine Antwort, die nur tropft, hielte
/// sonst `check` samt fertigem Befund auf.
fn laden(config: &Config, docker: Option<Docker>) -> Result<Vec<u8>, String> {
    let docker = docker.ok_or("Docker ist nicht konfiguriert")?;
    let name = config.waechter.clone();
    // Bei einer Überschreitung endet der Thread mit dem Programm.
    mit_frist(config.timeout, move || abrufen(&docker, &name)).unwrap_or_else(|| Err("Zeitlimit erreicht".into()))
}

fn mit_frist<T: Send + 'static>(frist: Duration, arbeit: impl FnOnce() -> T + Send + 'static) -> Option<T> {
    let (senden, empfangen) = mpsc::channel();
    thread::Builder::new().spawn(move || senden.send(arbeit())).ok()?;
    empfangen.recv_timeout(frist).ok()
}

fn abrufen(docker: &Docker, name: &str) -> Result<Vec<u8>, String> {
    match docker.list(name)?.iter().find(|container| container.name() == name) {
        None => Err(format!("Container {name} gibt es nicht")),
        Some(container) if container.state != "running" => Err(format!("Container {name} läuft nicht")),
        Some(_) => docker.read(name, PFAD, MAX),
    }
}

pub fn update(config: &Config, options: &Options) -> Outcome {
    ersetzen(config, options).unwrap_or_else(failed)
}

fn ersetzen(config: &Config, options: &Options) -> Result<Outcome, String> {
    let ziel = Ziel::finden(config)?;
    let docker = quelle(config, &ziel)?;
    let neu = laden(config, Some(docker)).map_err(|grund| format!("Programme nicht vergleichbar: {grund}"))?;
    let alt = eigenes().map_err(|error| ziel.fehler(&error))?;
    let ((code_alt, hier), (code_neu, dort)) = (trennen(&alt), trennen(&neu));
    if code_alt == code_neu {
        return Ok((Ergebnis::Ok, format!("Das Programm ist aktuell ({hier})")));
    }
    println!("Dieses Programm: {hier}\nIm Wächter:      {dort}");
    if dort.datum < hier.datum {
        println!("Achtung: Das Programm im Wächter ist älter oder ohne Baudatum. Zuerst den Wächter aktualisieren.");
    }
    println!("{} wird ersetzt, das bisherige bleibt als {} liegen.", ziel.exe.display(), ziel.alt.display());
    ziel.rechte()?;
    if options.dry_run {
        return Ok((Ergebnis::Ok, "Nur angezeigt".into()));
    }
    if !confirmed(options, "Programm ersetzen?") {
        return Ok((Ergebnis::Abgebrochen, "Nicht bestätigt".into()));
    }
    let fehler = |error| ziel.fehler(&error);
    // Der Ordner selbst dient als Sperre, so bleibt keine Datei zurück. Sie gilt bis zum Ende dieser Funktion.
    let sperre = File::open(&ziel.dir).map_err(fehler)?;
    sperre.try_lock().map_err(|_| "Es läuft schon ein anderes Update. Nichts geändert.")?;
    // Während der Rückfrage kann sich alles geändert haben.
    ziel.rechte()?;
    let neue = Entwurf::schreiben(&ziel, &neu).map_err(fehler)?;
    startet(&neue.pfad, config.timeout)
        .map_err(|grund| format!("Das neue Programm startet hier nicht ({grund}). Das bisherige bleibt."))?;
    let kopie = Entwurf::schreiben(&ziel, &alt).map_err(fehler)?;
    for entwurf in [&kopie, &neue] {
        entwurf.angleichen(&ziel).map_err(fehler)?;
    }
    // Der Starttest kann Sekunden dauern. Deshalb unmittelbar vor dem Austausch noch einmal, danach folgt nur noch `rename`.
    ziel.rechte()?;
    kopie.umbenennen(&ziel.alt).map_err(fehler)?;
    neue.umbenennen(&ziel.exe).map_err(fehler)?;
    // Der Austausch ist schon gelungen. Das hier sichert ihn nur zusätzlich gegen einen Stromausfall.
    let _ = sperre.sync_all();
    let (exe, alt) = (shell(&ziel.exe), shell(&ziel.alt));
    let sudo = if geteuid().is_root() { "sudo " } else { "" };
    Ok((Ergebnis::Ok, format!("Programm ersetzt ({dort}). Zurück zum bisherigen: {sudo}mv -f -- {alt} {exe}")))
}

/// Was von hier kommt, wird ausgeführt. Deshalb nur der Socket dieses Rechners, nie eine ungesicherte Netzverbindung.
fn quelle(config: &Config, ziel: &Ziel) -> Result<Docker, String> {
    let Some(addr @ DockerAddr::Unix(socket)) = &config.docker else {
        return Err(format!(
            "update übernimmt Programme nur über einen Unix-Socket dieses Rechners, nicht über das Netz. {VON_HAND}"
        ));
    };
    // Nur für den Hinweis auf den nötigen Aufruf. Andere Fehler meldet der Abruf, und wem er traut, prüft er an der offenen Verbindung.
    match access(socket, Access::READ_OK | Access::WRITE_OK).map_err(io::Error::from) {
        Err(error) if error.kind() == io::ErrorKind::PermissionDenied => {
            Err(format!("Für den Docker-Socket {} fehlen die Rechte. {}", socket.display(), ziel.aufruf()))
        }
        _ => Ok(Docker::new(addr.clone(), config.timeout).nur_gepruefte()),
    }
}

/// Die eigene Programmdatei mit Ordner, Besitzer und Rechten
struct Ziel {
    exe: PathBuf,
    alt: PathBuf,
    dir: PathBuf,
    meta: Metadata,
    /// Benutzer eines Docker-Dienstes ohne root. Nur für den Hinweis, geprüft wird die offene Verbindung.
    ohne_root: Option<u32>,
}

impl Ziel {
    fn finden(config: &Config) -> Result<Self, String> {
        let unklar = |error: io::Error| format!("Eigene Programmdatei nicht gefunden ({})", error.kind());
        // Linux nennt hier den wirklichen Ort ohne symbolische Links.
        let exe = env::current_exe().map_err(unklar)?;
        let meta = fs::symlink_metadata(&exe).map_err(unklar)?;
        let dir = exe.parent().unwrap_or("/".as_ref()).to_owned();
        let mut alt = exe.clone().into_os_string();
        alt.push(".alt");
        let ohne_root = match &config.docker {
            Some(DockerAddr::Unix(socket)) => fs::metadata(socket).ok().map(|meta| meta.uid()).filter(|uid| *uid != 0),
            _ => None,
        };
        let ziel = Self { alt: alt.into(), dir, exe, meta, ohne_root };
        ziel.unveraendert()?;
        Ok(ziel)
    }

    /// Am Platz liegt noch die Datei, die gerade läuft, mit demselben Besitzer und denselben Rechten wie am Anfang.
    fn unveraendert(&self) -> Result<(), String> {
        let (exe, kennung) = (self.exe.display(), |meta: &Metadata| (meta.dev(), meta.ino()));
        let platz = match (fs::symlink_metadata(&self.exe), fs::metadata(EIGENES)) {
            (Ok(platz), Ok(laufend)) if kennung(&platz) == kennung(&laufend) => platz,
            _ => return Err(format!("{exe} wurde inzwischen ersetzt. Bitte erneut aufrufen.")),
        };
        let besitz = |meta: &Metadata| (meta.uid(), meta.gid(), meta.mode());
        if besitz(&platz) != besitz(&self.meta) {
            return Err(format!(
                "Besitzer oder Rechte von {exe} wurden inzwischen geändert. Bitte erneut aufrufen. Das bisherige Programm bleibt."
            ));
        }
        Ok(())
    }

    fn aufruf(&self) -> String {
        let (exe, update) = (shell(&self.exe), "sh -c 'set -a; . /etc/kikokon/doctor.env; exec \"$0\" doctor update'");
        let Some(uid) = self.ohne_root else {
            return format!("Nötiger Aufruf: sudo {update} {exe}. Nichts geändert.");
        };
        // Als root traut `update` nur Diensten von root. Deshalb braucht dieser Benutzer ein eigenes Programm. Hat er schon
        // eines, darf der Aufruf es nicht überschreiben, auch wenn es erst nach dieser Ausgabe dazukommt.
        let vorhanden = env::home_dir().is_some_and(|home| home.join(".local/bin/kikokon").symlink_metadata().is_ok());
        let sudo = match File::open(&self.exe) {
            Ok(_) => "",
            Err(_) => "sudo ",
        };
        let kopieren = if vorhanden {
            String::new()
        } else {
            format!(
                "mkdir -p -m 0755 ~/.local/bin && {{ test -e ~/.local/bin/kikokon || {sudo}install -m 0755 -o \"$(id -u)\" \
                 -g \"$(id -g)\" {exe} ~/.local/bin/kikokon; }} && "
            )
        };
        format!(
            "Docker läuft hier ohne root (UID {uid}), sudo hilft deshalb nicht. Nötiger Aufruf als dieser Benutzer, mit dem \
             Programm im eigenen Ordner: {kopieren}{update} ~/.local/bin/kikokon. Nichts geändert."
        )
    }

    /// Prüft vor jeder Änderung, ob der Austausch erlaubt ist und niemand sonst dabei Dateien unterschieben kann.
    fn rechte(&self) -> Result<(), String> {
        self.unveraendert()?;
        let ich = geteuid().as_raw();
        for dir in self.dir.ancestors() {
            let meta = fs::symlink_metadata(dir).map_err(|error| self.fehler(&error))?;
            let name = dir.display();
            if ![0, ich].contains(&meta.uid()) {
                let uid = meta.uid();
                return Err(format!(
                    "{name} gehört einem anderen Benutzer (UID {uid}). Bitte als dieser Benutzer aufrufen oder das \
                     Programm nach /usr/local/bin legen. Nichts geändert."
                ));
            }
            // Mit gesetztem Sticky-Bit (/tmp) kann niemand fremde Dateien ersetzen.
            let wer = match meta.mode() {
                mode if mode & 0o1000 != 0 => continue,
                mode if mode & 0o002 != 0 => "für alle",
                mode if mode & 0o020 == 0 => continue,
                _ if meta.gid() != 0 => "für eine Gruppe",
                // Mit einer ACL steht an dieser Stelle die Obergrenze für alle zusätzlichen Einträge, nicht nur für die Gruppe.
                _ if self.hat(dir, ACL)? => "über eine ACL für andere",
                _ => continue,
            };
            return Err(format!(
                "{name} ist {wer} beschreibbar. Bitte zuerst die Rechte ändern (chmod go-w). Nichts geändert."
            ));
        }
        access(&self.dir, Access::WRITE_OK | Access::EXEC_OK).map_err(|error| self.fehler(&error.into()))?;
        if ich != 0 && ich != self.meta.uid() {
            return Err(self.fehler(&io::ErrorKind::PermissionDenied.into()));
        }
        // Eine neue Datei hätte diese Rechte nicht oder bekäme fremde dazu. Nachbauen wäre heikel, deshalb von Hand.
        for (pfad, attribut, was) in [
            (&self.exe, ACL, "eine erweiterte ACL"),
            (&self.exe, "security.capability", "Capabilities"),
            (&self.dir, "system.posix_acl_default", "eine Standard-ACL"),
        ] {
            if self.hat(pfad, attribut)? {
                return Err(format!(
                    "{} hat {was}. Das kann update nicht übernehmen. Bitte entfernen (setfacl -b, setfacl -k oder setcap -r) \
                     oder das Programm von Hand ersetzen. Das bisherige bleibt.",
                    pfad.display()
                ));
            }
        }
        Ok(())
    }

    fn hat(&self, pfad: &Path, attribut: &str) -> Result<bool, String> {
        attribut_vorhanden(pfad, attribut).map_err(|error| self.fehler(&error))
    }

    fn fehler(&self, error: &io::Error) -> String {
        if error.kind() == io::ErrorKind::PermissionDenied && !geteuid().is_root() {
            return format!("Für {} fehlen die Rechte. {}", self.exe.display(), self.aufruf());
        }
        format!("{} lässt sich nicht ersetzen ({}). Das bisherige Programm bleibt.", self.exe.display(), error.kind())
    }
}

const ACL: &str = "system.posix_acl_access";

/// Dateisysteme ohne ACL oder erweiterte Attribute haben auch keine, die verloren gehen könnten.
fn attribut_vorhanden(pfad: &Path, attribut: &str) -> io::Result<bool> {
    match getxattr(pfad, attribut, &mut [0u8; 0][..]) {
        Ok(_) => Ok(true),
        Err(Errno::NODATA | Errno::OPNOTSUPP) => Ok(false),
        Err(error) => Err(error.into()),
    }
}

/// Vollständig geschriebene Datei unter vorläufigem Namen. Ohne `umbenennen` verschwindet sie wieder.
struct Entwurf {
    pfad: PathBuf,
}

impl Entwurf {
    fn schreiben(ziel: &Ziel, inhalt: &[u8]) -> io::Result<Self> {
        let nummer = jiff::Timestamp::now().as_nanosecond();
        let pfad = ziel.dir.join(format!(".kikokon.neu-{}-{nummer}", process::id()));
        // `create_new` folgt keinem Link und nimmt keine vorhandene Datei. Bis zum Angleichen darf niemand sonst hinein.
        let mut datei = OpenOptions::new().write(true).create_new(true).mode(0o700).open(&pfad)?;
        let entwurf = Self { pfad };
        datei.write_all(inhalt)?;
        datei.sync_all()?;
        Ok(entwurf)
    }

    /// Übernimmt Besitzer und Rechte des bisherigen Programms.
    fn angleichen(&self, ziel: &Ziel) -> io::Result<()> {
        let datei = File::open(&self.pfad)?;
        let meta = datei.metadata()?;
        if (meta.uid(), meta.gid()) != (ziel.meta.uid(), ziel.meta.gid()) {
            fchown(&datei, Some(ziel.meta.uid()), Some(ziel.meta.gid()))?;
        }
        // Erst nach dem Besitzer: Dessen Wechsel kann Rechte entfernen.
        datei.set_permissions(fs::Permissions::from_mode(ziel.meta.mode() & 0o7777))?;
        datei.sync_all()
    }

    /// `rename` ersetzt das Ziel unteilbar, auch einen Link an dieser Stelle.
    fn umbenennen(self, platz: &Path) -> io::Result<()> {
        // Nach dem Umbenennen gibt es den vorläufigen Namen nicht mehr, `drop` findet dann nichts.
        fs::rename(&self.pfad, platz)
    }
}

impl Drop for Entwurf {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.pfad);
    }
}

/// Startet das Programm zur Probe. Prozessende und Ausgabe teilen sich die Frist, danach endet die ganze Prozessgruppe.
fn startet(pfad: &Path, timeout: Duration) -> Result<(), String> {
    let text = |error: io::Error| error.kind().to_string();
    let ende = Instant::now() + timeout;
    let mut child = Command::new(pfad)
        .arg("--version")
        .env_clear()
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()
        .map_err(text)?;
    let gruppe = Pid::from_child(&child);
    let stdout = child.stdout.take();
    let rest = || ende.saturating_duration_since(Instant::now());
    let ausgabe = mit_frist(rest(), move || {
        let mut ausgabe = Vec::new();
        stdout.map(|stdout| stdout.take(4096).read_to_end(&mut ausgabe));
        ausgabe
    });
    // Nur nachsehen, nicht abholen: Bis dahin kann keine fremde Prozessgruppe dieselbe Nummer bekommen.
    let nachsehen = WaitIdOptions::EXITED | WaitIdOptions::NOHANG | WaitIdOptions::NOWAIT;
    while !rest().is_zero() && matches!(waitid(WaitId::Pid(gruppe), nachsehen), Ok(None)) {
        thread::sleep(Duration::from_millis(20));
    }
    let abgelaufen = ausgabe.is_none() || rest().is_zero();
    let _ = kill_process_group(gruppe, Signal::KILL);
    let status = child.wait().map_err(text)?;
    match ausgabe {
        Some(ausgabe) if !abgelaufen => geprueft(status, &ausgabe),
        _ => Err("Zeitlimit erreicht".into()),
    }
}

fn geprueft(status: ExitStatus, ausgabe: &[u8]) -> Result<(), String> {
    match status.success() {
        false => Err(status.to_string()),
        true if !ausgabe.starts_with(b"kikokon ") => Err("unerwartete Antwort".into()),
        true => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dateisystem_ohne_acl_ist_kein_fehler() {
        for attribut in [ACL, "system.posix_acl_default", "security.capability"] {
            assert!(!attribut_vorhanden("/proc/version".as_ref(), attribut).unwrap(), "{attribut}");
        }
        assert!(attribut_vorhanden("/gibt/es/nicht".as_ref(), ACL).is_err());
    }
}
