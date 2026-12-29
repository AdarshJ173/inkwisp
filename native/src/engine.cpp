#include "engine.hpp"
#include "audio.hpp"
#include "util.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <mutex>
#include <thread>

namespace inkwisp {

namespace {

std::once_flag g_runtime_init_flag;
bool g_verbose_logs = false;
std::mutex g_stderr_mutex;

void native_log_callback(transcribe_log_level level, const char * msg, void *) {
    if (msg == nullptr) {
        return;
    }
    if (!g_verbose_logs &&
        level != TRANSCRIBE_LOG_LEVEL_ERROR &&
        level != TRANSCRIBE_LOG_LEVEL_WARN) {
        return;
    }
    std::lock_guard<std::mutex> lock(g_stderr_mutex);
    const char * tag = "info";
    if (level == TRANSCRIBE_LOG_LEVEL_ERROR) tag = "error";
    else if (level == TRANSCRIBE_LOG_LEVEL_WARN) tag = "warn";
    else if (level == TRANSCRIBE_LOG_LEVEL_DEBUG) tag = "debug";
    std::fprintf(stderr, "[transcribe:%s] %s", tag, msg);
    const size_t n = std::strlen(msg);
    if (n == 0 || msg[n - 1] != '\n') {
        std::fputc('\n', stderr);
    }
    std::fflush(stderr);
}

bool abort_trampoline(void * userdata) {
    if (userdata == nullptr) {
        return false;
    }
    auto * flag = static_cast<std::atomic<bool> *>(userdata);
    return flag->load(std::memory_order_acquire);
}

std::string device_type_to_str(transcribe_device_type t) {
    switch (t) {
        case TRANSCRIBE_DEVICE_TYPE_GPU:   return "dgpu";
        case TRANSCRIBE_DEVICE_TYPE_IGPU:  return "igpu";
        case TRANSCRIBE_DEVICE_TYPE_ACCEL: return "accel";
        case TRANSCRIBE_DEVICE_TYPE_CPU:
        default:                           return "cpu";
    }
}

bool contains_ci(const std::string & haystack, const std::string & needle) {
    return to_lower_ascii(haystack).find(to_lower_ascii(needle)) != std::string::npos;
}

bool matches_vendor(const DeviceRecord & dev, const std::string & vendor) {
    if (vendor == "amd") {
        return contains_ci(dev.description, "amd") || contains_ci(dev.description, "radeon") ||
               contains_ci(dev.description, "radv");
    }
    if (vendor == "nvidia") {
        return contains_ci(dev.description, "nvidia") || contains_ci(dev.description, "geforce") ||
               contains_ci(dev.description, "rtx") || contains_ci(dev.description, "gtx") ||
               contains_ci(dev.description, "quadro") || contains_ci(dev.description, "tesla");
    }
    if (vendor == "intel") {
        return contains_ci(dev.description, "intel") || contains_ci(dev.description, "arc") ||
               contains_ci(dev.description, "iris") || contains_ci(dev.description, "uhd");
    }
    return contains_ci(dev.description, vendor);
}

bool parse_nonneg_int(const std::string & s, int & out) {
    if (s.empty()) return false;
    for (unsigned char c : s) {
        if (!std::isdigit(c)) return false;
    }
    try {
        out = std::stoi(s);
        return out >= 0;
    } catch (...) {
        return false;
    }
}

double round_to(double val, int decimals) {
    double scale = std::pow(10.0, decimals);
    return std::round(val * scale) / scale;
}

}  // namespace

void NativeAsrEngine::init_runtime_once() {
    std::call_once(g_runtime_init_flag, []() {
        // Guarantee strictly offline operation in runtime.
        setenv("HF_HUB_OFFLINE", "1", 1);
        g_verbose_logs = (env_or_empty("INKWISP_NATIVE_VERBOSE") == "1");
        transcribe_log_set(native_log_callback, nullptr);
        (void)transcribe_init_backends_default();
    });
}

std::vector<DeviceRecord> NativeAsrEngine::enumerate_devices() {
    init_runtime_once();
    std::vector<DeviceRecord> out;
    const int count = transcribe_device_count();
    out.reserve(static_cast<size_t>(std::max(0, count)));
    for (int i = 0; i < count; ++i) {
        transcribe_device_t handle = transcribe_device_get(i);
        if (handle == nullptr) {
            continue;
        }
        transcribe_device_info info;
        transcribe_device_info_init(&info);
        if (transcribe_device_get_info(handle, &info) != TRANSCRIBE_OK) {
            continue;
        }
        DeviceRecord rec;
        rec.index = i;
        rec.handle = handle;
        rec.name = info.name ? info.name : "";
        rec.description = info.description ? info.description : "";
        rec.kind = info.kind ? to_lower_ascii(info.kind) : "unknown";
        rec.device_type = device_type_to_str(info.device_type);
        rec.device_id = info.device_id ? info.device_id : "";
        rec.device_uuid = info.device_uuid ? info.device_uuid : "";
        rec.memory_total = info.memory_total;
        rec.memory_free = info.memory_free;
        out.push_back(std::move(rec));
    }
    return out;
}

JsonValue NativeAsrEngine::inspect_info_json(
    const std::string & models_dir,
    const std::string & quantization
) {
    init_runtime_once();
    const auto devices = enumerate_devices();
    const std::string root = models_dir.empty() ? default_models_root() : models_dir;

    JsonValue obj = JsonValue::make_object();
    obj.set("ok", JsonValue::make_bool(true));
    obj.set("backend", JsonValue::make_string("native"));
    obj.set("worker_version", JsonValue::make_string(kWorkerVersion));
    obj.set("protocol_version", JsonValue::make_int(kProtocolVersion));
    obj.set("transcribe_cpp_version", JsonValue::make_string(transcribe_version()));
    obj.set("model", JsonValue::make_string(kModelId));
    obj.set("gguf_repo", JsonValue::make_string(kGgufRepo));
    obj.set("gguf_revision", JsonValue::make_string(kGgufRevision));
    obj.set("models_dir", JsonValue::make_string(root));
    obj.set("offline", JsonValue::make_bool(true));

    JsonValue backends = JsonValue::make_object();
    backends.set("vulkan", JsonValue::make_bool(transcribe_backend_available(TRANSCRIBE_BACKEND_VULKAN)));
    backends.set("cuda", JsonValue::make_bool(transcribe_backend_available(TRANSCRIBE_BACKEND_CUDA)));
    backends.set("cpu", JsonValue::make_bool(transcribe_backend_available(TRANSCRIBE_BACKEND_CPU)));
    obj.set("backends_available", std::move(backends));

    JsonValue dev_arr = JsonValue::make_array();
    for (const auto & d : devices) {
        dev_arr.push_back(d.to_json());
    }
    obj.set("devices", std::move(dev_arr));

    JsonValue variants_obj = JsonValue::make_object();
    for (const auto & spec : model_variants()) {
        const std::string path = resolve_model_file_path(root, spec);
        const bool exists = std::filesystem::exists(path);
        uint64_t fsize = 0;
        if (exists) {
            std::error_code ec;
            fsize = std::filesystem::file_size(path, ec);
        }
        JsonValue v = JsonValue::make_object();
        v.set("filename", JsonValue::make_string(spec.filename));
        v.set("path", JsonValue::make_string(path));
        v.set("installed", JsonValue::make_bool(exists && fsize == spec.size_bytes));
        v.set("size_bytes", JsonValue::make_int(static_cast<int64_t>(spec.size_bytes)));
        v.set("sha256", JsonValue::make_string(spec.sha256));
        variants_obj.set(spec.canonical, std::move(v));
    }
    obj.set("variants", std::move(variants_obj));

    auto resolved = resolve_model_variant(quantization);
    if (resolved.has_value()) {
        const std::string mpath = resolve_model_file_path(root, *resolved);
        obj.set("selected_quantization", JsonValue::make_string(resolved->canonical));
        obj.set("selected_model_path", JsonValue::make_string(mpath));
        obj.set("selected_model_installed", JsonValue::make_bool(std::filesystem::exists(mpath)));
    }
    return obj;
}

NativeAsrEngine::NativeAsrEngine(EngineConfig cfg) : cfg_(std::move(cfg)) {
    init_runtime_once();

    auto variant = resolve_model_variant(cfg_.quantization);
    if (!variant.has_value()) {
        throw EngineError(
            "INVALID_REQUEST",
            "Unsupported quantization '" + cfg_.quantization +
            "'; expected one of q8_0 (int8/auto), q4_k_m (int4), f16 (fp16), bf16"
        );
    }
    active_variant_ = *variant;
    cfg_.quantization = active_variant_.canonical;

    std::string norm_lang;
    std::string lang_err;
    if (!normalize_language(cfg_.language, norm_lang, lang_err)) {
        throw EngineError("UNSUPPORTED_LANGUAGE", lang_err);
    }
    cfg_.language = norm_lang;

    std::string norm_mode;
    std::string mode_err;
    if (!normalize_mode(cfg_.mode, std::nullopt, norm_mode, mode_err)) {
        throw EngineError("UNSUPPORTED_MODE", mode_err);
    }
    cfg_.mode = norm_mode;

    if (cfg_.models_dir.empty()) {
        cfg_.models_dir = default_models_root();
    }
}

NativeAsrEngine::~NativeAsrEngine() {
    unload();
}

void NativeAsrEngine::unload() {
    if (session_ != nullptr) {
        transcribe_session_free(session_);
        session_ = nullptr;
    }
    if (model_ != nullptr) {
        transcribe_model_free(model_);
        model_ = nullptr;
    }
}

void NativeAsrEngine::verify_model_file(const std::string & path, const ModelVariantSpec & spec) {
    namespace fs = std::filesystem;
    std::error_code ec;
    if (!fs::exists(path, ec) || !fs::is_regular_file(path, ec)) {
        throw EngineError(
            "MODEL_NOT_INSTALLED",
            "Model file not found at '" + path + "'. Run ./native/fetch-models.sh --variant " +
            std::string(spec.canonical) + " to install and verify it offline."
        );
    }

    const uint64_t fsize = fs::file_size(path, ec);
    if (ec || fsize != spec.size_bytes) {
        throw EngineError(
            "CHECKSUM_MISMATCH",
            "Model file size mismatch for '" + path + "': got " + std::to_string(fsize) +
            " bytes, expected " + std::to_string(spec.size_bytes)
        );
    }

    const auto ftime = fs::last_write_time(path, ec);
    const int64_t mtime_ns = ec ? 0 : static_cast<int64_t>(ftime.time_since_epoch().count());

    if (verified_cache_.path == path &&
        verified_cache_.size == fsize &&
        verified_cache_.mtime_ns == mtime_ns &&
        verified_cache_.sha256 == spec.sha256) {
        return;
    }

    std::string digest;
    uint64_t hashed_size = 0;
    std::string hash_err;
    if (!sha256_file_hex(path, digest, hashed_size, hash_err)) {
        throw EngineError("MODEL_LOAD_FAILED", hash_err);
    }
    if (hashed_size != spec.size_bytes || digest != spec.sha256) {
        throw EngineError(
            "CHECKSUM_MISMATCH",
            "SHA-256 verification failed for '" + path + "': got " + digest +
            ", expected " + std::string(spec.sha256)
        );
    }

    verified_cache_.path = path;
    verified_cache_.size = hashed_size;
    verified_cache_.mtime_ns = mtime_ns;
    verified_cache_.sha256 = digest;
}

std::vector<DeviceRecord> NativeAsrEngine::select_candidates(
    const std::string & raw_spec,
    bool & is_auto_fallback
) const {
    const auto all = enumerate_devices();
    if (all.empty()) {
        throw EngineError("BACKEND_ERROR", "No compute devices registered in native transcribe runtime");
    }

    const std::string spec = to_lower_ascii(trim_ascii(raw_spec));
    is_auto_fallback = (spec.empty() || spec == "auto");

    std::vector<DeviceRecord> out;
    auto push_matching = [&](auto pred) {
        for (const auto & d : all) {
            if (pred(d)) {
                bool dup = false;
                for (const auto & existing : out) {
                    if (existing.index == d.index) {
                        dup = true;
                        break;
                    }
                }
                if (!dup) {
                    out.push_back(d);
                }
            }
        }
    };

    if (is_auto_fallback) {
        // Portable priority: discrete Vulkan -> CUDA -> integrated Vulkan -> any other GPU -> CPU.
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan" && d.device_type == "dgpu"; });
        push_matching([](const DeviceRecord & d) { return d.kind == "cuda"; });
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan" && d.device_type == "igpu"; });
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan"; });
        push_matching([](const DeviceRecord & d) { return d.device_type == "dgpu" || d.device_type == "igpu"; });
        push_matching([](const DeviceRecord & d) { return d.kind == "cpu"; });
        if (out.empty()) {
            out = all;
        }
        return out;
    }

    if (spec == "cpu" || spec == "native-cpu") {
        push_matching([](const DeviceRecord & d) { return d.kind == "cpu"; });
        if (out.empty()) {
            throw EngineError("BACKEND_ERROR", "No CPU compute device registered");
        }
        return out;
    }

    if (spec == "vulkan" || spec == "native-vulkan") {
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan" && d.device_type == "dgpu"; });
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan" && d.device_type == "igpu"; });
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan"; });
        if (out.empty()) {
            throw EngineError(
                "BACKEND_ERROR",
                "Requested Vulkan backend, but no Vulkan compute device is available"
            );
        }
        return out;
    }

    if (spec == "vulkan:dgpu" || spec == "dgpu") {
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan" && d.device_type == "dgpu"; });
        if (out.empty()) {
            throw EngineError(
                "BACKEND_ERROR",
                "Requested discrete Vulkan GPU ('" + raw_spec + "'), but none was detected"
            );
        }
        return out;
    }

    if (spec == "vulkan:igpu" || spec == "igpu") {
        push_matching([](const DeviceRecord & d) { return d.kind == "vulkan" && d.device_type == "igpu"; });
        if (out.empty()) {
            throw EngineError(
                "BACKEND_ERROR",
                "Requested integrated Vulkan GPU ('" + raw_spec + "'), but none was detected"
            );
        }
        return out;
    }

    if (spec.rfind("vulkan:", 0) == 0) {
        const std::string sub = spec.substr(7);
        int ord = -1;
        if (sub.rfind("pci=", 0) == 0) {
            const std::string pci = sub.substr(4);
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "vulkan" && to_lower_ascii(d.device_id) == pci;
            });
        } else if (sub.rfind("uuid=", 0) == 0) {
            const std::string uuid = sub.substr(5);
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "vulkan" && to_lower_ascii(d.device_uuid) == uuid;
            });
        } else if (sub.rfind("name=", 0) == 0) {
            const std::string name_sub = sub.substr(5);
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "vulkan" && contains_ci(d.description, name_sub);
            });
        } else if (parse_nonneg_int(sub, ord)) {
            std::vector<DeviceRecord> vks;
            for (const auto & d : all) {
                if (d.kind == "vulkan") vks.push_back(d);
            }
            if (ord >= 0 && static_cast<size_t>(ord) < vks.size()) {
                out.push_back(vks[static_cast<size_t>(ord)]);
            }
        } else {
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "vulkan" && matches_vendor(d, sub);
            });
        }
        if (out.empty()) {
            throw EngineError(
                "BACKEND_ERROR",
                "No Vulkan device matched selector '" + raw_spec + "'"
            );
        }
        return out;
    }

    if (spec == "cuda" || spec == "native-cuda") {
        push_matching([](const DeviceRecord & d) { return d.kind == "cuda"; });
        if (out.empty()) {
            throw EngineError(
                "BACKEND_ERROR",
                "Requested CUDA backend, but no CUDA device is available"
            );
        }
        return out;
    }

    if (spec.rfind("cuda:", 0) == 0) {
        const std::string sub = spec.substr(5);
        int ord = -1;
        if (sub.rfind("pci=", 0) == 0) {
            const std::string pci = sub.substr(4);
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "cuda" && to_lower_ascii(d.device_id) == pci;
            });
        } else if (sub.rfind("uuid=", 0) == 0) {
            const std::string uuid = sub.substr(5);
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "cuda" && to_lower_ascii(d.device_uuid) == uuid;
            });
        } else if (parse_nonneg_int(sub, ord)) {
            std::vector<DeviceRecord> cus;
            for (const auto & d : all) {
                if (d.kind == "cuda") cus.push_back(d);
            }
            if (ord >= 0 && static_cast<size_t>(ord) < cus.size()) {
                out.push_back(cus[static_cast<size_t>(ord)]);
            }
        } else {
            push_matching([&](const DeviceRecord & d) {
                return d.kind == "cuda" && contains_ci(d.description, sub);
            });
        }
        if (out.empty()) {
            throw EngineError(
                "BACKEND_ERROR",
                "No CUDA device matched selector '" + raw_spec + "'"
            );
        }
        return out;
    }

    if (spec.rfind("device:", 0) == 0) {
        int idx = -1;
        if (!parse_nonneg_int(spec.substr(7), idx)) {
            throw EngineError("INVALID_REQUEST", "Invalid device index in '" + raw_spec + "'");
        }
        push_matching([idx](const DeviceRecord & d) { return d.index == idx; });
        if (out.empty()) {
            throw EngineError("BACKEND_ERROR", "Device index out of range: '" + raw_spec + "'");
        }
        return out;
    }

    throw EngineError(
        "INVALID_REQUEST",
        "Unsupported device selector '" + raw_spec +
        "'; expected auto, vulkan, vulkan:dgpu, vulkan:igpu, vulkan:amd|nvidia|intel|pci=...|uuid=...|name=..., cuda, or cpu"
    );
}

