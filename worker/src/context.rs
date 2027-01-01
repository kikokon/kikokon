//! Genannte Dateien im Kontext lesender Läufe im Haupt-Klon. Der Python-Agent macht dasselbe (`collect_named_files`),
//! die gemeinsamen Fälle stehen in contracts/worker/tests/context_files.json.
//! Gelesen wird der festgeschriebene Stand aus Git, nie der Arbeitsordner: So führt kein Link aus dem Repo hinaus.

use std::path::Path;

use serde_json::{Value, json};

use crate::git::{git, line};

const MAX_FILES: usize = 10;
const DEFAULT_BYTES: u64 = 60_000;
const MAX_BYTES: u64 = 100_000;
const FILE_MAX_BYTES: usize = 2_000_000;
const SECRET_DIRS: &[&str] = &[".git", ".ssh", ".aws", ".gnupg", ".docker", ".kube", "secrets", "credentials"];
const SECRET_NAMES: &[&str] = &[
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".dockercfg",
    "kubeconfig",
    "_netrc",
    ".my.cnf",
    ".terraformrc",
    "terraform.rc",
];
const SECRET_SUFFIXES: &[&str] = &[
    ".env",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".jks",
    ".keystore",
    ".ppk",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".tfstate",
    ".tfstate.backup",
    ".tfvars",
    ".tfvars.json",
];
const SECRET_WORDS: &[&str] = &["secret", "credential", "passw", "token"];
const TOKEN_STARTS: &[&str] = &[
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "glpat-",
    "xoxa-",
    "xoxb-",
    "xoxp-",
    "sk-ant-",
    "sk-proj-",
    "AKIA",
    "AIza",
];
/// Formate mit Werten ohne Anführungszeichen. Bei JSON und Terraform stehen Zeichenfolgen immer in Anführungszeichen.
const PLAIN_SUFFIXES: &[&str] = &[
    ".yml",
    ".yaml",
    ".ini",
    ".properties",
    ".conf",
    ".cfg",
    ".cnf",
    ".toml",
    ".env",
    ".envrc",
    ".service",
    ".npmrc",
    ".netrc",
    ".pypirc",
    ".dockerfile",
];
const QUOTED_SUFFIXES: &[&str] = &[".json", ".json5", ".jsonc", ".tf", ".hcl", ".tfvars"];
const XML_SUFFIXES: &[&str] = &[".xml", ".config", ".plist", ".csproj", ".props", ".targets", ".pubxml"];
const TEMPLATE_SUFFIXES: &[&str] =
    &[".example", ".sample", ".dist", ".template", ".tmpl", ".tpl", ".j2", ".default", ".bak", ".orig", ".old"];
/// Übersetzungen: Dort heißen Texte wie das Feld, das sie beschriften.
const TEXT_DIRS: &[&str] =
    &["locale", "locales", "i18n", "l10n", "lang", "langs", "languages", "translation", "translations"];
const TEXT_NAMES: &[&str] = &["messages.", "messages_", "messages-", "strings."];
/// Pakete heißen auch „csrf-token“, ihr Wert ist dann eine Version oder ein Befehl.
const MANIFESTS: &[&str] = &[
    "package.json",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "composer.json",
    "cargo.toml",
    "pyproject.toml",
    "libs.versions.toml",
];
const COMMANDS: &[&str] =
    &["node", "npm", "npx", "pnpm", "yarn", "bun", "bunx", "tsx", "ts-node", "bash", "sh", "php", "python", "python3"];
/// Beschriftungen wie „Neues Passwort eingeben“ sind keine Passwörter.
const LABELS: &[&str] = &[
    "passwor",
    "kennwort",
    "token",
    "secret",
    "geheim",
    "schlüssel",
    "key",
    "zugang",
    "bitte",
    "eingeben",
    "angeben",
    "please",
    "enter",
    "required",
    "disabled",
    "optional",
];
const FIELDS: &[&str] = &[
    "password",
    "passwort",
    "passwd",
    "pwd",
    "secret",
    "token",
    "apikey",
    "api_key",
    "api-key",
    "accesskey",
    "access_key",
    "access-key",
    "privatekey",
    "private_key",
    "private-key",
    "secretkey",
    "secret_key",
    "secret-key",
];
const PLACEHOLDERS: &[&str] =
    &["changeme", "change-me", "change_me", "example", "beispiel", "placeholder", "platzhalter", "xxxx", "****"];
const BLANK: [char; 2] = [' ', '\t'];
const PLACEHOLDER_WORDS: &[&str] = &["password", "passwort", "passwd", "pass", "secret", "token"];
const EMPTY_WORDS: &[&str] =
    &["string", "null", "none", "true", "false", "yes", "no", "on", "off", "prompt", "~", "[]", "{}", "...", "…"];

/// Datei im Baum eines Commits
struct Entry {
    path: String,
    mode: String,
    blob: String,
    size: usize,
}

/// Obergrenze aus dem Auftrag
pub fn limit(body: &Value) -> usize {
    let bytes = body["context_max_bytes"].as_u64().filter(|bytes| *bytes > 0).unwrap_or(DEFAULT_BYTES);
    usize::try_from(bytes.min(MAX_BYTES)).unwrap_or(0)
}

