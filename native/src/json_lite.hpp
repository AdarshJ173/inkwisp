#pragma once

#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iomanip>
#include <limits>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace inkwisp {

struct JsonValue {
    enum class Type {
        Null,
        Bool,
        Int,
        Double,
        String,
        Array,
        Object,
    };

    Type type = Type::Null;
    bool bool_val = false;
    int64_t int_val = 0;
    double double_val = 0.0;
    std::string str_val;
    std::vector<JsonValue> arr_val;
    std::vector<std::pair<std::string, JsonValue>> obj_val;

    static JsonValue make_null() { return JsonValue{}; }

    static JsonValue make_bool(bool b) {
        JsonValue v;
        v.type = Type::Bool;
        v.bool_val = b;
        return v;
    }

    static JsonValue make_int(int64_t n) {
        JsonValue v;
        v.type = Type::Int;
        v.int_val = n;
        v.double_val = static_cast<double>(n);
        return v;
    }

    static JsonValue make_double(double d) {
        JsonValue v;
        v.type = Type::Double;
        v.double_val = std::isfinite(d) ? d : 0.0;
        return v;
    }

    static JsonValue make_string(std::string s) {
        JsonValue v;
        v.type = Type::String;
        v.str_val = std::move(s);
        return v;
    }

    static JsonValue make_array() {
        JsonValue v;
        v.type = Type::Array;
        return v;
    }

    static JsonValue make_object() {
        JsonValue v;
        v.type = Type::Object;
        return v;
    }

    bool is_null() const noexcept { return type == Type::Null; }
    bool is_bool() const noexcept { return type == Type::Bool; }
    bool is_int() const noexcept { return type == Type::Int; }
    bool is_number() const noexcept { return type == Type::Int || type == Type::Double; }
    bool is_string() const noexcept { return type == Type::String; }
    bool is_array() const noexcept { return type == Type::Array; }
    bool is_object() const noexcept { return type == Type::Object; }

    double as_double() const noexcept {
        return type == Type::Int ? static_cast<double>(int_val) : double_val;
    }

    int64_t as_int64() const noexcept {
        return type == Type::Int ? int_val : static_cast<int64_t>(double_val);
    }

    void push_back(JsonValue elem) {
        arr_val.push_back(std::move(elem));
    }

    void set(const std::string & key, JsonValue val) {
        for (auto & kv : obj_val) {
            if (kv.first == key) {
                kv.second = std::move(val);
                return;
            }
        }
        obj_val.emplace_back(key, std::move(val));
    }

    const JsonValue * find(const std::string & key) const {
        if (type != Type::Object) {
            return nullptr;
        }
        for (const auto & kv : obj_val) {
            if (kv.first == key) {
                return &kv.second;
            }
        }
        return nullptr;
    }

    bool contains(const std::string & key) const {
        return find(key) != nullptr;
    }

    static void append_escaped_string(std::string & out, const std::string & s) {
        out.push_back('"');
        for (unsigned char c : s) {
            switch (c) {
                case '"':  out += "\\\""; break;
                case '\\': out += "\\\\"; break;
                case '\b': out += "\\b"; break;
                case '\f': out += "\\f"; break;
                case '\n': out += "\\n"; break;
                case '\r': out += "\\r"; break;
                case '\t': out += "\\t"; break;
                default:
                    if (c < 0x20) {
                        char buf[8];
                        std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned int>(c));
                        out += buf;
                    } else {
                        out.push_back(static_cast<char>(c));
                    }
                    break;
            }
        }
        out.push_back('"');
    }

    void dump_to(std::string & out) const {
        switch (type) {
            case Type::Null:
                out += "null";
                break;
            case Type::Bool:
                out += (bool_val ? "true" : "false");
                break;
            case Type::Int:
                out += std::to_string(int_val);
                break;
            case Type::Double: {
                double d = std::isfinite(double_val) ? double_val : 0.0;
                if (d == 0.0) {
                    out += "0.0";
                    break;
                }
                char buf[64];
                std::snprintf(buf, sizeof(buf), "%.6g", d);
                out += buf;
                break;
            }
            case Type::String:
                append_escaped_string(out, str_val);
                break;
            case Type::Array:
                out.push_back('[');
                for (size_t i = 0; i < arr_val.size(); ++i) {
                    if (i > 0) out.push_back(',');
                    arr_val[i].dump_to(out);
                }
                out.push_back(']');
                break;
            case Type::Object:
                out.push_back('{');
                for (size_t i = 0; i < obj_val.size(); ++i) {
                    if (i > 0) out.push_back(',');
                    append_escaped_string(out, obj_val[i].first);
                    out.push_back(':');
                    obj_val[i].second.dump_to(out);
                }
                out.push_back('}');
                break;
        }
    }

    std::string dump() const {
        std::string out;
        out.reserve(256);
        dump_to(out);
        return out;
    }
};

namespace detail {

class JsonParser {
public:
    explicit JsonParser(const std::string & src) : src_(src) {}