int NativeAsrEngine::resolve_effective_threads(const DeviceRecord & dev) const {
    if (cfg_.threads > 0) {
        return cfg_.threads;
    }
    if (dev.kind == "cpu") {
        unsigned int hw = std::thread::hardware_concurrency();
        if (hw == 0) return 4;
        return static_cast<int>(std::min<unsigned int>(8u, std::max<unsigned int>(1u, hw / 2u)));
    }
    return 4;
}

void NativeAsrEngine::load(bool warmup) {
    unload();

    const std::string model_path = resolve_model_file_path(cfg_.models_dir, active_variant_);
    verify_model_file(model_path, active_variant_);

    bool is_auto_fallback = false;
    const auto candidates = select_candidates(cfg_.device, is_auto_fallback);

    std::string last_err;
    const double t0 = monotonic_ms();

    for (const auto & cand : candidates) {
        transcribe_model_load_params lp;
        transcribe_model_load_params_init(&lp);
        lp.device = cand.handle;
        lp.no_mmap = false;
        lp.metadata_only = false;

        transcribe_model * m = nullptr;
        transcribe_status st = transcribe_model_load_file(model_path.c_str(), &lp, &m);
        if (st != TRANSCRIBE_OK || m == nullptr) {
            last_err = "Failed loading model on " + cand.provider_label() + ": " +
                       std::string(transcribe_status_string(st));
            if (!is_auto_fallback) {
                throw EngineError("BACKEND_ERROR", last_err);
            }
            continue;
        }

        transcribe_session_params sp;
        transcribe_session_params_init(&sp);
        sp.n_threads = resolve_effective_threads(cand);
        sp.kv_type = TRANSCRIBE_KV_TYPE_AUTO;

        transcribe_session * s = nullptr;
        st = transcribe_session_init(m, &sp, &s);
        if (st != TRANSCRIBE_OK || s == nullptr) {
            transcribe_model_free(m);
            last_err = "Failed initializing session on " + cand.provider_label() + ": " +
                       std::string(transcribe_status_string(st));
            if (!is_auto_fallback) {
                throw EngineError("BACKEND_ERROR", last_err);
            }
            continue;
        }

        model_ = m;
        session_ = s;
        active_dev_ = cand;
        active_model_path_ = model_path;

        if (warmup) {
            // Prime GPU shader pipelines / KV buffers with 0.25 s silence.
            std::vector<float> warm_pcm(4000, 0.0f);
            transcribe_run_params rp;
            transcribe_run_params_init(&rp);
            rp.task = TRANSCRIBE_TASK_TRANSCRIBE;
            rp.timestamps = TRANSCRIBE_TIMESTAMPS_NONE;
            rp.transcript_style = (cfg_.mode == "verbatim")
                ? TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM
                : TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN;
            rp.language = cfg_.language.empty() ? nullptr : cfg_.language.c_str();
            transcribe_status wst = transcribe_run(
                session_,
                warm_pcm.data(),
                static_cast<int>(warm_pcm.size()),
                &rp
            );
            if (wst != TRANSCRIBE_OK) {
                last_err = "Warmup failed on " + cand.provider_label() + ": " +
                           std::string(transcribe_status_string(wst));
                unload();
                if (!is_auto_fallback) {
                    throw EngineError("BACKEND_ERROR", last_err);
                }
                continue;
            }
        }

        load_ms_ = round_to(monotonic_ms() - t0, 2);
        return;
    }

    throw EngineError(
        "BACKEND_ERROR",
        last_err.empty() ? "All candidate compute backends failed to initialize" : last_err
    );
}

