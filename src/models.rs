//! Offline inventory. Network activity lives exclusively in an explicit download.
//! Paths, hashes and revisions come from the bundled catalog, never from the UI.
use crate::config::{Config, XdgPaths};
use ring::digest::{Context, SHA256};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Clone, Deserialize)]
pub struct Weight {
    pub filename: String,
    #[serde(alias = "size_bytes")]
    size: u64,
    sha256: String,
}

#[derive(Clone, Serialize)]
pub struct Pack {
    pub id: String,
    pub backend: &'static str,
    pub quantization: String,
    pub languages: Vec<String>,
    pub devices: Vec<&'static str>,
    pub size_bytes: u64,
    #[serde(skip)]
    pub files: Vec<Weight>,
    #[serde(skip)]
    pub directory: PathBuf,
    #[serde(skip)]
    url: String,
}

#[derive(Deserialize)]
struct TinyCatalog {
    repo: String,
    revision: String,
    required_version: u32,
    files: Vec<TinyWeight>,
}

#[derive(Deserialize)]
struct TinyWeight {
    #[serde(flatten)]
    file: Weight,
    languages: Vec<String>,
}

pub fn catalog(config: &Config) -> Vec<Pack> {
    let root = config
        .resolve_models_dir()
        .unwrap_or_else(|| XdgPaths::resolve().models_dir());
    let tiny: TinyCatalog =
        serde_json::from_str(include_str!("../engine/models/tinyasr.json")).unwrap();
    let mut packs = vec![];
    if tiny.required_version <= tinyasr::version() {
        let vad = tiny
            .files
            .iter()
            .find(|f| f.file.filename == "silero_vad.onnx.gz")
            .unwrap()
            .file
            .clone();
        for entry in tiny.files {
            let Some(name) = entry.file.filename.strip_suffix(".tzf.gz") else {
                continue;
            };
            packs.push(Pack {
                id: format!("tinyasr-{name}"),
                backend: "tinyasr",
                quantization: "int4".into(),
                languages: entry.languages,
                devices: vec!["cpu"],
                size_bytes: entry.file.size + vad.size,
                files: vec![entry.file, vad.clone()],
                directory: root.join("tinyasr").join(&tiny.revision),
                url: format!(
                    "https://huggingface.co/{}/resolve/{}/models",
                    tiny.repo, tiny.revision
                ),
            });
        }
    }
    let native: Value = serde_json::from_str(include_str!("../native/manifest.json")).unwrap();
    let model = &native["model"];
    for (quant, file) in model["variants"].as_object().unwrap() {
        let file: Weight = serde_json::from_value(file.clone()).unwrap();
        packs.push(Pack {
            id: format!("native-{quant}"),
            backend: "native",
            quantization: quant.clone(),
            languages: serde_json::from_value(model["languages"].clone()).unwrap(),
            devices: vec![
                "auto",
                "cpu",
                "vulkan:dgpu",
                "vulkan:igpu",
                "vulkan",
                "cuda",
            ],
            size_bytes: file.size,
            files: vec![file],
            directory: root.join("cohere-transcribe-2.0-nano-gguf"),
            url: format!(
                "https://huggingface.co/{}/resolve/{}",
                model["gguf_repo"].as_str().unwrap(),
                model["gguf_revision"].as_str().unwrap()
            ),
        });
    }
    let onnx: Value = serde_json::from_str(include_str!("../engine/models/manifest.json")).unwrap();
    let model = &onnx["models"]["cohere-transcribe-2.0-nano"];
    let rev = model["revision"].as_str().unwrap();
    for (quant, variant) in model["quantizations"].as_object().unwrap() {
        let mut files: Vec<Weight> = serde_json::from_value(variant["files"].clone()).unwrap();
        files.extend(serde_json::from_value::<Vec<Weight>>(model["common_files"].clone()).unwrap());
        packs.push(Pack {
            id: format!("onnx-{quant}"),
            backend: "onnx",
            quantization: quant.clone(),
            languages: serde_json::from_value(model["languages"].clone()).unwrap(),
            devices: match quant.as_str() {
                "fp16" => vec!["cuda", "hybrid"],
                "int8" => vec!["cpu"],
                _ => vec!["cpu", "cuda"],
            },
            size_bytes: files.iter().map(|w| w.size).sum(),
            files,
            directory: root.join(model["cache_subdir"].as_str().unwrap()).join(rev),
            url: format!("{}/resolve/{rev}", model["repo_url"].as_str().unwrap()),
        });
    }
    packs
}

pub fn by_id(config: &Config, id: &str) -> Result<Pack, String> {
    catalog(config)
        .into_iter()
        .find(|p| p.id == id)
        .ok_or_else(|| "Unknown model pack".into())
}

