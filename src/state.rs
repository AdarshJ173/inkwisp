//! Pure, deterministic dictation coordinator state machine.
//!
//! Decoupled from OS I/O so every lifecycle, cancellation, focus-drift,
//! lock-screen, and sensitive-window rule is exhaustively unit-testable.

use crate::config::Config;
use crate::privacy::SensitiveText;
use crate::protocol::{
    DeliverAction, DockState, FocusSnapshot, LastSessionOutcome, LastSessionSummary, PasteChord,
};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

const MAX_REMEMBERED_CANCELLED: usize = 64;

/// Side-effect commands returned by state transitions for the daemon runtime to execute.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Effect {
    StartAudioCapture {
        session_id: u64,
    },
    StopAudioCaptureAndFinalize {
        session_id: u64,
    },
    AbortAudioCapture {
        session_id: u64,
    },
    CancelEngineWork {
        session_id: u64,
    },
    BroadcastState {
        session_id: u64,
        state: DockState,
        detail: Option<String>,
        target_app: Option<String>,
        is_terminal: bool,
        elapsed_ms: u64,
    },
    ScheduleAutoIdle {
        session_id: u64,
        delay_ms: u64,
    },
}

/// Security-enforced delivery plan computed once transcription finishes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DeliveryDecision {
    /// Cancel entirely: zero clipboard write, zero paste.
    DropCancelled { reason: String },
    /// Empty or silence-only utterance: collapse cleanly to idle.
    Empty { detail: Option<String> },
    /// Deliver via authenticated GNOME Shell dock socket.
    DeliverDock {
        session_id: u64,
        action: DeliverAction,
        expected_window_id: u64,
        paste_chord: PasteChord,
    },
    /// Deliver outside GNOME (no dock connected): unlocked copy-only via `wl-copy`, never blind paste.
    FallbackWlCopy { session_id: u64 },
}

#[derive(Debug)]
pub struct Coordinator {
    state: DockState,
    session_id: u64,
    active_started_at: Option<Instant>,
    active_recording_ms: Option<u64>,
    last_hotkey_toggle_at: Option<Instant>,
    start_focus: Option<FocusSnapshot>,
    latest_focus: Option<FocusSnapshot>,
    dbus_screen_locked: bool,
    dock_connected: bool,
    dock_can_deliver: bool,
    engine_ready: bool,
    sessions_completed: u64,
    last_session: Option<LastSessionSummary>,
    last_delivery_ms: Option<u64>,
    cancelled_sessions: VecDeque<u64>,
    debounce: Duration,
    auto_idle_ms: u64,
    cancel_idle_ms: u64,
}

impl Coordinator {
    pub fn new(config: &Config) -> Self {
        Self {
            state: DockState::Idle,
            session_id: 0,
            active_started_at: None,
            active_recording_ms: None,
            last_hotkey_toggle_at: None,
            start_focus: None,
            latest_focus: None,
            dbus_screen_locked: false,
            dock_connected: false,
            dock_can_deliver: false,
            engine_ready: false,
            sessions_completed: 0,
            last_session: None,
            last_delivery_ms: None,
            cancelled_sessions: VecDeque::with_capacity(MAX_REMEMBERED_CANCELLED),
            debounce: Duration::from_millis(config.delivery.debounce_ms),
            auto_idle_ms: config.delivery.auto_idle_ms,
            cancel_idle_ms: config.delivery.cancel_idle_ms,
        }
    }

    pub fn reload_timing(&mut self, config: &Config) {
        self.debounce = Duration::from_millis(config.delivery.debounce_ms);
        self.auto_idle_ms = config.delivery.auto_idle_ms;
        self.cancel_idle_ms = config.delivery.cancel_idle_ms;
    }

    pub fn state(&self) -> DockState {
        self.state
    }

    pub fn session_id(&self) -> u64 {
        self.session_id
    }

    pub fn is_active(&self) -> bool {
        matches!(self.state, DockState::Listening | DockState::Transcribing)
    }

    pub fn elapsed_ms(&self, now: Instant) -> u64 {
        self.active_started_at
            .map(|t| now.saturating_duration_since(t).as_millis() as u64)
            .unwrap_or(0)
    }

