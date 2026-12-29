#pragma once

#include "util.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

namespace inkwisp {

constexpr int kTargetSampleRate = 16000;
constexpr double kMinAudioSeconds = 0.10;
constexpr size_t kMaxPcmBytes = 64u * 1000u * 1000u;

inline bool is_digital_silence(const std::vector<float> & samples, float peak_threshold = 1e-6f) noexcept {
    if (samples.empty()) {
        return true;
    }
    float peak = 0.0f;
    for (float v : samples) {
        float a = std::fabs(v);
        if (a > peak) {
            peak = a;
            if (peak >= peak_threshold) {
                return false;
            }
        }
    }
    return peak < peak_threshold;
}

inline std::vector<float> resample_linear(
    const std::vector<float> & input,
    int src_rate,
    int dst_rate
) {
    if (input.empty() || src_rate <= 0 || dst_rate <= 0 || src_rate == dst_rate) {
        return input;
    }
    const double ratio = static_cast<double>(dst_rate) / static_cast<double>(src_rate);
    const size_t out_len = std::max<size_t>(
        1,
        static_cast<size_t>(std::llround(static_cast<double>(input.size()) * ratio))
    );
    std::vector<float> out(out_len);
    if (input.size() == 1) {
        std::fill(out.begin(), out.end(), input[0]);
        return out;
    }
    const double step = static_cast<double>(input.size() - 1) / static_cast<double>(out_len - 1);
    for (size_t i = 0; i < out_len; ++i) {
        const double pos = static_cast<double>(i) * step;
        const size_t idx0 = static_cast<size_t>(pos);
        const size_t idx1 = std::min(idx0 + 1, input.size() - 1);
        const float frac = static_cast<float>(pos - static_cast<double>(idx0));
        out[i] = input[idx0] * (1.0f - frac) + input[idx1] * frac;
    }
    return out;
}

inline bool decode_pcm_bytes(
    const uint8_t * raw,
    size_t len,
    const std::string & pcm_format,
    int sample_rate,
    int channels,
    std::vector<float> & out,
    std::string & err_code,
    std::string & err_msg
) {
    out.clear();
    const std::string fmt = to_lower_ascii(trim_ascii(pcm_format));
    if (fmt != "s16le" && fmt != "f32le") {
        err_code = "INVALID_REQUEST";
        err_msg = "Unsupported pcm_format '" + pcm_format + "'; expected 's16le' or 'f32le'";
        return false;
    }
    if (sample_rate <= 0 || sample_rate > 384000) {
        err_code = "INVALID_REQUEST";
        err_msg = "Invalid sample_rate: " + std::to_string(sample_rate);
        return false;
    }
    if (channels < 1 || channels > 16) {
        err_code = "INVALID_REQUEST";
        err_msg = "Invalid channels: " + std::to_string(channels);
        return false;
    }
    if (len > kMaxPcmBytes) {
        err_code = "PAYLOAD_TOO_LARGE";
        err_msg = "PCM payload exceeds 64000000 byte safety limit";
        return false;
    }

    const size_t sample_bytes = (fmt == "s16le") ? 2u : 4u;
    const size_t frame_bytes = sample_bytes * static_cast<size_t>(channels);
    if ((len % frame_bytes) != 0) {
        err_code = "INVALID_REQUEST";
        err_msg = "PCM byte length is not aligned to frame size";
        return false;
    }
    const size_t n_frames = len / frame_bytes;
    if (n_frames == 0) {
        return true;
    }

    std::vector<float> mono(n_frames);
    const float inv_channels = 1.0f / static_cast<float>(channels);

    if (fmt == "s16le") {
        constexpr float kScale = 1.0f / 32768.0f;
        for (size_t f = 0; f < n_frames; ++f) {
            float sum = 0.0f;
            for (int c = 0; c < channels; ++c) {
                const size_t off = (f * static_cast<size_t>(channels) + static_cast<size_t>(c)) * 2u;
                int16_t s = static_cast<int16_t>(
                    static_cast<uint16_t>(raw[off]) |
                    (static_cast<uint16_t>(raw[off + 1]) << 8)
                );
                sum += static_cast<float>(s) * kScale;
            }
            mono[f] = sum * inv_channels;
        }
    } else {
        for (size_t f = 0; f < n_frames; ++f) {
            float sum = 0.0f;
            for (int c = 0; c < channels; ++c) {
                const size_t off = (f * static_cast<size_t>(channels) + static_cast<size_t>(c)) * 4u;
                uint32_t bits = static_cast<uint32_t>(raw[off]) |
                                (static_cast<uint32_t>(raw[off + 1]) << 8) |
                                (static_cast<uint32_t>(raw[off + 2]) << 16) |
                                (static_cast<uint32_t>(raw[off + 3]) << 24);
                float val = 0.0f;
                std::memcpy(&val, &bits, sizeof(float));
                if (!std::isfinite(val)) {
                    val = 0.0f;
                }
                sum += val;
            }
            mono[f] = sum * inv_channels;
        }
    }

    if (sample_rate == kTargetSampleRate) {
        out = std::move(mono);
    } else {
        out = resample_linear(mono, sample_rate, kTargetSampleRate);
        zeroize_vector(mono);
    }
    return true;
}

inline uint16_t read_u16_le(const uint8_t * p) noexcept {
    return static_cast<uint16_t>(p[0]) | static_cast<uint16_t>(static_cast<uint16_t>(p[1]) << 8);
}

inline uint32_t read_u32_le(const uint8_t * p) noexcept {
    return static_cast<uint32_t>(p[0]) |
           (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}

inline bool read_wav_file(
    const std::string & path,
    std::vector<float> & out,
    std::string & err_code,
    std::string & err_msg
) {
    out.clear();
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in.is_open()) {
        err_code = "FILE_NOT_FOUND";
        err_msg = "WAV file not found: " + path;
        return false;
    }

    const std::streamoff fsize = in.tellg();
    if (fsize < 44) {
        err_code = "INVALID_REQUEST";
        err_msg = "File is too small to be a valid WAV file";
        return false;
    }
    if (static_cast<uint64_t>(fsize) > static_cast<uint64_t>(kMaxPcmBytes) + 1024u * 1024u) {
        err_code = "PAYLOAD_TOO_LARGE";
        err_msg = "WAV file exceeds safety limit";
        return false;
    }

    std::vector<uint8_t> bytes(static_cast<size_t>(fsize));
    in.seekg(0, std::ios::beg);
    in.read(reinterpret_cast<char *>(bytes.data()), fsize);
    if (!in) {
        zeroize_vector(bytes);
        err_code = "INVALID_REQUEST";
        err_msg = "Failed to read WAV file";
        return false;
    }

    if (std::memcmp(bytes.data(), "RIFF", 4) != 0 || std::memcmp(bytes.data() + 8, "WAVE", 4) != 0) {
        zeroize_vector(bytes);
        err_code = "INVALID_REQUEST";
        err_msg = "Invalid WAV header (expected RIFF/WAVE)";
        return false;
    }

    bool have_fmt = false;
    bool have_data = false;
    uint16_t audio_format = 0;
    uint16_t channels = 0;
    uint32_t sample_rate = 0;
    uint16_t bits_per_sample = 0;
    size_t data_offset = 0;
    size_t data_size = 0;

    size_t pos = 12;
    while (pos + 8 <= bytes.size()) {
        const char * cid = reinterpret_cast<const char *>(bytes.data() + pos);
        const uint32_t csize = read_u32_le(bytes.data() + pos + 4);
        const size_t body = pos + 8;
        if (body > bytes.size()) {
            break;
        }
        const size_t avail = std::min<size_t>(csize, bytes.size() - body);

        if (std::memcmp(cid, "fmt ", 4) == 0) {
            if (avail < 16) {
                zeroize_vector(bytes);
                err_code = "INVALID_REQUEST";
                err_msg = "Truncated WAV fmt chunk";
                return false;
            }
            audio_format = read_u16_le(bytes.data() + body + 0);
            channels = read_u16_le(bytes.data() + body + 2);
            sample_rate = read_u32_le(bytes.data() + body + 4);
            bits_per_sample = read_u16_le(bytes.data() + body + 14);
            if (audio_format == 0xfffeu && avail >= 40) {
                // WAVE_FORMAT_EXTENSIBLE: check first 2 bytes of SubFormat GUID (1=PCM, 3=IEEE float).
                audio_format = read_u16_le(bytes.data() + body + 24);
            }
            have_fmt = true;
        } else if (std::memcmp(cid, "data", 4) == 0) {
            data_offset = body;
            data_size = avail;
            have_data = true;
        }

        const size_t advance = static_cast<size_t>(csize) + (csize & 1u);
        if (body + advance <= pos) {
            break;
        }
        pos = body + advance;
    }

    if (!have_fmt || !have_data) {
        zeroize_vector(bytes);
        err_code = "INVALID_REQUEST";
        err_msg = "WAV missing required fmt or data chunk";
        return false;
    }

    bool ok = false;
    if (audio_format == 1 && bits_per_sample == 16) {
        ok = decode_pcm_bytes(
            bytes.data() + data_offset,
            data_size,
            "s16le",
            static_cast<int>(sample_rate),
            static_cast<int>(channels),
            out,
            err_code,
            err_msg
        );
    } else if (audio_format == 3 && bits_per_sample == 32) {
        ok = decode_pcm_bytes(
            bytes.data() + data_offset,
            data_size,
            "f32le",
            static_cast<int>(sample_rate),
            static_cast<int>(channels),
            out,
            err_code,
            err_msg
        );
    } else if (audio_format == 1 && bits_per_sample == 32) {
        if (channels < 1 || channels > 16 || sample_rate == 0 || sample_rate > 384000) {
            err_code = "INVALID_REQUEST";
            err_msg = "Invalid WAV channel or sample_rate metadata";
            ok = false;
        } else {
            const size_t frame_bytes = 4u * static_cast<size_t>(channels);
            const size_t n_frames = data_size / frame_bytes;
            std::vector<float> mono(n_frames);
            const float inv_ch = 1.0f / static_cast<float>(channels);
            constexpr float kScale32 = 1.0f / 2147483648.0f;
            const uint8_t * ptr = bytes.data() + data_offset;
            for (size_t f = 0; f < n_frames; ++f) {
                float sum = 0.0f;
                for (int c = 0; c < static_cast<int>(channels); ++c) {
                    const size_t off = (f * static_cast<size_t>(channels) + static_cast<size_t>(c)) * 4u;
                    int32_t s = static_cast<int32_t>(read_u32_le(ptr + off));
                    sum += static_cast<float>(s) * kScale32;
                }
                mono[f] = sum * inv_ch;
            }
            if (static_cast<int>(sample_rate) == kTargetSampleRate) {
                out = std::move(mono);
            } else {
                out = resample_linear(mono, static_cast<int>(sample_rate), kTargetSampleRate);
                zeroize_vector(mono);
            }
            ok = true;
        }
    } else {
        err_code = "INVALID_REQUEST";
        err_msg = "Unsupported WAV encoding (format=" + std::to_string(audio_format) +
                  ", bits=" + std::to_string(bits_per_sample) + "); expected 16/32-bit PCM or 32-bit float";
        ok = false;
    }

    zeroize_vector(bytes);
    return ok;
}

}  // namespace inkwisp