/// Text und Meldung der verlangten, sonst der im Auftrag genannten Dateien. Verlangte Dateien, die nicht mitgehen
/// dürfen oder fehlen, verhindern den Lauf.
pub fn collect(repo: &Path, prompt: &str, requested: &Value, mut limit: usize) -> Result<(String, Value), String> {
    let mut paths = requested_paths(requested)?;
    let explicit = !paths.is_empty();
    if paths.len() > MAX_FILES {
        return Err(format!("Höchstens {MAX_FILES} Dateien je Lauf."));
    }
    let commit = commit(repo);
    // Konzept-Threads bringen die ausgewählten Quellen schon im Auftrag mit.
    if !explicit && (commit.is_empty() || prompt.contains("=== REPO-KONTEXT ===")) {
        return Ok((String::new(), json!({"commit": commit, "files": []})));
    }
    let entries = entries(repo, &commit);
    if !explicit {
        paths = mentioned(prompt, &entries, &commit);
    }
    let mut contents: Vec<(String, String)> = Vec::new();
    for path in paths {
        match read(repo, &path, &entries, &commit) {
            Ok(content) => contents.push((path, content)),
            Err(problem) if explicit => return Err(format!("„{path}“ {problem}")),
            Err(_) => {}
        }
        if contents.len() == MAX_FILES {
            break;
        }
    }
    if contents.is_empty() {
        return Ok((String::new(), json!({"commit": commit, "files": []})));
    }
    // Erst alles, was ganz hineinpasst; den Rest füllt der Anfang der zu großen Dateien.
    let mut sent = vec![None; contents.len()];
    for complete in [true, false] {
        for (part, (_, content)) in sent.iter_mut().zip(&contents) {
            if part.is_none() && (!complete || content.len() <= limit) {
                let end = content.floor_char_boundary(limit);
                *part = Some(end);
                limit -= end;
            }
        }
    }
    let mut sections = vec![format!("Im Auftrag genannte Dateien, Stand {}:", short(&commit))];
    let mut files = Vec::new();
    for (part, (path, content)) in sent.into_iter().zip(&contents) {
        let (part, size) = (part.unwrap_or(0), content.len());
        let note = match part {
            _ if part == size => format!("vollständig, {size} Byte"),
            0 => format!("nicht mitgeschickt, 0 von {size} Byte"),
            _ => format!("gekürzt, {part} von {size} Byte"),
        };
        sections.push(format!("=== DATEI: {path} ({note}) ===\n{}\n=== ENDE DATEI: {path} ===", &content[..part]));
        files.push(json!({"path": path, "bytes": size, "sent_bytes": part, "complete": part == size, "named": true}));
    }
    Ok((sections.join("\n\n"), json!({"commit": commit, "files": files})))
}

/// Was von der Obergrenze für die `CLAUDE.md` im Vorspann bleibt; nichts, wenn sie schon als genannte Datei dasteht
pub fn room_for_notes(report: &Value, limit: usize) -> usize {
    let files = report["files"].as_array().map(Vec::as_slice).unwrap_or_default();
    if files.iter().any(|file| file["path"] == "CLAUDE.md") {
        return 0;
    }
    let sent: u64 = files.iter().filter_map(|file| file["sent_bytes"].as_u64()).sum();
    limit.saturating_sub(usize::try_from(sent).unwrap_or(usize::MAX))
}

/// Nennt auch die `CLAUDE.md` aus dem Vorspann, wenn sie nicht schon als verlangte Datei dasteht.
pub fn report_notes(report: &mut Value, bytes: usize) {
    if bytes > 0
        && let Some(files) = report["files"].as_array_mut()
        && !files.iter().any(|file| file["path"] == "CLAUDE.md")
    {
        files.push(json!({"path": "CLAUDE.md", "bytes": null, "sent_bytes": bytes, "complete": false, "named": false}));
    }
}

fn requested_paths(requested: &Value) -> Result<Vec<String>, String> {
    let error = "context_files muss eine Liste von Pfaden sein.";
    if requested.is_null() {
        return Ok(Vec::new());
    }
    let mut paths: Vec<String> = Vec::new();
    for item in requested.as_array().ok_or(error)? {
        let path = item.as_str().ok_or(error)?.trim();
        let path = path.strip_prefix("./").unwrap_or(path);
        if !paths.iter().any(|known| known == path) {
            paths.push(path.into());
        }
    }
    Ok(paths)
}

/// Zuletzt geholter Stand von origin: Der Haupt-Klon selbst wird nicht vorgespult.
fn commit(repo: &Path) -> String {
    let head = line(repo, &["symbolic-ref", "refs/remotes/origin/HEAD"]);
    let remote = if head.is_empty() { "refs/remotes/origin/main" } else { &head };
    [remote, "HEAD"]
        .iter()
        .map(|name| line(repo, &["rev-parse", "--verify", "--quiet", &format!("{name}^{{commit}}")]))
        .find(|commit| !commit.is_empty())
        .unwrap_or_default()
}

fn short(commit: &str) -> &str {
    commit.get(..12).unwrap_or(commit)
}

fn entries(repo: &Path, commit: &str) -> Vec<Entry> {
    if commit.is_empty() {
        return Vec::new();
    }
    let tree = git(repo, &["ls-tree", "-r", "-l", "-z", "--full-tree", commit]);
    let listing = if tree.ok() { tree.out } else { String::new() };
    let entry = |line: &str| {
        let (meta, path) = line.split_once('\t')?;
        let mut meta = meta.split_whitespace();
        let (mode, _, blob, size) = (meta.next()?, meta.next()?, meta.next()?, meta.next()?);
        Some(Entry { path: path.into(), mode: mode.into(), blob: blob.into(), size: size.parse().unwrap_or(0) })
    };
    listing.split('\0').filter_map(entry).collect()
}

