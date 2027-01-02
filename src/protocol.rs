//! Canonical NDJSON v1 protocol types for:
//! 1. Private control/dock Unix socket (`$XDG_RUNTIME_DIR/inkwisp/control.sock`).
//! 2. Persistent child ASR worker (`inkwisp-engine serve --stdio`).

use serde::{Deserialize, Serialize};
use std::fmt;

pub const PROTOCOL_VERSION: u32 = 1;

// ============================================================================
// Control Socket (CLI & GNOME Shell Dock Extension <-> Daemon)
// ============================================================================

/// Live dock visual & lifecycle state.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DockState {
    Idle,
    Listening,
    Transcribing,
    Pasted,
    Copied,
    Error,
    Cancelled,
}

impl DockState {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Idle => "idle",
            Self::Listening => "listening",
            Self::Transcribing => "transcribing",
            Self::Pasted => "pasted",
            Self::Copied => "copied",
            Self::Error => "error",
            Self::Cancelled => "cancelled",
        }
    }
}

/// Delivery mode requested from the trusted GNOME Shell dock client.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeliverAction {
    Paste,
    CopyOnly,
}

/// Paste keyboard chord selected for the target window.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum PasteChord {
    #[serde(rename = "ctrl_shift_v", alias = "ctrl+shift+v")]
    CtrlShiftV,
    #[serde(rename = "ctrl_v", alias = "ctrl+v")]
    CtrlV,
}

/// Focused-window & lock snapshot supplied by the GNOME Shell extension.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct FocusSnapshot {
    pub window_id: u64,
    pub wm_class: String,
    pub app_id: String,
    pub pid: u32,
    pub is_terminal: bool,
    #[serde(alias = "locked")]
    pub screen_locked: bool,
    #[serde(alias = "sensitive")]
    pub is_sensitive: bool,
    /// Explicit editable-field signal from Wayland text-input-v3 or IBus context.
    /// `None` preserves backwards compatibility with minimal clients that omit it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub is_editable: Option<bool>,
    /// `"confirmed" | "ambiguous" | "non_editable" | "none"`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub editable_confidence: Option<String>,
    /// `"ctrl_shift_v" | "ctrl_v" | "none"`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub paste_chord: Option<String>,
    /// Opaque control-focus fingerprint detecting same-window target changes (no text/titles).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_key: Option<String>,
    /// `"wayland_text_input" | "ibus_context" | "none"`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub signal_source: Option<String>,
}

impl FocusSnapshot {
    /// Best human-readable identifier for the target app (never sensitive text).
    pub fn target_label(&self) -> Option<String> {
        if !self.app_id.trim().is_empty() {
            Some(self.app_id.clone())
        } else if !self.wm_class.trim().is_empty() {
            Some(self.wm_class.clone())
        } else {
            None
        }
    }
}

/// Dock client capabilities accepted as either a structured object or string list.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(untagged)]
pub enum DockCapabilities {
    Object(DockCapabilitiesObj),
    List(Vec<String>),
    #[default]
    None,
}

impl DockCapabilities {
    pub fn supports_delivery(&self) -> bool {
        match self {
            Self::Object(o) => o.clipboard || o.paste_chord,
            Self::List(items) => items
                .iter()
                .any(|s| s == "clipboard_write" || s == "paste_chord" || s == "clipboard"),
            Self::None => false,
        }
    }

