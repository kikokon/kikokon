//! Commit und Baudatum. Der Image-Bau hängt sie erst nach dem Übersetzen als letzte Zeile an die Programmdatei
//! (`deploy/waechter/Dockerfile`). So bleibt das Übersetzen im Zwischenspeicher, und zwei Dateien lassen sich ohne diese
//! Angaben vergleichen.

use std::{
    fmt,
    fs::File,
    io::{self, Read, Seek, SeekFrom},
    sync::OnceLock,
};

/// Die laufende Datei, auch wenn sie inzwischen ersetzt wurde.
pub const EIGENES: &str = "/proc/self/exe";

const MARKE: &[u8] = b"\nKIKOKON-STAND ";
/// Länger ist die angehängte Zeile nie.
const ENDE: usize = 256;

#[derive(Debug, Default, PartialEq)]
pub struct Stand {
    pub commit: Option<String>,
    /// `JJJJ-MM-TT`, deshalb als Text vergleichbar
    pub datum: Option<String>,
}

impl fmt::Display for Stand {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        let commit = self.commit.as_deref().map_or("unbekannt", |commit| &commit[..commit.len().min(12)]);
        write!(f, "Commit {commit}, gebaut {}", self.datum.as_deref().unwrap_or("unbekannt"))
    }
}

/// Trennt das eigentliche Programm von der angehängten Zeile. Was darin unerwartet ist, gilt als unbekannt.
pub fn trennen(datei: &[u8]) -> (&[u8], Stand) {
    let ab = datei.len().saturating_sub(ENDE);
    let Some(at) = datei[ab..].windows(MARKE.len()).rposition(|teil| teil == MARKE) else {
        return (datei, Stand::default());
    };
    let zeile = String::from_utf8_lossy(&datei[ab + at + MARKE.len()..]);
    let wert = |name| zeile.split_whitespace().find_map(|teil| teil.strip_prefix(name)).map(str::to_owned);
    let stand = Stand {
        commit: wert("commit=").filter(|c| (7..=64).contains(&c.len()) && c.bytes().all(|b| b.is_ascii_hexdigit())),
        datum: wert("datum=").filter(|d| d.len() == 10 && d.bytes().all(|b| b.is_ascii_digit() || b == b'-')),
    };
    (&datei[..ab + at], stand)
}

/// Version, Commit und Baudatum dieses Programms.
pub fn version() -> &'static str {
    static VERSION: OnceLock<String> = OnceLock::new();
    VERSION.get_or_init(|| {
        let stand = ende().map(|ende| trennen(&ende).1).unwrap_or_default();
        format!("{} ({stand})", env!("CARGO_PKG_VERSION"))
    })
}

fn ende() -> io::Result<Vec<u8>> {
    let mut datei = File::open(EIGENES)?;
    let laenge = datei.metadata()?.len();
    datei.seek(SeekFrom::Start(laenge.saturating_sub(ENDE as u64)))?;
    let mut ende = Vec::new();
    datei.read_to_end(&mut ende)?;
    Ok(ende)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trennt_programm_und_stand() {
        let (programm, stand) = trennen(b"ELF\nKIKOKON-STAND commit=0123456789abcdef datum=2026-01-02\n");
        assert_eq!((programm, stand.to_string().as_str()), (&b"ELF"[..], "Commit 0123456789ab, gebaut 2026-01-02"));
    }

    #[test]
    fn fehlende_und_unerwartete_angaben_sind_unbekannt() {
        for zeile in ["", "commit=unbekannt datum=", "commit=\u{1b}[31mrot datum=morgen-frueh", "datum=2026-01-020"] {
            let datei = format!("ELF\nKIKOKON-STAND {zeile}\n");
            assert_eq!(trennen(datei.as_bytes()), (&b"ELF"[..], Stand::default()), "{zeile}");
        }
        assert_eq!(trennen(b"ELF"), (&b"ELF"[..], Stand::default()));
        // Weiter vorn gehört der Text zum Programm.
        let lang = [b"\nKIKOKON-STAND commit=0123456789 ".as_slice(), &[b'x'; ENDE]].concat();
        assert_eq!(trennen(&lang), (lang.as_slice(), Stand::default()));
    }
}
