//! Pure-Rust DSP for Inkwisp:
//! - 256-point Hann-windowed radix-2 FFT spectrum analyzer (~40 Hz dock telemetry)
//! - 16 kHz mono s16le resampler & RIFF/WAV decoder (PCM16 + IEEE float32)
//! - Digital-silence vs ambient-noise vs speech classification
//! - Pause-aware incremental long-speech chunker (constant stop-to-paste latency)

use crate::config::AudioConfig;
use crate::privacy::SensitivePcm16;
use std::f32::consts::PI;
use std::fs;
use std::path::Path;
use thiserror::Error;
use zeroize::Zeroize;

pub const TARGET_SAMPLE_RATE: u32 = 16_000;
const FFT_SIZE: usize = 256;
const HOP_SAMPLES_20MS: usize = 320; // 20 ms at 16 kHz

#[derive(Debug, Error)]
pub enum DspError {
    #[error("failed to read WAV file {path}: {source}")]
    Io {
        path: String,
        source: std::io::Error,
    },
    #[error("invalid WAV format: {0}")]
    InvalidWav(String),
}

// ============================================================================
// Live FFT Spectrum Analyzer (for GNOME Dock Halftone Waveform)
// ============================================================================

#[derive(Debug, Clone)]
pub struct AudioFrameTelemetry {
    pub bins: Vec<f32>,
    pub rms: f32,
    pub energy: f32,
    pub speaking: bool,
}

/// Zero-allocation-per-frame Hann-windowed 256-pt radix-2 FFT spectrum analyzer.
pub struct SpectrumAnalyzer {
    num_bins: usize,
    hann: [f32; FFT_SIZE],
    ring: [f32; FFT_SIZE],
    ring_pos: usize,
    re: [f32; FFT_SIZE],
    im: [f32; FFT_SIZE],
    smoothed_bins: Vec<f32>,
    smoothed_energy: f32,
    speech_threshold: f32,
    band_ranges: Vec<(usize, usize)>,
}

impl SpectrumAnalyzer {
    pub fn new(num_bins: usize, speech_threshold: f32) -> Self {
        let num_bins = num_bins.clamp(8, 32);
        let mut hann = [0.0f32; FFT_SIZE];
        for (i, w) in hann.iter_mut().enumerate() {
            *w = 0.5 * (1.0 - (2.0 * PI * i as f32 / (FFT_SIZE - 1) as f32).cos());
        }

        // Map bins 1..=104 (~62.5 Hz .. ~6500 Hz at 16 kHz) onto `num_bins` perceptual bands.
        let min_bin = 1.0f32;
        let max_bin = 104.0f32;
        let mut band_ranges = Vec::with_capacity(num_bins);
        for b in 0..num_bins {
            let t0 = b as f32 / num_bins as f32;
            let t1 = (b + 1) as f32 / num_bins as f32;
            // Mild exponential curve gives richer resolution to vocal fundamentals (100-1500 Hz).
            let lo = (min_bin * (max_bin / min_bin).powf(t0)).floor() as usize;
            let hi = (min_bin * (max_bin / min_bin).powf(t1)).ceil() as usize;
            let lo = lo.clamp(1, FFT_SIZE / 2 - 1);
            let hi = hi.max(lo + 1).clamp(lo + 1, FFT_SIZE / 2);
            band_ranges.push((lo, hi));
        }

        Self {
            num_bins,
            hann,
            ring: [0.0; FFT_SIZE],
            ring_pos: 0,
            re: [0.0; FFT_SIZE],
            im: [0.0; FFT_SIZE],
            smoothed_bins: vec![0.0; num_bins],
            smoothed_energy: 0.0,
            speech_threshold,
            band_ranges,
        }
    }

    pub fn num_bins(&self) -> usize {
        self.num_bins
    }

