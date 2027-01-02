//! Inkwisp background runtime daemon.
//!
//! Orchestrates:
//! - Private same-user NDJSON control/dock socket (`SO_PEERCRED` verified, 64 KiB max line)
//! - Deterministic `Coordinator` state machine
//! - On-demand native PipeWire capture (zero capture when idle)
//! - Concurrent 40 Hz FFT spectrum + pause-aware incremental long-speech chunking
//! - Persistent warm `EngineManager` child process (`stdin`/`stdout` raw `s16le` framing)
//! - Read-only `org.gnome.ScreenSaver` defense-in-depth lock guard
//! - Trusted dock delivery (`Deliver` / `DeliveryAck`) and session-specific clipboard fallback
//! - Native `sd_notify` (`Type=notify`) and graceful `SIGTERM`/`SIGINT`/`SIGHUP` handling

use crate::audio::{AudioCaptureBackend, CaptureGuard, PipeWireCaptureBackend};
use crate::config::{Config, DEFAULT_SHORTCUT};
use crate::delivery::copy_to_clipboard;
use crate::dsp::{
    classify_pcm16, read_wav_to_16k_mono_i16, AudioClassification, SpectrumAnalyzer,
    SpeechChunker,
};
use crate::engine::{read_self_rss_kb, EngineError, EngineManager};
use crate::ipc::{
    bind_private_socket, read_bounded_line, verify_same_user, InstanceLock, IpcError,
};
use crate::privacy::{join_segments, SensitivePcm16, SensitiveText};
use crate::protocol::{
    ClientRequest, CommandReply, DaemonEvent, DaemonStatusSnapshot, DockState,
    OfflineTranscribeReport, PROTOCOL_VERSION,
};
use crate::screensaver::ScreenLockGuard;
use crate::sd_notify;
use crate::state::{Coordinator, DeliveryDecision, Effect};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use thiserror::Error;
use tokio::io::{AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::{mpsc, oneshot, Mutex, Notify, RwLock};
use tokio::time;
use tracing::{debug, error, info, warn};

#[derive(Debug, Error)]
pub enum DaemonError {
    #[error("IPC error: {0}")]
    Ipc(#[from] IpcError),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
}

/// Bounded per-subscriber queue capacities to protect long-running daemon memory
/// even if a GNOME Shell dock subscriber stalls or slows down.
const CONTROL_EVENT_QUEUE_CAP: usize = 64;
const AUDIO_EVENT_QUEUE_CAP: usize = 2;

struct Subscriber {
    control_tx: mpsc::Sender<DaemonEvent>,
    audio_tx: mpsc::Sender<DaemonEvent>,
    is_dock: bool,
    can_deliver: bool,
    spectrum_bins: usize,
    shortcut: Option<String>,
}

impl Subscriber {
    /// Deliver an event without blocking or unbounded allocation.
    /// Returns `false` when the subscriber should be evicted (closed or control queue overflowed).
    fn try_send_event(&self, event: DaemonEvent) -> bool {
        match event {
            DaemonEvent::Audio { .. } => {
                if self.spectrum_bins == 0 {
                    return !self.control_tx.is_closed();
                }
                match self.audio_tx.try_send(event) {
                    Ok(()) | Err(mpsc::error::TrySendError::Full(_)) => true,
                    Err(mpsc::error::TrySendError::Closed(_)) => false,
                }
            }
            control_ev => match self.control_tx.try_send(control_ev) {
                Ok(()) => true,
                Err(mpsc::error::TrySendError::Full(_)) => {
                    warn!("dropping stalled subscriber after bounded control queue filled");
                    false
                }
                Err(mpsc::error::TrySendError::Closed(_)) => false,
            },
        }
    }
}

struct DeliveryAckPayload {
    outcome: String,
    detail: Option<String>,
}

struct ActiveCaptureSession {
    session_id: u64,
    cancel_flag: Arc<AtomicBool>,
    stop_requested: Arc<AtomicBool>,
    capture_guard: Option<CaptureGuard>,
    stop_tx: Option<oneshot::Sender<()>>,
}

pub struct DaemonRuntime {
    config: RwLock<Config>,
    // Never queue an old key press behind a potentially slow model load.
    settings_gate: RwLock<()>,
    config_path: PathBuf,
    socket_path: PathBuf,
    audio_backend: Arc<dyn AudioCaptureBackend>,
    engine: Arc<EngineManager>,
    screensaver: ScreenLockGuard,
    coordinator: Mutex<Coordinator>,
    subscribers: Mutex<HashMap<u64, Subscriber>>,
    next_sub_id: AtomicU64,
    pending_deliveries: Mutex<HashMap<u64, oneshot::Sender<DeliveryAckPayload>>>,
    active_capture: Mutex<Option<ActiveCaptureSession>>,
    last_activity: Mutex<Instant>,
    shutdown: Notify,
}

impl DaemonRuntime {
    pub fn new(
        config: Config,
        config_path: PathBuf,
        socket_path: PathBuf,
        audio_backend: Arc<dyn AudioCaptureBackend>,
    ) -> Arc<Self> {
        let coordinator = Coordinator::new(&config);
        let engine = Arc::new(EngineManager::new(config.clone()));
        Arc::new(Self {
            config: RwLock::new(config),
            settings_gate: RwLock::new(()),
            config_path,
            socket_path,
            audio_backend,
            engine,
            screensaver: ScreenLockGuard::new(),
            coordinator: Mutex::new(coordinator),
            subscribers: Mutex::new(HashMap::new()),
            next_sub_id: AtomicU64::new(1),
            pending_deliveries: Mutex::new(HashMap::new()),
            active_capture: Mutex::new(None),
            last_activity: Mutex::new(Instant::now()),
            shutdown: Notify::new(),
        })
    }

    /// Run the daemon until `SIGTERM`, `SIGINT`, or IPC `shutdown`.
    pub async fn run(
        self: Arc<Self>,
        lock_path: &Path,
        warm_engine_on_start: bool,
    ) -> Result<(), DaemonError> {
        let _lock = InstanceLock::acquire(lock_path)?;
        let listener = bind_private_socket(&self.socket_path)?;
        info!(socket = %self.socket_path.display(), "inkwisp daemon listening");

        // Notify systemd immediately once private socket is bound (<20 ms cold readiness).
        sd_notify::notify_ready("Listening (warming ASR engine)");

        // Spawn defense-in-depth GNOME ScreenSaver watcher.
        let (lock_tx, mut lock_rx) = mpsc::channel(16);
        self.screensaver.spawn_watcher(lock_tx);
        {
            let rt = Arc::clone(&self);
            tokio::spawn(async move {
                while let Some(locked) = lock_rx.recv().await {
                    let cfg = rt.config.read().await.clone();
                    let effects = rt.coordinator.lock().await.handle_dbus_lock_changed(
                        Instant::now(),
                        locked,
                        &cfg,
                    );
                    rt.execute_effects(effects).await;
                }
            });
        }

        // Warm ASR engine asynchronously in background so socket/CLI/dock stay responsive immediately.
        if warm_engine_on_start {
            let rt = Arc::clone(&self);
            tokio::spawn(async move {
                match rt.engine.ensure_started().await {
                    Ok(info) => {
                        rt.coordinator.lock().await.set_engine_ready(true);
                        sd_notify::notify_status(&format!(
                            "Ready ({}, {}, {})",
                            info.model_id, info.device, info.quantization
                        ));
                        rt.broadcast_health().await;
                    }
                    Err(e) => {
                        warn!(error = %e, "background ASR engine warm-up deferred/failed");
                        sd_notify::notify_status("Ready (ASR engine not loaded)");
                        rt.broadcast_health().await;
                    }
                }
            });
        }

        // Optional idle model unload timer for privacy/RAM saving when configured.
        {
            let rt = Arc::clone(&self);
            tokio::spawn(async move {
                let mut tick = time::interval(Duration::from_secs(1));
                loop {
                    tick.tick().await;
                    let unload_s = rt.config.read().await.engine.idle_unload_s;
                    if unload_s == 0 {
                        continue;
                    }
                    let Ok(_exclusive) = rt.settings_gate.try_write() else { continue };
                    let is_idle_ready = {
                        let c = rt.coordinator.lock().await;
                        c.state() == DockState::Idle && c.engine_ready()
                    };
                    if !is_idle_ready {
                        continue;
                    }
                    let idle_for = rt.last_activity.lock().await.elapsed();
                    if idle_for >= Duration::from_secs(unload_s) {
                        info!(idle_s = unload_s, "unloading idle ASR model");
                        if rt.engine.unload_model().await.is_ok() {
                            rt.coordinator.lock().await.set_engine_ready(false);
                            rt.broadcast_health().await;
                        }
                    }
                }
            });
        }

        // Unix signal handlers: SIGTERM/SIGINT -> graceful shutdown; SIGHUP -> config reload.
        let mut sigterm =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
        let mut sigint = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::interrupt())?;
        let mut sighup = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::hangup())?;

        loop {
            tokio::select! {
                accept_res = listener.accept() => {
                    match accept_res {
                        Ok((stream, _addr)) => {
                            if !verify_same_user(&stream) {
                                warn!("rejected control socket peer with mismatched UID");
                                continue;
                            }
                            let rt = Arc::clone(&self);
                            tokio::spawn(async move {
                                rt.handle_connection(stream).await;
                            });
                        }
                        Err(e) => {
                            error!(error = %e, "failed to accept control socket connection");
                        }
                    }
                }
                _ = sigterm.recv() => {
                    info!("received SIGTERM; shutting down cleanly");
                    break;
                }
                _ = sigint.recv() => {
                    info!("received SIGINT; shutting down cleanly");
                    break;
                }
                _ = sighup.recv() => {
                    info!("received SIGHUP; reloading config");
                    let rt = self.clone();
                    tokio::spawn(async move {
                        if let Err(e) = rt.reload_config().await {
                            warn!(error = %e, "config reload rejected");
                        }
                    });
                }
                _ = self.shutdown.notified() => {
                    info!("received IPC shutdown; exiting cleanly");
                    break;
                }
            }
        }

        sd_notify::notify_stopping();
        self.abort_active_capture().await;
        self.engine.shutdown().await;
        let _ = std::fs::remove_file(&self.socket_path);
        Ok(())
    }

    async fn handle_connection(self: Arc<Self>, stream: UnixStream) {
        let max_line = self.config.read().await.ipc.max_line_bytes;
        let (read_half, write_half) = stream.into_split();
        let mut reader = BufReader::new(read_half);
        let writer = Arc::new(Mutex::new(write_half));
        let mut sub_id: Option<u64> = None;

        loop {
            let line = match read_bounded_line(&mut reader, max_line).await {
                Ok(Some(l)) => l,
                Ok(None) => break,
                Err(e) => {
                    warn!(error = %e, "closing client connection after invalid/oversized frame");
                    let _ = write_json_line(
                        &writer,
                        &CommandReply {
                            ok: false,
                            state: None,
                            session_id: None,
                            detail: Some(e.to_string()),
                            status: None,
                            transcription: None,
                        },
                    )
                    .await;
                    break;
                }
            };

            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }

            let req: ClientRequest = match serde_json::from_str(trimmed) {
                Ok(r) => r,
                Err(e) => {
                    let _ = write_json_line(
                        &writer,
                        &CommandReply {
                            ok: false,
                            state: None,
                            session_id: None,
                            detail: Some(format!("invalid JSON request: {e}")),
                            status: None,
                            transcription: None,
                        },
                    )
                    .await;
                    if sub_id.is_none() {
                        break;
                    }
                    continue;
                }
            };

            match req {
                ClientRequest::Subscribe {
                    role,
                    spectrum_bins,
                    capabilities,
                    shortcut,
                    ..
                } => {
                    let id = self.next_sub_id.fetch_add(1, Ordering::Relaxed);
                    let is_dock = role.as_deref().unwrap_or("dock") == "dock";
                    let can_deliver = is_dock && capabilities.supports_delivery();
                    let suppress_audio = !is_dock && spectrum_bins == Some(0);
                    let bins = if suppress_audio {
                        0
                    } else {
                        spectrum_bins
                            .unwrap_or(self.config.read().await.audio.spectrum_bins)
                            .clamp(8, 32)
                    };
                    let resolved_shortcut = shortcut
                        .or_else(|| capabilities.shortcut_label().map(String::from));

                    let (control_tx, mut control_rx) =
                        mpsc::channel::<DaemonEvent>(CONTROL_EVENT_QUEUE_CAP);
                    let (audio_tx, mut audio_rx) =
                        mpsc::channel::<DaemonEvent>(AUDIO_EVENT_QUEUE_CAP);
                    let writer_bg = Arc::clone(&writer);
                    tokio::spawn(async move {
                        loop {
                            let ev = tokio::select! {
                                biased;
                                maybe_ctrl = control_rx.recv() => {
                                    match maybe_ctrl {
                                        Some(ev) => ev,
                                        None => break,
                                    }
                                }
                                maybe_aud = audio_rx.recv() => {
                                    match maybe_aud {
                                        Some(ev) => ev,
                                        None => break,
                                    }
                                }
                            };
                            if write_json_line(&writer_bg, &ev).await.is_err() {
                                break;
                            }
                        }
                    });

                    let _ = control_tx.try_send(DaemonEvent::Subscribed {
                        ok: true,
                        protocol_version: PROTOCOL_VERSION,
                    });

                    // Send immediate current state + health snapshot.
                    let (cur_state, cur_sid, engine_ready) = {
                        let c = self.coordinator.lock().await;
                        (c.state(), c.session_id(), c.engine_ready())
                    };
                    let _ = control_tx.try_send(DaemonEvent::State {
                        protocol_version: PROTOCOL_VERSION,
                        session_id: cur_sid,
                        state: cur_state,
                        detail: None,
                        target_app: None,
                        is_terminal: false,
                        elapsed_ms: 0,
                        engine_ready,
                    });

                    {
                        let mut subs = self.subscribers.lock().await;
                        subs.insert(
                            id,
                            Subscriber {
                                control_tx,
                                audio_tx,
                                is_dock,
                                can_deliver,
                                spectrum_bins: bins,
                                shortcut: resolved_shortcut,
                            },
                        );
                    }
                    sub_id = Some(id);
                    self.refresh_dock_status().await;
                    self.broadcast_health().await;
                    info!(sub_id = id, is_dock, can_deliver, bins, "client subscribed");
                }
                ClientRequest::FocusUpdate { .. } => {
                    if let Some(focus) = req.extract_focus_update() {
                        let cfg = self.config.read().await.clone();
                        let effects = self.coordinator.lock().await.handle_focus_update(
                            Instant::now(),
                            focus,
                            &cfg,
                        );
                        self.execute_effects(effects).await;
                    }
                }
                ClientRequest::DeliveryAck {
                    session_id,
                    outcome,
                    detail,
                } => {
                    let tx = self.pending_deliveries.lock().await.remove(&session_id);
                    if let Some(tx) = tx {
                        let _ = tx.send(DeliveryAckPayload { outcome, detail });
                    }
                }
                other => {
                    let reply = self.handle_command(other).await;
                    let _ = write_json_line(&writer, &reply).await;
                    // One-shot CLI connections close after receiving their reply;
                    // subscribed dock connections remain open for streaming.
                    if sub_id.is_none() {
                        break;
                    }
                }
            }
        }

        if let Some(id) = sub_id {
            self.subscribers.lock().await.remove(&id);
            self.refresh_dock_status().await;
            info!(sub_id = id, "subscriber disconnected");
        }
    }

    async fn handle_command(self: &Arc<Self>, req: ClientRequest) -> CommandReply {
        let _session = if matches!(req, ClientRequest::Start { .. } | ClientRequest::Toggle { .. }
                                      | ClientRequest::TranscribeFile { .. }) {
            match self.settings_gate.try_read() {
                Ok(guard) => Some(guard),
                Err(_) => return self.simple_state_reply(false, Some("Model change in progress".into())).await,
            }
        } else { None };
        // An open control window or status bar must not keep a model resident.
        if !matches!(req, ClientRequest::Status | ClientRequest::Health) {
            *self.last_activity.lock().await = Instant::now();
        }
        match req {
            ClientRequest::Toggle { source, focus } => {
                let external = source.as_deref().unwrap_or("cli") != "shortcut";
                let cfg = self.config.read().await.clone();
                let effects = self.coordinator.lock().await.handle_toggle(
                    Instant::now(),
                    focus,
                    external,
                    &cfg,
                );
                self.execute_effects(effects).await;
                self.simple_state_reply(true, None).await
            }
            ClientRequest::Start { focus, .. } => {
                let cfg = self.config.read().await.clone();
                let effects = self
                    .coordinator
                    .lock()
                    .await
                    .handle_start(Instant::now(), focus, &cfg);
                self.execute_effects(effects).await;
                self.simple_state_reply(true, None).await
            }
            ClientRequest::Stop { focus, .. } => {
                let cfg = self.config.read().await.clone();
                let effects = self
                    .coordinator
                    .lock()
                    .await
                    .handle_stop(Instant::now(), focus, &cfg);
                self.execute_effects(effects).await;
                self.simple_state_reply(true, None).await
            }
            ClientRequest::Cancel {
                reason, session_id, ..
            } => {
                let cfg = self.config.read().await.clone();
                let r = reason.as_deref().unwrap_or("user_cancel");
                let effects = self.coordinator.lock().await.handle_cancel(
                    Instant::now(),
                    session_id,
                    r,
                    &cfg,
                );
                self.execute_effects(effects).await;
                self.simple_state_reply(true, None).await
            }
            ClientRequest::Status | ClientRequest::Health => {
                let status = self.build_status_snapshot().await;
                CommandReply {
                    ok: true,
                    state: Some(status.state),
                    session_id: Some(status.session_id),
                    detail: None,
                    status: Some(status),
                    transcription: None,
                }
            }
            ClientRequest::Reload => match self.reload_config().await {
                Ok(()) => self.simple_state_reply(true, Some("reloaded".into())).await,
                Err(msg) => self.simple_state_reply(false, Some(msg)).await,
            },
            ClientRequest::Shutdown => {
                self.shutdown.notify_one();
                self.simple_state_reply(true, Some("shutting_down".into()))
                    .await
            }
            ClientRequest::TranscribeFile {
                wav_path,
                language,
                mode,
                raw,
            } => {
                let cfg = self.config.read().await.clone();
                match transcribe_wav_pipeline(
                    &self.engine,
                    &cfg,
                    Path::new(&wav_path),
                    language.as_deref(),
                    mode.as_deref(),
                    raw,
                )
                .await
                {
                    Ok(report) => {
                        self.coordinator.lock().await.set_engine_ready(true);
                        CommandReply {
                            ok: true,
                            state: None,
                            session_id: None,
                            detail: None,
                            status: None,
                            transcription: Some(report),
                        }
                    }
                    Err(msg) => CommandReply {
                        ok: false,
                        state: None,
                        session_id: None,
                        detail: Some(msg),
                        status: None,
                        transcription: None,
                    },
                }
            }
            ClientRequest::Subscribe { .. }
            | ClientRequest::FocusUpdate { .. }
            | ClientRequest::DeliveryAck { .. } => self.simple_state_reply(true, None).await,
        }
    }

    async fn simple_state_reply(&self, ok: bool, detail: Option<String>) -> CommandReply {
        let c = self.coordinator.lock().await;
        CommandReply {
            ok,
            state: Some(c.state()),
            session_id: Some(c.session_id()),
            detail,
            status: None,
            transcription: None,
        }
    }

    async fn reload_config(self: &Arc<Self>) -> Result<(), String> {
        let _exclusive = self.settings_gate.try_write()
            .map_err(|_| "Finish the current operation before changing settings".to_owned())?;
        if matches!(self.coordinator.lock().await.state(), DockState::Listening | DockState::Transcribing) {
            return Err("Finish or cancel dictation before changing settings".into());
        }
        let (new_cfg, _) = Config::load(Some(&self.config_path)).map_err(|e| e.to_string())?;
        let engine_changed = {
            let old = self.config.read().await;
            old.engine.backend != new_cfg.engine.backend
                || old.engine.command != new_cfg.engine.command
                || old.engine.device != new_cfg.engine.device
                || old.engine.quantization != new_cfg.engine.quantization
                || old.engine.threads != new_cfg.engine.threads
                || old.engine.models_dir != new_cfg.engine.models_dir
                || (new_cfg.engine.backend == "tinyasr"
                    && (old.engine.language != new_cfg.engine.language
                        || old.engine.tiny_beam != new_cfg.engine.tiny_beam))
        };
        if engine_changed {
            self.engine.replace_ready(new_cfg.clone()).await.map_err(|e| e.to_string())?;
            self.coordinator.lock().await.set_engine_ready(true);
        } else {
            self.engine.update_config(new_cfg.clone()).await;
        }
        self.coordinator.lock().await.reload_timing(&new_cfg);
        *self.config.write().await = new_cfg;
        self.broadcast_health().await;
        Ok(())
    }

    async fn refresh_dock_status(&self) {
        let subs = self.subscribers.lock().await;
        let connected = subs.values().any(|s| s.is_dock);
        let can_deliver = subs.values().any(|s| s.is_dock && s.can_deliver);
        drop(subs);
        self.coordinator
            .lock()
            .await
            .set_dock_status(connected, can_deliver);
    }

    async fn preferred_spectrum_bins(&self) -> usize {
        let subs = self.subscribers.lock().await;
        subs.values()
            .find(|s| s.is_dock)
            .map(|s| s.spectrum_bins)
            .unwrap_or(self.config.read().await.audio.spectrum_bins)
    }

    async fn active_shortcut_label(&self) -> String {
        let subs = self.subscribers.lock().await;
        subs.values()
            .find_map(|s| s.shortcut.clone())
            .unwrap_or_else(|| DEFAULT_SHORTCUT.to_string())
    }

    async fn build_status_snapshot(&self) -> DaemonStatusSnapshot {
        let (state, session_id, engine_ready, dock_connected, sessions_completed, last_session, last_delivery_ms) = {
            let c = self.coordinator.lock().await;
            (
                c.state(),
                c.session_id(),
                c.engine_ready(),
                c.dock_connected(),
                c.sessions_completed(),
                c.last_session(),
                c.last_delivery_ms(),
            )
        };
        let eng_info = self.engine.info().await;
        let cfg = self.config.read().await.clone();
        let shortcut = self.active_shortcut_label().await;
        DaemonStatusSnapshot {
            protocol_version: PROTOCOL_VERSION,
            state,
            session_id,
            engine_ready: engine_ready && eng_info.ready,
            dock_connected,
            backend: Some(eng_info.backend),
            model_id: eng_info.model_id,
            device: eng_info.device,
            device_name: eng_info.device_name,
            provider: eng_info.provider,
            quantization: eng_info.quantization,
            language: cfg.engine.language,
            mode: cfg.engine.mode,
            shortcut,
            cold_start_ms: eng_info.cold_start_ms,
            daemon_rss_kb: read_self_rss_kb(),
            engine_rss_kb: self.engine.engine_rss_kb().await,
            sessions_completed,
            last_session,
            last_delivery_ms,
        }
    }

    async fn broadcast(&self, event: DaemonEvent) {
        let mut subs = self.subscribers.lock().await;
        let before = subs.len();
        subs.retain(|_, s| s.try_send_event(event.clone()));
        let evicted = subs.len() != before;
        drop(subs);
        if evicted {
            self.refresh_dock_status().await;
        }
    }

    async fn broadcast_health(&self) {
        let eng = self.engine.info().await;
        let shortcut = self.active_shortcut_label().await;
        self.broadcast(DaemonEvent::Health {
            protocol_version: PROTOCOL_VERSION,
            engine_ready: eng.ready,
            backend: Some(eng.backend),
            model_id: eng.model_id,
            device: eng.device,
            device_name: eng.device_name,
            provider: eng.provider,
            quantization: eng.quantization,
            shortcut,
        })
        .await;
    }

    fn execute_effects<'a>(
        self: &'a Arc<Self>,
        effects: Vec<Effect>,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = ()> + Send + 'a>> {
        Box::pin(async move {
        for effect in effects {
            match effect {
                Effect::StartAudioCapture { session_id } => {
                    if !self.start_capture_session(session_id).await {
                        // Capture failed or session was already cancelled/locked before capture came up:
                        // do NOT emit any trailing stale BroadcastState(Listening).
                        break;
                    }
                }
                Effect::StopAudioCaptureAndFinalize { session_id } => {
                    let mut guard = self.active_capture.lock().await;
                    if let Some(ref mut active) = *guard {
                        if active.session_id == session_id {
                            // Mark intentional stop BEFORE closing capture so `pcm_rx` EOF
                            // (when `cg.stop()` joins the PipeWire thread and drops `pcm_tx`)
                            // is never misclassified as an unexpected mid-stream disconnect.
                            active.stop_requested.store(true, Ordering::Release);
                            // Immediately stop PipeWire capture so mic indicator turns off NOW!
                            if let Some(cg) = active.capture_guard.take() {
                                cg.stop();
                            }
                            if let Some(tx) = active.stop_tx.take() {
                                let _ = tx.send(());
                            }
                        }
                    }
                }
                Effect::AbortAudioCapture { session_id } => {
                    let mut guard = self.active_capture.lock().await;
                    if let Some(mut active) = guard.take() {
                        if active.session_id == session_id {
                            active.cancel_flag.store(true, Ordering::Release);
                            if let Some(cg) = active.capture_guard.take() {
                                cg.stop();
                            }
                            drop(active.stop_tx.take());
                        } else {
                            *guard = Some(active);
                        }
                    }
                }
                Effect::CancelEngineWork { session_id } => {
                    self.pending_deliveries.lock().await.remove(&session_id);
                    self.engine.request_cancel_active().await;
                }
                Effect::BroadcastState {
                    session_id,
                    state,
                    detail,
                    target_app,
                    is_terminal,
                    elapsed_ms,
                } => {
                    let engine_ready = self.coordinator.lock().await.engine_ready();
                    self.broadcast(DaemonEvent::State {
                        protocol_version: PROTOCOL_VERSION,
                        session_id,
                        state,
                        detail,
                        target_app,
                        is_terminal,
                        elapsed_ms,
                        engine_ready,
                    })
                    .await;
                }
                Effect::ScheduleAutoIdle {
                    session_id,
                    delay_ms,
                } => {
                    let rt = Arc::clone(self);
                    tokio::spawn(async move {
                        time::sleep(Duration::from_millis(delay_ms)).await;
                        let effects = rt.coordinator.lock().await.handle_auto_idle(session_id);
                        // Auto-idle only emits BroadcastState, so no recursion.
                        for eff in effects {
                            if let Effect::BroadcastState {
                                session_id,
                                state,
                                detail,
                                target_app,
                                is_terminal,
                                elapsed_ms,
                            } = eff
                            {
                                let engine_ready = rt.coordinator.lock().await.engine_ready();
                                rt.broadcast(DaemonEvent::State {
                                    protocol_version: PROTOCOL_VERSION,
                                    session_id,
                                    state,
                                    detail,
                                    target_app,
                                    is_terminal,
                                    elapsed_ms,
                                    engine_ready,
                                })
                                .await;
                            }
                        }
                    });
                }
            }
        }
        })
    }

    async fn abort_active_capture(&self) {
        let mut guard = self.active_capture.lock().await;
        if let Some(mut active) = guard.take() {
            active.cancel_flag.store(true, Ordering::Release);
            if let Some(cg) = active.capture_guard.take() {
                cg.stop();
            }
        }
    }

    async fn start_capture_session(self: &Arc<Self>, session_id: u64) -> bool {
        let cfg = self.config.read().await.clone();
        let (pcm_tx, mut pcm_rx) = mpsc::channel::<Vec<i16>>(256);

        let capture_guard = match self.audio_backend.start_capture_from(pcm_tx, &cfg.audio.input_device) {
            Ok(g) => g,
            Err(e) => {
                error!(error = %e, session_id, "failed to start audio capture");
                let effects = self.coordinator.lock().await.handle_outcome(
                    Instant::now(),
                    session_id,
                    DockState::Error,
                    Some("audio_capture_failed".to_string()),
                    &cfg,
                );
                Box::pin(self.execute_effects(effects)).await;
                return false;
            }
        };

        // Guard against a sub-millisecond race where cancel/lock/shutdown arrived
        // right while the audio backend was opening the capture stream.
        {
            let c = self.coordinator.lock().await;
            if c.session_id() != session_id
                || c.is_session_cancelled(session_id)
                || c.state() != DockState::Listening
            {
                capture_guard.stop();
                return false;
            }
        }

        let cancel_flag = Arc::new(AtomicBool::new(false));
        let stop_requested = Arc::new(AtomicBool::new(false));
        let (stop_tx, mut stop_rx) = oneshot::channel::<()>();

        {
            let mut guard = self.active_capture.lock().await;
            *guard = Some(ActiveCaptureSession {
                session_id,
                cancel_flag: Arc::clone(&cancel_flag),
                stop_requested: Arc::clone(&stop_requested),
                capture_guard: Some(capture_guard),
                stop_tx: Some(stop_tx),
            });
        }

        let num_bins = self.preferred_spectrum_bins().await;
        let rt = Arc::clone(self);

        // Dedicated background session task: overlaps CPU capture/DSP with incremental ASR!
        tokio::spawn(async move {
            let started_at = Instant::now();
            let mut analyzer = SpectrumAnalyzer::new(num_bins, cfg.audio.speech_rms_threshold);
            let mut chunker = SpeechChunker::new(cfg.audio.clone());
            let spectrum_period =
                Duration::from_millis((1000 / cfg.audio.spectrum_hz.max(10)) as u64);
            let mut last_spectrum_sent = Instant::now() - spectrum_period;

            // Ordered incremental ASR segment pipeline running concurrently with live capture.
            let (seg_tx, mut seg_rx) = mpsc::channel::<SensitivePcm16>(64);
            let engine_bg = Arc::clone(&rt.engine);
            let cancel_bg = Arc::clone(&cancel_flag);
            let asr_task = tokio::spawn(async move {
                let mut parts: Vec<SensitiveText> = Vec::new();
                while let Some(seg) = seg_rx.recv().await {
                    if cancel_bg.load(Ordering::Acquire) {
                        return Err(EngineError::Cancelled);
                    }
                    let res = engine_bg
                        .transcribe_pcm(&seg, None, None, &cancel_bg)
                        .await?;
                    if !res.text.is_empty() {
                        parts.push(res.text);
                    }
                }
                Ok::<Vec<SensitiveText>, EngineError>(parts)
            });

            // Capture loop: stream FFT levels to dock & emit pause-chunked segments.
            let mut user_stopped = false;
            let mut stream_disconnected = false;
            loop {
                tokio::select! {
                    biased;
                    stop_res = &mut stop_rx => {
                        if stop_res.is_err() || cancel_flag.load(Ordering::Acquire) {
                            // Aborted/cancelled.
                            drop(seg_tx);
                            let _ = asr_task.await;
                            return;
                        }
                        user_stopped = true;
                        break;
                    }
                    maybe_frame = pcm_rx.recv() => {
                        let Some(frame) = maybe_frame else {
                            if stop_requested.load(Ordering::Acquire) {
                                user_stopped = true;
                            } else {
                                stream_disconnected = true;
                            }
                            break;
                        };
                        if cancel_flag.load(Ordering::Acquire) {
                            drop(seg_tx);
                            let _ = asr_task.await;
                            return;
                        }

                        // Real FFT spectrum frame (~40 Hz) ONLY while listening.
                        let now = Instant::now();
                        if now.saturating_duration_since(last_spectrum_sent) >= spectrum_period {
                            let tel = analyzer.push_and_analyze(&frame);
                            last_spectrum_sent = now;
                            rt.broadcast(DaemonEvent::Audio {
                                session_id,
                                bins: tel.bins,
                                rms: tel.rms,
                                energy: tel.energy,
                                speaking: tel.speaking,
                                elapsed_ms: started_at.elapsed().as_millis() as u64,
                            })
                            .await;
                        } else {
                            analyzer.push_samples(&frame);
                        }

                        // Pause-aware incremental chunking overlapped with ASR!
                        for completed in chunker.push(&frame) {
                            let _ = seg_tx.try_send(completed);
                        }

                        // If hard RAM safety cap reached, auto-stop gracefully.
                        if chunker.hit_memory_cap() {
                            warn!(session_id, "hit max recording duration cap; auto-stopping");
                            let cur_cfg = rt.config.read().await.clone();
                            let eff = rt.coordinator.lock().await.handle_stop(
                                Instant::now(),
                                None,
                                &cur_cfg,
                            );
                            rt.execute_effects(eff).await;
                            user_stopped = true;
                            break;
                        }
                    }
                }
            }

            if cancel_flag.load(Ordering::Acquire) {
                drop(seg_tx);
                let _ = asr_task.await;
                return;
            }

            // Unexpected mid-stream audio disconnect (mic unplugged / PipeWire node vanished):
            // stop capture guard cleanly, abort partial ASR, and transition to Error -> auto-idle.
            if stream_disconnected && !user_stopped {
                warn!(session_id, "audio capture stream disconnected mid-session");
                cancel_flag.store(true, Ordering::Release);
                {
                    let mut guard = rt.active_capture.lock().await;
                    if let Some(mut active) = guard.take() {
                        if active.session_id == session_id {
                            if let Some(cg) = active.capture_guard.take() {
                                cg.stop();
                            }
                        } else {
                            *guard = Some(active);
                        }
                    }
                }
                drop(seg_tx);
                rt.engine.request_cancel_active().await;
                let _ = asr_task.await;
                let cur_cfg = rt.config.read().await.clone();
                let eff = rt.coordinator.lock().await.handle_outcome(
                    Instant::now(),
                    session_id,
                    DockState::Error,
                    Some("audio_stream_disconnected".to_string()),
                    &cur_cfg,
                );
                rt.execute_effects(eff).await;
                return;
            }

            // Drain any final samples already queued in channel before closing.
            while let Ok(frame) = pcm_rx.try_recv() {
                if cancel_flag.load(Ordering::Acquire) {
                    drop(seg_tx);
                    let _ = asr_task.await;
                    return;
                }
                for completed in chunker.push(&frame) {
                    let _ = seg_tx.try_send(completed);
                }
            }

            let (tail_opt, digital_silence) = chunker.finish();
            if let Some(tail) = tail_opt {
                let _ = seg_tx.try_send(tail);
            }
            drop(seg_tx);

            // Clear active capture slot once capture is closed.
            {
                let mut guard = rt.active_capture.lock().await;
                if guard.as_ref().map(|a| a.session_id) == Some(session_id) {
                    *guard = None;
                }
            }

            // Wait for incremental + tail ASR segments.
            let segments = match asr_task.await {
                Ok(Ok(parts)) => parts,
                Ok(Err(EngineError::Cancelled)) => {
                    debug!(session_id, "session ASR cancelled cleanly");
                    return;
                }
                Ok(Err(e)) => {
                    warn!(session_id, error = %e, "session ASR failed");
                    let cur_cfg = rt.config.read().await.clone();
                    let eff = rt.coordinator.lock().await.handle_outcome(
                        Instant::now(),
                        session_id,
                        DockState::Error,
                        Some("asr_failed".to_string()),
                        &cur_cfg,
                    );
                    rt.execute_effects(eff).await;
                    return;
                }
                Err(_) => return,
            };

            if cancel_flag.load(Ordering::Acquire) {
                return;
            }

            let sanitized = cfg.words.apply(join_segments(&segments));
            if rt.engine.info().await.ready {
                rt.coordinator.lock().await.set_engine_ready(true);
            }
            *rt.last_activity.lock().await = Instant::now();
            rt.finalize_delivery(session_id, sanitized, digital_silence)
                .await;
        });

        true
    }

    async fn finalize_delivery(
        self: &Arc<Self>,
        session_id: u64,
        text: SensitiveText,
        digital_silence: bool,
    ) {
        let dbus_locked = self.screensaver.is_locked_now().await;
        let cfg = self.config.read().await.clone();
        let decision = self.coordinator.lock().await.evaluate_delivery(
            session_id,
            &text,
            digital_silence,
            dbus_locked,
            &cfg,
        );

        let (final_state, detail) = match decision {
            DeliveryDecision::DropCancelled { reason } => {
                debug!(session_id, reason = %reason, "delivery cancelled by safety guard");
                (DockState::Cancelled, Some(reason))
            }
            DeliveryDecision::Empty { detail } => {
                if detail.is_some() {
                    (DockState::Error, detail)
                } else {
                    (DockState::Idle, None)
                }
            }
            DeliveryDecision::DeliverDock {
                session_id,
                action,
                expected_window_id,
                paste_chord,
            } => {
                let (ack_tx, ack_rx) = oneshot::channel();
                self.pending_deliveries
                    .lock()
                    .await
                    .insert(session_id, ack_tx);

                let deliver_event = DaemonEvent::Deliver {
                    session_id,
                    text: text.into_inner_zeroized_clone(),
                    action,
                    expected_window_id,
                    paste_chord,
                };

                let sent = {
                    let subs = self.subscribers.lock().await;
                    subs.values()
                        .find(|s| s.is_dock && s.can_deliver)
                        .map(|s| s.try_send_event(deliver_event))
                        .unwrap_or(false)
                };

                if !sent {
                    self.pending_deliveries.lock().await.remove(&session_id);
                    // Dock dropped mid-flight: safe unlocked copy-only fallback!
                    if self.screensaver.is_locked_now().await {
                        (DockState::Cancelled, Some("screen_locked".into()))
                    } else {
                        match copy_to_clipboard(&text).await {
                            Ok(()) => (DockState::Copied, Some("dock_disconnected_fallback".into())),
                            Err(_) => (DockState::Error, Some("delivery_failed".into())),
                        }
                    }
                } else {
                    let wait = Duration::from_millis(cfg.delivery.deliver_timeout_ms);
                    match time::timeout(wait, ack_rx).await {
                        Ok(Ok(ack)) => match ack.outcome.as_str() {
                            "pasted" => (DockState::Pasted, ack.detail),
                            "copied" | "copied_only" | "copied_focus_changed" => {
                                (DockState::Copied, ack.detail.or(Some(ack.outcome)))
                            }
                            "cancelled" | "cancelled_screen_locked" | "cancelled_sensitive" => {
                                (DockState::Cancelled, ack.detail.or(Some(ack.outcome)))
                            }
                            _ => (DockState::Error, ack.detail.or(Some(ack.outcome))),
                        },
                        _ => {
                            self.pending_deliveries.lock().await.remove(&session_id);
                            warn!(session_id, "timed out waiting for dock delivery_ack");
                            (DockState::Error, Some("delivery_timeout".into()))
                        }
                    }
                }
            }
            DeliveryDecision::FallbackWlCopy { .. } => {
                // Re-check lock right before fallback copy!
                if self.screensaver.is_locked_now().await {
                    (DockState::Cancelled, Some("screen_locked".into()))
                } else {
                    match copy_to_clipboard(&text).await {
                        Ok(()) => (DockState::Copied, Some("copied_only".into())),
                        Err(e) => {
                            warn!(error = %e, "clipboard fallback failed");
                            (DockState::Error, Some("clipboard_unavailable".into()))
                        }
                    }
                }
            }
        };

        let effects = self.coordinator.lock().await.handle_outcome(
            Instant::now(),
            session_id,
            final_state,
            detail,
            &cfg,
        );
        self.execute_effects(effects).await;
    }
}

