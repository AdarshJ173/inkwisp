//! GTK and the CLI share one settings writer. Keep unknown keys, paths and
//! comments intact. Never accept executable names, shell snippets or new URLs.
use crate::{config::Config, ipc::send_cli_request, models};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    fs,
    io::{self, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::Path,
    time::Duration,
};
use toml_edit::{DocumentMut, Item};

const ENGINE: &[&str] = &[
    "threads",
    "tiny_beam",
    "idle_unload_s",
    "mode",
    "startup_timeout_ms",
    "infer_timeout_ms",
    "cancel_grace_ms",
];
const AUDIO: &[&str] = &[
    "input_device",
    "max_recording_s",
    "speech_rms_threshold",
    "silence_rms_threshold",
    "min_speech_ms",
    "chunk_min_speech_s",
    "chunk_target_s",
    "chunk_max_s",
    "chunk_pause_ms",
    "spectrum_hz",
    "spectrum_bins",
];
const DELIVERY: &[&str] = &[
    "debounce_ms",
    "deliver_timeout_ms",
    "auto_idle_ms",
    "cancel_idle_ms",
    "terminal_classes",
    "sensitive_classes",
];

fn section(key: &str) -> Result<&'static str, String> {
    if ENGINE.contains(&key) {
        Ok("engine")
    } else if AUDIO.contains(&key) {
        Ok("audio")
    } else if DELIVERY.contains(&key) {
        Ok("delivery")
    } else {
        Err(format!("Unknown setting: {key}"))
    }
}

fn check(cfg: &Config) -> Result<(), String> {
    let e = &cfg.engine;
    let a = &cfg.audio;
    let d = &cfg.delivery;
    if e.threads.is_some_and(|n| !(1..=64).contains(&n))
        || !(1..=8).contains(&e.tiny_beam)
        || e.idle_unload_s > 86400
        || !(1000..=600_000).contains(&e.startup_timeout_ms)
        || !(1000..=600_000).contains(&e.infer_timeout_ms)
        || e.cancel_grace_ms > 5000
    {
        return Err("Invalid processor or engine timeout setting".into());
    }
    if !matches!(e.mode.as_str(), "clean" | "verbatim")
        || (e.backend == "tinyasr" && e.mode != "clean")
    {
        return Err("This engine does not support that transcription mode".into());
    }
    if !(0.0001..=0.25).contains(&a.speech_rms_threshold)
        || !(0.00001..=a.speech_rms_threshold).contains(&a.silence_rms_threshold)
        || !(20..=2000).contains(&a.min_speech_ms)
    {
        return Err("Keep the silence threshold at or below the speech threshold".into());
    }
    if !(1.0..=a.chunk_target_s).contains(&a.chunk_min_speech_s)
        || !(a.chunk_target_s..=34.0).contains(&a.chunk_max_s)
        || !(100..=3000).contains(&a.chunk_pause_ms)
        || !(10..=7200).contains(&a.max_recording_s)
    {
        return Err(
            "Use 1 ≤ minimum ≤ target ≤ maximum ≤ 34 seconds and a 0.1 to 3 s pause".into(),
        );
    }
    if !(10..=60).contains(&a.spectrum_hz)
        || !(8..=32).contains(&a.spectrum_bins)
        || a.input_device.len() > 512
        || a.input_device.chars().any(char::is_control)
    {
        return Err("Invalid microphone or spectrum setting".into());
    }
    if d.debounce_ms > 1000
        || !(100..=15000).contains(&d.auto_idle_ms)
        || !(50..=10000).contains(&d.cancel_idle_ms)
        || !(500..=30000).contains(&d.deliver_timeout_ms)
    {
        return Err("Invalid feedback or delivery timeout".into());
    }
    for names in [&d.terminal_classes, &d.sensitive_classes] {
        if names.len() > 256
            || names
                .iter()
                .any(|n| n.trim().is_empty() || n.len() > 200 || n.chars().any(char::is_control))
        {
            return Err("Use a list of application IDs".into());
        }
    }
    Ok(())
}

fn item(value: &Value) -> Result<Item, String> {
    value
        .serialize(toml_edit::ser::ValueSerializer::new())
        .map(Item::Value)
        .map_err(|_| "Expected a setting value".to_owned())
}

fn patch(original: &str, base: &Config, input: Value) -> Result<(String, Config), String> {
    let mut doc: DocumentMut = original.parse().map_err(|_| "Invalid settings file")?;
    let mut patch = input
        .as_object()
        .ok_or("Expected a settings object")?
        .clone();
    if let Some(id) = patch.remove("model") {
        let pack = models::by_id(base, id.as_str().ok_or("Expected a model ID")?)?;
        let language = patch
            .remove("language")
            .unwrap_or_else(|| json!(base.engine.language));
        let device = patch
            .remove("device")
            .unwrap_or_else(|| json!(pack.devices[0]));
        let cfg = pack.configured(
            base,
            language.as_str().ok_or("Expected a language")?,
            device.as_str().ok_or("Expected a device")?,
        )?;
        pack.verify()?;
        let e = &cfg.engine;
        doc["engine"]["backend"] = toml_edit::value(&e.backend);
        doc["engine"]["language"] = toml_edit::value(&e.language);
        doc["engine"]["device"] = toml_edit::value(&e.device);
        doc["engine"]["quantization"] = toml_edit::value(&e.quantization);
        doc["engine"]["mode"] = toml_edit::value(&e.mode);
        if e.command.is_none() {
            doc["engine"].as_table_like_mut().unwrap().remove("command");
        }
    }
    for (key, value) in patch {
        if key == "words" {
            let words: crate::vocabulary::Vocabulary =
                serde_json::from_value(value).map_err(|e| e.to_string())?;
            doc["words"] = item(&json!(words))?;
            continue;
        }
        let group = section(&key)?;
        if key == "threads" && value.as_u64() == Some(0) {
            if let Some(table) = doc.get_mut(group).and_then(Item::as_table_like_mut) {
                table.remove("threads");
            }
            continue;
        }
        if key == "sensitive_classes" {
            let list: Vec<String> =
                serde_json::from_value(value.clone()).map_err(|_| "Expected app IDs")?;
            if crate::config::default_sensitive_classes()
                .iter()
                .any(|name| !list.contains(name))
            {
                return Err("Built-in sensitive applications cannot be removed".into());
            }
        }
        doc[group][&key] = item(&value)?;
    }
    let text = doc.to_string();
    let next: Config =
        toml::from_str(&text).map_err(|_| "Incorrect type or invalid value in settings")?;
    check(&next)?;
    Ok((text, next))
}

