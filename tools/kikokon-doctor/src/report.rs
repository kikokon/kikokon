//! Ergebnis von `doctor check`, Vertrag: `contracts/doctor/`.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Stufe {
    Ok,
    Warnung,
    Fehler,
    NichtPruefbar,
}

impl Stufe {
    fn label(self) -> &'static str {
        match self {
            Self::Ok => "OK",
            Self::Warnung => "WARNUNG",
            Self::Fehler => "FEHLER",
            Self::NichtPruefbar => "NICHT PRÜFBAR",
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Punkt {
    pub id: String,
    pub stufe: Stufe,
    pub meldung: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub naechster_schritt: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub runbook: Option<&'static str>,
}

impl Punkt {
    pub fn ok(id: impl Into<String>, meldung: impl Into<String>) -> Self {
        Self { id: id.into(), stufe: Stufe::Ok, meldung: meldung.into(), naechster_schritt: None, runbook: None }
    }

    pub fn neu(
        id: impl Into<String>,
        stufe: Stufe,
        meldung: impl Into<String>,
        schritt: impl Into<String>,
        runbook: &'static str,
    ) -> Self {
        Self {
            id: id.into(),
            stufe,
            meldung: meldung.into(),
            naechster_schritt: Some(schritt.into()),
            runbook: Some(runbook),
        }
    }
}

#[derive(Debug)]
pub struct Report {
    pub punkte: Vec<Punkt>,
}

impl Report {
    pub fn stufe(&self) -> Stufe {
        [Stufe::Fehler, Stufe::Warnung, Stufe::NichtPruefbar]
            .into_iter()
            .find(|stufe| self.punkte.iter().any(|punkt| punkt.stufe == *stufe))
            .unwrap_or(Stufe::Ok)
    }

    pub fn exit_code(&self) -> u8 {
        match self.stufe() {
            Stufe::Ok => 0,
            Stufe::Warnung => 1,
            Stufe::Fehler => 2,
            Stufe::NichtPruefbar => 3,
        }
    }

    pub fn json(&self) -> serde_json::Value {
        serde_json::json!({
            "version": 1,
            "stufe": self.stufe(),
            "exit_code": self.exit_code(),
            "punkte": self.punkte,
        })
    }

    pub fn text(&self) -> String {
        let mut out = String::new();
        for punkt in &self.punkte {
            out += &format!("{:<15} {:<28} {}\n", punkt.stufe.label(), punkt.id, punkt.meldung);
            if let Some(schritt) = &punkt.naechster_schritt {
                let anker = punkt.runbook.map(|anker| format!(" (Runbook #{anker})")).unwrap_or_default();
                out += &format!("{:<15} → {schritt}{anker}\n", "");
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn report(stufen: &[Stufe]) -> Report {
        Report { punkte: stufen.iter().map(|stufe| Punkt::neu("x", *stufe, "m", "s", "docker")).collect() }
    }

    #[test]
    fn exit_codes_laut_vertrag() {
        use Stufe::*;
        assert_eq!(report(&[Ok, Ok]).exit_code(), 0);
        assert_eq!(report(&[Ok, Warnung, NichtPruefbar]).exit_code(), 1);
        assert_eq!(report(&[Warnung, Fehler, NichtPruefbar]).exit_code(), 2);
        assert_eq!(report(&[Ok, NichtPruefbar]).exit_code(), 3);
    }

    #[test]
    fn json_entspricht_der_beispieldatei() {
        let example: serde_json::Value =
            serde_json::from_str(include_str!("../../../contracts/doctor/check-output.example.json")).unwrap();
        let report = Report {
            punkte: vec![
                Punkt::ok("docker", "Docker antwortet"),
                Punkt::neu(
                    "container.kikokon-backend",
                    Stufe::Fehler,
                    "kikokon-backend läuft nicht (exited)",
                    "Logs ansehen, dann: kikokon doctor start backend",
                    "container",
                ),
                Punkt::neu(
                    "protokoll",
                    Stufe::Warnung,
                    "Protokoll ist 12 MiB groß (Schwelle 10 MiB)",
                    "Protokoll archivieren",
                    "protokoll-archivieren",
                ),
                Punkt::neu(
                    "datenbank",
                    Stufe::NichtPruefbar,
                    "Backend-Container läuft nicht",
                    "Zuerst das Backend starten",
                    "python-startet-nicht",
                ),
            ],
        };
        assert_eq!(report.json(), example);
    }

    #[test]
    fn text_nennt_stufe_und_naechsten_schritt() {
        let text = report(&[Stufe::Fehler]).text();
        assert!(
            text.contains("FEHLER") && text.contains("m") && text.contains("→ s") && text.contains("#docker"),
            "{text}"
        );
    }
}
