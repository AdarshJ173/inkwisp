//! Privacy-preserving wrappers for transcript text and raw audio buffers.
//!
//! Invariants:
//! - Transcripts and PCM samples are NEVER formatted into logs via `Debug` or `Display`.
//! - Backing memory is explicitly zeroized on drop.
//! - Sanitization strips trailing/embedded newlines so terminal paste never triggers Enter.

use std::fmt;
use zeroize::Zeroize;

/// Redacted, zeroized wrapper for dictated transcript text.
#[derive(Clone, Default, PartialEq, Eq)]
pub struct SensitiveText {
    inner: String,
}

impl SensitiveText {
    pub fn new(text: String) -> Self {
        Self { inner: text }
    }

    pub fn is_empty(&self) -> bool {
        self.inner.is_empty()
    }

    pub fn char_count(&self) -> usize {
        self.inner.chars().count()
    }

    pub fn len_bytes(&self) -> usize {
        self.inner.len()
    }

    /// Expose the underlying text strictly for trusted delivery or explicit offline CLI output.
    pub fn expose(&self) -> &str {
        &self.inner
    }

    pub fn into_inner_zeroized_clone(&self) -> String {
        self.inner.clone()
    }
}

impl Drop for SensitiveText {
    fn drop(&mut self) {
        self.inner.zeroize();
    }
}

impl fmt::Debug for SensitiveText {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "SensitiveText(<redacted: {} chars>)", self.char_count())
    }
}

impl fmt::Display for SensitiveText {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "<redacted: {} chars>", self.char_count())
    }
}

/// Redacted, zeroized wrapper for 16 kHz mono signed 16-bit PCM audio.
#[derive(Default)]
pub struct SensitivePcm16 {
    samples: Vec<i16>,
}

impl SensitivePcm16 {
    pub fn new(samples: Vec<i16>) -> Self {
        Self { samples }
    }

    pub fn with_capacity(cap: usize) -> Self {
        Self {
            samples: Vec::with_capacity(cap),
        }
    }

    pub fn push_slice(&mut self, data: &[i16]) {
        self.samples.extend_from_slice(data);
    }

    pub fn as_slice(&self) -> &[i16] {
        &self.samples
    }

    pub fn len(&self) -> usize {
        self.samples.len()
    }

    pub fn is_empty(&self) -> bool {
        self.samples.is_empty()
    }

    pub fn clear_and_zeroize(&mut self) {
        self.samples.zeroize();
        self.samples.clear();
    }

    /// View samples as little-endian bytes for raw binary IPC handoff.
    pub fn to_le_bytes(&self) -> SensitiveBytes {
        let mut out = Vec::with_capacity(self.samples.len() * 2);
        for &s in &self.samples {
            out.extend_from_slice(&s.to_le_bytes());
        }
        SensitiveBytes { data: out }
    }
}

impl Drop for SensitivePcm16 {
    fn drop(&mut self) {
        self.samples.zeroize();
    }
}

impl fmt::Debug for SensitivePcm16 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "SensitivePcm16(<redacted: {} samples>)",
            self.samples.len()
        )
    }
}

/// Zeroized raw byte buffer for in-memory PCM framing.
#[derive(Default)]
pub struct SensitiveBytes {
    data: Vec<u8>,
}

impl SensitiveBytes {
    pub fn as_slice(&self) -> &[u8] {
        &self.data
    }

    pub fn len(&self) -> usize {
        self.data.len()
    }

    pub fn is_empty(&self) -> bool {
        self.data.is_empty()
    }
}

impl Drop for SensitiveBytes {
    fn drop(&mut self) {
        self.data.zeroize();
    }
}

impl fmt::Debug for SensitiveBytes {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "SensitiveBytes(<redacted: {} bytes>)", self.data.len())
    }
}

/// Sanitize raw ASR output for safe focused-app insertion.
///
/// - Trims leading/trailing whitespace and control characters.
/// - Replaces `\r`, `\n`, and `\t` with single spaces so pasting into terminals
///   (such as Ptyxis) or web forms can NEVER trigger an unintended Enter / submit.
/// - Collapses consecutive ASCII spaces introduced by line breaks.
pub fn sanitize_transcript(raw: &str) -> SensitiveText {
    let mut cleaned = String::with_capacity(raw.len());
    let mut prev_space = true;

    for ch in raw.chars() {
        if ch == '\r' || ch == '\n' || ch == '\t' {
            if !prev_space {
                cleaned.push(' ');
                prev_space = true;
            }
        } else if ch.is_control() {
            // Drop any stray control characters (ESC, NUL, etc.) for terminal safety.
            continue;
        } else if ch == ' ' {
            if !prev_space {
                cleaned.push(' ');
                prev_space = true;
            }
        } else {
            cleaned.push(ch);
            prev_space = false;
        }
    }

    while cleaned.ends_with(' ') {
        cleaned.pop();
    }

    SensitiveText::new(cleaned)
}

/// Join multiple transcribed speech chunks cleanly without inserting newlines.
pub fn join_segments(segments: &[SensitiveText]) -> SensitiveText {
    let mut combined = String::new();
    for seg in segments {
        let part = seg.expose().trim();
        if part.is_empty() {
            continue;
        }
        if !combined.is_empty() && !starts_with_closing_punctuation(part) {
            combined.push(' ');
        }
        combined.push_str(part);
    }
    sanitize_transcript(&combined)
}

fn starts_with_closing_punctuation(s: &str) -> bool {
    matches!(
        s.chars().next(),
        Some('.' | ',' | '!' | '?' | ';' | ':' | ')' | ']' | '}')
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sensitive_text_redacts_debug_and_display() {
        let secret = SensitiveText::new("my private dictation".to_string());
        let dbg = format!("{secret:?}");
        let disp = format!("{secret}");
        assert!(!dbg.contains("private"));
        assert!(!disp.contains("private"));
        assert!(dbg.contains("20 chars"));
        assert!(disp.contains("20 chars"));
    }

    #[test]
    fn sanitize_strips_newlines_and_control_chars() {
        let clean = sanitize_transcript("  hello\r\nworld\n\n\x1b[31m!  \n");
        assert_eq!(clean.expose(), "hello world [31m!");
        assert!(!clean.expose().contains('\n'));
        assert!(!clean.expose().contains('\r'));
        assert!(!clean.expose().contains('\x1b'));
    }

    #[test]
    fn join_segments_merges_cleanly() {
        let s1 = sanitize_transcript("First sentence.\n");
        let s2 = sanitize_transcript("  Second sentence.\n");
        let s3 = sanitize_transcript("");
        let joined = join_segments(&[s1, s3, s2]);
        assert_eq!(joined.expose(), "First sentence. Second sentence.");
    }
}