fn read(repo: &Path, path: &str, entries: &[Entry], commit: &str) -> Result<String, String> {
    let entry = find(path, entries, commit)?;
    let blob = git(repo, &["cat-file", "blob", &entry.blob]);
    if !blob.ok() {
        return Err("ist nicht lesbar.".into());
    }
    let content = blob.out;
    if content.contains(['\0', '\u{fffd}']) {
        Err("ist keine UTF-8-Textdatei.".into())
    } else if content.len() != entry.size {
        Err("ist nicht lesbar.".into())
    } else if content.starts_with("version https://git-lfs.github.com/spec/") {
        Err("liegt in Git LFS und kann nicht gelesen werden.".into())
    } else if holds_secret(&content, path) {
        Err("enthält Zugangsdaten und wird nicht gesendet.".into())
    } else {
        Ok(content)
    }
}

fn find<'a>(path: &str, entries: &'a [Entry], commit: &str) -> Result<&'a Entry, String> {
    if let Some(problem) = path_problem(path) {
        return Err(problem.into());
    }
    let Some(entry) = entries.iter().find(|entry| entry.path == path) else {
        if entries.iter().any(|entry| entry.path.strip_prefix(path).is_some_and(|rest| rest.starts_with('/'))) {
            return Err("ist ein Ordner. Bitte eine Datei angeben.".into());
        }
        let similar = entries.iter().find(|entry| entry.path.to_lowercase() == path.to_lowercase());
        let hint = similar.map(|entry| format!(" Gemeint ist vielleicht „{}“.", entry.path)).unwrap_or_default();
        return Err(format!("gibt es im Stand {} nicht.{hint}", short(commit)));
    };
    match entry.mode.as_str() {
        "120000" => Err("ist ein symbolischer Link und wird nicht gesendet.".into()),
        "100644" | "100755" if entry.size > FILE_MAX_BYTES => Err("ist größer als 2 MB.".into()),
        "100644" | "100755" => Ok(entry),
        _ => Err("ist keine Datei, sondern ein Unterprojekt.".into()),
    }
}

/// Warum ein Pfad schon ohne Blick ins Repo ausscheidet
fn path_problem(path: &str) -> Option<&'static str> {
    let drive = path.as_bytes().first().is_some_and(u8::is_ascii_alphabetic) && path.as_bytes().get(1) == Some(&b':');
    if path.split('/').any(|part| part == "..") || path.starts_with(['/', '~']) || drive {
        return Some("liegt außerhalb des Repos.");
    }
    if path.split('/').any(|part| part.is_empty() || part == ".") || path.contains(|c: char| c == '\\' || c < ' ') {
        return Some("ist kein gültiger Pfad.");
    }
    looks_secret(path).then_some("enthält dem Namen nach Zugangsdaten und wird nicht gesendet.")
}

fn looks_secret(path: &str) -> bool {
    let path = path.to_lowercase();
    let name = path.rsplit('/').next().unwrap_or_default();
    if path.split('/').any(|part| SECRET_DIRS.contains(&part)) {
        return true;
    }
    let ssh_key = |rest: &str| !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit());
    name != ".env.example"
        && (SECRET_NAMES.contains(&name)
            || name.starts_with(".env.")
            || SECRET_SUFFIXES.iter().any(|suffix| name.ends_with(suffix))
            || name.strip_prefix("id_").is_some_and(ssh_key)
            || SECRET_WORDS.iter().any(|word| name.contains(word)))
}

/// Privater Schlüssel, Token bekannter Form, belegtes Feld für Zugangsdaten oder Adresse mit Passwort
pub fn holds_secret(content: &str, path: &str) -> bool {
    let private_key = |rest: &str| {
        let label = rest.find(|c: char| !c.is_ascii_uppercase() && c != ' ').map_or(rest, |end| &rest[..end]);
        label.contains("PRIVATE KEY")
    };
    let token = |rest: &str| {
        rest.bytes().take(16).filter(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')).count() == 16
    };
    let after = |start: &'static str| content.match_indices(start).map(move |(at, _)| &content[at + start.len()..]);
    after("-----BEGIN ").any(private_key)
        || TOKEN_STARTS.iter().any(|start| after(start).any(token))
        || after("://").any(url_secret)
        || holds_field(content, path)
}

/// Format der Konfiguration nach dem Dateinamen
#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Code,
    Plain,
    Quoted,
    Xml,
}

#[derive(Clone, Copy)]
struct Format {
    kind: Kind,
    texts: bool,
    manifest: bool,
}

/// Endungen von Vorlagen zählen nicht.
fn format_of(path: &str) -> Format {
    let path = path.to_lowercase();
    let (dirs, mut name) = path.rsplit_once('/').unwrap_or(("", &path));
    while let Some(short) = TEMPLATE_SUFFIXES.iter().find_map(|end| name.strip_suffix(end)) {
        name = short;
    }
    let ends = |list: &[&str]| list.iter().any(|end| name.ends_with(end));
    let kind = if ends(PLAIN_SUFFIXES)
        || ["env", "dockerfile", "containerfile"].contains(&name)
        || name.starts_with("dockerfile.")
    {
        Kind::Plain
    } else if ends(QUOTED_SUFFIXES) {
        Kind::Quoted
    } else if ends(XML_SUFFIXES) {
        Kind::Xml
    } else {
        Kind::Code
    };
    let texts =
        dirs.split('/').any(|dir| TEXT_DIRS.contains(&dir)) || TEXT_NAMES.iter().any(|start| name.starts_with(start));
    Format { kind, texts: texts && kind != Kind::Code, manifest: MANIFESTS.contains(&name) }
}

