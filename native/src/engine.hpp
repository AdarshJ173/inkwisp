#pragma once

#include "json_lite.hpp"
#include "model_catalog.hpp"

#include <transcribe.h>

#include <atomic>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace inkwisp {

class EngineError : public std::runtime_error {
public:
    EngineError(std::string code, std::string message)
        : std::runtime_error(message), code_(std::move(code)), message_(std::move(message)) {}

    const std::string & code() const noexcept { return code_; }
    const std::string & message() const noexcept { return message_; }

private:
    std::string code_;
    std::string message_;
};

struct DeviceRecord {
    int index = -1;
    transcribe_device_t handle = nullptr;
    std::string name;
    std::string description;
    std::string kind;         // "vulkan", "cuda", "cpu", ...
    std::string device_type;  // "dgpu", "igpu", "cpu", "accel"
    std::string device_id;    // PCI bus id or empty
    std::string device_uuid;  // UUID hex or empty
    uint64_t memory_total = 0;
    uint64_t memory_free = 0;

    std::string normalized_device_label() const {
        if (kind == "vulkan") {
            if (device_type == "igpu") return "vulkan:igpu";
            if (device_type == "dgpu") return "vulkan:dgpu";
            return "vulkan";
        }
        if (kind == "cuda") return "cuda";
        if (kind == "cpu") return "cpu";
        return kind.empty() ? "unknown" : kind;
    }

    std::string provider_label() const {
        std::string prefix;
        if (kind == "vulkan") prefix = "Vulkan";
        else if (kind == "cuda") prefix = "CUDA";
        else if (kind == "cpu") prefix = "CPU";
        else prefix = kind;

        if (!description.empty()) {
            return prefix + " (" + description + ")";
        }
        return prefix;
    }

    JsonValue to_json() const {
        JsonValue obj = JsonValue::make_object();
        obj.set("index", JsonValue::make_int(index));
        obj.set("name", JsonValue::make_string(name));
        obj.set("description", JsonValue::make_string(description));
        obj.set("kind", JsonValue::make_string(kind));
        obj.set("device_type", JsonValue::make_string(device_type));
        obj.set("device", JsonValue::make_string(normalized_device_label()));
        obj.set("provider", JsonValue::make_string(provider_label()));
        if (!device_id.empty()) {
            obj.set("device_id", JsonValue::make_string(device_id));
        }
        if (!device_uuid.empty()) {
            obj.set("device_uuid", JsonValue::make_string(device_uuid));
        }
        obj.set("memory_total_mb", JsonValue::make_double(
            std::round((static_cast<double>(memory_total) / (1024.0 * 1024.0)) * 10.0) / 10.0
        ));
        obj.set("memory_free_mb", JsonValue::make_double(
            std::round((static_cast<double>(memory_free) / (1024.0 * 1024.0)) * 10.0) / 10.0
        ));
        return obj;
    }
};

struct EngineConfig {
    std::string device = "auto";
    std::string quantization = "q8_0";
    std::string language = "en";  // "" means auto
    std::string mode = "clean";
    int threads = 0;              // 0 = auto
    std::string models_dir;       // empty = default_models_root()
};

struct SegmentItem {
    std::string text;
    double start_s = 0.0;
    double end_s = 0.0;
};

struct TranscribeResult {
    std::string text;
    std::string language;
    std::string mode;
    double audio_s = 0.0;
    double infer_ms = 0.0;
    double mel_ms = 0.0;
    double encode_ms = 0.0;
    double decode_ms = 0.0;
    double rtf = 0.0;
    int chunks = 0;
    std::string device;
    std::string provider;
    std::string device_name;
    std::string device_type;
    std::string quantization;
    double rss_mb = 0.0;
    std::vector<SegmentItem> segments;
};

class NativeAsrEngine {
public:
    static void init_runtime_once();
    static std::vector<DeviceRecord> enumerate_devices();
    static JsonValue inspect_info_json(const std::string & models_dir, const std::string & quantization);

    explicit NativeAsrEngine(EngineConfig cfg);
    ~NativeAsrEngine();

    NativeAsrEngine(const NativeAsrEngine &) = delete;
    NativeAsrEngine & operator=(const NativeAsrEngine &) = delete;

    void load(bool warmup = true);
    void unload();

    // Returns true if backend/model reloaded.
    bool update_config(
        const std::optional<std::string> & device,
        const std::optional<std::string> & quantization,
        const std::optional<std::string> & language,  // nullopt = unchanged, "" or "auto" = auto
        const std::optional<std::string> & mode,
        const std::optional<int> & threads
    );

    TranscribeResult transcribe(
        const std::vector<float> & samples,
        const std::optional<std::string> & language_override,
        const std::optional<std::string> & mode_override,
        const std::optional<bool> & verbatim_override,
        bool timestamps,
        std::atomic<bool> & cancel_flag
    );

    bool is_loaded() const noexcept { return model_ != nullptr && session_ != nullptr; }
    double load_ms() const noexcept { return load_ms_; }
    uint64_t requests_served() const noexcept { return requests_served_; }
    const EngineConfig & config() const noexcept { return cfg_; }
    const DeviceRecord & active_device() const noexcept { return active_dev_; }

    JsonValue ready_payload() const;
    JsonValue health_payload() const;

private:
    struct VerifiedDigestCache {
        std::string path;
        uint64_t size = 0;
        int64_t mtime_ns = 0;
        std::string sha256;
    };

    void verify_model_file(const std::string & path, const ModelVariantSpec & spec);
    std::vector<DeviceRecord> select_candidates(const std::string & spec, bool & is_auto_fallback) const;
    int resolve_effective_threads(const DeviceRecord & dev) const;

    EngineConfig cfg_;
    ModelVariantSpec active_variant_{};
    DeviceRecord active_dev_{};
    std::string active_model_path_;
    transcribe_model * model_ = nullptr;
    transcribe_session * session_ = nullptr;
    double load_ms_ = 0.0;
    uint64_t requests_served_ = 0;
    VerifiedDigestCache verified_cache_;
};

}  // namespace inkwisp