    /// Keep just the rolling window between display ticks. No FFT or bin allocation.
    pub fn push_samples(&mut self, samples: &[i16]) {
        for &s in &samples[samples.len().saturating_sub(FFT_SIZE)..] {
            self.ring[self.ring_pos] = s as f32 / 32768.0;
            self.ring_pos = (self.ring_pos + 1) % FFT_SIZE;
        }
    }

    /// Feed new 16 kHz mono s16le samples and compute normalized spectrum telemetry.
    pub fn push_and_analyze(&mut self, samples: &[i16]) -> AudioFrameTelemetry {
        self.push_samples(samples);
        let rms = frame_rms(samples, &mut false);

        // Copy ring in chronological order with Hann window applied.
        for i in 0..FFT_SIZE {
            let idx = (self.ring_pos + i) % FFT_SIZE;
            self.re[i] = self.ring[idx] * self.hann[i];
            self.im[i] = 0.0;
        }

        fft_radix2_in_place(&mut self.re, &mut self.im);

        let scale = 2.0 / FFT_SIZE as f32;
        let mut out_bins = Vec::with_capacity(self.num_bins);
        for (i, &(lo, hi)) in self.band_ranges.iter().enumerate() {
            let mut peak = 0.0f32;
            for k in lo..hi {
                let mag = (self.re[k] * self.re[k] + self.im[k] * self.im[k]).sqrt() * scale;
                if mag > peak {
                    peak = mag;
                }
            }
            // Convert magnitude to perceptual dBFS mapped [-58 dB, -8 dB] -> [0.0, 1.0].
            let db = 20.0 * (peak + 1e-6).log10();
            let norm = ((db + 58.0) / 50.0).clamp(0.0, 1.0);
            // Fast attack, smooth decay for tactile dock animation.
            let prev = self.smoothed_bins[i];
            let alpha = if norm > prev { 0.65 } else { 0.28 };
            let val = prev + alpha * (norm - prev);
            self.smoothed_bins[i] = val;
            out_bins.push((val * 1000.0).round() / 1000.0);
        }

        // Perceptual energy scalar from RMS dBFS [-54 dB, -10 dB] -> [0.0, 1.0].
        let rms_db = 20.0 * (rms + 1e-6).log10();
        let energy_raw = ((rms_db + 54.0) / 44.0).clamp(0.0, 1.0);
        let e_alpha = if energy_raw > self.smoothed_energy {
            0.55
        } else {
            0.25
        };
        self.smoothed_energy += e_alpha * (energy_raw - self.smoothed_energy);

        let speaking = rms >= self.speech_threshold;

        AudioFrameTelemetry {
            bins: out_bins,
            rms: (rms * 10000.0).round() / 10000.0,
            energy: (self.smoothed_energy * 1000.0).round() / 1000.0,
            speaking,
        }
    }
}

/// Standard iterative Cooley-Tukey radix-2 DIT FFT (N must be power of two).
fn fft_radix2_in_place(re: &mut [f32], im: &mut [f32]) {
    let n = re.len();
    debug_assert!(n.is_power_of_two() && im.len() == n);

    // Bit-reversal permutation.
    let mut j = 0usize;
    for i in 1..n {
        let mut bit = n >> 1;
        while j & bit != 0 {
            j ^= bit;
            bit >>= 1;
        }
        j ^= bit;
        if i < j {
            re.swap(i, j);
            im.swap(i, j);
        }
    }

    let mut len = 2usize;
    while len <= n {
        let half = len >> 1;
        let ang = -2.0 * PI / len as f32;
        let wlen_re = ang.cos();
        let wlen_im = ang.sin();

        let mut i = 0;
        while i < n {
            let mut w_re = 1.0f32;
            let mut w_im = 0.0f32;
            for k in 0..half {
                let u_re = re[i + k];
                let u_im = im[i + k];
                let v_re = re[i + k + half] * w_re - im[i + k + half] * w_im;
                let v_im = re[i + k + half] * w_im + im[i + k + half] * w_re;
                re[i + k] = u_re + v_re;
                im[i + k] = u_im + v_im;
                re[i + k + half] = u_re - v_re;
                im[i + k + half] = u_im - v_im;

                let next_w_re = w_re * wlen_re - w_im * wlen_im;
                let next_w_im = w_re * wlen_im + w_im * wlen_re;
                w_re = next_w_re;
                w_im = next_w_im;
            }
            i += len;
        }
        len <<= 1;
    }
}

