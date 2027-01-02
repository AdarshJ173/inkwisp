//! Clipboard fallback outside GNOME. Never synthesize input, even on X11.
//!
//! Spawns `wl-copy` with `Stdio::null()` on stdout and stderr so its background
//! Wayland selection server never holds parent pipes open.

use crate::{config::find_in_path, privacy::SensitiveText};
use std::process::Stdio;
use std::time::Duration;
use thiserror::Error;
use tokio::io::AsyncWriteExt;
use tokio::process::Command;
use tokio::time;

#[derive(Debug, Error)]
pub enum DeliveryError {
    #[error("clipboard helper not available or failed to spawn: {0}")]
    Spawn(#[from] std::io::Error),
    #[error("clipboard helper timed out")]
    Timeout,
    #[error("clipboard helper exited with status {0}")]
    Exit(i32),
}

fn choose(
    session: &str,
    wayland: bool,
    x11: bool,
    has_xclip: bool,
) -> (&'static str, &'static [&'static str]) {
    // XWayland also sets DISPLAY. Never route a Wayland selection through X11.
    if session == "x11" || (session != "wayland" && !wayland && x11) {
        if has_xclip {
            ("xclip", &["-selection", "clipboard", "-in"])
        } else {
            ("xsel", &["--clipboard", "--input"])
        }
    } else {
        ("wl-copy", &["--type", "text/plain;charset=utf-8"])
    }
}

pub fn clipboard_helper() -> (&'static str, &'static [&'static str]) {
    let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
    choose(
        &session,
        std::env::var_os("WAYLAND_DISPLAY").is_some(),
        std::env::var_os("DISPLAY").is_some(),
        find_in_path("xclip").is_some(),
    )
}

/// Write to CLIPBOARD, not PRIMARY.
/// Transcript text is passed strictly via stdin pipe, never argv or logs.
pub async fn copy_to_clipboard(text: &SensitiveText) -> Result<(), DeliveryError> {
    let (helper, args) = clipboard_helper();
    let mut child = Command::new(helper)
        .args(args)
        .kill_on_drop(true)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;

    let copy = async {
        if let Some(mut stdin) = child.stdin.take() {
            stdin.write_all(text.expose().as_bytes()).await?;
            stdin.shutdown().await?;
        }
        child.wait().await
    };
    match time::timeout(Duration::from_secs(2), copy).await {
        Ok(Ok(status)) => {
            if status.success() {
                Ok(())
            } else {
                Err(DeliveryError::Exit(status.code().unwrap_or(-1)))
            }
        }
        Ok(Err(e)) => Err(DeliveryError::Spawn(e)),
        Err(_) => {
            let _ = child.kill().await;
            Err(DeliveryError::Timeout)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn selects_clipboard_without_crossing_sessions() {
        assert_eq!(choose("wayland", true, true, true).0, "wl-copy");
        assert_eq!(choose("", true, true, true).0, "wl-copy");
        assert_eq!(choose("x11", false, true, true).0, "xclip");
        assert_eq!(choose("", false, true, false).0, "xsel");
    }
}
