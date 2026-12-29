//! Private same-user Unix domain socket server & fast pure-std CLI client.
//!
//! Security hardening:
//! - Runtime directory created with mode `0700`.
//! - Single-instance `flock` lock prevents duplicate daemons.
//! - Socket bound with mode `0600`.
//! - Every accepted peer is authenticated via `SO_PEERCRED` (`peer.uid == geteuid()`).
//! - Every NDJSON line is strictly bounded (`max_line_bytes`, default 64 KiB).

use crate::protocol::CommandReply;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::io::AsRawFd;
use std::os::unix::net::UnixStream as StdUnixStream;
use std::path::{Path, PathBuf};
use std::time::Duration;
use thiserror::Error;
use tokio::io::{AsyncBufReadExt, AsyncRead, BufReader as TokioBufReader};
use tokio::net::{UnixListener, UnixStream};

#[derive(Debug, Error)]
pub enum IpcError {
    #[error("another inkwisp daemon instance is already running (lock: {0})")]
    AlreadyRunning(PathBuf),
    #[error("IPC I/O error: {0}")]
    Io(#[from] io::Error),
    #[error("NDJSON line exceeds maximum allowed size ({0} bytes)")]
    LineTooLarge(usize),
    #[error("failed to parse daemon reply: {0}")]
    InvalidReply(String),
}

/// Exclusive `flock` guard ensuring only one daemon owns a given runtime socket.
pub struct InstanceLock {
    _file: File,
    path: PathBuf,
}

impl InstanceLock {
    pub fn acquire(lock_path: &Path) -> Result<Self, IpcError> {
        ensure_private_parent_dir(lock_path)?;
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .open(lock_path)?;
        let _ = fs::set_permissions(lock_path, fs::Permissions::from_mode(0o600));

        let ret = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if ret != 0 {
            let err = io::Error::last_os_error();
            if err.kind() == io::ErrorKind::WouldBlock {
                return Err(IpcError::AlreadyRunning(lock_path.to_path_buf()));
            }
            return Err(IpcError::Io(err));
        }

        Ok(Self {
            _file: file,
            path: lock_path.to_path_buf(),
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

/// Ensure parent directory exists with strict `0700` permissions.
pub fn ensure_private_parent_dir(file_path: &Path) -> io::Result<()> {
    if let Some(parent) = file_path.parent() {
        fs::create_dir_all(parent)?;
        fs::set_permissions(parent, fs::Permissions::from_mode(0o700))?;
    }
    Ok(())
}

/// Bind the private control socket (`0700` parent dir, `0600` socket).
/// Must only be called AFTER holding `InstanceLock`.
pub fn bind_private_socket(socket_path: &Path) -> io::Result<UnixListener> {
    ensure_private_parent_dir(socket_path)?;
    if socket_path.exists() {
        fs::remove_file(socket_path)?;
    }
    let listener = UnixListener::bind(socket_path)?;
    fs::set_permissions(socket_path, fs::Permissions::from_mode(0o600))?;
    Ok(listener)
}

/// Verify via Linux `SO_PEERCRED` that the connected socket peer belongs to our exact UID.
pub fn verify_same_user(stream: &UnixStream) -> bool {
    let Ok(cred) = stream.peer_cred() else {
        return false;
    };
    let my_uid = unsafe { libc::geteuid() };
    cred.uid() == my_uid
}

/// Read a single UTF-8 NDJSON line bounded strictly to `max_bytes`.
pub async fn read_bounded_line<R: AsyncRead + Unpin>(
    reader: &mut TokioBufReader<R>,
    max_bytes: usize,
) -> Result<Option<String>, IpcError> {
    let mut buf = Vec::with_capacity(256);
    loop {
        let available = reader.fill_buf().await?;
        if available.is_empty() {
            if buf.is_empty() {
                return Ok(None);
            }
            break;
        }
        if let Some(nl_pos) = available.iter().position(|&b| b == b'\n') {
            let chunk = &available[..=nl_pos];
            if buf.len() + chunk.len() > max_bytes {
                return Err(IpcError::LineTooLarge(max_bytes));
            }
            buf.extend_from_slice(chunk);
            let consumed = chunk.len();
            reader.consume(consumed);
            break;
        } else {
            if buf.len() + available.len() > max_bytes {
                return Err(IpcError::LineTooLarge(max_bytes));
            }
            buf.extend_from_slice(available);
            let consumed = available.len();
            reader.consume(consumed);
        }
    }

    let line = String::from_utf8(buf)
        .map_err(|e| IpcError::InvalidReply(format!("non-UTF-8 control frame: {e}")))?;
    Ok(Some(line))
}

/// Pure-std synchronous one-shot CLI client (<1 ms round-trip, zero async runtime startup).
pub fn send_cli_request(
    socket_path: &Path,
    request_json: &str,
    timeout: Duration,
) -> Result<CommandReply, IpcError> {
    let mut stream = StdUnixStream::connect(socket_path)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;

    stream.write_all(request_json.as_bytes())?;
    if !request_json.ends_with('\n') {
        stream.write_all(b"\n")?;
    }
    stream.flush()?;

    let mut reader = BufReader::new(stream);
    let mut reply_line = String::new();
    let n = reader.read_line(&mut reply_line)?;
    if n == 0 {
        return Err(IpcError::InvalidReply(
            "daemon closed socket without replying".to_string(),
        ));
    }

    serde_json::from_str::<CommandReply>(reply_line.trim())
        .map_err(|e| IpcError::InvalidReply(e.to_string()))
}