// ============================================================================
// Silence Classification & Pause-Aware Long-Speech Chunker
// ============================================================================

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum AudioClassification {
    /// All samples are exact zero (e.g., hardware/software muted microphone).
    DigitalSilence,
    /// Non-zero ambient floor, but insufficient speech energy/duration.
    AmbientOnly,
    /// Active speech detected; safe to transcribe.
    Speech { speech_ms: u64, peak_rms: f32 },
}

pub fn classify_pcm16(samples: &[i16], cfg: &AudioConfig) -> AudioClassification {
    if samples.is_empty() {
        return AudioClassification::DigitalSilence;
    }

    let mut any_nonzero = false;
    let mut speech_frames = 0u64;
    let mut peak_rms = 0.0f32;

    for frame in samples.chunks(HOP_SAMPLES_20MS) {
        let mut sum_sq = 0.0f64;
        for &s in frame {
            if s != 0 {
                any_nonzero = true;
            }
            let f = s as f64 / 32768.0;
            sum_sq += f * f;
        }
        let rms = (sum_sq / frame.len() as f64).sqrt() as f32;
        if rms > peak_rms {
            peak_rms = rms;
        }
        if rms >= cfg.speech_rms_threshold {
            speech_frames += 1;
        }
    }

    if !any_nonzero {
        return AudioClassification::DigitalSilence;
    }

    let speech_ms = speech_frames * 20;
    if peak_rms < cfg.silence_rms_threshold || speech_ms < cfg.min_speech_ms {
        AudioClassification::AmbientOnly
    } else {
        AudioClassification::Speech {
            speech_ms,
            peak_rms,
        }
    }
}

/// Incremental pause-aware speech chunker for live and offline long utterances.
///
/// Short utterances (< `chunk_min_speech_s`) remain a single contiguous segment
/// emitted on `finish()`. Long utterances emit completed segments at natural
/// pause boundaries (or lowest-energy frame near `chunk_max_s`) while recording
/// continues so ASR runs concurrently with speech.
pub struct SpeechChunker {
    cfg: AudioConfig,
    current: SensitivePcm16,
    total_samples: usize,
    max_total_samples: usize,
    trailing_pause_ms: u64,
    current_speech_ms: u64,
    any_nonzero: bool,
    hit_cap: bool,
    // Only the incomplete 20 ms hop survives a push, never a whole WAV.
    hop_buf: [i16; HOP_SAMPLES_20MS],
    pending: usize,
}

impl Drop for SpeechChunker {
    fn drop(&mut self) {
        self.hop_buf.zeroize();
    }
}

impl SpeechChunker {
    pub fn new(cfg: AudioConfig) -> Self {
        let max_total_samples = (cfg.max_recording_s as usize)
            .saturating_mul(TARGET_SAMPLE_RATE as usize)
            .max(TARGET_SAMPLE_RATE as usize * 10);
        Self {
            cfg,
            current: SensitivePcm16::with_capacity(TARGET_SAMPLE_RATE as usize * 8),
            total_samples: 0,
            max_total_samples,
            trailing_pause_ms: 0,
            current_speech_ms: 0,
            any_nonzero: false,
            hit_cap: false,
            hop_buf: [0; HOP_SAMPLES_20MS],
            pending: 0,
        }
    }

    pub fn total_duration_s(&self) -> f64 {
        self.total_samples as f64 / TARGET_SAMPLE_RATE as f64
    }

    pub fn hit_memory_cap(&self) -> bool {
        self.hit_cap
    }