pub fn tiny_for(config: &Config, language: &str) -> Result<Pack, String> {
    catalog(config)
        .into_iter()
        .find(|p| p.backend == "tinyasr" && p.supports(language))
        .ok_or_else(|| format!("Choose one supported TinyASR language, not '{language}'"))
}

impl Pack {
    pub fn supports(&self, language: &str) -> bool {
        let lang = language.replace('_', "-");
        self.languages.iter().any(|l| l.eq_ignore_ascii_case(&lang))
            || (self.backend != "tinyasr" && language == "auto")
    }

    pub fn selected(&self, config: &Config) -> bool {
        let e = &config.engine;
        if self.backend == "tinyasr" {
            return e.backend == self.backend && self.supports(&e.language);
        }
        let backend = if e.backend == "auto" {
            if config
                .resolve_engine_bin()
                .is_some_and(|p| p.ends_with("inkwisp-native-engine"))
            {
                "native"
            } else {
                "onnx"
            }
        } else {
            &e.backend
        };
        let quant = match (backend, e.quantization.as_str()) {
            ("native", "auto" | "int8" | "q8") => "q8_0",
            ("native", "int4" | "q4") => "q4_k_m",
            ("native", "fp16") => "f16",
            _ => &e.quantization,
        };
        backend == self.backend && quant == self.quantization
    }

    pub fn ready_on_disk(&self) -> bool {
        self.files.iter().all(|f| f.present(&self.directory))
    }

    pub fn verify(&self) -> Result<(), String> {
        for w in &self.files {
            w.verify(&self.directory).map_err(|_| {
                format!(
                    "Missing or damaged {}. Download the pack again.",
                    w.filename
                )
            })?;
        }
        Ok(())
    }

    pub fn configured(
        &self,
        base: &Config,
        language: &str,
        device: &str,
    ) -> Result<Config, String> {
        if !self.supports(language) || !self.devices.contains(&device) {
            return Err("Language or device not supported by that model".into());
        }
        let mut cfg = base.clone();
        if cfg.engine.backend != self.backend {
            cfg.engine.command = None;
        }
        cfg.engine.backend = self.backend.into();
        cfg.engine.language = language.into();
        cfg.engine.quantization.clone_from(&self.quantization);
        cfg.engine.device = device.into();
        if self.backend == "tinyasr" {
            cfg.engine.mode = "clean".into();
        }
        if cfg.resolve_engine_bin().is_none() {
            return Err(format!("Install the {} worker first", self.backend));
        }
        Ok(cfg)
    }

    pub fn download(&self, progress: impl Fn(u64, u64)) -> Result<(), String> {
        if std::env::var("HF_HUB_OFFLINE").as_deref() == Ok("1") {
            return Err("Downloads disabled by HF_HUB_OFFLINE".into());
        }
        fs::create_dir_all(&self.directory).map_err(|e| e.to_string())?;
        let agent: ureq::Agent = ureq::Agent::config_builder()
            .https_only(true)
            .timeout_connect(Some(Duration::from_secs(20)))
            .timeout_recv_body(Some(Duration::from_secs(1800)))
            .timeout_per_read(Some(Duration::from_secs(60)))
            .build()
            .into();
        let mut done = 0;
        for w in &self.files {
            if w.verify(&self.directory).is_err() {
                let url = format!("{}/{}", self.url, w.filename);
                let mut response = agent
                    .get(&url)
                    .call()
                    .map_err(|e| format!("Download failed for {}: {e}", w.filename))?;
                let mut input = response.body_mut().with_config().limit(w.size + 1).reader();
                w.install(&self.directory, &mut input, |n| {
                    progress(done + n, self.size_bytes)
                })
                .map_err(|e| format!("Could not install {}: {e}", w.filename))?;
            }
            done += w.size;
            progress(done, self.size_bytes);
        }
        Ok(())
    }

    /// Only remove files owned solely by this pack. Silero and ONNX metadata
    /// are shared; deleting a pack must never break a different selection.
    fn remove(&self, config: &Config) -> Result<(), String> {
        if self.selected(config) {
            return Err("Switch to another model first".into());
        }
        let others = catalog(config);
        for w in &self.files {
            if !others.iter().any(|p| {
                p.id != self.id
                    && p.directory == self.directory
                    && p.files.iter().any(|o| o.filename == w.filename)
            }) {
                match fs::remove_file(self.directory.join(&w.filename)) {
                    Ok(()) => (),
                    Err(e) if e.kind() == io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e.to_string()),
                }
            }
        }
        Ok(())
    }
}

impl Weight {
    fn present(&self, dir: &Path) -> bool {
        fs::metadata(dir.join(&self.filename)).is_ok_and(|s| s.is_file() && s.len() == self.size)
    }

