//! Entfernt Zugangsdaten und Adressen aus Texten, die das Haus verlassen können. Im Zweifel wird zu viel geschwärzt.
//! Namen von Personen und Inhalte erkennt das nicht, deshalb muss ein Mensch den Text vor dem Weitergeben lesen.

use regex_lite::{Captures, Regex, escape};

const VERTRAULICH: &str =
    r"passw|passphrase|passwd|pwd|secret|token|geheim|api[_-]?key|private[_-]?key|_key\b|credential|cookie|session|dsn";

pub struct Schwaerzer {
    /// Vertrauliche Werte und Rechnernamen aus der Umgebung der Container, beide ohne feste Form im Text.
    werte: Vec<String>,
    namen: Vec<Regex>,
    /// Jede Adresse behält im ganzen Bericht ihre Nummer.
    adressen: Vec<String>,
    regeln: Vec<(Regex, &'static str)>,
    schluessel: Regex,
    adresse: Regex,
}

impl Schwaerzer {
    /// `env` sind Einträge der Form `NAME=Wert`.
    pub fn new(env: &[String]) -> Self {
        let vertraulich = regex(&format!("(?i){VERTRAULICH}"));
        let harmlos = regex("(?i)_(file|role|user|name|seconds|days)$");
        let url = regex(r"://(?:[^\s/@:]*(?::([^\s/]*))?@)?([^\s/:@,]+)");
        let mut werte = Vec::new();
        let mut namen = Vec::new();
        for (name, wert) in env.iter().filter_map(|entry| entry.split_once('=')) {
            let mut hosts: Vec<&str> = Vec::new();
            for teile in url.captures_iter(wert) {
                werte.extend(teile.get(1).map(|passwort| passwort.as_str().to_owned()));
                hosts.extend(teile.get(2).map(|host| host.as_str()));
            }
            if name.contains("HOST") {
                hosts.extend(wert.split(','));
            }
            if vertraulich.is_match(name) && !harmlos.is_match(name) {
                werte.push(wert.trim().to_owned());
            }
            let hosts = hosts.into_iter().map(|host| host.trim().trim_start_matches(['*', '.']));
            namen.extend(hosts.filter(|host| host.contains('.') && !lokal(host)).map(str::to_owned));
        }
        // Kurze Werte wie „kikokon“ stehen überall im Text; in „password=…“ greifen die Regeln trotzdem.
        werte.retain(|wert| wert.len() >= 8);
        // Längere zuerst, sonst bliebe von ihnen ein Rest stehen
        werte.sort_by_key(|wert| std::cmp::Reverse(wert.len()));
        namen.sort_by_key(|name| std::cmp::Reverse(name.len()));
        namen.dedup();
        let regeln = [
            (r"\x1b\[[0-9;?]*[ -/]*[@-~]".into(), ""),
            (r"(?s)-----BEGIN [A-Z ]+-----.*?(?:-----END [A-Z ]+-----|$)".into(), "***"),
            (r"(?m)^[ \t]*[A-Za-z0-9+/]{40,}={0,2}[ \t]*$".into(), "***"),
            (r"://[^\s/]*@".into(), "://***@"),
            (r#"(?i)(authorization[\\"']*\s*[=:]\s*)[^\r\n]+"#.into(), "${1}***"),
            (r"(?i)((?:set-)?cookie:\s*)[^\r\n]+".into(), "${1}***"),
            (r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}".into(), "$1 ***"),
            (
                // Name, Trennzeichen, dann der Wert: in Anführungszeichen, in maskierten Anführungszeichen oder bis zum Leerzeichen
                format!(
                    r#"(?i)([\w.-]*(?:{VERTRAULICH})[\w.-]*[\\"']*\s*[=:]\s*)(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\\"[^"]*"|[^\s"']+)"#
                ),
                "${1}***",
            ),
            (r"\beyJ[\w-]+(?:\.[\w-]*)*".into(), "***"),
            (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+".into(), "<e-mail>"),
        ];
        Self {
            werte,
            namen: namen.iter().map(|name| regex(&format!("(?i){}", escape(name)))).collect(),
            adressen: Vec::new(),
            regeln: regeln.map(|(muster, ersatz): (String, _)| (regex(&muster), ersatz)).into(),
            schluessel: regex(r"[A-Za-z0-9+=_-]{20,}"),
            adresse: regex(concat!(
                r"(?i)\b\d{1,3}(?:\.\d{1,3}){3}\b",
                r"|\b[0-9a-f]{1,4}(?::[0-9a-f]{1,4})*::(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4})*)?",
                r"|\b[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){4,7}\b",
                r"|\b(?:[a-z0-9-]+\.)+(?:local|lan|intern|internal|intranet|corp|home|at|de|ch|eu|com|org|net)\b",
            )),
        }
    }

    pub fn text(&mut self, text: &str) -> String {
        let mut text = text.replace("\r\n", "\n");
        for wert in &self.werte {
            text = text.replace(wert, "***");
        }
        for (muster, ersatz) in &self.regeln {
            text = muster.replace_all(&text, *ersatz).into_owned();
        }
        text = self
            .schluessel
            .replace_all(
                &text,
                |teile: &Captures| if zufaellig(&teile[0]) { "***".into() } else { teile[0].to_owned() },
            )
            .into_owned();
        let url = regex(r"://(?:\*\*\*@)?([\w-]+(?:\.[\w-]+)+)");
        let hosts: Vec<String> = url.captures_iter(&text).map(|teile| teile[1].to_owned()).collect();
        let hosts = hosts.iter().filter(|host| !lokal(host)).map(|host| regex(&format!("(?i){}", escape(host))));
        let muster: Vec<Regex> = hosts.chain(self.namen.iter().cloned()).chain([self.adresse.clone()]).collect();
        // Alle Fundstellen in Textreihenfolge nummerieren, damit die erste im Text auch die erste Nummer bekommt
        let mut stellen: Vec<_> = muster.iter().flat_map(|muster| muster.find_iter(&text)).map(|m| m.range()).collect();
        stellen.sort_by_key(|stelle| (stelle.start, std::cmp::Reverse(stelle.end)));
        let mut out = String::new();
        let mut ende = 0;
        for stelle in stellen {
            if stelle.start < ende || lokal(&text[stelle.clone()]) {
                continue;
            }
            let adresse = text[stelle.clone()].to_lowercase();
            let nummer = self.adressen.iter().position(|bekannt| *bekannt == adresse).unwrap_or_else(|| {
                self.adressen.push(adresse);
                self.adressen.len() - 1
            });
            out += &text[ende..stelle.start];
            out += &format!("<adresse-{}>", nummer + 1);
            ende = stelle.end;
        }
        out += &text[ende..];
        // Steuerzeichen könnten ein Terminal umstellen.
        out.retain(|c| c == '\n' || c == '\t' || !c.is_control());
        out
    }
}

fn regex(muster: &str) -> Regex {
    Regex::new(muster).expect("fester Ausdruck")
}

fn lokal(adresse: &str) -> bool {
    adresse == "0.0.0.0" || adresse.starts_with("127.") || adresse == "localhost"
}

/// Sieht aus wie ein erzeugter Schlüssel und nicht wie ein Name, z. B. der einer Migration.
fn zufaellig(wort: &str) -> bool {
    let ziffern = wort.bytes().filter(u8::is_ascii_digit).count();
    let gross = wort.bytes().any(|b| b.is_ascii_uppercase());
    let klein = wort.bytes().any(|b| b.is_ascii_lowercase());
    let am_stueck = wort.bytes().all(|b| b.is_ascii_alphanumeric());
    (ziffern > 0 && gross && klein) || (am_stueck && ziffern >= 4 && (gross || klein))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ohne_umgebung(text: &str) -> String {
        Schwaerzer::new(&[]).text(text)
    }

    #[test]
    fn zugangsdaten_in_allen_ueblichen_schreibweisen() {
        for text in [
            "password=geheim",
            "Passwort: geheim",
            "PASSWORD = 'geheim mit leerzeichen'",
            r#"{"api_key": "geheim", "x": 1}"#,
            r#"{\"token\": \"geheim\"}"#,
            "GET /x?token=geheim,geheim&seite=2 HTTP/1.1",
            "FORGEJO_TOKEN=geheim;geheim",
            "Authorization: Bearer geheim.geheim",
            "authorization: token geheim geheim",
            "curl -H 'Bearer geheimgeheim'",
            "postgres://kikokon:geheim@db/kikokon",
            "https://geheim@example.org/x.git",
            "postgres://k:geh@geheim@db/kikokon",
            "Cookie: sessionid=geheim; csrftoken=geheim",
            // Zerlegt, sonst hält die Geheimnis-Prüfung der CI das für einen echten Schlüssel
            concat!("-----BEGIN ", "PRIVATE KEY-----\ngeheim\ngeheim\n-----END ", "PRIVATE KEY-----"),
            concat!("-----BEGIN ", "PRIVATE KEY-----\ngeheim abgeschnitten"),
        ] {
            let out = ohne_umgebung(text);
            assert!(!out.contains("geh") && out.contains("***"), "{text} -> {out}");
        }
    }

    #[test]
    fn unbenannte_schluessel_an_ihrer_form() {
        for key in [
            "0123456789abcdef0123456789abcdef01234567",
            "aB3dE5gH7jK9mN1pQ3sT_uV-wX",
            "eyJhbGciOi.eyJzdWIi.c2ln",
            "k3j4h5g6f7d8s9a0q1w2",
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7/VJTUt9Us8cKj",
        ] {
            let out = ohne_umgebung(&format!("vorher\n{key}\nnachher"));
            assert_eq!(out, "vorher\n***\nnachher", "{key}");
        }
    }

    #[test]
    fn adressen_bleiben_unterscheidbar() {
        let out = ohne_umgebung("10.0.0.5 an 10.0.0.6, wieder 10.0.0.5, https://git.firma.example/x, 2001:db8::7");
        assert_eq!(out, "<adresse-1> an <adresse-2>, wieder <adresse-1>, https://<adresse-3>/x, <adresse-4>");
        assert_eq!(ohne_umgebung("max.muster@firma.at auf srv1.firma.local"), "<e-mail> auf <adresse-1>");
    }

    /// Was zur Fehlersuche gebraucht wird, muss stehen bleiben.
    #[test]
    fn fehlermeldungen_bleiben_lesbar() {
        for text in [
            "2026-12-26 12:06:15 [ERROR] django.request: Internal Server Error: /api/v1/tasks",
            r#"  File "/usr/local/lib/python3.12/site-packages/django/db/backends/utils.py", line 105, in _execute"#,
            "django.db.utils.OperationalError: no such column: tasks_task.reviewed_at",
            "Applying ai_assistant.0123_agentexecutionrun_incidents_acknowledged_at... FAILED",
            "ImproperlyConfigured: DJANGO_SECRET_KEY fehlt",
            "Listening at: http://0.0.0.0:8000 (7)",
            "connection to server at \"kikokon-postgres\", port 5432 failed: Connection refused",
            "http://127.0.0.1:8000/api/v1/health http://localhost:3000 http://kikokon-backend:8000",
            "==================================================",
            "OSError: [Errno 28] No space left on device",
        ] {
            assert_eq!(ohne_umgebung(text), text);
        }
    }

    #[test]
    fn kurze_und_alltaegliche_umgebungswerte_zerstoeren_den_text_nicht() {
        let env =
            ["POSTGRES_PASSWORD=kikokon", "API_TOKEN_ROLE=DEVELOPER", "X_TOKEN=", "SECRETS_KEY_FILE=/run/schluessel"];
        let env = env.map(str::to_owned);
        let text = "kikokon-backend DEVELOPER /run/schluessel";
        assert_eq!(Schwaerzer::new(&env).text(text), text);
    }
}
