//! Strictly read-only environment diagnostics (`inkwisp doctor`).
//!
//! NEVER opens the microphone, NEVER injects keystrokes, NEVER mutates user settings.

use crate::audio::probe_pipewire_server;
use crate::config::{find_in_path, Config, XdgPaths};
use crate::ipc::send_cli_request;
use serde::Serialize;
use std::path::Path;
use std::time::Duration;

#[derive(Debug, Serialize)]
pub struct DoctorReport {
    pub ok: bool,
    pub checks: Vec<DoctorCheck>,
}

#[derive(Debug, Serialize)]
pub struct DoctorCheck {
    pub name: String,
    pub status: &'static str,
    pub detail: String,
}

pub fn run_doctor(config: &Config, config_path: &Path, socket_override: Option<&Path>) -> DoctorReport {
    let mut checks = Vec::new();
    let xdg = XdgPaths::resolve();

    // 1. Config check
    checks.push(DoctorCheck {
        name: "config".into(),
        status: "ok",
        detail: if config_path.exists() {
            format!("loaded {}", config_path.display())
        } else {
            format!("using defaults ({} not created yet)", config_path.display())
        },
    });

    // 2. PipeWire server connectivity (read-only core probe; zero mic capture)
    match probe_pipewire_server() {
        Ok(()) => checks.push(DoctorCheck {
            name: "pipewire".into(),
            status: "ok",
            detail: "PipeWire core reachable (read-only probe)".into(),
        }),
        Err(e) => checks.push(DoctorCheck {
            name: "pipewire".into(),
            status: "fail",
            detail: e,
        }),
    }

    // 3. ASR engine binary discovery
    match config.resolve_engine_bin() {
        Some(bin) => checks.push(DoctorCheck {
            name: "engine_binary".into(),
            status: "ok",
            detail: format!(
                "found {} (backend={}, device={}, quant={})",
                bin.display(),
                config.engine.backend,
                config.engine.device,
                config.engine.quantization
            ),
        }),
        None => checks.push(DoctorCheck {
            name: "engine_binary".into(),
            status: "warn",
            detail: format!(
                "no ASR worker found for backend={} (install native or onnx worker, or set INKWISP_ENGINE_BIN)",
                config.engine.backend
            ),
        }),
    }

    // 4. Session-specific clipboard fallback.
    let (helper, _) = crate::delivery::clipboard_helper();
    match find_in_path(helper) {
        Some(p) => checks.push(DoctorCheck {
            name: "clipboard".into(),
            status: "ok",
            detail: format!("found {}", p.display()),
        }),
        None => checks.push(DoctorCheck {
            name: "clipboard".into(),
            status: "warn",
            detail: format!("{helper} not found (required without the GNOME extension)"),
        }),
    }

    // 5. GNOME Shell extension presence (read-only)
    let local_ext = xdg
        .data_dir
        .parent()
        .unwrap_or(Path::new("."))
        .join("gnome-shell/extensions/inkwisp-dock@inkwisp.app");
    let system_ext = Path::new("/usr/share/gnome-shell/extensions/inkwisp-dock@inkwisp.app");
    let ext_dir = if local_ext.is_dir() { local_ext.as_path() } else { system_ext };
    if ext_dir.is_dir() {
        checks.push(DoctorCheck {
            name: "gnome_dock_extension".into(),
            status: "ok",
            detail: format!("installed at {}", ext_dir.display()),
        });
    } else {
        checks.push(DoctorCheck {
            name: "gnome_dock_extension".into(),
            status: "warn",
            detail: "inkwisp-dock@inkwisp.app not installed yet (fallback copy-only mode available)".into(),
        });
    }

    // 6. Control socket / live daemon reachability
    let sock = config.resolve_socket_path(socket_override);
    match send_cli_request(&sock, r#"{"op":"status"}"#, Duration::from_millis(500)) {
        Ok(reply) if reply.ok => {
            let detail = if let Some(st) = reply.status {
                format!(
                    "running (state={}, engine_ready={}, backend={}, device={}, provider={}, quant={})",
                    st.state.as_str(),
                    st.engine_ready,
                    st.backend.as_deref().unwrap_or("unknown"),
                    st.device,
                    st.provider,
                    st.quantization
                )
            } else {
                "running".into()
            };
            checks.push(DoctorCheck {
                name: "daemon".into(),
                status: "ok",
                detail,
            });
        }
        _ => checks.push(DoctorCheck {
            name: "daemon".into(),
            status: "warn",
            detail: format!("not running at {}", sock.display()),
        }),
    }

    let ok = checks.iter().all(|c| c.status != "fail");
    DoctorReport { ok, checks }
}
