//! Native PipeWire audio capture backend with strict zero-capture-at-rest semantics.
//!
//! - PipeWire capture stream is created ONLY when `start()` is invoked and destroyed
//!   immediately when the returned `CaptureGuard` is stopped or dropped.
//! - Requests 16 kHz mono `S16LE` directly via PipeWire SPA conversion, with dynamic
//!   `param_changed` inspection and fallback resampling if the server negotiates
//!   a different format (e.g., Bluetooth HFP profile switches).
//! - Real-time `process` callback never blocks or writes to disk.

use crate::dsp::{
    resample_f32_to_16k_mono_i16, resample_i16_to_16k_mono_i16, TARGET_SAMPLE_RATE,
};
use pipewire as pw;
use pw::spa::param::audio::{AudioFormat, AudioInfoRaw};
use pw::spa::param::ParamType;
use pw::spa::pod::{Pod, Property, PropertyFlags, Value};
use pw::spa::utils::{Direction, Id, SpaTypes};
use pw::stream::{StreamBox, StreamFlags};
use std::io::Cursor;
use std::sync::mpsc as std_mpsc;
use std::thread::{self, JoinHandle};
use std::time::Duration;
use thiserror::Error;
use tokio::sync::mpsc;
use tracing::{debug, warn};

#[derive(Debug, Error)]
pub enum AudioError {
    #[error("PipeWire initialization failed: {0}")]
    Init(String),
    #[error("failed to start audio capture stream: {0}")]
    Stream(String),
}

/// Handle to an active audio capture session. Stopping or dropping immediately closes the mic.
pub struct CaptureGuard {
    stop_fn: Option<Box<dyn FnOnce() + Send>>,
}

impl CaptureGuard {
    pub fn new(stop_fn: Box<dyn FnOnce() + Send>) -> Self {
        Self {
            stop_fn: Some(stop_fn),
        }
    }

    pub fn stop(mut self) {
        if let Some(f) = self.stop_fn.take() {
            f();
        }
    }
}

impl Drop for CaptureGuard {
    fn drop(&mut self) {
        if let Some(f) = self.stop_fn.take() {
            f();
        }
    }
}

/// Pluggable audio capture interface so tests can drive synthetic PCM without touching a real mic.
pub trait AudioCaptureBackend: Send + Sync {
    fn start_capture(
        &self,
        pcm_tx: mpsc::Sender<Vec<i16>>,
    ) -> Result<CaptureGuard, AudioError>;

    fn start_capture_from(
        &self,
        pcm_tx: mpsc::Sender<Vec<i16>>,
        _node: &str,
    ) -> Result<CaptureGuard, AudioError> {
        self.start_capture(pcm_tx)
    }
}

/// Native `libpipewire-0.3` capture backend.
#[derive(Debug, Default)]
pub struct PipeWireCaptureBackend;

impl PipeWireCaptureBackend {
    pub fn new() -> Self {
        Self
    }
}

struct StopCapture;

#[derive(Default)]
struct StreamUserData {
    format: AudioInfoRaw,
    pcm_tx: Option<mpsc::Sender<Vec<i16>>>,
}

impl AudioCaptureBackend for PipeWireCaptureBackend {
    fn start_capture(
        &self,
        pcm_tx: mpsc::Sender<Vec<i16>>,
    ) -> Result<CaptureGuard, AudioError> {
        self.start_capture_from(pcm_tx, "")
    }

    fn start_capture_from(
        &self,
        pcm_tx: mpsc::Sender<Vec<i16>>,
        node: &str,
    ) -> Result<CaptureGuard, AudioError> {
        let node = node.to_owned();
        let (pw_tx, pw_rx) = pw::channel::channel::<StopCapture>();
        let (startup_tx, startup_rx) = std_mpsc::sync_channel::<Result<(), String>>(1);

        let handle: JoinHandle<()> = thread::Builder::new()
            .name("inkwisp-pw-capture".to_string())
            .spawn(move || {
                run_pipewire_capture_loop(pcm_tx, pw_rx, startup_tx, node);
            })
            .map_err(|e| AudioError::Init(e.to_string()))?;

        match startup_rx.recv_timeout(Duration::from_secs(3)) {
            Ok(Ok(())) => {
                let mut handle_opt = Some(handle);
                Ok(CaptureGuard::new(Box::new(move || {
                    let _ = pw_tx.send(StopCapture);
                    if let Some(h) = handle_opt.take() {
                        let _ = h.join();
                    }
                })))
            }
            Ok(Err(msg)) => {
                let _ = pw_tx.send(StopCapture);
                let _ = handle.join();
                Err(AudioError::Stream(msg))
            }
            Err(_) => {
                let _ = pw_tx.send(StopCapture);
                let _ = handle.join();
                Err(AudioError::Stream(
                    "timed out waiting for PipeWire capture stream".to_string(),
                ))
            }
        }
    }
}