    bool parse(JsonValue & out, std::string & err) {
        skip_ws();
        if (!parse_value(out, err, 0)) {
            return false;
        }
        skip_ws();
        if (pos_ != src_.size()) {
            err = "Unexpected trailing characters after JSON value";
            return false;
        }
        return true;
    }

private:
    static constexpr int kMaxDepth = 64;

    void skip_ws() {
        while (pos_ < src_.size()) {
            char c = src_[pos_];
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
                ++pos_;
            } else {
                break;
            }
        }
    }

    bool parse_value(JsonValue & out, std::string & err, int depth) {
        if (depth > kMaxDepth) {
            err = "JSON nesting depth exceeded";
            return false;
        }
        skip_ws();
        if (pos_ >= src_.size()) {
            err = "Unexpected end of JSON input";
            return false;
        }
        char c = src_[pos_];
        if (c == '{') return parse_object(out, err, depth + 1);
        if (c == '[') return parse_array(out, err, depth + 1);
        if (c == '"') {
            std::string s;
            if (!parse_string(s, err)) return false;
            out = JsonValue::make_string(std::move(s));
            return true;
        }
        if (c == 't') return parse_literal("true", JsonValue::make_bool(true), out, err);
        if (c == 'f') return parse_literal("false", JsonValue::make_bool(false), out, err);
        if (c == 'n') return parse_literal("null", JsonValue::make_null(), out, err);
        if (c == '-' || (c >= '0' && c <= '9')) return parse_number(out, err);

        err = std::string("Unexpected character in JSON: ") + c;
        return false;
    }

    bool parse_literal(const char * lit, JsonValue val, JsonValue & out, std::string & err) {
        size_t len = std::char_traits<char>::length(lit);
        if (src_.compare(pos_, len, lit) != 0) {
            err = std::string("Expected literal ") + lit;
            return false;
        }
        pos_ += len;
        out = std::move(val);
        return true;
    }

    static bool decode_hex4(const std::string & s, size_t pos, uint32_t & code) {
        if (pos + 4 > s.size()) return false;
        code = 0;
        for (size_t i = 0; i < 4; ++i) {
            char c = s[pos + i];
            code <<= 4;
            if (c >= '0' && c <= '9') code |= static_cast<uint32_t>(c - '0');
            else if (c >= 'a' && c <= 'f') code |= static_cast<uint32_t>(10 + c - 'a');
            else if (c >= 'A' && c <= 'F') code |= static_cast<uint32_t>(10 + c - 'A');
            else return false;
        }
        return true;
    }

    static void append_utf8(std::string & out, uint32_t cp) {
        if (cp <= 0x7fu) {
            out.push_back(static_cast<char>(cp));
        } else if (cp <= 0x7ffu) {
            out.push_back(static_cast<char>(0xc0u | ((cp >> 6) & 0x1fu)));
            out.push_back(static_cast<char>(0x80u | (cp & 0x3fu)));
        } else if (cp <= 0xffffu) {
            out.push_back(static_cast<char>(0xe0u | ((cp >> 12) & 0x0fu)));
            out.push_back(static_cast<char>(0x80u | ((cp >> 6) & 0x3fu)));
            out.push_back(static_cast<char>(0x80u | (cp & 0x3fu)));
        } else if (cp <= 0x10ffffu) {
            out.push_back(static_cast<char>(0xf0u | ((cp >> 18) & 0x07u)));
            out.push_back(static_cast<char>(0x80u | ((cp >> 12) & 0x3fu)));
            out.push_back(static_cast<char>(0x80u | ((cp >> 6) & 0x3fu)));
            out.push_back(static_cast<char>(0x80u | (cp & 0x3fu)));
        }
    }

    bool parse_string(std::string & out, std::string & err) {
        if (pos_ >= src_.size() || src_[pos_] != '"') {
            err = "Expected '\"' to start JSON string";
            return false;
        }
        ++pos_;
        out.clear();
        while (pos_ < src_.size()) {
            unsigned char c = static_cast<unsigned char>(src_[pos_++]);
            if (c == '"') {
                return true;
            }
            if (c < 0x20) {
                err = "Unescaped control character in JSON string";
                return false;
            }
            if (c != '\\') {
                out.push_back(static_cast<char>(c));
                continue;
            }
            if (pos_ >= src_.size()) {
                err = "Unterminated escape sequence in JSON string";
                return false;
            }
            char esc = src_[pos_++];
            switch (esc) {
                case '"':  out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/':  out.push_back('/'); break;
                case 'b':  out.push_back('\b'); break;
                case 'f':  out.push_back('\f'); break;
                case 'n':  out.push_back('\n'); break;
                case 'r':  out.push_back('\r'); break;
                case 't':  out.push_back('\t'); break;
                case 'u': {
                    uint32_t u1 = 0;
                    if (!decode_hex4(src_, pos_, u1)) {
                        err = "Invalid \\uXXXX escape in JSON string";
                        return false;
                    }
                    pos_ += 4;
                    if (u1 >= 0xd800u && u1 <= 0xdbffu) {
                        if (pos_ + 6 <= src_.size() && src_[pos_] == '\\' && src_[pos_ + 1] == 'u') {
                            uint32_t u2 = 0;
                            if (decode_hex4(src_, pos_ + 2, u2) && u2 >= 0xdc00u && u2 <= 0xdfffu) {
                                pos_ += 6;
                                uint32_t cp = 0x10000u + (((u1 - 0xd800u) << 10) | (u2 - 0xdc00u));
                                append_utf8(out, cp);
                                break;
                            }
                        }
                        err = "Unpaired UTF-16 high surrogate in JSON string";
                        return false;
                    }
                    append_utf8(out, u1);
                    break;
                }
                default:
                    err = std::string("Invalid escape sequence \\") + esc;
                    return false;
            }
        }
        err = "Unterminated JSON string";
        return false;
    }