    pub fn engine_ready(&self) -> bool {
        self.engine_ready
    }

    pub fn set_engine_ready(&mut self, ready: bool) {
        self.engine_ready = ready;
    }

    pub fn dock_connected(&self) -> bool {
        self.dock_connected
    }

    pub fn set_dock_status(&mut self, connected: bool, can_deliver: bool) {
        self.dock_connected = connected;
        self.dock_can_deliver = connected && can_deliver;
        if !connected {
            self.latest_focus = None;
        }
    }

    pub fn sessions_completed(&self) -> u64 {
        self.sessions_completed
    }

    pub fn last_session(&self) -> Option<LastSessionSummary> {
        self.last_session.clone()
    }

    pub fn last_delivery_ms(&self) -> Option<u64> {
        self.last_delivery_ms
    }

    pub fn is_screen_locked(&self) -> bool {
        self.dbus_screen_locked
            || self
                .latest_focus
                .as_ref()
                .map(|f| f.screen_locked)
                .unwrap_or(false)
            || self
                .start_focus
                .as_ref()
                .map(|f| f.screen_locked)
                .unwrap_or(false)
    }

    pub fn is_session_cancelled(&self, sid: u64) -> bool {
        self.cancelled_sessions.contains(&sid)
    }

    fn mark_cancelled(&mut self, sid: u64) {
        if sid == 0 || self.cancelled_sessions.contains(&sid) {
            return;
        }
        if self.cancelled_sessions.len() >= MAX_REMEMBERED_CANCELLED {
            self.cancelled_sessions.pop_front();
        }
        self.cancelled_sessions.push_back(sid);
    }

    fn target_info(&self, config: &Config) -> (Option<String>, bool) {
        let focus = self.start_focus.as_ref().or(self.latest_focus.as_ref());
        match focus {
            Some(f) => {
                let is_term = f.is_terminal || config.is_terminal(&f.wm_class, &f.app_id);
                (f.target_label(), is_term)
            }
            None => (None, false),
        }
    }

    fn is_focus_sensitive(&self, focus: &FocusSnapshot, config: &Config) -> bool {
        focus.is_sensitive || config.is_sensitive_app(&focus.wm_class, &focus.app_id)
    }

    pub fn handle_toggle(
        &mut self,
        now: Instant,
        focus: Option<FocusSnapshot>,
        external: bool,
        config: &Config,
    ) -> Vec<Effect> {
        if !external {
            if let Some(prev) = self.last_hotkey_toggle_at {
                if now.saturating_duration_since(prev) < self.debounce {
                    return Vec::new();
                }
            }
            self.last_hotkey_toggle_at = Some(now);
        }

        match self.state {
            DockState::Idle
            | DockState::Pasted
            | DockState::Copied
            | DockState::Error
            | DockState::Cancelled => self.handle_start(now, focus, config),
            DockState::Listening => self.handle_stop(now, focus, config),
            DockState::Transcribing => {
                // Pressing toggle while transcribing does not corrupt toggle parity;
                // ignore safely (explicit `cancel` aborts in-flight transcription).
                Vec::new()
            }
        }
    }

    pub fn handle_start(
        &mut self,
        now: Instant,
        focus: Option<FocusSnapshot>,
        config: &Config,
    ) -> Vec<Effect> {
        if let Some(f) = focus {
            self.latest_focus = Some(f);
        }

        // Security invariant: never start dictation when locked or in a password/auth dialog.
        if self.dbus_screen_locked
            || self
                .latest_focus
                .as_ref()
                .map(|f| f.screen_locked || self.is_focus_sensitive(f, config))
                .unwrap_or(false)
        {
            return Vec::new();
        }

        if matches!(self.state, DockState::Listening | DockState::Transcribing) {
            return Vec::new();
        }

        self.session_id = self.session_id.saturating_add(1);
        self.state = DockState::Listening;
        self.active_started_at = Some(now);
        self.active_recording_ms = None;
        self.start_focus = self.latest_focus.clone();

        let (target_app, is_terminal) = self.target_info(config);
        vec![
            Effect::StartAudioCapture {
                session_id: self.session_id,
            },
            Effect::BroadcastState {
                session_id: self.session_id,
                state: DockState::Listening,
                detail: None,
                target_app,
                is_terminal,
                elapsed_ms: 0,
            },
        ]
    }

