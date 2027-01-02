//! Persistent warm local ASR child-process manager (`inkwisp-engine serve --stdio`).
//!
//! Speaks `engine/PROTOCOL.md` (`protocol_version: 1`) over STDIN/STDOUT:
//! - NDJSON requests on STDIN, with raw binary `s16le` PCM appended immediately
//!   for `transcribe_pcm` (zero temporary mic files, zero base64 overhead).
//! - Strictly NDJSON responses/events on STDOUT.
//! - Cooperative `cancel` with bounded grace window + hard restart fallback.

use crate::config::Config;
use crate::dsp::TARGET_SAMPLE_RATE;
use crate::privacy::{SensitivePcm16, SensitiveText};
use crate::protocol::{
    EngineCapabilities, EngineRequest, EngineResponse, EngineStartupEvent,
};
use std::collections::HashMap;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use thiserror::Error;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{oneshot, Mutex, RwLock};
use tokio::time;
use tracing::{debug, info, warn};

const MAX_PCM_BYTES: usize = 64_000_000;

#[derive(Debug, Error)]
pub enum EngineError {
    #[error("ASR engine executable not found (set INKWISP_ENGINE_BIN or install inkwisp-engine)")]
    BinaryNotFound,
    #[error("failed to spawn ASR engine {path}: {source}")]
    Spawn {
        path: PathBuf,
        source: std::io::Error,
    },
    #[error("ASR engine failed during startup: {0}")]
    StartupFailed(String),
    #[error("ASR engine startup timed out after {0} ms")]
    StartupTimeout(u64),
    #[error("ASR engine I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("ASR engine returned invalid JSON: {0}")]
    InvalidJson(String),
    #[error("ASR engine request cancelled")]
    Cancelled,
    #[error("ASR engine request timed out after {0} ms")]
    Timeout(u64),
    #[error("ASR engine inference error: {0}")]
    Inference(String),
    #[error("audio payload exceeds 64 MiB safety limit ({0} bytes)")]
    PayloadTooLarge(usize),
}

#[derive(Debug, Clone)]
pub struct EngineInfo {
    pub ready: bool,
    pub backend: String,
    pub model_id: String,
    pub device: String,
    pub device_name: Option<String>,
    pub provider: String,
    pub quantization: String,
    pub cold_start_ms: Option<f64>,
    pub capabilities: EngineCapabilities,
    pub child_pid: Option<u32>,
}

impl Default for EngineInfo {
    fn default() -> Self {
        Self {
            ready: false,
            backend: "onnx".to_string(),
            model_id: "uninitialized".to_string(),
            device: "unknown".to_string(),
            device_name: None,
            provider: "unknown".to_string(),
            quantization: "unknown".to_string(),
            cold_start_ms: None,
            capabilities: EngineCapabilities::default(),
            child_pid: None,
        }
    }
}

#[derive(Debug)]
pub struct EngineTranscribeResult {
    pub text: SensitiveText,
    pub audio_s: f64,
    pub infer_ms: f64,
    pub ipc_ms: f64,
    pub chunks: usize,
}

type PendingMap = Arc<Mutex<HashMap<u64, oneshot::Sender<EngineResponse>>>>;

struct WorkerProcess {
    child: Child,
    stdin: Arc<Mutex<ChildStdin>>,
    pending: PendingMap,
    pid: Option<u32>,
    exited: Arc<AtomicBool>,
}

/// Manages a warm persistent `inkwisp-engine` child process with auto-respawn and cancellation.
pub struct EngineManager {
    config: RwLock<Config>,
    worker: Mutex<Option<WorkerProcess>>,
    info: RwLock<EngineInfo>,
    next_req_id: AtomicU64,
    active_infer_id: AtomicU64,
    /// Serializes child worker spawns so concurrent prewarm + request never double-spawn.
    start_gate: Mutex<()>,
    /// Serializes inference writes so raw binary PCM frames can never interleave on stdin.
    infer_gate: Mutex<()>,
}

