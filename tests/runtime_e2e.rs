//! End-to-end deterministic runtime integration tests for `inkwisp`.
//!
//! Strictly hardware-free:
//! - Uses synthetic `AudioCaptureBackend` implementations (zero real microphone access).
//! - Uses a local mock `inkwisp-engine` child speaking `engine/PROTOCOL.md` v1 over stdin/stdout.
//! - Uses a mock dock subscriber over an isolated temp Unix socket (zero live keystrokes/clipboard).

use inkwisp::audio::{AudioCaptureBackend, AudioError, CaptureGuard};
use inkwisp::config::Config;
use inkwisp::daemon::DaemonRuntime;
use inkwisp::ipc::InstanceLock;
use inkwisp::protocol::{
    CommandReply, DaemonEvent, DeliverAction, DockState, LastSessionOutcome, PasteChord,
};
use std::fs;
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::mpsc;
use tokio::time;

static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

struct TempHarness {
    dir: PathBuf,
    sock_path: PathBuf,
    lock_path: PathBuf,
    config_path: PathBuf,
    worker_path: PathBuf,
    spawn_log_path: PathBuf,
}

impl TempHarness {
    fn new(name: &str, infer_delay_ms: u64, reply_text: &str) -> Self {
        let seq = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "inkwisp-e2e-{}-{}-{}",
            name,
            std::process::id(),
            seq
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp dir");

        let sock_path = dir.join("control.sock");
        let lock_path = dir.join("inkwisp.lock");
        let config_path = dir.join("config.toml");
        let worker_path = dir.join("mock-inkwisp-engine.py");
        let spawn_log_path = dir.join("spawns.log");

        // Mock worker speaking exact `engine/PROTOCOL.md` v1 over stdin/stdout.
        let script = format!(
            r#"#!/usr/bin/env python3
import json, os, sys, time

spawn_log = {spawn_log:?}
with open(spawn_log, "a", encoding="utf-8") as f:
    f.write(f"{{os.getpid()}}\n")

infer_delay_s = {delay_ms} / 1000.0
reply_text = {reply_text:?}

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

emit({{
    "event": "ready",
    "protocol_version": 1,
    "model_id": "mock/cohere-transcribe-2.0-nano",
    "device": "cpu",
    "provider": "MockExecutionProvider",
    "quantization": "int8",
    "capabilities": {{"cancel": True, "unload": True, "max_pcm_bytes": 16000 * 2 * 600}}
}})

stdin = sys.stdin.buffer
while True:
    raw_line = stdin.readline()
    if not raw_line:
        break
    msg = json.loads(raw_line.decode("utf-8"))
    op = msg.get("op")
    req_id = msg.get("id", 0)
    if op == "transcribe_pcm":
        pcm_bytes = int(msg.get("pcm_bytes", 0))
        payload = bytearray()
        while len(payload) < pcm_bytes:
            chunk = stdin.read(pcm_bytes - len(payload))
            if not chunk:
                break
            payload.extend(chunk)
        if infer_delay_s > 0:
            time.sleep(infer_delay_s)
        audio_s = (len(payload) / 2.0) / 16000.0
        emit({{
            "id": req_id,
            "ok": True,
            "text": reply_text,
            "audio_s": audio_s,
            "infer_ms": round(infer_delay_s * 1000.0 + 1.5, 2),
            "chunks": 1 if pcm_bytes > 0 else 0
        }})
    elif op == "health":
        emit({{"id": req_id, "ok": True, "ready": True, "model_id": "mock/cohere-transcribe-2.0-nano", "device": "cpu", "provider": "MockExecutionProvider", "quantization": "int8"}})
    elif op == "cancel":
        emit({{"id": req_id, "ok": True}})
    elif op == "unload":
        emit({{"id": req_id, "ok": True}})
    elif op == "shutdown":
        emit({{"id": req_id, "ok": True}})
        break
    else:
        emit({{"id": req_id, "ok": False, "error": f"unknown op: {{op}}"}})
"#,
            spawn_log = spawn_log_path.to_string_lossy(),
            delay_ms = infer_delay_ms,
            reply_text = reply_text
        );
        fs::write(&worker_path, script).expect("write mock worker");
        fs::set_permissions(&worker_path, fs::Permissions::from_mode(0o755))
            .expect("chmod mock worker");

        Self {
            dir,
            sock_path,
            lock_path,
            config_path,
            worker_path,
            spawn_log_path,
        }
    }

    fn base_config(&self) -> Config {
        let mut cfg = Config::default();
        cfg.engine.command = Some(self.worker_path.to_string_lossy().to_string());
        cfg.engine.cancel_grace_ms = 120;
        cfg.delivery.auto_idle_ms = 120;
        cfg.delivery.cancel_idle_ms = 80;
        cfg.delivery.deliver_timeout_ms = 1500;
        cfg.audio.speech_rms_threshold = 0.005;
        cfg
    }

    fn spawn_count(&self) -> usize {
        fs::read_to_string(&self.spawn_log_path)
            .map(|s| s.lines().filter(|l| !l.trim().is_empty()).count())
            .unwrap_or(0)
    }
}

impl Drop for TempHarness {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.dir);
    }
}

/// Generate a 16 kHz mono 440 Hz tone PCM16 frame clearly above speech RMS threshold.
fn synthetic_speech_frame(samples: usize) -> Vec<i16> {
    (0..samples)
        .map(|i| {
            let phase = 2.0 * std::f32::consts::PI * 440.0 * (i as f32) / 16_000.0;
            (phase.sin() * 9000.0) as i16
        })
        .collect()
}

/// Write a standard PCM16 16 kHz mono WAV file for offline `transcribe_file` tests.
fn write_pcm16_wav(path: &Path, samples: &[i16]) {
    let data_bytes = (samples.len() * 2) as u32;
    let riff_size = 36 + data_bytes;
    let mut f = fs::File::create(path).expect("create wav");
    f.write_all(b"RIFF").unwrap();
    f.write_all(&riff_size.to_le_bytes()).unwrap();
    f.write_all(b"WAVE").unwrap();
    f.write_all(b"fmt ").unwrap();
    f.write_all(&16u32.to_le_bytes()).unwrap();
    f.write_all(&1u16.to_le_bytes()).unwrap(); // PCM
    f.write_all(&1u16.to_le_bytes()).unwrap(); // mono
    f.write_all(&16_000u32.to_le_bytes()).unwrap(); // sample rate
    f.write_all(&32_000u32.to_le_bytes()).unwrap(); // byte rate
    f.write_all(&2u16.to_le_bytes()).unwrap(); // block align
    f.write_all(&16u16.to_le_bytes()).unwrap(); // bits per sample
    f.write_all(b"data").unwrap();
    f.write_all(&data_bytes.to_le_bytes()).unwrap();
    for s in samples {
        f.write_all(&s.to_le_bytes()).unwrap();
    }
}