    pub fn handle_stop(
        &mut self,
        now: Instant,
        focus: Option<FocusSnapshot>,
        config: &Config,
    ) -> Vec<Effect> {
        if let Some(f) = focus {
            self.latest_focus = Some(f);
        }

        if self.state != DockState::Listening {
            return Vec::new();
        }

        // If screen locked or entered sensitive focus right as stop fired, cancel completely!
        let locked = self.dbus_screen_locked
            || self
                .latest_focus
                .as_ref()
                .map(|f| f.screen_locked)
                .unwrap_or(false);
        if locked {
            return self.handle_cancel(now, Some(self.session_id), "screen_locked", config);
        }
        if self
            .latest_focus
            .as_ref()
            .map(|f| self.is_focus_sensitive(f, config))
            .unwrap_or(false)
        {
            return self.handle_cancel(now, Some(self.session_id), "sensitive_focus", config);
        }

        self.state = DockState::Transcribing;
        let elapsed_ms = self.elapsed_ms(now);
        self.active_recording_ms = Some(elapsed_ms);
        let (target_app, is_terminal) = self.target_info(config);

        vec![
            Effect::StopAudioCaptureAndFinalize {
                session_id: self.session_id,
            },
            Effect::BroadcastState {
                session_id: self.session_id,
                state: DockState::Transcribing,
                detail: None,
                target_app,
                is_terminal,
                elapsed_ms,
            },
        ]
    }

    pub fn handle_cancel(
        &mut self,
        now: Instant,
        requested_session: Option<u64>,
        reason: &str,
        config: &Config,
    ) -> Vec<Effect> {
        if let Some(req_sid) = requested_session {
            if req_sid != 0 && req_sid != self.session_id {
                self.mark_cancelled(req_sid);
                return Vec::new();
            }
        }

        if !self.is_active() {
            return Vec::new();
        }

        let sid = self.session_id;
        let was_listening = self.state == DockState::Listening;
        let elapsed_ms = self.elapsed_ms(now);
        let recording_ms = self.active_recording_ms.take().unwrap_or(elapsed_ms);
        let (target_app, is_terminal) = self.target_info(config);

        self.mark_cancelled(sid);
        self.last_delivery_ms = None;
        self.last_session = Some(LastSessionSummary {
            session_id: sid,
            outcome: LastSessionOutcome::from_state_and_detail(
                DockState::Cancelled,
                Some(reason),
            ),
            recording_ms,
        });
        self.state = DockState::Cancelled;
        self.active_started_at = None;
        self.start_focus = None;

        let mut effects = Vec::new();
        if was_listening {
            effects.push(Effect::AbortAudioCapture { session_id: sid });
        }
        effects.push(Effect::CancelEngineWork { session_id: sid });
        effects.push(Effect::BroadcastState {
            session_id: sid,
            state: DockState::Cancelled,
            detail: Some(reason.to_string()),
            target_app,
            is_terminal,
            elapsed_ms,
        });
        effects.push(Effect::ScheduleAutoIdle {
            session_id: sid,
            delay_ms: self.cancel_idle_ms,
        });
        effects
    }

    pub fn handle_focus_update(
        &mut self,
        now: Instant,
        focus: FocusSnapshot,
        config: &Config,
    ) -> Vec<Effect> {
        let locked = focus.screen_locked;
        let sensitive = self.is_focus_sensitive(&focus, config);
        self.latest_focus = Some(focus);

        if self.is_active() {
            if locked {
                return self.handle_cancel(now, Some(self.session_id), "screen_locked", config);
            }
            if sensitive {
                return self.handle_cancel(now, Some(self.session_id), "sensitive_focus", config);
            }
        }
        Vec::new()
    }

    pub fn handle_dbus_lock_changed(
        &mut self,
        now: Instant,
        locked: bool,
        config: &Config,
    ) -> Vec<Effect> {
        self.dbus_screen_locked = locked;
        if locked && self.is_active() {
            return self.handle_cancel(now, Some(self.session_id), "screen_locked", config);
        }
        Vec::new()
    }

