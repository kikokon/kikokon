//! OpenCode als einziger Agent dieses Workers.

use std::process::Command;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::config::Config;

/// Agenten, die KIKokon kennt, dieser Worker aber nicht ausführt
const OTHER_AGENTS: &[&str] = &["codex", "agy", "gemini"];

/// Programme, die das Schutzgeländer sperrt
pub const FORBIDDEN_PROGRAMS: [&str; 6] = ["sudo", "docker", "docker-compose", "podman", "podman-compose", "nerdctl"];

/// Version laut Programm; `None`, wenn es nicht startet
pub fn version(config: &Config) -> Option<String> {
    Some(version_output(&config.opencode_bin)?.rsplit(' ').next()?.trim_start_matches('v').to_string())
}

/// Ausgabe von `--version`, ohne die Geheimnisse des Workers in der Umgebung
pub fn version_output(program: &str) -> Option<String> {
    let mut command = Command::new(program);
    command.arg("--version").env_clear();
    command.envs(["PATH", "HOME"].into_iter().filter_map(|name| Some((name, std::env::var_os(name)?))));
    let result = match command.output() {
        Ok(result) => result,
        Err(error) => {
            eprintln!("{program} startet nicht: {error}");
            return None;
        }
    };
    let text = String::from_utf8_lossy(&result.stdout).trim().to_string();
    if result.status.success() && !text.is_empty() {
        return Some(text);
    }
    let error = String::from_utf8_lossy(&result.stderr);
    eprintln!("{program} --version schlug fehl ({}): {}", result.status, crate::procs::tail(error.trim(), 500));
    None
}

/// Antwort auf GET /models; `None` bei unbekanntem Agenten
pub fn models(config: &Config, installed: bool, cli: &str) -> Option<Value> {
    let known = OTHER_AGENTS.contains(&cli);
    if cli != "opencode" && !known {
        return None;
    }
    let mut models: Vec<&String> = config.providers.iter().flat_map(|p| &p.models).collect();
    let error = match () {
        () if known => "Dieser Worker führt diesen Agenten nicht aus.",
        () if !installed => "OpenCode ist auf diesem Worker nicht installiert oder startet nicht.",
        () if models.is_empty() => "Auf diesem Worker ist noch kein Modellanbieter eingetragen.",
        () => "",
    };
    if !error.is_empty() {
        models.clear();
    }
    let list: Vec<Value> = models.iter().map(|m| json!({"id": m, "label": m})).collect();
    let default = models.first().map_or("", |m| m.as_str());
    Some(json!({"cli": cli, "models": list, "default": default, "error": error}))
}

/// Was ein KI-Lauf darf und wo er seine Dateien findet
pub struct Limits<'a> {
    pub read_only: bool,
    /// Angaben aus `command_guard` des Auftrags
    pub guard: &'a Value,
    /// Ordner des Jobs mit Anhängen und Zwischenablage
    pub folders: &'a [String],
}

/// Modell eines Auftrags; ohne Angabe das erste eingetragene
pub fn choose_model(config: &Config, requested: &str) -> Result<String, String> {
    let mut models = config.providers.iter().flat_map(|p| &p.models);
    let chosen = if requested.is_empty() { models.next() } else { models.find(|m| *m == requested) };
    chosen.cloned().ok_or_else(|| match requested {
        "" => "Auf diesem Worker ist kein Modellanbieter eingetragen.".into(),
        name => format!("Das Modell {name} ist auf diesem Worker nicht eingetragen."),
    })
}

pub fn arguments(config: &Config, model: &str, effort: &str) -> Vec<String> {
    let model = if effort.is_empty() { model.into() } else { format!("{model}#{effort}") };
    let fixed = ["run", "--standalone", "--archived", "--auto", "--title", "KIKokon", "--format", "json", "--model"];
    [config.opencode_bin.as_str()].iter().chain(&fixed).map(|a| a.to_string()).chain([model]).collect()
}

/// Umgebung eines KI-Laufs. Einstellungen aus dem Repo oder früheren Läufen bleiben außen vor.
pub fn environment(settings: &Value, folder: &str) -> Vec<(&'static str, String)> {
    vec![
        ("OPENCODE_CONFIG_CONTENT", settings.to_string()),
        ("OPENCODE_DISABLE_PROJECT_CONFIG", "1".into()),
        ("OPENCODE_DISABLE_CLAUDE_CODE", "1".into()),
        ("OPENCODE_DISABLE_MODELS_FETCH", "1".into()),
        ("OPENCODE_DISABLE_FREE_MODELS", "1".into()),
        ("OPENCODE_DISABLE_AUTOUPDATE", "1".into()),
        ("XDG_CONFIG_HOME", format!("{folder}/config")),
        ("XDG_DATA_HOME", format!("{folder}/data")),
        ("XDG_STATE_HOME", format!("{folder}/state")),
    ]
}

/// Konfiguration für OpenCode. Statt des Anbieters kennt es nur den Vermittler im Worker.
pub fn settings(config: &Config, model: &str, token: &str, limits: &Limits) -> Value {
    let (provider, name) = model.split_once('/').unwrap_or_default();
    json!({
        "update": "disable", "share": "disabled", "snapshots": false,
        "providers": {provider: {
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": format!("http://{}/{provider}", config.model_bind), "apiKey": token},
            "models": {name: {"name": name}},
        }},
        "policies": policies(limits),
    })
}

