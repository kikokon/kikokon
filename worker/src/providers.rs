//! Modellanbieter. Adresse und Modelle stehen in einer Datei, der Schlüssel nur in der Umgebung des Workers.

use serde::Deserialize;

pub struct Provider {
    pub id: String,
    /// OpenAI-kompatible Adresse ohne Schrägstrich am Ende
    pub base_url: String,
    pub key: Option<String>,
    pub key_env: Option<String>,
    /// Vollständige Kennungen `anbieter/modell`
    pub models: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct File {
    providers: Vec<Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    id: String,
    base_url: String,
    /// Name der Umgebungsvariable mit dem Schlüssel; ohne Angabe wird keiner gesendet
    api_key_env: Option<String>,
    models: Vec<String>,
}

/// `host` oder `host:port`, ohne Zugangsdaten
pub fn valid_authority(text: &str) -> bool {
    let (host, port) = text.split_once(':').unwrap_or((text, "1"));
    let allowed = |b: u8| b.is_ascii_alphanumeric() || b == b'.' || b == b'-';
    !host.is_empty() && !host.starts_with('-') && host.bytes().all(allowed) && port.parse::<u16>().is_ok_and(|p| p > 0)
}

pub fn valid_model(model: &str) -> bool {
    model.len() <= 80
        && model.starts_with(|c: char| c.is_ascii_alphanumeric())
        && model.bytes().all(|b| b.is_ascii_alphanumeric() || b"._:/@-".contains(&b))
}

pub fn load(file: &str) -> Result<Vec<Provider>, String> {
    let error = |e: String| format!("Anbieterdatei {file}: {e}");
    let text = std::fs::read_to_string(file).map_err(|e| error(e.to_string()))?;
    let entries: File = serde_json::from_str(&text)
        .map_err(|e| error(format!("{e}. Schlüssel gehören nur in eine Umgebungsvariable (api_key_env).")))?;
    let mut providers: Vec<Provider> = Vec::new();
    for entry in entries.providers {
        let provider = check(entry).map_err(error)?;
        if providers.iter().any(|p| p.id == provider.id) {
            return Err(error(format!("„{}“ ist doppelt eingetragen.", provider.id)));
        }
        providers.push(provider);
    }
    Ok(providers)
}

fn check(entry: Entry) -> Result<Provider, String> {
    let id = entry.id;
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-') {
        return Err(format!("id „{id}“ ist ungültig (erlaubt: a-z, 0-9, -)."));
    }
    let base_url = entry.base_url.trim_end_matches('/').to_string();
    let (scheme, rest) = base_url.split_once("://").unwrap_or_default();
    let authority = rest.split('/').next().unwrap_or_default();
    if !matches!(scheme, "https" | "http") || !valid_authority(authority) || rest.contains(['?', '#', '@', ' ']) {
        return Err(format!("base_url von „{id}“ ist ungültig."));
    }
    let key = match &entry.api_key_env {
        Some(name) => Some(
            std::env::var(name)
                .ok()
                .map(|key| key.trim().to_string())
                .filter(|key| !key.is_empty())
                .ok_or_else(|| format!("Umgebungsvariable {name} für „{id}“ ist nicht gesetzt."))?,
        ),
        None => None,
    };
    let models: Vec<String> = entry.models.iter().map(|model| format!("{id}/{model}")).collect();
    if models.is_empty() || !models.iter().all(|model| valid_model(model)) {
        return Err(format!("models von „{id}“ fehlen oder enthalten ungültige Namen."));
    }
    Ok(Provider { id, base_url, key, key_env: entry.api_key_env, models })
}