    /// Push incoming 16 kHz mono s16le samples. Returns zero or more completed
    /// segments ready for immediate asynchronous ASR dispatch.
    pub fn push(&mut self, samples: &[i16]) -> Vec<SensitivePcm16> {
        let mut ready = Vec::new();
        if self.hit_cap || samples.is_empty() {
            return ready;
        }

        let remaining = self.max_total_samples.saturating_sub(self.total_samples);
        let take = samples.len().min(remaining);
        if take < samples.len() {
            self.hit_cap = true;
        }
        let mut slice = &samples[..take];
        self.total_samples += slice.len();

        let min_samples = (self.cfg.chunk_min_speech_s * TARGET_SAMPLE_RATE as f32) as usize;
        let target_samples = (self.cfg.chunk_target_s * TARGET_SAMPLE_RATE as f32) as usize;
        let max_samples = (self.cfg.chunk_max_s * TARGET_SAMPLE_RATE as f32) as usize;

        while !slice.is_empty() {
            let frame = if self.pending == 0 && slice.len() >= HOP_SAMPLES_20MS {
                let (frame, rest) = slice.split_at(HOP_SAMPLES_20MS);
                slice = rest;
                frame
            } else {
                let n = (HOP_SAMPLES_20MS - self.pending).min(slice.len());
                self.hop_buf[self.pending..self.pending + n].copy_from_slice(&slice[..n]);
                self.pending += n;
                slice = &slice[n..];
                if self.pending < HOP_SAMPLES_20MS {
                    break;
                }
                self.pending = 0;
                self.hop_buf.as_slice()
            };
            let rms = frame_rms(frame, &mut self.any_nonzero);
            self.current.push_slice(frame);

            if rms >= self.cfg.speech_rms_threshold {
                self.current_speech_ms += 20;
                self.trailing_pause_ms = 0;
            } else if rms < self.cfg.silence_rms_threshold * 1.6 {
                self.trailing_pause_ms += 20;
            }

            let cur_len = self.current.len();

            // Natural pause split after sufficient speech.
            let pause_ready = cur_len >= min_samples
                && self.current_speech_ms >= self.cfg.min_speech_ms
                && (self.trailing_pause_ms >= self.cfg.chunk_pause_ms
                    || (cur_len >= target_samples && self.trailing_pause_ms >= 160));

            if pause_ready {
                let mut seg = std::mem::replace(
                    &mut self.current,
                    SensitivePcm16::with_capacity(TARGET_SAMPLE_RATE as usize * 8),
                );
                if matches!(
                    classify_pcm16(seg.as_slice(), &self.cfg),
                    AudioClassification::Speech { .. }
                ) {
                    ready.push(seg);
                } else {
                    seg.clear_and_zeroize();
                }
                self.trailing_pause_ms = 0;
                self.current_speech_ms = 0;
            } else if cur_len >= max_samples {
                // Continuous speech with no long pause: split at minimum-energy 40 ms window
                // within the trailing 3 seconds so we avoid cutting mid-phoneme.
                let split_idx = find_lowest_energy_split(self.current.as_slice());
                let (head, tail) = {
                    let s = self.current.as_slice();
                    (s[..split_idx].to_vec(), s[split_idx..].to_vec())
                };
                self.current.clear_and_zeroize();
                self.current = SensitivePcm16::new(tail);
                self.trailing_pause_ms = 0;
                self.current_speech_ms = 0;

                let mut seg = SensitivePcm16::new(head);
                if matches!(
                    classify_pcm16(seg.as_slice(), &self.cfg),
                    AudioClassification::Speech { .. }
                ) {
                    ready.push(seg);
                } else {
                    seg.clear_and_zeroize();
                }
            }
        }

        ready
    }