/// Die letzte passende Regel gilt.
fn policies(limits: &Limits) -> Vec<Value> {
    let rule = |effect: &str, resource: String| json!({"action": "tool.use", "effect": effect, "resource": resource});
    let deny = |resource: &str| rule("deny", resource.into());
    // Veröffentlichen ist allein Sache des Workers, Rückfragen kann niemand beantworten.
    let mut rules = vec![deny("shell:git push *"), deny("question:*")];
    if limits.guard["enabled"] != false {
        rules.push(deny("external_directory:*"));
        let home = std::env::var("HOME").unwrap_or_default();
        let configured = limits.guard["write_paths"].as_array().into_iter().flatten().filter_map(Value::as_str);
        let configured = configured.map(|path| match path.strip_prefix("~/") {
            Some(rest) => format!("{home}/{rest}"),
            None => path.to_string(),
        });
        for path in configured.chain(limits.folders.iter().cloned()).filter(|path| path.starts_with('/')) {
            rules.push(rule("allow", format!("external_directory:{}/*", path.trim_end_matches('/'))));
        }
        for program in FORBIDDEN_PROGRAMS {
            rules.push(deny(&format!("shell:{program} *")));
        }
    }
    if limits.read_only {
        rules.extend(["edit:*", "shell:*", "execute:*"].map(deny));
    }
    rules
}

/// Verbrauch eines Laufs in Tokens
#[derive(Clone, Default, Serialize, Deserialize)]
pub struct Usage {
    /// Ohne die aus dem Cache gelesenen und die dorthin geschriebenen
    input_tokens: u64,
    output_tokens: u64,
    cache_read_tokens: u64,
    cache_write_tokens: u64,
    total_tokens: u64,
}

impl Usage {
    pub fn add(&mut self, input: &Value, output: &Value, cache_read: &Value, cache_write: &Value) {
        let count = |value: &Value| value.as_u64().unwrap_or(0);
        self.input_tokens += count(input);
        self.output_tokens += count(output);
        self.cache_read_tokens += count(cache_read);
        self.cache_write_tokens += count(cache_write);
        self.total_tokens = self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_write_tokens;
    }
}

#[derive(Default)]
pub struct Transcript {
    /// Antworttext ohne Werkzeugaufrufe
    pub text: String,
    /// Antworttext und Werkzeugaufrufe, für die laufende Anzeige
    pub progress: String,
    pub error: String,
    pub incidents: Vec<Value>,
    pub usage: Option<Usage>,
    /// Kontingentfenster des Abos, je Fenster die letzte Angabe; nur Claude Code
    pub limits: Vec<crate::claude::Limit>,
    /// Modell, das tatsächlich gearbeitet hat, falls der Agent es nennt
    pub model: Option<String>,
    /// Letzter Fehler des Anbieters, solange der Agent es noch versucht
    pub retrying: String,
}

pub fn incident(reason: &str, tool: &str, command: &str, at: &Value) -> Value {
    json!({"kind": "COMMAND_BLOCKED", "rule": "worker", "reason": reason, "tool": tool, "command": command, "at": at})
}

/// Liest die Ereignisse von `opencode run --format json`; Unbekanntes wird übergangen.
pub fn transcript(lines: impl Iterator<Item = String>) -> Transcript {
    let mut result = Transcript::default();
    for line in lines {
        let Ok(event) = serde_json::from_str::<Value>(&line) else { continue };
        let part = &event["part"];
        match event["type"].as_str().unwrap_or_default() {
            "text" => {
                let text = part["text"].as_str().unwrap_or_default().trim();
                for target in [&mut result.text, &mut result.progress] {
                    if !target.is_empty() && !text.is_empty() {
                        target.push_str("\n\n");
                    }
                    target.push_str(text);
                }
            }
            "tool_use" => {
                let (tool, state) = (part["tool"].as_str().unwrap_or_default(), &part["state"]);
                let input = &state["input"];
                let command = ["command", "filePath", "path", "pattern"].iter().find_map(|key| input[key].as_str());
                let command = crate::procs::head(command.unwrap_or_default(), 500);
                result.progress.push_str(&format!("\n[{tool}] {command}"));
                let reason = state["error"].as_str().unwrap_or_default();
                if reason.contains("Blocked by configuration policy") && result.incidents.len() < 50 {
                    result.incidents.push(incident(reason, tool, command, &event["timestamp"]));
                }
            }
            "step_finish" if part["tokens"].is_object() => {
                let (tokens, usage) = (&part["tokens"], result.usage.get_or_insert_default());
                usage.add(&tokens["input"], &tokens["output"], &tokens["cache"]["read"], &tokens["cache"]["write"]);
                usage.add(&Value::Null, &tokens["reasoning"], &Value::Null, &Value::Null);
            }
            "error" => {
                let error = &event["error"];
                let message = [&error["data"]["message"], &error["message"], &error["name"]];
                result.error = message.iter().find_map(|m| m.as_str()).unwrap_or("Unbekannter Fehler").into();
            }
            _ => {}
        }
    }
    result
}
