//! One short sample, multiple local workers, no daemon configuration change.
//! Reference text travels over stdin, never in argv. Nothing reaches delivery.
use crate::audio::{AudioCaptureBackend, PipeWireCaptureBackend};
use crate::config::Config;
use crate::dsp::{
    classify_pcm16, read_wav_to_16k_mono_i16, AudioClassification, TARGET_SAMPLE_RATE,
};
use crate::engine::EngineManager;
use crate::models::{by_id, Pack};
use crate::privacy::{sanitize_transcript, SensitivePcm16, SensitiveText};
use crate::screensaver::ScreenLockGuard;
use serde_json::{json, Value};
use std::io::{self, Read};
use std::path::PathBuf;
use std::sync::{atomic::AtomicBool, Arc};
use std::time::{Duration, Instant};
use tokio::sync::mpsc;
use unicode_segmentation::UnicodeSegmentation;
use zeroize::{Zeroize, Zeroizing};

#[derive(Debug, clap::Args)]
pub struct Compare {
    /// Select one to three installed packs, repeating --model for each
    #[arg(long, required = true)]
    model: Vec<String>,
    /// Use the same explicit language on every worker
    #[arg(long)]
    language: Option<String>,
    /// Short existing WAV instead of opening the microphone (30 seconds max)
    #[arg(long, required_unless_present = "listen", conflicts_with = "listen")]
    wav: Option<PathBuf>,
    /// Explicitly capture a sample in RAM only (1 to 20 seconds)
    #[arg(long, value_parser = clap::value_parser!(u64).range(1..=20))]
    listen: Option<u64>,
    /// Optionally score words against a reference piped to stdin
    #[arg(long)]
    reference_stdin: bool,
}

async fn record(
    config: &Config,
    seconds: u64,
    lock: &ScreenLockGuard,
) -> Result<SensitivePcm16, String> {
    if lock.is_locked_now().await {
        return Err("Screen locked".into());
    }
    let (lock_tx, mut locked) = mpsc::channel(4);
    lock.spawn_watcher(lock_tx);
    let (tx, mut rx) = mpsc::channel(128);
    let mut stop = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::user_defined1())
        .map_err(|e| e.to_string())?;
    let mic = PipeWireCaptureBackend::new()
        .start_capture_from(tx, &config.audio.input_device)
        .map_err(|e| e.to_string())?;
    let limit = TARGET_SAMPLE_RATE as usize * seconds as usize;
    let mut pcm = SensitivePcm16::with_capacity(limit);
    let deadline = tokio::time::sleep(Duration::from_secs(seconds));
    tokio::pin!(deadline);
    // Loss of the desktop lock service is not permission to keep an open mic
    // indefinitely. Both elapsed time and the number of samples are bounded.
    let mut watch = true;
    while pcm.len() < limit {
        tokio::select! {
            _ = &mut deadline => break,
            _ = stop.recv() => break,
            state = locked.recv(), if watch => match state {
                Some(true) => return Err("Screen locked".into()),
                Some(false) => (),
                None => watch = false,
            },
            frame = rx.recv() => {
                let mut frame = frame.ok_or("Microphone disconnected")?;
                pcm.push_slice(&frame[..(limit - pcm.len()).min(frame.len())]);
                frame.zeroize();
            }
        }
    }
    mic.stop();
    Ok(pcm)
}

/// Local, transparent word edit distance, not the corpus Open-ASR normalizer.
fn errors(reference: &str, result: &str) -> (usize, usize) {
    let words: Vec<_> = reference.unicode_words().map(str::to_lowercase).collect();
    let mut row: Vec<_> = (0..=words.len()).collect();
    for token in result.unicode_words() {
        let word = token.to_lowercase();
        let mut diagonal = row[0];
        row[0] += 1;
        for (i, target) in words.iter().enumerate() {
            let above = row[i + 1];
            row[i + 1] = (diagonal + usize::from(*target != word)).min(above.min(row[i]) + 1);
            diagonal = above;
        }
    }
    (row[words.len()], words.len())
}

