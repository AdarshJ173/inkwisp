#pragma once

#include "util.hpp"

#include <array>
#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <vector>

namespace inkwisp {

constexpr const char * kWorkerVersion = "0.1.0";
constexpr int kProtocolVersion = 1;
constexpr const char * kModelId = "cohere-transcribe-2.0-nano";
constexpr const char * kGgufRepo = "handy-computer/cohere-transcribe-2.0-nano-gguf";
constexpr const char * kGgufRevision = "e964315c3683c5c767418452ccce0819f455ac11";
constexpr const char * kModelSubdir = "cohere-transcribe-2.0-nano-gguf";

struct ModelVariantSpec {
    const char * canonical;
    const char * filename;
    const char * sha256;
    uint64_t size_bytes;
};

inline const std::array<ModelVariantSpec, 4> & model_variants() noexcept {
    static constexpr std::array<ModelVariantSpec, 4> kVariants = {{
        {
            "q8_0",
            "cohere-transcribe-2.0-nano-Q8_0.gguf",
            "2afb16bce03e75f2c25aefc3dbc0eaba8734a98a6ddb3bba50147d6b6fcbcd89",
            527797280ULL,
        },
        {
            "q4_k_m",
            "cohere-transcribe-2.0-nano-Q4_K_M.gguf",
            "96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81",
            334728224ULL,
        },
        {
            "f16",
            "cohere-transcribe-2.0-nano-F16.gguf",
            "05349ae07c7278173f33ee443a6f8e094e13ed2172c63ff4ec7e652696011aa",
            941902880ULL,
        },
        {
            "bf16",
            "cohere-transcribe-2.0-nano-BF16.gguf",
            "990033e5cfc4c819748a7e639e7febd901fa07e29708828a89d638411eb814c8",
            941902880ULL,
        },
    }};
    return kVariants;
}

inline std::optional<ModelVariantSpec> resolve_model_variant(const std::string & raw) {
    const std::string key = to_lower_ascii(trim_ascii(raw));
    const auto & list = model_variants();
    if (key.empty() || key == "auto" || key == "int8" || key == "q8" || key == "q8_0") {
        return list[0];
    }
    if (key == "int4" || key == "q4" || key == "q4_k_m") {
        return list[1];
    }
    if (key == "f16" || key == "fp16") {
        return list[2];
    }
    if (key == "bf16") {
        return list[3];
    }
    return std::nullopt;
}

inline std::string default_models_root() {
    std::string override_dir = trim_ascii(env_or_empty("INKWISP_MODELS_DIR"));
    if (!override_dir.empty()) {
        return override_dir;
    }
    std::string xdg_cache = trim_ascii(env_or_empty("XDG_CACHE_HOME"));
    if (!xdg_cache.empty()) {
        return (std::filesystem::path(xdg_cache) / "inkwisp" / "models").string();
    }
    std::string home = trim_ascii(env_or_empty("HOME"));
    if (!home.empty()) {
        return (std::filesystem::path(home) / ".cache" / "inkwisp" / "models").string();
    }
    return ".cache/inkwisp/models";
}

inline std::string resolve_model_file_path(
    const std::string & models_root,
    const ModelVariantSpec & spec
) {
    namespace fs = std::filesystem;
    fs::path root = models_root.empty() ? fs::path(default_models_root()) : fs::path(models_root);
    fs::path nested = root / kModelSubdir / spec.filename;
    if (fs::exists(nested)) {
        return nested.string();
    }
    fs::path direct = root / spec.filename;
    if (fs::exists(direct)) {
        return direct.string();
    }
    return nested.string();
}

inline const std::vector<std::string> & supported_languages() {
    static const std::vector<std::string> kLangs = {
        "en", "fr", "de", "it", "es", "pt", "el",
        "nl", "pl", "ar", "vi", "zh", "ja", "ko",
    };
    return kLangs;
}

// Normalizes language to "" (auto) or canonical 2-letter code; returns false if unsupported.
inline bool normalize_language(const std::string & raw, std::string & out_canonical, std::string & err_msg) {
    const std::string cleaned = to_lower_ascii(trim_ascii(raw));
    if (cleaned.empty() || cleaned == "auto") {
        out_canonical.clear();
        return true;
    }
    std::string base = cleaned;
    for (char & c : base) {
        if (c == '_') c = '-';
    }
    const size_t dash = base.find('-');
    if (dash != std::string::npos) {
        base = base.substr(0, dash);
    }
    const auto & langs = supported_languages();
    if (std::find(langs.begin(), langs.end(), base) == langs.end()) {
        err_msg = "Unsupported language '" + raw + "' for cohere-transcribe-2.0-nano";
        return false;
    }
    out_canonical = base;
    return true;
}

inline bool normalize_mode(
    const std::optional<std::string> & mode_opt,
    const std::optional<bool> & verbatim_opt,
    std::string & out_mode,
    std::string & err_msg
) {
    if (mode_opt.has_value() && !trim_ascii(*mode_opt).empty()) {
        std::string m = to_lower_ascii(trim_ascii(*mode_opt));
        if (m == "clean" || m == "verbatim") {
            out_mode = m;
            return true;
        }
        err_msg = "Unsupported mode '" + *mode_opt + "'; expected 'clean' or 'verbatim'";
        return false;
    }
    if (verbatim_opt.has_value()) {
        out_mode = *verbatim_opt ? "verbatim" : "clean";
        return true;
    }
    out_mode = "clean";
    return true;
}

}  // namespace inkwisp