/// Failing mock audio backend simulating missing / inaccessible microphone.
struct FailingAudioBackend {
    attempts: Arc<AtomicUsize>,
}

impl AudioCaptureBackend for FailingAudioBackend {
    fn start_capture(&self, _pcm_tx: mpsc::Sender<Vec<i16>>) -> Result<CaptureGuard, AudioError> {
        self.attempts.fetch_add(1, Ordering::SeqCst);
        Err(AudioError::Stream("no default PipeWire source".to_string()))
    }
}

/// Scriptable mock audio backend tracking exact active-mic count and supporting midstream disconnect.
struct ScriptedAudioBackend {
    active: Arc<AtomicUsize>,
    frames_before_disconnect: Option<usize>,
    frame_interval_ms: u64,
    burst_frames: usize,
}

impl ScriptedAudioBackend {
    fn continuous(frame_interval_ms: u64) -> (Arc<Self>, Arc<AtomicUsize>) {
        let active = Arc::new(AtomicUsize::new(0));
        let b = Arc::new(Self {
            active: Arc::clone(&active),
            frames_before_disconnect: None,
            frame_interval_ms,
            burst_frames: 0,
        });
        (b, active)
    }

    fn disconnect_after(frames: usize, frame_interval_ms: u64) -> (Arc<Self>, Arc<AtomicUsize>) {
        let active = Arc::new(AtomicUsize::new(0));
        let b = Arc::new(Self {
            active: Arc::clone(&active),
            frames_before_disconnect: Some(frames),
            frame_interval_ms,
            burst_frames: 0,
        });
        (b, active)
    }

    fn burst(burst_frames: usize) -> (Arc<Self>, Arc<AtomicUsize>) {
        let active = Arc::new(AtomicUsize::new(0));
        let b = Arc::new(Self {
            active: Arc::clone(&active),
            frames_before_disconnect: None,
            frame_interval_ms: 1,
            burst_frames,
        });
        (b, active)
    }
}

impl AudioCaptureBackend for ScriptedAudioBackend {
    fn start_capture(&self, pcm_tx: mpsc::Sender<Vec<i16>>) -> Result<CaptureGuard, AudioError> {
        self.active.fetch_add(1, Ordering::SeqCst);
        let stopped = Arc::new(AtomicBool::new(false));
        let stopped_bg = Arc::clone(&stopped);
        let active_guard = Arc::clone(&self.active);
        let disconnect_limit = self.frames_before_disconnect;
        let interval_ms = self.frame_interval_ms;
        let burst = self.burst_frames;

        std::thread::spawn(move || {
            let mut sent = 0usize;
            if burst > 0 {
                let frame = synthetic_speech_frame(320);
                for _ in 0..burst {
                    if stopped_bg.load(Ordering::Acquire) {
                        return;
                    }
                    let _ = pcm_tx.try_send(frame.clone());
                    sent += 1;
                }
            }
            while !stopped_bg.load(Ordering::Acquire) {
                if let Some(limit) = disconnect_limit {
                    if sent >= limit {
                        // Drop `pcm_tx` unexpectedly to simulate unplugged mic / PipeWire disconnect.
                        drop(pcm_tx);
                        return;
                    }
                }
                let frame = synthetic_speech_frame(320); // 20 ms at 16 kHz
                if pcm_tx.blocking_send(frame).is_err() {
                    return;
                }
                sent += 1;
                std::thread::sleep(Duration::from_millis(interval_ms));
            }
        });

        Ok(CaptureGuard::new(Box::new(move || {
            if !stopped.swap(true, Ordering::SeqCst) {
                active_guard.fetch_sub(1, Ordering::SeqCst);
            }
        })))
    }
}

async fn wait_for_socket(path: &Path) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if path.exists() && UnixStream::connect(path).await.is_ok() {
            return;
        }
        time::sleep(Duration::from_millis(15)).await;
    }
    panic!("daemon socket never appeared at {}", path.display());
}

async fn send_cli_req(sock: &Path, json_line: &str) -> CommandReply {
    let mut stream = UnixStream::connect(sock).await.expect("connect cli");
    stream
        .write_all(format!("{json_line}\n").as_bytes())
        .await
        .unwrap();
    stream.flush().await.unwrap();
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line).await.unwrap();
    serde_json::from_str(&line).expect("parse CommandReply")
}

struct MockDock {
    reader: BufReader<tokio::net::unix::OwnedReadHalf>,
    writer: tokio::net::unix::OwnedWriteHalf,
}

impl MockDock {
    async fn connect_and_subscribe(sock: &Path) -> Self {
        let stream = UnixStream::connect(sock).await.expect("connect dock");
        let (r, mut w) = stream.into_split();
        w.write_all(
            br#"{"op":"subscribe","role":"dock","protocol_version":1,"spectrum_bins":24,"capabilities":{"focus":true,"clipboard":true,"paste_chord":true,"hotkey":"<Super><Alt>v"}}"#,
        )
        .await
        .unwrap();
        w.write_all(b"\n").await.unwrap();
        w.flush().await.unwrap();

        let mut dock = Self {
            reader: BufReader::new(r),
            writer: w,
        };
        // Consume Subscribed + initial Idle State + Health.
        let mut saw_sub = false;
        let mut saw_idle = false;
        let deadline = Instant::now() + Duration::from_secs(3);
        while !(saw_sub && saw_idle) && Instant::now() < deadline {
            if let Some(ev) = dock.next_event_timeout(Duration::from_millis(500)).await {
                match ev {
                    DaemonEvent::Subscribed { ok: true, .. } => saw_sub = true,
                    DaemonEvent::State {
                        state: DockState::Idle,
                        ..
                    } => saw_idle = true,
                    _ => {}
                }
            }
        }
        assert!(saw_sub && saw_idle, "dock handshake must complete cleanly");
        dock
    }

    async fn send_raw(&mut self, json_line: &str) {
        self.writer
            .write_all(format!("{json_line}\n").as_bytes())
            .await
            .unwrap();
        self.writer.flush().await.unwrap();
    }

    async fn next_event_timeout(&mut self, timeout: Duration) -> Option<DaemonEvent> {
        let mut line = String::new();
        match time::timeout(timeout, self.reader.read_line(&mut line)).await {
            Ok(Ok(n)) if n > 0 => serde_json::from_str(&line).ok(),
            _ => None,
        }
    }
}