fn space(c: char) -> bool {
    matches!(c, ' ' | '\t' | '\r' | '\n')
}

fn strip_word<'a>(text: &'a str, word: &str) -> Option<&'a str> {
    text.get(..word.len()).filter(|start| start.eq_ignore_ascii_case(word)).map(|_| &text[word.len()..])
}

/// Text ab dem Wert samt Format für jede Schreibweise, in der hinter dem Feldnamen ein Wert stehen kann
fn field_values<'a>(before: &str, rest: &'a str, kind: Kind) -> Vec<(&'a str, Kind)> {
    let quotes = ['"', '\''];
    let mut values = Vec::new();
    if let Some(value) = skip(rest, &['"', '\'', ']', '\\', ' ', '\t']).strip_prefix([':', '=']) {
        values.push((value, kind));
    }
    let bare = rest.strip_prefix(quotes);
    let quoted = |value: &&str| value.trim_start_matches(BLANK).starts_with(quotes);
    // define('…', '…')
    if let Some(value) = bare.and_then(|rest| rest.trim_start_matches(BLANK).strip_prefix(',')).filter(quoted)
        && before.rsplit('\n').next().is_some_and(|line| line.contains("define("))
    {
        values.push((value, kind));
    }
    // <add key="…" value="…"/>, in Konfigurationsdateien auch Name und Wert als Paar
    let config = kind != Kind::Code;
    let pair = if config { Some(bare.unwrap_or(rest)) } else { bare }.and_then(|rest| {
        let next = rest.trim_start_matches(|c| BLANK.contains(&c) || config && matches!(c, '\r' | '\n' | ','));
        let name = if config { next.strip_prefix(quotes).unwrap_or(next) } else { next };
        let value = strip_word(name, "value").filter(|_| next.len() < rest.len())?;
        let value = if config { value.strip_prefix(quotes).unwrap_or(value) } else { value };
        let value = value.trim_start_matches(BLANK);
        if config { value.strip_prefix([':', '=']) } else { value.strip_prefix('=').filter(quoted) }
    });
    values.extend(pair.map(|value| (value, kind)));
    if kind == Kind::Quoted {
        values.extend(bare.into_iter().flat_map(defaults).map(|value| (value, kind)));
    }
    if kind == Kind::Xml && !before.rsplit_once('<').is_some_and(|(_, tag)| tag.starts_with('/')) {
        values.extend(element(rest).map(|value| (value, Kind::Plain)));
    }
    values
}

/// Vorgaben im Block hinter dem Namen: `variable "…" { default = "…" }`
fn defaults(rest: &str) -> Vec<&str> {
    let rest = rest.trim_start_matches(space);
    let rest = rest.strip_prefix(':').unwrap_or(rest).trim_start_matches(space);
    let block = rest.strip_prefix('{').and_then(|rest| rest.split(['{', '}']).next()).unwrap_or_default();
    let value = |(at, word): (usize, &str)| {
        let rest = &block[at + word.len()..];
        rest.strip_prefix(['"', '\'']).unwrap_or(rest).trim_start_matches(BLANK).strip_prefix([':', '='])
    };
    block.to_ascii_lowercase().match_indices("default").filter_map(value).collect()
}

/// Inhalt des Elements: `<password>…`, `<property name="password">…` oder `<name>password</name><value>…`
fn element(rest: &str) -> Option<&str> {
    let text = if let Some(rest) = rest.trim_start_matches(space).strip_prefix("</") {
        let (tag, rest) = rest.split_once('>')?;
        let tag = tag.to_ascii_lowercase();
        let (next, rest) = rest.trim_start_matches(space).strip_prefix('<')?.split_once('>')?;
        let named = tag.ends_with("name") || tag.ends_with("key");
        (named && !tag.contains('<') && !next.contains(['<', '/'])).then_some(rest)?
    } else {
        let (tag, text) = rest.split_once('>')?;
        let fits = tag.is_empty() || tag.starts_with(['"', '\'', ' ', '\t', '\r', '\n']);
        (fits && !tag.contains('<') && !tag.ends_with('/')).then_some(text)?
    };
    let text = text.trim_start_matches(space);
    let text = strip_word(text, "<![CDATA[").map_or(text, |text| text.trim_start_matches(space));
    let text = text.split('<').next().unwrap_or_default();
    Some(text.split("]]>").next().unwrap_or_default().trim_matches(space))
}