    bool parse_number(JsonValue & out, std::string & err) {
        size_t start = pos_;
        if (src_[pos_] == '-') ++pos_;
        if (pos_ >= src_.size()) {
            err = "Malformed JSON number";
            return false;
        }
        if (src_[pos_] == '0') {
            ++pos_;
        } else if (src_[pos_] >= '1' && src_[pos_] <= '9') {
            while (pos_ < src_.size() && src_[pos_] >= '0' && src_[pos_] <= '9') ++pos_;
        } else {
            err = "Malformed JSON number";
            return false;
        }

        bool is_float = false;
        if (pos_ < src_.size() && src_[pos_] == '.') {
            is_float = true;
            ++pos_;
            if (pos_ >= src_.size() || src_[pos_] < '0' || src_[pos_] > '9') {
                err = "Malformed decimal fraction in JSON number";
                return false;
            }
            while (pos_ < src_.size() && src_[pos_] >= '0' && src_[pos_] <= '9') ++pos_;
        }
        if (pos_ < src_.size() && (src_[pos_] == 'e' || src_[pos_] == 'E')) {
            is_float = true;
            ++pos_;
            if (pos_ < src_.size() && (src_[pos_] == '+' || src_[pos_] == '-')) ++pos_;
            if (pos_ >= src_.size() || src_[pos_] < '0' || src_[pos_] > '9') {
                err = "Malformed exponent in JSON number";
                return false;
            }
            while (pos_ < src_.size() && src_[pos_] >= '0' && src_[pos_] <= '9') ++pos_;
        }

        std::string token = src_.substr(start, pos_ - start);
        if (!is_float) {
            char * endp = nullptr;
            errno = 0;
            long long val = std::strtoll(token.c_str(), &endp, 10);
            if (errno == 0 && endp == token.c_str() + token.size()) {
                out = JsonValue::make_int(static_cast<int64_t>(val));
                return true;
            }
        }
        char * endp = nullptr;
        errno = 0;
        double dval = std::strtod(token.c_str(), &endp);
        if (errno != 0 || endp != token.c_str() + token.size() || !std::isfinite(dval)) {
            err = "JSON number out of range";
            return false;
        }
        out = JsonValue::make_double(dval);
        return true;
    }

    bool parse_array(JsonValue & out, std::string & err, int depth) {
        ++pos_;  // '['
        out = JsonValue::make_array();
        skip_ws();
        if (pos_ < src_.size() && src_[pos_] == ']') {
            ++pos_;
            return true;
        }
        while (true) {
            JsonValue elem;
            if (!parse_value(elem, err, depth)) return false;
            out.push_back(std::move(elem));
            skip_ws();
            if (pos_ >= src_.size()) {
                err = "Unterminated JSON array";
                return false;
            }
            if (src_[pos_] == ']') {
                ++pos_;
                return true;
            }
            if (src_[pos_] != ',') {
                err = "Expected ',' or ']' in JSON array";
                return false;
            }
            ++pos_;
        }
    }

    bool parse_object(JsonValue & out, std::string & err, int depth) {
        ++pos_;  // '{'
        out = JsonValue::make_object();
        skip_ws();
        if (pos_ < src_.size() && src_[pos_] == '}') {
            ++pos_;
            return true;
        }
        while (true) {
            skip_ws();
            std::string key;
            if (!parse_string(key, err)) return false;
            skip_ws();
            if (pos_ >= src_.size() || src_[pos_] != ':') {
                err = "Expected ':' after JSON object key";
                return false;
            }
            ++pos_;
            JsonValue val;
            if (!parse_value(val, err, depth)) return false;
            out.set(key, std::move(val));
            skip_ws();
            if (pos_ >= src_.size()) {
                err = "Unterminated JSON object";
                return false;
            }
            if (src_[pos_] == '}') {
                ++pos_;
                return true;
            }
            if (src_[pos_] != ',') {
                err = "Expected ',' or '}' in JSON object";
                return false;
            }
            ++pos_;
        }
    }

    const std::string & src_;
    size_t pos_ = 0;
};

}  // namespace detail

inline bool parse_json(const std::string & src, JsonValue & out, std::string & err) {
    detail::JsonParser parser(src);
    return parser.parse(out, err);
}

}  // namespace inkwisp