async fn shutdown_daemon(sock: &Path, handle: tokio::task::JoinHandle<Result<(), inkwisp::daemon::DaemonError>>) {
    let _ = send_cli_req(sock, r#"{"op":"shutdown"}"#).await;
    let res = time::timeout(Duration::from_secs(5), handle)
        .await
        .expect("daemon shutdown timeout")
        .expect("daemon join");
    assert!(res.is_ok(), "daemon must exit cleanly: {res:?}");
}

#[tokio::test]
async fn bad_reload_preserves_the_worker_and_words_reload_without_an_engine_restart() {
    let h = TempHarness::new("hot-swap", 0, "ink wisp");
    let cfg = h.base_config();
    let backend = Arc::new(FailingAudioBackend { attempts: Arc::new(AtomicUsize::new(0)) });
    let rt = DaemonRuntime::new(cfg.clone(), h.config_path.clone(), h.sock_path.clone(), backend);
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, true).await });
    wait_for_socket(&h.sock_path).await;
    let path = h.dir.join("test.wav");
    write_pcm16_wav(&path, &synthetic_speech_frame(16000));
    let file = serde_json::json!({"op":"transcribe_file","wav_path":path}).to_string();
    let result = |reply: CommandReply| reply.transcription.unwrap().text;
    assert_eq!(result(send_cli_req(&h.sock_path, &file).await), "ink wisp");
    fs::write(&h.config_path, "[engine]\ncommand='/no/such/worker'\n").unwrap();
    assert!(!send_cli_req(&h.sock_path, r#"{"op":"reload"}"#).await.ok);
    assert_eq!(result(send_cli_req(&h.sock_path, &file).await), "ink wisp");
    let mut patched = cfg.clone();
    patched.words = serde_json::from_str(r#"[{"spoken":"ink wisp","written":"Inkwisp"}]"#).unwrap();
    fs::write(&h.config_path, toml::to_string(&patched).unwrap()).unwrap();
    assert!(send_cli_req(&h.sock_path, r#"{"op":"reload"}"#).await.ok);
    assert_eq!(result(send_cli_req(&h.sock_path, &file).await), "Inkwisp");
    assert_eq!(h.spawn_count(), 1);
    patched.engine.threads = Some(2);
    fs::write(&h.config_path, toml::to_string(&patched).unwrap()).unwrap();
    assert!(send_cli_req(&h.sock_path, r#"{"op":"reload"}"#).await.ok);
    assert_eq!(h.spawn_count(), 2);
    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test]
async fn missing_mic_emits_error_without_stale_listening_and_zero_active_mic() {
    let h = TempHarness::new("missing-mic", 0, "unused");
    let attempts = Arc::new(AtomicUsize::new(0));
    let backend = Arc::new(FailingAudioBackend {
        attempts: Arc::clone(&attempts),
    });

    let rt = DaemonRuntime::new(
        h.base_config(),
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, false).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;
    dock.send_raw(
        r#"{"op":"start","source":"hotkey","focus":{"window_id":101,"wm_class":"Ptyxis","app_id":"org.gnome.Ptyxis","pid":10,"is_terminal":true,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_shift_v","target_key":"win:101:vte"}}"#,
    )
    .await;

    let mut states = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(250)).await {
            if let DaemonEvent::State { state, detail, .. } = ev {
                states.push((state, detail));
                if state == DockState::Idle {
                    break;
                }
            }
        }
    }

    assert_eq!(attempts.load(Ordering::SeqCst), 1);
    assert!(
        !states.iter().any(|(s, _)| *s == DockState::Listening),
        "missing mic must NEVER emit a stale Listening state: {states:?}"
    );
    assert!(
        states.iter().any(|(s, d)| {
            *s == DockState::Error && d.as_deref() == Some("audio_capture_failed")
        }),
        "expected Error(audio_capture_failed), got {states:?}"
    );
    assert_eq!(
        states.last().map(|(s, _)| *s),
        Some(DockState::Idle),
        "must auto-idle after Error: {states:?}"
    );

    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test]
async fn midstream_mic_disconnect_transitions_to_error_with_zero_active_mic() {
    let h = TempHarness::new("midstream-disc", 0, "should not deliver");
    let (backend, active) = ScriptedAudioBackend::disconnect_after(5, 10);

    let rt = DaemonRuntime::new(
        h.base_config(),
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, false).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;
    dock.send_raw(
        r#"{"op":"start","source":"hotkey","focus":{"window_id":202,"wm_class":"org.gnome.TextEditor","app_id":"org.gnome.TextEditor","pid":20,"is_terminal":false}}"#,
    )
    .await;

    let mut saw_listening = false;
    let mut saw_audio = false;
    let mut saw_disconnect_error = false;
    let mut saw_auto_idle = false;
    let mut saw_deliver = false;

    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(250)).await {
            match ev {
                DaemonEvent::Audio { bins, .. } => {
                    assert_eq!(bins.len(), 24);
                    saw_audio = true;
                }
                DaemonEvent::Deliver { .. } => saw_deliver = true,
                DaemonEvent::State { state, detail, .. } => match state {
                    DockState::Listening => saw_listening = true,
                    DockState::Error if detail.as_deref() == Some("audio_stream_disconnected") => {
                        saw_disconnect_error = true;
                    }
                    DockState::Idle if saw_disconnect_error => {
                        saw_auto_idle = true;
                        break;
                    }
                    _ => {}
                },
                _ => {}
            }
        }
    }

    assert!(saw_listening, "expected Listening before disconnect");
    assert!(saw_audio, "expected Audio spectrum frames before disconnect");
    assert!(
        saw_disconnect_error,
        "expected Error(audio_stream_disconnected) on midstream disconnect"
    );
    assert!(saw_auto_idle, "expected auto-idle after midstream disconnect");
    assert!(!saw_deliver, "midstream disconnect must not blindly deliver");
    assert_eq!(
        active.load(Ordering::SeqCst),
        0,
        "no active mic capture may remain after midstream disconnect"
    );

    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test]
async fn short_tap_and_inflight_stale_cancellation_never_deliver_and_stop_mic() {
    let h = TempHarness::new("cancel-stale", 250, "late stale transcript");
    let (backend, active) = ScriptedAudioBackend::continuous(15);

    let rt = DaemonRuntime::new(
        h.base_config(),
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, true).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;

    // 1. Copilot short-tap provisional start -> cancel within 30 ms.
    dock.send_raw(
        r#"{"op":"start","source":"copilot","focus":{"window_id":301,"wm_class":"org.gnome.TextEditor","app_id":"org.gnome.TextEditor","pid":30,"is_terminal":false}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(30)).await;
    dock.send_raw(r#"{"op":"cancel","source":"copilot","reason":"short_tap"}"#)
        .await;

    let mut saw_short_tap_cancel = false;
    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::Deliver { .. } => panic!("short tap must never deliver"),
                DaemonEvent::State {
                    state: DockState::Cancelled,
                    detail,
                    ..
                } if detail.as_deref() == Some("short_tap") => {
                    saw_short_tap_cancel = true;
                }
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if saw_short_tap_cancel => break,
                _ => {}
            }
        }
    }
    assert!(saw_short_tap_cancel);
    assert_eq!(active.load(Ordering::SeqCst), 0);

    // 2. Start session 2 -> record speech -> stop -> cancel WHILE engine inference is in flight (250ms).
    dock.send_raw(
        r#"{"op":"start","source":"copilot","focus":{"window_id":301,"wm_class":"org.gnome.TextEditor","app_id":"org.gnome.TextEditor","pid":30,"is_terminal":false}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(120)).await;
    dock.send_raw(r#"{"op":"stop","source":"copilot"}"#).await;

    // Wait until Transcribing is observed, then immediately cancel!
    let mut saw_transcribing = false;
    let deadline2 = Instant::now() + Duration::from_secs(2);
    while !saw_transcribing && Instant::now() < deadline2 {
        if let Some(DaemonEvent::State {
            state: DockState::Transcribing,
            ..
        }) = dock.next_event_timeout(Duration::from_millis(200)).await
        {
            saw_transcribing = true;
        }
    }
    assert!(saw_transcribing);
    assert_eq!(
        active.load(Ordering::SeqCst),
        0,
        "mic must stop immediately on stop -> transcribing"
    );

    dock.send_raw(r#"{"op":"cancel","reason":"user_cancel"}"#)
        .await;

    // Drain events past the 250ms mock inference delay and assert ZERO Deliver ever arrives!
    let mut saw_cancel2 = false;
    let drain_until = Instant::now() + Duration::from_millis(500);
    while Instant::now() < drain_until {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(100)).await {
            match ev {
                DaemonEvent::Deliver { .. } => {
                    panic!("cancelled in-flight session must NEVER emit a stale Deliver!")
                }
                DaemonEvent::State {
                    state: DockState::Cancelled,
                    ..
                } => saw_cancel2 = true,
                _ => {}
            }
        }
    }
    assert!(saw_cancel2);
    assert_eq!(active.load(Ordering::SeqCst), 0);

    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test]
async fn screen_lock_and_shutdown_stop_mic_immediately_with_zero_delivery() {
    let h = TempHarness::new("lock-shutdown", 0, "must never leak");
    let (backend, active) = ScriptedAudioBackend::continuous(15);

    let rt = DaemonRuntime::new(
        h.base_config(),
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, false).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;

    // Part A: Screen lock mid-recording cancels completely and closes mic immediately.
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":401,"wm_class":"Ptyxis","app_id":"org.gnome.Ptyxis","pid":40,"is_terminal":true}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(80)).await;
    assert_eq!(active.load(Ordering::SeqCst), 1);

    dock.send_raw(r#"{"op":"focus_update","window_id":0,"screen_locked":true}"#)
        .await;

    let mut saw_lock_cancel = false;
    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::Deliver { .. } => panic!("screen lock must never deliver"),
                DaemonEvent::State {
                    state: DockState::Cancelled,
                    detail,
                    ..
                } if detail.as_deref() == Some("screen_locked") => {
                    saw_lock_cancel = true;
                }
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if saw_lock_cancel => break,
                _ => {}
            }
        }
    }
    assert!(saw_lock_cancel);
    assert_eq!(
        active.load(Ordering::SeqCst),
        0,
        "mic must close immediately on screen lock"
    );

    // Part B: Unlock -> start new capture -> shutdown daemon while mic is actively recording!
    dock.send_raw(r#"{"op":"focus_update","window_id":401,"wm_class":"Ptyxis","app_id":"org.gnome.Ptyxis","pid":40,"is_terminal":true,"screen_locked":false}"#)
        .await;
    dock.send_raw(r#"{"op":"start"}"#).await;
    time::sleep(Duration::from_millis(80)).await;
    assert_eq!(active.load(Ordering::SeqCst), 1);

    shutdown_daemon(&h.sock_path, handle).await;
    assert_eq!(
        active.load(Ordering::SeqCst),
        0,
        "no active mic may remain after daemon shutdown"
    );
}

#[tokio::test]
async fn slow_gnome_subscriber_stays_bounded_and_preserves_state_and_deliver() {
    let h = TempHarness::new("slow-sub", 0, "hello under backpressure");
    let (backend, active) = ScriptedAudioBackend::burst(400);

    let mut cfg = h.base_config();
    cfg.audio.spectrum_hz = 100; // Aggressive spectrum rate to stress subscriber queue!

    let rt = DaemonRuntime::new(cfg, h.config_path.clone(), h.sock_path.clone(), backend);
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, true).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;

    // Start recording and intentionally DO NOT read from socket for 220 ms while 400+ frames burst!
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":501,"wm_class":"org.gnome.TextEditor","app_id":"org.gnome.TextEditor","pid":50,"is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:501:ti:1"}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(220)).await;
    dock.send_raw(r#"{"op":"stop"}"#).await;

    // Now resume reading; verify critical control events (Listening, Transcribing, Deliver) are intact
    // and Audio events stayed strictly bounded rather than accumulating 400+ messages!
    let mut audio_count = 0usize;
    let mut saw_listening = false;
    let mut saw_transcribing = false;
    let mut delivered_text = None;

    let deadline = Instant::now() + Duration::from_secs(4);
    while Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(300)).await {
            match ev {
                DaemonEvent::Audio { .. } => audio_count += 1,
                DaemonEvent::State {
                    state: DockState::Listening,
                    ..
                } => saw_listening = true,
                DaemonEvent::State {
                    state: DockState::Transcribing,
                    ..
                } => saw_transcribing = true,
                DaemonEvent::Deliver {
                    session_id,
                    text,
                    action,
                    paste_chord,
                    ..
                } => {
                    assert_eq!(action, DeliverAction::Paste);
                    assert_eq!(paste_chord, PasteChord::CtrlV);
                    delivered_text = Some(text);
                    dock.send_raw(&format!(
                        r#"{{"op":"delivery_ack","session_id":{session_id},"outcome":"pasted"}}"#
                    ))
                    .await;
                    break;
                }
                _ => {}
            }
        }
    }

    assert!(saw_listening, "Listening control event must not be dropped");
    assert!(
        saw_transcribing,
        "Transcribing control event must not be dropped"
    );
    assert_eq!(
        delivered_text.as_deref(),
        Some("hello under backpressure"),
        "Deliver event must arrive intact under slow subscriber"
    );
    assert!(
        audio_count < 60,
        "bounded audio queue must drop stale frames under stall; got {audio_count}"
    );
    assert_eq!(active.load(Ordering::SeqCst), 0);

    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test]
async fn warm_daemon_ptyxis_paste_editable_guard_transcribe_file_and_single_spawn() {
    // Include newline in mock worker text to prove runtime strips '\n' (never unintended Enter!).
    let h = TempHarness::new("full-e2e", 0, "hello from\ninkwisp");
    let (backend, active) = ScriptedAudioBackend::continuous(15);

    let rt = DaemonRuntime::new(
        h.base_config(),
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lock_path = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lock_path, true).await });
    wait_for_socket(&h.sock_path).await;

    // 1. Verify private socket permissions (0600) and single-instance flock protection.
    let sock_mode = fs::metadata(&h.sock_path).unwrap().permissions().mode() & 0o777;
    assert_eq!(sock_mode, 0o600, "control socket must be 0600");
    assert!(
        InstanceLock::acquire(&h.lock_path).is_err(),
        "second daemon lock acquire must fail"
    );

    // 2. Test warm `transcribe_file` (speech WAV + silence WAV) immediately after start (proves single worker spawn!).
    let speech_wav = h.dir.join("speech.wav");
    write_pcm16_wav(&speech_wav, &synthetic_speech_frame(16_000));
    let silence_wav = h.dir.join("silence.wav");
    write_pcm16_wav(&silence_wav, &vec![0i16; 16_000]);

    let speech_reply = send_cli_req(
        &h.sock_path,
        &serde_json::json!({
            "op": "transcribe_file",
            "wav_path": speech_wav.to_string_lossy(),
            "raw": false
        })
        .to_string(),
    )
    .await;
    assert!(speech_reply.ok);
    let report = speech_reply.transcription.expect("transcription report");
    assert_eq!(report.text, "hello from inkwisp"); // '\n' sanitized to space!
    assert!(report.speech_detected);
    assert!(!report.digital_silence);
    assert_eq!(report.provider, "MockExecutionProvider");

    let silence_reply = send_cli_req(
        &h.sock_path,
        &serde_json::json!({
            "op": "transcribe_file",
            "wav_path": silence_wav.to_string_lossy(),
            "raw": false
        })
        .to_string(),
    )
    .await;
    assert!(silence_reply.ok);
    let srep = silence_reply.transcription.expect("silence report");
    assert_eq!(srep.text, "");
    assert!(!srep.speech_detected);
    assert!(srep.digital_silence);
    assert_eq!(srep.chunks, 0);

    // Concurrent prewarm + immediate transcribe-file must have spawned ONLY ONE child worker!
    assert_eq!(
        h.spawn_count(),
        1,
        "engine start_gate must prevent duplicate child spawns"
    );

    // 3. Dock session A: Ptyxis confirmed editable -> Paste with CtrlShiftV!
    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":701,"wm_class":"Ptyxis","app_id":"org.gnome.Ptyxis","pid":70,"is_terminal":true,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_shift_v","target_key":"win:701:vte"}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(120)).await;
    dock.send_raw(r#"{"op":"stop"}"#).await;

    let mut saw_pasted = false;
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(250)).await {
            match ev {
                DaemonEvent::Deliver {
                    session_id,
                    text,
                    action,
                    expected_window_id,
                    paste_chord,
                } => {
                    assert_eq!(text, "hello from inkwisp");
                    assert_eq!(action, DeliverAction::Paste);
                    assert_eq!(expected_window_id, 701);
                    assert_eq!(paste_chord, PasteChord::CtrlShiftV);
                    dock.send_raw(&format!(
                        r#"{{"op":"delivery_ack","session_id":{session_id},"outcome":"pasted"}}"#
                    ))
                    .await;
                }
                DaemonEvent::State {
                    state: DockState::Pasted,
                    ..
                } => saw_pasted = true,
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if saw_pasted => break,
                _ => {}
            }
        }
    }
    assert!(saw_pasted);

    // 4. Dock session B: Same window_id, but target_key drifted -> MUST downgrade to CopyOnly!
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":702,"wm_class":"firefox","app_id":"firefox","pid":71,"is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:702:ti:1"}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(60)).await;
    dock.send_raw(
        r#"{"op":"focus_update","window_id":702,"wm_class":"firefox","app_id":"firefox","pid":71,"is_terminal":false,"is_editable":false,"editable_confidence":"non_editable","paste_chord":"none","target_key":"win:702:none"}"#,
    )
    .await;
    time::sleep(Duration::from_millis(60)).await;
    dock.send_raw(r#"{"op":"stop"}"#).await;

    let mut saw_copy_only = false;
    let deadline2 = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline2 {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(250)).await {
            match ev {
                DaemonEvent::Deliver {
                    session_id,
                    action,
                    ..
                } => {
                    assert_eq!(
                        action,
                        DeliverAction::CopyOnly,
                        "non-editable / target_key drift must downgrade to CopyOnly"
                    );
                    saw_copy_only = true;
                    dock.send_raw(&format!(
                        r#"{{"op":"delivery_ack","session_id":{session_id},"outcome":"copied"}}"#
                    ))
                    .await;
                    break;
                }
                _ => {}
            }
        }
    }
    assert!(saw_copy_only);
    assert_eq!(active.load(Ordering::SeqCst), 0);

    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test]