    /// Flush the remaining tail buffer on recording stop.
    /// Returns `(optional_final_segment, overall_digital_silence)`.
    pub fn finish(&mut self) -> (Option<SensitivePcm16>, bool) {
        if self.pending != 0 {
            let tail = &self.hop_buf[..self.pending];
            self.any_nonzero |= tail.iter().any(|&s| s != 0);
            self.current.push_slice(tail);
            self.pending = 0;
        }

        let digital_silence = !self.any_nonzero;
        let mut tail = std::mem::take(&mut self.current);
        self.trailing_pause_ms = 0;
        self.current_speech_ms = 0;

        if matches!(
            classify_pcm16(tail.as_slice(), &self.cfg),
            AudioClassification::Speech { .. }
        ) {
            (Some(tail), digital_silence)
        } else {
            tail.clear_and_zeroize();
            (None, digital_silence)
        }
    }
}

fn frame_rms(frame: &[i16], any_nonzero: &mut bool) -> f32 {
    if frame.is_empty() {
        return 0.0;
    }
    let mut sum_sq = 0.0f64;
    for &s in frame {
        if s != 0 {
            *any_nonzero = true;
        }
        let f = s as f64 / 32768.0;
        sum_sq += f * f;
    }
    (sum_sq / frame.len() as f64).sqrt() as f32
}

fn find_lowest_energy_split(samples: &[i16]) -> usize {
    let window = 640usize; // 40 ms at 16 kHz
    let search_back = (TARGET_SAMPLE_RATE as usize * 3).min(samples.len() / 2);
    if samples.len() <= window + search_back {
        return samples.len();
    }
    let start = samples.len() - search_back;
    let mut best_idx = samples.len() - window / 2;
    let mut best_energy = f64::MAX;

    let mut pos = start;
    while pos + window <= samples.len() {
        let mut e = 0.0f64;
        for &s in &samples[pos..pos + window] {
            let f = s as f64;
            e += f * f;
        }
        if e < best_energy {
            best_energy = e;
            best_idx = pos + window / 2;
        }
        pos += 160; // 10 ms step
    }
    best_idx
}

// ============================================================================
// Resampling & WAV File Loading (for `transcribe-file` & non-16kHz fallback)
// ============================================================================

/// Convert interleaved f32 samples at arbitrary channels & sample rate to 16 kHz mono s16le.
pub fn resample_f32_to_16k_mono_i16(
    interleaved: &[f32],
    channels: usize,
    src_rate: u32,
) -> Vec<i16> {
    if interleaved.is_empty() || channels == 0 || src_rate == 0 {
        return Vec::new();
    }

    let frames = interleaved.len() / channels;
    let mut mono = Vec::with_capacity(frames);
    for f in 0..frames {
        let mut sum = 0.0f32;
        let base = f * channels;
        for c in 0..channels {
            sum += interleaved[base + c];
        }
        mono.push((sum / channels as f32).clamp(-1.0, 1.0));
    }

    resample_mono_f32_to_16k_i16(&mono, src_rate)
}

/// Convert interleaved i16 samples at arbitrary channels & sample rate to 16 kHz mono s16le.
pub fn resample_i16_to_16k_mono_i16(
    interleaved: &[i16],
    channels: usize,
    src_rate: u32,
) -> Vec<i16> {
    if interleaved.is_empty() || channels == 0 || src_rate == 0 {
        return Vec::new();
    }

    if channels == 1 && src_rate == TARGET_SAMPLE_RATE {
        return interleaved.to_vec();
    }

    let frames = interleaved.len() / channels;
    let mut mono = Vec::with_capacity(frames);
    for f in 0..frames {
        let mut sum = 0.0f32;
        let base = f * channels;
        for c in 0..channels {
            sum += interleaved[base + c] as f32 / 32768.0;
        }
        mono.push((sum / channels as f32).clamp(-1.0, 1.0));
    }

    resample_mono_f32_to_16k_i16(&mono, src_rate)
}

