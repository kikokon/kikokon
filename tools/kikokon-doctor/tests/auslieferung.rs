//! Hält Runbook, Regeln, Dashboard und Beispiele mit Programm und Vertrag zusammen.

use std::{collections::BTreeSet, fs, path::PathBuf};

fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
}

fn read(path: &str) -> String {
    fs::read_to_string(root().join(path)).unwrap_or_else(|error| panic!("{path}: {error}")).replace("\r\n", "\n")
}

const RUNBOOK: &str = "docs/betrieb/runbook-kikokon-reagiert-nicht.md";
const RULES: &str = "deploy/waechter/prometheus/rules/kikokon.rules.yml";
const DASHBOARD: &str = "deploy/waechter/grafana/kikokon-waechter.json";

#[test]
fn ci_prueft_doctor_und_statische_binaerdateien() {
    let workflow = read(".forgejo/workflows/waechter-image.yml");
    let (tests, image) = workflow.split_once("  waechter-image:").unwrap_or_else(|| panic!("Image-Job fehlt"));
    for check in
        ["cargo fmt --check", "cargo clippy --locked --all-targets -- -D warnings", "cargo deny --locked check"]
    {
        assert!(tests.contains(check), "{check} fehlt im Doctor-Job");
    }
    assert!(image.contains("platforms: linux/amd64,linux/arm64"));
    let dockerfile = read("deploy/waechter/Dockerfile");
    let (build, _) = dockerfile.split_once("FROM busybox:").unwrap_or_else(|| panic!("Laufzeit-Image fehlt"));
    assert!(build.contains("file -b /kikokon") && build.contains("statically linked"));
}

/// Commit und Baudatum kommen erst nach dem Übersetzen dazu, sonst übersetzt jeder Commit alles neu.
#[test]
fn stand_kommt_nach_dem_uebersetzen_ins_image() {
    let dockerfile = read("deploy/waechter/Dockerfile");
    let (vorher, nachher) = dockerfile.split_once("cargo zigbuild").unwrap_or_else(|| panic!("Bau fehlt"));
    assert!(!vorher.contains("ARG CI_COMMIT_SHA") && nachher.contains("ARG CI_COMMIT_SHA"));
    assert!(nachher.contains(r"'\nKIKOKON-STAND commit=%s datum=%s\n'"));
    let workflow = read(".forgejo/workflows/waechter-image.yml");
    // Einmal beim Messen, einmal beim Veröffentlichen: Sonst wird ein anderes Image gemessen als veröffentlicht.
    assert_eq!(workflow.matches("CI_COMMIT_SHA=").count(), 2);
}

#[test]
fn rueckweg_nach_einem_update_ist_beschrieben() {
    for path in ["deploy/waechter/README.md", RUNBOOK] {
        let text = read(path);
        for part in ["kikokon doctor update", "sudo mv -f /usr/local/bin/kikokon.alt /usr/local/bin/kikokon"] {
            assert!(text.contains(part), "{part} fehlt in {path}");
        }
    }
}

/// `update` verweist bei Docker über das Netz auf diesen Abschnitt.
#[test]
fn anleitung_von_hand_prueft_zuerst_den_docker_dienst() {
    let readme = read("deploy/waechter/README.md");
    let (_, abschnitt) = readme.split_once("### Programm von Hand ersetzen\n").expect("Abschnitt fehlt");
    let (vorher, _) = abschnitt.split_once("docker cp").unwrap();
    for part in ["\"sudo podman\"", "DOCKER_HOST"] {
        assert!(vorher.contains(part), "{part} fehlt vor docker cp");
    }
    // Prüfung und Kopie mit demselben Dienst, denselben Rechten und demselben Container
    let (abschnitt, _) = abschnitt.split_once("\n### ").unwrap();
    assert!(vorher.contains("   $docker ps\n"), "Prüfung ohne festgelegten Aufruf");
    assert!(
        abschnitt.contains("   $docker cp \"$waechter:/usr/local/bin/kikokon\""),
        "Kopie mit anderem Aufruf als die Prüfung"
    );
    assert_eq!(abschnitt.matches("docker cp").count(), 1);
}

/// Alle Wörter aus Buchstaben, Ziffern, `_` und `-`, die mit `prefix` beginnen.
fn words(text: &str, prefix: &str) -> BTreeSet<String> {
    text.split(|c: char| !(c.is_ascii_alphanumeric() || c == '_' || c == '-'))
        .filter(|word| word.starts_with(prefix))
        .map(str::to_owned)
        .collect()
}

#[test]
fn jeder_anker_steht_im_runbook() {
    let runbook = read(RUNBOOK);
    let mut anchors: BTreeSet<String> = read(RULES)
        .lines()
        .filter_map(|line| line.trim().strip_prefix("runbook: ")?.split_once('#').map(|(_, anchor)| anchor.to_owned()))
        .collect();
    assert!(anchors.len() >= 4, "{anchors:?}");
    let table = read("contracts/doctor/README.md");
    for row in
        table.lines().skip_while(|line| !line.starts_with("| ID |")).take_while(|line| line.starts_with('|')).skip(2)
    {
        anchors
            .extend(row.split('|').nth(3).unwrap().split(',').map(|anchor| anchor.trim().trim_matches('`').to_owned()));
    }
    let extra = [
        "konfiguration",
        "alarm-bleibt-aus",
        "alte-images-aufraeumen",
        "zurueckrollen",
        "dashboard",
        "admin-zugang",
        "worker",
        "programm-aktualisieren",
    ];
    anchors.extend(extra.map(str::to_owned));
    for anchor in anchors {
        assert!(runbook.contains(&format!("<a id=\"{anchor}\"></a>")), "Anker {anchor} fehlt");
    }
}