    pub fn shortcut_label(&self) -> Option<&str> {
        match self {
            Self::Object(o) => o.hotkey.as_deref(),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct DockCapabilitiesObj {
    pub focus: bool,
    pub clipboard: bool,
    pub paste_chord: bool,
    pub hotkey: Option<String>,
}

/// Inbound NDJSON messages from CLI or GNOME Shell dock extension.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum ClientRequest {
    Subscribe {
        #[serde(default)]
        role: Option<String>,
        #[serde(default)]
        client: Option<String>,
        #[serde(default, alias = "protocol")]
        protocol_version: Option<u32>,
        #[serde(default)]
        spectrum_bins: Option<usize>,
        #[serde(default)]
        capabilities: DockCapabilities,
        #[serde(default)]
        shortcut: Option<String>,
    },
    Toggle {
        #[serde(default)]
        source: Option<String>,
        #[serde(default)]
        focus: Option<FocusSnapshot>,
    },
    Start {
        #[serde(default)]
        source: Option<String>,
        #[serde(default)]
        focus: Option<FocusSnapshot>,
    },
    Stop {
        #[serde(default)]
        source: Option<String>,
        #[serde(default)]
        focus: Option<FocusSnapshot>,
    },
    Cancel {
        #[serde(default)]
        source: Option<String>,
        #[serde(default)]
        reason: Option<String>,
        #[serde(default)]
        session_id: Option<u64>,
    },
    Status,
    Health,
    Reload,
    Shutdown,
    #[serde(alias = "focus_reply")]
    FocusUpdate {
        #[serde(default)]
        focus: Option<FocusSnapshot>,
        #[serde(default)]
        window_id: Option<u64>,
        #[serde(default)]
        wm_class: Option<String>,
        #[serde(default)]
        app_id: Option<String>,
        #[serde(default)]
        pid: Option<u32>,
        #[serde(default)]
        is_terminal: Option<bool>,
        #[serde(default, alias = "locked")]
        screen_locked: Option<bool>,
        #[serde(default, alias = "sensitive")]
        is_sensitive: Option<bool>,
        #[serde(default)]
        is_editable: Option<bool>,
        #[serde(default)]
        editable_confidence: Option<String>,
        #[serde(default)]
        paste_chord: Option<String>,
        #[serde(default)]
        target_key: Option<String>,
        #[serde(default)]
        signal_source: Option<String>,
    },
    #[serde(alias = "deliver_reply")]
    DeliveryAck {
        session_id: u64,
        outcome: String,
        #[serde(default)]
        detail: Option<String>,
    },
    TranscribeFile {
        wav_path: String,
        #[serde(default)]
        language: Option<String>,
        #[serde(default)]
        mode: Option<String>,
        #[serde(default)]
        raw: bool,
    },
}

impl ClientRequest {
    /// Extract normalized `FocusSnapshot` from either nested or flat `FocusUpdate`.
    pub fn extract_focus_update(&self) -> Option<FocusSnapshot> {
        if let Self::FocusUpdate {
            focus,
            window_id,
            wm_class,
            app_id,
            pid,
            is_terminal,
            screen_locked,
            is_sensitive,
            is_editable,
            editable_confidence,
            paste_chord,
            target_key,
            signal_source,
        } = self
        {
            if let Some(f) = focus {
                return Some(f.clone());
            }
            return Some(FocusSnapshot {
                window_id: window_id.unwrap_or(0),
                wm_class: wm_class.clone().unwrap_or_default(),
                app_id: app_id.clone().unwrap_or_default(),
                pid: pid.unwrap_or(0),
                is_terminal: is_terminal.unwrap_or(false),
                screen_locked: screen_locked.unwrap_or(false),
                is_sensitive: is_sensitive.unwrap_or(false),
                is_editable: *is_editable,
                editable_confidence: editable_confidence.clone(),
                paste_chord: paste_chord.clone(),
                target_key: target_key.clone(),
                signal_source: signal_source.clone(),
            });
        }
        None
    }
}

/// Outbound events sent from daemon to subscribed dock clients.
#[derive(Clone, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum DaemonEvent {
    Subscribed {
        ok: bool,
        protocol_version: u32,
    },
    State {
        protocol_version: u32,
        session_id: u64,
        state: DockState,
        detail: Option<String>,
        target_app: Option<String>,
        is_terminal: bool,
        elapsed_ms: u64,
        engine_ready: bool,
    },
    Audio {
        session_id: u64,
        bins: Vec<f32>,
        rms: f32,
        energy: f32,
        speaking: bool,
        elapsed_ms: u64,
    },
    Health {
        protocol_version: u32,
        engine_ready: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        backend: Option<String>,
        model_id: String,
        device: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        device_name: Option<String>,
        provider: String,
        quantization: String,
        shortcut: String,
    },
    Deliver {
        session_id: u64,
        text: String,
        action: DeliverAction,
        expected_window_id: u64,
        paste_chord: PasteChord,
    },
}

impl fmt::Debug for DaemonEvent {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Subscribed {
                ok,
                protocol_version,
            } => f
                .debug_struct("Subscribed")
                .field("ok", ok)
                .field("protocol_version", protocol_version)
                .finish(),
            Self::State {
                session_id,
                state,
                detail,
                target_app,
                is_terminal,
                elapsed_ms,
                engine_ready,
                ..
            } => f
                .debug_struct("State")
                .field("session_id", session_id)
                .field("state", state)
                .field("detail", detail)
                .field("target_app", target_app)
                .field("is_terminal", is_terminal)
                .field("elapsed_ms", elapsed_ms)
                .field("engine_ready", engine_ready)
                .finish(),
            Self::Audio {
                session_id,
                bins,
                rms,
                energy,
                speaking,
                elapsed_ms,
            } => f
                .debug_struct("Audio")
                .field("session_id", session_id)
                .field("bins_len", &bins.len())
                .field("rms", rms)
                .field("energy", energy)
                .field("speaking", speaking)
                .field("elapsed_ms", elapsed_ms)
                .finish(),
            Self::Health {
                engine_ready,
                model_id,
                device,
                quantization,
                shortcut,
                ..
            } => f
                .debug_struct("Health")
                .field("engine_ready", engine_ready)
                .field("model_id", model_id)
                .field("device", device)
                .field("quantization", quantization)
                .field("shortcut", shortcut)
                .finish(),
            Self::Deliver {
                session_id,
                text,
                action,
                expected_window_id,
                paste_chord,
            } => f
                .debug_struct("Deliver")
                .field("session_id", session_id)
                .field("text", &format!("<redacted: {} chars>", text.chars().count()))
                .field("action", action)
                .field("expected_window_id", expected_window_id)
                .field("paste_chord", paste_chord)
                .finish(),
        }
    }
}

