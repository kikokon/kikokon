use std::{fs, process::Command};

#[test]
fn rollback_ohne_datenbank_protokolliert_nur_den_befund() -> Result<(), Box<dyn std::error::Error>> {
    let path = std::env::temp_dir().join(format!("rollback-{}.jsonl", std::process::id()));
    let output = Command::new(env!("CARGO_BIN_EXE_kikokon"))
        .args(["doctor", "rollback", "--tag", "v1.2.3"])
        .env("KIKOKON_DOCKER_URL", "")
        .env("KIKOKON_DOCTOR_LOG", &path)
        .env("KIKOKON_IMAGE_TAG", "v1.2.4")
        .env("CI_COMMIT_SHA", "a".repeat(40))
        .output()?;
    assert_eq!(output.status.code(), Some(3), "{}", String::from_utf8_lossy(&output.stderr));
    let text = String::from_utf8(output.stdout)?;
    for expected in
        ["nicht prüfbar", "Rollback-Ziel unbekannt", "unbelegter Kandidat", "v1.2.3", "v1.2.4", "Zurückrollen"]
    {
        assert!(text.contains(expected), "{text}");
    }
    let line = fs::read_to_string(&path)?;
    fs::remove_file(path)?;
    assert!(!line.contains("v1.2.3"));
    let entry: serde_json::Value = serde_json::from_str(&line)?;
    assert_eq!(entry["command"], "doctor rollback");
    assert_eq!(entry["exit_code"], 3);
    Ok(())
}