async fn native_vulkan_worker_metadata_surfaces_truthfully_in_status_and_transcribe() {
    let seq = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!(
        "inkwisp-e2e-native-{}-{}",
        std::process::id(),
        seq
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    let sock_path = dir.join("control.sock");
    let lock_path = dir.join("inkwisp.lock");
    let config_path = dir.join("config.toml");
    let worker_path = dir.join("inkwisp-native-engine");

    // Mock native C++ worker verifying CLI args and emitting native Vulkan metadata.
    let script = r#"#!/usr/bin/env python3
import json, sys

args = sys.argv[1:]
def flag_val(name, default):
    if name in args:
        idx = args.index(name)
        if idx + 1 < len(args):
            return args[idx + 1]
    return default

device = flag_val("--device", "vulkan:dgpu")
quant = flag_val("--quantization", "q8_0")

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

emit({
    "event": "ready",
    "protocol_version": 1,
    "backend": "native",
    "model_id": "cohere-transcribe-2.0-nano-gguf",
    "device": device,
    "device_name": "Mock Vulkan dGPU",
    "device_type": "dgpu",
    "provider": "Vulkan",
    "quantization": quant,
})

stdin = sys.stdin.buffer
while True:
    raw = stdin.readline()
    if not raw:
        break
    msg = json.loads(raw.decode("utf-8"))
    op = msg.get("op")
    rid = msg.get("id", 0)
    if op == "transcribe_pcm":
        n = int(msg.get("pcm_bytes", 0))
        got = 0
        while got < n:
            chunk = stdin.read(n - got)
            if not chunk:
                break
            got += len(chunk)
        emit({"id": rid, "ok": True, "text": "native vulkan ok", "audio_s": (got / 2.0) / 16000.0, "infer_ms": 26.0, "chunks": 1})
    elif op == "shutdown":
        emit({"id": rid, "ok": True})
        break
    else:
        emit({"id": rid, "ok": True})
"#;
    fs::write(&worker_path, script).unwrap();
    fs::set_permissions(&worker_path, fs::Permissions::from_mode(0o755)).unwrap();

    let mut cfg = Config::default();
    cfg.apply_cli_engine_overrides(
        Some("native".into()),
        Some(worker_path.clone()),
        Some("vulkan:dgpu".into()),
        Some("q8_0".into()),
    );
    cfg.audio.speech_rms_threshold = 0.005;

    let (backend, _active) = ScriptedAudioBackend::continuous(20);
    let rt = DaemonRuntime::new(cfg, config_path, sock_path.clone(), backend);
    let lp = lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lp, true).await });
    wait_for_socket(&sock_path).await;

    // Transcribe triggers/waits on engine ready; verify exact native metadata!
    let wav = dir.join("clip.wav");
    write_pcm16_wav(&wav, &synthetic_speech_frame(16_000));
    let treply = send_cli_req(
        &sock_path,
        &serde_json::json!({"op": "transcribe_file", "wav_path": wav.to_string_lossy()}).to_string(),
    )
    .await;
    assert!(treply.ok);
    let rep = treply.transcription.expect("report");
    assert_eq!(rep.text, "native vulkan ok");
    assert_eq!(rep.backend.as_deref(), Some("native"));
    assert_eq!(rep.device, "vulkan:dgpu");
    assert_eq!(rep.device_name.as_deref(), Some("Mock Vulkan dGPU"));
    assert_eq!(rep.provider, "Vulkan");
    assert_eq!(rep.quantization, "q8_0");

    let sreply = send_cli_req(&sock_path, r#"{"op":"status"}"#).await;
    assert!(sreply.ok);
    let st = sreply.status.expect("status");
    assert_eq!(st.backend.as_deref(), Some("native"));
    assert_eq!(st.device, "vulkan:dgpu");
    assert_eq!(st.device_name.as_deref(), Some("Mock Vulkan dGPU"));
    assert_eq!(st.provider, "Vulkan");
    assert_eq!(st.quantization, "q8_0");

    shutdown_daemon(&sock_path, handle).await;
    let _ = fs::remove_dir_all(&dir);
}