fn save(path: &Path, text: &str) -> io::Result<()> {
    let mut tmp = tempfile::NamedTempFile::new_in(path.parent().unwrap())?;
    tmp.write_all(text.as_bytes())?;
    tmp.as_file().sync_all()?;
    tmp.persist(path)?;
    Ok(())
}

fn apply(path: &Path, socket: Option<&Path>, input: Value) -> Result<(), String> {
    let dir = path.parent().ok_or("Invalid settings path")?;
    fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    let lock = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(dir.join(".settings.lock"))
        .map_err(|e| e.to_string())?;
    lock.try_lock()
        .map_err(|_| "Another settings change is in progress")?;
    if path.is_symlink() {
        return Err("Edit the linked config.toml directly instead of replacing a symlink".into());
    }
    let existed = path.exists();
    let original = if existed {
        fs::read_to_string(path).map_err(|e| e.to_string())?
    } else {
        String::new()
    };
    let (base, _) = Config::load(Some(path)).map_err(|_| "Cannot read settings")?;
    let sock = base.resolve_socket_path(socket);
    let (text, next) = patch(&original, &base, input)?;
    save(path, &text).map_err(|e| e.to_string())?;
    if sock.exists() {
        let timeout = Duration::from_millis(next.engine.startup_timeout_ms + 10000);
        let result = send_cli_request(&sock, r#"{"op":"reload"}"#, timeout);
        let error = match result {
            Ok(reply) if reply.ok => return Ok(()),
            Ok(reply) => reply
                .detail
                .unwrap_or_else(|| "Could not apply settings".into()),
            Err(e) => e.to_string(),
        };
        if fs::read_to_string(path).ok().as_ref() == Some(&text) {
            let rollback = if existed {
                save(path, &original)
            } else {
                fs::remove_file(path)
            };
            rollback.map_err(|e| format!("{error}. Could not restore settings: {e}"))?;
        }
        return Err(error);
    }
    Ok(())
}

pub fn run(
    base: &Config,
    path: &Path,
    socket: Option<&Path>,
    write: bool,
) -> Result<Value, String> {
    let cfg = if write {
        let patch = serde_json::from_reader(io::stdin().take(1024 * 1024))
            .map_err(|_| "Invalid JSON settings")?;
        apply(path, socket, patch)?;
        Config::load(Some(path))
            .map_err(|_| "Cannot read saved settings")?
            .0
    } else {
        base.clone()
    };
    Ok(json!({
        "configured": path.is_file(),
        "engine": cfg.engine, "audio": cfg.audio, "delivery": cfg.delivery, "words": cfg.words,
        "protected": crate::config::default_sensitive_classes(),
        "socket": cfg.resolve_socket_path(socket), "packs": models::inventory(&cfg)
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn patch_keeps_comments_unknown_keys_and_private_permissions() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("config.toml");
        fs::write(&path, "# local\n[engine]\nthreads=2\ncustom='yes'\n").unwrap();
        apply(&path, Some(&dir.path().join("not-running")), json!({
            "threads":0, "idle_unload_s":90, "words":[{"spoken":"sea plus plus","written":"C++"}],
            "speech_rms_threshold":0.008, "chunk_target_s":19
        })).unwrap();
        let text = fs::read_to_string(&path).unwrap();
        assert!(
            text.contains("# local") && text.contains("custom='yes'") && !text.contains("threads")
        );
        assert_eq!(
            fs::metadata(path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        let cfg: Config = toml::from_str(&text).unwrap();
        assert_eq!(cfg.engine.idle_unload_s, 90);
        assert_eq!(json!(cfg.words)[0]["written"], "C++");
    }

    #[test]
    fn rejects_bad_config_and_preserves_file_on_failed_reload() {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("config.toml");
        let stale = tmp.path().join("stale");
        fs::write(&stale, "not a socket").unwrap();
        fs::write(&path, "# original").unwrap();
        for input in [
            json!({"command":"bash"}),
            json!({"sensitive_classes":[]}),
            json!({"tiny_beam":0}),
            json!({"chunk_max_s":5}),
            json!({"spectrum_hz":0}),
            json!({"threads":2}),
        ] {
            assert!(apply(&path, Some(&stale), input).is_err());
            assert_eq!(fs::read_to_string(&path).unwrap(), "# original");
        }
    }
}