bool NativeAsrEngine::update_config(
    const std::optional<std::string> & device,
    const std::optional<std::string> & quantization,
    const std::optional<std::string> & language,
    const std::optional<std::string> & mode,
    const std::optional<int> & threads
) {
    EngineConfig next = cfg_;
    ModelVariantSpec next_variant = active_variant_;

    if (device.has_value() && !trim_ascii(*device).empty()) {
        next.device = trim_ascii(*device);
    }
    if (quantization.has_value() && !trim_ascii(*quantization).empty()) {
        auto v = resolve_model_variant(*quantization);
        if (!v.has_value()) {
            throw EngineError("INVALID_REQUEST", "Unsupported quantization '" + *quantization + "'");
        }
        next_variant = *v;
        next.quantization = next_variant.canonical;
    }
    if (language.has_value()) {
        std::string norm_lang;
        std::string err;
        if (!normalize_language(*language, norm_lang, err)) {
            throw EngineError("UNSUPPORTED_LANGUAGE", err);
        }
        next.language = norm_lang;
    }
    if (mode.has_value() && !trim_ascii(*mode).empty()) {
        std::string norm_mode;
        std::string err;
        if (!normalize_mode(*mode, std::nullopt, norm_mode, err)) {
            throw EngineError("UNSUPPORTED_MODE", err);
        }
        next.mode = norm_mode;
    }
    if (threads.has_value()) {
        if (*threads < 0) {
            throw EngineError("INVALID_REQUEST", "threads must be >= 0");
        }
        next.threads = *threads;
    }

    // Validate device selector upfront before mutating state.
    bool dummy_auto = false;
    (void)select_candidates(next.device, dummy_auto);

    const bool needs_reload =
        !is_loaded() ||
        next.device != cfg_.device ||
        next.quantization != cfg_.quantization ||
        next.threads != cfg_.threads;

    cfg_ = next;
    active_variant_ = next_variant;

    if (needs_reload) {
        load(true);
        return true;
    }
    return false;
}

