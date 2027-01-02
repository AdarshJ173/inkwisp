use clap::{CommandFactory, Parser, Subcommand};
use clap_complete::{generate, Shell};
use inkwisp::config::Config;
use inkwisp::daemon::{run_production_daemon, transcribe_wav_pipeline};
use inkwisp::doctor::run_doctor;
use inkwisp::engine::EngineManager;
use inkwisp::ipc::send_cli_request;
use std::io;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;
use tracing_subscriber::EnvFilter;

#[derive(Parser, Debug)]
#[command(
    name = "inkwisp",
    version,
    about = "Ultra-low-latency private local voice dictation for Linux"
)]
struct Cli {
    /// Override config.toml path (or set INKWISP_CONFIG)
    #[arg(long, global = true)]
    config: Option<PathBuf>,

    /// Override private control socket path (or set INKWISP_CONTROL_SOCK / INKWISP_SOCKET)
    #[arg(long, global = true)]
    socket: Option<PathBuf>,

    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand, Debug)]
enum Commands {
    /// Open or raise the standalone Linux desktop window
    Window,
    /// Compare installed models on the same short, local sample without pasting
    Compare(inkwisp::compare::Compare),
    /// Read desktop settings or apply an allowlisted JSON patch from stdin
    Settings {
        #[arg(long)]
        apply: bool,
    },
    #[command(hide = true)]
    TinyasrWorker(inkwisp::tiny::Worker),
    /// Manage local speech packs. Only download makes a network request.
    Models {
        #[command(subcommand)]
        command: inkwisp::models::ModelCommand,
    },
    /// Run the persistent Inkwisp background runtime daemon
    Daemon {
        /// Override ASR backend (tinyasr, onnx, native, or auto)
        #[arg(long)]
        backend: Option<String>,
        /// Override ASR worker binary path
        #[arg(long)]
        engine_bin: Option<PathBuf>,
        /// Override execution device (cpu, cuda, hybrid, vulkan, vulkan:dgpu, vulkan:igpu, auto)
        #[arg(long)]
        device: Option<String>,
        /// Override quantization variant (int8, fp16, q8_0, q4_k_m, bf16, auto)
        #[arg(long)]
        quantization: Option<String>,
    },
    /// Tap-to-toggle voice dictation (start if idle, stop if listening)
    Toggle,
    /// Start voice dictation explicitly
    Start,
    /// Stop voice dictation and transcribe/deliver
    Stop,
    /// Cancel active dictation immediately with zero clipboard write or paste
    Cancel,
    /// Query daemon status, engine readiness, device/provider, and RSS
    Status {
        /// Output machine-readable JSON
        #[arg(long)]
        json: bool,
    },
    /// Run read-only system & runtime diagnostics (no mic capture or key injection)
    Doctor {
        /// Output machine-readable JSON
        #[arg(long)]
        json: bool,
    },
    /// Reload configuration without restarting the daemon
    Reload,
    /// Gracefully stop the running daemon
    Shutdown,
    /// Transcribe an offline WAV file through the runtime pipeline (no mic/clipboard/paste)
    TranscribeFile {
        /// Path to input WAV file (16-bit PCM or 32-bit float)
        wav: PathBuf,
        /// Output structured JSON timing and accuracy report
        #[arg(long)]
        json: bool,
        /// Override ISO language code (e.g. en) or auto
        #[arg(long)]
        language: Option<String>,
        /// Override dictation mode (clean or verbatim)
        #[arg(long)]
        mode: Option<String>,
        /// Disable runtime silence gating, pause chunking, and transcript postprocessing
        #[arg(long)]
        raw: bool,
        /// Run an isolated one-shot engine worker instead of connecting to the running daemon
        #[arg(long)]
        standalone: bool,
        /// Override ASR backend (tinyasr, onnx, native, or auto; implies --standalone)
        #[arg(long)]
        backend: Option<String>,
        /// Override ASR worker binary path (implies --standalone)
        #[arg(long)]
        engine_bin: Option<PathBuf>,
        /// Override execution device (implies --standalone)
        #[arg(long)]
        device: Option<String>,
        /// Override quantization variant (implies --standalone)
        #[arg(long)]
        quantization: Option<String>,
    },
    /// Print shell completion script (fish, bash, zsh)
    Completions {
        /// Target shell
        shell: Shell,
    },
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    if let Commands::TinyasrWorker(opts) = cli.command {
        return inkwisp::tiny::serve(opts);
    }
    if matches!(cli.command, Commands::Window) {
        use std::os::unix::process::CommandExt;
        let mut launch = std::process::Command::new("gjs");
        let bin = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("inkwisp"));
        // Prefer assets shipped with this executable, including a mounted
        // AppImage. Retain the XDG data path for split-prefix user installs.
        let entry = bin.parent().and_then(|dir| dir.parent())
            .map(|prefix| prefix.join("share/inkwisp/desktop/main.js"))
            .filter(|path| path.is_file())
            .unwrap_or_else(|| inkwisp::config::XdgPaths::resolve().data_dir.join("desktop/main.js"));
        if !entry.is_file() {
            eprintln!("Install the Inkwisp desktop components first (./install.sh)");
            return ExitCode::FAILURE;
        }
        if let Some(config) = cli.config { launch.env("INKWISP_CONFIG", config); }
        if let Some(socket) = cli.socket { launch.env("INKWISP_CONTROL_SOCK", socket); }
        let err = launch.arg("-m").arg(entry).arg(bin).exec();
        eprintln!("Could not launch the Inkwisp desktop (requires GJS, GTK4 and libadwaita): {err}");
        return ExitCode::FAILURE;
    }

    // Pure-std fast path for completions (zero config or async overhead).
    if let Commands::Completions { shell } = cli.command {
        let mut cmd = Cli::command();
        generate(shell, &mut cmd, "inkwisp", &mut io::stdout());
        return ExitCode::SUCCESS;
    }

    let (mut config, config_path) = match Config::load(cli.config.as_deref()) {
        Ok(pair) => pair,
        Err(e) => {
            eprintln!("error: {e}");
            return ExitCode::FAILURE;
        }
    };

    match cli.command {
        Commands::Compare(run) => {
            let result = tokio::runtime::Builder::new_current_thread().enable_all().build()
                .map_err(|e| e.to_string()).and_then(|rt| rt.block_on(run.run(&config)));
            match result {
                Ok(report) => {
                    println!("{report}");
                    ExitCode::SUCCESS
                }
                Err(err) => {
                    eprintln!("error: {err}");
                    ExitCode::FAILURE
                }
            }
        }
        Commands::Settings { apply } => {
            match inkwisp::settings::run(&config, &config_path, cli.socket.as_deref(), apply) {
                Ok(snapshot) => {
                    println!("{snapshot}");
                    ExitCode::SUCCESS
                }
                Err(err) => {
                    eprintln!("error: {err}");
                    ExitCode::FAILURE
                }
            }
        }
        Commands::Models { command } => match inkwisp::models::run(command, &config) {
            Ok(()) => ExitCode::SUCCESS,
            Err(err) => {
                eprintln!("error: {err}");
                ExitCode::FAILURE
            }
        },
        Commands::Daemon {
            backend,
            engine_bin,
            device,
            quantization,
        } => {
            config.apply_cli_engine_overrides(backend, engine_bin, device, quantization);
            init_tracing();
            let rt = match tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()
            {
                Ok(r) => r,
                Err(e) => {
                    eprintln!("error: failed to initialize async runtime: {e}");
                    return ExitCode::FAILURE;
                }
            };
            match rt.block_on(run_production_daemon(config, config_path, cli.socket)) {
                Ok(()) => ExitCode::SUCCESS,
                Err(e) => {
                    eprintln!("error: {e}");
                    ExitCode::FAILURE
                }
            }
        }
        Commands::Toggle => run_simple_ipc(&config, cli.socket.as_deref(), r#"{"op":"toggle","source":"cli"}"#),
        Commands::Start => run_simple_ipc(&config, cli.socket.as_deref(), r#"{"op":"start","source":"cli"}"#),
        Commands::Stop => run_simple_ipc(&config, cli.socket.as_deref(), r#"{"op":"stop","source":"cli"}"#),
        Commands::Cancel => run_simple_ipc(&config, cli.socket.as_deref(), r#"{"op":"cancel","source":"cli","reason":"user_cancel"}"#),
        Commands::Reload => run_simple_ipc(&config, cli.socket.as_deref(), r#"{"op":"reload"}"#),
        Commands::Shutdown => run_simple_ipc(&config, cli.socket.as_deref(), r#"{"op":"shutdown"}"#),
        Commands::Status { json } => {
            let sock = config.resolve_socket_path(cli.socket.as_deref());
            match send_cli_request(&sock, r#"{"op":"status"}"#, Duration::from_secs(2)) {
                Ok(reply) if reply.ok => {
                    if let Some(st) = reply.status {
                        if json {
                            println!(
                                "{}",
                                serde_json::to_string_pretty(&st).unwrap_or_default()
                            );
                        } else {
                            println!(
                                "state={} engine_ready={} dock_connected={} backend={} model={} device={} provider={} quant={}",
                                st.state.as_str(),
                                st.engine_ready,
                                st.dock_connected,
                                st.backend.as_deref().unwrap_or("unknown"),
                                st.model_id,
                                st.device,
                                st.provider,
                                st.quantization
                            );
                        }
                        ExitCode::SUCCESS
                    } else {
                        eprintln!("error: missing status payload");
                        ExitCode::FAILURE
                    }
                }
                Ok(reply) => {
                    eprintln!("error: {}", reply.detail.unwrap_or_else(|| "status failed".into()));
                    ExitCode::FAILURE
                }
                Err(e) => {
                    eprintln!("error: {e}");
                    ExitCode::FAILURE
                }
            }
        }
        Commands::Doctor { json } => {
            let report = run_doctor(&config, &config_path, cli.socket.as_deref());
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&report).unwrap_or_default()
                );
            } else {
                for c in &report.checks {
                    println!("[{:4}] {}: {}", c.status.to_uppercase(), c.name, c.detail);
                }
            }
            if report.ok {
                ExitCode::SUCCESS
            } else {
                ExitCode::FAILURE
            }
        }
        Commands::TranscribeFile {
            wav,
            json,
            language,
            mode,
            raw,
            standalone,
            backend,
            engine_bin,
            device,
            quantization,
        } => {
            let has_worker_override = backend.is_some()
                || engine_bin.is_some()
                || device.is_some()
                || quantization.is_some();
            if standalone || has_worker_override {
                config.apply_cli_engine_overrides(backend, engine_bin, device, quantization);
                if let Some(lang) = &language {
                    config.engine.language.clone_from(lang);
                }
                init_tracing();
                let rt = match tokio::runtime::Builder::new_multi_thread()
                    .enable_all()
                    .build()
                {
                    Ok(r) => r,
                    Err(e) => {
                        eprintln!("error: failed to initialize async runtime: {e}");
                        return ExitCode::FAILURE;
                    }
                };
                let res = rt.block_on(async {
                    let engine = EngineManager::new(config.clone());
                    let out = transcribe_wav_pipeline(
                        &engine,
                        &config,
                        &wav,
                        language.as_deref(),
                        mode.as_deref(),
                        raw,
                    )
                    .await;
                    engine.shutdown().await;
                    out
                });
                match res {
                    Ok(report) => {
                        print_transcribe_report(&report, json);
                        ExitCode::SUCCESS
                    }
                    Err(msg) => {
                        eprintln!("error: {msg}");
                        ExitCode::FAILURE
                    }
                }
            } else {
                let abs_wav = wav.canonicalize().unwrap_or(wav);
                let payload = serde_json::json!({
                    "op": "transcribe_file",
                    "wav_path": abs_wav.to_string_lossy(),
                    "language": language,
                    "mode": mode,
                    "raw": raw,
                });
                let sock = config.resolve_socket_path(cli.socket.as_deref());
                let timeout = Duration::from_millis(
                    config.engine.startup_timeout_ms + config.engine.infer_timeout_ms,
                );
                match send_cli_request(&sock, &payload.to_string(), timeout) {
                    Ok(reply) if reply.ok => {
                        if let Some(report) = reply.transcription {
                            print_transcribe_report(&report, json);
                            ExitCode::SUCCESS
                        } else {
                            eprintln!("error: missing transcription payload");
                            ExitCode::FAILURE
                        }
                    }
                    Ok(reply) => {
                        eprintln!(
                            "error: {}",
                            reply.detail.unwrap_or_else(|| "transcription failed".into())
                        );
                        ExitCode::FAILURE
                    }
                    Err(e) => {
                        eprintln!("error: {e}");
                        ExitCode::FAILURE
                    }
                }
            }
        }
        Commands::Window | Commands::TinyasrWorker(_) | Commands::Completions { .. } => unreachable!(),
    }
}

fn run_simple_ipc(config: &Config, socket_override: Option<&std::path::Path>, req: &str) -> ExitCode {
    let sock = config.resolve_socket_path(socket_override);
    let timeout = if req == r#"{"op":"reload"}"# {
        Duration::from_millis(config.engine.startup_timeout_ms.saturating_add(5000))
    } else { Duration::from_secs(3) };
    match send_cli_request(&sock, req, timeout) {
        Ok(reply) if reply.ok => {
            if let Some(state) = reply.state {
                println!("{}", state.as_str());
            }
            ExitCode::SUCCESS
        }
        Ok(reply) => {
            eprintln!(
                "error: {}",
                reply.detail.unwrap_or_else(|| "request failed".into())
            );
            ExitCode::FAILURE
        }
        Err(e) => {
            eprintln!("error: {e}");
            ExitCode::FAILURE
        }
    }
}

fn print_transcribe_report(report: &inkwisp::protocol::OfflineTranscribeReport, json: bool) {
    if json {
        println!(
            "{}",
            serde_json::to_string(report).unwrap_or_default()
        );
    } else {
        println!("{}", report.text);
    }
}

fn init_tracing() {
    let filter = EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| EnvFilter::new("inkwisp=info"));
    let _ = tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(io::stderr)
        .with_target(false)
        .try_init();
}