/// Immediate reply to one-shot CLI / control commands.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CommandReply {
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub state: Option<DockState>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub session_id: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub status: Option<DaemonStatusSnapshot>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub transcription: Option<OfflineTranscribeReport>,
}

/// Strictly allowlisted outcome codes for the in-memory `last_session` status summary.
/// Never carries transcripts, audio, window titles, app IDs, or arbitrary error strings.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LastSessionOutcome {
    Pasted,
    Copied,
    NoSpeechRecognized,
    MicrophoneSilent,
    Cancelled,
    ShortTap,
    ScreenLocked,
    SensitiveFocus,
    AudioCaptureFailed,
    AudioStreamDisconnected,
    AsrFailed,
    DeliveryTimeout,
    DeliveryFailed,
    Error,
}

impl LastSessionOutcome {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Pasted => "pasted",
            Self::Copied => "copied",
            Self::NoSpeechRecognized => "no_speech_recognized",
            Self::MicrophoneSilent => "microphone_silent",
            Self::Cancelled => "cancelled",
            Self::ShortTap => "short_tap",
            Self::ScreenLocked => "screen_locked",
            Self::SensitiveFocus => "sensitive_focus",
            Self::AudioCaptureFailed => "audio_capture_failed",
            Self::AudioStreamDisconnected => "audio_stream_disconnected",
            Self::AsrFailed => "asr_failed",
            Self::DeliveryTimeout => "delivery_timeout",
            Self::DeliveryFailed => "delivery_failed",
            Self::Error => "error",
        }
    }

    /// Map a terminal dock state and optional internal detail code onto the closed allowlist.
    /// Arbitrary or unknown strings are never passed through.
    pub fn from_state_and_detail(state: DockState, detail: Option<&str>) -> Self {
        match state {
            DockState::Pasted => Self::Pasted,
            DockState::Copied => Self::Copied,
            DockState::Cancelled => match detail {
                Some("short_tap") => Self::ShortTap,
                Some("screen_locked" | "cancelled_screen_locked") => Self::ScreenLocked,
                Some("sensitive_focus" | "sensitive_window" | "cancelled_sensitive") => {
                    Self::SensitiveFocus
                }
                _ => Self::Cancelled,
            },
            DockState::Error => match detail {
                Some("no_speech_recognized") => Self::NoSpeechRecognized,
                Some("microphone_silent") => Self::MicrophoneSilent,
                Some("audio_capture_failed") => Self::AudioCaptureFailed,
                Some("audio_stream_disconnected") => Self::AudioStreamDisconnected,
                Some("asr_failed") => Self::AsrFailed,
                Some("delivery_timeout") => Self::DeliveryTimeout,
                Some("delivery_failed" | "clipboard_failed") => Self::DeliveryFailed,
                _ => Self::Error,
            },
            DockState::Idle | DockState::Listening | DockState::Transcribing => Self::Error,
        }
    }
}