/// PipeWire-faithful audio backend whose `CaptureGuard::stop()` synchronously joins the producer
/// thread, closes `pcm_tx`, and yields briefly BEFORE returning so `pcm_rx.recv() == None` is
/// deterministically observed before `stop_tx.send(())` runs.
struct SyncCloseAudioBackend {
    active: Arc<AtomicUsize>,
    disconnect_after_frames: Arc<AtomicUsize>,
}

impl SyncCloseAudioBackend {
    fn new() -> (Arc<Self>, Arc<AtomicUsize>, Arc<AtomicUsize>) {
        let active = Arc::new(AtomicUsize::new(0));
        let disconnect_after = Arc::new(AtomicUsize::new(0)); // 0 => no unexpected disconnect
        let b = Arc::new(Self {
            active: Arc::clone(&active),
            disconnect_after_frames: Arc::clone(&disconnect_after),
        });
        (b, active, disconnect_after)
    }
}

impl AudioCaptureBackend for SyncCloseAudioBackend {
    fn start_capture(&self, pcm_tx: mpsc::Sender<Vec<i16>>) -> Result<CaptureGuard, AudioError> {
        self.active.fetch_add(1, Ordering::SeqCst);
        let stopped = Arc::new(AtomicBool::new(false));
        let stopped_bg = Arc::clone(&stopped);
        let active_guard = Arc::clone(&self.active);
        let disconnect_limit = self.disconnect_after_frames.load(Ordering::Acquire);

        let join_handle = std::sync::Mutex::new(Some(std::thread::spawn(move || {
            let mut sent = 0usize;
            while !stopped_bg.load(Ordering::Acquire) {
                if disconnect_limit > 0 && sent >= disconnect_limit {
                    // Genuine unexpected mid-stream disconnect without user stop.
                    drop(pcm_tx);
                    return;
                }
                let frame = synthetic_speech_frame(320); // 20 ms at 16 kHz
                if pcm_tx.blocking_send(frame).is_err() {
                    return;
                }
                sent += 1;
                std::thread::sleep(Duration::from_millis(5));
            }
            // Explicit drop before thread exit mirrors PipeWire stream teardown on stop.
            drop(pcm_tx);
        })));

        Ok(CaptureGuard::new(Box::new(move || {
            if !stopped.swap(true, Ordering::SeqCst) {
                if let Some(h) = join_handle.lock().unwrap().take() {
                    let _ = h.join();
                }
                // Hold briefly after `pcm_tx` is dropped to force the exact race window where
                // `pcm_rx.recv()` wakes with `None` before `stop_tx.send(())` executes.
                std::thread::sleep(Duration::from_millis(15));
                active_guard.fetch_sub(1, Ordering::SeqCst);
            }
        })))
    }
}