    /// Evaluate all security and focus-match invariants right before delivery.
    pub fn evaluate_delivery(
        &self,
        session_id: u64,
        text: &SensitiveText,
        digital_silence: bool,
        dbus_locked_now: bool,
        config: &Config,
    ) -> DeliveryDecision {
        // 1. Stale or cancelled session guard.
        if session_id != self.session_id
            || self.is_session_cancelled(session_id)
            || self.state != DockState::Transcribing
        {
            return DeliveryDecision::DropCancelled {
                reason: "stale_session".to_string(),
            };
        }

        // 2. Screen lock guard (defense-in-depth: D-Bus + extension snapshots).
        if dbus_locked_now || self.is_screen_locked() {
            return DeliveryDecision::DropCancelled {
                reason: "screen_locked".to_string(),
            };
        }

        // 3. Password/auth/sensitive window guard.
        if self
            .latest_focus
            .as_ref()
            .map(|f| self.is_focus_sensitive(f, config))
            .unwrap_or(false)
            || self
                .start_focus
                .as_ref()
                .map(|f| self.is_focus_sensitive(f, config))
                .unwrap_or(false)
        {
            return DeliveryDecision::DropCancelled {
                reason: "sensitive_focus".to_string(),
            };
        }

        // 4. Empty or muted-microphone utterance (non-cancelled, unlocked, non-sensitive).
        if text.is_empty() {
            let detail = if digital_silence {
                "microphone_silent".to_string()
            } else {
                "no_speech_recognized".to_string()
            };
            return DeliveryDecision::Empty {
                detail: Some(detail),
            };
        }

        // 5. Trusted GNOME Shell dock delivery with strict focus + editable-field check.
        if self.dock_connected && self.dock_can_deliver {
            let start_focus = self.start_focus.as_ref();
            let current_focus = self.latest_focus.as_ref();
            let start_win = start_focus.map(|f| f.window_id).unwrap_or(0);
            let current_win = current_focus.map(|f| f.window_id).unwrap_or(0);

            let window_matches = start_win != 0 && current_win != 0 && start_win == current_win;

            // Defense-in-depth: if the extension supplied editable-target metadata,
            // enforce confirmed editable field AND unchanged control `target_key`.
            let focus_is_confirmed_editable = |f: &FocusSnapshot| -> bool {
                if f.is_editable == Some(false) {
                    return false;
                }
                if let Some(ref conf) = f.editable_confidence {
                    if conf != "confirmed" {
                        return false;
                    }
                }
                if f.paste_chord.as_deref() == Some("none") {
                    return false;
                }
                true
            };

            let editable_ok = start_focus
                .map(focus_is_confirmed_editable)
                .unwrap_or(false)
                && current_focus
                    .map(focus_is_confirmed_editable)
                    .unwrap_or(false);

            let target_key_matches = match (
                start_focus.and_then(|f| f.target_key.as_deref()),
                current_focus.and_then(|f| f.target_key.as_deref()),
            ) {
                (Some(a), Some(b)) => !a.is_empty() && a == b,
                (None, None) => true,
                // One side provided a control fingerprint and the other didn't -> unverifiable.
                _ => false,
            };

            if window_matches && editable_ok && target_key_matches {
                let paste_chord = match current_focus.and_then(|f| f.paste_chord.as_deref()) {
                    Some("ctrl_shift_v") => PasteChord::CtrlShiftV,
                    Some("ctrl_v") => PasteChord::CtrlV,
                    _ => {
                        let is_terminal = current_focus
                            .map(|f| f.is_terminal || config.is_terminal(&f.wm_class, &f.app_id))
                            .unwrap_or(false);
                        if is_terminal {
                            PasteChord::CtrlShiftV
                        } else {
                            PasteChord::CtrlV
                        }
                    }
                };
                return DeliveryDecision::DeliverDock {
                    session_id,
                    action: DeliverAction::Paste,
                    expected_window_id: start_win,
                    paste_chord,
                };
            }

            // Focus changed, non-editable/ambiguous field, or unverifiable -> copy-only, NEVER blind paste.
            return DeliveryDecision::DeliverDock {
                session_id,
                action: DeliverAction::CopyOnly,
                expected_window_id: 0,
                paste_chord: PasteChord::CtrlV,
            };
        }

        // 6. Outside GNOME / no dock connected -> unlocked copy-only via `wl-copy`, never blind paste.
        DeliveryDecision::FallbackWlCopy { session_id }
    }