/// Offline WAV transcription pipeline used by `inkwisp transcribe-file` (warm daemon or `--standalone`).
///
/// Strictly NEVER touches microphone, clipboard, or keyboard injection.
pub async fn transcribe_wav_pipeline(
    engine: &EngineManager,
    config: &Config,
    wav_path: &Path,
    language: Option<&str>,
    mode: Option<&str>,
    raw: bool,
) -> Result<OfflineTranscribeReport, String> {
    let t_total = Instant::now();

    let t_pre = Instant::now();
    let (pcm, audio_s) = read_wav_to_16k_mono_i16(wav_path).map_err(|e| e.to_string())?;
    let classification = classify_pcm16(pcm.as_slice(), &config.audio);
    let digital_silence = matches!(classification, AudioClassification::DigitalSilence);

    let segments: Vec<SensitivePcm16> = if raw {
        vec![pcm]
    } else if !matches!(classification, AudioClassification::Speech { .. }) {
        // Silence gate skips inference cleanly on pure silence / sub-threshold noise.
        Vec::new()
    } else {
        let mut chunker = SpeechChunker::new(config.audio.clone());
        let mut out = chunker.push(pcm.as_slice());
        let (tail, _) = chunker.finish();
        if let Some(t) = tail {
            out.push(t);
        }
        out
    };
    let preprocess_ms = t_pre.elapsed().as_secs_f64() * 1000.0;

    let mut total_infer_ms = 0.0;
    let mut total_ipc_ms = 0.0;
    let mut total_chunks = 0usize;
    let mut texts: Vec<SensitiveText> = Vec::new();
    let cancel_flag = Arc::new(AtomicBool::new(false));

    // Ensure engine is started so we always report accurate model/device/provider metadata.
    let info = engine.ensure_started().await.map_err(|e| e.to_string())?;

    for seg in &segments {
        let res = engine
            .transcribe_pcm(seg, language, mode, &cancel_flag)
            .await
            .map_err(|e| e.to_string())?;
        total_infer_ms += res.infer_ms;
        total_ipc_ms += res.ipc_ms;
        total_chunks += res.chunks;
        if !res.text.is_empty() {
            texts.push(res.text);
        }
    }

    let t_post = Instant::now();
    let final_text = if raw {
        let joined: String = texts
            .iter()
            .map(|t| t.expose())
            .collect::<Vec<_>>()
            .join(" ");
        SensitiveText::new(joined)
    } else {
        config.words.apply(join_segments(&texts))
    };
    let postprocess_ms = t_post.elapsed().as_secs_f64() * 1000.0;
    let total_ms = t_total.elapsed().as_secs_f64() * 1000.0;
    let rtf = if audio_s > 0.0 {
        (total_ms / 1000.0) / audio_s
    } else {
        0.0
    };

    Ok(OfflineTranscribeReport {
        ok: true,
        text: final_text.into_inner_zeroized_clone(),
        audio_s,
        preprocess_ms,
        ipc_ms: total_ipc_ms,
        infer_ms: total_infer_ms,
        postprocess_ms,
        total_ms,
        rtf,
        chunks: total_chunks,
        speech_detected: !segments.is_empty(),
        digital_silence,
        daemon_rss_kb: read_self_rss_kb(),
        engine_rss_kb: engine.engine_rss_kb().await,
        backend: Some(info.backend),
        model_id: info.model_id,
        device: info.device,
        device_name: info.device_name,
        provider: info.provider,
        quantization: info.quantization,
    })
}

/// Convenience helper for launching the production daemon with native PipeWire capture.
pub async fn run_production_daemon(
    config: Config,
    config_path: PathBuf,
    socket_override: Option<PathBuf>,
) -> Result<(), DaemonError> {
    let socket_path = config.resolve_socket_path(socket_override.as_deref());
    let lock_path = config.resolve_lock_path(socket_override.as_deref());
    let backend: Arc<dyn AudioCaptureBackend> = Arc::new(PipeWireCaptureBackend::new());
    let runtime = DaemonRuntime::new(config, config_path, socket_path, backend);
    runtime.run(&lock_path, true).await
}

async fn write_json_line<W: AsyncWriteExt + Unpin, T: serde::Serialize>(
    writer: &Arc<Mutex<W>>,
    value: &T,
) -> std::io::Result<()> {
    let mut line = serde_json::to_string(value)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    line.push('\n');
    let mut w = writer.lock().await;
    w.write_all(line.as_bytes()).await?;
    w.flush().await
}
