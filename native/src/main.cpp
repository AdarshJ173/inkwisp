#include "audio.hpp"
#include "engine.hpp"
#include "json_lite.hpp"
#include "model_catalog.hpp"
#include "util.hpp"

#include <atomic>
#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <condition_variable>
#include <deque>
#include <iostream>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

namespace inkwisp {

namespace {

constexpr size_t kMaxJsonLineBytes = 96u * 1024u * 1024u;  // allow base64 up to ~64 MB PCM

bool write_all_fd(int fd, const char * data, size_t len) {
    size_t written = 0;
    while (written < len) {
        ssize_t n = ::write(fd, data + written, len - written);
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (n == 0) {
            return false;
        }
        written += static_cast<size_t>(n);
    }
    return true;
}

class ProtoWriter {
public:
    explicit ProtoWriter(int fd) : fd_(fd) {}

    bool emit(const JsonValue & val) {
        std::string line = val.dump();
        line.push_back('\n');
        std::lock_guard<std::mutex> lock(mu_);
        return write_all_fd(fd_, line.data(), line.size());
    }

private:
    int fd_ = -1;
    std::mutex mu_;
};

class StdinReader {
public:
    explicit StdinReader(int fd) : fd_(fd) {
        buf_.reserve(65536);
    }

    // Returns: 1 = got line, 0 = clean EOF, -1 = read error / line too long.
    int read_line(std::string & out_line, size_t max_bytes) {
        out_line.clear();
        while (true) {
            for (size_t i = pos_; i < buf_.size(); ++i) {
                if (buf_[i] == '\n') {
                    size_t len = i - pos_;
                    if (len > 0 && buf_[pos_ + len - 1] == '\r') {
                        --len;
                    }
                    out_line.assign(reinterpret_cast<const char *>(buf_.data() + pos_), len);
                    pos_ = i + 1;
                    compact_if_needed();
                    return 1;
                }
            }
            if (buf_.size() - pos_ > max_bytes) {
                return -1;
            }
            compact_if_needed();
            uint8_t tmp[16384];
            ssize_t n = ::read(fd_, tmp, sizeof(tmp));
            if (n < 0) {
                if (errno == EINTR) continue;
                return -1;
            }
            if (n == 0) {
                if (pos_ < buf_.size()) {
                    size_t len = buf_.size() - pos_;
                    if (len > 0 && buf_[pos_ + len - 1] == '\r') {
                        --len;
                    }
                    out_line.assign(reinterpret_cast<const char *>(buf_.data() + pos_), len);
                    buf_.clear();
                    pos_ = 0;
                    return 1;
                }
                return 0;
            }
            buf_.insert(buf_.end(), tmp, tmp + n);
        }
    }

    bool read_exact(size_t n_bytes, std::vector<uint8_t> & out) {
        out.resize(n_bytes);
        size_t got = 0;

        const size_t avail = buf_.size() - pos_;
        if (avail > 0) {
            const size_t take = std::min(avail, n_bytes);
            std::memcpy(out.data(), buf_.data() + pos_, take);
            pos_ += take;
            got += take;
            compact_if_needed();
        }

        while (got < n_bytes) {
            ssize_t n = ::read(fd_, out.data() + got, n_bytes - got);
            if (n < 0) {
                if (errno == EINTR) continue;
                zeroize_vector(out);
                out.clear();
                return false;
            }
            if (n == 0) {
                zeroize_vector(out);
                out.clear();
                return false;
            }
            got += static_cast<size_t>(n);
        }
        return true;
    }

    // Drain N bytes when payload is oversized or invalid without buffering in RAM.
    bool discard_exact(size_t n_bytes) {
        size_t rem = n_bytes;
        const size_t avail = buf_.size() - pos_;
        if (avail > 0) {
            const size_t take = std::min(avail, rem);
            pos_ += take;
            rem -= take;
            compact_if_needed();
        }
        uint8_t scratch[16384];
        while (rem > 0) {
            const size_t chunk = std::min(rem, sizeof(scratch));
            ssize_t n = ::read(fd_, scratch, chunk);
            if (n < 0) {
                if (errno == EINTR) continue;
                zeroize_bytes(scratch, sizeof(scratch));
                return false;
            }
            if (n == 0) {
                zeroize_bytes(scratch, sizeof(scratch));
                return false;
            }
            rem -= static_cast<size_t>(n);
        }
        zeroize_bytes(scratch, sizeof(scratch));
        return true;
    }

private:
    void compact_if_needed() {
        if (pos_ == 0) return;
        if (pos_ == buf_.size()) {
            buf_.clear();
            pos_ = 0;
        } else if (pos_ >= 65536) {
            buf_.erase(buf_.begin(), buf_.begin() + static_cast<std::ptrdiff_t>(pos_));
            pos_ = 0;
        }
    }

