//! Dynamic XDG path resolution and TOML configuration for Inkwisp.
//!
//! No machine-specific or absolute home paths are ever hardcoded.

use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use thiserror::Error;

pub const APP_NAME: &str = "inkwisp";
pub const DEFAULT_SHORTCUT: &str = "<Super><Alt>v";
pub const DEFAULT_MAX_LINE_BYTES: usize = 65_536;

#[derive(Debug, Error)]
pub enum ConfigError {
    #[error("failed to read config file {path}: {source}")]
    Read {
        path: PathBuf,
        source: std::io::Error,
    },
    #[error("failed to parse config TOML {path}: {source}")]
    Parse {
        path: PathBuf,
        source: toml::de::Error,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    pub words: crate::vocabulary::Vocabulary,
    pub engine: EngineConfig,
    pub audio: AudioConfig,
    pub delivery: DeliveryConfig,
    pub ipc: IpcConfig,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            words: Default::default(),
            engine: EngineConfig::default(),
            audio: AudioConfig::default(),
            delivery: DeliveryConfig::default(),
            ipc: IpcConfig::default(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct EngineConfig {
    /// Worker backend selection: "onnx" (default), "native", "tinyasr", or "auto".
    pub backend: String,
    /// TinyASR full-context beam width. 1 is greedy; 4 is the upstream default.
    pub tiny_beam: usize,
    /// Explicit override command/binary for the ASR worker.
    pub command: Option<String>,
    /// Execution device: "cpu", "cuda", "hybrid", "vulkan", "vulkan:dgpu", "vulkan:igpu", "auto", etc.
    pub device: String,
    /// Quantization variant: "int8", "fp16", "q8_0", "q4_k_m", "bf16", "auto", etc.
    pub quantization: String,
    /// Explicit ISO language code (e.g. "en") or "auto".
    pub language: String,
    /// Dictation mode: "clean" or "verbatim".
    pub mode: String,
    /// Optional explicit CPU thread count passed to engine.
    pub threads: Option<usize>,
    /// Optional explicit models directory.
    pub models_dir: Option<String>,
    /// Maximum time to wait for engine `ready` handshake (ms).
    pub startup_timeout_ms: u64,
    /// Maximum time to wait for a single segment inference (ms).
    pub infer_timeout_ms: u64,
    /// Cooperative cancel grace window before hard restart (ms).
    pub cancel_grace_ms: u64,
    /// Optional idle model unload timeout in seconds (0 = keep warm indefinitely).
    pub idle_unload_s: u64,
}

impl Default for EngineConfig {
    fn default() -> Self {
        Self {
            backend: "onnx".to_string(),
            tiny_beam: 4,
            command: None,
            device: "cpu".to_string(),
            quantization: "int8".to_string(),
            language: "en".to_string(),
            mode: "clean".to_string(),
            threads: None,
            models_dir: None,
            startup_timeout_ms: 120_000,
            infer_timeout_ms: 60_000,
            cancel_grace_ms: 350,
            idle_unload_s: 0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AudioConfig {
    /// Stable PipeWire node.name, or an empty string for the session default.
    pub input_device: String,
    /// Target capture sample rate (16 kHz mono s16le for ASR).
    pub target_sample_rate: u32,
    /// Minimum accumulated speech seconds before considering a pause split.
    pub chunk_min_speech_s: f32,
    /// Target segment duration for long continuous dictation (seconds).
    pub chunk_target_s: f32,
    /// Hard runtime segment split limit (kept safely below model 35s cap).
    pub chunk_max_s: f32,
    /// Pause duration required to trigger a natural boundary split (ms).
    pub chunk_pause_ms: u64,
    /// Hard maximum recording duration to bound RAM usage (seconds).
    pub max_recording_s: u32,
    /// Linear RMS floor below which audio is considered ambient/silence.
    pub silence_rms_threshold: f32,
    /// Linear RMS threshold marking active speech frames.
    pub speech_rms_threshold: f32,
    /// Minimum total active speech duration to send to ASR (ms).
    pub min_speech_ms: u64,
    /// Live spectrum push rate to dock during listening (Hz).
    pub spectrum_hz: u32,
    /// Default number of FFT spectrum bins streamed to dock.
    pub spectrum_bins: usize,
}

impl Default for AudioConfig {
    fn default() -> Self {
        Self {
            input_device: String::new(),
            target_sample_rate: 16_000,
            chunk_min_speech_s: 12.0,
            chunk_target_s: 20.0,
            chunk_max_s: 25.0,
            chunk_pause_ms: 350,
            max_recording_s: 1800,
            silence_rms_threshold: 0.0045,
            speech_rms_threshold: 0.011,
            min_speech_ms: 120,
            spectrum_hz: 40,
            spectrum_bins: 24,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct DeliveryConfig {
    /// Shortcut toggle debounce window (ms). Bypassed for external CLI triggers.
    pub debounce_ms: u64,
    /// Auto-return to `idle` after `pasted`, `copied`, or `error` (ms).
    pub auto_idle_ms: u64,
    /// Auto-return to `idle` after `cancelled` (ms).
    pub cancel_idle_ms: u64,
    /// Timeout awaiting GNOME extension `delivery_ack` (ms).
    pub deliver_timeout_ms: u64,
    /// Terminal WM_CLASS / app_id identifiers requiring Ctrl+Shift+V.
    pub terminal_classes: Vec<String>,
    /// Sensitive/password prompt identifiers that must cancel delivery completely.
    pub sensitive_classes: Vec<String>,
}

impl Default for DeliveryConfig {
    fn default() -> Self {
        Self {
            debounce_ms: 30,
            auto_idle_ms: 1600,
            cancel_idle_ms: 450,
            deliver_timeout_ms: 2500,
            terminal_classes: default_terminal_classes(),
            sensitive_classes: default_sensitive_classes(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct IpcConfig {
    /// Optional explicit socket path override.
    pub socket_path: Option<String>,
    /// Maximum allowed NDJSON control line size in bytes.
    pub max_line_bytes: usize,
}

impl Default for IpcConfig {
    fn default() -> Self {
        Self {
            socket_path: None,
            max_line_bytes: DEFAULT_MAX_LINE_BYTES,
        }
    }
}

pub fn default_terminal_classes() -> Vec<String> {
    [
        "org.gnome.ptyxis",
        "ptyxis",
        "org.gnome.terminal",
        "gnome-terminal",
        "gnome-terminal-server",
        "org.gnome.console",
        "kgx",
        "kitty",
        "alacritty",
        "foot",
        "footclient",
        "com.mitchellh.ghostty",
        "ghostty",
        "org.wezfurlong.wezterm",
        "wezterm",
        "wezterm-gui",
        "konsole",
        "org.kde.konsole",
        "terminator",
        "tilix",
        "xfce4-terminal",
        "xterm",
        "urxvt",
        "rio",
        "contour",
        "warp",
        "dev.warp.warp",
        "com.raggesilver.blackbox",
        "blackbox",
    ]
    .into_iter()
    .map(String::from)
    .collect()
}

pub fn default_sensitive_classes() -> Vec<String> {
    [
        "polkit-gnome-authentication-agent",
        "gcr-prompter",
        "gnome-keyring-prompt",
        "org.gnome.shell.portalhelper",
        "org.keepassxc.keepassxc",
        "keepassxc",
        "bitwarden",
        "1password",
    ]
    .into_iter()
    .map(String::from)
    .collect()
}

/// Resolved dynamic XDG paths for the current user session.
#[derive(Debug, Clone)]
pub struct XdgPaths {
    pub config_dir: PathBuf,
    pub data_dir: PathBuf,
    pub cache_dir: PathBuf,
    pub state_dir: PathBuf,
    pub runtime_dir: PathBuf,
}

impl XdgPaths {
    pub fn resolve() -> Self {
        let home = env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("/tmp"));

        let config_dir = env_dir("XDG_CONFIG_HOME")
            .unwrap_or_else(|| home.join(".config"))
            .join(APP_NAME);
        let data_dir = env_dir("XDG_DATA_HOME")
            .unwrap_or_else(|| home.join(".local/share"))
            .join(APP_NAME);
        let cache_dir = env_dir("XDG_CACHE_HOME")
            .unwrap_or_else(|| home.join(".cache"))
            .join(APP_NAME);
        let state_dir = env_dir("XDG_STATE_HOME")
            .unwrap_or_else(|| home.join(".local/state"))
            .join(APP_NAME);

        let uid = unsafe { libc::geteuid() };
        let runtime_dir = env_dir("XDG_RUNTIME_DIR")
            .map(|d| d.join(APP_NAME))
            .unwrap_or_else(|| PathBuf::from(format!("/tmp/{APP_NAME}-{uid}")));

        Self {
            config_dir,
            data_dir,
            cache_dir,
            state_dir,
            runtime_dir,
        }
    }

    pub fn config_file(&self) -> PathBuf {
        self.config_dir.join("config.toml")
    }

    pub fn control_socket(&self) -> PathBuf {
        self.runtime_dir.join("control.sock")
    }

    pub fn lock_file(&self) -> PathBuf {
        self.runtime_dir.join("inkwisp.lock")
    }

    pub fn models_dir(&self) -> PathBuf {
        self.cache_dir.join("models")
    }
}

fn env_dir(key: &str) -> Option<PathBuf> {
    env::var_os(key)
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
}

fn env_nonempty(key: &str) -> Option<String> {
    env::var(key).ok().filter(|v| !v.trim().is_empty())
}

impl Config {
    /// Load configuration from explicit path, `INKWISP_CONFIG`, or XDG config path.
    /// Returns defaults cleanly when no config file exists yet.
    pub fn load(explicit_path: Option<&Path>) -> Result<(Self, PathBuf), ConfigError> {
        let paths = XdgPaths::resolve();
        let path = explicit_path
            .map(PathBuf::from)
            .or_else(|| env_dir("INKWISP_CONFIG"))
            .unwrap_or_else(|| paths.config_file());

        let mut cfg = if !path.exists() {
            Self::default()
        } else {
            let content = fs::read_to_string(&path).map_err(|source| ConfigError::Read {
                path: path.clone(),
                source,
            })?;
            toml::from_str(&content).map_err(|source| ConfigError::Parse {
                path: path.clone(),
                source,
            })?
        };

        // Allow runtime backend/binary/device/quantization/language/mode overrides via env without rewiring.
        if let Some(bin) = env_nonempty("INKWISP_ENGINE_BIN").or_else(|| env_nonempty("INKWISP_ENGINE_CMD")) {
            cfg.engine.command = Some(bin);
        }
        if let Some(b) = env_nonempty("INKWISP_ENGINE_BACKEND") {
            cfg.engine.backend = b;
        }
        if let Some(dev) = env_nonempty("INKWISP_ENGINE_DEVICE").or_else(|| env_nonempty("INKWISP_DEVICE")) {
            cfg.engine.device = dev;
        }
        if let Some(q) = env_nonempty("INKWISP_ENGINE_QUANTIZATION").or_else(|| env_nonempty("INKWISP_QUANTIZATION")) {
            cfg.engine.quantization = q;
        }
        if let Some(lang) = env_nonempty("INKWISP_ENGINE_LANGUAGE").or_else(|| env_nonempty("INKWISP_LANGUAGE")) {
            cfg.engine.language = lang;
        }
        if let Some(mode) = env_nonempty("INKWISP_ENGINE_MODE").or_else(|| env_nonempty("INKWISP_MODE")) {
            cfg.engine.mode = mode;
        }

        Ok((cfg, path))
    }

    /// Apply explicit CLI overrides (highest precedence over config.toml and env).
    pub fn apply_cli_engine_overrides(
        &mut self,
        backend: Option<String>,
        engine_bin: Option<PathBuf>,
        device: Option<String>,
        quantization: Option<String>,
    ) {
        if let Some(b) = backend {
            if b == "tinyasr" {
                self.engine.device = "cpu".into();
                self.engine.quantization = "int4".into();
                self.engine.mode = "clean".into();
                self.engine.command = None;
            }
            self.engine.backend = b;
        }
        if let Some(p) = engine_bin {
            self.engine.command = Some(p.to_string_lossy().to_string());
        }
        if let Some(d) = device {
            self.engine.device = d;
        }
        if let Some(q) = quantization {
            self.engine.quantization = q;
        }
    }

    /// Resolve the private control socket path with strict precedence:
    /// CLI flag -> `INKWISP_CONTROL_SOCK` -> `INKWISP_SOCKET` -> `config.toml` -> XDG runtime dir.
    pub fn resolve_socket_path(&self, cli_override: Option<&Path>) -> PathBuf {
        if let Some(p) = cli_override {
            return p.to_path_buf();
        }
        if let Some(p) = env_dir("INKWISP_CONTROL_SOCK") {
            return p;
        }
        if let Some(p) = env_dir("INKWISP_SOCKET") {
            return p;
        }
        if let Some(ref p) = self.ipc.socket_path {
            if !p.trim().is_empty() {
                return PathBuf::from(p);
            }
        }
        XdgPaths::resolve().control_socket()
    }

    /// Resolve the lock file path adjacent to the control socket.
    pub fn resolve_lock_path(&self, cli_socket_override: Option<&Path>) -> PathBuf {
        let sock = self.resolve_socket_path(cli_socket_override);
        sock.parent()
            .map(|p| p.join("inkwisp.lock"))
            .unwrap_or_else(|| XdgPaths::resolve().lock_file())
    }

    /// Discover the ASR engine worker binary using explicit overrides first,
    /// then backend-specific XDG auto-discovery (`native`, `onnx`, or `auto`).
    pub fn resolve_engine_bin(&self) -> Option<PathBuf> {
        // The TinyASR worker is an isolated process of this same binary, not
        // a separately installed executable or a user-configured shell command.
        if self.engine.backend == "tinyasr" {
            return env::current_exe().ok();
        }
        if let Some(ref cmd) = self.engine.command {
            if !cmd.trim().is_empty() {
                return Some(PathBuf::from(cmd));
            }
        }
        if let Some(bin) = env_nonempty("INKWISP_ENGINE_BIN") {
            return Some(PathBuf::from(bin));
        }
        if let Some(bin) = env_nonempty("INKWISP_ENGINE_CMD") {
            return Some(PathBuf::from(bin));
        }

        let xdg = XdgPaths::resolve();
        let native_candidates = [
            xdg.data_dir.join("bin/inkwisp-native-engine"),
            xdg.data_dir.join("native/bin/inkwisp-native-engine"),
        ];
        let onnx_candidates = [
            xdg.data_dir.join("venv/bin/inkwisp-engine"),
            xdg.data_dir.join("engine-venv/bin/inkwisp-engine"),
            xdg.cache_dir.join("venv/bin/inkwisp-engine"),
        ];

        match self.engine.backend.trim().to_ascii_lowercase().as_str() {
            "native" => {
                for cand in native_candidates {
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
                find_in_path("inkwisp-native-engine")
            }
            "auto" => {
                for cand in native_candidates {
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
                for cand in onnx_candidates {
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
                find_in_path("inkwisp-native-engine").or_else(|| find_in_path("inkwisp-engine"))
            }
            _ => {
                // Default "onnx" backend.
                for cand in onnx_candidates {
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
                find_in_path("inkwisp-engine")
            }
        }
    }

    /// Resolve optional models directory (`INKWISP_MODELS_DIR` -> `config.toml` -> None).
    pub fn resolve_models_dir(&self) -> Option<PathBuf> {
        env_dir("INKWISP_MODELS_DIR").or_else(|| {
            self.engine
                .models_dir
                .as_ref()
                .filter(|s| !s.trim().is_empty())
                .map(PathBuf::from)
        })
    }

    /// Check whether the given window class/app_id belongs to a terminal requiring Ctrl+Shift+V.
    pub fn is_terminal(&self, wm_class: &str, app_id: &str) -> bool {
        matches_any_identifier(&self.delivery.terminal_classes, wm_class, app_id)
    }

    /// Check whether the given window class/app_id is a password/auth/sensitive prompt.
    pub fn is_sensitive_app(&self, wm_class: &str, app_id: &str) -> bool {
        matches_any_identifier(&self.delivery.sensitive_classes, wm_class, app_id)
    }
}

fn matches_any_identifier(list: &[String], wm_class: &str, app_id: &str) -> bool {
    let wm = wm_class.trim().to_ascii_lowercase();
    let app = app_id.trim().to_ascii_lowercase();
    if wm.is_empty() && app.is_empty() {
        return false;
    }
    list.iter().any(|entry| {
        let e = entry.trim().to_ascii_lowercase();
        !e.is_empty() && (wm == e || app == e || wm.contains(&e) || app.contains(&e))
    })
}

/// Locate an executable file on `$PATH`.
pub fn find_in_path(program: &str) -> Option<PathBuf> {
    let path_var = env::var_os("PATH")?;
    for dir in env::split_paths(&path_var) {
        let candidate = dir.join(program);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn terminal_detection_handles_ptyxis_and_standard_apps() {
        let cfg = Config::default();
        assert!(cfg.is_terminal("Ptyxis", "org.gnome.Ptyxis"));
        assert!(cfg.is_terminal("org.gnome.Ptyxis", ""));
        assert!(cfg.is_terminal("kitty", "kitty"));
        assert!(cfg.is_terminal("Alacritty", "Alacritty"));
        assert!(!cfg.is_terminal("firefox", "org.mozilla.firefox"));
        assert!(!cfg.is_terminal("org.gnome.TextEditor", "org.gnome.TextEditor"));
    }

    #[test]
    fn sensitive_detection_flags_auth_and_password_managers() {
        let cfg = Config::default();
        assert!(cfg.is_sensitive_app("gcr-prompter", ""));
        assert!(cfg.is_sensitive_app("KeePassXC", "org.keepassxc.KeePassXC"));
        assert!(!cfg.is_sensitive_app("Ptyxis", "org.gnome.Ptyxis"));
    }

    #[test]
    fn toml_partial_override_preserves_defaults() {
        let parsed: Config = toml::from_str(
            r#"
            [engine]
            device = "cuda"
            quantization = "fp16"
            "#,
        )
        .expect("parse partial config");
        assert_eq!(parsed.engine.device, "cuda");
        assert_eq!(parsed.engine.quantization, "fp16");
        assert_eq!(parsed.engine.language, "en");
        assert_eq!(parsed.engine.backend, "onnx");
        assert_eq!(parsed.audio.target_sample_rate, 16_000);
        assert!(parsed.is_terminal("Ptyxis", "org.gnome.Ptyxis"));
    }

    #[test]
    fn native_backend_config_and_cli_overrides_work() {
        let mut parsed: Config = toml::from_str(
            r#"
            [engine]
            backend = "native"
            device = "vulkan:dgpu"
            quantization = "q8_0"
            "#,
        )
        .expect("parse native config");
        assert_eq!(parsed.engine.backend, "native");
        assert_eq!(parsed.engine.device, "vulkan:dgpu");
        assert_eq!(parsed.engine.quantization, "q8_0");

        parsed.apply_cli_engine_overrides(
            Some("auto".into()),
            Some(PathBuf::from("/opt/custom-worker")),
            Some("vulkan:igpu".into()),
            Some("q4_k_m".into()),
        );
        assert_eq!(parsed.engine.backend, "auto");
        assert_eq!(parsed.engine.device, "vulkan:igpu");
        assert_eq!(parsed.engine.quantization, "q4_k_m");
        assert_eq!(
            parsed.resolve_engine_bin(),
            Some(PathBuf::from("/opt/custom-worker"))
        );
    }
}