/// Regression test for the release-vs-disconnect race:
/// 1. Normal `start` -> `stop` when `CaptureGuard::stop()` synchronously closes `pcm_tx`
///    MUST finalize, transcribe, and deliver cleanly (never misclassified as midstream disconnect).
/// 2. Genuine unexpected mid-stream `pcm_tx` drop without `stop` MUST still cancel and emit
///    `Error(audio_stream_disconnected)`.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn stop_synchronously_closing_pcm_sender_delivers_and_midstream_drop_still_cancels() {
    let h = TempHarness::new("sync_close_stop", 15, "sync stop transcript");
    let mut cfg = h.base_config();
    cfg.audio.speech_rms_threshold = 0.005;

    let (backend, active, disconnect_after) = SyncCloseAudioBackend::new();
    let rt = DaemonRuntime::new(
        cfg,
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lp = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lp, true).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;

    // --- Part 1: Normal user stop with synchronous CaptureGuard::stop() closing pcm_tx ---
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":42,"app_id":"org.gnome.TextEditor","window_title":"Notes","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:42","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    // Wait for Listening + at least one live Audio frame so speech samples are buffered.
    let mut saw_listening = false;
    let mut audio_frames = 0usize;
    let deadline = Instant::now() + Duration::from_secs(3);
    while !(saw_listening && audio_frames >= 2) && Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::State {
                    state: DockState::Listening,
                    ..
                } => saw_listening = true,
                DaemonEvent::Audio { .. } => audio_frames += 1,
                _ => {}
            }
        }
    }
    assert!(
        saw_listening && audio_frames >= 2,
        "must enter Listening and stream audio frames before stop"
    );

    // Send intentional stop (e.g. Copilot key release).
    dock.send_raw(
        r#"{"op":"stop","focus":{"window_id":42,"app_id":"org.gnome.TextEditor","window_title":"Notes","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:42","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    let mut delivered_text: Option<String> = None;
    let mut delivered_action: Option<DeliverAction> = None;
    let mut delivered_sid: Option<u64> = None;
    let mut saw_done = false;
    let deadline = Instant::now() + Duration::from_secs(5);
    while !saw_done && Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::State {
                    state: DockState::Error,
                    detail,
                    ..
                } => {
                    panic!(
                        "intentional stop must NOT be misclassified as Error (detail={detail:?})"
                    );
                }
                DaemonEvent::Deliver {
                    session_id,
                    text,
                    action,
                    ..
                } => {
                    delivered_sid = Some(session_id);
                    delivered_text = Some(text);
                    delivered_action = Some(action);
                    dock.send_raw(&format!(
                        r#"{{"op":"delivery_ack","session_id":{session_id},"ok":true,"outcome":"pasted"}}"#
                    ))
                    .await;
                }
                DaemonEvent::State {
                    state: DockState::Pasted,
                    ..
                } => {
                    saw_done = true;
                }
                _ => {}
            }
        }
    }
    assert_eq!(delivered_text.as_deref(), Some("sync stop transcript"));
    assert_eq!(delivered_action, Some(DeliverAction::Paste));
    assert!(delivered_sid.is_some());
    assert!(saw_done, "normal stop must reach Pasted after delivery_ack");
    assert_eq!(
        active.load(Ordering::SeqCst),
        0,
        "capture must be fully closed after normal stop"
    );

    // Wait for auto-idle before Part 2.
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline {
        if let Some(DaemonEvent::State {
            state: DockState::Idle,
            ..
        }) = dock.next_event_timeout(Duration::from_millis(200)).await
        {
            break;
        }
    }

    // --- Part 2: Genuine unexpected mid-stream disconnect without user stop ---
    disconnect_after.store(6, Ordering::Release);
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":42,"app_id":"org.gnome.TextEditor","window_title":"Notes","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:42","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    let mut saw_disconnect_err = false;
    let mut saw_idle_after_err = false;
    let deadline = Instant::now() + Duration::from_secs(4);
    while !saw_idle_after_err && Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::Deliver { .. } => {
                    panic!("genuine midstream disconnect must NEVER deliver transcript");
                }
                DaemonEvent::State {
                    state: DockState::Error,
                    detail,
                    ..
                } if detail.as_deref() == Some("audio_stream_disconnected") => {
                    saw_disconnect_err = true;
                }
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if saw_disconnect_err => {
                    saw_idle_after_err = true;
                }
                _ => {}
            }
        }
    }
    assert!(
        saw_disconnect_err,
        "unexpected midstream pcm_tx drop without stop must still report audio_stream_disconnected"
    );
    assert!(saw_idle_after_err, "daemon must recover to Idle after disconnect");
    assert_eq!(
        active.load(Ordering::SeqCst),
        0,
        "active capture count must be 0 after midstream disconnect"
    );

    let st_disc = send_cli_req(&h.sock_path, r#"{"op":"status"}"#)
        .await
        .status
        .expect("status after disconnect");
    assert_eq!(st_disc.state, DockState::Idle);
    assert_eq!(
        st_disc.last_session.as_ref().map(|l| (l.session_id, l.outcome)),
        Some((2, LastSessionOutcome::AudioStreamDisconnected))
    );

    shutdown_daemon(&h.sock_path, handle).await;
}