fn resample_mono_f32_to_16k_i16(mono: &[f32], src_rate: u32) -> Vec<i16> {
    if mono.is_empty() {
        return Vec::new();
    }
    if src_rate == TARGET_SAMPLE_RATE {
        return mono.iter().map(|&x| f32_to_i16(x)).collect();
    }

    // Fast exact box-filter downsampling for clean integer multiples (e.g. 48 kHz -> 16 kHz = 3x).
    if src_rate > TARGET_SAMPLE_RATE && src_rate % TARGET_SAMPLE_RATE == 0 {
        let factor = (src_rate / TARGET_SAMPLE_RATE) as usize;
        let out_len = mono.len() / factor;
        let mut out = Vec::with_capacity(out_len);
        for chunk in mono.chunks_exact(factor) {
            let avg = chunk.iter().copied().sum::<f32>() / factor as f32;
            out.push(f32_to_i16(avg));
        }
        return out;
    }

    // General linear interpolation resampler.
    let ratio = src_rate as f64 / TARGET_SAMPLE_RATE as f64;
    let out_len = ((mono.len() as f64) / ratio).floor() as usize;
    let mut out = Vec::with_capacity(out_len);
    for i in 0..out_len {
        let pos = i as f64 * ratio;
        let idx = pos as usize;
        let frac = (pos - idx as f64) as f32;
        let s0 = mono[idx];
        let s1 = mono.get(idx + 1).copied().unwrap_or(s0);
        out.push(f32_to_i16(s0 + frac * (s1 - s0)));
    }
    out
}

#[inline]
fn f32_to_i16(x: f32) -> i16 {
    (x.clamp(-1.0, 1.0) * 32767.0).round() as i16
}

/// Read a RIFF/WAVE file (16-bit PCM or 32-bit IEEE float) into 16 kHz mono s16le.
pub fn read_wav_to_16k_mono_i16(path: &Path) -> Result<(SensitivePcm16, f64), DspError> {
    let bytes = fs::read(path).map_err(|source| DspError::Io {
        path: path.display().to_string(),
        source,
    })?;
    decode_wav_bytes(&bytes)
}