    int fd_ = -1;
    std::vector<uint8_t> buf_;
    size_t pos_ = 0;
};

template <typename T>
struct VectorZeroizer {
    std::vector<T> & ref;
    ~VectorZeroizer() { zeroize_vector(ref); }
};

JsonValue make_error_response(
    const std::optional<JsonValue> & id,
    const std::string & code,
    const std::string & message
) {
    JsonValue obj = JsonValue::make_object();
    if (id.has_value()) {
        obj.set("id", *id);
    }
    obj.set("ok", JsonValue::make_bool(false));
    JsonValue err = JsonValue::make_object();
    err.set("code", JsonValue::make_string(code));
    err.set("message", JsonValue::make_string(message));
    obj.set("error", std::move(err));
    return obj;
}

JsonValue transcribe_result_to_json(
    const std::optional<JsonValue> & id,
    const TranscribeResult & r,
    bool include_segments
) {
    JsonValue obj = JsonValue::make_object();
    if (id.has_value()) {
        obj.set("id", *id);
    }
    obj.set("ok", JsonValue::make_bool(true));
    obj.set("backend", JsonValue::make_string("native"));
    obj.set("text", JsonValue::make_string(r.text));
    obj.set("language", JsonValue::make_string(r.language));
    obj.set("mode", JsonValue::make_string(r.mode));
    obj.set("audio_s", JsonValue::make_double(r.audio_s));
    obj.set("infer_ms", JsonValue::make_double(r.infer_ms));
    obj.set("mel_ms", JsonValue::make_double(r.mel_ms));
    obj.set("encode_ms", JsonValue::make_double(r.encode_ms));
    obj.set("decode_ms", JsonValue::make_double(r.decode_ms));
    obj.set("rtf", JsonValue::make_double(r.rtf));
    obj.set("chunks", JsonValue::make_int(r.chunks));
    obj.set("device", JsonValue::make_string(r.device));
    obj.set("provider", JsonValue::make_string(r.provider));
    obj.set("device_name", JsonValue::make_string(r.device_name));
    obj.set("device_type", JsonValue::make_string(r.device_type));
    obj.set("quantization", JsonValue::make_string(r.quantization));
    obj.set("rss_mb", JsonValue::make_double(r.rss_mb));
    if (include_segments) {
        JsonValue segs = JsonValue::make_array();
        for (const auto & s : r.segments) {
            JsonValue item = JsonValue::make_object();
            item.set("text", JsonValue::make_string(s.text));
            item.set("start_s", JsonValue::make_double(s.start_s));
            item.set("end_s", JsonValue::make_double(s.end_s));
            segs.push_back(std::move(item));
        }
        obj.set("segments", std::move(segs));
    }
    return obj;
}

bool json_id_equals(const JsonValue & a, const JsonValue & b) {
    if (a.type != b.type) {
        if (a.is_number() && b.is_number()) {
            return a.as_int64() == b.as_int64();
        }
        return false;
    }
    switch (a.type) {
        case JsonValue::Type::Int:    return a.int_val == b.int_val;
        case JsonValue::Type::Double: return a.double_val == b.double_val;
        case JsonValue::Type::String: return a.str_val == b.str_val;
        case JsonValue::Type::Null:   return true;
        default:                      return false;
    }
}

struct WorkItem {
    std::string op;
    std::optional<JsonValue> id;
    JsonValue req;
    std::vector<uint8_t> raw_pcm;
    bool has_binary_pcm = false;
    std::atomic<bool> cancelled{false};