/// Mock audio backend that switches between non-silent speech-like frames and all-zero digital silence.
struct SwitchableSilenceAudioBackend {
    active: Arc<AtomicUsize>,
    digital_silence: Arc<AtomicBool>,
}

impl SwitchableSilenceAudioBackend {
    fn new() -> (Arc<Self>, Arc<AtomicUsize>, Arc<AtomicBool>) {
        let active = Arc::new(AtomicUsize::new(0));
        let digital_silence = Arc::new(AtomicBool::new(false));
        let b = Arc::new(Self {
            active: Arc::clone(&active),
            digital_silence: Arc::clone(&digital_silence),
        });
        (b, active, digital_silence)
    }
}

impl AudioCaptureBackend for SwitchableSilenceAudioBackend {
    fn start_capture(&self, pcm_tx: mpsc::Sender<Vec<i16>>) -> Result<CaptureGuard, AudioError> {
        self.active.fetch_add(1, Ordering::SeqCst);
        let stopped = Arc::new(AtomicBool::new(false));
        let stopped_bg = Arc::clone(&stopped);
        let active_guard = Arc::clone(&self.active);
        let silent = self.digital_silence.load(Ordering::Acquire);

        let join_handle = std::sync::Mutex::new(Some(std::thread::spawn(move || {
            let frame = if silent {
                vec![0i16; 320]
            } else {
                synthetic_speech_frame(320)
            };
            while !stopped_bg.load(Ordering::Acquire) {
                if pcm_tx.blocking_send(frame.clone()).is_err() {
                    return;
                }
                std::thread::sleep(Duration::from_millis(5));
            }
            drop(pcm_tx);
        })));

        Ok(CaptureGuard::new(Box::new(move || {
            if !stopped.swap(true, Ordering::SeqCst) {
                if let Some(h) = join_handle.lock().unwrap().take() {
                    let _ = h.join();
                }
                active_guard.fetch_sub(1, Ordering::SeqCst);
            }
        })))
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn empty_recognition_and_digital_silence_emit_visible_error_and_persist_last_session() {
    // Worker returns empty string ("") to simulate released utterance with no recognized speech.
    let h = TempHarness::new("empty_recog", 10, "");
    let mut cfg = h.base_config();
    cfg.audio.speech_rms_threshold = 0.005;
    cfg.delivery.auto_idle_ms = 120;

    let (backend, active, digital_silence) = SwitchableSilenceAudioBackend::new();
    let rt = DaemonRuntime::new(
        cfg,
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lp = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lp, true).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;

    // Session 1: non-silent audio -> empty ASR result => Error(no_speech_recognized) -> auto-idle.
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":51,"app_id":"org.gnome.TextEditor","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:51","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(160)).await;
    dock.send_raw(
        r#"{"op":"stop","focus":{"window_id":51,"app_id":"org.gnome.TextEditor","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:51","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    let mut saw_no_speech_err = false;
    let mut saw_idle_1 = false;
    let deadline = Instant::now() + Duration::from_secs(4);
    while !saw_idle_1 && Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::Deliver { .. } => {
                    panic!("empty recognition must NEVER emit Deliver or write clipboard");
                }
                DaemonEvent::State {
                    state: DockState::Error,
                    detail,
                    ..
                } if detail.as_deref() == Some("no_speech_recognized") => {
                    saw_no_speech_err = true;
                }
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if saw_no_speech_err => {
                    saw_idle_1 = true;
                }
                _ => {}
            }
        }
    }
    assert!(saw_no_speech_err, "must emit visible Error(no_speech_recognized)");
    assert!(saw_idle_1, "must auto-clear back to Idle");

    let st1 = send_cli_req(&h.sock_path, r#"{"op":"status"}"#)
        .await
        .status
        .expect("status 1");
    assert_eq!(st1.state, DockState::Idle);
    assert_eq!(st1.sessions_completed, 0);
    let ls1 = st1
        .last_session
        .expect("last_session must persist after auto-idle");
    assert_eq!(ls1.session_id, 1);
    assert_eq!(ls1.outcome, LastSessionOutcome::NoSpeechRecognized);
    assert!(
        ls1.recording_ms >= 80,
        "recording_ms should reflect capture hold duration, got {}",
        ls1.recording_ms
    );

    // Session 2: digital silence (all-zero mic) => preserves Error(microphone_silent) -> auto-idle.
    digital_silence.store(true, Ordering::Release);
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":51,"app_id":"org.gnome.TextEditor","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:51","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;
    time::sleep(Duration::from_millis(140)).await;
    dock.send_raw(
        r#"{"op":"stop","focus":{"window_id":51,"app_id":"org.gnome.TextEditor","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:51","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    let mut saw_mic_silent_err = false;
    let mut saw_idle_2 = false;
    let deadline = Instant::now() + Duration::from_secs(4);
    while !saw_idle_2 && Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::Deliver { .. } => {
                    panic!("digital silence must NEVER emit Deliver");
                }
                DaemonEvent::State {
                    state: DockState::Error,
                    detail,
                    ..
                } if detail.as_deref() == Some("microphone_silent") => {
                    saw_mic_silent_err = true;
                }
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if saw_mic_silent_err => {
                    saw_idle_2 = true;
                }
                _ => {}
            }
        }
    }
    assert!(saw_mic_silent_err, "must preserve Error(microphone_silent)");
    assert!(saw_idle_2, "must auto-clear back to Idle");
    assert_eq!(active.load(Ordering::SeqCst), 0);

    let st2 = send_cli_req(&h.sock_path, r#"{"op":"status"}"#)
        .await
        .status
        .expect("status 2");
    assert_eq!(st2.state, DockState::Idle);
    let ls2 = st2.last_session.expect("last_session 2");
    assert_eq!(ls2.session_id, 2);
    assert_eq!(ls2.outcome, LastSessionOutcome::MicrophoneSilent);
    assert!(ls2.recording_ms >= 60);

    shutdown_daemon(&h.sock_path, handle).await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn non_dock_zero_spectrum_bins_suppresses_audio_while_preserving_dock() {
    let h = TempHarness::new("diag_bins_zero", 10, "status fallback ok");
    let mut cfg = h.base_config();
    cfg.audio.speech_rms_threshold = 0.005;
    cfg.delivery.auto_idle_ms = 120;

    let (backend, _active) = ScriptedAudioBackend::continuous(5);
    let rt = DaemonRuntime::new(
        cfg,
        h.config_path.clone(),
        h.sock_path.clone(),
        backend,
    );
    let lp = h.lock_path.clone();
    let handle = tokio::spawn(async move { rt.run(&lp, true).await });
    wait_for_socket(&h.sock_path).await;

    let mut dock = MockDock::connect_and_subscribe(&h.sock_path).await;

    // Connect a non-dock diagnostic subscriber requesting spectrum_bins: 0.
    let diag_stream = UnixStream::connect(&h.sock_path).await.expect("connect diag");
    let (dr, mut dw) = diag_stream.into_split();
    dw.write_all(
        br#"{"op":"subscribe","role":"diagnostic","protocol_version":1,"spectrum_bins":0,"capabilities":{}}"#,
    )
    .await
    .unwrap();
    dw.write_all(b"\n").await.unwrap();
    dw.flush().await.unwrap();
    let mut diag = MockDock {
        reader: BufReader::new(dr),
        writer: dw,
    };

    // Consume initial handshake on diagnostic subscriber.
    let mut diag_sub = false;
    let deadline = Instant::now() + Duration::from_secs(2);
    while !diag_sub && Instant::now() < deadline {
        if let Some(DaemonEvent::Subscribed { ok: true, .. }) =
            diag.next_event_timeout(Duration::from_millis(200)).await
        {
            diag_sub = true;
        }
    }
    assert!(diag_sub, "diagnostic subscriber handshake must succeed");

    // Trigger full dictation lifecycle via dock.
    dock.send_raw(
        r#"{"op":"start","focus":{"window_id":77,"app_id":"org.gnome.TextEditor","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:77","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    let mut dock_audio_count = 0usize;
    let mut dock_audio_bins = 0usize;
    let deadline = Instant::now() + Duration::from_secs(3);
    while dock_audio_count < 3 && Instant::now() < deadline {
        if let Some(DaemonEvent::Audio { bins, .. }) =
            dock.next_event_timeout(Duration::from_millis(200)).await
        {
            dock_audio_count += 1;
            dock_audio_bins = bins.len();
        }
    }
    assert!(dock_audio_count >= 3, "dock must still receive live audio spectrum frames");
    assert_eq!(dock_audio_bins, 24, "dock spectrum bin count must remain 24");

    dock.send_raw(
        r#"{"op":"stop","focus":{"window_id":77,"app_id":"org.gnome.TextEditor","is_terminal":false,"is_editable":true,"editable_confidence":"confirmed","paste_chord":"ctrl_v","target_key":"win:77","screen_locked":false,"is_sensitive":false}}"#,
    )
    .await;

    // Complete delivery on dock.
    let mut dock_saw_pasted = false;
    let mut dock_saw_idle = false;
    let deadline = Instant::now() + Duration::from_secs(5);
    while !dock_saw_idle && Instant::now() < deadline {
        if let Some(ev) = dock.next_event_timeout(Duration::from_millis(200)).await {
            match ev {
                DaemonEvent::Deliver { session_id, text, .. } => {
                    assert_eq!(text, "status fallback ok");
                    dock.send_raw(&format!(
                        r#"{{"op":"delivery_ack","session_id":{session_id},"ok":true,"outcome":"pasted"}}"#
                    ))
                    .await;
                }
                DaemonEvent::State {
                    state: DockState::Pasted,
                    ..
                } => dock_saw_pasted = true,
                DaemonEvent::State {
                    state: DockState::Idle,
                    ..
                } if dock_saw_pasted => dock_saw_idle = true,
                _ => {}
            }
        }
    }
    assert!(dock_saw_pasted && dock_saw_idle, "dock must complete full delivery lifecycle");

    // Drain diagnostic subscriber: must have received State transitions and ZERO Audio/Deliver events.
    let mut diag_states = Vec::new();
    let mut diag_audio_count = 0usize;
    let mut diag_deliver_count = 0usize;
    while let Some(ev) = diag.next_event_timeout(Duration::from_millis(120)).await {
        match ev {
            DaemonEvent::Audio { .. } => diag_audio_count += 1,
            DaemonEvent::Deliver { .. } => diag_deliver_count += 1,
            DaemonEvent::State { state, .. } => diag_states.push(state),
            _ => {}
        }
    }
    assert_eq!(diag_audio_count, 0, "diagnostic subscriber with spectrum_bins=0 must receive 0 Audio events");
    assert_eq!(diag_deliver_count, 0, "diagnostic subscriber must never receive Deliver events");
    assert!(diag_states.contains(&DockState::Listening), "diag states: {diag_states:?}");
    assert!(diag_states.contains(&DockState::Transcribing), "diag states: {diag_states:?}");
    assert!(diag_states.contains(&DockState::Pasted), "diag states: {diag_states:?}");
    assert_eq!(diag_states.last(), Some(&DockState::Idle));

    shutdown_daemon(&h.sock_path, handle).await;
}