    pub fn handle_outcome(
        &mut self,
        now: Instant,
        session_id: u64,
        final_state: DockState,
        detail: Option<String>,
        config: &Config,
    ) -> Vec<Effect> {
        if session_id != self.session_id || self.is_session_cancelled(session_id) {
            return Vec::new();
        }

        let elapsed_ms = self.elapsed_ms(now);
        let recording_ms = self.active_recording_ms.take().unwrap_or(elapsed_ms);
        let (target_app, is_terminal) = self.target_info(config);

        if matches!(final_state, DockState::Pasted | DockState::Copied) {
            self.sessions_completed = self.sessions_completed.saturating_add(1);
        }
        if final_state == DockState::Cancelled {
            self.mark_cancelled(session_id);
        }
        if final_state != DockState::Idle {
            self.last_delivery_ms = matches!(final_state, DockState::Pasted | DockState::Copied)
                .then_some(elapsed_ms.saturating_sub(recording_ms));
            self.last_session = Some(LastSessionSummary {
                session_id,
                outcome: LastSessionOutcome::from_state_and_detail(
                    final_state,
                    detail.as_deref(),
                ),
                recording_ms,
            });
        }

        self.state = final_state;
        self.active_started_at = None;
        self.start_focus = None;

        let delay_ms = match final_state {
            DockState::Idle => return vec![Effect::BroadcastState {
                session_id,
                state: DockState::Idle,
                detail,
                target_app: None,
                is_terminal: false,
                elapsed_ms: 0,
            }],
            DockState::Cancelled => self.cancel_idle_ms,
            _ => self.auto_idle_ms,
        };

        vec![
            Effect::BroadcastState {
                session_id,
                state: final_state,
                detail,
                target_app,
                is_terminal,
                elapsed_ms,
            },
            Effect::ScheduleAutoIdle {
                session_id,
                delay_ms,
            },
        ]
    }

    pub fn handle_auto_idle(&mut self, session_id: u64) -> Vec<Effect> {
        if session_id != self.session_id {
            return Vec::new();
        }
        if matches!(
            self.state,
            DockState::Pasted | DockState::Copied | DockState::Error | DockState::Cancelled
        ) {
            self.state = DockState::Idle;
            return vec![Effect::BroadcastState {
                session_id,
                state: DockState::Idle,
                detail: None,
                target_app: None,
                is_terminal: false,
                elapsed_ms: 0,
            }];
        }
        Vec::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::privacy::sanitize_transcript;

    fn ptyxis_focus(window_id: u64) -> FocusSnapshot {
        FocusSnapshot {
            window_id,
            wm_class: "Ptyxis".to_string(),
            app_id: "org.gnome.Ptyxis".to_string(),
            pid: 1000,
            is_terminal: true,
            screen_locked: false,
            is_sensitive: false,
            ..Default::default()
        }
    }

    fn editor_focus(window_id: u64) -> FocusSnapshot {
        FocusSnapshot {
            window_id,
            wm_class: "org.gnome.TextEditor".to_string(),
            app_id: "org.gnome.TextEditor".to_string(),
            pid: 1001,
            is_terminal: false,
            screen_locked: false,
            is_sensitive: false,
            ..Default::default()
        }
    }

    #[test]
    fn toggle_lifecycle_pastes_ptyxis_with_ctrl_shift_v() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        let e1 = c.handle_toggle(t0, Some(ptyxis_focus(50)), false, &cfg);
        assert_eq!(c.state(), DockState::Listening);
        assert!(matches!(e1[0], Effect::StartAudioCapture { session_id: 1 }));

        // Within 30ms debounce -> hotkey ignored
        let debounced = c.handle_toggle(
            t0 + Duration::from_millis(10),
            Some(ptyxis_focus(50)),
            false,
            &cfg,
        );
        assert!(debounced.is_empty());
        assert_eq!(c.state(), DockState::Listening);

        // After debounce -> transitions to Transcribing
        let e2 = c.handle_toggle(
            t0 + Duration::from_millis(50),
            Some(ptyxis_focus(50)),
            false,
            &cfg,
        );
        assert_eq!(c.state(), DockState::Transcribing);
        assert!(matches!(
            e2[0],
            Effect::StopAudioCaptureAndFinalize { session_id: 1 }
        ));

        let txt = sanitize_transcript("echo hello");
        let decision = c.evaluate_delivery(1, &txt, false, false, &cfg);
        assert_eq!(
            decision,
            DeliveryDecision::DeliverDock {
                session_id: 1,
                action: DeliverAction::Paste,
                expected_window_id: 50,
                paste_chord: PasteChord::CtrlShiftV,
            }
        );
    }

