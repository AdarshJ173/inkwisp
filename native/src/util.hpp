#pragma once

#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <string>
#include <vector>

#ifdef INKWISP_HAVE_OPENSSL
#include <openssl/evp.h>
#endif

namespace inkwisp {

inline void zeroize_bytes(void * ptr, size_t len) noexcept {
    if (ptr == nullptr || len == 0) {
        return;
    }
    volatile unsigned char * p = static_cast<volatile unsigned char *>(ptr);
    while (len-- > 0) {
        *p++ = 0;
    }
}

template <typename T>
inline void zeroize_vector(std::vector<T> & vec) noexcept {
    if (!vec.empty()) {
        zeroize_bytes(vec.data(), vec.size() * sizeof(T));
    }
}

inline double monotonic_ms() noexcept {
    using clock = std::chrono::steady_clock;
    auto now = clock::now().time_since_epoch();
    return std::chrono::duration<double, std::milli>(now).count();
}

inline std::string to_lower_ascii(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return s;
}

inline std::string trim_ascii(const std::string & s) {
    size_t start = 0;
    while (start < s.size() && std::isspace(static_cast<unsigned char>(s[start]))) {
        ++start;
    }
    size_t end = s.size();
    while (end > start && std::isspace(static_cast<unsigned char>(s[end - 1]))) {
        --end;
    }
    return s.substr(start, end - start);
}

inline std::string env_or_empty(const char * name) {
    const char * val = std::getenv(name);
    return (val != nullptr) ? std::string(val) : std::string();
}

inline double read_process_rss_mib() {
    std::ifstream in("/proc/self/status");
    if (!in.is_open()) {
        return 0.0;
    }
    std::string line;
    while (std::getline(in, line)) {
        if (line.rfind("VmRSS:", 0) == 0) {
            std::istringstream iss(line.substr(6));
            double kb = 0.0;
            if (iss >> kb) {
                return std::round((kb / 1024.0) * 100.0) / 100.0;
            }
            break;
        }
    }
    return 0.0;
}

namespace detail {

// Pure C++17 RFC 6234 SHA-256 fallback (used when OpenSSL is not linked).
class Sha256Fallback {
public:
    Sha256Fallback() { reset(); }

    void reset() {
        state_ = {
            0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
            0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u,
        };
        bit_len_ = 0;
        buf_len_ = 0;
    }

    void update(const uint8_t * data, size_t len) {
        for (size_t i = 0; i < len; ++i) {
            buf_[buf_len_++] = data[i];
            if (buf_len_ == 64) {
                transform(buf_.data());
                bit_len_ += 512;
                buf_len_ = 0;
            }
        }
    }

    std::array<uint8_t, 32> finalize() {
        uint64_t total_bits = bit_len_ + static_cast<uint64_t>(buf_len_) * 8u;
        buf_[buf_len_++] = 0x80u;
        if (buf_len_ > 56) {
            while (buf_len_ < 64) {
                buf_[buf_len_++] = 0x00u;
            }
            transform(buf_.data());
            buf_len_ = 0;
        }
        while (buf_len_ < 56) {
            buf_[buf_len_++] = 0x00u;
        }
        for (int i = 7; i >= 0; --i) {
            buf_[buf_len_++] = static_cast<uint8_t>((total_bits >> (i * 8)) & 0xffu);
        }
        transform(buf_.data());

        std::array<uint8_t, 32> digest{};
        for (size_t i = 0; i < 8; ++i) {
            digest[i * 4 + 0] = static_cast<uint8_t>((state_[i] >> 24) & 0xffu);
            digest[i * 4 + 1] = static_cast<uint8_t>((state_[i] >> 16) & 0xffu);
            digest[i * 4 + 2] = static_cast<uint8_t>((state_[i] >> 8) & 0xffu);
            digest[i * 4 + 3] = static_cast<uint8_t>(state_[i] & 0xffu);
        }
        return digest;
    }

private:
    static inline uint32_t rotr(uint32_t x, uint32_t n) noexcept {
        return (x >> n) | (x << (32u - n));
    }