/// Minimal privacy-safe in-memory summary of the most recently finished session,
/// retained after auto-idle so `inkwisp status --json` shows what happened.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LastSessionSummary {
    pub session_id: u64,
    pub outcome: LastSessionOutcome,
    pub recording_ms: u64,
}

/// Detailed daemon status returned by `inkwisp status --json`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DaemonStatusSnapshot {
    pub protocol_version: u32,
    pub state: DockState,
    pub session_id: u64,
    pub engine_ready: bool,
    pub dock_connected: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub backend: Option<String>,
    pub model_id: String,
    pub device: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_name: Option<String>,
    pub provider: String,
    pub quantization: String,
    pub language: String,
    pub mode: String,
    pub shortcut: String,
    pub cold_start_ms: Option<f64>,
    pub daemon_rss_kb: Option<u64>,
    pub engine_rss_kb: Option<u64>,
    pub sessions_completed: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_session: Option<LastSessionSummary>,
    /// Stop received to delivery acknowledgement, not a GUI paint measurement.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_delivery_ms: Option<u64>,
}

/// Structured timing/accuracy report for `inkwisp transcribe-file --json`.
#[derive(Clone, Serialize, Deserialize)]
pub struct OfflineTranscribeReport {
    pub ok: bool,
    pub text: String,
    pub audio_s: f64,
    pub preprocess_ms: f64,
    pub ipc_ms: f64,
    pub infer_ms: f64,
    pub postprocess_ms: f64,
    pub total_ms: f64,
    pub rtf: f64,
    pub chunks: usize,
    pub speech_detected: bool,
    pub digital_silence: bool,
    pub daemon_rss_kb: Option<u64>,
    pub engine_rss_kb: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub backend: Option<String>,
    pub model_id: String,
    pub device: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub device_name: Option<String>,
    pub provider: String,
    pub quantization: String,
}

impl fmt::Debug for OfflineTranscribeReport {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("OfflineTranscribeReport")
            .field("ok", &self.ok)
            .field(
                "text",
                &format!("<redacted: {} chars>", self.text.chars().count()),
            )
            .field("audio_s", &self.audio_s)
            .field("total_ms", &self.total_ms)
            .field("chunks", &self.chunks)
            .field("speech_detected", &self.speech_detected)
            .finish()
    }
}

// ============================================================================
// Engine Child Worker Protocol (`inkwisp-engine serve --stdio`)
// ============================================================================

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct EngineCapabilities {
    pub sample_rate: u32,
    pub channels: u32,
    pub pcm_formats: Vec<String>,
    pub preferred_max_segment_s: f32,
    pub hard_max_segment_s: f32,
    pub min_audio_s: f32,
    pub recommended_overlap_s: f32,
    pub supports_streaming: bool,
    pub supports_timestamps: bool,
    pub modes: Vec<String>,
    pub languages: Vec<String>,
    pub auto_language: bool,
}

/// Flexible error representation accepting either `"error": "msg"` or `"error": {"code":..., "message":...}`.
#[derive(Debug, Clone, Deserialize)]
#[serde(untagged)]
pub enum EngineErrorField {
    Text(String),
    Structured {
        #[serde(default)]
        code: String,
        #[serde(default)]
        message: String,
    },
}

impl EngineErrorField {
    pub fn is_cancelled(&self) -> bool {
        match self {
            Self::Text(s) => s.eq_ignore_ascii_case("cancelled"),
            Self::Structured { code, message } => {
                code.eq_ignore_ascii_case("cancelled") || message.eq_ignore_ascii_case("cancelled")
            }
        }
    }