impl EngineManager {
    pub fn new(config: Config) -> Self {
        let info = EngineInfo {
            ready: false,
            backend: config.engine.backend.clone(),
            model_id: "starting".to_string(),
            device: config.engine.device.clone(),
            device_name: None,
            provider: "starting".to_string(),
            quantization: config.engine.quantization.clone(),
            cold_start_ms: None,
            capabilities: EngineCapabilities::default(),
            child_pid: None,
        };
        Self {
            config: RwLock::new(config),
            worker: Mutex::new(None),
            info: RwLock::new(info),
            next_req_id: AtomicU64::new(1),
            active_infer_id: AtomicU64::new(0),
            start_gate: Mutex::new(()),
            infer_gate: Mutex::new(()),
        }
    }

    pub async fn info(&self) -> EngineInfo {
        self.info.read().await.clone()
    }

    pub async fn engine_rss_kb(&self) -> Option<u64> {
        let pid = self.info.read().await.child_pid?;
        read_process_rss_kb(pid)
    }

    pub async fn update_config(&self, new_cfg: Config) {
        *self.config.write().await = new_cfg;
    }

    /// Keep the previous worker until a candidate has passed the ready handshake.
    pub async fn replace_ready(&self, cfg: Config) -> Result<(), EngineError> {
        let _start = self.start_gate.lock().await;
        let _infer = self.infer_gate.lock().await;
        let candidate = Self::new(cfg.clone());
        let info = candidate.ensure_started().await?;
        let next = candidate.worker.lock().await.take();
        let previous = std::mem::replace(&mut *self.worker.lock().await, next);
        *self.config.write().await = cfg;
        *self.info.write().await = info;
        drop(previous); // kill_on_drop; both gates are held
        Ok(())
    }

    /// Ensure the warm worker process is running and ready.
    pub async fn ensure_started(&self) -> Result<EngineInfo, EngineError> {
        // Fast path when already warm.
        {
            let guard = self.worker.lock().await;
            if let Some(ref w) = *guard {
                if !w.exited.load(Ordering::Acquire) {
                    let info = self.info.read().await.clone();
                    if info.ready {
                        return Ok(info);
                    }
                }
            }
        }
        // Serialize concurrent cold starts (e.g. daemon prewarm + immediate transcribe-file).
        let _start_guard = self.start_gate.lock().await;
        {
            let guard = self.worker.lock().await;
            if let Some(ref w) = *guard {
                if !w.exited.load(Ordering::Acquire) {
                    let info = self.info.read().await.clone();
                    if info.ready {
                        return Ok(info);
                    }
                }
            }
        }
        self.spawn_worker().await
    }