fn run_pipewire_capture_loop(
    pcm_tx: mpsc::Sender<Vec<i16>>,
    pw_rx: pw::channel::Receiver<StopCapture>,
    startup_tx: std_mpsc::SyncSender<Result<(), String>>,
    node: String,
) {
    pw::init();

    let mainloop = match pw::main_loop::MainLoopRc::new(None) {
        Ok(m) => m,
        Err(e) => {
            let _ = startup_tx.send(Err(format!("MainLoop::new failed: {e}")));
            return;
        }
    };
    let context = match pw::context::ContextRc::new(&mainloop, None) {
        Ok(c) => c,
        Err(e) => {
            let _ = startup_tx.send(Err(format!("Context::new failed: {e}")));
            return;
        }
    };
    let core = match context.connect_rc(None) {
        Ok(c) => c,
        Err(e) => {
            let _ = startup_tx.send(Err(format!("Core connect failed: {e}")));
            return;
        }
    };

    let _quit_receiver = pw_rx.attach(mainloop.loop_(), {
        let mainloop = mainloop.clone();
        move |_| {
            mainloop.quit();
        }
    });

    let mut props = pw::properties::properties! {
        *pw::keys::MEDIA_TYPE => "Audio",
        *pw::keys::MEDIA_CATEGORY => "Capture",
        *pw::keys::MEDIA_ROLE => "Communication",
        *pw::keys::APP_NAME => "Inkwisp",
        *pw::keys::NODE_NAME => "inkwisp-capture",
        *pw::keys::NODE_LATENCY => "320/16000",
    };
    if !node.is_empty() {
        props.insert("target.object", node);
        props.insert("node.dont-fallback", "true");
    }

    let stream = match StreamBox::new(&core, "inkwisp-capture", props) {
        Ok(s) => s,
        Err(e) => {
            let _ = startup_tx.send(Err(format!("StreamBox::new failed: {e}")));
            return;
        }
    };

    let user_data = StreamUserData {
        format: AudioInfoRaw::new(),
        pcm_tx: Some(pcm_tx),
    };

    let _listener = match stream
        .add_local_listener_with_user_data(user_data)
        .param_changed(|_, data, id, param| {
            let Some(param) = param else {
                return;
            };
            if id != ParamType::Format.as_raw() {
                return;
            }
            if data.format.parse(param).is_ok() {
                debug!(
                    format = ?data.format.format(),
                    rate = data.format.rate(),
                    channels = data.format.channels(),
                    "PipeWire capture format negotiated"
                );
            }
        })
        .process(|stream, data| {
            let Some(mut buffer) = stream.dequeue_buffer() else {
                return;
            };
            let datas = buffer.datas_mut();
            if datas.is_empty() {
                return;
            }
            let d = &mut datas[0];
            let chunk_size = d.chunk().size() as usize;
            let chunk_offset = d.chunk().offset() as usize;
            let Some(raw) = d.data() else {
                return;
            };
            if chunk_size == 0 || chunk_offset >= raw.len() {
                return;
            }
            let end = chunk_offset.saturating_add(chunk_size).min(raw.len());
            let bytes = &raw[chunk_offset..end];

            let rate = if data.format.rate() > 0 {
                data.format.rate()
            } else {
                TARGET_SAMPLE_RATE
            };
            let channels = data.format.channels().max(1) as usize;

            let samples_16k = match data.format.format() {
                AudioFormat::F32LE => {
                    let mut raw_f32 = Vec::with_capacity(bytes.len() / 4);
                    for quad in bytes.chunks_exact(4) {
                        raw_f32.push(f32::from_le_bytes([quad[0], quad[1], quad[2], quad[3]]));
                    }
                    resample_f32_to_16k_mono_i16(&raw_f32, channels, rate)
                }
                _ => {
                    // Fallback assume S16LE as requested.
                    let mut raw_i16 = Vec::with_capacity(bytes.len() / 2);
                    for pair in bytes.chunks_exact(2) {
                        raw_i16.push(i16::from_le_bytes([pair[0], pair[1]]));
                    }
                    if channels == 1 && rate == TARGET_SAMPLE_RATE {
                        raw_i16
                    } else {
                        resample_i16_to_16k_mono_i16(&raw_i16, channels, rate)
                    }
                }
            };

            if !samples_16k.is_empty() {
                if let Some(ref tx) = data.pcm_tx {
                    // Non-blocking try_send keeps PipeWire RT callback wait-free.
                    if tx.try_send(samples_16k).is_err() {
                        warn!("audio channel full; dropped one capture buffer");
                    }
                }
            }
        })
        .register()
    {
        Ok(l) => l,
        Err(e) => {
            let _ = startup_tx.send(Err(format!("stream listener register failed: {e}")));
            return;
        }
    };

    // Serialize SPA EnumFormat POD requesting 16 kHz mono S16LE.
    let mut audio_info = AudioInfoRaw::new();
    audio_info.set_format(AudioFormat::S16LE);
    audio_info.set_rate(TARGET_SAMPLE_RATE);
    audio_info.set_channels(1);

    let obj = pw::spa::pod::Object {
        type_: SpaTypes::ObjectParamFormat.as_raw(),
        id: ParamType::EnumFormat.as_raw(),
        properties: vec![
            Property {
                key: pw::spa::param::format::FormatProperties::MediaType.as_raw(),
                flags: PropertyFlags::empty(),
                value: Value::Id(Id(pw::spa::param::format::MediaType::Audio.as_raw())),
            },
            Property {
                key: pw::spa::param::format::FormatProperties::MediaSubtype.as_raw(),
                flags: PropertyFlags::empty(),
                value: Value::Id(Id(pw::spa::param::format::MediaSubtype::Raw.as_raw())),
            },
            Property {
                key: pw::spa::param::format::FormatProperties::AudioFormat.as_raw(),
                flags: PropertyFlags::empty(),
                value: Value::Id(Id(AudioFormat::S16LE.as_raw())),
            },
            Property {
                key: pw::spa::param::format::FormatProperties::AudioRate.as_raw(),
                flags: PropertyFlags::empty(),
                value: Value::Int(TARGET_SAMPLE_RATE as i32),
            },
            Property {
                key: pw::spa::param::format::FormatProperties::AudioChannels.as_raw(),
                flags: PropertyFlags::empty(),
                value: Value::Int(1),
            },
        ],
    };

    let pod_bytes: Vec<u8> = match pw::spa::pod::serialize::PodSerializer::serialize(
        Cursor::new(Vec::new()),
        &Value::Object(obj),
    ) {
        Ok((cursor, _)) => cursor.into_inner(),
        Err(e) => {
            let _ = startup_tx.send(Err(format!("PodSerializer failed: {e:?}")));
            return;
        }
    };

    let Some(pod) = Pod::from_bytes(&pod_bytes) else {
        let _ = startup_tx.send(Err("Pod::from_bytes failed".to_string()));
        return;
    };

    let mut params = [pod];
    if let Err(e) = stream.connect(
        Direction::Input,
        None,
        StreamFlags::AUTOCONNECT | StreamFlags::MAP_BUFFERS | StreamFlags::RT_PROCESS,
        &mut params,
    ) {
        let _ = startup_tx.send(Err(format!("stream.connect failed: {e}")));
        return;
    }

    let _ = startup_tx.send(Ok(()));
    debug!("PipeWire capture loop running");
    mainloop.run();
    debug!("PipeWire capture loop stopped; stream released");
}

/// Strictly read-only PipeWire server connectivity probe (NEVER creates an audio stream or opens a mic).
pub fn probe_pipewire_server() -> Result<(), String> {
    let (tx, rx) = std_mpsc::sync_channel(1);
    let handle = thread::spawn(move || {
        pw::init();
        let res = pw::main_loop::MainLoopRc::new(None)
            .map_err(|e| format!("MainLoop error: {e}"))
            .and_then(|ml| {
                pw::context::ContextRc::new(&ml, None)
                    .map_err(|e| format!("Context error: {e}"))
                    .and_then(|ctx| {
                        ctx.connect_rc(None)
                            .map(|_core| ())
                            .map_err(|e| format!("PipeWire core connect failed: {e}"))
                    })
            });
        let _ = tx.send(res);
    });
    let res = rx
        .recv_timeout(Duration::from_secs(2))
        .unwrap_or_else(|_| Err("PipeWire probe timed out".to_string()));
    let _ = handle.join();
    res
}