TranscribeResult NativeAsrEngine::transcribe(
    const std::vector<float> & samples,
    const std::optional<std::string> & language_override,
    const std::optional<std::string> & mode_override,
    const std::optional<bool> & verbatim_override,
    bool timestamps,
    std::atomic<bool> & cancel_flag
) {
    if (!is_loaded()) {
        load(true);
    }

    std::string eff_lang = cfg_.language;
    if (language_override.has_value()) {
        std::string err;
        if (!normalize_language(*language_override, eff_lang, err)) {
            throw EngineError("UNSUPPORTED_LANGUAGE", err);
        }
    }

    std::string eff_mode = cfg_.mode;
    if (mode_override.has_value() || verbatim_override.has_value()) {
        std::string err;
        if (!normalize_mode(mode_override, verbatim_override, eff_mode, err)) {
            throw EngineError("UNSUPPORTED_MODE", err);
        }
    }

    const double audio_s = static_cast<double>(samples.size()) / static_cast<double>(kTargetSampleRate);

    TranscribeResult res;
    res.language = eff_lang.empty() ? "auto" : eff_lang;
    res.mode = eff_mode;
    res.audio_s = round_to(audio_s, 4);
    res.device = active_dev_.normalized_device_label();
    res.provider = active_dev_.provider_label();
    res.device_name = active_dev_.description;
    res.device_type = active_dev_.device_type;
    res.quantization = cfg_.quantization;

    if (cancel_flag.load(std::memory_order_acquire)) {
        throw EngineError("CANCELLED", "Transcription cancelled");
    }

    // Safe guard for < 100 ms clips or exact digital silence.
    if (audio_s < kMinAudioSeconds || is_digital_silence(samples)) {
        ++requests_served_;
        res.text.clear();
        res.infer_ms = 0.0;
        res.rtf = 0.0;
        res.chunks = 0;
        res.rss_mb = read_process_rss_mib();
        return res;
    }

    transcribe_set_abort_callback(session_, abort_trampoline, &cancel_flag);
    transcribe_reset_timings(session_);

    transcribe_run_params rp;
    transcribe_run_params_init(&rp);
    rp.task = TRANSCRIBE_TASK_TRANSCRIBE;
    rp.timestamps = timestamps ? TRANSCRIBE_TIMESTAMPS_AUTO : TRANSCRIBE_TIMESTAMPS_NONE;
    rp.transcript_style = (eff_mode == "verbatim")
        ? TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM
        : TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN;
    rp.language = eff_lang.empty() ? nullptr : eff_lang.c_str();

    const double t0 = monotonic_ms();
    const transcribe_status st = transcribe_run(
        session_,
        samples.data(),
        static_cast<int>(samples.size()),
        &rp
    );
    const double infer_ms = monotonic_ms() - t0;

    transcribe_set_abort_callback(session_, nullptr, nullptr);

    if (st == TRANSCRIBE_ERR_ABORTED || transcribe_was_aborted(session_) ||
        cancel_flag.load(std::memory_order_acquire)) {
        throw EngineError("CANCELLED", "Transcription cancelled");
    }
    if (st == TRANSCRIBE_ERR_UNSUPPORTED_LANGUAGE) {
        throw EngineError("UNSUPPORTED_LANGUAGE", "Model rejected language '" + res.language + "'");
    }
    if (st == TRANSCRIBE_ERR_BACKEND) {
        throw EngineError("BACKEND_ERROR", "Native backend error during inference");
    }
    if (st != TRANSCRIBE_OK) {
        throw EngineError(
            "INFERENCE_ERROR",
            "ASR inference failed: " + std::string(transcribe_status_string(st))
        );
    }

    const char * raw_text = transcribe_full_text(session_);
    res.text = raw_text ? trim_ascii(std::string(raw_text)) : std::string();

    if (eff_lang.empty()) {
        const char * det = transcribe_detected_language(session_);
        if (det != nullptr && det[0] != '\0') {
            res.language = det;
        }
    }

    transcribe_timings tm;
    transcribe_timings_init(&tm);
    if (transcribe_get_timings(session_, &tm) == TRANSCRIBE_OK) {
        res.mel_ms = round_to(tm.mel_ms, 2);
        res.encode_ms = round_to(tm.encode_ms, 2);
        res.decode_ms = round_to(tm.decode_ms, 2);
    }

    const int n_segs = transcribe_n_segments(session_);
    res.chunks = std::max(1, n_segs);

    if (timestamps) {
        const int n_words = transcribe_n_words(session_);
        if (n_words > 0) {
            res.segments.reserve(static_cast<size_t>(n_words));
            for (int i = 0; i < n_words; ++i) {
                transcribe_word w;
                transcribe_word_init(&w);
                if (transcribe_get_word(session_, i, &w) == TRANSCRIBE_OK && w.text != nullptr) {
                    SegmentItem item;
                    item.text = w.text;
                    item.start_s = round_to(static_cast<double>(w.t0_ms) / 1000.0, 3);
                    item.end_s = round_to(static_cast<double>(w.t1_ms) / 1000.0, 3);
                    res.segments.push_back(std::move(item));
                }
            }
        } else if (n_segs > 0) {
            res.segments.reserve(static_cast<size_t>(n_segs));
            for (int i = 0; i < n_segs; ++i) {
                transcribe_segment seg;
                transcribe_segment_init(&seg);
                if (transcribe_get_segment(session_, i, &seg) == TRANSCRIBE_OK && seg.text != nullptr) {
                    SegmentItem item;
                    item.text = seg.text;
                    item.start_s = round_to(static_cast<double>(seg.t0_ms) / 1000.0, 3);
                    item.end_s = round_to(static_cast<double>(seg.t1_ms) / 1000.0, 3);
                    res.segments.push_back(std::move(item));
                }
            }
        }
    }

    res.infer_ms = round_to(infer_ms, 2);
    res.rtf = (audio_s > 0.0) ? round_to((infer_ms / 1000.0) / audio_s, 4) : 0.0;
    res.rss_mb = read_process_rss_mib();
    ++requests_served_;
    return res;
}