    void transform(const uint8_t block[64]) {
        static constexpr std::array<uint32_t, 64> K = {
            0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
            0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
            0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
            0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
            0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
            0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
            0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
            0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
            0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
            0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
            0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
            0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
            0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
            0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
            0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
            0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u,
        };

        uint32_t w[64];
        for (int i = 0; i < 16; ++i) {
            w[i] = (static_cast<uint32_t>(block[i * 4 + 0]) << 24) |
                   (static_cast<uint32_t>(block[i * 4 + 1]) << 16) |
                   (static_cast<uint32_t>(block[i * 4 + 2]) << 8) |
                   (static_cast<uint32_t>(block[i * 4 + 3]));
        }
        for (int i = 16; i < 64; ++i) {
            uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }

        uint32_t a = state_[0];
        uint32_t b = state_[1];
        uint32_t c = state_[2];
        uint32_t d = state_[3];
        uint32_t e = state_[4];
        uint32_t f = state_[5];
        uint32_t g = state_[6];
        uint32_t h = state_[7];

        for (int i = 0; i < 64; ++i) {
            uint32_t s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
            uint32_t ch = (e & f) ^ ((~e) & g);
            uint32_t temp1 = h + s1 + ch + K[i] + w[i];
            uint32_t s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
            uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            uint32_t temp2 = s0 + maj;

            h = g;
            g = f;
            f = e;
            e = d + temp1;
            d = c;
            c = b;
            b = a;
            a = temp1 + temp2;
        }

        state_[0] += a;
        state_[1] += b;
        state_[2] += c;
        state_[3] += d;
        state_[4] += e;
        state_[5] += f;
        state_[6] += g;
        state_[7] += h;
    }