fn holds_field(content: &str, path: &str) -> bool {
    let format = format_of(path);
    let lowered = content.to_ascii_lowercase(); // gleiche Länge, die Stellen passen also auch im Original
    let filled = |start: usize, end: usize| {
        let password = lowered[start..].starts_with("pass") || lowered[start..].starts_with("pwd");
        let before = &lowered[lowered.floor_char_boundary(start.saturating_sub(200))..start];
        let rest = &content[end..content.floor_char_boundary(end + 5000)];
        field_values(before, rest, format.kind)
            .into_iter()
            .any(|(value, kind)| field_secret(value, Format { kind, ..format }, password))
    };
    let bearer = |end: usize| {
        let rest = skip(&lowered[end..], &['"', '\'', ']', ')', ' ', '\t']).strip_prefix([':', '=', ',']);
        let rest = rest.and_then(|rest| skip(rest, &['"', '\'', ' ', '\t']).strip_prefix("bearer"));
        rest.filter(|rest| rest.starts_with(BLANK)).is_some_and(|rest| {
            let rest = rest.trim_start_matches(BLANK);
            let end = rest.find(|c: char| !c.is_ascii_alphanumeric() && !"._~+/=-".contains(c)).unwrap_or(rest.len());
            let value = &rest[..end];
            let has = |kind: fn(&u8) -> bool| value.bytes().any(|b| kind(&b));
            end >= 8 && has(u8::is_ascii_digit) && has(u8::is_ascii_lowercase) && !placeholder(value)
        })
    };
    let after = |word: &'static str| lowered.match_indices(word).map(move |(at, _)| &content[at + word.len()..]);
    let marks = ['"', '\'', '\\'];
    let auth = |rest: &str| {
        let rest = rest.trim_start_matches(marks).trim_start_matches(BLANK).strip_prefix([':', '=']);
        rest.is_some_and(|rest| login_secret(rest.trim_start_matches(BLANK).trim_start_matches(marks)))
    };
    FIELDS.iter().any(|field| lowered.match_indices(field).any(|(at, _)| filled(at, at + field.len())))
        || lowered.match_indices("authorization").any(|(at, word)| bearer(at + word.len()))
        || after("basic").any(|rest| rest.starts_with(BLANK) && login_secret(rest.trim_start_matches(BLANK)))
        || after("auth").any(auth)
        || netrc(content)
}

/// Base64 aus Name und Passwort, wie es HTTP Basic und die Anmeldung an Registries verwenden
fn login_secret(rest: &str) -> bool {
    use base64::Engine;
    let end = rest.find(|c: char| !c.is_ascii_alphanumeric() && c != '+' && c != '/').unwrap_or(rest.len());
    let login = base64::engine::general_purpose::STANDARD_NO_PAD.decode(&rest[..end]).ok();
    let login = login.filter(|_| end >= 8).and_then(|login| String::from_utf8(login).ok());
    login.filter(|login| !login.contains(|c| c < ' ')).is_some_and(|login| {
        login.split_once(':').is_some_and(|(_, password)| password.chars().count() >= 4 && password_secret(password))
    })
}

/// Eine Zeile aus `.netrc` mit Rechner, Anmeldename und Kennwort
fn netrc(content: &str) -> bool {
    let words: Vec<&str> = content.split_ascii_whitespace().collect();
    let is = |at: usize, names: &[&str]| {
        words.get(at).is_some_and(|word| names.iter().any(|name| word.eq_ignore_ascii_case(name)))
    };
    let plain = Format { kind: Kind::Plain, texts: false, manifest: false };
    (0..words.len()).any(|start| {
        let first = match (is(start, &["machine"]), is(start, &["default"])) {
            (true, _) => start + 2,
            (_, true) => start + 1,
            _ => return false,
        };
        let mut at = first;
        while is(at, &["login", "account"]) {
            at += 2;
        }
        at > first && is(at, &["password"]) && words.get(at + 1).is_some_and(|value| field_secret(value, plain, true))
    })
}

/// Text ohne bis zu vier der genannten Zeichen am Anfang
fn skip<'a>(mut text: &'a str, chars: &[char]) -> &'a str {
    for _ in 0..4 {
        text = text.strip_prefix(chars).unwrap_or(text);
    }
    text
}

fn first_line(text: &str) -> &str {
    text[..text.floor_char_boundary(5000)].split(['\r', '\n']).next().unwrap_or_default()
}

fn placeholder(value: &str) -> bool {
    let value = value.to_lowercase();
    PLACEHOLDERS.iter().any(|word| value.contains(word))
}

/// Text bis zum schließenden Anführungszeichen; `\"` gehört zum Wert. None, wenn es fehlt.
fn quoted_value<'a>(rest: &'a str, quote: &str) -> Option<&'a str> {
    if quote.len() == 1 {
        let mut escaped = false;
        for (at, c) in rest.char_indices() {
            if escaped || c == '\\' {
                escaped = !escaped;
            } else if quote.starts_with(c) {
                return Some(&rest[..at]);
            }
        }
    }
    rest.split_once(quote).map(|(value, _)| value)
}

/// Der Wert folgt erst in der nächsten Zeile: YAML-Block, Here-Dokument, dreifache Anführungszeichen
fn next_line(line: &str) -> bool {
    if let Some(name) = line.strip_prefix("<<") {
        let name = name.strip_prefix(['-', '~']).unwrap_or(name);
        return !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_');
    }
    let block = line.strip_prefix(['|', '>']);
    block.is_some_and(|rest| rest.bytes().all(|b| b.is_ascii_digit() || b == b'-' || b == b'+'))
        || line == "\"\"\""
        || line == "'''"
}