pub fn decode_wav_bytes(bytes: &[u8]) -> Result<(SensitivePcm16, f64), DspError> {
    if bytes.len() < 44 || &bytes[0..4] != b"RIFF" || &bytes[8..12] != b"WAVE" {
        return Err(DspError::InvalidWav(
            "missing RIFF/WAVE header".to_string(),
        ));
    }

    let mut pos = 12usize;
    let mut audio_format: Option<u16> = None;
    let mut channels: Option<u16> = None;
    let mut sample_rate: Option<u32> = None;
    let mut bits_per_sample: Option<u16> = None;
    let mut data_slice: Option<&[u8]> = None;

    while pos + 8 <= bytes.len() {
        let chunk_id = &bytes[pos..pos + 4];
        let chunk_size = u32::from_le_bytes([
            bytes[pos + 4],
            bytes[pos + 5],
            bytes[pos + 6],
            bytes[pos + 7],
        ]) as usize;
        pos += 8;

        let end = pos.saturating_add(chunk_size).min(bytes.len());
        if chunk_id == b"fmt " && end >= pos + 16 {
            audio_format = Some(u16::from_le_bytes([bytes[pos], bytes[pos + 1]]));
            channels = Some(u16::from_le_bytes([bytes[pos + 2], bytes[pos + 3]]));
            sample_rate = Some(u32::from_le_bytes([
                bytes[pos + 4],
                bytes[pos + 5],
                bytes[pos + 6],
                bytes[pos + 7],
            ]));
            bits_per_sample = Some(u16::from_le_bytes([bytes[pos + 14], bytes[pos + 15]]));
        } else if chunk_id == b"data" {
            data_slice = Some(&bytes[pos..end]);
            break;
        }

        // RIFF chunks are word-aligned (padded to even byte boundary).
        pos = end + (chunk_size & 1);
    }

    let fmt = audio_format.ok_or_else(|| DspError::InvalidWav("missing fmt chunk".into()))?;
    let ch = channels.ok_or_else(|| DspError::InvalidWav("missing channels".into()))? as usize;
    let sr = sample_rate.ok_or_else(|| DspError::InvalidWav("missing sample rate".into()))?;
    let bps = bits_per_sample.ok_or_else(|| DspError::InvalidWav("missing bit depth".into()))?;
    let data = data_slice.ok_or_else(|| DspError::InvalidWav("missing data chunk".into()))?;

    if ch == 0 || sr == 0 {
        return Err(DspError::InvalidWav("invalid channel count or rate".into()));
    }

    let samples_16k = match (fmt, bps) {
        (1, 16) => {
            let mut raw = Vec::with_capacity(data.len() / 2);
            for pair in data.chunks_exact(2) {
                raw.push(i16::from_le_bytes([pair[0], pair[1]]));
            }
            if ch == 1 && sr == TARGET_SAMPLE_RATE {
                raw
            } else {
                resample_i16_to_16k_mono_i16(&raw, ch, sr)
            }
        }
        (3, 32) => {
            let mut raw = Vec::with_capacity(data.len() / 4);
            for quad in data.chunks_exact(4) {
                raw.push(f32::from_le_bytes([quad[0], quad[1], quad[2], quad[3]]));
            }
            resample_f32_to_16k_mono_i16(&raw, ch, sr)
        }
        _ => {
            return Err(DspError::InvalidWav(format!(
                "unsupported WAV format={fmt} bits={bps} (supported: PCM16, IEEE float32)"
            )));
        }
    };

    let duration_s = samples_16k.len() as f64 / TARGET_SAMPLE_RATE as f64;
    Ok((SensitivePcm16::new(samples_16k), duration_s))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn synth_sine(freq_hz: f32, amp: f32, duration_s: f32) -> Vec<i16> {
        let n = (duration_s * TARGET_SAMPLE_RATE as f32) as usize;
        (0..n)
            .map(|i| {
                let t = i as f32 / TARGET_SAMPLE_RATE as f32;
                let v = (2.0 * PI * freq_hz * t).sin() * amp;
                (v * 32767.0) as i16
            })
            .collect()
    }

    #[test]
    fn spectrum_analyzer_detects_speech_energy_vs_silence() {
        let mut analyzer = SpectrumAnalyzer::new(24, 0.011);
        let silence = vec![0i16; 400];
        let t_sil = analyzer.push_and_analyze(&silence);
        assert_eq!(t_sil.bins.len(), 24);
        assert!(!t_sil.speaking);
        assert_eq!(t_sil.rms, 0.0);

        let tone = synth_sine(440.0, 0.35, 0.05);
        let t_tone = analyzer.push_and_analyze(&tone);
        assert!(t_tone.speaking);
        assert!(t_tone.energy > 0.4);
        assert!(t_tone.bins.iter().any(|&b| b > 0.3));
    }

    #[test]
    fn classify_distinguishes_digital_silence_ambient_and_speech() {
        let cfg = AudioConfig::default();
        assert_eq!(
            classify_pcm16(&vec![0i16; 16000], &cfg),
            AudioClassification::DigitalSilence
        );
        assert_eq!(
            classify_pcm16(&vec![5i16; 16000], &cfg),
            AudioClassification::AmbientOnly
        );
        let speech = synth_sine(300.0, 0.2, 1.0);
        assert!(matches!(
            classify_pcm16(&speech, &cfg),
            AudioClassification::Speech { .. }
        ));
    }

    #[test]
    fn chunker_splits_long_speech_at_pause_and_hard_cap() {
        let cfg = AudioConfig {
            chunk_min_speech_s: 2.0,
            chunk_target_s: 3.0,
            chunk_max_s: 4.0,
            chunk_pause_ms: 300,
            ..AudioConfig::default()
        };
        let mut chunker = SpeechChunker::new(cfg);

        // 2.5s speech + 0.4s silence should emit 1 chunk while still recording!
        let speech = synth_sine(250.0, 0.25, 2.5);
        let pause = vec![0i16; (0.4 * TARGET_SAMPLE_RATE as f32) as usize];
        assert!(chunker.push(&speech).is_empty());
        let emitted = chunker.push(&pause);
        assert_eq!(emitted.len(), 1);

        // 5.0s continuous unbroken speech should force a clean split before exceeding 4s!
        let long_unbroken = synth_sine(320.0, 0.25, 5.0);
        let emitted2 = chunker.push(&long_unbroken);
        assert!(!emitted2.is_empty());

        let (tail, digital_silence) = chunker.finish();
        assert!(!digital_silence);
        assert!(tail.is_some());
    }

    #[test]
    fn pcm_is_identical_across_wav_and_fragmented_capture_boundaries() {
        let mut pcm = synth_sine(320.0, 0.25, 4.0);
        pcm.extend([0; 6400]);
        pcm.extend(synth_sine(300.0, 0.3, 6.0));
        pcm.extend([123; 17]); // partial final hop
        let run = |n| {
            let mut chunker = SpeechChunker::new(AudioConfig {
                chunk_min_speech_s: 2.0,
                chunk_target_s: 3.0,
                chunk_max_s: 5.0,
                ..AudioConfig::default()
            });
            let mut out = vec![];
            for frame in pcm.chunks(n) {
                out.extend(chunker.push(frame));
            }
            let (tail, silent) = chunker.finish();
            assert!(!silent);
            out.extend(tail);
            out.into_iter().map(|s| s.as_slice().to_vec()).collect::<Vec<_>>()
        };
        let expected = run(pcm.len());
        assert_eq!(expected.concat(), pcm);
        for n in [1, 137, 319, 320, 321, 1024, 8192] {
            assert!(run(n) == expected, "different audio for frame size {n}");
        }
    }

    #[test]
    fn skipping_an_fft_tick_keeps_the_latest_window_intact() {
        let samples = synth_sine(510.0, 0.4, 0.05);
        let mut live = SpectrumAnalyzer::new(24, 0.011);
        let mut batch = SpectrumAnalyzer::new(24, 0.011);
        live.push_samples(&samples[..700]);
        let a = live.push_and_analyze(&samples[700..]);
        let b = batch.push_and_analyze(&samples);
        assert_eq!(a.bins, b.bins);
    }

    #[test]
    fn wav_decoder_reads_pcm16_and_resamples_48k_stereo() {
        // Build a minimal 48 kHz stereo PCM16 WAV in memory (0.1s).
        let sr = 48_000u32;
        let ch = 2u16;
        let frames = 4800usize;
        let data_bytes = (frames * ch as usize * 2) as u32;
        let mut wav = Vec::new();
        wav.extend_from_slice(b"RIFF");
        wav.extend_from_slice(&(36 + data_bytes).to_le_bytes());
        wav.extend_from_slice(b"WAVE");
        wav.extend_from_slice(b"fmt ");
        wav.extend_from_slice(&16u32.to_le_bytes());
        wav.extend_from_slice(&1u16.to_le_bytes()); // PCM
        wav.extend_from_slice(&ch.to_le_bytes());
        wav.extend_from_slice(&sr.to_le_bytes());
        wav.extend_from_slice(&(sr * ch as u32 * 2).to_le_bytes());
        wav.extend_from_slice(&(ch * 2).to_le_bytes());
        wav.extend_from_slice(&16u16.to_le_bytes());
        wav.extend_from_slice(b"data");
        wav.extend_from_slice(&data_bytes.to_le_bytes());
        for i in 0..frames {
            let s = ((2.0 * PI * 440.0 * (i as f32 / sr as f32)).sin() * 12000.0) as i16;
            wav.extend_from_slice(&s.to_le_bytes());
            wav.extend_from_slice(&s.to_le_bytes());
        }

        let (pcm, dur) = decode_wav_bytes(&wav).expect("decode wav");
        assert_eq!(pcm.len(), 1600);
        assert!((dur - 0.1).abs() < 0.005);
    }
}