    async fn spawn_worker(&self) -> Result<EngineInfo, EngineError> {
        let cfg = self.config.read().await.clone();
        let bin = cfg.resolve_engine_bin().ok_or(EngineError::BinaryNotFound)?;
        let started_at = Instant::now();

        info!(
            device = %cfg.engine.device,
            quantization = %cfg.engine.quantization,
            language = %cfg.engine.language,
            mode = %cfg.engine.mode,
            "spawning persistent ASR engine child"
        );

        let mut cmd = Command::new(&bin);
        if cfg.engine.backend == "tinyasr" {
            cmd.arg("tinyasr-worker").arg("--beam").arg(cfg.engine.tiny_beam.to_string());
        } else {
            cmd.arg("serve").arg("--stdio");
        }
        cmd.arg("--device")
            .arg(&cfg.engine.device)
            .arg("--quantization")
            .arg(&cfg.engine.quantization)
            .arg("--language")
            .arg(&cfg.engine.language)
            .arg("--mode")
            .arg(&cfg.engine.mode);

        if let Some(threads) = cfg.engine.threads {
            cmd.arg("--threads").arg(threads.to_string());
        }
        if let Some(ref models_dir) = cfg.resolve_models_dir() {
            cmd.arg("--models-dir").arg(models_dir);
            cmd.env("INKWISP_MODELS_DIR", models_dir);
        }

        // Strict offline privacy guarantee.
        cmd.env("HF_HUB_OFFLINE", "1")
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        let mut child = cmd.spawn().map_err(|source| EngineError::Spawn {
            path: bin.clone(),
            source,
        })?;
        let pid = child.id();
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| EngineError::StartupFailed("missing child stdin".into()))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| EngineError::StartupFailed("missing child stdout".into()))?;
        let stderr = child
            .stderr
            .take()
            .ok_or_else(|| EngineError::StartupFailed("missing child stderr".into()))?;

        // Drain stderr cleanly so child can never block on full stderr pipe.
        tokio::spawn(async move {
            let mut reader = BufReader::new(stderr);
            let mut line = String::new();
            loop {
                line.clear();
                match reader.read_line(&mut line).await {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {
                        let trimmed = line.trim();
                        if !trimmed.is_empty() {
                            debug!(target: "inkwisp::engine_stderr", "{trimmed}");
                        }
                    }
                }
            }
        });

        let pending: PendingMap = Arc::new(Mutex::new(HashMap::new()));
        let exited = Arc::new(AtomicBool::new(false));
        let (ready_tx, ready_rx) = oneshot::channel::<Result<EngineStartupEvent, String>>();

        // Dedicated stdout NDJSON demultiplexer task.
        let pending_bg = Arc::clone(&pending);
        let exited_bg = Arc::clone(&exited);
        tokio::spawn(async move {
            let mut reader = BufReader::new(stdout);
            let mut ready_tx = Some(ready_tx);
            let mut line = String::new();

            loop {
                line.clear();
                match reader.read_line(&mut line).await {
                    Ok(0) => break,
                    Err(e) => {
                        warn!(error = %e, "engine stdout read failed");
                        break;
                    }
                    Ok(_) => {
                        let trimmed = line.trim();
                        if trimmed.is_empty() {
                            continue;
                        }
                        // Check if this is an unsolicited startup event before routing by id.
                        if let Ok(val) = serde_json::from_str::<serde_json::Value>(trimmed) {
                            if val.get("event").is_some() {
                                if let Some(tx) = ready_tx.take() {
                                    match serde_json::from_value::<EngineStartupEvent>(val) {
                                        Ok(ev) => {
                                            let _ = tx.send(Ok(ev));
                                        }
                                        Err(e) => {
                                            let _ = tx.send(Err(format!(
                                                "malformed startup event: {e}"
                                            )));
                                        }
                                    }
                                }
                                continue;
                            }
                            if let Ok(resp) = serde_json::from_value::<EngineResponse>(val) {
                                let tx = pending_bg.lock().await.remove(&resp.id);
                                if let Some(tx) = tx {
                                    let _ = tx.send(resp);
                                }
                            } else {
                                warn!("ignored unrecognized JSON object from engine stdout");
                            }
                        } else {
                            warn!("ignored non-JSON line on engine stdout");
                        }
                    }
                }
            }

            exited_bg.store(true, Ordering::Release);
            if let Some(tx) = ready_tx.take() {
                let _ = tx.send(Err("engine exited before ready handshake".to_string()));
            }
            // Wake every waiting caller immediately on unexpected EOF.
            let mut map = pending_bg.lock().await;
            map.clear();
        });

        let timeout_ms = cfg.engine.startup_timeout_ms;
        let startup_event = match time::timeout(Duration::from_millis(timeout_ms), ready_rx).await {
            Ok(Ok(Ok(ev))) => ev,
            Ok(Ok(Err(msg))) => {
                let _ = child.kill().await;
                return Err(EngineError::StartupFailed(msg));
            }
            Ok(Err(_)) => {
                let _ = child.kill().await;
                return Err(EngineError::StartupFailed(
                    "startup channel closed".to_string(),
                ));
            }
            Err(_) => {
                let _ = child.kill().await;
                return Err(EngineError::StartupTimeout(timeout_ms));
            }
        };

        if !startup_event.is_ready_ok() {
            let reason = startup_event
                .error
                .as_ref()
                .map(|e| e.message())
                .or(startup_event.error_code.clone())
                .unwrap_or_else(|| format!("event={}", startup_event.event));
            let _ = child.kill().await;
            return Err(EngineError::StartupFailed(reason));
        }

        let cold_start_ms = started_at.elapsed().as_secs_f64() * 1000.0;
        let inferred_backend = startup_event.backend.clone().unwrap_or_else(|| {
            let bin_name = bin
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            if bin_name.contains("native") {
                "native".to_string()
            } else {
                "onnx".to_string()
            }
        });
        let resolved_provider = if !startup_event.provider.is_empty() {
            startup_event.provider
        } else if let (Some(enc), Some(dec)) = (
            startup_event.encoder_provider.as_deref(),
            startup_event.decoder_provider.as_deref(),
        ) {
            format!("enc:{enc}+dec:{dec}")
        } else {
            "unknown".to_string()
        };
        let new_info = EngineInfo {
            ready: true,
            backend: inferred_backend,
            model_id: if startup_event.model_id.is_empty() {
                "cohere-transcribe-2.0-nano".to_string()
            } else {
                startup_event.model_id
            },
            device: if startup_event.device.is_empty() {
                "unknown".to_string()
            } else {
                startup_event.device
            },
            device_name: startup_event.device_name,
            provider: resolved_provider,
            quantization: if startup_event.quantization.is_empty() {
                cfg.engine.quantization.clone()
            } else {
                startup_event.quantization
            },
            cold_start_ms: Some(cold_start_ms),
            capabilities: startup_event.capabilities.unwrap_or_default(),
            child_pid: pid,
        };

        // Install live worker process.
        {
            let mut w_guard = self.worker.lock().await;
            if let Some(mut old) = w_guard.take() {
                let _ = old.child.kill().await;
            }
            *w_guard = Some(WorkerProcess {
                child,
                stdin: Arc::new(Mutex::new(stdin)),
                pending,
                pid,
                exited,
            });
        }
        *self.info.write().await = new_info.clone();

        info!(
            backend = %new_info.backend,
            model_id = %new_info.model_id,
            device = %new_info.device,
            provider = %new_info.provider,
            quantization = %new_info.quantization,
            cold_start_ms = format!("{cold_start_ms:.1}"),
            "ASR engine warm and ready"
        );
        Ok(new_info)
    }

    /// Transcribe an in-memory 16 kHz mono s16le PCM segment with cooperative + hard cancel support.
    pub async fn transcribe_pcm(
        &self,
        pcm: &SensitivePcm16,
        language_override: Option<&str>,
        mode_override: Option<&str>,
        cancel_flag: &Arc<AtomicBool>,
    ) -> Result<EngineTranscribeResult, EngineError> {
        if cancel_flag.load(Ordering::Acquire) {
            return Err(EngineError::Cancelled);
        }

        let raw_bytes = pcm.to_le_bytes();
        if raw_bytes.len() > MAX_PCM_BYTES {
            return Err(EngineError::PayloadTooLarge(raw_bytes.len()));
        }
        if raw_bytes.is_empty() {
            return Ok(EngineTranscribeResult {
                text: SensitiveText::default(),
                audio_s: 0.0,
                infer_ms: 0.0,
                ipc_ms: 0.0,
                chunks: 0,
            });
        }

        self.ensure_started().await?;
        let _gate = self.infer_gate.lock().await;

        if cancel_flag.load(Ordering::Acquire) {
            return Err(EngineError::Cancelled);
        }

        let cfg = self.config.read().await.clone();
        let lang = language_override.unwrap_or(&cfg.engine.language);
        let mode = mode_override.unwrap_or(&cfg.engine.mode);
        let req_id = self.next_req_id.fetch_add(1, Ordering::Relaxed);

        let (stdin_arc, pending_arc) = {
            let guard = self.worker.lock().await;
            let w = guard
                .as_ref()
                .ok_or_else(|| EngineError::StartupFailed("worker unavailable".into()))?;
            (Arc::clone(&w.stdin), Arc::clone(&w.pending))
        };

        let (resp_tx, mut resp_rx) = oneshot::channel();
        pending_arc.lock().await.insert(req_id, resp_tx);
        self.active_infer_id.store(req_id, Ordering::Release);

        let header = EngineRequest::TranscribePcm {
            id: req_id,
            sample_rate: TARGET_SAMPLE_RATE,
            channels: 1,
            format: "s16le",
            pcm_bytes: raw_bytes.len(),
            language: lang,
            mode,
            timestamps: false,
        };
        let mut header_line =
            serde_json::to_string(&header).map_err(|e| EngineError::InvalidJson(e.to_string()))?;
        header_line.push('\n');

        let t_send = Instant::now();
        {
            let mut stdin = stdin_arc.lock().await;
            stdin.write_all(header_line.as_bytes()).await?;
            stdin.write_all(raw_bytes.as_slice()).await?;
            stdin.flush().await?;
        }
        // Explicitly drop zeroized byte slice now that it's handed to pipe.
        drop(raw_bytes);

        let infer_timeout = Duration::from_millis(cfg.engine.infer_timeout_ms);
        let cancel_grace = Duration::from_millis(cfg.engine.cancel_grace_ms);
        let deadline = time::sleep(infer_timeout);
        tokio::pin!(deadline);

        let mut poll = time::interval(Duration::from_millis(20));
        poll.set_missed_tick_behavior(time::MissedTickBehavior::Skip);

        let response = loop {
            tokio::select! {
                res = &mut resp_rx => {
                    self.active_infer_id.store(0, Ordering::Release);
                    match res {
                        Ok(r) => break r,
                        Err(_) => {
                            self.mark_unready().await;
                            return Err(EngineError::Inference("engine exited during transcription".into()));
                        }
                    }
                }
                _ = poll.tick() => {
                    if cancel_flag.load(Ordering::Acquire) {
                        // Send cooperative cancel and wait briefly so warm model stays alive.
                        let _ = self.send_cancel_signal(&stdin_arc, req_id).await;
                        let grace_res = time::timeout(cancel_grace, &mut resp_rx).await;
                        self.active_infer_id.store(0, Ordering::Release);
                        match grace_res {
                            Ok(Ok(_)) => {
                                // Worker cooperatively cancelled or finished quickly; discard result!
                                return Err(EngineError::Cancelled);
                            }
                            _ => {
                                // Worker blocked in native inference past grace window -> hard reset.
                                warn!(req_id, "engine blocked past cancel grace; restarting worker");
                                self.kill_worker().await;
                                return Err(EngineError::Cancelled);
                            }
                        }
                    }
                }
                _ = &mut deadline => {
                    self.active_infer_id.store(0, Ordering::Release);
                    warn!(req_id, "engine inference timed out; restarting worker");
                    self.kill_worker().await;
                    return Err(EngineError::Timeout(cfg.engine.infer_timeout_ms));
                }
            }
        };

        let wall_ms = t_send.elapsed().as_secs_f64() * 1000.0;

        if cancel_flag.load(Ordering::Acquire) || response.was_cancelled() {
            return Err(EngineError::Cancelled);
        }
        if !response.ok {
            return Err(EngineError::Inference(response.error_message()));
        }

        let infer_ms = response.infer_ms.unwrap_or(wall_ms);
        let ipc_ms = (wall_ms - infer_ms).max(0.0);
        let audio_s = response
            .audio_s
            .unwrap_or_else(|| pcm.len() as f64 / TARGET_SAMPLE_RATE as f64);

        Ok(EngineTranscribeResult {
            text: SensitiveText::new(response.text.unwrap_or_default()),
            audio_s,
            infer_ms,
            ipc_ms,
            chunks: response.chunks.unwrap_or(1),
        })
    }

    /// Best-effort immediate cooperative cancel for any active request.
    pub async fn request_cancel_active(&self) {
        let target = self.active_infer_id.load(Ordering::Acquire);
        if target == 0 {
            return;
        }
        let stdin_opt = {
            let guard = self.worker.lock().await;
            guard.as_ref().map(|w| Arc::clone(&w.stdin))
        };
        if let Some(stdin_arc) = stdin_opt {
            let _ = self.send_cancel_signal(&stdin_arc, target).await;
        }
    }

    async fn send_cancel_signal(
        &self,
        stdin_arc: &Arc<Mutex<ChildStdin>>,
        target_id: u64,
    ) -> Result<(), std::io::Error> {
        let cancel_id = self.next_req_id.fetch_add(1, Ordering::Relaxed);
        let req = EngineRequest::Cancel {
            id: cancel_id,
            target_id,
        };
        if let Ok(mut line) = serde_json::to_string(&req) {
            line.push('\n');
            let mut stdin = stdin_arc.lock().await;
            stdin.write_all(line.as_bytes()).await?;
            stdin.flush().await?;
        }
        Ok(())
    }

    /// Release model memory while keeping worker alive (used by optional idle unload timer).
    pub async fn unload_model(&self) -> Result<(), EngineError> {
        let (stdin_arc, pending_arc) = {
            let guard = self.worker.lock().await;
            let Some(w) = guard.as_ref() else {
                return Ok(());
            };
            (Arc::clone(&w.stdin), Arc::clone(&w.pending))
        };

        let id = self.next_req_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        pending_arc.lock().await.insert(id, tx);
        let mut line = serde_json::to_string(&EngineRequest::Unload { id })
            .map_err(|e| EngineError::InvalidJson(e.to_string()))?;
        line.push('\n');
        {
            let mut stdin = stdin_arc.lock().await;
            stdin.write_all(line.as_bytes()).await?;
            stdin.flush().await?;
        }
        let _ = time::timeout(Duration::from_secs(2), rx).await;
        self.mark_unready().await;
        Ok(())
    }

    /// Gracefully shut down the child worker (`shutdown` op -> wait -> kill fallback).
    pub async fn shutdown(&self) {
        let worker_opt = self.worker.lock().await.take();
        self.mark_unready().await;

        let Some(mut w) = worker_opt else {
            return;
        };

        let id = self.next_req_id.fetch_add(1, Ordering::Relaxed);
        if let Ok(mut line) = serde_json::to_string(&EngineRequest::Shutdown { id }) {
            line.push('\n');
            let mut stdin = w.stdin.lock().await;
            let _ = stdin.write_all(line.as_bytes()).await;
            let _ = stdin.flush().await;
        }

        match time::timeout(Duration::from_secs(2), w.child.wait()).await {
            Ok(_) => debug!(pid = ?w.pid, "engine child exited cleanly"),
            Err(_) => {
                warn!(pid = ?w.pid, "engine child did not exit in 2s; terminating");
                let _ = w.child.kill().await;
            }
        }
    }

    async fn kill_worker(&self) {
        let worker_opt = self.worker.lock().await.take();
        self.mark_unready().await;
        if let Some(mut w) = worker_opt {
            let _ = w.child.kill().await;
        }
    }

    async fn mark_unready(&self) {
        let mut info = self.info.write().await;
        info.ready = false;
        info.child_pid = None;
    }
}

/// Read resident set size (RSS) in KiB for a Linux process from `/proc/<pid>/statm`.
pub fn read_process_rss_kb(pid: u32) -> Option<u64> {
    read_statm_rss_kb(&format!("/proc/{pid}/statm"))
}

/// Read resident set size (RSS) in KiB for the current process from `/proc/self/statm`.
pub fn read_self_rss_kb() -> Option<u64> {
    read_statm_rss_kb("/proc/self/statm")
}

fn read_statm_rss_kb(path: &str) -> Option<u64> {
    let content = std::fs::read_to_string(path).ok()?;
    let rss_pages: u64 = content.split_whitespace().nth(1)?.parse().ok()?;
    let page_size = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
    if page_size <= 0 {
        return None;
    }
    Some((rss_pages * page_size as u64) / 1024)
}