    std::array<uint32_t, 8> state_{};
    std::array<uint8_t, 64> buf_{};
    uint64_t bit_len_ = 0;
    size_t buf_len_ = 0;
};

inline std::string bytes_to_hex(const uint8_t * data, size_t len) {
    static constexpr char kHex[] = "0123456789abcdef";
    std::string out;
    out.reserve(len * 2);
    for (size_t i = 0; i < len; ++i) {
        out.push_back(kHex[(data[i] >> 4) & 0x0fu]);
        out.push_back(kHex[data[i] & 0x0fu]);
    }
    return out;
}

}  // namespace detail

inline bool sha256_file_hex(
    const std::string & path,
    std::string & out_hex,
    uint64_t & out_size,
    std::string & out_err
) {
    std::ifstream in(path, std::ios::binary);
    if (!in.is_open()) {
        out_err = "Failed to open file for SHA-256 verification: " + path;
        return false;
    }

    std::vector<uint8_t> buf(1u << 20);  // 1 MiB read chunks
    out_size = 0;

#ifdef INKWISP_HAVE_OPENSSL
    EVP_MD_CTX * ctx = EVP_MD_CTX_new();
    if (ctx == nullptr) {
        out_err = "Failed to allocate OpenSSL EVP_MD_CTX";
        return false;
    }
    if (EVP_DigestInit_ex(ctx, EVP_sha256(), nullptr) != 1) {
        EVP_MD_CTX_free(ctx);
        out_err = "Failed to initialize OpenSSL SHA-256";
        return false;
    }
    while (in.good()) {
        in.read(reinterpret_cast<char *>(buf.data()), static_cast<std::streamsize>(buf.size()));
        std::streamsize got = in.gcount();
        if (got > 0) {
            out_size += static_cast<uint64_t>(got);
            if (EVP_DigestUpdate(ctx, buf.data(), static_cast<size_t>(got)) != 1) {
                EVP_MD_CTX_free(ctx);
                out_err = "OpenSSL SHA-256 update failed";
                return false;
            }
        }
    }
    if (!in.eof() && in.fail()) {
        EVP_MD_CTX_free(ctx);
        out_err = "I/O error reading file for SHA-256: " + path;
        return false;
    }
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int dlen = 0;
    if (EVP_DigestFinal_ex(ctx, digest, &dlen) != 1 || dlen != 32) {
        EVP_MD_CTX_free(ctx);
        out_err = "OpenSSL SHA-256 finalization failed";
        return false;
    }
    EVP_MD_CTX_free(ctx);
    out_hex = detail::bytes_to_hex(digest, 32);
    return true;
#else
    detail::Sha256Fallback hasher;
    while (in.good()) {
        in.read(reinterpret_cast<char *>(buf.data()), static_cast<std::streamsize>(buf.size()));
        std::streamsize got = in.gcount();
        if (got > 0) {
            out_size += static_cast<uint64_t>(got);
            hasher.update(buf.data(), static_cast<size_t>(got));
        }
    }
    if (!in.eof() && in.fail()) {
        out_err = "I/O error reading file for SHA-256: " + path;
        return false;
    }
    auto digest = hasher.finalize();
    out_hex = detail::bytes_to_hex(digest.data(), digest.size());
    return true;
#endif
}

inline bool base64_decode(
    const std::string & input,
    std::vector<uint8_t> & out,
    std::string & out_err
) {
    out.clear();
    static constexpr std::array<int8_t, 256> kTable = []() {
        std::array<int8_t, 256> t{};
        for (auto & v : t) v = -1;
        for (int c = 'A'; c <= 'Z'; ++c) t[static_cast<size_t>(c)] = static_cast<int8_t>(c - 'A');
        for (int c = 'a'; c <= 'z'; ++c) t[static_cast<size_t>(c)] = static_cast<int8_t>(26 + c - 'a');
        for (int c = '0'; c <= '9'; ++c) t[static_cast<size_t>(c)] = static_cast<int8_t>(52 + c - '0');
        t[static_cast<size_t>('+')] = 62;
        t[static_cast<size_t>('/')] = 63;
        return t;
    }();

    std::string cleaned;
    cleaned.reserve(input.size());
    for (unsigned char c : input) {
        if (std::isspace(c)) {
            continue;
        }
        cleaned.push_back(static_cast<char>(c));
    }
    if (cleaned.empty()) {
        return true;
    }
    if ((cleaned.size() % 4) != 0) {
        out_err = "Invalid base64 length";
        return false;
    }

    out.reserve((cleaned.size() / 4) * 3);
    for (size_t i = 0; i < cleaned.size(); i += 4) {
        const char c0 = cleaned[i];
        const char c1 = cleaned[i + 1];
        const char c2 = cleaned[i + 2];
        const char c3 = cleaned[i + 3];

        const int8_t v0 = kTable[static_cast<unsigned char>(c0)];
        const int8_t v1 = kTable[static_cast<unsigned char>(c1)];
        if (v0 < 0 || v1 < 0) {
            out_err = "Invalid base64 character";
            return false;
        }

        const bool pad2 = (c2 == '=');
        const bool pad3 = (c3 == '=');
        if (pad2 && !pad3) {
            out_err = "Malformed base64 padding";
            return false;
        }
        if ((pad2 || pad3) && (i + 4 != cleaned.size())) {
            out_err = "Unexpected mid-stream base64 padding";
            return false;
        }

        const int8_t v2 = pad2 ? 0 : kTable[static_cast<unsigned char>(c2)];
        const int8_t v3 = pad3 ? 0 : kTable[static_cast<unsigned char>(c3)];
        if ((!pad2 && v2 < 0) || (!pad3 && v3 < 0)) {
            out_err = "Invalid base64 character";
            return false;
        }

        const uint32_t triple = (static_cast<uint32_t>(v0) << 18) |
                                (static_cast<uint32_t>(v1) << 12) |
                                (static_cast<uint32_t>(v2) << 6) |
                                (static_cast<uint32_t>(v3));
        out.push_back(static_cast<uint8_t>((triple >> 16) & 0xffu));
        if (!pad2) {
            out.push_back(static_cast<uint8_t>((triple >> 8) & 0xffu));
        }
        if (!pad3) {
            out.push_back(static_cast<uint8_t>(triple & 0xffu));
        }
    }
    return true;
}

}  // namespace inkwisp
