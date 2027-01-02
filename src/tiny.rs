//! Persistent TinyASR worker. No paths from PCM requests, no network, no
//! audio files. A separate reader can still acknowledge cancel during decode.
use crate::{config::Config, models::tiny_for};
use flate2::read::GzDecoder;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    fs::File,
    io::{self, BufRead, Read, Write},
    path::{Path, PathBuf},
    process::ExitCode,
    sync::{
        atomic::{AtomicU64, Ordering},
        mpsc, Arc,
    },
    time::Instant,
};
use tinyasr::{Files, Models, Transcription};
use zeroize::{Zeroize, Zeroizing};

#[derive(Debug, clap::Args)]
pub struct Worker {
    #[arg(long, default_value = "en")]
    language: String,
    #[arg(long, default_value = "clean")]
    mode: String,
    #[arg(long, default_value = "cpu")]
    device: String,
    #[arg(long, default_value = "int4")]
    quantization: String,
    #[arg(long)]
    models_dir: Option<PathBuf>,
    #[arg(long)]
    threads: Option<usize>,
    #[arg(long, default_value_t = 4)]
    beam: usize,
}

fn unpack(path: &Path) -> Result<Vec<u8>, String> {
    let file = File::open(path).map_err(|e| e.to_string())?;
    let mut bytes = Vec::new();
    GzDecoder::new(file)
        .take(160 * 1024 * 1024)
        .read_to_end(&mut bytes)
        .map_err(|e| format!("Could not decompress model: {e}"))?;
    Ok(bytes)
}