/// Version, Bereich von Versionen oder Befehl aus einer Paketliste
fn package_value(value: &str) -> bool {
    let words: Vec<&str> = value.split_whitespace().collect();
    let part = |part: &str| {
        part == "x" || part == "*" || (1..=5).contains(&part.len()) && part.bytes().all(|b| b.is_ascii_digit())
    };
    let version = |word: &&str| {
        let number = word.trim_start_matches(['^', '~', '<', '>', '=', 'v']).split(['-', '+']).next();
        number.is_some_and(|number| number.split('.').count() <= 4 && number.split('.').all(part))
    };
    words.len() > 1 && COMMANDS.contains(&words[0])
        || ["npm:", "workspace:", "file:", "link:"].iter().any(|start| value.starts_with(start))
        || words.iter().filter(|word| !["||", "-"].contains(word)).all(version)
}

/// Ist das Feld offensichtlich belegt? Aufrufe, Variablen, Typen und Platzhalter zählen nicht.
/// `format`: In Konfigurationsdateien gibt es keinen Code, Punkte und Klammern gehören dort zum Wert.
/// `password`: Das Feld heißt Passwort; dann zählt auch ein Wert nur aus Buchstaben oder nur aus Ziffern.
fn field_secret(text: &str, format: Format, password: bool) -> bool {
    let mut kind = format.kind;
    let mut rest = match kind {
        Kind::Quoted | Kind::Xml => text.trim_start_matches(space),
        _ => text.trim_start_matches(BLANK),
    };
    let direct = rest.len() == text.len();
    let line = first_line(rest);
    if kind != Kind::Code && next_line(line.trim_end_matches(BLANK)) {
        rest = first_line(rest[line.len()..].trim_start_matches(['\r', '\n']));
        rest = rest.trim_matches([' ', '\t', '"', '\'']);
        kind = Kind::Plain;
    } else {
        rest = if line.starts_with("\"\"\"") || line.starts_with("'''") { &line[2..] } else { line };
    }
    let slashes = rest.len() - rest.trim_start_matches('\\').len();
    let quote = rest[slashes..].starts_with(['"', '\'']).then(|| &rest[..=slashes]);
    let value = if let Some(quote) = quote {
        match quoted_value(&rest[quote.len()..], quote) {
            Some(value) => value,
            None => return false,
        }
    } else if kind == Kind::Plain {
        let comment = |(at, c): (usize, char)| "#;".contains(c) && rest[..at].ends_with(BLANK);
        let end = rest.char_indices().find(|item| comment(*item)).map_or(rest.len(), |(at, _)| at);
        let value = rest[..end].trim_end_matches(BLANK);
        if value.is_empty() || value.starts_with([';', ',', '#']) || !password && (value.contains(BLANK) || name(value))
        {
            return false;
        }
        value
    } else {
        let config = kind != Kind::Code;
        let ends = |c: char| c.is_ascii_whitespace() || ";\"'".contains(c) || config && "\\&,".contains(c);
        let (value, tail) = rest.split_at(rest.find(ends).unwrap_or(rest.len()));
        let code = value.contains([',', '(', ')', '[', ']', '{', '}', '<', '>']);
        let digits = rest.len() - rest.trim_start_matches(|c: char| c.is_ascii_digit()).len();
        let after = &rest[digits..];
        let variable = ["var.", "local.", "data.", "module."].iter().any(|start| value.starts_with(start));
        if config && password && digits > 0 && (after.is_empty() || after.starts_with([' ', '\t', ',', '}', ']'])) {
            &rest[..digits]
        } else if config && password && direct && !tail.is_empty() && !code && !variable {
            value // Zuweisung innerhalb einer Zeichenfolge, z. B. Verbindungsangaben
        } else {
            // Ein Wert ohne Anführungszeichen reicht bis zum Zeilenende oder steht in einer Verbindungszeichenfolge.
            let after = tail.trim_start_matches(BLANK);
            let ends = after.is_empty() || after.starts_with('#') || direct && tail.starts_with([';', '"', '\'']);
            if !ends || name(value) || code || value.contains('.') && !value.starts_with("eyJ") {
                return false;
            }
            kind = Kind::Code;
            value
        }
    };
    if value.trim().is_empty() || value.contains("://") || placeholder(value) {
        return false;
    }
    let config = kind != Kind::Code;
    if config && password && !format.texts && !format.manifest {
        let lower = value.to_lowercase();
        if quote.is_none() && value.starts_with('{') && value.ends_with('}') && value.contains(':')
            || PLACEHOLDER_WORDS.contains(&lower.as_str())
            || EMPTY_WORDS.contains(&lower.as_str())
            || password_reference(value)
        {
            return false;
        }
        if !value.contains(BLANK) {
            return !value.chars().all(|c| c.is_alphabetic() || c == '_')
                || !LABELS.iter().any(|label| lower.contains(label));
        }
    } else if value.chars().count() < 8
        || value.starts_with(['$', '%', '/'])
        || encloses(value, '{', '}')
        || encloses(value, '<', '>')
    {
        return false;
    }
    let has = |kind: fn(&u8) -> bool| value.bytes().any(|b| kind(&b));
    let (lower, upper) = (has(u8::is_ascii_lowercase), has(u8::is_ascii_uppercase));
    let words = value.contains(BLANK);
    if format.texts {
        return has(u8::is_ascii_digit) && (lower || upper) && !words;
    }
    if format.manifest && !value.trim().is_empty() && package_value(value) {
        return false;
    }
    if has(u8::is_ascii_digit) {
        return quote.is_some() || lower || upper || config && password;
    }
    let lowered = value.to_lowercase();
    if password && (config || quote.is_some() && words) && !LABELS.iter().any(|label| lowered.contains(label)) {
        return true;
    }
    (quote.is_some() || config) && !words && lower && upper && value.contains(|c| "!@#$%^&*+=?~".contains(c))
}

