//! Read-only GNOME ScreenSaver D-Bus lock guard (`org.gnome.ScreenSaver`).
//!
//! Provides defense-in-depth screen lock detection alongside the GNOME Shell
//! extension's focus snapshots. Gracefully degrades to unlocked when running
//! headless or outside GNOME.

use futures_util::StreamExt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio::time;
use tracing::{debug, warn};
use zbus::{proxy, Connection};

#[proxy(
    default_service = "org.gnome.ScreenSaver",
    default_path = "/org/gnome/ScreenSaver",
    interface = "org.gnome.ScreenSaver"
)]
trait GnomeScreenSaver {
    fn get_active(&self) -> zbus::Result<bool>;

    #[zbus(signal)]
    fn active_changed(&self, active: bool) -> zbus::Result<()>;
}

#[derive(Clone, Default)]
pub struct ScreenLockGuard {
    cached_locked: Arc<AtomicBool>,
    available: Arc<AtomicBool>,
}

impl ScreenLockGuard {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn is_available(&self) -> bool {
        self.available.load(Ordering::Acquire)
    }

    /// Perform a live, read-only `GetActive()` check with a tight timeout so
    /// delivery never stalls and never pastes onto a locked screen.
    pub async fn is_locked_now(&self) -> bool {
        if self.cached_locked.load(Ordering::Acquire) {
            return true;
        }
        let query = async {
            let conn = Connection::session().await.ok()?;
            let proxy = GnomeScreenSaverProxy::new(&conn).await.ok()?;
            proxy.get_active().await.ok()
        };
        match time::timeout(Duration::from_millis(250), query).await {
            Ok(Some(locked)) => {
                self.available.store(true, Ordering::Release);
                self.cached_locked.store(locked, Ordering::Release);
                locked
            }
            _ => self.cached_locked.load(Ordering::Acquire),
        }
    }

    /// Spawn a background watcher forwarding `ActiveChanged(bool)` events.
    pub fn spawn_watcher(&self, lock_tx: mpsc::Sender<bool>) {
        let cached = Arc::clone(&self.cached_locked);
        let available = Arc::clone(&self.available);
        tokio::spawn(async move {
            let Ok(conn) = Connection::session().await else {
                debug!("session D-Bus unavailable; ScreenSaver watcher disabled");
                return;
            };
            let Ok(proxy) = GnomeScreenSaverProxy::new(&conn).await else {
                debug!("org.gnome.ScreenSaver unavailable; watcher disabled");
                return;
            };

            if let Ok(initial) = proxy.get_active().await {
                available.store(true, Ordering::Release);
                cached.store(initial, Ordering::Release);
                let _ = lock_tx.send(initial).await;
            }

            let Ok(mut stream) = proxy.receive_active_changed().await else {
                debug!("could not subscribe to ScreenSaver ActiveChanged");
                return;
            };

            while let Some(signal) = stream.next().await {
                match signal.args() {
                    Ok(args) => {
                        let active = *args.active();
                        cached.store(active, Ordering::Release);
                        let _ = lock_tx.send(active).await;
                    }
                    Err(e) => {
                        warn!(error = %e, "failed to decode ScreenSaver ActiveChanged signal");
                    }
                }
            }
        });
    }
}