impl Worker {
    fn load(&self) -> Result<(Models, String, usize), String> {
        if self.device != "cpu" || self.quantization != "int4" || self.mode != "clean" {
            return Err("TinyASR uses CPU, int4 and clean mode".into());
        }
        if !(1..=8).contains(&self.beam) || self.threads.is_some_and(|n| !(1..=64).contains(&n)) {
            return Err("Use beam 1 to 8 and 1 to 64 CPU threads".into());
        }
        let mut config = Config::default();
        config.engine.models_dir = self
            .models_dir
            .as_ref()
            .map(|p| p.to_string_lossy().into_owned());
        let pack = tiny_for(&config, &self.language)?;
        pack.verify()?;
        let asr = unpack(&pack.directory.join(&pack.files[0].filename))?;
        let vad = unpack(&pack.directory.join(&pack.files[1].filename))?;
        let mut models = Models::load(Files {
            asr: &asr,
            vad: &vad,
        })?;
        let threads = self
            .threads
            .unwrap_or_else(|| std::thread::available_parallelism().map_or(1, |n| n.get().min(4)));
        models.set_threads(threads);
        Transcription::new(&models, &self.language, self.beam)?;
        Ok((models, pack.id, threads))
    }
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct Command {
    id: u64,
    op: String,
    target_id: u64,
    language: Option<String>,
    mode: Option<String>,
    pcm_bytes: usize,
    sample_rate: u32,
    channels: u8,
    format: String,
}

type Frame = (Command, Zeroizing<Vec<u8>>);

fn read_frame(input: &mut impl BufRead) -> io::Result<Option<Frame>> {
    let mut line = String::new();
    if input.take(65537).read_line(&mut line)? == 0 {
        return Ok(None);
    }
    if line.len() > 65536 || !line.ends_with('\n') {
        return Err(io::Error::other("invalid worker header"));
    }
    let cmd: Command = serde_json::from_str(&line)?;
    if cmd.pcm_bytes > 64_000_000 {
        return Err(io::Error::other("worker frame exceeds limit"));
    }
    let mut data = Zeroizing::new(vec![0; cmd.pcm_bytes]);
    input.read_exact(&mut data)?;
    Ok(Some((cmd, data)))
}

fn emit(reply: Value) -> io::Result<()> {
    let mut out = io::stdout().lock();
    serde_json::to_writer(&mut out, &reply)?;
    out.write_all(b"\n")?;
    out.flush()
}

// The daemon serializes inference and uses increasing ids. It also enforces
// a hard timeout if an individual native kernel cannot stop in time.
fn reader(tx: mpsc::SyncSender<Frame>, cancelled: Arc<AtomicU64>) -> io::Result<()> {
    let mut input = io::stdin().lock();
    while let Some((cmd, data)) = read_frame(&mut input)? {
        if cmd.op == "cancel" {
            cancelled.store(cmd.target_id, Ordering::Release);
            emit(json!({"id":cmd.id,"ok":true,"cancelled_id":cmd.target_id}))?;
        } else if tx.send((cmd, data)).is_err() {
            break;
        }
    }
    Ok(())
}

fn decode(
    opts: &Worker,
    models: &Models,
    cmd: &Command,
    data: &[u8],
    cancelled: &AtomicU64,
) -> Result<Value, String> {
    if cmd.sample_rate != 16000 || cmd.channels != 1 || cmd.format != "s16le" || data.len() % 2 != 0
    {
        return Err("Expected 16 kHz mono s16le".into());
    }
    if cmd.mode.as_deref().is_some_and(|m| m != "clean") {
        return Err("TinyASR has no verbatim mode".into());
    }
    let start = Instant::now();
    let lang = cmd.language.as_deref().unwrap_or(&opts.language);
    let mut decoder = Transcription::new(models, lang, opts.beam)?;
    let mut text = Zeroizing::new(String::new());
    let mut samples = Zeroizing::new([0f32; 4096]);
    for frame in data.chunks(8192) {
        if cancelled.load(Ordering::Acquire) == cmd.id {
            return Err("cancelled".into());
        }
        for (sample, pair) in samples.iter_mut().zip(frame.chunks_exact(2)) {
            *sample = i16::from_le_bytes([pair[0], pair[1]]) as f32 / 32768.0;
        }
        decoder.push(&samples[..frame.len() / 2]);
        if !drain(&mut decoder, &mut text, cmd.id, cancelled) {
            return Err("cancelled".into());
        }
    }
    decoder.finish();
    if !drain(&mut decoder, &mut text, cmd.id, cancelled) {
        return Err("cancelled".into());
    }
    Ok(json!({
        "id":cmd.id,"ok":true,"text":text.as_str(),"language":lang,"mode":"clean",
        "infer_ms":start.elapsed().as_secs_f64()*1000.0,
        "audio_s":data.len() as f64/32000.0,"chunks":1
    }))
}

fn drain(
    decoder: &mut Transcription<'_>,
    text: &mut String,
    id: u64,
    cancelled: &AtomicU64,
) -> bool {
    for words in decoder.by_ref() {
        if cancelled.load(Ordering::Acquire) == id {
            return false;
        }
        for mut word in words {
            if !text.is_empty() && !word.join {
                text.push(' ');
            }
            text.push_str(&word.text);
            word.text.zeroize();
        }
    }
    cancelled.load(Ordering::Acquire) != id
}

pub fn serve(opts: Worker) -> ExitCode {
    let start = Instant::now();
    let (models, name, threads) = match opts.load() {
        Ok(m) => m,
        Err(msg) => {
            let _ = emit(json!({"event":"error","protocol_version":1,"ok":false,"error":msg}));
            return ExitCode::FAILURE;
        }
    };
    let caps = json!({"sample_rate":16000,"channels":1,"pcm_formats":["s16le"],
        "languages":models.langs(),"modes":["clean"],"auto_language":false});
    let provider = format!("TinyASR CPU · {threads} threads · beam {}", opts.beam);
    if emit(
        json!({"event":"ready","ok":true,"protocol_version":1,"backend":"tinyasr",
        "model_id":name,"device":"cpu","provider":provider,"quantization":"int4",
        "load_ms":start.elapsed().as_secs_f64()*1000.0,"capabilities":caps}),
    )
    .is_err()
    {
        return ExitCode::FAILURE;
    }
    let (tx, rx) = mpsc::sync_channel(1);
    let cancelled = Arc::new(AtomicU64::new(0));
    let signal = cancelled.clone();
    std::thread::spawn(move || reader(tx, signal));
    for (cmd, data) in rx {
        let id = cmd.id;
        let reply = match cmd.op.as_str() {
            "shutdown" | "unload" => {
                let _ = emit(json!({"id":id,"ok":true,"ready":false}));
                break; // release the full process; supervisor starts a fresh one on demand
            }
            "capabilities" | "health" => {
                json!({"id":id,"ok":true,"ready":true,"model_id":name,"capabilities":caps})
            }
            "transcribe_pcm" => decode(&opts, &models, &cmd, &data, &cancelled).unwrap_or_else(
                |e| json!({"id":id,"ok":false,"cancelled":e=="cancelled","error":e}),
            ),
            _ => json!({"id":id,"ok":false,"error":"Unsupported operation"}),
        };
        if emit(reply).is_err() {
            break;
        }
    }
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reads_only_declared_bytes_and_rejects_bad_frames() {
        let mut input = &b"{\"id\":1,\"pcm_bytes\":2}\n\0\n{\"id\":2}\n"[..];
        assert_eq!(&read_frame(&mut input).unwrap().unwrap().1[..], &[0, 10]);
        assert_eq!(read_frame(&mut input).unwrap().unwrap().0.id, 2);
        assert!(read_frame(&mut &b"{\"pcm_bytes\":4}\nxx"[..]).is_err());
        assert!(read_frame(&mut &b"{\"pcm_bytes\":65000000}\n"[..]).is_err());
        assert!(read_frame(&mut &[32u8; 65537][..]).is_err());
    }
}