/// Name einer Variablen oder eines Eintrags wie `DB_TOKEN_1`
fn name(value: &str) -> bool {
    let word = |letter: fn(&u8) -> bool| value.bytes().all(|b| b == b'_' || b.is_ascii_digit() || letter(&b));
    value.contains('_') && (word(u8::is_ascii_lowercase) || word(u8::is_ascii_uppercase))
}

/// Der ganze Wert ist ein Verweis: `$NAME`, `${NAME}`, `${NAME:?Meldung}`, `${NAME:-}` ohne Vorgabe, `${{ … }}`, `$(…)`,
/// `%NAME%`, `{{ … }}`, `<…>`, `@NAME@` oder ein Pfad. `-}` und `?Meldung}` sind der Rest hinter einem Feldnamen innerhalb
/// von `${NAME:-}` und `${NAME:?Meldung}`.
fn password_reference(value: &str) -> bool {
    let identifier = |s: &str, dotted: bool| {
        s.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
            && s.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || dotted && c == '.')
    };
    let inside = |start: &str, end: &str| value.strip_prefix(start)?.strip_suffix(end);
    let braces = |s: &str| s.contains(['{', '}']);
    let path = |s: &str| {
        s.strip_prefix('/').is_some_and(|path| {
            path.strip_suffix('/')
                .unwrap_or(path)
                .split('/')
                .all(|part| !part.is_empty() && part.chars().all(|c| c.is_alphanumeric() || "_-.".contains(c)))
        })
    };
    // Variable am Anfang eines Pfads, z. B. `$HOME/.passwd`
    let below = value.strip_prefix('$').and_then(|rest| {
        let (start, _) = rest.split_once('/')?;
        let bare = start.strip_prefix('{').and_then(|s| s.strip_suffix('}')).unwrap_or(start);
        (!bare.is_empty() && bare.chars().all(|c| c.is_alphanumeric() || c == '_')).then(|| &rest[start.len()..])
    });
    value.strip_prefix('$').is_some_and(|s| identifier(s, false))
        || inside("${", "}").is_some_and(|s| {
            let name = s.split_once('?').map_or_else(|| s.strip_suffix('-').unwrap_or(s), |(name, _)| name);
            !braces(s) && identifier(name.strip_suffix(':').unwrap_or(name), true)
        })
        || inside("${{", "}}").is_some_and(|s| !braces(s))
        || inside("$(", ")").is_some_and(|s| !s.contains(['(', ')']))
        || inside("@", "@")
            .is_some_and(|s| !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric() || "_.".contains(c)))
        || value.starts_with("-}")
        || value.strip_prefix('?').and_then(|s| s.split_once('}')).is_some_and(|(message, _)| !message.contains('{'))
        || inside("%", "%").is_some_and(|s| identifier(s, false))
        || inside("{{", "}}").is_some_and(|s| !s.is_empty() && !s.contains(['{', '}']))
        || inside("<", ">").is_some_and(|s| !s.is_empty() && !s.contains(['<', '>']))
        || ["./", "../", "~/"].iter().any(|prefix| value.starts_with(prefix))
        || path(value)
        || below.is_some_and(path)
}

fn encloses(value: &str, open: char, close: char) -> bool {
    value.find(open).is_some_and(|start| value[start..].contains(close))
}

/// Text hinter `://`: Steht vor dem Host ein Passwort?
fn url_secret(rest: &str) -> bool {
    let end = rest.find(|c: char| c.is_whitespace() || "/@\"'<>".contains(c)).unwrap_or(rest.len());
    let (login, host) = rest.split_at(end);
    let Some((_, value)) = login.split_once(':').filter(|_| host.starts_with('@')) else {
        return false;
    };
    value.chars().count() >= 4 && password_secret(value)
}

fn password_secret(value: &str) -> bool {
    !value.starts_with('$')
        && !value.contains(['{', '}'])
        && !PLACEHOLDER_WORDS.contains(&value.to_lowercase().as_str())
        && !placeholder(value)
}