fn section<'a>(runbook: &'a str, marker: &str) -> &'a str {
    let rest = runbook.split_once(marker).unwrap_or_else(|| panic!("Abschnitt {marker} fehlt")).1.trim_start();
    let end = ["\n<a id=", "\n## "].iter().filter_map(|next| rest.find(next)).min().unwrap_or(rest.len());
    &rest[..end]
}

#[test]
fn alle_runbook_verweise_und_notfallabschnitte_stimmen() {
    let runbook = read(RUNBOOK);
    let mut links = BTreeSet::new();
    for part in runbook.split("](#").skip(1) {
        let Some((anchor, _)) = part.split_once(')') else {
            panic!("Unvollständiger Runbook-Verweis bei: {part}");
        };
        assert!(
            !anchor.is_empty() && anchor.bytes().all(|b| b.is_ascii_lowercase() || b == b'-'),
            "Ungültiger Ankername im Verweis: {anchor}"
        );
        assert!(runbook.contains(&format!("<a id=\"{anchor}\"></a>")), "Verweis-Ziel {anchor} fehlt im Runbook");
        links.insert(anchor.to_owned());
    }
    assert!(links.contains("admin-zugang"), "Verweis auf #admin-zugang fehlt");
    assert!(links.contains("worker"), "Verweis auf #worker fehlt");

    assert!(section(&runbook, "## Zuerst prüfen").contains("(#admin-zugang)"), "Verweis unter „Zuerst prüfen“ fehlt");
    assert!(
        section(&runbook, "## Wann weitergeben").contains("(#admin-zugang)"),
        "Verweis unter „Wann weitergeben“ fehlt"
    );

    let admin = section(&runbook, "<a id=\"admin-zugang\"></a>");
    assert!(admin.contains("## Kein Admin kann sich anmelden"), "Überschrift für admin-zugang fehlt");
    for token in ["doctor_admin", "--unlock", "--dry-run", "--set-password"] {
        assert!(admin.contains(token), "{token} fehlt im Abschnitt admin-zugang");
    }
    let admin_text = admin.split_whitespace().collect::<Vec<_>>().join(" ");
    for hint in [
        "Zuerst entscheiden, ob ein neues Passwort nötig ist",
        "nach dem Entsperren lässt es sich mit diesem Befehl nicht mehr setzen",
        "Passwort bekannt:",
        "Passwort fehlt:",
    ] {
        assert!(admin_text.contains(hint), "Hinweis „{hint}“ fehlt im Abschnitt admin-zugang");
    }
    assert!(!admin.contains("\n  4. "), "Schritt 4 darf nach dem Entsperren nicht separat stehen");

    let worker = section(&runbook, "<a id=\"worker\"></a>");
    for token in ["doctor_worker", "status", "disconnect", "reconnect", "--dry-run"] {
        assert!(worker.contains(token), "{token} fehlt im Abschnitt worker");
    }
}

#[test]
fn regeln_und_dashboard_nutzen_nur_vereinbarte_messwerte() {
    let documented = words(&read("contracts/doctor/metrics.md"), "kikokon_");
    for path in [RULES, DASHBOARD] {
        let used = words(&read(path), "kikokon_");
        assert!(!used.is_empty());
        assert!(used.is_subset(&documented), "{path}: {:?}", used.difference(&documented));
    }
}

#[test]
fn runbook_erklaert_jede_kachel_und_jede_regel() {
    let runbook = read(RUNBOOK);
    let dashboard: serde_json::Value = serde_json::from_str(&read(DASHBOARD)).unwrap();
    for panel in dashboard["panels"].as_array().unwrap() {
        let title = panel["title"].as_str().unwrap();
        assert!(runbook.contains(&format!("| {title} |")), "Kachel {title} fehlt im Runbook");
    }
    for line in read(RULES).lines() {
        if let Some(name) = line.trim().strip_prefix("- alert: ") {
            assert!(runbook.contains(&format!("| `{name}` |")), "Regel {name} fehlt im Runbook");
        }
    }
}

#[test]
fn jede_einstellung_ist_beschrieben() {
    let readme = read("deploy/waechter/README.md");
    for name in words(&read("tools/kikokon-doctor/src/config.rs"), "KIKOKON_").iter().filter(|name| *name != "KIKOKON_")
    {
        assert!(readme.contains(&format!("`{name}`")), "{name} fehlt in deploy/waechter/README.md");
    }
}

#[test]
fn proxy_gibt_nur_die_containerliste_frei_und_ist_nicht_erreichbar() {
    let compose = read("deploy/waechter/docker-compose.example.yml");
    let proxy = compose.split("  docker-proxy:\n").nth(1).unwrap().split("\nnetworks:").next().unwrap();
    let allowed: Vec<_> =
        proxy.lines().filter(|line| line.trim_start().starts_with("- -allow")).map(str::trim).collect();
    assert_eq!(allowed, ["- -allowfrom=waechter", "- -allowGET=/containers/json"]);
    assert!(!proxy.contains("ports:") && !proxy.contains("metriken"), "{proxy}");
}

/// Der Bericht bringt die Anleitung mit, weil im Störfall oft kein Zugriff auf das Repo besteht.
#[test]
fn mitgeliefertes_runbook_ist_aktuell() {
    assert!(
        read("tools/kikokon-doctor/src/runbook.md") == read(RUNBOOK),
        "Bitte kopieren: cp {RUNBOOK} tools/kikokon-doctor/src/runbook.md"
    );
}
