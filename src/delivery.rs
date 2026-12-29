//! Safe clipboard fallback outside GNOME (`wl-copy`, copy-only, never blind paste).
//!
//! Spawns `wl-copy` with `Stdio::null()` on stdout and stderr so its background
//! Wayland selection server never holds parent pipes open.

use crate::privacy::SensitiveText;
use std::process::Stdio;
use std::time::Duration;
use thiserror::Error;
use tokio::io::AsyncWriteExt;
use tokio::process::Command;
use tokio::time;

#[derive(Debug, Error)]
pub enum DeliveryError {
    #[error("wl-copy not available or failed to spawn: {0}")]
    Spawn(#[from] std::io::Error),
    #[error("wl-copy timed out")]
    Timeout,
    #[error("wl-copy exited with status {0}")]
    Exit(i32),
}

/// Write `text` to the Wayland CLIPBOARD selection via `wl-copy` and leave it copied.
/// Transcript text is passed strictly via stdin pipe, never argv or logs.
pub async fn copy_via_wl_copy(text: &SensitiveText) -> Result<(), DeliveryError> {
    let mut child = Command::new("wl-copy")
        .arg("--type")
        .arg("text/plain;charset=utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;

    if let Some(mut stdin) = child.stdin.take() {
        stdin.write_all(text.expose().as_bytes()).await?;
        stdin.shutdown().await?;
    }

    match time::timeout(Duration::from_secs(2), child.wait()).await {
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