/// Im Text genannte Dateien in ihrer Reihenfolge: voller Pfad oder eindeutiges Ende eines Pfads
fn mentioned(prompt: &str, entries: &[Entry], commit: &str) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for word in prompt.split(|c: char| !c.is_alphanumeric() && !"_@+./-".contains(c)) {
        if !seen.insert(word) {
            continue;
        }
        let word = word.trim_end_matches('.');
        let word = word.strip_prefix("./").unwrap_or(word);
        if word.is_empty() {
            continue;
        }
        let ends = |entry: &&Entry| entry.path.strip_suffix(word).is_some_and(|start| start.ends_with('/'));
        let mut hits: Vec<&Entry> = entries.iter().filter(|entry| entry.path == word).collect();
        if hits.is_empty() && word.contains(['.', '/']) {
            hits = entries.iter().filter(ends).take(2).collect();
        }
        if let [entry] = hits[..]
            && !found.contains(&entry.path)
            && find(&entry.path, entries, commit).is_ok()
        {
            found.push(entry.path.clone());
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use std::error::Error;
    use std::io::Write;
    use std::process::{Command, Stdio};

    use base64::Engine;

    use super::*;

    fn run(repo: &Path, args: &[&str], input: &[u8]) -> Result<String, Box<dyn Error>> {
        let mut command = Command::new("git");
        for who in ["AUTHOR", "COMMITTER"] {
            command.env(format!("GIT_{who}_NAME"), "Test").env(format!("GIT_{who}_EMAIL"), "test@example.org");
        }
        let mut child = command.current_dir(repo).args(args).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
        child.stdin.take().ok_or("stdin")?.write_all(input)?;
        let output = child.wait_with_output()?;
        if !output.status.success() {
            return Err(format!("git {args:?}").into());
        }
        Ok(String::from_utf8(output.stdout)?.trim().to_string())
    }

    fn joined(value: &Value) -> String {
        let parts = value.as_array().map(|parts| parts.iter().filter_map(Value::as_str).collect::<String>());
        parts.unwrap_or_else(|| value.as_str().unwrap_or_default().to_string())
    }

    /// Legt den Baum direkt in Git an, wie `build_repo` in den Tests des Python-Agenten.
    fn build(repo: &Path, cases: &Value) -> Result<String, Box<dyn Error>> {
        run(repo, &["init", "-q", "-b", "main"], b"")?;
        let mut files: Vec<(&str, String, Vec<u8>)> = Vec::new();
        let objects = |key: &str| cases[key].as_object().into_iter().flatten();
        for (name, content) in objects("dateien") {
            files.push(("100644", name.clone(), joined(content).into_bytes()));
        }
        for (name, content) in objects("wiederholt") {
            let count = usize::try_from(content[1].as_u64().ok_or("Anzahl")?)?;
            files.push(("100644", name.clone(), content[0].as_str().ok_or("Text")?.repeat(count).into_bytes()));
        }
        for (name, content) in objects("binaer") {
            let data = base64::engine::general_purpose::STANDARD.decode(joined(content))?;
            files.push(("100644", name.clone(), data));
        }
        for (name, target) in objects("verweise") {
            files.push(("120000", name.clone(), joined(target).into_bytes()));
        }
        for (mode, name, data) in files {
            let blob = run(repo, &["hash-object", "-w", "--stdin"], &data)?;
            run(repo, &["update-index", "--add", "--cacheinfo", &format!("{mode},{blob},{name}")], b"")?;
        }
        let tree = run(repo, &["write-tree"], b"")?;
        let commit = run(repo, &["commit-tree", &tree, "-m", "init"], b"")?;
        run(repo, &["update-ref", "refs/heads/main", &commit], b"")?;
        Ok(commit)
    }

    #[test]
    fn shared_cases() -> Result<(), Box<dyn Error>> {
        let cases: Value = serde_json::from_str(include_str!("../../contracts/worker/tests/context_files.json"))?;
        let repo = std::env::temp_dir().join(format!("kikokon-context-{}", std::process::id()));
        std::fs::create_dir_all(&repo)?;
        let commit = build(&repo, &cases)?;
        for case in cases["faelle"].as_array().ok_or("faelle")? {
            let name = &case["name"];
            let limit = usize::try_from(case["grenze"].as_u64().ok_or("grenze")?)?;
            let result = collect(&repo, case["auftrag"].as_str().unwrap_or_default(), &case["verlangt"], limit);
            if let Some(reason) = case["fehler"].as_str() {
                let error = result.err().unwrap_or_default();
                assert!(error.contains(reason), "{name}: {error}");
                continue;
            }
            let (text, report) = result?;
            let files = report["files"].as_array().ok_or("files")?;
            let short: Vec<Value> = files.iter().map(|f| json!([f["path"], f["bytes"], f["sent_bytes"]])).collect();
            assert_eq!(json!(short), case["meldung"], "{name}");
            assert!(
                files.iter().all(|f| f["complete"] == (f["bytes"] == f["sent_bytes"]) && f["named"] == true),
                "{name}"
            );
            assert_eq!(report["commit"], commit.as_str(), "{name}");
            assert_eq!(text.is_empty(), files.is_empty(), "{name}");
            if let Some(expected) = case["text"].as_str() {
                assert_eq!(text, expected.replace("{stand}", &commit[..12]), "{name}");
            }
            for part in case["enthaelt"].as_array().into_iter().flatten() {
                assert!(text.contains(part.as_str().unwrap_or_default()), "{name}: {part}");
            }
        }
        for case in cases["pfade"].as_array().ok_or("pfade")? {
            let (path, reason) = (case[0].as_str().unwrap_or_default(), case[1].as_str().unwrap_or_default());
            let problem = path_problem(path).unwrap_or_default();
            assert!(problem.contains(reason) && problem.is_empty() == reason.is_empty(), "{path}: {problem}");
        }
        for case in cases["zugangsdaten"].as_array().ok_or("zugangsdaten")? {
            let content = joined(&case[0]);
            assert_eq!(json!(holds_secret(&content, case[2].as_str().unwrap_or_default())), case[1], "{content}");
        }
        let many: Vec<String> = (0..11).map(|n| format!("src/{n}.py")).collect();
        assert!(collect(&repo, "", &json!(many), 1000).is_err_and(|error| error.contains("Höchstens 10 Dateien")));
        assert!(collect(&repo, "", &json!("src/app.py"), 1000).is_err());
        std::fs::remove_dir_all(&repo)?;
        Ok(())
    }
}