async fn measure(config: Config, pcm: &SensitivePcm16, reference: &str) -> Result<Value, String> {
    let engine = EngineManager::new(config.clone());
    let result = async {
        let info = engine.ensure_started().await.map_err(|e| e.to_string())?;
        let cancel = Arc::new(AtomicBool::new(false));
        let mut times = [0.0f64; 3];
        let mut original = SensitiveText::default();
        for i in 0..=times.len() {
            let start = Instant::now();
            let out = engine
                .transcribe_pcm(pcm, None, None, &cancel)
                .await
                .map_err(|e| e.to_string())?;
            let elapsed = start.elapsed().as_secs_f64() * 1000.0;
            if i == 0 {
                continue;
            } // first shape is a warmup, not a timed sample
            times[i - 1] = elapsed;
            original = sanitize_transcript(out.text.expose());
        }
        times.sort_by(f64::total_cmp);
        let final_text = config.words.apply(original.clone());
        let (raw_errors, count) = errors(reference, original.expose());
        let (errors, _) = errors(reference, final_text.expose());
        Ok(json!({
            "provider":info.provider, "load_ms":info.cold_start_ms,
            "warm_ms":times[1],"rss_kb":engine.engine_rss_kb().await,
            "original":original.expose(),"corrected":final_text.expose(),
            "reference_words":count,"raw_errors":(count>0).then_some(raw_errors),
            "errors":(count>0).then_some(errors),
        }))
    }
    .await;
    engine.shutdown().await;
    result
}

fn prepare(cfg: &Config, pack: Pack, language: &str) -> Result<Config, String> {
    if !pack.ready_on_disk() {
        return Err(format!("Download {} first", pack.id));
    }
    let preferred = cfg.engine.device.as_str();
    let device = if pack.backend == cfg.engine.backend && pack.devices.contains(&preferred) {
        preferred
    } else {
        pack.devices[0]
    };
    let mut selected = pack.configured(cfg, language, device)?;
    // Compare equivalent clean outputs even when the live engine uses verbatim.
    selected.engine.mode = "clean".into();
    Ok(selected)
}

impl Compare {
    pub async fn run(&self, cfg: &Config) -> Result<Value, String> {
        if self.model.len() > 3 {
            return Err("Select at most three packs".into());
        }
        let language = self.language.as_deref().unwrap_or(&cfg.engine.language);
        let candidates = self
            .model
            .iter()
            .map(|id| prepare(cfg, by_id(cfg, id)?, language))
            .collect::<Result<Vec<_>, _>>()?;
        let mut reference = Zeroizing::new(String::new());
        if self.reference_stdin {
            io::stdin()
                .take(16385)
                .read_to_string(&mut reference)
                .map_err(|e| e.to_string())?;
            if reference.len() > 16384 || reference.unicode_words().count() > 500 {
                return Err("Use a shorter reference".into());
            }
        }
        let guard = ScreenLockGuard::new();
        let pcm = if let Some(wav) = &self.wav {
            let meta = wav.metadata().map_err(|e| e.to_string())?;
            if !meta.is_file() || meta.len() > 32 * 1024 * 1024 {
                return Err("Select a WAV up to 32 MiB".into());
            }
            let (samples, duration) = read_wav_to_16k_mono_i16(wav).map_err(|e| e.to_string())?;
            if duration > 30.0 {
                return Err("Use a sample of 30 seconds or less".into());
            }
            samples
        } else {
            record(
                cfg,
                self.listen.ok_or("Select a WAV or listen duration")?,
                &guard,
            )
            .await?
        };
        if !matches!(
            classify_pcm16(pcm.as_slice(), &cfg.audio),
            AudioClassification::Speech { .. }
        ) {
            return Err("No speech detected. Check the microphone or try speaking closer.".into());
        }
        let mut rows = vec![];
        for (id, candidate) in self.model.iter().zip(candidates) {
            let mut row = measure(candidate, &pcm, &reference)
                .await
                .unwrap_or_else(|e| json!({"error":e}));
            row["id"] = json!(id);
            rows.push(row);
        }
        if self.wav.is_none() && guard.is_locked_now().await {
            return Err("Screen locked".into());
        }
        Ok(json!({"audio_ms":pcm.len()/16,"language":language,"models":rows}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn word_score_counts_inserts_deletes_and_substitutions() {
        assert_eq!(errors("Use Inkwisp.", "use ink wisp"), (2, 2));
        assert_eq!(errors("Use Inkwisp.", "use Inkwisp"), (0, 2));
        assert_eq!(errors("హైదరాబాద్ మంచి నగరం", "హైదరాబాద్ నగరం"), (1, 3));
        assert_eq!(errors("Hi there", ""), (2, 2));
    }
}