    WorkItem() = default;
    WorkItem(const WorkItem &) = delete;
    WorkItem & operator=(const WorkItem &) = delete;
};

struct CliOptions {
    std::string subcommand;
    std::string wav_path;
    EngineConfig cfg;
    bool stdio = false;
    bool allow_file_input = false;
    bool no_warmup = false;
    bool json_output = false;
    bool timestamps = false;
    bool show_help = false;
    bool show_version = false;
};

void print_usage() {
    std::fprintf(
        stderr,
        "Usage: inkwisp-native-engine <command> [options]\n"
        "\n"
        "Commands:\n"
        "  serve --stdio [options]         Run persistent NDJSON + raw PCM worker (protocol v1)\n"
        "  transcribe <wav> [options]      One-shot WAV transcription\n"
        "  info [--json] [options]         Inspect compiled backends, hardware devices, and models\n"
        "  list-devices [--json]           List dynamically discovered compute devices\n"
        "\n"
        "Options:\n"
        "  --device SPEC                   auto | vulkan | vulkan:dgpu | vulkan:igpu |\n"
        "                                  vulkan:amd|nvidia|intel|pci=...|uuid=...|name=... |\n"
        "                                  cuda | cpu (default: auto)\n"
        "  --quantization VARIANT          q8_0 (int8/auto) | q4_k_m (int4) | f16 | bf16 (default: q8_0)\n"
        "  --language CODE                 en | auto | fr | de | it | es | pt | el | nl | pl | ar | vi | zh | ja | ko\n"
        "  --mode MODE                     clean | verbatim (default: clean)\n"
        "  --threads N                     CPU thread count (0 = auto)\n"
        "  --models-dir PATH               External model cache root (overrides INKWISP_MODELS_DIR)\n"
        "  --allow-file-input              Allow wav_path/audio_path requests in serve mode\n"
        "  --no-warmup                     Skip startup warmup inference\n"
        "  --timestamps                    Include word timestamps in transcribe output\n"
        "  --json                          Emit machine-readable JSON output\n"
        "  --version, -V                   Print worker and transcribe.cpp versions\n"
        "  --help, -h                      Show this help message\n"
    );
}

bool take_flag_value(int argc, char ** argv, int & i, const std::string & flag, std::string & val) {
    const std::string arg = argv[i];
    if (arg == flag) {
        if (i + 1 >= argc) {
            std::fprintf(stderr, "error: %s requires a value\n", flag.c_str());
            return false;
        }
        val = argv[++i];
        return true;
    }
    const std::string prefix = flag + "=";
    if (arg.rfind(prefix, 0) == 0) {
        val = arg.substr(prefix.size());
        return true;
    }
    return false;
}

bool is_flag_match(const std::string & arg, const std::string & flag) {
    return arg == flag || arg.rfind(flag + "=", 0) == 0;
}

bool parse_cli(int argc, char ** argv, CliOptions & opts) {
    if (argc <= 1) {
        opts.show_help = true;
        return true;
    }

    int start_idx = 1;
    std::string first = argv[1];
    if (first == "--version" || first == "-V") {
        opts.show_version = true;
        return true;
    }
    if (first == "--help" || first == "-h") {
        opts.show_help = true;
        return true;
    }
    if (first == "serve" || first == "transcribe" || first == "info" || first == "list-devices") {
        opts.subcommand = first;
        start_idx = 2;
    } else if (first == "--list-devices") {
        opts.subcommand = "list-devices";
        start_idx = 2;
    } else {
        std::fprintf(stderr, "error: unknown command '%s'\n", first.c_str());
        return false;
    }

    for (int i = start_idx; i < argc; ++i) {
        const std::string arg = argv[i];
        std::string val;
        if (arg == "-h" || arg == "--help") {
            opts.show_help = true;
            return true;
        }
        if (arg == "-V" || arg == "--version") {
            opts.show_version = true;
            return true;
        }
        if (arg == "--stdio") {
            opts.stdio = true;
        } else if (arg == "--allow-file-input") {
            opts.allow_file_input = true;
        } else if (arg == "--no-warmup") {
            opts.no_warmup = true;
        } else if (arg == "--json") {
            opts.json_output = true;
        } else if (arg == "--timestamps") {
            opts.timestamps = true;
        } else if (is_flag_match(arg, "--device")) {
            if (!take_flag_value(argc, argv, i, "--device", val)) return false;
            opts.cfg.device = val;
        } else if (is_flag_match(arg, "--quantization") || is_flag_match(arg, "--variant")) {
            const std::string flag = is_flag_match(arg, "--quantization") ? "--quantization" : "--variant";
            if (!take_flag_value(argc, argv, i, flag, val)) return false;
            opts.cfg.quantization = val;
        } else if (is_flag_match(arg, "--language")) {
            if (!take_flag_value(argc, argv, i, "--language", val)) return false;
            opts.cfg.language = val;
        } else if (is_flag_match(arg, "--mode")) {
            if (!take_flag_value(argc, argv, i, "--mode", val)) return false;
            opts.cfg.mode = val;
        } else if (is_flag_match(arg, "--threads")) {
            if (!take_flag_value(argc, argv, i, "--threads", val)) return false;
            try {
                opts.cfg.threads = std::stoi(val);
            } catch (...) {
                std::fprintf(stderr, "error: invalid --threads value '%s'\n", val.c_str());
                return false;
            }
        } else if (is_flag_match(arg, "--models-dir")) {
            if (!take_flag_value(argc, argv, i, "--models-dir", val)) return false;
            opts.cfg.models_dir = val;
        } else if (is_flag_match(arg, "--model")) {
            // Accepted for parity with Python worker CLI; only cohere-transcribe-2.0-nano is served.
            if (!take_flag_value(argc, argv, i, "--model", val)) return false;
        } else if (!arg.empty() && arg[0] != '-' && opts.subcommand == "transcribe" && opts.wav_path.empty()) {
            opts.wav_path = arg;
        } else {
            std::fprintf(stderr, "error: unknown option '%s'\n", arg.c_str());
            return false;
        }
    }
    return true;
}

int run_list_devices(bool json_out) {
    NativeAsrEngine::init_runtime_once();
    const auto devices = NativeAsrEngine::enumerate_devices();
    if (json_out) {
        JsonValue root = JsonValue::make_object();
        root.set("ok", JsonValue::make_bool(true));
        root.set("backend", JsonValue::make_string("native"));
        JsonValue arr = JsonValue::make_array();
        for (const auto & d : devices) {
            arr.push_back(d.to_json());
        }
        root.set("devices", std::move(arr));
        std::cout << root.dump() << "\n";
        return 0;
    }
    for (const auto & d : devices) {
        std::printf(
            "  [%d] %-10s (%s, %s): %s",
            d.index,
            d.name.c_str(),
            d.kind.c_str(),
            d.device_type.c_str(),
            d.description.c_str()
        );
        if (!d.device_id.empty()) {
            std::printf(" [pci=%s]", d.device_id.c_str());
        }
        if (d.memory_total > 0) {
            std::printf(" [%.0f MiB]", static_cast<double>(d.memory_total) / (1024.0 * 1024.0));
        }
        std::printf("\n");
    }
    return 0;
}

int run_info(const CliOptions & opts) {
    JsonValue info = NativeAsrEngine::inspect_info_json(opts.cfg.models_dir, opts.cfg.quantization);
    if (opts.json_output) {
        std::cout << info.dump() << "\n";
        return 0;
    }
    std::printf("inkwisp-native-engine %s (transcribe.cpp %s)\n", kWorkerVersion, transcribe_version());
    std::printf("Model: %s (%s @ %s)\n", kModelId, kGgufRepo, kGgufRevision);
    std::printf("Models dir: %s\n", opts.cfg.models_dir.empty() ? default_models_root().c_str() : opts.cfg.models_dir.c_str());
    return run_list_devices(false);
}

int run_transcribe_cli(const CliOptions & opts) {
    if (opts.wav_path.empty()) {
        std::fprintf(stderr, "error: transcribe requires a WAV file path\n");
        return 2;
    }
    try {
        NativeAsrEngine engine(opts.cfg);
        engine.load(!opts.no_warmup);

        std::vector<float> samples;
        VectorZeroizer<float> guard{samples};
        std::string err_code;
        std::string err_msg;
        if (!read_wav_file(opts.wav_path, samples, err_code, err_msg)) {
            if (opts.json_output) {
                std::cout << make_error_response(std::nullopt, err_code, err_msg).dump() << "\n";
            } else {
                std::fprintf(stderr, "error [%s]: %s\n", err_code.c_str(), err_msg.c_str());
            }
            return 1;
        }

        std::atomic<bool> cancel_flag{false};
        TranscribeResult res = engine.transcribe(
            samples,
            std::nullopt,
            std::nullopt,
            std::nullopt,
            opts.timestamps,
            cancel_flag
        );

        if (opts.json_output) {
            JsonValue out = transcribe_result_to_json(std::nullopt, res, opts.timestamps);
            out.set("load_ms", JsonValue::make_double(engine.load_ms()));
            std::cout << out.dump() << "\n";
        } else {
            std::cout << res.text << "\n";
        }
        return 0;
    } catch (const EngineError & e) {
        if (opts.json_output) {
            std::cout << make_error_response(std::nullopt, e.code(), e.message()).dump() << "\n";
        } else {
            std::fprintf(stderr, "error [%s]: %s\n", e.code().c_str(), e.message().c_str());
        }
        return 1;
    } catch (const std::exception & e) {
        if (opts.json_output) {
            std::cout << make_error_response(std::nullopt, "INTERNAL_ERROR", e.what()).dump() << "\n";
        } else {
            std::fprintf(stderr, "error: %s\n", e.what());
        }
        return 1;
    }
}

int run_serve_stdio(const CliOptions & opts) {
    // Isolate protocol stdout from any driver / ggml chatter on fd 1.
    const int proto_fd = ::dup(STDOUT_FILENO);
    if (proto_fd < 0) {
        std::fprintf(stderr, "fatal: failed to dup stdout fd\n");
        return 1;
    }
    ::dup2(STDERR_FILENO, STDOUT_FILENO);
    std::signal(SIGPIPE, SIG_IGN);

    ProtoWriter writer(proto_fd);

    std::unique_ptr<NativeAsrEngine> engine;
    try {
        engine = std::make_unique<NativeAsrEngine>(opts.cfg);
        engine->load(!opts.no_warmup);
    } catch (const EngineError & e) {
        JsonValue fail = JsonValue::make_object();
        fail.set("event", JsonValue::make_string("ready"));
        fail.set("ok", JsonValue::make_bool(false));
        fail.set("protocol_version", JsonValue::make_int(kProtocolVersion));
        fail.set("backend", JsonValue::make_string("native"));
        JsonValue err = JsonValue::make_object();
        err.set("code", JsonValue::make_string(e.code()));
        err.set("message", JsonValue::make_string(e.message()));
        fail.set("error", std::move(err));
        writer.emit(fail);
        ::close(proto_fd);
        return 1;
    } catch (const std::exception & e) {
        JsonValue fail = JsonValue::make_object();
        fail.set("event", JsonValue::make_string("ready"));
        fail.set("ok", JsonValue::make_bool(false));
        fail.set("protocol_version", JsonValue::make_int(kProtocolVersion));
        fail.set("backend", JsonValue::make_string("native"));
        JsonValue err = JsonValue::make_object();
        err.set("code", JsonValue::make_string("MODEL_LOAD_FAILED"));
        err.set("message", JsonValue::make_string(e.what()));
        fail.set("error", std::move(err));
        writer.emit(fail);
        ::close(proto_fd);
        return 1;
    }

    if (!writer.emit(engine->ready_payload())) {
        ::close(proto_fd);
        return 1;
    }

    std::mutex queue_mu;
    std::condition_variable queue_cv;
    std::deque<std::shared_ptr<WorkItem>> queue;
    std::shared_ptr<WorkItem> active_item;
    bool stdin_closed = false;
    bool shutdown_requested = false;

    // Dedicated worker thread runs inference serially while stdin reader handles instant `cancel`.
    std::thread worker([&]() {
        while (true) {
            std::shared_ptr<WorkItem> item;
            {
                std::unique_lock<std::mutex> lock(queue_mu);
                queue_cv.wait(lock, [&]() {
                    return !queue.empty() || stdin_closed || shutdown_requested;
                });
                if (queue.empty()) {
                    if (stdin_closed || shutdown_requested) {
                        break;
                    }
                    continue;
                }
                item = std::move(queue.front());
                queue.pop_front();
                active_item = item;
            }

            VectorZeroizer<uint8_t> pcm_zero_guard{item->raw_pcm};

            const std::string & op = item->op;
            const auto & id = item->id;
            const JsonValue & req = item->req;

            if (op == "shutdown") {
                engine->unload();
                JsonValue resp = JsonValue::make_object();
                if (id.has_value()) resp.set("id", *id);
                resp.set("ok", JsonValue::make_bool(true));
                resp.set("shutdown", JsonValue::make_bool(true));
                writer.emit(resp);
                {
                    std::lock_guard<std::mutex> lock(queue_mu);
                    active_item.reset();
                    shutdown_requested = true;
                }
                break;
            }

            if (op == "health" || op == "ping") {
                JsonValue resp = engine->health_payload();
                if (id.has_value()) {
                    JsonValue wrapped = JsonValue::make_object();
                    wrapped.set("id", *id);
                    for (const auto & kv : resp.obj_val) {
                        wrapped.set(kv.first, kv.second);
                    }
                    writer.emit(wrapped);
                } else {
                    writer.emit(resp);
                }
            } else if (op == "unload") {
                engine->unload();
                JsonValue resp = JsonValue::make_object();
                if (id.has_value()) resp.set("id", *id);
                resp.set("ok", JsonValue::make_bool(true));
                resp.set("loaded", JsonValue::make_bool(false));
                resp.set("rss_mb", JsonValue::make_double(read_process_rss_mib()));
                writer.emit(resp);
            } else if (op == "set_config") {
                try {
                    std::optional<std::string> device;
                    std::optional<std::string> quantization;
                    std::optional<std::string> language;
                    std::optional<std::string> mode;
                    std::optional<int> threads;

                    if (const auto * v = req.find("device"); v && v->is_string()) {
                        device = v->str_val;
                    }
                    if (const auto * v = req.find("quantization"); v && v->is_string()) {
                        quantization = v->str_val;
                    }
                    if (const auto * v = req.find("language")) {
                        if (v->is_null()) language = "";
                        else if (v->is_string()) language = v->str_val;
                        else throw EngineError("INVALID_REQUEST", "'language' must be a string or null");
                    }
                    if (const auto * v = req.find("mode"); v && v->is_string()) {
                        mode = v->str_val;
                    }
                    if (const auto * v = req.find("threads")) {
                        if (v->is_int()) threads = static_cast<int>(v->int_val);
                        else if (!v->is_null()) throw EngineError("INVALID_REQUEST", "'threads' must be an integer");
                    }

                    const bool reloaded = engine->update_config(device, quantization, language, mode, threads);
                    JsonValue resp = JsonValue::make_object();
                    if (id.has_value()) resp.set("id", *id);
                    resp.set("ok", JsonValue::make_bool(true));
                    resp.set("reloaded", JsonValue::make_bool(reloaded));
                    resp.set("backend", JsonValue::make_string("native"));
                    resp.set("device", JsonValue::make_string(engine->active_device().normalized_device_label()));
                    resp.set("provider", JsonValue::make_string(engine->active_device().provider_label()));
                    resp.set("device_name", JsonValue::make_string(engine->active_device().description));
                    resp.set("device_type", JsonValue::make_string(engine->active_device().device_type));
                    resp.set("quantization", JsonValue::make_string(engine->config().quantization));
                    resp.set("language", JsonValue::make_string(
                        engine->config().language.empty() ? "auto" : engine->config().language
                    ));
                    resp.set("mode", JsonValue::make_string(engine->config().mode));
                    resp.set("rss_mb", JsonValue::make_double(read_process_rss_mib()));
                    writer.emit(resp);
                } catch (const EngineError & e) {
                    writer.emit(make_error_response(id, e.code(), e.message()));
                } catch (const std::exception & e) {
                    writer.emit(make_error_response(id, "INTERNAL_ERROR", e.what()));
                }
            } else if (op == "transcribe_pcm") {
                try {
                    if (item->cancelled.load(std::memory_order_acquire)) {
                        throw EngineError("CANCELLED", "Transcription cancelled");
                    }

                    std::string pcm_format = "s16le";
                    if (const auto * v = req.find("pcm_format"); v && v->is_string()) {
                        pcm_format = v->str_val;
                    }
                    int sample_rate = kTargetSampleRate;
                    if (const auto * v = req.find("sample_rate")) {
                        if (!v->is_int()) throw EngineError("INVALID_REQUEST", "'sample_rate' must be an integer");
                        sample_rate = static_cast<int>(v->int_val);
                    }
                    int channels = 1;
                    if (const auto * v = req.find("channels")) {
                        if (!v->is_int()) throw EngineError("INVALID_REQUEST", "'channels' must be an integer");
                        channels = static_cast<int>(v->int_val);
                    }

                    std::vector<uint8_t> b64_bytes;
                    VectorZeroizer<uint8_t> b64_zero_guard{b64_bytes};
                    const uint8_t * pcm_ptr = nullptr;
                    size_t pcm_len = 0;

                    if (item->has_binary_pcm) {
                        pcm_ptr = item->raw_pcm.data();
                        pcm_len = item->raw_pcm.size();
                    } else if (const auto * b64 = req.find("pcm_b64"); b64 && b64->is_string()) {
                        std::string b64_err;
                        if (!base64_decode(b64->str_val, b64_bytes, b64_err)) {
                            throw EngineError("INVALID_REQUEST", b64_err);
                        }
                        if (b64_bytes.size() > kMaxPcmBytes) {
                            throw EngineError("PAYLOAD_TOO_LARGE", "Decoded pcm_b64 exceeds 64000000 byte limit");
                        }
                        pcm_ptr = b64_bytes.data();
                        pcm_len = b64_bytes.size();
                    } else {
                        throw EngineError("INVALID_REQUEST", "transcribe_pcm requires 'pcm_bytes' or 'pcm_b64'");
                    }

                    std::vector<float> samples;
                    VectorZeroizer<float> samples_zero_guard{samples};
                    std::string dec_code;
                    std::string dec_msg;
                    if (!decode_pcm_bytes(pcm_ptr, pcm_len, pcm_format, sample_rate, channels, samples, dec_code, dec_msg)) {
                        throw EngineError(dec_code, dec_msg);
                    }

                    std::optional<std::string> lang_override;
                    if (const auto * v = req.find("language")) {
                        if (v->is_null()) lang_override = "";
                        else if (v->is_string()) lang_override = v->str_val;
                        else throw EngineError("INVALID_REQUEST", "'language' must be a string or null");
                    }
                    std::optional<std::string> mode_override;
                    if (const auto * v = req.find("mode"); v && v->is_string()) {
                        mode_override = v->str_val;
                    }
                    std::optional<bool> verbatim_override;
                    if (const auto * v = req.find("verbatim"); v && v->is_bool()) {
                        verbatim_override = v->bool_val;
                    }
                    bool timestamps = false;
                    if (const auto * v = req.find("timestamps"); v && v->is_bool()) {
                        timestamps = v->bool_val;
                    }

                    TranscribeResult r = engine->transcribe(
                        samples,
                        lang_override,
                        mode_override,
                        verbatim_override,
                        timestamps,
                        item->cancelled
                    );
                    writer.emit(transcribe_result_to_json(id, r, timestamps));
                } catch (const EngineError & e) {
                    writer.emit(make_error_response(id, e.code(), e.message()));
                } catch (const std::exception & e) {
                    writer.emit(make_error_response(id, "INFERENCE_ERROR", e.what()));
                }
            } else if (op == "transcribe") {
                try {
                    if (!opts.allow_file_input) {
                        throw EngineError(
                            "FILE_INPUT_DISABLED",
                            "File-path transcription is disabled in serve mode; pass --allow-file-input to enable"
                        );
                    }
                    if (item->cancelled.load(std::memory_order_acquire)) {
                        throw EngineError("CANCELLED", "Transcription cancelled");
                    }

                    std::string wav_path;
                    if (const auto * v = req.find("wav_path"); v && v->is_string()) {
                        wav_path = v->str_val;
                    } else if (const auto * v2 = req.find("audio_path"); v2 && v2->is_string()) {
                        wav_path = v2->str_val;
                    } else {
                        throw EngineError("INVALID_REQUEST", "transcribe requires 'wav_path' or 'audio_path'");
                    }

                    std::vector<float> samples;
                    VectorZeroizer<float> samples_zero_guard{samples};
                    std::string err_code;
                    std::string err_msg;
                    if (!read_wav_file(wav_path, samples, err_code, err_msg)) {
                        throw EngineError(err_code, err_msg);
                    }

                    std::optional<std::string> lang_override;
                    if (const auto * v = req.find("language")) {
                        if (v->is_null()) lang_override = "";
                        else if (v->is_string()) lang_override = v->str_val;
                        else throw EngineError("INVALID_REQUEST", "'language' must be a string or null");
                    }
                    std::optional<std::string> mode_override;
                    if (const auto * v = req.find("mode"); v && v->is_string()) {
                        mode_override = v->str_val;
                    }
                    std::optional<bool> verbatim_override;
                    if (const auto * v = req.find("verbatim"); v && v->is_bool()) {
                        verbatim_override = v->bool_val;
                    }
                    bool timestamps = false;
                    if (const auto * v = req.find("timestamps"); v && v->is_bool()) {
                        timestamps = v->bool_val;
                    }

                    TranscribeResult r = engine->transcribe(
                        samples,
                        lang_override,
                        mode_override,
                        verbatim_override,
                        timestamps,
                        item->cancelled
                    );
                    writer.emit(transcribe_result_to_json(id, r, timestamps));
                } catch (const EngineError & e) {
                    writer.emit(make_error_response(id, e.code(), e.message()));
                } catch (const std::exception & e) {
                    writer.emit(make_error_response(id, "INFERENCE_ERROR", e.what()));
                }
            } else {
                writer.emit(make_error_response(id, "UNKNOWN_OP", "Unsupported op '" + op + "'"));
            }

            {
                std::lock_guard<std::mutex> lock(queue_mu);
                active_item.reset();
            }
        }
    });

    StdinReader reader(STDIN_FILENO);
    std::string line;
    while (true) {
        const int rc = reader.read_line(line, kMaxJsonLineBytes);
        if (rc == 0) {
            break;  // clean EOF
        }
        if (rc < 0) {
            writer.emit(make_error_response(std::nullopt, "INVALID_JSON", "Failed reading request line from stdin"));
            break;
        }
        if (trim_ascii(line).empty()) {
            continue;
        }

        JsonValue req;
        std::string parse_err;
        if (!parse_json(line, req, parse_err) || !req.is_object()) {
            writer.emit(make_error_response(
                std::nullopt,
                "INVALID_JSON",
                parse_err.empty() ? "Request must be a JSON object" : parse_err
            ));
            continue;
        }

        std::optional<JsonValue> id;
        if (const auto * v = req.find("id")) {
            id = *v;
        }

        std::string op;
        if (const auto * v = req.find("op"); v && v->is_string()) {
            op = to_lower_ascii(trim_ascii(v->str_val));
        } else if (const auto * v2 = req.find("cmd"); v2 && v2->is_string()) {
            op = to_lower_ascii(trim_ascii(v2->str_val));
        }

        if (op == "cancel") {
            std::optional<JsonValue> target_id;
            if (const auto * tv = req.find("target_id"); tv && !tv->is_null()) {
                target_id = *tv;
            }
            bool matched = false;
            {
                std::lock_guard<std::mutex> lock(queue_mu);
                if (active_item) {
                    if (!target_id.has_value() ||
                        (active_item->id.has_value() && json_id_equals(*active_item->id, *target_id))) {
                        active_item->cancelled.store(true, std::memory_order_release);
                        matched = true;
                    }
                }
                for (auto & q : queue) {
                    if (!target_id.has_value() ||
                        (q->id.has_value() && json_id_equals(*q->id, *target_id))) {
                        q->cancelled.store(true, std::memory_order_release);
                        matched = true;
                    }
                }
            }
            JsonValue resp = JsonValue::make_object();
            if (id.has_value()) resp.set("id", *id);
            resp.set("ok", JsonValue::make_bool(true));
            resp.set("cancelled", JsonValue::make_bool(matched));
            if (target_id.has_value()) {
                resp.set("target_id", *target_id);
            }
            writer.emit(resp);
            continue;
        }

        auto item = std::make_shared<WorkItem>();
        item->op = op;
        item->id = id;
        item->req = std::move(req);

        // Read binary PCM frame synchronously on stdin stream so framing never drifts!
        if (op == "transcribe_pcm") {
            if (const auto * pb = item->req.find("pcm_bytes")) {
                if (!pb->is_int() || pb->int_val < 0) {
                    writer.emit(make_error_response(id, "INVALID_REQUEST", "'pcm_bytes' must be a non-negative integer"));
                    continue;
                }
                const uint64_t n_bytes = static_cast<uint64_t>(pb->int_val);
                if (n_bytes > kMaxPcmBytes) {
                    // Drain oversized frame so subsequent requests stay framed, or exit if truncated.
                    const bool drained = reader.discard_exact(static_cast<size_t>(n_bytes));
                    writer.emit(make_error_response(
                        id,
                        "PAYLOAD_TOO_LARGE",
                        "PCM payload exceeds 64000000 byte safety limit"
                    ));
                    if (!drained) {
                        break;
                    }
                    continue;
                }
                if (n_bytes > 0) {
                    if (!reader.read_exact(static_cast<size_t>(n_bytes), item->raw_pcm)) {
                        writer.emit(make_error_response(
                            id,
                            "INVALID_REQUEST",
                            "Unexpected EOF while reading binary PCM payload"
                        ));
                        break;
                    }
                }
                item->has_binary_pcm = true;
            }
        }

        bool is_shutdown = (op == "shutdown");
        {
            std::lock_guard<std::mutex> lock(queue_mu);
            if (is_shutdown && active_item) {
                active_item->cancelled.store(true, std::memory_order_release);
            }
            queue.push_back(std::move(item));
        }
        queue_cv.notify_one();

        if (is_shutdown) {
            break;
        }
    }

    {
        std::lock_guard<std::mutex> lock(queue_mu);
        stdin_closed = true;
        if (active_item) {
            active_item->cancelled.store(true, std::memory_order_release);
        }
    }
    queue_cv.notify_all();
    if (worker.joinable()) {
        worker.join();
    }

    engine->unload();
    ::close(proto_fd);
    return 0;
}

}  // namespace

}  // namespace inkwisp

int main(int argc, char ** argv) {
    inkwisp::CliOptions opts;
    if (!inkwisp::parse_cli(argc, argv, opts)) {
        return 2;
    }
    if (opts.show_version) {
        std::printf("inkwisp-native-engine %s (transcribe.cpp %s)\n",
                    inkwisp::kWorkerVersion, transcribe_version());
        return 0;
    }
    if (opts.show_help) {
        inkwisp::print_usage();
        return 0;
    }
    if (opts.subcommand == "list-devices") {
        return inkwisp::run_list_devices(opts.json_output);
    }
    if (opts.subcommand == "info") {
        return inkwisp::run_info(opts);
    }
    if (opts.subcommand == "transcribe") {
        return inkwisp::run_transcribe_cli(opts);
    }
    if (opts.subcommand == "serve") {
        if (!opts.stdio) {
            std::fprintf(stderr, "error: serve requires --stdio\n");
            return 2;
        }
        return inkwisp::run_serve_stdio(opts);
    }
    inkwisp::print_usage();
    return 2;
}
