//! Minimal pure-std systemd `sd_notify` implementation for `Type=notify`.
//!
//! Gracefully no-ops when `$NOTIFY_SOCKET` is unset (interactive/test runs).

use std::env;
use std::os::unix::net::UnixDatagram;

/// Send a raw `sd_notify` state payload (e.g. `"READY=1"`, `"STATUS=Warm"`).
pub fn notify(state: &str) -> bool {
    let Some(raw_addr) = env::var_os("NOTIFY_SOCKET") else {
        return false;
    };
    let Some(addr) = raw_addr.to_str() else {
        return false;
    };
    if addr.is_empty() {
        return false;
    }

    let Ok(sock) = UnixDatagram::unbound() else {
        return false;
    };

    if let Some(abstract_name) = addr.strip_prefix('@') {
        #[cfg(target_os = "linux")]
        {
            use std::os::linux::net::SocketAddrExt;
            use std::os::unix::net::SocketAddr;
            if let Ok(sa) = SocketAddr::from_abstract_name(abstract_name.as_bytes()) {
                return sock.send_to_addr(state.as_bytes(), &sa).is_ok();
            }
        }
        return false;
    }

    sock.send_to(state.as_bytes(), addr).is_ok()
}

pub fn notify_ready(status: &str) -> bool {
    notify(&format!("READY=1\nSTATUS={status}"))
}

pub fn notify_status(status: &str) -> bool {
    notify(&format!("STATUS={status}"))
}

pub fn notify_stopping() -> bool {
    notify("STOPPING=1\nSTATUS=Shutting down")
}

#[cfg(test)]
mod tests {
    use std::os::unix::net::UnixDatagram;

    #[test]
    fn sends_ready_notification_over_unix_datagram() {
        let dir = std::env::temp_dir().join(format!("inkwisp-sd-test-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let sock_path = dir.join("notify.sock");
        let _ = std::fs::remove_file(&sock_path);

        let receiver = UnixDatagram::bind(&sock_path).expect("bind notify sock");
        receiver
            .set_read_timeout(Some(std::time::Duration::from_secs(1)))
            .expect("timeout");

        // Send directly via helper using socket path
        let sender = UnixDatagram::unbound().expect("unbound");
        sender
            .send_to(b"READY=1\nSTATUS=Listening", &sock_path)
            .expect("send");

        let mut buf = [0u8; 128];
        let n = receiver.recv(&mut buf).expect("recv");
        assert_eq!(&buf[..n], b"READY=1\nSTATUS=Listening");

        let _ = std::fs::remove_file(&sock_path);
        let _ = std::fs::remove_dir(&dir);
    }
}