    // Check both length and SHA-256 while streaming. A partial file is never a pack.
    fn copy_checked(
        &self,
        reader: &mut impl Read,
        writer: &mut impl Write,
        progress: impl Fn(u64),
    ) -> io::Result<()> {
        let mut digest = Context::new(&SHA256);
        let mut bytes = 0;
        let mut buf = [0u8; 65536];
        loop {
            let n = reader.read(&mut buf)?;
            if n == 0 {
                break;
            }
            bytes += n as u64;
            if bytes > self.size {
                return Err(io::Error::other("unexpected download size"));
            }
            digest.update(&buf[..n]);
            writer.write_all(&buf[..n])?;
            progress(bytes);
        }
        let hash: String = digest
            .finish()
            .as_ref()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if bytes != self.size || hash != self.sha256 {
            return Err(io::Error::other("size or SHA-256 mismatch"));
        }
        Ok(())
    }

    fn verify(&self, dir: &Path) -> io::Result<()> {
        let mut source = File::open(dir.join(&self.filename))?;
        self.copy_checked(&mut source, &mut io::sink(), |_| {})
    }

    fn install(
        &self,
        dir: &Path,
        reader: &mut impl Read,
        progress: impl Fn(u64),
    ) -> io::Result<()> {
        let mut staged = tempfile::NamedTempFile::new_in(dir)?;
        self.copy_checked(reader, &mut staged, progress)?;
        staged.as_file().sync_all()?;
        staged.persist(dir.join(&self.filename))?;
        Ok(())
    }
}

#[derive(clap::Subcommand, Debug)]
pub enum ModelCommand {
    /// Show packs, languages, sizes and local availability without networking
    List,
    /// Explicitly fetch and check a pinned pack (JSON progress on stdout)
    Download { id: String },
    /// Verify every file against pinned sizes and SHA-256 digests
    Verify { id: String },
    /// Remove an inactive pack while preserving shared files
    Remove { id: String },
}

pub fn inventory(cfg: &Config) -> Vec<Value> {
    catalog(cfg)
        .iter()
        .map(|pack| {
            let mut row = json!(pack);
            row["installed"] = json!(pack.ready_on_disk());
            row["active"] = json!(pack.selected(cfg));
            row["worker"] = json!(pack
                .configured(cfg, &pack.languages[0], pack.devices[0])
                .is_ok());
            row["download_bytes"] = json!(pack
                .files
                .iter()
                .filter(|w| !w.present(&pack.directory))
                .map(|w| w.size)
                .sum::<u64>());
            row
        })
        .collect()
}

pub fn run(cmd: ModelCommand, cfg: &Config) -> Result<(), String> {
    match cmd {
        ModelCommand::List => println!("{}", json!(inventory(cfg))),
        ModelCommand::Verify { id } => by_id(cfg, &id)?.verify()?,
        ModelCommand::Remove { id } => by_id(cfg, &id)?.remove(cfg)?,
        ModelCommand::Download { id } => {
            let last = std::cell::Cell::new(0);
            by_id(cfg, &id)?.download(|done, total| {
                let percent = 100 * done / total;
                if percent > last.get() {
                    println!(
                        "{}",
                        json!({"received": done, "total": total, "percent": percent})
                    );
                    last.set(percent);
                }
            })?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn catalog_is_unique_and_consistent() {
        let cfg = Config::default();
        let packs = catalog(&cfg);
        let mut codes = std::collections::HashSet::new();
        assert_eq!(packs.len(), 44);
        for p in packs {
            assert!(!p.languages.is_empty() && !p.files.is_empty());
            assert_eq!(p.size_bytes, p.files.iter().map(|w| w.size).sum::<u64>());
            for w in p.files {
                assert_eq!(Path::new(&w.filename).components().count(), 1);
                assert!(w.sha256.len() == 64 && w.sha256.bytes().all(|b| b.is_ascii_hexdigit()));
            }
            if p.backend == "tinyasr" {
                for code in p.languages {
                    assert!(codes.insert(code));
                }
            }
        }
        assert_eq!(tiny_for(&cfg, "te").unwrap().id, "tinyasr-ta-te-kn-ml");
        assert!(tiny_for(&cfg, "auto").is_err());
        assert!(by_id(&cfg, "../bad").is_err());
    }
    #[test]
    fn partial_or_corrupt_data_never_replaces_a_good_file() {
        let tmp = tempfile::tempdir().unwrap();
        let dir = tmp.path();
        let w = Weight {
            filename: "test".into(),
            size: 3,
            sha256: "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad".into(),
        };
        w.install(dir, &mut &b"abc"[..], |_| {}).unwrap();
        for bad in [b"x".as_slice(), b"xyz", b"abcd"] {
            assert!(w.install(dir, &mut &bad[..], |_| {}).is_err());
            assert!(w.verify(dir).is_ok());
        }
        assert_eq!(fs::read_dir(dir).unwrap().count(), 1);
    }
}