    pub fn message(&self) -> String {
        match self {
            Self::Text(s) => s.clone(),
            Self::Structured { code, message } => {
                if code.is_empty() {
                    message.clone()
                } else if message.is_empty() {
                    code.clone()
                } else {
                    format!("{code}: {message}")
                }
            }
        }
    }
}

/// Startup handshake emitted on stdout by `inkwisp-engine` or `inkwisp-native-engine`.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct EngineStartupEvent {
    pub event: String,
    pub ok: Option<bool>,
    pub protocol_version: Option<u32>,
    pub backend: Option<String>,
    pub model_id: String,
    pub model_revision: Option<String>,
    pub device: String,
    pub device_name: Option<String>,
    pub device_type: Option<String>,
    pub provider: String,
    pub encoder_provider: Option<String>,
    pub decoder_provider: Option<String>,
    pub quantization: String,
    pub load_ms: Option<f64>,
    pub warmup_ms: Option<f64>,
    pub rss_mb: Option<f64>,
    pub capabilities: Option<EngineCapabilities>,
    pub error_code: Option<String>,
    pub error: Option<EngineErrorField>,
}

impl EngineStartupEvent {
    pub fn is_ready_ok(&self) -> bool {
        self.event == "ready" && self.ok.unwrap_or(true) && self.error.is_none()
    }
}

/// Requests written as NDJSON lines on the engine child's stdin.
#[derive(Debug, Clone, Serialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum EngineRequest<'a> {
    Health {
        id: u64,
    },
    Capabilities {
        id: u64,
    },
    TranscribePcm {
        id: u64,
        sample_rate: u32,
        channels: u32,
        format: &'a str,
        pcm_bytes: usize,
        language: &'a str,
        mode: &'a str,
        timestamps: bool,
    },
    Cancel {
        id: u64,
        target_id: u64,
    },
    SetConfig {
        id: u64,
        device: &'a str,
        quantization: &'a str,
        language: &'a str,
        mode: &'a str,
    },
    Unload {
        id: u64,
    },
    Shutdown {
        id: u64,
    },
}

/// Responses read as NDJSON lines from the engine child's stdout.
#[derive(Clone, Default, Deserialize)]
#[serde(default)]
pub struct EngineResponse {
    pub id: u64,
    pub ok: bool,
    pub ready: Option<bool>,
    pub cancelled: Option<bool>,
    pub cancelled_id: Option<u64>,
    pub text: Option<String>,
    pub language: Option<String>,
    pub mode: Option<String>,
    pub audio_s: Option<f64>,
    pub infer_ms: Option<f64>,
    pub rtf: Option<f64>,
    pub chunks: Option<usize>,
    pub model_id: Option<String>,
    pub device: Option<String>,
    pub provider: Option<String>,
    pub quantization: Option<String>,
    pub rss_mb: Option<f64>,
    pub capabilities: Option<EngineCapabilities>,
    pub error_code: Option<String>,
    pub error: Option<EngineErrorField>,
}

impl EngineResponse {
    pub fn was_cancelled(&self) -> bool {
        self.cancelled.unwrap_or(false)
            || self
                .error_code
                .as_deref()
                .map(|c| c.eq_ignore_ascii_case("cancelled"))
                .unwrap_or(false)
            || self
                .error
                .as_ref()
                .map(EngineErrorField::is_cancelled)
                .unwrap_or(false)
    }

    pub fn error_message(&self) -> String {
        self.error
            .as_ref()
            .map(EngineErrorField::message)
            .unwrap_or_else(|| "unknown engine error".to_string())
    }
}

impl fmt::Debug for EngineResponse {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EngineResponse")
            .field("id", &self.id)
            .field("ok", &self.ok)
            .field("cancelled", &self.cancelled)
            .field(
                "text",
                &self
                    .text
                    .as_ref()
                    .map(|t| format!("<redacted: {} chars>", t.chars().count())),
            )
            .field("infer_ms", &self.infer_ms)
            .field("error", &self.error)
            .finish()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_subscribe_with_object_or_list_capabilities() {
        let obj_line = r#"{"op":"subscribe","role":"dock","protocol_version":1,"spectrum_bins":24,"capabilities":{"focus":true,"clipboard":true,"paste_chord":true,"hotkey":"<Super><Alt>v"}}"#;
        let req: ClientRequest = serde_json::from_str(obj_line).expect("parse obj subscribe");
        if let ClientRequest::Subscribe { capabilities, .. } = req {
            assert!(capabilities.supports_delivery());
            assert_eq!(capabilities.shortcut_label(), Some("<Super><Alt>v"));
        } else {
            panic!("wrong variant");
        }

        let list_line = r#"{"op":"subscribe","role":"dock","protocol":1,"spectrum_bins":24,"capabilities":["dock_ui","focus_snapshot","clipboard_write","paste_chord"]}"#;
        let req2: ClientRequest = serde_json::from_str(list_line).expect("parse list subscribe");
        if let ClientRequest::Subscribe { capabilities, .. } = req2 {
            assert!(capabilities.supports_delivery());
        } else {
            panic!("wrong variant");
        }
    }