JsonValue NativeAsrEngine::ready_payload() const {
    JsonValue obj = JsonValue::make_object();
    obj.set("event", JsonValue::make_string("ready"));
    obj.set("ok", JsonValue::make_bool(true));
    obj.set("protocol_version", JsonValue::make_int(kProtocolVersion));
    obj.set("worker_version", JsonValue::make_string(kWorkerVersion));
    obj.set("backend", JsonValue::make_string("native"));
    obj.set("model", JsonValue::make_string(kModelId));
    obj.set("device", JsonValue::make_string(active_dev_.normalized_device_label()));
    obj.set("provider", JsonValue::make_string(active_dev_.provider_label()));
    obj.set("device_name", JsonValue::make_string(active_dev_.description));
    obj.set("device_type", JsonValue::make_string(active_dev_.device_type));
    obj.set("quantization", JsonValue::make_string(cfg_.quantization));
    obj.set("language", JsonValue::make_string(cfg_.language.empty() ? "auto" : cfg_.language));
    obj.set("mode", JsonValue::make_string(cfg_.mode));
    obj.set("load_ms", JsonValue::make_double(load_ms_));
    obj.set("rss_mb", JsonValue::make_double(read_process_rss_mib()));
    obj.set("offline", JsonValue::make_bool(true));
    return obj;
}

JsonValue NativeAsrEngine::health_payload() const {
    JsonValue obj = JsonValue::make_object();
    obj.set("ok", JsonValue::make_bool(true));
    obj.set("loaded", JsonValue::make_bool(is_loaded()));
    obj.set("backend", JsonValue::make_string("native"));
    obj.set("model", JsonValue::make_string(kModelId));
    obj.set("device", JsonValue::make_string(active_dev_.normalized_device_label()));
    obj.set("provider", JsonValue::make_string(active_dev_.provider_label()));
    obj.set("device_name", JsonValue::make_string(active_dev_.description));
    obj.set("device_type", JsonValue::make_string(active_dev_.device_type));
    obj.set("quantization", JsonValue::make_string(cfg_.quantization));
    obj.set("language", JsonValue::make_string(cfg_.language.empty() ? "auto" : cfg_.language));
    obj.set("mode", JsonValue::make_string(cfg_.mode));
    obj.set("rss_mb", JsonValue::make_double(read_process_rss_mib()));
    obj.set("requests_served", JsonValue::make_int(static_cast<int64_t>(requests_served_)));
    return obj;
}

}  // namespace inkwisp