    #[test]
    fn focus_change_downgrades_to_copy_only_no_blind_paste() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        c.handle_toggle(t0, Some(ptyxis_focus(50)), true, &cfg);
        c.handle_focus_update(t0 + Duration::from_millis(100), editor_focus(99), &cfg);
        c.handle_stop(t0 + Duration::from_millis(200), None, &cfg);

        let txt = sanitize_transcript("hello");
        let decision = c.evaluate_delivery(1, &txt, false, false, &cfg);
        assert_eq!(
            decision,
            DeliveryDecision::DeliverDock {
                session_id: 1,
                action: DeliverAction::CopyOnly,
                expected_window_id: 0,
                paste_chord: PasteChord::CtrlV,
            }
        );
    }

    #[test]
    fn screen_lock_cancels_entirely_with_zero_copy_or_paste() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        c.handle_toggle(t0, Some(editor_focus(77)), true, &cfg);
        c.handle_stop(t0 + Duration::from_millis(200), None, &cfg);

        let txt = sanitize_transcript("secret");
        // Even if D-Bus reports locked at delivery instant, drop completely!
        let decision = c.evaluate_delivery(1, &txt, false, true, &cfg);
        assert_eq!(
            decision,
            DeliveryDecision::DropCancelled {
                reason: "screen_locked".to_string()
            }
        );

        // Lock mid-session immediately emits cancel effects.
        c.handle_auto_idle(1);
        c.handle_outcome(t0, 1, DockState::Cancelled, None, &cfg);
        c.handle_auto_idle(1);
        c.handle_toggle(t0 + Duration::from_secs(1), Some(editor_focus(77)), true, &cfg);
        let effects = c.handle_dbus_lock_changed(t0 + Duration::from_secs(2), true, &cfg);
        assert_eq!(c.state(), DockState::Cancelled);
        assert!(effects
            .iter()
            .any(|e| matches!(e, Effect::AbortAudioCapture { session_id: 2 })));
        assert!(effects
            .iter()
            .any(|e| matches!(e, Effect::CancelEngineWork { session_id: 2 })));
    }

    #[test]
    fn sensitive_password_dialog_cancels_completely() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        c.handle_toggle(t0, Some(editor_focus(10)), true, &cfg);
        let mut polkit = editor_focus(20);
        polkit.wm_class = "gcr-prompter".to_string();
        let effects = c.handle_focus_update(t0 + Duration::from_millis(50), polkit, &cfg);
        assert_eq!(c.state(), DockState::Cancelled);
        assert!(effects
            .iter()
            .any(|e| matches!(e, Effect::AbortAudioCapture { session_id: 1 })));
    }

    #[test]
    fn stale_cancelled_session_never_delivers() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        c.handle_toggle(t0, Some(editor_focus(10)), true, &cfg);
        c.handle_cancel(t0 + Duration::from_millis(50), Some(1), "user_cancel", &cfg);
        c.handle_auto_idle(1);
        // Start a brand-new session 2
        c.handle_toggle(t0 + Duration::from_millis(600), Some(editor_focus(10)), true, &cfg);
        c.handle_stop(t0 + Duration::from_millis(700), None, &cfg);

        let txt = sanitize_transcript("late result from session 1");
        let decision = c.evaluate_delivery(1, &txt, false, false, &cfg);
        assert_eq!(
            decision,
            DeliveryDecision::DropCancelled {
                reason: "stale_session".to_string()
            }
        );
    }

    #[test]
    fn without_dock_falls_back_to_wl_copy_only() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(false, false);
        let t0 = Instant::now();

        c.handle_toggle(t0, None, true, &cfg);
        c.handle_stop(t0 + Duration::from_millis(100), None, &cfg);
        let txt = sanitize_transcript("hello outside gnome");
        let decision = c.evaluate_delivery(1, &txt, false, false, &cfg);
        assert_eq!(decision, DeliveryDecision::FallbackWlCopy { session_id: 1 });
    }

    #[test]
    fn non_editable_or_target_key_drift_downgrades_to_copy_only() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        // Case 1: ambiguous/non-editable browser canvas -> CopyOnly even with same window_id.
        let mut f = editor_focus(500);
        f.is_editable = Some(false);
        f.editable_confidence = Some("non_editable".to_string());
        f.paste_chord = Some("none".to_string());
        f.target_key = Some("win:500:none".to_string());
        c.handle_start(t0, Some(f), &cfg);
        c.handle_stop(t0 + Duration::from_millis(250), None, &cfg);
        let txt = sanitize_transcript("do not trigger browser shortcuts");
        let decision = c.evaluate_delivery(1, &txt, false, false, &cfg);
        assert_eq!(
            decision,
            DeliveryDecision::DeliverDock {
                session_id: 1,
                action: DeliverAction::CopyOnly,
                expected_window_id: 0,
                paste_chord: PasteChord::CtrlV,
            }
        );

        // Case 2: same window_id, confirmed editable at start, but control target_key changed!
        c.handle_outcome(t0, 1, DockState::Copied, None, &cfg);
        c.handle_auto_idle(1);
        let mut start_f = editor_focus(600);
        start_f.is_editable = Some(true);
        start_f.editable_confidence = Some("confirmed".to_string());
        start_f.paste_chord = Some("ctrl_v".to_string());
        start_f.target_key = Some("win:600:ti:1".to_string());

        let mut moved_f = start_f.clone();
        moved_f.target_key = Some("win:600:ti:2".to_string());

        c.handle_start(t0 + Duration::from_secs(1), Some(start_f), &cfg);
        c.handle_focus_update(t0 + Duration::from_millis(1200), moved_f, &cfg);
        c.handle_stop(t0 + Duration::from_millis(1400), None, &cfg);
        let decision2 = c.evaluate_delivery(2, &txt, false, false, &cfg);
        assert_eq!(
            decision2,
            DeliveryDecision::DeliverDock {
                session_id: 2,
                action: DeliverAction::CopyOnly,
                expected_window_id: 0,
                paste_chord: PasteChord::CtrlV,
            }
        );
    }

    #[test]
    fn receipt_counts_stop_to_ack_only_and_clears_on_cancel() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        let t = Instant::now();
        c.handle_start(t, None, &cfg);
        c.handle_stop(t + Duration::from_millis(2000), None, &cfg);
        c.handle_outcome(t + Duration::from_millis(2041), 1, DockState::Copied, None, &cfg);
        c.handle_auto_idle(1);
        assert_eq!(c.last_delivery_ms(), Some(41));
        c.handle_start(t + Duration::from_secs(3), None, &cfg);
        c.handle_cancel(t + Duration::from_secs(4), None, "user_cancel", &cfg);
        assert_eq!(c.last_delivery_ms(), None);
    }

    #[test]
    fn empty_recognition_distinguishes_no_speech_recognized_from_microphone_silent() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();

        // Session 1: non-silent audio -> empty ASR result => no_speech_recognized (not silent Idle).
        c.handle_start(t0, Some(editor_focus(700)), &cfg);
        c.handle_stop(t0 + Duration::from_millis(2400), None, &cfg);
        let empty = sanitize_transcript("");
        let d1 = c.evaluate_delivery(1, &empty, false, false, &cfg);
        assert_eq!(
            d1,
            DeliveryDecision::Empty {
                detail: Some("no_speech_recognized".to_string()),
            }
        );
        let eff1 = c.handle_outcome(
            t0 + Duration::from_millis(2750),
            1,
            DockState::Error,
            Some("no_speech_recognized".to_string()),
            &cfg,
        );
        assert!(eff1.iter().any(|e| matches!(
            e,
            Effect::BroadcastState {
                session_id: 1,
                state: DockState::Error,
                detail: Some(d),
                ..
            } if d == "no_speech_recognized"
        )));
        assert!(eff1.iter().any(|e| matches!(
            e,
            Effect::ScheduleAutoIdle { session_id: 1, .. }
        )));
        // After auto-idle, state returns to Idle while last_session persists with exact recording_ms.
        let idle_eff = c.handle_auto_idle(1);
        assert!(idle_eff.iter().any(|e| matches!(
            e,
            Effect::BroadcastState {
                session_id: 1,
                state: DockState::Idle,
                ..
            }
        )));
        assert_eq!(c.state(), DockState::Idle);
        assert_eq!(c.sessions_completed(), 0);
        assert_eq!(
            c.last_session(),
            Some(LastSessionSummary {
                session_id: 1,
                outcome: LastSessionOutcome::NoSpeechRecognized,
                recording_ms: 2400,
            })
        );

        // Session 2: digital silence (all-zero mic) preserves microphone_silent distinction.
        let t1 = t0 + Duration::from_secs(5);
        c.handle_start(t1, Some(editor_focus(700)), &cfg);
        c.handle_stop(t1 + Duration::from_millis(1800), None, &cfg);
        let d2 = c.evaluate_delivery(2, &empty, true, false, &cfg);
        assert_eq!(
            d2,
            DeliveryDecision::Empty {
                detail: Some("microphone_silent".to_string()),
            }
        );
        c.handle_outcome(
            t1 + Duration::from_millis(1900),
            2,
            DockState::Error,
            Some("microphone_silent".to_string()),
            &cfg,
        );
        c.handle_auto_idle(2);
        assert_eq!(
            c.last_session(),
            Some(LastSessionSummary {
                session_id: 2,
                outcome: LastSessionOutcome::MicrophoneSilent,
                recording_ms: 1800,
            })
        );
    }

    #[test]
    fn locked_or_cancelled_empty_utterance_never_emits_no_speech_recognized() {
        let cfg = Config::default();
        let mut c = Coordinator::new(&cfg);
        c.set_dock_status(true, true);
        let t0 = Instant::now();
        let empty = sanitize_transcript("");

        // Screen lock arriving before evaluation must cancel, NEVER emit no_speech_recognized.
        c.handle_start(t0, Some(editor_focus(800)), &cfg);
        c.handle_stop(t0 + Duration::from_millis(1000), None, &cfg);
        let locked_dec = c.evaluate_delivery(1, &empty, false, true, &cfg);
        assert_eq!(
            locked_dec,
            DeliveryDecision::DropCancelled {
                reason: "screen_locked".to_string(),
            }
        );
        c.handle_outcome(
            t0 + Duration::from_millis(1100),
            1,
            DockState::Cancelled,
            Some("screen_locked".to_string()),
            &cfg,
        );
        c.handle_auto_idle(1);
        assert_eq!(
            c.last_session(),
            Some(LastSessionSummary {
                session_id: 1,
                outcome: LastSessionOutcome::ScreenLocked,
                recording_ms: 1000,
            })
        );

        // Explicit short-tap cancel records ShortTap and stale evaluation stays cancelled.
        let t1 = t0 + Duration::from_secs(3);
        c.handle_start(t1, Some(editor_focus(800)), &cfg);
        c.handle_cancel(t1 + Duration::from_millis(90), Some(2), "short_tap", &cfg);
        assert_eq!(
            c.evaluate_delivery(2, &empty, false, false, &cfg),
            DeliveryDecision::DropCancelled {
                reason: "stale_session".to_string(),
            }
        );
        c.handle_auto_idle(2);
        assert_eq!(
            c.last_session(),
            Some(LastSessionSummary {
                session_id: 2,
                outcome: LastSessionOutcome::ShortTap,
                recording_ms: 90,
            })
        );
    }
}