    #[test]
    fn parses_both_flat_and_nested_focus_updates() {
        let flat = r#"{"op":"focus_update","window_id":42,"wm_class":"Ptyxis","app_id":"org.gnome.Ptyxis","is_terminal":true,"screen_locked":false,"is_sensitive":false}"#;
        let r1: ClientRequest = serde_json::from_str(flat).expect("flat focus");
        let f1 = r1.extract_focus_update().expect("extract flat");
        assert_eq!(f1.window_id, 42);
        assert!(f1.is_terminal);

        let nested = r#"{"op":"focus_update","focus":{"window_id":99,"wm_class":"firefox","app_id":"org.mozilla.firefox","is_terminal":false,"screen_locked":true}}"#;
        let r2: ClientRequest = serde_json::from_str(nested).expect("nested focus");
        let f2 = r2.extract_focus_update().expect("extract nested");
        assert_eq!(f2.window_id, 99);
        assert!(f2.screen_locked);
    }

    #[test]
    fn last_session_outcome_strictly_allowlists_and_never_passes_arbitrary_strings() {
        assert_eq!(
            LastSessionOutcome::from_state_and_detail(
                DockState::Error,
                Some("no_speech_recognized")
            ),
            LastSessionOutcome::NoSpeechRecognized
        );
        assert_eq!(
            LastSessionOutcome::from_state_and_detail(
                DockState::Error,
                Some("microphone_silent")
            ),
            LastSessionOutcome::MicrophoneSilent
        );
        assert_eq!(
            LastSessionOutcome::from_state_and_detail(
                DockState::Error,
                Some("arbitrary secret error /home/user/foo")
            ),
            LastSessionOutcome::Error
        );
        assert_eq!(
            LastSessionOutcome::from_state_and_detail(
                DockState::Cancelled,
                Some("arbitrary cancel reason")
            ),
            LastSessionOutcome::Cancelled
        );
        let summary = LastSessionSummary {
            session_id: 3,
            outcome: LastSessionOutcome::NoSpeechRecognized,
            recording_ms: 4120,
        };
        let wire = serde_json::to_string(&summary).expect("serialize last_session");
        assert_eq!(
            wire,
            r#"{"session_id":3,"outcome":"no_speech_recognized","recording_ms":4120}"#
        );
    }

    #[test]
    fn deliver_event_debug_redacts_text() {
        let ev = DaemonEvent::Deliver {
            session_id: 7,
            text: "super secret phrase".to_string(),
            action: DeliverAction::Paste,
            expected_window_id: 123,
            paste_chord: PasteChord::CtrlShiftV,
        };
        let dbg = format!("{ev:?}");
        assert!(!dbg.contains("super secret"));
        assert!(dbg.contains("19 chars"));
        let wire = serde_json::to_string(&ev).expect("serialize");
        assert!(wire.contains(r#""paste_chord":"ctrl_shift_v""#));
    }

    #[test]
    fn engine_response_handles_string_and_structured_errors() {
        let s: EngineResponse =
            serde_json::from_str(r#"{"id":2,"ok":false,"cancelled":true,"error":"cancelled"}"#)
                .expect("string err");
        assert!(s.was_cancelled());

        let o: EngineResponse = serde_json::from_str(
            r#"{"id":3,"ok":false,"error":{"code":"CANCELLED","message":"user cancelled"}}"#,
        )
        .expect("structured err");
        assert!(o.was_cancelled());
    }
}
