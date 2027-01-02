#include "fhirpath/evaluator.hpp"
#include "duckdb_compat.hpp"
#include "evaluation_request.hpp"
#include "shared/ucum_units.hpp"
#include "utf8proc_wrapper.hpp"
#include "yyjson.hpp"

using namespace duckdb_yyjson; // NOLINT
#include <algorithm>
#include <cctype>
#include <climits>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cerrno>
#include <cstring>
#include <ctime>
#include <functional>
#include <iomanip>
#include <initializer_list>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

// Defensive bounds-check macro for AST child access.
// The parser should guarantee correct structure, but this guards against
// malformed input or future parser changes.
#define FHIRPATH_REQUIRE_CHILDREN(node, n) \
	do { if ((node).children.size() < static_cast<size_t>(n)) return {}; } while (0)

namespace fhirpath {

// ---------------------------------------------------------------------------
// UTF-8 helpers — all FHIRPath string functions must operate on Unicode
// code-point positions, not byte offsets.  std::string stores UTF-8 bytes,
// so we provide small inline helpers to translate between the two spaces.
// ---------------------------------------------------------------------------

/// Return the byte index that corresponds to Unicode code-point position
/// `char_pos` in the UTF-8 string `s`.  If `char_pos` exceeds the number
/// of code-points, returns `s.size()`.
static size_t utf8CharToByte(const std::string &s, size_t char_pos) {
	size_t cp = 0;
	size_t byte = 0;
	while (cp < char_pos && byte < s.size()) {
		unsigned char c = static_cast<unsigned char>(s[byte]);
		if (c < 0x80)      byte += 1;
		else if (c < 0xE0) byte += 2;
		else if (c < 0xF0) byte += 3;
		else               byte += 4;
		++cp;
	}
	return byte;
}

/// Count the number of Unicode code-points in the UTF-8 string `s`.
static size_t utf8Len(const std::string &s) {
	size_t cp = 0;
	size_t byte = 0;
	while (byte < s.size()) {
		unsigned char c = static_cast<unsigned char>(s[byte]);
		if (c < 0x80)      byte += 1;
		else if (c < 0xE0) byte += 2;
		else if (c < 0xF0) byte += 3;
		else               byte += 4;
		++cp;
	}
	return cp;
}

/// Convert a byte offset in `s` to the corresponding Unicode code-point
/// position.  Returns the code-point index of the code-point that contains
/// `byte_pos`.  Used to translate `std::string::find()` results.
static size_t utf8ByteToChar(const std::string &s, size_t byte_pos) {
	size_t cp = 0;
	size_t byte = 0;
	while (byte < byte_pos && byte < s.size()) {
		unsigned char c = static_cast<unsigned char>(s[byte]);
		if (c < 0x80)      byte += 1;
		else if (c < 0xE0) byte += 2;
		else if (c < 0xF0) byte += 3;
		else               byte += 4;
		++cp;
	}
	return cp;
}

static int32_t readUtf8Codepoint(const std::string &s, size_t byte, int &char_bytes) {
	char_bytes = 0;
#ifdef FHIR4DS_DUCKDB_V2
	// DuckDB 2.0 added an explicit remaining-length argument so a codepoint
	// cannot be read past the buffer.
	int32_t cp = duckdb::Utf8Proc::UTF8ToCodepoint(s.c_str() + byte, char_bytes, s.size() - byte);
#else
	int32_t cp = duckdb::Utf8Proc::UTF8ToCodepoint(s.c_str() + byte, char_bytes);
#endif
	if (char_bytes <= 0 || byte + static_cast<size_t>(char_bytes) > s.size()) {
		char_bytes = 1;
		return static_cast<unsigned char>(s[byte]);
	}
	return cp;
}

static bool appendUtf8Codepoint(std::string &out, int32_t cp) {
	char bytes[4];
	int size = 0;
	if (!duckdb::Utf8Proc::CodepointToUtf8(cp, size, bytes) || size <= 0) {
		return false;
	}
	out.append(bytes, static_cast<size_t>(size));
	return true;
}

static void appendUtf8Codepoints(std::string &out, std::initializer_list<int32_t> cps) {
	for (auto cp : cps) {
		appendUtf8Codepoint(out, cp);
	}
}

static bool appendUppercaseExpansion(std::string &out, int32_t cp) {
	switch (cp) {
		case 0x00DF: appendUtf8Codepoints(out, {0x0053, 0x0053}); return true;
		case 0x0149: appendUtf8Codepoints(out, {0x02BC, 0x004E}); return true;
		case 0x01F0: appendUtf8Codepoints(out, {0x004A, 0x030C}); return true;
		case 0x0390: appendUtf8Codepoints(out, {0x0399, 0x0308, 0x0301}); return true;
		case 0x03B0: appendUtf8Codepoints(out, {0x03A5, 0x0308, 0x0301}); return true;
		case 0x0587: appendUtf8Codepoints(out, {0x0535, 0x0552}); return true;
		case 0x1E96: appendUtf8Codepoints(out, {0x0048, 0x0331}); return true;
		case 0x1E97: appendUtf8Codepoints(out, {0x0054, 0x0308}); return true;
		case 0x1E98: appendUtf8Codepoints(out, {0x0057, 0x030A}); return true;
		case 0x1E99: appendUtf8Codepoints(out, {0x0059, 0x030A}); return true;
		case 0x1E9A: appendUtf8Codepoints(out, {0x0041, 0x02BE}); return true;
		case 0x1F50: appendUtf8Codepoints(out, {0x03A5, 0x0313}); return true;
		case 0x1F52: appendUtf8Codepoints(out, {0x03A5, 0x0313, 0x0300}); return true;
		case 0x1F54: appendUtf8Codepoints(out, {0x03A5, 0x0313, 0x0301}); return true;
		case 0x1F56: appendUtf8Codepoints(out, {0x03A5, 0x0313, 0x0342}); return true;
		case 0x1F80: appendUtf8Codepoints(out, {0x1F08, 0x0399}); return true;
		case 0x1F81: appendUtf8Codepoints(out, {0x1F09, 0x0399}); return true;
		case 0x1F82: appendUtf8Codepoints(out, {0x1F0A, 0x0399}); return true;
		case 0x1F83: appendUtf8Codepoints(out, {0x1F0B, 0x0399}); return true;
		case 0x1F84: appendUtf8Codepoints(out, {0x1F0C, 0x0399}); return true;
		case 0x1F85: appendUtf8Codepoints(out, {0x1F0D, 0x0399}); return true;
		case 0x1F86: appendUtf8Codepoints(out, {0x1F0E, 0x0399}); return true;
		case 0x1F87: appendUtf8Codepoints(out, {0x1F0F, 0x0399}); return true;
		case 0x1F88: appendUtf8Codepoints(out, {0x1F08, 0x0399}); return true;
		case 0x1F89: appendUtf8Codepoints(out, {0x1F09, 0x0399}); return true;
		case 0x1F8A: appendUtf8Codepoints(out, {0x1F0A, 0x0399}); return true;
		case 0x1F8B: appendUtf8Codepoints(out, {0x1F0B, 0x0399}); return true;
		case 0x1F8C: appendUtf8Codepoints(out, {0x1F0C, 0x0399}); return true;
		case 0x1F8D: appendUtf8Codepoints(out, {0x1F0D, 0x0399}); return true;
		case 0x1F8E: appendUtf8Codepoints(out, {0x1F0E, 0x0399}); return true;
		case 0x1F8F: appendUtf8Codepoints(out, {0x1F0F, 0x0399}); return true;
		case 0x1F90: appendUtf8Codepoints(out, {0x1F28, 0x0399}); return true;
		case 0x1F91: appendUtf8Codepoints(out, {0x1F29, 0x0399}); return true;
		case 0x1F92: appendUtf8Codepoints(out, {0x1F2A, 0x0399}); return true;
		case 0x1F93: appendUtf8Codepoints(out, {0x1F2B, 0x0399}); return true;
		case 0x1F94: appendUtf8Codepoints(out, {0x1F2C, 0x0399}); return true;
		case 0x1F95: appendUtf8Codepoints(out, {0x1F2D, 0x0399}); return true;
		case 0x1F96: appendUtf8Codepoints(out, {0x1F2E, 0x0399}); return true;
		case 0x1F97: appendUtf8Codepoints(out, {0x1F2F, 0x0399}); return true;
		case 0x1F98: appendUtf8Codepoints(out, {0x1F28, 0x0399}); return true;
		case 0x1F99: appendUtf8Codepoints(out, {0x1F29, 0x0399}); return true;
		case 0x1F9A: appendUtf8Codepoints(out, {0x1F2A, 0x0399}); return true;
		case 0x1F9B: appendUtf8Codepoints(out, {0x1F2B, 0x0399}); return true;
		case 0x1F9C: appendUtf8Codepoints(out, {0x1F2C, 0x0399}); return true;
		case 0x1F9D: appendUtf8Codepoints(out, {0x1F2D, 0x0399}); return true;
		case 0x1F9E: appendUtf8Codepoints(out, {0x1F2E, 0x0399}); return true;
		case 0x1F9F: appendUtf8Codepoints(out, {0x1F2F, 0x0399}); return true;
		case 0x1FA0: appendUtf8Codepoints(out, {0x1F68, 0x0399}); return true;
		case 0x1FA1: appendUtf8Codepoints(out, {0x1F69, 0x0399}); return true;
		case 0x1FA2: appendUtf8Codepoints(out, {0x1F6A, 0x0399}); return true;
		case 0x1FA3: appendUtf8Codepoints(out, {0x1F6B, 0x0399}); return true;
		case 0x1FA4: appendUtf8Codepoints(out, {0x1F6C, 0x0399}); return true;
		case 0x1FA5: appendUtf8Codepoints(out, {0x1F6D, 0x0399}); return true;
		case 0x1FA6: appendUtf8Codepoints(out, {0x1F6E, 0x0399}); return true;
		case 0x1FA7: appendUtf8Codepoints(out, {0x1F6F, 0x0399}); return true;
		case 0x1FA8: appendUtf8Codepoints(out, {0x1F68, 0x0399}); return true;
		case 0x1FA9: appendUtf8Codepoints(out, {0x1F69, 0x0399}); return true;
		case 0x1FAA: appendUtf8Codepoints(out, {0x1F6A, 0x0399}); return true;
		case 0x1FAB: appendUtf8Codepoints(out, {0x1F6B, 0x0399}); return true;
		case 0x1FAC: appendUtf8Codepoints(out, {0x1F6C, 0x0399}); return true;
		case 0x1FAD: appendUtf8Codepoints(out, {0x1F6D, 0x0399}); return true;
		case 0x1FAE: appendUtf8Codepoints(out, {0x1F6E, 0x0399}); return true;
		case 0x1FAF: appendUtf8Codepoints(out, {0x1F6F, 0x0399}); return true;
		case 0x1FB2: appendUtf8Codepoints(out, {0x1FBA, 0x0399}); return true;
		case 0x1FB3: appendUtf8Codepoints(out, {0x0391, 0x0399}); return true;
		case 0x1FB4: appendUtf8Codepoints(out, {0x0386, 0x0399}); return true;
		case 0x1FB6: appendUtf8Codepoints(out, {0x0391, 0x0342}); return true;
		case 0x1FB7: appendUtf8Codepoints(out, {0x0391, 0x0342, 0x0399}); return true;
		case 0x1FBC: appendUtf8Codepoints(out, {0x0391, 0x0399}); return true;
		case 0x1FC2: appendUtf8Codepoints(out, {0x1FCA, 0x0399}); return true;
		case 0x1FC3: appendUtf8Codepoints(out, {0x0397, 0x0399}); return true;
		case 0x1FC4: appendUtf8Codepoints(out, {0x0389, 0x0399}); return true;
		case 0x1FC6: appendUtf8Codepoints(out, {0x0397, 0x0342}); return true;
		case 0x1FC7: appendUtf8Codepoints(out, {0x0397, 0x0342, 0x0399}); return true;
		case 0x1FCC: appendUtf8Codepoints(out, {0x0397, 0x0399}); return true;
		case 0x1FD2: appendUtf8Codepoints(out, {0x0399, 0x0308, 0x0300}); return true;
		case 0x1FD3: appendUtf8Codepoints(out, {0x0399, 0x0308, 0x0301}); return true;
		case 0x1FD6: appendUtf8Codepoints(out, {0x0399, 0x0342}); return true;
		case 0x1FD7: appendUtf8Codepoints(out, {0x0399, 0x0308, 0x0342}); return true;
		case 0x1FE2: appendUtf8Codepoints(out, {0x03A5, 0x0308, 0x0300}); return true;
		case 0x1FE3: appendUtf8Codepoints(out, {0x03A5, 0x0308, 0x0301}); return true;
		case 0x1FE4: appendUtf8Codepoints(out, {0x03A1, 0x0313}); return true;
		case 0x1FE6: appendUtf8Codepoints(out, {0x03A5, 0x0342}); return true;
		case 0x1FE7: appendUtf8Codepoints(out, {0x03A5, 0x0308, 0x0342}); return true;
		case 0x1FF2: appendUtf8Codepoints(out, {0x1FFA, 0x0399}); return true;
		case 0x1FF3: appendUtf8Codepoints(out, {0x03A9, 0x0399}); return true;
		case 0x1FF4: appendUtf8Codepoints(out, {0x038F, 0x0399}); return true;
		case 0x1FF6: appendUtf8Codepoints(out, {0x03A9, 0x0342}); return true;
		case 0x1FF7: appendUtf8Codepoints(out, {0x03A9, 0x0342, 0x0399}); return true;
		case 0x1FFC: appendUtf8Codepoints(out, {0x03A9, 0x0399}); return true;
		case 0xFB00: appendUtf8Codepoints(out, {0x0046, 0x0046}); return true;
		case 0xFB01: appendUtf8Codepoints(out, {0x0046, 0x0049}); return true;
		case 0xFB02: appendUtf8Codepoints(out, {0x0046, 0x004C}); return true;
		case 0xFB03: appendUtf8Codepoints(out, {0x0046, 0x0046, 0x0049}); return true;
		case 0xFB04: appendUtf8Codepoints(out, {0x0046, 0x0046, 0x004C}); return true;
		case 0xFB05: appendUtf8Codepoints(out, {0x0053, 0x0054}); return true;
		case 0xFB06: appendUtf8Codepoints(out, {0x0053, 0x0054}); return true;
		case 0xFB13: appendUtf8Codepoints(out, {0x0544, 0x0546}); return true;
		case 0xFB14: appendUtf8Codepoints(out, {0x0544, 0x0535}); return true;
		case 0xFB15: appendUtf8Codepoints(out, {0x0544, 0x053B}); return true;
		case 0xFB16: appendUtf8Codepoints(out, {0x054E, 0x0546}); return true;
		case 0xFB17: appendUtf8Codepoints(out, {0x0544, 0x053D}); return true;
		default: return false;
	}
}

static void appendCaseMappedCodepoint(std::string &out, int32_t cp, bool upper) {
	if (upper && appendUppercaseExpansion(out, cp)) {
		return;
	}
	if (!upper && cp == 0x0130) {
		appendUtf8Codepoints(out, {0x0069, 0x0307});
		return;
	}
	int32_t mapped = upper ? duckdb::Utf8Proc::CodepointToUpper(cp) : duckdb::Utf8Proc::CodepointToLower(cp);
	if (!appendUtf8Codepoint(out, mapped)) {
		appendUtf8Codepoint(out, cp);
	}
}

static bool hasReDoSRisk(const std::string &pattern) {
	for (size_t i = 0; i < pattern.size(); ++i) {
		if (pattern[i] != '(' || (i > 0 && pattern[i - 1] == '\\')) {
			continue;
		}
		bool in_bracket = false;
		bool has_inner_quantifier = false;
		bool has_alternation = false;
		for (size_t j = i + 1; j < pattern.size(); ++j) {
			char c = pattern[j];
			if (c == '\\' && j + 1 < pattern.size()) {
				++j;
				continue;
			}
			if (c == '[') {
				in_bracket = true;
				continue;
			}
			if (c == ']') {
				in_bracket = false;
				continue;
			}
			if (in_bracket) {
				continue;
			}
			if (c == '(') {
				break;
			}
			if (c == ')') {
				if (j + 1 < pattern.size() && (pattern[j + 1] == '+' || pattern[j + 1] == '*')) {
					return has_inner_quantifier || has_alternation;
				}
				break;
			}
			if (c == '+' || c == '*') {
				has_inner_quantifier = true;
			} else if (c == '|') {
				has_alternation = true;
			}
		}
	}
	return false;
}

static const std::string &utf8CodepointRegex() {
	static const std::string utf8_codepoint =
	    "(?:[\\x00-\\x7F]|[\\xC2-\\xDF][\\x80-\\xBF]|[\\xE0-\\xEF][\\x80-\\xBF]{2}|[\\xF0-\\xF4][\\x80-\\xBF]{3})";
	return utf8_codepoint;
}

static std::string normalizeFHIRPathRegex(const std::string &pattern, bool multiline = false,
                                          bool ignore_case = false);

static std::regex_constants::syntax_option_type fhirpathRegexCompileOptions(const std::string &flags) {
	std::regex_constants::syntax_option_type options = std::regex_constants::ECMAScript;
	for (size_t i = 0; i < flags.size(); ++i) {
		char flag = flags[i];
		if (flag == 'i') {
			options = options | std::regex_constants::icase;
		} else if (flag == 'm') {
			// Handled by normalizeFHIRPathRegex()/line-wise replacement below.
		} else {
			// FP-10-F01: spec 5.6.9 defines only 'm' and 'i' as legal
			// matches()/replaceMatches() flag arguments; 's' (and anything
			// else) is rejected, matching the Python fallback
			// (_regex_flags). Inline leading (?s) groups are still PARSED
			// as a no-op via absorbLeadingInlineRegexFlags, which now
			// drops 's' instead of forwarding it here.
			throw FHIRPathSpecError("FHIRPath: invalid regex flags");
		}
	}
	return options;
}

static bool fhirpathRegexMultiline(const std::string &flags) {
	return flags.find('m') != std::string::npos;
}

static bool fhirpathRegexIgnoreCase(const std::string &flags) {
	return flags.find('i') != std::string::npos;
}

static bool hasLineAnchors(const std::string &pattern) {
	bool in_bracket = false;
	for (size_t i = 0; i < pattern.size(); ++i) {
		if (pattern[i] == '\\' && i + 1 < pattern.size()) {
			++i;
			continue;
		}
		if (pattern[i] == '[') {
			in_bracket = true;
		} else if (pattern[i] == ']') {
			in_bracket = false;
		} else if (!in_bracket && (pattern[i] == '^' || pattern[i] == '$')) {
			return true;
		}
	}
	return false;
}

static void validateFHIRPathRegex(const std::string &pattern, const std::string &flags = "") {
	if (pattern.size() > 1000) {
		throw FHIRPathSpecError("FHIRPath: regex pattern exceeds maximum length of 1000 characters");
	}
	if (hasReDoSRisk(pattern)) {
		throw FHIRPathSpecError("FHIRPath: regex pattern contains nested quantifiers or quantified alternations");
	}
	auto options = fhirpathRegexCompileOptions(flags);
	std::string normalized = normalizeFHIRPathRegex(pattern, fhirpathRegexMultiline(flags),
	                                                fhirpathRegexIgnoreCase(flags));
	static thread_local std::unordered_set<std::string> syntax_validated;
	if (syntax_validated.size() >= 256) {
		syntax_validated.clear();
	}
	std::string cache_key = normalized + "|" + flags;
	if (syntax_validated.find(cache_key) == syntax_validated.end()) {
		try {
			std::regex syntax_probe(normalized, options);
			(void)syntax_probe;
		} catch (const std::regex_error &e) {
			throw FHIRPathSpecError(std::string("FHIRPath: invalid regular expression: ") + e.what());
		}
		syntax_validated.insert(cache_key);
	}
}

// Thread-local regex cache to avoid recompilation in hot paths
static const std::regex &get_cached_regex(const std::string &pattern,
                                          std::regex_constants::syntax_option_type flags = std::regex_constants::ECMAScript) {
	if (pattern.size() > 1000) {
		throw FHIRPathSpecError("FHIRPath: regex pattern exceeds maximum length of 1000 characters");
	}
	static thread_local std::unordered_map<std::string, std::regex> cache;
	// Bound the cache to avoid unbounded memory growth per thread.
	if (cache.size() >= 256) {
		cache.clear();
	}
	// Key includes flags to distinguish different compilation modes
	std::string cache_key = pattern + "|" + std::to_string(static_cast<unsigned>(flags));
	auto it = cache.find(cache_key);
	if (it != cache.end()) {
		return it->second;
	}
	auto result = cache.emplace(cache_key, std::regex(pattern, flags));
	return result.first->second;
}

static size_t findRegexCharacterClassEnd(const std::string &pattern, size_t start) {
	size_t i = start + 1;
	if (i >= pattern.size()) {
		return std::string::npos;
	}
	if (pattern[i] == '^') {
		++i;
	}
	if (i < pattern.size() && pattern[i] == ']') {
		++i;
	}
	while (i < pattern.size()) {
		if (pattern[i] == '\\' && i + 1 < pattern.size()) {
			i += 2;
			continue;
		}
		if (pattern[i] == ']') {
			return i;
		}
		++i;
	}
	return std::string::npos;
}

static void appendRegexAlternativeLiteral(std::string &out, const std::string &literal) {
	for (size_t i = 0; i < literal.size(); ++i) {
		unsigned char c = static_cast<unsigned char>(literal[i]);
		if (c < 0x80 && std::string(".^$|()[]{}*+?\\").find(static_cast<char>(c)) != std::string::npos) {
			out += '\\';
		}
		out += literal[i];
	}
}

static void addUniqueRegexTerm(std::vector<std::string> &terms, const std::string &term) {
	if (term.empty()) {
		return;
	}
	if (std::find(terms.begin(), terms.end(), term) == terms.end()) {
		terms.push_back(term);
	}
}

static std::string caseMappedRegexTerm(int32_t cp, bool upper) {
	std::string mapped;
	appendCaseMappedCodepoint(mapped, cp, upper);
	return mapped;
}

static void addRegexCodepointTerms(std::vector<std::string> &terms, int32_t cp, const std::string &raw,
                                   bool ignore_case) {
	addUniqueRegexTerm(terms, raw);
	if (!ignore_case || cp <= 0x7F) {
		return;
	}
	addUniqueRegexTerm(terms, caseMappedRegexTerm(cp, true));
	addUniqueRegexTerm(terms, caseMappedRegexTerm(cp, false));
}

static std::string positiveRegexCharacterClassMatcher(const std::string &ascii_body,
                                                      const std::vector<std::string> &unicode_terms) {
	std::string matcher;
	matcher += "(?:";
	bool first = true;
	if (!ascii_body.empty()) {
		matcher += "[";
		matcher += ascii_body;
		matcher += "]";
		first = false;
	}
	for (size_t i = 0; i < unicode_terms.size(); ++i) {
		if (!first) {
			matcher += "|";
		}
		appendRegexAlternativeLiteral(matcher, unicode_terms[i]);
		first = false;
	}
	matcher += ")";
	return matcher;
}

struct RegexClassAtom {
	std::string text;
	int32_t cp;
	bool single_codepoint;
};

static RegexClassAtom readRegexClassAtom(const std::string &pattern, size_t &i, size_t end) {
	RegexClassAtom atom;
	atom.cp = 0;
	atom.single_codepoint = false;
	if (pattern[i] == '\\' && i + 1 < end) {
		atom.text = pattern.substr(i, 2);
		i += 2;
		return atom;
	}
	int char_bytes = 0;
	atom.cp = readUtf8Codepoint(pattern, i, char_bytes);
	atom.text = pattern.substr(i, static_cast<size_t>(char_bytes));
	atom.single_codepoint = true;
	i += static_cast<size_t>(char_bytes);
	return atom;
}

static void appendRegexClassAtom(const RegexClassAtom &atom, std::string &ascii_body,
                                 std::vector<std::string> &unicode_terms, bool ignore_case) {
	if (atom.single_codepoint && atom.cp > 0x7F) {
		addRegexCodepointTerms(unicode_terms, atom.cp, atom.text, ignore_case);
	} else {
		ascii_body += atom.text;
	}
}

static void appendRegexClassRange(const RegexClassAtom &first, const RegexClassAtom &last,
                                  std::string &ascii_body, std::vector<std::string> &unicode_terms,
                                  bool ignore_case) {
	if (!first.single_codepoint || !last.single_codepoint) {
		appendRegexClassAtom(first, ascii_body, unicode_terms, ignore_case);
		ascii_body += "-";
		appendRegexClassAtom(last, ascii_body, unicode_terms, ignore_case);
		return;
	}
	if (first.cp > last.cp) {
		throw FHIRPathSpecError("FHIRPath: invalid regex character range");
	}
	if (first.cp <= 0x7F && last.cp <= 0x7F) {
		ascii_body += first.text;
		ascii_body += "-";
		ascii_body += last.text;
		return;
	}
	for (int32_t cp = first.cp; cp <= last.cp; ++cp) {
		if (cp >= 0xD800 && cp <= 0xDFFF) {
			continue;
		}
		std::string term;
		if (!appendUtf8Codepoint(term, cp)) {
			continue;
		}
		addRegexCodepointTerms(unicode_terms, cp, term, ignore_case);
	}
}

static bool appendNormalizedRegexCharacterClass(std::string &normalized, const std::string &pattern, size_t start,
                                                size_t &end_out, bool ignore_case) {
	size_t end = findRegexCharacterClassEnd(pattern, start);
	if (end == std::string::npos) {
		return false;
	}

	bool negated = false;
	size_t i = start + 1;
	if (i < end && pattern[i] == '^') {
		negated = true;
		++i;
	}

	std::string ascii_body;
	std::vector<std::string> unicode_terms;
	while (i < end) {
		RegexClassAtom atom = readRegexClassAtom(pattern, i, end);
		if (i < end && pattern[i] == '-' && i + 1 < end) {
			++i;
			RegexClassAtom range_end = readRegexClassAtom(pattern, i, end);
			appendRegexClassRange(atom, range_end, ascii_body, unicode_terms, ignore_case);
		} else {
			appendRegexClassAtom(atom, ascii_body, unicode_terms, ignore_case);
		}
	}

	if (!negated && unicode_terms.empty()) {
		return false;
	}

	std::string positive = positiveRegexCharacterClassMatcher(ascii_body, unicode_terms);
	if (negated) {
		normalized += "(?:(?!";
		normalized += positive;
		normalized += ")";
		normalized += utf8CodepointRegex();
		normalized += ")";
	} else {
		normalized += positive;
	}
	end_out = end;
	return true;
}

// Returns true if the pattern character at position `i` is a regex quantifier
// that should bind to a whole-Unicode-scalar group rather than to a single
// trailing UTF-8 byte. Recognizes *, +, ?, {n}, {n,}, {n,m} per ECMAScript.
static bool isRegexQuantifierAhead(const std::string &pattern, size_t i) {
	if (i >= pattern.size()) return false;
	char c = pattern[i];
	if (c == '*' || c == '+' || c == '?') return true;
	if (c != '{') return false;
	// {n}, {n,}, {n,m} — must start with a digit, end with '}', and only
	// contain digits/commas in between.
	size_t j = i + 1;
	if (j >= pattern.size() || pattern[j] < '0' || pattern[j] > '9') return false;
	while (j < pattern.size() && pattern[j] >= '0' && pattern[j] <= '9') ++j;
	if (j < pattern.size() && pattern[j] == ',') ++j;
	while (j < pattern.size() && pattern[j] >= '0' && pattern[j] <= '9') ++j;
	return j < pattern.size() && pattern[j] == '}';
}

// std::regex operates over UTF-8 bytes. FHIRPath §5.6.9 requires regex behavior
// that allows Unicode characters, so codepoint-level constructs are expanded
// before std::regex sees them.
// FHIRPath §5.6.10 named-group syntax `(?<name>...)` (FP-10 SKEPTIC QA-001):
// std::regex ECMAScript cannot parse it, so normalizeFHIRPathRegex strips the
// names to plain capturing groups (group order/numbering preserved) and
// replaceMatches rewrites `${name}` for existing groups to numbered `$N`.
// Lookbehind `(?<=`/`(?<!` deliberately stays on the invalid path (spec
// sanctions only what its own examples need). Identifier scanning must accept
// single-char names.
static bool isFHIRPathGroupNameStart(char ch) {
	return std::isalpha(static_cast<unsigned char>(ch)) || ch == '_';
}

static bool isFHIRPathGroupNameChar(char ch) {
	return std::isalnum(static_cast<unsigned char>(ch)) || ch == '_';
}

// Matches `(?<name>` at position i (identifier start required so `(?<=` and
// `(?<!` lookbehind fall through unhandled). Returns the end of the group
// opening (index of '>') or npos.
static size_t fhirPathNamedGroupOpenEnd(const std::string &pattern, size_t i) {
	if (i + 3 >= pattern.size()) return std::string::npos;
	if (pattern[i] != '(' || pattern[i + 1] != '?' || pattern[i + 2] != '<') return std::string::npos;
	if (!isFHIRPathGroupNameStart(pattern[i + 3])) return std::string::npos;
	size_t j = i + 4;
	while (j < pattern.size() && isFHIRPathGroupNameChar(pattern[j])) ++j;
	if (j >= pattern.size() || pattern[j] != '>') return std::string::npos;
	return j;
}

// Ordered named-group names from the raw pattern (escapes and character
// classes respected). Position + 1 is the group number after translation.
static std::vector<std::string> fhirpathNamedGroupNumbers(const std::string &pattern) {
	std::vector<std::string> names;
	bool in_bracket = false;
	for (size_t i = 0; i < pattern.size(); ++i) {
		if (pattern[i] == '\\' && i + 1 < pattern.size()) {
			++i;
			continue;
		}
		if (pattern[i] == '[') {
			in_bracket = true;
		} else if (pattern[i] == ']') {
			in_bracket = false;
		} else if (!in_bracket) {
			size_t open_end = fhirPathNamedGroupOpenEnd(pattern, i);
			if (open_end != std::string::npos) {
				names.push_back(pattern.substr(i + 3, open_end - (i + 3)));
				i = open_end;
			}
		}
	}
	return names;
}

// Rewrite `${name}` for EXISTING named groups to `$N`. Everything else —
// `$N`, `$$`, `$word`, `${unknown}`, `${N}` (numeric braces) — passes through
// EXACTLY as the Python engine does (FP-10 substitution pass-through
// doctrine).
static std::string translateNamedGroupSubstitution(const std::string &sub,
                                                   const std::vector<std::string> &names) {
	if (names.empty() || sub.empty()) return sub;
	std::string out;
	for (size_t i = 0; i < sub.size(); ++i) {
		if (sub[i] == '$' && i + 1 < sub.size() && sub[i + 1] == '{') {
			size_t close = sub.find('}', i + 2);
			if (close != std::string::npos) {
				std::string ref = sub.substr(i + 2, close - (i + 2));
				bool numeric = !ref.empty() && ref.find_first_not_of("0123456789") == std::string::npos;
				if (!numeric) {
					for (size_t g = 0; g < names.size(); ++g) {
						if (names[g] == ref) {
							out += "$";
							out += std::to_string(g + 1);
							i = close;
							goto appended;
						}
					}
				}
			}
		}
		out += sub[i];
	appended:;
	}
	return out;
}

// Absorb a LEADING inline flag group `(?ims)` from the pattern into
// flags_text (FP-10 QA-002 doctrine). Only a pure flag group at position 0
// is absorbed; mid-pattern flags stay on the deferred dialect path (QA-003).
static std::string absorbLeadingInlineRegexFlags(const std::string &pattern, std::string &flags_text) {
	if (pattern.size() < 4 || pattern[0] != '(' || pattern[1] != '?') return pattern;
	size_t close = pattern.find(')');
	if (close == std::string::npos || close < 3) return pattern;
	std::string letters = pattern.substr(2, close - 2);
	if (letters.empty() || letters.find_first_not_of("ims") != std::string::npos) return pattern;
	for (char ch : letters) {
		// FP-10-F01: forward only 'i'/'m' to fhirpathRegexCompileOptions
		// (spec 5.6.9 flag set). 's' is silently dropped: the group is
		// still consumed so inline (?s) parses, and '.' already matches
		// across newlines on both engines, making it a semantic no-op.
		if (ch == 's') continue;
		if (flags_text.find(ch) == std::string::npos) flags_text += ch;
	}
	return pattern.substr(close + 1);
}

static std::string normalizeFHIRPathRegex(const std::string &pattern, bool multiline, bool ignore_case) {
	std::string normalized;
	bool in_bracket = false;
	for (size_t i = 0; i < pattern.size(); ++i) {
		if (pattern[i] == '\\' && i + 1 < pattern.size()) {
			normalized += pattern[i];
			normalized += pattern[i + 1];
			++i;
			continue;
		}
		if (!in_bracket) {
			size_t open_end = fhirPathNamedGroupOpenEnd(pattern, i);
			if (open_end != std::string::npos) {
				// FP-10 SKEPTIC QA-001: `(?<name>...)` -> plain capturing
				// group; numbering preserved so `$N` references keep working.
				normalized += '(';
				i = open_end;
				continue;
			}
		}
		if (pattern[i] == '[') {
			size_t class_end = std::string::npos;
			if (appendNormalizedRegexCharacterClass(normalized, pattern, i, class_end, ignore_case)) {
				i = class_end;
			} else {
				in_bracket = true;
				normalized += pattern[i];
			}
		} else if (pattern[i] == ']') {
			in_bracket = false;
			normalized += pattern[i];
		} else if (multiline && pattern[i] == '^' && !in_bracket) {
			normalized += "(?:^|\\r\\n|\\r|\\n)";
		} else if (multiline && pattern[i] == '$' && !in_bracket) {
			normalized += "(?:$|(?=\\r\\n|\\r|\\n))";
		} else if (pattern[i] == '$' && !in_bracket) {
			// PCRE $ (non-multiline): end of input, or immediately before a
			// single FINAL LF — the \r of CRLF is an ordinary character and
			// only the last newline counts ('ab\n' true, 'ab\r\n' /
			// 'ab\n\n' false), matching Python re and the fallback engine.
			normalized += "(?:$|(?=\\n$))";
		} else if (pattern[i] == '.' && !in_bracket) {
			normalized += utf8CodepointRegex();
		} else if (ignore_case && !in_bracket && static_cast<unsigned char>(pattern[i]) >= 0x80) {
			int char_bytes = 0;
			int32_t cp = readUtf8Codepoint(pattern, i, char_bytes);
			std::vector<std::string> terms;
			addRegexCodepointTerms(terms, cp, pattern.substr(i, static_cast<size_t>(char_bytes)), true);
			normalized += positiveRegexCharacterClassMatcher("", terms);
			i += static_cast<size_t>(char_bytes - 1);
		} else if (!in_bracket && static_cast<unsigned char>(pattern[i]) >= 0x80) {
			// Non-ASCII literal outside a character class. std::regex sees the
			// UTF-8 byte sequence; if a quantifier follows, it must bind to the
			// whole codepoint, not to the last continuation byte. Wrap in a
			// non-capturing group when a quantifier follows so 'é*' / 'é+' /
			// 'é?' / 'é{2}' / 'é{2,}' / 'é{2,3}' all behave per FHIRPath §5.6.9
			// (regexps operate on Unicode scalar values).
			int char_bytes = 0;
			readUtf8Codepoint(pattern, i, char_bytes);
			std::string literal = pattern.substr(i, static_cast<size_t>(char_bytes));
			size_t after = i + static_cast<size_t>(char_bytes);
			if (isRegexQuantifierAhead(pattern, after)) {
				normalized += "(?:";
				normalized += literal;
				normalized += ")";
			} else {
				normalized += literal;
			}
			i += static_cast<size_t>(char_bytes - 1);
		} else {
			normalized += pattern[i];
		}
	}
	return normalized;
}
// Forward declarations
static int countDecimalPlaces(const FPValue &val);
static std::string escapeJsonString(const std::string &s);
static bool quantityValuesEqual(const FPValue &a, const FPValue &b);
static bool isCalendarDurationUnit(const std::string &unit);
static bool isUcumDurationUnit(const std::string &unit);
static bool isSecondOrMillisecondDuration(const std::string &unit);
static bool isMixedCalendarUcumYearMonthDuration(const std::string &left_unit,
                                                 const std::string &right_unit);
// FP-13 HISTORIAN: forward declaration so quantityEqualState/quantityValuesEqual
// (defined earlier in file) can use isOffsetTemperatureUnit (defined later).
static bool isOffsetTemperatureUnit(const std::string &unit);
static std::string formatDecimalNumber(double value, const std::string &source_text);
static std::string shortestRoundTripText(double value);
static std::string jsonNumberText(yyjson_val *val);
static bool isNumericType(const FPValue &v);
// QA-D02-001: quantityEquivalentState (defined above roundDecimalSourceText)
// rounds a same-unit Quantity pair exactly, at the least precise operand's
// precision, instead of comparing converted doubles.
static std::string roundDecimalSourceText(const std::string &source_text, int64_t precision);

// Materialize a yyjson string into std::string preserving embedded NUL bytes.
// Required because yyjson_get_str() returns a NUL-terminated const char*, and
// the std::string(const char*) constructor stops at the first NUL byte. JSON
// strings can validly contain U+0000 escaped as "" (RFC 8259 §7), and
// FHIRPath §5.6 String Manipulation functions operate on the full Unicode
// content. Use yyjson_get_len() to capture the full byte range so length(),
// indexOf(), substring(), startsWith(), endsWith(), and contains() all observe
// the same characters as the Python fallback.
static inline std::string yyjsonStringToStd(yyjson_val *val) {
	if (!val || !yyjson_is_str(val)) return std::string();
	size_t len = yyjson_get_len(val);
	const char *s = yyjson_get_str(val);
	if (!s) return std::string();
	return std::string(s, len);
}


// --- Static helper functions (used throughout) ---

static FPValue::Type effectiveType(const FPValue &v) {
	if (v.type != FPValue::Type::JsonVal || !v.json_val) return v.type;
	if (yyjson_is_bool(v.json_val)) return FPValue::Type::Boolean;
	if (yyjson_is_int(v.json_val)) return FPValue::Type::Integer;
	if (yyjson_is_real(v.json_val)) return FPValue::Type::Decimal;
	if (yyjson_is_str(v.json_val)) return FPValue::Type::String;
	return v.type;
}

// v0.0.24 it5 (HISTORIAN): model-typed temporal fields (valueTime,
// effectiveDate, ...) carry fhir_type metadata from member access; consult
// it so they compare/order as their FHIR type instead of plain strings.
// Plain string LITERALS have no fhir_type and keep the lexical-shape-only
// route (FP-03 SKEPTIC QA-002 pin: '10:00' < @T10:30 stays empty).
static FPValue::Type temporalValueType(const FPValue &v) {
	auto t = effectiveType(v);
	if (t == FPValue::Type::String && !v.fhir_type.empty()) {
		std::string ft = v.fhir_type;
		std::transform(ft.begin(), ft.end(), ft.begin(), [](unsigned char c) {
			return static_cast<char>(std::tolower(c));
		});
		if (ft == "time") return FPValue::Type::Time;
		if (ft == "date") return FPValue::Type::Date;
		if (ft == "datetime" || ft == "instant") return FPValue::Type::DateTime;
	}
	return t;
}

static bool extractStrictInteger(const FPValue &v, int64_t &out) {
	if (v.type == FPValue::Type::Integer) {
		out = v.int_val;
		return true;
	}
	if (v.type == FPValue::Type::JsonVal && v.json_val &&
	    !yyjson_is_bool(v.json_val) && yyjson_is_int(v.json_val)) {
		out = yyjson_get_sint(v.json_val);
		return true;
	}
	return false;
}

static bool isFHIRPathIntegerString(const std::string &s) {
	if (s.empty()) return false;
	size_t pos = 0;
	if (s[0] == '+' || s[0] == '-') {
		if (s.size() == 1) return false;
		pos = 1;
	}
	for (; pos < s.size(); ++pos) {
		if (!std::isdigit(static_cast<unsigned char>(s[pos]))) return false;
	}
	return true;
}

static bool isFHIRPathDecimalString(const std::string &s) {
	if (s.empty()) return false;
	size_t pos = 0;
	if (s[0] == '+' || s[0] == '-') {
		if (s.size() == 1) return false;
		pos = 1;
	}
	bool saw_digit = false;
	for (; pos < s.size(); ++pos) {
		if (std::isdigit(static_cast<unsigned char>(s[pos]))) {
			saw_digit = true;
			continue;
		}
		break;
	}
	if (!saw_digit) return false;
	if (pos == s.size()) return true;
	if (s[pos] != '.') return false;
	++pos;
	if (pos == s.size()) return false;
	for (; pos < s.size(); ++pos) {
		if (!std::isdigit(static_cast<unsigned char>(s[pos]))) return false;
	}
	return true;
}

static bool isFHIRPathLongDecimalString(const std::string &s) {
	if (s.size() < 2 || s[s.size() - 1] != 'L') return false;
	size_t pos = 0;
	if (s[0] == '+' || s[0] == '-') {
		if (s.size() == 2) return false;
		pos = 1;
	}
	for (; pos + 1 < s.size(); ++pos) {
		if (!std::isdigit(static_cast<unsigned char>(s[pos]))) return false;
	}
	return true;
}

static std::string stripLeadingIntegerZeros(std::string digits) {
	size_t first_digit = digits.find_first_not_of('0');
	if (first_digit == std::string::npos) return "0";
	if (first_digit > 0) digits.erase(0, first_digit);
	return digits;
}

static std::string addOneIntegerMagnitude(std::string digits) {
	digits = stripLeadingIntegerZeros(digits);
	bool carry = true;
	for (int i = static_cast<int>(digits.size()) - 1; carry && i >= 0; --i) {
		if (digits[static_cast<size_t>(i)] == '9') {
			digits[static_cast<size_t>(i)] = '0';
		} else {
			digits[static_cast<size_t>(i)]++;
			carry = false;
		}
	}
	if (carry) digits.insert(digits.begin(), '1');
	return digits;
}

static bool integerTextToInt64(const std::string &text, int64_t &out) {
	if (text.empty()) return false;
	bool negative = text[0] == '-';
	size_t pos = (text[0] == '-' || text[0] == '+') ? 1 : 0;
	if (pos == text.size()) return false;
	std::string digits = text.substr(pos);
	for (char ch : digits) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
	}
	digits = stripLeadingIntegerZeros(digits);
	std::string limit = negative ? "9223372036854775808" : "9223372036854775807";
	if (digits.size() > limit.size() || (digits.size() == limit.size() && digits > limit)) {
		return false;
	}
	try {
		out = std::stoll((negative ? "-" : "") + digits);
		return true;
	} catch (const std::exception &) {
		return false;
	}
}

static FPValue makeIntegralMathValueFromText(const std::string &text) {
	int64_t int_value = 0;
	if (integerTextToInt64(text, int_value)) {
		return FPValue::FromInteger(int_value);
	}
	std::istringstream iss(text);
	double decimal_value = 0.0;
	iss >> decimal_value;
	FPValue out = FPValue::FromDecimal(decimal_value);
	out.source_text = text;
	return out;
}

enum class IntegralMathOp {
	Ceiling,
	Floor,
	Truncate
};

static bool integralTextFromDecimalSource(const std::string &source_text, IntegralMathOp op, std::string &out) {
	if (source_text.empty() || source_text.find('e') != std::string::npos ||
	    source_text.find('E') != std::string::npos) {
		return false;
	}
	std::string text = source_text;
	bool negative = false;
	if (!text.empty() && (text[0] == '-' || text[0] == '+')) {
		negative = text[0] == '-';
		text.erase(0, 1);
	}
	size_t dot = text.find('.');
	std::string int_part = dot == std::string::npos ? text : text.substr(0, dot);
	std::string frac_part = dot == std::string::npos ? "" : text.substr(dot + 1);
	if (int_part.empty()) int_part = "0";
	for (char ch : int_part) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
	}
	bool has_nonzero_fraction = false;
	for (char ch : frac_part) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
		if (ch != '0') has_nonzero_fraction = true;
	}
	std::string magnitude = stripLeadingIntegerZeros(int_part);
	if (has_nonzero_fraction) {
		if (!negative && op == IntegralMathOp::Ceiling) {
			magnitude = addOneIntegerMagnitude(magnitude);
		} else if (negative && op == IntegralMathOp::Floor) {
			magnitude = addOneIntegerMagnitude(magnitude);
		}
	}
	out = (negative && magnitude != "0" ? "-" : "") + magnitude;
	return true;
}

static bool decimalIdentityTextFromNumericValue(const FPValue &val, std::string &out) {
	if (!isNumericType(val)) return false;
	if (!val.source_text.empty()) {
		out = val.source_text;
	} else {
		int64_t int_value = 0;
		if (extractStrictInteger(val, int_value)) {
			out = std::to_string(int_value);
		} else if (val.type == FPValue::Type::Decimal) {
			out = formatDecimalNumber(val.decimal_val, "");
		} else if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_real(val.json_val)) {
			out = jsonNumberText(val.json_val);
		} else {
			return false;
		}
	}
	if (out.find('.') == std::string::npos && out.find('e') == std::string::npos &&
	    out.find('E') == std::string::npos) {
		out += ".0";
	}
	return true;
}

static bool fhirTypeIsA(const std::string &type_name, const std::string &parent_type) {
	if (type_name == parent_type) return true;

	static const std::unordered_map<std::string, std::string> hierarchy = {
		{"Address", "Element"},
		{"Age", "Quantity"},
		{"Account", "DomainResource"},
		{"ActivityDefinition", "DomainResource"},
		{"AdverseEvent", "DomainResource"},
		{"AllergyIntolerance", "DomainResource"},
		{"Annotation", "Element"},
		{"Appointment", "DomainResource"},
		{"AppointmentResponse", "DomainResource"},
		{"Attachment", "Element"},
		{"AuditEvent", "DomainResource"},
		{"BackboneElement", "Element"},
		{"Basic", "DomainResource"},
		{"Binary", "Resource"},
		{"BiologicallyDerivedProduct", "DomainResource"},
		{"BodyStructure", "DomainResource"},
		{"Bundle", "Resource"},
		{"CapabilityStatement", "DomainResource"},
		{"CarePlan", "DomainResource"},
		{"CareTeam", "DomainResource"},
		{"CatalogEntry", "DomainResource"},
		{"ChargeItem", "DomainResource"},
		{"ChargeItemDefinition", "DomainResource"},
		{"Claim", "DomainResource"},
		{"ClaimResponse", "DomainResource"},
		{"ClinicalImpression", "DomainResource"},
		{"CodeSystem", "DomainResource"},
		{"CodeableConcept", "Element"},
		{"Coding", "Element"},
		{"Communication", "DomainResource"},
		{"CommunicationRequest", "DomainResource"},
		{"CompartmentDefinition", "DomainResource"},
		{"Composition", "DomainResource"},
		{"ConceptMap", "DomainResource"},
		{"Condition", "DomainResource"},
		{"Consent", "DomainResource"},
		{"ContactPoint", "Element"},
		{"Contract", "DomainResource"},
		{"Count", "Quantity"},
		{"Coverage", "DomainResource"},
		{"CoverageEligibilityRequest", "DomainResource"},
		{"CoverageEligibilityResponse", "DomainResource"},
		{"DetectedIssue", "DomainResource"},
		{"Device", "DomainResource"},
		{"DeviceDefinition", "DomainResource"},
		{"DeviceMetric", "DomainResource"},
		{"DeviceRequest", "DomainResource"},
		{"DeviceUseStatement", "DomainResource"},
		{"DiagnosticReport", "DomainResource"},
		{"Distance", "Quantity"},
		{"DocumentManifest", "DomainResource"},
		{"DocumentReference", "DomainResource"},
		{"DomainResource", "Resource"},
		{"Dosage", "BackboneElement"},
		{"Duration", "Quantity"},
		{"EffectEvidenceSynthesis", "DomainResource"},
		{"Encounter", "DomainResource"},
		{"Endpoint", "DomainResource"},
		{"EnrollmentRequest", "DomainResource"},
		{"EnrollmentResponse", "DomainResource"},
		{"EpisodeOfCare", "DomainResource"},
		{"EventDefinition", "DomainResource"},
		{"Evidence", "DomainResource"},
		{"EvidenceVariable", "DomainResource"},
		{"ExampleScenario", "DomainResource"},
		{"ExplanationOfBenefit", "DomainResource"},
		{"FamilyMemberHistory", "DomainResource"},
		{"Flag", "DomainResource"},
		{"Goal", "DomainResource"},
		{"GraphDefinition", "DomainResource"},
		{"Group", "DomainResource"},
		{"GuidanceResponse", "DomainResource"},
		{"HealthcareService", "DomainResource"},
		{"Extension", "Element"},
		{"HumanName", "Element"},
		{"Identifier", "Element"},
		{"ImagingStudy", "DomainResource"},
		{"Immunization", "DomainResource"},
		{"ImmunizationEvaluation", "DomainResource"},
		{"ImmunizationRecommendation", "DomainResource"},
		{"ImplementationGuide", "DomainResource"},
		{"InsurancePlan", "DomainResource"},
		{"Invoice", "DomainResource"},
		{"Library", "DomainResource"},
		{"Linkage", "DomainResource"},
		{"List", "DomainResource"},
		{"Location", "DomainResource"},
		{"Measure", "DomainResource"},
		{"MeasureReport", "DomainResource"},
		{"Media", "DomainResource"},
		{"Medication", "DomainResource"},
		{"MedicationAdministration", "DomainResource"},
		{"MedicationDispense", "DomainResource"},
		{"MedicationKnowledge", "DomainResource"},
		{"MedicationRequest", "DomainResource"},
		{"MedicationStatement", "DomainResource"},
		{"MedicinalProduct", "DomainResource"},
		{"MedicinalProductAuthorization", "DomainResource"},
		{"MedicinalProductContraindication", "DomainResource"},
		{"MedicinalProductIndication", "DomainResource"},
		{"MedicinalProductIngredient", "DomainResource"},
		{"MedicinalProductInteraction", "DomainResource"},
		{"MedicinalProductManufactured", "DomainResource"},
		{"MedicinalProductPackaged", "DomainResource"},
		{"MedicinalProductPharmaceutical", "DomainResource"},
		{"MedicinalProductUndesirableEffect", "DomainResource"},
		{"MessageDefinition", "DomainResource"},
		{"MessageHeader", "DomainResource"},
		{"Meta", "Element"},
		{"MolecularSequence", "DomainResource"},
		{"Money", "Quantity"},
		{"NamingSystem", "DomainResource"},
		{"Narrative", "Element"},
		{"NutritionOrder", "DomainResource"},
		{"Observation", "DomainResource"},
		{"ObservationDefinition", "DomainResource"},
		{"OperationDefinition", "DomainResource"},
		{"OperationOutcome", "DomainResource"},
		{"Organization", "DomainResource"},
		{"OrganizationAffiliation", "DomainResource"},
		{"Parameters", "Resource"},
		{"Patient", "DomainResource"},
		{"PaymentNotice", "DomainResource"},
		{"PaymentReconciliation", "DomainResource"},
		{"Period", "Element"},
		{"Person", "DomainResource"},
		{"PlanDefinition", "DomainResource"},
		{"Practitioner", "DomainResource"},
		{"PractitionerRole", "DomainResource"},
		{"Procedure", "DomainResource"},
		{"Provenance", "DomainResource"},
		{"Quantity", "Element"},
		{"Questionnaire", "DomainResource"},
		{"QuestionnaireResponse", "DomainResource"},
		{"Range", "Element"},
		{"Ratio", "Element"},
		{"Reference", "Element"},
		{"RelatedPerson", "DomainResource"},
		{"RequestGroup", "DomainResource"},
		{"ResearchDefinition", "DomainResource"},
		{"ResearchElementDefinition", "DomainResource"},
		{"ResearchStudy", "DomainResource"},
		{"ResearchSubject", "DomainResource"},
		{"RiskAssessment", "DomainResource"},
		{"RiskEvidenceSynthesis", "DomainResource"},
		{"SampledData", "Element"},
		// FHIR R4 profile on Quantity (https://hl7.org/fhir/R4/datatypes.html#SimpleQuantity).
		// Added in FP-15 HISTORIAN iteration 1 (2026-06-29) QA-003 — was missing,
		// causing `X is SimpleQuantity` / `X as SimpleQuantity` to be rejected
		// as invalid type specifiers in native C++ while the Python fallback
		// accepted them.
		{"SimpleQuantity", "Quantity"},
		{"Schedule", "DomainResource"},
		{"SearchParameter", "DomainResource"},
		{"ServiceRequest", "DomainResource"},
		{"Signature", "Element"},
		{"Slot", "DomainResource"},
		{"Specimen", "DomainResource"},
		{"SpecimenDefinition", "DomainResource"},
		{"StructureDefinition", "DomainResource"},
		{"StructureMap", "DomainResource"},
		{"Subscription", "DomainResource"},
		{"Substance", "DomainResource"},
		{"SubstanceNucleicAcid", "DomainResource"},
		{"SubstancePolymer", "DomainResource"},
		{"SubstanceProtein", "DomainResource"},
		{"SubstanceReferenceInformation", "DomainResource"},
		{"SubstanceSourceMaterial", "DomainResource"},
		{"SubstanceSpecification", "DomainResource"},
		{"SupplyDelivery", "DomainResource"},
		{"SupplyRequest", "DomainResource"},
		{"Task", "DomainResource"},
		{"TerminologyCapabilities", "DomainResource"},
		{"TestReport", "DomainResource"},
		{"TestScript", "DomainResource"},
		{"Timing", "BackboneElement"},
		{"ValueSet", "DomainResource"},
		{"VerificationResult", "DomainResource"},
		{"VisionPrescription", "DomainResource"},
		{"canonical", "uri"},
		{"code", "string"},
		{"id", "string"},
		// FP-02 EXPLORER QA-002 (2026-08-16): FHIR R4 has no dateTime-derived
		// primitives — instant is a sibling primitive under Element (matches
		// the canonical models/r4/type2Parent.json and the Python fallback's
		// fhir_types_generated.py). The stale instant->dateTime edge made
		// `issued is dateTime` true while `issued.type().name` said 'instant'.
		{"instant", "Element"},
		{"markdown", "string"},
		{"oid", "uri"},
		{"positiveInt", "integer"},
		{"unsignedInt", "integer"},
		{"url", "uri"},
		{"uuid", "uri"},
		{"uri", "string"}
	};

	std::string current = type_name;
	for (int depth = 0; depth < 16; ++depth) {
		auto it = hierarchy.find(current);
		if (it == hierarchy.end()) return false;
		current = it->second;
		if (current == parent_type) return true;
	}
	return false;
}

static bool isKnownFHIRType(const std::string &type_name) {
	if (type_name.empty()) return false;
	if (type_name == "Any" || type_name == "Resource" || type_name == "Element") return true;
	static const std::unordered_set<std::string> primitives = {
		"base64Binary", "boolean", "canonical", "code", "date", "dateTime",
		"decimal", "id", "instant", "integer", "markdown", "oid", "positiveInt",
		"string", "time", "unsignedInt", "uri", "url", "uuid", "xhtml"
	};
	if (primitives.find(type_name) != primitives.end()) return true;
	return fhirTypeIsA(type_name, "Resource") || fhirTypeIsA(type_name, "Element");
}

static std::string normalizeFHIRChoiceTypeName(const std::string &type_name) {
	static const std::unordered_map<std::string, std::string> primitive_names = {
		{"Base64Binary", "base64Binary"},
		{"Boolean", "boolean"},
		{"Canonical", "canonical"},
		{"Code", "code"},
		{"Date", "date"},
		{"DateTime", "dateTime"},
		{"Decimal", "decimal"},
		{"Id", "id"},
		{"Instant", "instant"},
		{"Integer", "integer"},
		{"Markdown", "markdown"},
		{"Oid", "oid"},
		{"PositiveInt", "positiveInt"},
		{"String", "string"},
		{"Time", "time"},
		{"UnsignedInt", "unsignedInt"},
		{"Uri", "uri"},
		{"Url", "url"},
		{"Uuid", "uuid"},
		{"Xhtml", "xhtml"}
	};
	auto it = primitive_names.find(type_name);
	return it == primitive_names.end() ? type_name : it->second;
}

static bool isKnownSystemType(const std::string &type_name) {
	static const std::unordered_set<std::string> known = {
		"Any", "Boolean", "Integer", "Decimal", "String", "Date", "DateTime",
		"Time", "Quantity"
	};
	return known.find(type_name) != known.end();
}

static bool isKnownTypeSpecifier(const std::string &ns, const std::string &target) {
	if (target.empty()) return false;
	if (ns == "System") return isKnownSystemType(target) || isKnownFHIRType(target);
	if (ns == "FHIR") return isKnownFHIRType(target);
	if (ns.empty()) {
		return isKnownFHIRType(target) || isKnownSystemType(target);
	}
	return false;
}

static bool isDistinctSystemTypeName(const std::string &type_name) {
	return type_name == "Any" || type_name == "Boolean" || type_name == "Integer" ||
	       type_name == "Decimal" || type_name == "String" || type_name == "Date" ||
	       type_name == "DateTime" || type_name == "Time";
}

static bool isFHIRPrimitiveTypeName(const std::string &type_name) {
	return !type_name.empty() && std::islower(static_cast<unsigned char>(type_name[0]));
}

static bool collectTypeNameParts(const ASTNode &node, std::vector<std::string> &parts) {
	if (node.type != NodeType::MemberAccess) return false;
	if (node.source) {
		if (!collectTypeNameParts(*node.source, parts)) return false;
	}
	if (node.name.empty()) return false;
	parts.push_back(node.name);
	return true;
}

static std::string typeNameFromSpecifierNode(const ASTNode &node) {
	std::vector<std::string> parts;
	if (!collectTypeNameParts(node, parts) || parts.empty()) {
		throw FHIRPathSpecError("Type argument must be a type specifier");
	}
	std::string type_name;
	for (size_t i = 0; i < parts.size(); ++i) {
		if (i > 0) type_name += ".";
		type_name += parts[i];
	}
	return type_name;
}

static bool isNumericType(const FPValue &v) {
	auto t = effectiveType(v);
	return t == FPValue::Type::Integer || t == FPValue::Type::Decimal;
}

static bool isDateTimeType(const FPValue &v) {
	auto t = temporalValueType(v);
	if (t == FPValue::Type::Date || t == FPValue::Type::DateTime || t == FPValue::Type::Time) return true;
	// Check for date-like strings (from JSON)
	if (t == FPValue::Type::String) {
		std::string s;
		if (v.type == FPValue::Type::JsonVal && v.json_val && yyjson_is_str(v.json_val))
			s = yyjsonStringToStd(v.json_val);
		else if (v.type == FPValue::Type::String)
			s = v.string_val;
		if (s.size() >= 4 && std::isdigit((unsigned char)s[0]) && std::isdigit((unsigned char)s[1]) &&
		    std::isdigit((unsigned char)s[2]) && std::isdigit((unsigned char)s[3])) {
			if (s.size() == 4) return true; // YYYY
			if (s.size() >= 7 && s[4] == '-') return true; // YYYY-MM...
		}
	}
	return false;
}

static double getNumericValue(const FPValue &v) {
	if (v.type == FPValue::Type::Integer) return static_cast<double>(v.int_val);
	if (v.type == FPValue::Type::Decimal) return v.decimal_val;
	if (v.type == FPValue::Type::Quantity) return v.quantity_value;
	if (v.type == FPValue::Type::JsonVal && v.json_val) {
		if (yyjson_is_int(v.json_val)) return static_cast<double>(yyjson_get_sint(v.json_val));
		if (yyjson_is_real(v.json_val)) return yyjson_get_real(v.json_val);
		if (yyjson_is_num(v.json_val)) return yyjson_get_num(v.json_val);
	}
	return 0.0;
}

// Forward declarations for date parsing (defined later in this file)
struct DateTimeParts {
	int year, month, day, hour, minute, second, millisecond;
	int tz_offset_minutes; // offset from UTC in minutes, INT_MIN if no TZ
	int precision; // 1=year,2=month,3=day,4=hour,5=minute,6=second,7=millisecond
	// FP-14 HISTORIAN QA-001: full fractional-second digit string ("" = none).
	// Kept untruncated so ordering/equality can apply §6.2 decimal comparison
	// semantics to sub-second digits instead of the 3-digit millisecond int.
	std::string frac_digits;
	bool valid;
};
static DateTimeParts parseDateTimeParts(const std::string &s);
static DateTimeParts parseTimeParts(const std::string &s);
static bool parseTemporalWithFormat(const std::string &value, const std::string &format,
                                    bool want_datetime, std::string &out);
static int compareDateTimes(const std::string &a, const std::string &b,
                            FPValue::Type a_type, FPValue::Type b_type,
                            bool is_equivalence, bool is_equality);
static std::string formatDecimalNumber(double value, const std::string &source_text = "");

static std::string rawStringValue(const FPValue &v) {
	if (v.type == FPValue::Type::String || v.type == FPValue::Type::Date ||
	    v.type == FPValue::Type::DateTime || v.type == FPValue::Type::Time) {
		return v.string_val;
	}
	if (v.type == FPValue::Type::JsonVal && v.json_val && yyjson_is_str(v.json_val)) {
		return yyjsonStringToStd(v.json_val);
	}
	return "";
}

static FPValue::Type temporalArithmeticType(const FPValue &v) {
	auto t = effectiveType(v);
	if (t == FPValue::Type::Date || t == FPValue::Type::DateTime || t == FPValue::Type::Time) {
		return t;
	}
	if (!v.fhir_type.empty()) {
		std::string ft = v.fhir_type;
		std::transform(ft.begin(), ft.end(), ft.begin(), [](unsigned char c) {
			return static_cast<char>(std::tolower(c));
		});
		if (ft == "date") return FPValue::Type::Date;
		if (ft == "datetime" || ft == "instant") return FPValue::Type::DateTime;
		if (ft == "time") return FPValue::Type::Time;
	}
	std::string s = rawStringValue(v);
	if (!s.empty()) {
		DateTimeParts tp = parseTimeParts(s);
		if (tp.valid && tp.precision > 0) return FPValue::Type::Time;
		DateTimeParts dp = parseDateTimeParts(s);
		if (dp.valid && dp.precision > 0) {
			return s.find('T') == std::string::npos ? FPValue::Type::Date : FPValue::Type::DateTime;
		}
	}
	return t;
}

static std::string normalizeTimeLiteralString(const std::string &s) {
	std::string out = s;
	if (!out.empty() && out[0] == 'T') {
		out = out.substr(1);
	}
	return out;
}

// Standalone string conversion for FPValue equality (avoids needing Evaluator::toString).
// Only handles types used by fpValuesEqual for string-based comparison.
static std::string fpValueToString(const FPValue &val) {
	switch (val.type) {
	case FPValue::Type::String:
	case FPValue::Type::Date:
	case FPValue::Type::DateTime:
	case FPValue::Type::Time:
		return val.string_val;
	case FPValue::Type::Integer:
		return std::to_string(val.int_val);
	case FPValue::Type::Decimal: {
		std::ostringstream oss;
		oss << std::setprecision(17) << val.decimal_val;
		return oss.str();
	}
	case FPValue::Type::Boolean:
		return val.bool_val ? "true" : "false";
	case FPValue::Type::JsonVal:
		if (val.json_val && yyjson_is_str(val.json_val))
			return yyjson_get_str(val.json_val);
		if (val.json_val && yyjson_is_bool(val.json_val))
			return yyjson_get_bool(val.json_val) ? "true" : "false";
		if (val.json_val && yyjson_is_int(val.json_val))
			return std::to_string(yyjson_get_sint(val.json_val));
		if (val.json_val && yyjson_is_real(val.json_val)) {
			std::ostringstream oss;
			oss << yyjson_get_real(val.json_val);
			return oss.str();
		}
		if (val.json_val && (yyjson_is_obj(val.json_val) || yyjson_is_arr(val.json_val))) {
			// Serialize complex JSON values for equality comparison
			char *json = yyjson_val_write(val.json_val, 0, nullptr);
			if (json) {
				std::string result(json);
				free(json);
				return result;
			}
		}
		return "";
	default:
		return "";
	}
}

static double convertQuantityToBase(double value, const std::string &unit, std::string &base_unit);
// FP-01 SKEPTIC QA-003 (2026-08-16): forward declarations for the §5.5.7
// unanchored calendar-factor comparison helpers (defined near the other
// duration-unit helpers below).
static bool yearMonthMonthsFactor(const std::string &unit, double &factor);
static double unanchoredDurationSeconds(double value, const std::string &unit,
                                        std::string &base_unit);

// BEGIN GENERATED UNICODE CASEFOLD
// Full case folding (Unicode 14.0, Python 3.11 `str.casefold()`), the
// normalization the Python fallback applies for §6.1.2 String Equivalence
// (fhir4ds/fhirpath/engine/invocations/equality.py::normalize_string).
// Entry forms: `lo-hi+delta` (a run of code points folding to cp + delta),
// `cp=cp` (single code point), `cp=cp,cp` (expanding fold, e.g. ß -> ss).
// v0.0.33 QA-D02-004: upper-casing is not a case-insensitive equivalence
// under Unicode (`'ı' ~ 'I'` was true and `'ß' ~ 'ẞ'` false natively).
// This table is DERIVED from the Python fallback, the conformance
// authority; never hand-edit it.
static const char *kUnicodeCaseFold =
	"41-5a+20;b5=3bc;c0-d6+20;d8-de+20;100=101;102=103;104=105;106=107;108=109;10a=10b;10c=10d;10e=10f;110=111;112=113;114=115;116=117;118=119;11a=11b;11c=11d;11e=11f;120=121;122=123;124=125;126=127;128=129;12a=12b;12c=12d;12e=12f;132=133;134=135;136=137;139=13a;13b=13c;13d=13e;13f=140;141=142;143=144;145=146;147=148;14a=14b;14c=14d;14e=14f;150=151;152=153;154=155;156=157;158=159;15a=15b;15c=15d;15e=15f;160=161;162=163;164=165;166=167;168=169;16a=16b;16c=16d;16e=16f;170=171;172=173;174=175;176=177;178=ff;179=17a;17b=17c;17d=17e;17f=73;181=253;182=183;184=185;186=254;187=188;189=256;18a=257;18b=18c;18e=1dd;18f=259;190=25b;191=192;193=260;194=263;196=269;197=268;198=199;19c=26f;19d=272;19f=275;1a0=1a1;1a2=1a3;1a4=1a5;1a6=280;1a7=1a8;1a9=283;1ac=1ad;1ae=288;1af=1b0;1b1=28a;1b2=28b;1b3=1b4;1b5=1b6;1b7=292;1b8=1b9;1bc=1bd;1c4=1c6;1c5=1c6;1c7=1c9;1c8=1c9;1ca=1cc;1cb=1cc;1cd=1ce;1cf=1d0;1d1=1d2;1d3=1d4;1d5=1d6;1d7=1d8;1d9=1da;1db=1dc;1de=1df;1e0=1e1;1e2=1e3;1e4=1e5;1e6=1e7;1e8=1e9;1ea=1eb;1ec=1ed;1ee=1ef;1f1=1f3;1f2=1f3;1f4=1f5;1f6=195;1f7=1bf;1f8=1f9;1fa=1fb;1fc=1fd;1fe=1ff;200=201;202=203;204=205;206=207;208=209;20a=20b;20c=20d;20e=20f;210=211;212=213;214=215;216=217;218=219;21a=21b;21c=21d;21e=21f;220=19e;222=223;224=225;226=227;228=229;22a=22b;22c=22d;22e=22f;230=231;232=233;23a=2c65;23b=23c;23d=19a;23e=2c66;241=242;243=180;244=289;245=28c;246=247;248=249;24a=24b;24c=24d;24e=24f;345=3b9;370=371;372=373;376=377;37f=3f3;386=3ac;388-38a+25;38c=3cc;38e=3cd;38f=3ce;391-3a1+20;3a3-3ab+20;3c2=3c3;3cf=3d7;3d0=3b2;3d1=3b8;3d5=3c6;3d6=3c0;3d8=3d9;3da=3db;3dc=3dd;3de=3df;3e0=3e1;3e2=3e3;3e4=3e5;3e6=3e7;3e8=3e9;3ea=3eb;3ec=3ed;3ee=3ef;3f0=3ba;3f1=3c1;3f4=3b8;3f5=3b5;3f7=3f8;3f9=3f2;3fa=3fb;3fd-3ff+-82;400-40f+50;410-42f+20;460=461;462=463;464=465;466=467;468=469;46a=46b;46c=46d;46e=46f;470=471;472=473;474=475;476=477;478=479;47a=47b;47c=47d;47e=47f;480=481;48a=48b;48c=48d;48e=48f;490=491;492=493;494=495;496=497;498=499;49a=49b;49c=49d;49e=49f;4a0=4a1;4a2=4a3;4a4=4a5;4a6=4a7;4a8=4a9;4aa=4ab;4ac=4ad;4ae=4af;4b0=4b1;4b2=4b3;4b4=4b5;4b6=4b7;4b8=4b9;4ba=4bb;4bc=4bd;4be=4bf;4c0=4cf;4c1=4c2;4c3=4c4;4c5=4c6;4c7=4c8;4c9=4ca;4cb=4cc;4cd=4ce;4d0=4d1;4d2=4d3;4d4=4d5;4d6=4d7;4d8=4d9;4da=4db;4dc=4dd;4de=4df;4e0=4e1;4e2=4e3;4e4=4e5;4e6=4e7;4e8=4e9;4ea=4eb;4ec=4ed;4ee=4ef;4f0=4f1;4f2=4f3;4f4=4f5;4f6=4f7;4f8=4f9;4fa=4fb;4fc=4fd;4fe=4ff;500=501;502=503;504=505;506=507;508=509;50a=50b;50c=50d;50e=50f;510=511;512=513;514=515;516=517;518=519;51a=51b;51c=51d;51e=51f;520=521;522=523;524=525;526=527;528=529;52a=52b;52c=52d;52e=52f;531-556+30;10a0-10c5+1c60;10c7=2d27;10cd=2d2d;13f8-13fd+-8;1c80=432;1c81=434;1c82=43e;1c83=441;1c84=442;1c85=442;1c86=44a;1c87=463;1c88=a64b;1c90-1cba+-bc0;1cbd-1cbf+-bc0;1e00=1e01;1e02=1e03;1e04=1e05;1e06=1e07;1e08=1e09;1e0a=1e0b;1e0c=1e0d;1e0e=1e0f;1e10=1e11;1e12=1e13;1e14=1e15;1e16=1e17;1e18=1e19;1e1a=1e1b;1e1c=1e1d;1e1e=1e1f;1e20=1e21;1e22=1e23;1e24=1e25;1e26=1e27;1e28=1e29;1e2a=1e2b;1e2c=1e2d;1e2e=1e2f;1e30=1e31;1e32=1e33;1e34=1e35;1e36=1e37;1e38=1e39;1e3a=1e3b;1e3c=1e3d;1e3e=1e3f;1e40=1e41;1e42=1e43;1e44=1e45;1e46=1e47;1e48=1e49;1e4a=1e4b;1e4c=1e4d;1e4e=1e4f;1e50=1e51;1e52=1e53;1e54=1e55;1e56=1e57;1e58=1e59;1e5a=1e5b;1e5c=1e5d;1e5e=1e5f;1e60=1e61;1e62=1e63;1e64=1e65;1e66=1e67;1e68=1e69;1e6a=1e6b;1e6c=1e6d;1e6e=1e6f;1e70=1e71;1e72=1e73;1e74=1e75;1e76=1e77;1e78=1e79;1e7a=1e7b;1e7c=1e7d;1e7e=1e7f;1e80=1e81;1e82=1e83;1e84=1e85;1e86=1e87;1e88=1e89;1e8a=1e8b;1e8c=1e8d;1e8e=1e8f;1e90=1e91;1e92=1e93;1e94=1e95;1e9b=1e61;1ea0=1ea1;1ea2=1ea3;1ea4=1ea5;1ea6=1ea7;1ea8=1ea9;1eaa=1eab;1eac=1ead;1eae=1eaf;1eb0=1eb1;1eb2=1eb3;1eb4=1eb5;1eb6=1eb7;1eb8=1eb9;1eba=1ebb;1ebc=1ebd;1ebe=1ebf;1ec0=1ec1;1ec2=1ec3;1ec4=1ec5;1ec6=1ec7;1ec8=1ec9;1eca=1ecb;1ecc=1ecd;1ece=1ecf;1ed0=1ed1;1ed2=1ed3;1ed4=1ed5;1ed6=1ed7;1ed8=1ed9;1eda=1edb;1edc=1edd;1ede=1edf;1ee0=1ee1;1ee2=1ee3;1ee4=1ee5;1ee6=1ee7;1ee8=1ee9;1eea=1eeb;1eec=1eed;1eee=1eef;1ef0=1ef1;1ef2=1ef3;1ef4=1ef5;1ef6=1ef7;1ef8=1ef9;1efa=1efb;1efc=1efd;1efe=1eff;1f08-1f0f+-8;1f18-1f1d+-8;1f28-1f2f+-8;1f38-1f3f+-8;1f48-1f4d+-8;1f59=1f51;1f5b=1f53;1f5d=1f55;1f5f=1f57;1f68-1f6f+-8;1fb8=1fb0;1fb9=1fb1;1fba=1f70;1fbb=1f71;1fbe=3b9;1fc8-1fcb+-56;1fd8=1fd0;1fd9=1fd1;1fda=1f76;1fdb=1f77;1fe8=1fe0;1fe9=1fe1;1fea=1f7a;1feb=1f7b;1fec=1fe5;1ff8=1f78;1ff9=1f79;1ffa=1f7c;1ffb=1f7d;2126=3c9;212a=6b;212b=e5;2132=214e;2160-216f+10;2183=2184;24b6-24cf+1a;2c00-2c2f+30;2c60=2c61;2c62=26b;2c63=1d7d;2c64=27d;2c67=2c68;2c69=2c6a;2c6b=2c6c;2c6d=251;2c6e=271;2c6f=250;2c70=252;2c72=2c73;2c75=2c76;2c7e=23f;2c7f=240;2c80=2c81;2c82=2c83;2c84=2c85;2c86=2c87;2c88=2c89;2c8a=2c8b;2c8c=2c8d;2c8e=2c8f;2c90=2c91;2c92=2c93;2c94=2c95;2c96=2c97;2c98=2c99;2c9a=2c9b;2c9c=2c9d;2c9e=2c9f;2ca0=2ca1;2ca2=2ca3;2ca4=2ca5;2ca6=2ca7;2ca8=2ca9;2caa=2cab;2cac=2cad;2cae=2caf;2cb0=2cb1;2cb2=2cb3;2cb4=2cb5;2cb6=2cb7;2cb8=2cb9;2cba=2cbb;2cbc=2cbd;2cbe=2cbf;2cc0=2cc1;2cc2=2cc3;2cc4=2cc5;2cc6=2cc7;2cc8=2cc9;2cca=2ccb;2ccc=2ccd;2cce=2ccf;2cd0=2cd1;2cd2=2cd3;2cd4=2cd5;2cd6=2cd7;2cd8=2cd9;2cda=2cdb;2cdc=2cdd;2cde=2cdf;2ce0=2ce1;2ce2=2ce3;2ceb=2cec;2ced=2cee;2cf2=2cf3;a640=a641;a642=a643;a644=a645;a646=a647;a648=a649;a64a=a64b;a64c=a64d;a64e=a64f;a650=a651;a652=a653;a654=a655;a656=a657;a658=a659;a65a=a65b;a65c=a65d;a65e=a65f;a660=a661;a662=a663;a664=a665;a666=a667;a668=a669;a66a=a66b;a66c=a66d;a680=a681;a682=a683;a684=a685;a686=a687;a688=a689;a68a=a68b;a68c=a68d;a68e=a68f;a690=a691;a692=a693;a694=a695;a696=a697;a698=a699;a69a=a69b;a722=a723;a724=a725;a726=a727;a728=a729;a72a=a72b;a72c=a72d;a72e=a72f;a732=a733;a734=a735;a736=a737;a738=a739;a73a=a73b;a73c=a73d;a73e=a73f;a740=a741;a742=a743;a744=a745;a746=a747;a748=a749;a74a=a74b;a74c=a74d;a74e=a74f;a750=a751;a752=a753;a754=a755;a756=a757;a758=a759;a75a=a75b;a75c=a75d;a75e=a75f;a760=a761;a762=a763;a764=a765;a766=a767;a768=a769;a76a=a76b;a76c=a76d;a76e=a76f;a779=a77a;a77b=a77c;a77d=1d79;a77e=a77f;a780=a781;a782=a783;a784=a785;a786=a787;a78b=a78c;a78d=265;a790=a791;a792=a793;a796=a797;a798=a799;a79a=a79b;a79c=a79d;a79e=a79f;a7a0=a7a1;a7a2=a7a3;a7a4=a7a5;a7a6=a7a7;a7a8=a7a9;a7aa=266;a7ab=25c;a7ac=261;a7ad=26c;a7ae=26a;a7b0=29e;a7b1=287;a7b2=29d;a7b3=ab53;a7b4=a7b5;a7b6=a7b7;a7b8=a7b9;a7ba=a7bb;a7bc=a7bd;a7be=a7bf;a7c0=a7c1;a7c2=a7c3;a7c4=a794;a7c5=282;a7c6=1d8e;a7c7=a7c8;a7c9=a7ca;a7d0=a7d1;a7d6=a7d7;a7d8=a7d9;a7f5=a7f6;ab70-abbf+-97d0;ff21-ff3a+20;10400-10427+28;104b0-104d3+28;10570-1057a+27;1057c-1058a+27;1058c-10592+27;10594=105bb;10595=105bc;10c80-10cb2+40;118a0-118bf+20;16e40-16e5f+20;1e900-1e921+22;df=73,73;130=69,307;149=2bc,6e;1f0=6a,30c;390=3b9,308,301;3b0=3c5,308,301;587=565,582;1e96=68,331;1e97=74,308;1e98=77,30a;1e99=79,30a;1e9a=61,2be;1e9e=73,73;1f50=3c5,313;1f52=3c5,313,300;1f54=3c5,313,301;1f56=3c5,313,342;1f80=1f00,3b9;1f81=1f01,3b9;1f82=1f02,3b9;1f83=1f03,3b9;1f84=1f04,3b9;1f85=1f05,3b9;1f86=1f06,3b9;1f87=1f07,3b9;1f88=1f00,3b9;1f89=1f01,3b9;1f8a=1f02,3b9;1f8b=1f03,3b9;1f8c=1f04,3b9;1f8d=1f05,3b9;1f8e=1f06,3b9;1f8f=1f07,3b9;1f90=1f20,3b9;1f91=1f21,3b9;1f92=1f22,3b9;1f93=1f23,3b9;1f94=1f24,3b9;1f95=1f25,3b9;1f96=1f26,3b9;1f97=1f27,3b9;1f98=1f20,3b9;1f99=1f21,3b9;1f9a=1f22,3b9;1f9b=1f23,3b9;1f9c=1f24,3b9;1f9d=1f25,3b9;1f9e=1f26,3b9;1f9f=1f27,3b9;1fa0=1f60,3b9;1fa1=1f61,3b9;1fa2=1f62,3b9;1fa3=1f63,3b9;1fa4=1f64,3b9;1fa5=1f65,3b9;1fa6=1f66,3b9;1fa7=1f67,3b9;1fa8=1f60,3b9;1fa9=1f61,3b9;1faa=1f62,3b9;1fab=1f63,3b9;1fac=1f64,3b9;1fad=1f65,3b9;1fae=1f66,3b9;1faf=1f67,3b9;1fb2=1f70,3b9;1fb3=3b1,3b9;1fb4=3ac,3b9;1fb6=3b1,342;1fb7=3b1,342,3b9;1fbc=3b1,3b9;1fc2=1f74,3b9;1fc3=3b7,3b9;1fc4=3ae,3b9;1fc6=3b7,342;1fc7=3b7,342,3b9;1fcc=3b7,3b9;1fd2=3b9,308,300;1fd3=3b9,308,301;1fd6=3b9,342;1fd7=3b9,308,342;1fe2=3c5,308,300;1fe3=3c5,308,301;1fe4=3c1,313;1fe6=3c5,342;1fe7=3c5,308,342;1ff2=1f7c,3b9;1ff3=3c9,3b9;1ff4=3ce,3b9;1ff6=3c9,342;1ff7=3c9,342,3b9;1ffc=3c9,3b9;fb00=66,66;fb01=66,69;fb02=66,6c;fb03=66,66,69;fb04=66,66,6c;fb05=73,74;fb06=73,74;fb13=574,576;fb14=574,565;fb15=574,56b;fb16=57e,576;fb17=574,56d";
// END GENERATED UNICODE CASEFOLD

struct CaseFoldTable {
	std::vector<std::pair<std::pair<int32_t, int32_t>, int32_t>> ranges;
	std::unordered_map<int32_t, std::string> singles;
};

static const CaseFoldTable &caseFoldTable() {
	static const CaseFoldTable table = [] {
		CaseFoldTable t;
		std::istringstream blob(kUnicodeCaseFold);
		std::string entry;
		while (std::getline(blob, entry, ';')) {
			size_t plus = entry.find('+');
			size_t eq = entry.find('=');
			if (plus != std::string::npos && eq == std::string::npos) {
				size_t dash = entry.find('-');
				if (dash == std::string::npos || dash > plus) continue;
				int32_t lo = static_cast<int32_t>(std::stol(entry.substr(0, dash), nullptr, 16));
				int32_t hi = static_cast<int32_t>(std::stol(entry.substr(dash + 1, plus - dash - 1), nullptr, 16));
				int32_t delta = static_cast<int32_t>(std::stol(entry.substr(plus + 1), nullptr, 16));
				t.ranges.push_back(std::make_pair(std::make_pair(lo, hi), delta));
				continue;
			}
			if (eq == std::string::npos) continue;
			std::string key = entry.substr(0, eq);
			std::string value = entry.substr(eq + 1);
			{
				int32_t cp = static_cast<int32_t>(std::stol(key, nullptr, 16));
				std::string folded;
				size_t start = 0;
				while (start <= value.size()) {
					size_t comma = value.find(',', start);
					appendUtf8Codepoint(folded, static_cast<int32_t>(std::stol(value.substr(start, comma - start), nullptr, 16)));
					if (comma == std::string::npos) break;
					start = comma + 1;
				}
				t.singles[cp] = folded;
				}
		}
		return t;
	}();
	return table;
}

static void appendCaseFoldedCodepoint(std::string &out, int32_t cp) {
	const CaseFoldTable &table = caseFoldTable();
	auto single = table.singles.find(cp);
	if (single != table.singles.end()) {
		out += single->second;
		return;
	}
	for (const auto &range : table.ranges) {
		if (cp >= range.first.first && cp <= range.first.second) {
			appendUtf8Codepoint(out, cp + range.second);
			return;
		}
	}
	appendUtf8Codepoint(out, cp);
}

static std::string normalizeEquivalentString(const std::string &in) {
	std::string out;
	size_t byte = 0;
	while (byte < in.size()) {
		int char_bytes = 0;
		int32_t cp = readUtf8Codepoint(in, byte, char_bytes);
		// FP-13 HISTORIAN QA-001 (2026-08-17): §6.1.2 String Equivalence
		// normalizes whitespace "as defined in the Whitespace lexical
		// category" — ONLY tab (U+0009), LF (U+000A), CR (U+000D) and
		// space (U+0020). The full Unicode whitespace set (NBSP, U+0085,
		// U+1680, U+2000–U+200A, U+2028/9, U+202F, U+205F, U+3000) must
		// NOT be normalized (`'a\u00A0b' ~ 'a b'` is false).
		bool white_space =
		    cp == 0x0009 || cp == 0x000A || cp == 0x000D || cp == 0x0020;
		if (white_space) {
			out += ' ';
		} else {
			// v0.0.33 QA-D02-004: case-fold (as the Python fallback does), do
			// not upper-case — see kUnicodeCaseFold.
			appendCaseFoldedCodepoint(out, cp);
		}
		byte += static_cast<size_t>(char_bytes);
	}
	return out;
}

static std::string jsonNumberText(yyjson_val *val) {
	if (!val) return "";
	char *json = yyjson_val_write(val, 0, nullptr);
	if (!json) return "";
	std::string result(json);
	free(json);
	return result;
}

static std::string canonicalJsonNumberText(std::string text) {
	if (text.empty()) return text;
	bool negative = false;
	if (text[0] == '+' || text[0] == '-') {
		negative = text[0] == '-';
		text = text.substr(1);
	}

	size_t exp_pos = text.find_first_of("eE");
	int exponent = 0;
	if (exp_pos != std::string::npos) {
		try {
			exponent = std::stoi(text.substr(exp_pos + 1));
		} catch (const std::exception &) {
			exponent = 0;
		}
		text = text.substr(0, exp_pos);
	}

	size_t dot = text.find('.');
	std::string int_part = dot == std::string::npos ? text : text.substr(0, dot);
	std::string frac_part = dot == std::string::npos ? std::string() : text.substr(dot + 1);
	std::string digits = int_part + frac_part;
	size_t first_non_zero = digits.find_first_not_of('0');
	if (first_non_zero == std::string::npos) {
		return "0";
	}

	int decimal_pos = static_cast<int>(int_part.size()) + exponent;
	std::string normalized_int;
	std::string normalized_frac;
	if (decimal_pos <= 0) {
		normalized_int = "0";
		normalized_frac.assign(static_cast<size_t>(-decimal_pos), '0');
		normalized_frac += digits;
	} else if (decimal_pos >= static_cast<int>(digits.size())) {
		normalized_int = digits;
		normalized_int.append(static_cast<size_t>(decimal_pos - static_cast<int>(digits.size())), '0');
	} else {
		normalized_int = digits.substr(0, static_cast<size_t>(decimal_pos));
		normalized_frac = digits.substr(static_cast<size_t>(decimal_pos));
	}

	first_non_zero = normalized_int.find_first_not_of('0');
	normalized_int = first_non_zero == std::string::npos ? "0" : normalized_int.substr(first_non_zero);
	while (!normalized_frac.empty() && normalized_frac.back() == '0') {
		normalized_frac.pop_back();
	}

	std::string result = normalized_frac.empty() ? normalized_int : normalized_int + "." + normalized_frac;
	if (result != "0" && negative) {
		result.insert(result.begin(), '-');
	}
	return result;
}

static bool jsonNumbersEqual(yyjson_val *left, yyjson_val *right) {
	if (!(left && right && yyjson_is_num(left) && yyjson_is_num(right))) return false;
	return canonicalJsonNumberText(jsonNumberText(left)) == canonicalJsonNumberText(jsonNumberText(right));
}

static void splitCanonicalDecimalText(const std::string &input, bool &negative,
                                      std::string &integer_part, std::string &fraction_part) {
	std::string text = canonicalJsonNumberText(input);
	negative = !text.empty() && text[0] == '-';
	if (negative) {
		text = text.substr(1);
	}
	size_t dot = text.find('.');
	integer_part = dot == std::string::npos ? text : text.substr(0, dot);
	fraction_part = dot == std::string::npos ? std::string() : text.substr(dot + 1);
	if (integer_part.empty()) {
		integer_part = "0";
	}
	while (!fraction_part.empty() && fraction_part.back() == '0') {
		fraction_part.pop_back();
	}
	if (integer_part == "0" && fraction_part.empty()) {
		negative = false;
	}
}

static int compareUnsignedDecimalParts(const std::string &left_integer,
                                       const std::string &left_fraction,
                                       const std::string &right_integer,
                                       const std::string &right_fraction) {
	if (left_integer.size() < right_integer.size()) return -1;
	if (left_integer.size() > right_integer.size()) return 1;
	if (left_integer < right_integer) return -1;
	if (left_integer > right_integer) return 1;

	size_t max_fraction = std::max(left_fraction.size(), right_fraction.size());
	for (size_t i = 0; i < max_fraction; ++i) {
		char l = i < left_fraction.size() ? left_fraction[i] : '0';
		char r = i < right_fraction.size() ? right_fraction[i] : '0';
		if (l < r) return -1;
		if (l > r) return 1;
	}
	return 0;
}

static int compareDecimalText(const std::string &left, const std::string &right) {
	bool left_negative = false, right_negative = false;
	std::string left_integer, left_fraction, right_integer, right_fraction;
	splitCanonicalDecimalText(left, left_negative, left_integer, left_fraction);
	splitCanonicalDecimalText(right, right_negative, right_integer, right_fraction);

	if (left_negative != right_negative) {
		return left_negative ? -1 : 1;
	}

	int cmp = compareUnsignedDecimalParts(left_integer, left_fraction, right_integer, right_fraction);
	return left_negative ? -cmp : cmp;
}

static bool numericTextForComparison(const FPValue &v, std::string &out) {
	if (!isNumericType(v)) return false;
	if (!v.source_text.empty()) {
		out = v.source_text;
		return true;
	}
	if (v.type == FPValue::Type::Integer) {
		out = std::to_string(v.int_val);
		return true;
	}
	if (v.type == FPValue::Type::Decimal) {
		out = formatDecimalNumber(v.decimal_val, v.source_text);
		return true;
	}
	if (v.type == FPValue::Type::JsonVal && v.json_val && yyjson_is_num(v.json_val)) {
		out = jsonNumberText(v.json_val);
		return true;
	}
	return false;
}

static bool quantityValueTextForComparison(const FPValue &v, std::string &out) {
	if (v.type != FPValue::Type::Quantity) return false;
	if (!v.source_text.empty()) {
		out = v.source_text;
		return true;
	}
	out = formatDecimalNumber(v.quantity_value, v.source_text);
	return true;
}

static int decimalPlacesFromNumberText(std::string text) {
	if (text.empty()) return 0;
	if (text[0] == '+' || text[0] == '-') text = text.substr(1);
	size_t exp_pos = text.find_first_of("eE");
	int exponent = 0;
	if (exp_pos != std::string::npos) {
		try {
			exponent = std::stoi(text.substr(exp_pos + 1));
		} catch (const std::exception &) {
			exponent = 0;
		}
		text = text.substr(0, exp_pos);
	}
	size_t dot = text.find('.');
	int places = 0;
	if (dot != std::string::npos) {
		places = static_cast<int>(text.size() - dot - 1);
		while (places > 0 && !text.empty() && text.back() == '0') {
			text.pop_back();
			places--;
		}
	}
	places -= exponent;
	return places > 0 ? places : 0;
}

static bool jsonNumbersEquivalent(yyjson_val *left, yyjson_val *right) {
	if (!(left && right && yyjson_is_num(left) && yyjson_is_num(right))) return false;
	// FP-13 EXPLORER QA-002 (2026-08-17): JSON integers must compare EXACTLY
	// (no binary64 rounding that merges 9007199254740992 and 9007199254740993).
	if (yyjson_is_int(left) && yyjson_is_int(right)) {
		return jsonNumbersEqual(left, right);
	}
	// QA-D02-002 (v0.0.30): §6.1.2 least-precision rounding applies at
	// cmp_prec == 0 too (e.g. `1 ~ 1.4`, `1.0 ~ 1.4`, `-0.4 ~ 0`,
	// `{"x": 1.0} ~ {"x": 1.4}`). Use canonical decimal text rounding (half
	// away from zero) to match Python `is_equivalent` and literal `~`.
	std::string l_canon = canonicalJsonNumberText(jsonNumberText(left));
	std::string r_canon = canonicalJsonNumberText(jsonNumberText(right));
	if (!l_canon.empty() && !r_canon.empty()) {
		bool l_neg = false, r_neg = false;
		std::string l_int, l_frac, r_int, r_frac;
		splitCanonicalDecimalText(l_canon, l_neg, l_int, l_frac);
		splitCanonicalDecimalText(r_canon, r_neg, r_int, r_frac);
		int cmp_prec = std::min(static_cast<int>(l_frac.size()), static_cast<int>(r_frac.size()));
		return compareDecimalText(roundDecimalSourceText(l_canon, cmp_prec),
		                          roundDecimalSourceText(r_canon, cmp_prec)) == 0;
	}
	double l_num = yyjson_get_num(left);
	double r_num = yyjson_get_num(right);
	int l_prec = decimalPlacesFromNumberText(jsonNumberText(left));
	int r_prec = decimalPlacesFromNumberText(jsonNumberText(right));
	int cmp_prec = std::min(l_prec, r_prec);
	double scale = std::pow(10.0, cmp_prec);
	return std::round(l_num * scale) == std::round(r_num * scale);
}

static bool jsonValueAsQuantity(yyjson_val *val, FPValue &out) {
	if (!val || !yyjson_is_obj(val)) return false;
	yyjson_val *value_field = yyjson_obj_get(val, "value");
	if (!value_field) return false;

	double value = 0.0;
	if (yyjson_is_num(value_field)) {
		value = yyjson_get_num(value_field);
		if (std::isnan(value) || std::isinf(value)) return false;
	} else if (yyjson_is_str(value_field)) {
		try {
			std::string raw = yyjson_get_str(value_field);
			size_t pos = 0;
			value = std::stod(raw, &pos);
			if (pos != raw.size() || std::isnan(value) || std::isinf(value)) return false;
		} catch (const std::exception &) {
			return false;
		}
	} else {
		return false;
	}

	yyjson_val *code_field = yyjson_obj_get(val, "code");
	yyjson_val *unit_field = yyjson_obj_get(val, "unit");
	const char *unit = nullptr;
	if (code_field && yyjson_is_str(code_field)) {
		unit = yyjson_get_str(code_field);
	} else if (unit_field && yyjson_is_str(unit_field)) {
		unit = yyjson_get_str(unit_field);
	}
	if (!unit || std::string(unit).empty()) return false;

	out = FPValue();
	out.type = FPValue::Type::Quantity;
	out.quantity_value = value;
	out.quantity_unit = unit;
	if (yyjson_is_str(value_field)) {
		out.source_text = yyjson_get_str(value_field);
	} else if (yyjson_is_num(value_field)) {
		out.source_text = jsonNumberText(value_field);
	}
	return true;
}

static bool fpValueAsQuantity(const FPValue &v, FPValue &out);

static bool numericValueAsUnitQuantity(const FPValue &v, FPValue &out) {
	if (!isNumericType(v)) return false;
	out = FPValue();
	out.type = FPValue::Type::Quantity;
	out.quantity_value = getNumericValue(v);
	out.quantity_unit = "1";
	if (!v.source_text.empty()) {
		out.source_text = v.source_text;
	} else if (v.type == FPValue::Type::Integer) {
		out.source_text = std::to_string(v.int_val);
	} else if (v.type == FPValue::Type::Decimal) {
		out.source_text = formatDecimalNumber(v.decimal_val, v.source_text);
	} else if (v.type == FPValue::Type::JsonVal && v.json_val && yyjson_is_num(v.json_val)) {
		out.source_text = jsonNumberText(v.json_val);
	}
	return true;
}

static bool valueAsEqualityQuantity(const FPValue &v, FPValue &out) {
	if (fpValueAsQuantity(v, out)) return true;
	return numericValueAsUnitQuantity(v, out);
}

static int quantityEqualState(const FPValue &left, const FPValue &right) {
	if (isMixedCalendarUcumYearMonthDuration(left.quantity_unit, right.quantity_unit)) {
		// FP-01 HISTORIAN QA-001 (2026-08-16): stays indeterminate. The
		// N1/master §6.1.1 prose says "unequal" (`1 year = 1 'a'` // false),
		// but the OFFICIAL R4 fixtures pin `'1 'a''.toQuantity() = 1 year`
		// (and the 'mo' analog) to EMPTY — testStringQuantity{Year,Month}
		// LiteralToQuantity carry no <output> element. Official fixtures
		// outrank spec prose (QA-005 precedent), so equality is empty;
		// §6.2 ordering is empty as well.
		return -1;
	}
	// FP-13 HISTORIAN (2026-06-29): Offset-based temperature cross-unit
	// conversion (Cel <-> [degF], etc.) cannot be expressed as a multi-
	// plicative factor — UCUM uses affine offsets (degF = degC * 9/5 + 32).
	// The sentinel factor -1.0 in ucum_units.hpp would otherwise produce
	// arithmetically wrong equality results. Same guard as FP-08 EXPLORER
	// added to convertQuantityUnit; mirror it here for the = operator.
	// Same-unit passthrough (1 'Cel' = 1 'Cel') is handled by the earlier
	// identity check in quantityValuesEqual.
	if (left.quantity_unit != right.quantity_unit &&
	    (isOffsetTemperatureUnit(left.quantity_unit) ||
	     isOffsetTemperatureUnit(right.quantity_unit))) {
		return -1;
	}
	// Same units: keep the precision-preserving source_text comparison in
	// quantityValuesEqual's identity fast path.
	if (left.quantity_unit == right.quantity_unit) {
		return quantityValuesEqual(left, right) ? 1 : 0;
	}
	// FP-01 SKEPTIC QA-003 (2026-08-16): FHIRPath N1 §5.5.7 defines the
	// calendar duration conversion factors for unanchored calculations:
	// 1 year = 12 months or 365 days; 1 month = 30 days. The table is
	// month-based for year↔month pairs and day-based for year/month vs
	// day-and-below (12 × 30 days = 360 days ≠ 365 days), so year↔month
	// pairs compare in months while cross-group time pairs compare in
	// seconds using the 30-day/365-day factors for the calendar keyword
	// operand. UCUM 'mo'/'a' keep their mean-duration UCUM seconds, and
	// the shared ucum_units.hpp table is untouched (CQL shares it).
	double left_months = 0.0, right_months = 0.0;
	if (yearMonthMonthsFactor(left.quantity_unit, left_months) &&
	    yearMonthMonthsFactor(right.quantity_unit, right_months)) {
		double lmv = left.quantity_value * left_months;
		double rmv = right.quantity_value * right_months;
		double diff = std::abs(lmv - rmv);
		double maxval = std::max(std::abs(lmv), std::abs(rmv));
		return (lmv == rmv) || diff < 1e-10 || (maxval > 0 && diff / maxval < 1e-10) ? 1 : 0;
	}
	std::string left_base, right_base;
	double left_secs =
	    unanchoredDurationSeconds(left.quantity_value, left.quantity_unit, left_base);
	double right_secs =
	    unanchoredDurationSeconds(right.quantity_value, right.quantity_unit, right_base);
	if (left_base != right_base) return -1;
	double diff = std::abs(left_secs - right_secs);
	double maxval = std::max(std::abs(left_secs), std::abs(right_secs));
	return (left_secs == right_secs) || diff < 1e-10 || (maxval > 0 && diff / maxval < 1e-10)
	           ? 1
	           : 0;
}

// FP-13 EXPLORER (2026-08-17): §6.1.2 quantity-equivalence tolerance uses the
// precision of the LEAST precise operand with trailing zeros IGNORED (1.0 has
// precision 0, half-width 0.5) — same rule the Python fallback's
// decimal_places (rstrip '0') implements and FP-13 SKEPTIC applied to plain
// decimals. countDecimalPlaces preserves trailing zeros (needed by
// lowBoundary/highBoundary implicit precision), so equivalence must not use it.
static int leastPrecisionDecimalPlaces(const FPValue &val) {
	std::string s = val.source_text;
	if (s.empty()) {
		if (val.type == FPValue::Type::Decimal) {
			std::ostringstream oss;
			oss << val.decimal_val;
			s = oss.str();
		} else if (val.type == FPValue::Type::Integer) {
			return 0;
		}
	}
	return decimalPlacesFromNumberText(s);
}

static int exactCrossUnitQuantityState(const FPValue &left, const FPValue &right, double left_scale,
                                      double right_scale, int left_dp, int right_dp);

static int quantityEquivalentState(const FPValue &left, const FPValue &right) {
	// v0.0.24 it2 (upstream corpus refresh): quantities that can't be
	// compared are NOT equivalent — official testEquivalent28 (`1 'x' ~ 1
	// year` // false) and testEquivalent29 (`1 year ~ 1 'kg'` // false).
	// Supersedes the FP-13 empty-doctrine for `~` (equality `=` keeps
	// empty for these pairs).
	if (left.quantity_unit != right.quantity_unit &&
	    (isOffsetTemperatureUnit(left.quantity_unit) ||
	     isOffsetTemperatureUnit(right.quantity_unit))) {
		return 0;
	}
	// QA-D02-001 (v0.0.29): a SAME-UNIT pair needs no conversion, so §6.1.2's
	// rule is the plain Decimal one: "values must be equal, comparison is done
	// on values rounded to the precision of the least precise operand. Trailing
	// zeroes after the decimal are ignored in determining precision." The
	// half-width tolerance below is the CROSS-UNIT rule (it exists to absorb
	// conversion error); applying it here made the answer depend on binary64
	// noise in a conversion the pair never needed — `1 'cm' ~ 1.5 'cm'` was
	// TRUE natively (0.01 vs 0.015 in metres, |diff| = 0.004999...) and FALSE
	// in the Python fallback (`equality.py::is_equivalent`, which rounds),
	// while `1 'g' ~ 1.5 'g'` stayed FALSE on both because grams are the base
	// unit and the subtraction is exact. Round both sides exactly, like
	// `quantityValuesEqual` already does for `=`.
	if (left.quantity_unit == right.quantity_unit) {
		std::string left_text, right_text;
		if (quantityValueTextForComparison(left, left_text) &&
		    quantityValueTextForComparison(right, right_text)) {
			int dp = std::min(leastPrecisionDecimalPlaces(left),
			                  leastPrecisionDecimalPlaces(right));
			if (dp < 0) {
				dp = 0;
			}
			return compareDecimalText(roundDecimalSourceText(left_text, dp),
			                          roundDecimalSourceText(right_text, dp)) == 0
			           ? 1
			           : 0;
		}
	}

	// FP-01 SKEPTIC QA-003 (2026-08-16): year↔month pairs compare in
	// months (§5.5.7 "1 year = 12 months"); other time pairs convert with
	// the §5.5.7 calendar factors for calendar keyword year/month operands
	// (see quantityEqualState). Equivalence tolerance keeps the
	// round-to-least-precision half-width semantics.
	double left_months = 0.0, right_months = 0.0;
	if (yearMonthMonthsFactor(left.quantity_unit, left_months) &&
	    yearMonthMonthsFactor(right.quantity_unit, right_months)) {
		int left_dp = leastPrecisionDecimalPlaces(left);
		int right_dp = leastPrecisionDecimalPlaces(right);
		int exact = exactCrossUnitQuantityState(left, right, left_months, right_months, left_dp, right_dp);
		if (exact >= 0) return exact;
		double lmv = left.quantity_value * left_months;
		double rmv = right.quantity_value * right_months;
		double left_half = 0.5 * std::pow(10.0, -left_dp) * left_months;
		double right_half = 0.5 * std::pow(10.0, -right_dp) * right_months;
		return std::abs(lmv - rmv) < std::max(left_half, right_half) ? 1 : 0;
	}
	std::string left_base, right_base;
	double left_conv =
	    unanchoredDurationSeconds(left.quantity_value, left.quantity_unit, left_base);
	double right_conv =
	    unanchoredDurationSeconds(right.quantity_value, right.quantity_unit, right_base);
	// v0.0.24 it2: incomparable units (unknown codes, dimensional mismatch)
	// are NOT equivalent (testEquivalent28/29) — was -1/empty.
	if (left_base != right_base) return 0;
	int left_dp = leastPrecisionDecimalPlaces(left);
	int right_dp = leastPrecisionDecimalPlaces(right);
	// QA-D02-003 (v0.0.30): derive the unit-to-base scale from magnitude 1.0,
	// never `conv / value` with a 1.0 fallback for `value == 0`. That fallback
	// inflated tolerance by 1000x for `0 'mg' ~ 0.4 'g'` and shrank it by
	// 1000x for `0 'kg' ~ 400 'g'`.
	std::string left_scale_base, right_scale_base;
	double left_scale = unanchoredDurationSeconds(1.0, left.quantity_unit, left_scale_base);
	double right_scale = unanchoredDurationSeconds(1.0, right.quantity_unit, right_scale_base);
	// QA-D02-002 (v0.0.31): the exact-decimal comparison decides; the
	// binary64 form below is only reached for operands that carry no
	// exact decimal text.
	int exact = exactCrossUnitQuantityState(left, right, left_scale, right_scale, left_dp, right_dp);
	if (exact >= 0) return exact;
	double left_half = 0.5 * std::pow(10.0, -left_dp) * std::abs(left_scale);
	double right_half = 0.5 * std::pow(10.0, -right_dp) * std::abs(right_scale);
	return std::abs(left_conv - right_conv) < std::max(left_half, right_half) ? 1 : 0;
}

static bool quantitiesEquivalent(const FPValue &left, const FPValue &right) {
	return quantityEquivalentState(left, right) == 1;
}

static int jsonValuesEqualState(yyjson_val *left, yyjson_val *right) {
	if (!left || !right) return left == right ? 1 : 0;

	FPValue left_quantity, right_quantity;
	if (jsonValueAsQuantity(left, left_quantity) && jsonValueAsQuantity(right, right_quantity)) {
		return quantityEqualState(left_quantity, right_quantity);
	}
	bool left_is_quantity = jsonValueAsQuantity(left, left_quantity);
	bool right_is_quantity = jsonValueAsQuantity(right, right_quantity);
	if (left_is_quantity || right_is_quantity) {
		FPValue left_fp = FPValue::FromJson(left);
		FPValue right_fp = FPValue::FromJson(right);
		if (!left_is_quantity) left_is_quantity = numericValueAsUnitQuantity(left_fp, left_quantity);
		if (!right_is_quantity) right_is_quantity = numericValueAsUnitQuantity(right_fp, right_quantity);
		if (left_is_quantity && right_is_quantity) {
			return quantityEqualState(left_quantity, right_quantity);
		}
	}

	// Re-land guard (2026-08-19, FP-12 HISTORIAN parity restoration):
	// §6.1.1 defines the implicit quantity<->number conversion only for
	// unit '1'. A quantity-shaped JSON object WITHOUT a unit (e.g.
	// valueQuantity {"value":120} with no "unit"/"code"}) therefore has
	// no defined =/!= against a bare JSON number — the result is empty,
	// not false, matching the Python fallback (unitless FP_Quantity vs
	// Integer is non-convertible). Pinned by
	// test_children_type_operators_match_direct_navigation_fp12_historian2.
	auto jsonValueIsUnitlessQuantityShape = [](yyjson_val *v) -> bool {
		if (!v || !yyjson_is_obj(v)) return false;
		yyjson_val *value_field = yyjson_obj_get(v, "value");
		if (!value_field || !(yyjson_is_num(value_field) || yyjson_is_str(value_field))) {
			return false;
		}
		const char *unit = nullptr;
		yyjson_val *code_field = yyjson_obj_get(v, "code");
		yyjson_val *unit_field = yyjson_obj_get(v, "unit");
		if (code_field && yyjson_is_str(code_field)) {
			unit = yyjson_get_str(code_field);
		} else if (unit_field && yyjson_is_str(unit_field)) {
			unit = yyjson_get_str(unit_field);
		}
		return unit == nullptr || std::string(unit).empty();
	};
	if ((jsonValueIsUnitlessQuantityShape(left) && yyjson_is_num(right)) ||
	    (jsonValueIsUnitlessQuantityShape(right) && yyjson_is_num(left))) {
		return -1;
	}

	if (yyjson_is_null(left) || yyjson_is_null(right)) {
		return yyjson_is_null(left) && yyjson_is_null(right) ? 1 : 0;
	}
	// Evolution iter 3 / Domain 1 EXPLORER (2026-09-19): a JSON object or
	// array compared against a scalar kind (string/number/bool) is an
	// incompatible-type pair for `=`/`!=` — §6.1.1 requires operands of the
	// same type or implicitly convertible ones, and the repo-wide doctrine
	// (FP-03 QA-001; Python equality.py returns None for dict-vs-str) makes
	// that EMPTY, not definitively false. The null guard above stays
	// definitive (null-vs-value is 0 per the null doctrine); the scalar
	// guards below would otherwise preempt the obj/arr mismatch with 0.
	auto jsonKindClass = [](yyjson_val *v) -> int {
		if (yyjson_is_obj(v) || yyjson_is_arr(v)) return 2; // structural
		return 1;                                            // scalar
	};
	if (jsonKindClass(left) != jsonKindClass(right)) {
		// v0.0.24 it2 (upstream corpus refresh): complex-vs-primitive is
		// definitively NOT equal (testEquality29/30). The unitless
		// quantity payload vs number carve-out above already returned -1.
		return 0;
	}
	// v0.0.24 it2: a quantity-carrying object vs a unitless value object
	// is UNCERTAIN (official testQuantityUnitVsNoUnitEqual // empty) —
	// do not fall into the deep obj compare that would say false.
	{
		auto objHasQuantityMarker = [](yyjson_val *v) -> bool {
			return v && yyjson_is_obj(v) &&
			       (yyjson_obj_get(v, "unit") != nullptr || yyjson_obj_get(v, "code") != nullptr);
		};
		if (yyjson_is_obj(left) && yyjson_is_obj(right) &&
		    objHasQuantityMarker(left) != objHasQuantityMarker(right) &&
		    jsonValueIsUnitlessQuantityShape(left) != jsonValueIsUnitlessQuantityShape(right)) {
			return -1;
		}
		if (yyjson_is_obj(left) && yyjson_is_obj(right) &&
		    objHasQuantityMarker(left) != objHasQuantityMarker(right) &&
		    (jsonValueIsUnitlessQuantityShape(left) || jsonValueIsUnitlessQuantityShape(right))) {
			return -1;
		}
	}
	if (yyjson_is_bool(left) || yyjson_is_bool(right)) {
		return (yyjson_is_bool(left) && yyjson_is_bool(right) &&
		        yyjson_get_bool(left) == yyjson_get_bool(right)) ? 1 : 0;
	}
	if (yyjson_is_num(left) || yyjson_is_num(right)) {
		if (!(yyjson_is_num(left) && yyjson_is_num(right))) return 0;
		return jsonNumbersEqual(left, right) ? 1 : 0;
	}
	if (yyjson_is_str(left) || yyjson_is_str(right)) {
		return (yyjson_is_str(left) && yyjson_is_str(right) &&
		        std::string(yyjson_get_str(left)) == std::string(yyjson_get_str(right))) ? 1 : 0;
	}
	// Evolution iter 3 / Domain 1 EXPLORER (2026-09-19): a JSON object or
	// array compared against a scalar kind (string/number/bool/null above)
	// is an incompatible-type pair for `=`/`!=` — §6.1.1 requires operands
	// of the same type or implicitly convertible ones, and the repo-wide
	// doctrine (FP-03 QA-001; Python equality.py returns None for
	// dict-vs-str) makes that EMPTY, not definitively false. Both scalar
	// guards above already return 0 when only one side is a scalar; the
	// remaining mixed case reaching here is obj/arr vs obj/arr mismatch.
	if (yyjson_is_arr(left) || yyjson_is_arr(right)) {
		if (!(yyjson_is_arr(left) && yyjson_is_arr(right))) return -1;
		size_t left_size = yyjson_arr_size(left);
		size_t right_size = yyjson_arr_size(right);
		if (left_size != right_size) return 0;
		size_t idx, max;
		yyjson_val *left_value;
		size_t right_idx = 0;
		yyjson_arr_foreach(left, idx, max, left_value) {
			yyjson_val *right_value = yyjson_arr_get(right, right_idx++);
			int state = jsonValuesEqualState(left_value, right_value);
			if (state != 1) return state;
		}
		return 1;
	}
	if (yyjson_is_obj(left) || yyjson_is_obj(right)) {
		if (!(yyjson_is_obj(left) && yyjson_is_obj(right))) return -1;
		if (yyjson_obj_size(left) != yyjson_obj_size(right)) return 0;
		yyjson_obj_iter iter;
		yyjson_obj_iter_init(left, &iter);
		yyjson_val *key;
		while ((key = yyjson_obj_iter_next(&iter))) {
			const char *key_str = yyjson_get_str(key);
			yyjson_val *left_value = yyjson_obj_iter_get_val(key);
			yyjson_val *right_value = yyjson_obj_get(right, key_str);
			if (!right_value) return 0;
			int state = jsonValuesEqualState(left_value, right_value);
			if (state != 1) return state;
		}
		return 1;
	}
	return yyjson_equals(left, right) ? 1 : 0;
}

// v0.0.33 QA-D02-002: FHIR R4 §2.9.1.6 "Changes to operators" (equivalence
// `~` only; `=` keeps comparing every child, `id` included): "for complex
// types, equality requires all child properties to be equal, except for
// 'id' elements"; "for Coding values, equivalence is defined based on the
// code and system elements only"; "for CodeableConcept values, equivalence
// is defined as a non-empty intersection of Coding elements". The model
// does not type every JSON object, so the two datatypes are recognised by
// their element names (as the Python engine's `_coding_shape` /
// `_codeable_concept_shape` do).
static int jsonValuesEquivalentState(yyjson_val *left, yyjson_val *right);

static int jsonObjectsEquivalentState(yyjson_val *left, yyjson_val *right);

static bool jsonKeysWithin(yyjson_val *obj, const char *const *allowed, size_t allowed_count) {
	yyjson_val *key;
	yyjson_obj_iter iter;
	yyjson_obj_iter_init(obj, &iter);
	while ((key = yyjson_obj_iter_next(&iter))) {
		const char *key_str = yyjson_get_str(key);
		bool found = false;
		for (size_t i = 0; i < allowed_count; i++) {
			if (std::string(key_str) == allowed[i]) {
				found = true;
				break;
			}
		}
		if (!found) return false;
	}
	return true;
}

static yyjson_val *jsonObjectPresentMember(yyjson_val *obj, const char *key) {
	yyjson_val *value = yyjson_obj_get(obj, key);
	// A JSON null member is "not present" (the Python engine's Mapping.get).
	return (value && yyjson_is_null(value)) ? nullptr : value;
}

static bool jsonCodingShape(yyjson_val *obj) {
	static const char *const elements[] = {"system", "version", "code", "display", "userSelected", "id", "extension"};
	if (!jsonKeysWithin(obj, elements, 7)) return false;
	return jsonObjectPresentMember(obj, "system") || jsonObjectPresentMember(obj, "code");
}

static bool jsonCodeableConceptShape(yyjson_val *obj) {
	static const char *const elements[] = {"coding", "text", "id", "extension"};
	return jsonKeysWithin(obj, elements, 4) && jsonObjectPresentMember(obj, "coding");
}

static bool jsonCodingsEquivalent(yyjson_val *left, yyjson_val *right) {
	static const char *const compared[] = {"system", "code"};
	for (size_t i = 0; i < 2; i++) {
		yyjson_val *left_value = jsonObjectPresentMember(left, compared[i]);
		yyjson_val *right_value = jsonObjectPresentMember(right, compared[i]);
		if ((left_value != nullptr) != (right_value != nullptr)) return false;
		if (left_value && jsonValuesEquivalentState(left_value, right_value) != 1) return false;
	}
	return true;
}

static int jsonCodeableConceptsEquivalentState(yyjson_val *left, yyjson_val *right) {
	yyjson_val *left_coding = jsonObjectPresentMember(left, "coding");
	yyjson_val *right_coding = jsonObjectPresentMember(right, "coding");
	// A `coding` that is not an array has no Coding elements.
	if (!yyjson_is_arr(left_coding) || !yyjson_is_arr(right_coding)) return 0;
	size_t li, lmax, ri, rmax;
	yyjson_val *lval, *rval;
	// A non-empty intersection needs at least one Coding element on each side.
	bool intersect = false;
	yyjson_arr_foreach(left_coding, li, lmax, lval) {
		if (!yyjson_is_obj(lval)) continue;
		yyjson_arr_foreach(right_coding, ri, rmax, rval) {
			if (yyjson_is_obj(rval) && jsonObjectsEquivalentState(lval, rval) == 1) {
				intersect = true;
			}
		}
	}
	return intersect ? 1 : 0;
}

static int jsonObjectsEquivalentState(yyjson_val *left, yyjson_val *right) {
	if (jsonCodeableConceptShape(left) && jsonCodeableConceptShape(right)) {
		return jsonCodeableConceptsEquivalentState(left, right);
	}
	if (jsonCodingShape(left) && jsonCodingShape(right)) {
		return jsonCodingsEquivalent(left, right) ? 1 : 0;
	}
	// A datatype ignores its `id`; a resource (it has `resourceType`) keeps it.
	bool left_is_resource = yyjson_obj_get(left, "resourceType") != nullptr;
	size_t left_count = 0, right_count = 0;
	{
		yyjson_val *key;
		yyjson_obj_iter iter;
		yyjson_obj_iter_init(left, &iter);
		while ((key = yyjson_obj_iter_next(&iter))) {
			if (std::string(yyjson_get_str(key)) != "id" || left_is_resource) left_count++;
		}
		yyjson_obj_iter_init(right, &iter);
		while ((key = yyjson_obj_iter_next(&iter))) {
			if (std::string(yyjson_get_str(key)) != "id" || left_is_resource) right_count++;
		}
	}
	if (left_count != right_count) return 0;
	yyjson_obj_iter iter;
	yyjson_obj_iter_init(left, &iter);
	yyjson_val *key;
	while ((key = yyjson_obj_iter_next(&iter))) {
		const char *key_str = yyjson_get_str(key);
		if (std::string(key_str) == "id" && !left_is_resource) continue;
		yyjson_val *left_value = yyjson_obj_iter_get_val(key);
		yyjson_val *right_value = yyjson_obj_get(right, key_str);
		if (!right_value) return 0;
		int state = jsonValuesEquivalentState(left_value, right_value);
		if (state != 1) return state;
	}
	return 1;
}

static int jsonValuesEquivalentState(yyjson_val *left, yyjson_val *right) {
	if (!left || !right) return left == right ? 1 : 0;

	FPValue left_quantity, right_quantity;
	if (jsonValueAsQuantity(left, left_quantity) && jsonValueAsQuantity(right, right_quantity)) {
		return quantityEquivalentState(left_quantity, right_quantity);
	}
	bool left_is_quantity = jsonValueAsQuantity(left, left_quantity);
	bool right_is_quantity = jsonValueAsQuantity(right, right_quantity);
	if (left_is_quantity || right_is_quantity) {
		FPValue left_fp = FPValue::FromJson(left);
		FPValue right_fp = FPValue::FromJson(right);
		if (!left_is_quantity) left_is_quantity = numericValueAsUnitQuantity(left_fp, left_quantity);
		if (!right_is_quantity) right_is_quantity = numericValueAsUnitQuantity(right_fp, right_quantity);
		if (left_is_quantity && right_is_quantity) {
			return quantityEquivalentState(left_quantity, right_quantity);
		}
	}

	if (yyjson_is_null(left) || yyjson_is_null(right)) {
		return yyjson_is_null(left) && yyjson_is_null(right) ? 1 : 0;
	}
	if (yyjson_is_bool(left) || yyjson_is_bool(right)) {
		return (yyjson_is_bool(left) && yyjson_is_bool(right) &&
		        yyjson_get_bool(left) == yyjson_get_bool(right)) ? 1 : 0;
	}
	if (yyjson_is_num(left) || yyjson_is_num(right)) {
		if (!(yyjson_is_num(left) && yyjson_is_num(right))) return 0;
		return jsonNumbersEquivalent(left, right) ? 1 : 0;
	}
	if (yyjson_is_str(left) || yyjson_is_str(right)) {
		return (yyjson_is_str(left) && yyjson_is_str(right) &&
		        normalizeEquivalentString(yyjson_get_str(left)) ==
		            normalizeEquivalentString(yyjson_get_str(right))) ? 1 : 0;
	}
	if (yyjson_is_arr(left) || yyjson_is_arr(right)) {
		if (!(yyjson_is_arr(left) && yyjson_is_arr(right))) return 0;
		size_t left_size = yyjson_arr_size(left);
		size_t right_size = yyjson_arr_size(right);
		if (left_size != right_size) return 0;
		std::vector<bool> matched(right_size, false);
		size_t li, lmax, ri, rmax;
		yyjson_val *lval, *rval;
		yyjson_arr_foreach(left, li, lmax, lval) {
			bool found = false;
			bool saw_empty = false;
			size_t current = 0;
			yyjson_arr_foreach(right, ri, rmax, rval) {
				if (matched[current]) {
					++current;
					continue;
				}
				int state = jsonValuesEquivalentState(lval, rval);
				if (state == 1) {
					matched[current] = true;
					found = true;
					break;
				}
				if (state < 0) saw_empty = true;
				++current;
			}
			if (!found) return saw_empty ? -1 : 0;
		}
		return 1;
	}
	if (yyjson_is_obj(left) || yyjson_is_obj(right)) {
		if (!(yyjson_is_obj(left) && yyjson_is_obj(right))) return 0;
		// FHIR R4 §2.9.1.6 (QA-D02-002): see jsonObjectsEquivalentState.
		return jsonObjectsEquivalentState(left, right);
	}
	return yyjson_equals(left, right) ? 1 : 0;
}

static bool jsonValuesEquivalent(yyjson_val *left, yyjson_val *right) {
	return jsonValuesEquivalentState(left, right) == 1;
}

static bool isCalendarDurationUnit(const std::string &unit) {
	return unit == "year" || unit == "years" || unit == "month" || unit == "months" ||
	       unit == "week" || unit == "weeks" || unit == "day" || unit == "days" ||
	       unit == "hour" || unit == "hours" || unit == "minute" || unit == "minutes" ||
	       unit == "second" || unit == "seconds" ||
	       unit == "millisecond" || unit == "milliseconds";
}

static bool isUcumDurationUnit(const std::string &unit) {
	return unit == "'a'" || unit == "'mo'" || unit == "'wk'" || unit == "'d'" ||
	       unit == "'h'" || unit == "'min'" || unit == "'s'" || unit == "'ms'" ||
	       unit == "a" || unit == "mo" || unit == "wk" || unit == "d" ||
	       unit == "h" || unit == "min" || unit == "s" || unit == "ms";
}

static bool isSecondOrMillisecondDuration(const std::string &unit) {
	return unit == "second" || unit == "seconds" || unit == "millisecond" ||
	       unit == "milliseconds" || unit == "'s'" || unit == "'ms'" ||
	       unit == "s" || unit == "ms";
}

// FP-02 HISTORIAN QA-003 (2026-08-16): week/day/time duration units in
// BOTH spellings (calendar keywords and UCUM codes, quoted or bare).
// Every member converts to exact seconds (no mean-duration ambiguity),
// so any pair inside this set is orderable.
static bool isWeeksDaysTimeDuration(const std::string &unit) {
	return unit == "week" || unit == "weeks" || unit == "'wk'" || unit == "wk" ||
	       unit == "day" || unit == "days" || unit == "'d'" || unit == "d" ||
	       unit == "hour" || unit == "hours" || unit == "'h'" || unit == "h" ||
	       unit == "minute" || unit == "minutes" || unit == "'min'" || unit == "min" ||
	       unit == "second" || unit == "seconds" || unit == "'s'" || unit == "s" ||
	       unit == "millisecond" || unit == "milliseconds" || unit == "'ms'" || unit == "ms";
}

static bool isYearOrMonthDuration(const std::string &unit) {
	return unit == "year" || unit == "years" || unit == "month" || unit == "months" ||
	       unit == "'a'" || unit == "'mo'" || unit == "a" || unit == "mo";
}

static bool isMixedCalendarUcumYearMonthDuration(const std::string &left_unit,
                                                 const std::string &right_unit) {
	bool mixed_calendar_ucum =
	    (isCalendarDurationUnit(left_unit) && isUcumDurationUnit(right_unit)) ||
	    (isUcumDurationUnit(left_unit) && isCalendarDurationUnit(right_unit));
	return mixed_calendar_ucum &&
	       isYearOrMonthDuration(left_unit) && isYearOrMonthDuration(right_unit);
}

static bool isMixedCalendarUcumDurationAboveSeconds(const std::string &left_unit,
                                                    const std::string &right_unit) {
	bool mixed_calendar_ucum =
	    (isCalendarDurationUnit(left_unit) && isUcumDurationUnit(right_unit)) ||
	    (isUcumDurationUnit(left_unit) && isCalendarDurationUnit(right_unit));
	if (!mixed_calendar_ucum) {
		return false;
	}
	if (isSecondOrMillisecondDuration(left_unit) && isSecondOrMillisecondDuration(right_unit)) {
		return false;
	}
	// FP-02 HISTORIAN QA-003 (2026-08-16): calendar week/day/time keywords
	// vs UCUM week/day/time codes are exactly convertible (both sides map
	// to exact seconds through the shared table), so ordering is decidable
	// (`1 day > 23 'h'` // true), matching the equality surface
	// (`1 day = 24 'h'` // true). Mirrors the Python fallback's
	// FP_Quantity.compare() calendar_wdt_vs_ucum_wdt exemption.
	if (isWeeksDaysTimeDuration(left_unit) && isWeeksDaysTimeDuration(right_unit)) {
		return false;
	}
	// FP-01 SKEPTIC QA-003/QA-004 (2026-08-16): comparable despite the
	// calendar/UCUM mix when a calendar year/month keyword faces a UCUM
	// week/day/time code — `30 'd'` is exactly 30 days, so the §5.5.7
	// factors still apply (`1 month > 29 'd'` // true). Only the year/month
	// UCUM analogues stay un-comparable per §6.2 (`1 'mo' > 29 days` //
	// empty, `1 year > 1 'a'` // empty).
	if (isYearOrMonthDuration(left_unit) && isCalendarDurationUnit(left_unit) &&
	    !isYearOrMonthDuration(right_unit) && isUcumDurationUnit(right_unit)) {
		return false;
	}
	if (isYearOrMonthDuration(right_unit) && isCalendarDurationUnit(right_unit) &&
	    !isYearOrMonthDuration(left_unit) && isUcumDurationUnit(left_unit)) {
		return false;
	}
	return true;
}

// FP-01 SKEPTIC QA-003 (2026-08-16): FHIRPath N1 §5.5.7 defines calendar
// duration conversion factors for UNANCHORED calculations: 1 year = 12
// months or 365 days; 1 month = 30 days. §6.1.1/§6.2 require unit-aware
// equality/comparison to honor "the calendar durations as defined in the
// toQuantity function". The spec table is month-based for year↔month pairs
// and day-based for year/month vs day-and-below (12 × 30 days = 360 days
// ≠ 365 days), so year↔month pairs must compare in months (12 / 1) while
// cross-group time pairs convert through explicit 30-day/365-day seconds
// for the calendar KEYWORD operand. UCUM 'mo'/'a' are definite durations
// and keep their UCUM mean-duration seconds. The shared ucum_units.hpp
// table is deliberately untouched: the CQL extension shares it for UCUM
// quantity conversion semantics.
static bool yearMonthMonthsFactor(const std::string &unit, double &factor) {
	if (unit == "year" || unit == "years" || unit == "'a'" || unit == "a") {
		factor = 12.0;
		return true;
	}
	if (unit == "month" || unit == "months" || unit == "'mo'" || unit == "mo") {
		factor = 1.0;
		return true;
	}
	return false;
}

static double unanchoredDurationSeconds(double value, const std::string &unit,
                                        std::string &base_unit) {
	if (unit == "month" || unit == "months") {
		base_unit = "s";
		return value * 2592000.0; // §5.5.7: 1 month = 30 days
	}
	if (unit == "year" || unit == "years") {
		base_unit = "s";
		return value * 31536000.0; // §5.5.7: 1 year = 365 days
	}
	return convertQuantityToBase(value, unit, base_unit);
}

static bool isDateVsDateTimePair(FPValue::Type a_type, FPValue::Type b_type) {
	return (a_type == FPValue::Type::Date && b_type == FPValue::Type::DateTime) ||
	       (a_type == FPValue::Type::DateTime && b_type == FPValue::Type::Date);
}

static bool quantityValuesEqual(const FPValue &a, const FPValue &b) {
	if (a.quantity_unit == b.quantity_unit) {
		// FP-13 EXPLORER (2026-06-29): Mirror the precision-preserving
		// fix from fpValuesEqual's numeric branch. Per §6.1.1 Quantity
		// Equality "the comparison will be made using the most granular
		// unit of either input" combined with §4.1.4 (Decimal value is
		// Decimal, not binary64), compare via source_text when both
		// operands have canonical text available. The double-based
		// comparison below loses precision above ~15 significant digits.
		std::string a_text, b_text;
		if (quantityValueTextForComparison(a, a_text) && quantityValueTextForComparison(b, b_text)) {
			return compareDecimalText(a_text, b_text) == 0;
		}
		return std::abs(a.quantity_value - b.quantity_value) < 1e-10;
	}

	if (isMixedCalendarUcumYearMonthDuration(a.quantity_unit, b.quantity_unit)) {
		return false;
	}

	// FP-13 HISTORIAN (2026-06-29): Offset-temperature cross-unit conversion
	// (Cel <-> [degF], etc.) is undefined per UCUM affine offsets; treat as
	// not-equal here (matching Python fallback's distinct() behavior) rather
	// than running the sentinel-factor arithmetic that would produce
	// arithmetically wrong results. The tri-state callers (quantityEqualState,
	// quantityEquivalentState, valuesEqualState, valuesEquivalentState)
	// return empty for the = / ~ operators; this bool path is used only by
	// distinct/isDistinct/subsetOf/supersetOf where not-equal is the safe
	// interpretation.
	if (isOffsetTemperatureUnit(a.quantity_unit) ||
	    isOffsetTemperatureUnit(b.quantity_unit)) {
		return false;
	}

	// FP-01 SKEPTIC QA-003 (2026-08-16): year↔month pairs compare in months
	// (§5.5.7 "1 year = 12 months"); other cross-unit time pairs convert
	// with the §5.5.7 calendar factors for calendar keyword year/month
	// operands. Keeps distinct()/membership consistent with the = operator.
	double a_months = 0.0, b_months = 0.0;
	if (yearMonthMonthsFactor(a.quantity_unit, a_months) &&
	    yearMonthMonthsFactor(b.quantity_unit, b_months)) {
		double av = a.quantity_value * a_months;
		double bv = b.quantity_value * b_months;
		double months_diff = std::abs(av - bv);
		double months_max = std::max(std::abs(av), std::abs(bv));
		return (av == bv) || months_diff < 1e-10 ||
		       (months_max > 0 && months_diff / months_max < 1e-10);
	}

	std::string a_base, b_base;
	double a_converted = unanchoredDurationSeconds(a.quantity_value, a.quantity_unit, a_base);
	double b_converted = unanchoredDurationSeconds(b.quantity_value, b.quantity_unit, b_base);
	if (a_base != b_base) {
		return false;
	}
	double diff = std::abs(a_converted - b_converted);
	double maxval = std::max(std::abs(a_converted), std::abs(b_converted));
	return (a_converted == b_converted) || diff < 1e-10 || (maxval > 0 && diff / maxval < 1e-10);
}

static bool fpValueAsQuantity(const FPValue &v, FPValue &out);

// FHIRPath = operator equality for two single FPValue items.
// Used by distinct(), isDistinct(), subsetOf(), supersetOf().
// Mirrors the = operator logic in evalBinaryOp for single-item comparisons.
static bool fpValuesEqual(const FPValue &a, const FPValue &b) {
	auto at = effectiveType(a);
	auto bt = effectiveType(b);

	if (a.type == FPValue::Type::JsonVal && b.type == FPValue::Type::JsonVal &&
	    a.json_val && b.json_val && yyjson_is_num(a.json_val) && yyjson_is_num(b.json_val)) {
		return jsonNumbersEqual(a.json_val, b.json_val);
	}

	// Both numeric: compare by value (1 == 1.0)
	if (isNumericType(a) && isNumericType(b)) {
		// FP-13 EXPLORER (2026-06-29): Per §6.1.1 "Decimal: values must be
		// equal" combined with §4.1.4 "implementations should use fixed-
		// precision decimal formats to ensure that decimal values are
		// accurately represented", prefer source_text-based comparison
		// when both operands have canonical text available. The double-
		// based comparison below loses precision above ~15 significant
		// digits (e.g. 0.123456789012345 vs 0.123456789012346 collapsed
		// to equal). Source_text preserves authored precision.
		std::string a_text, b_text;
		if (numericTextForComparison(a, a_text) && numericTextForComparison(b, b_text)) {
			return compareDecimalText(a_text, b_text) == 0;
		}
		double an = getNumericValue(a);
		double bn = getNumericValue(b);
		double diff = std::abs(an - bn);
		double maxval = std::max(std::abs(an), std::abs(bn));
		return (an == bn) || diff < 1e-10 || (maxval > 0 && diff / maxval < 1e-10);
	}

	FPValue qa, qb;
	FPValue tmp;
	if ((fpValueAsQuantity(a, tmp) || fpValueAsQuantity(b, tmp)) &&
	    valueAsEqualityQuantity(a, qa) && valueAsEqualityQuantity(b, qb)) {
		return quantityValuesEqual(qa, qb);
	}

	if (a.type == FPValue::Type::JsonVal && b.type == FPValue::Type::JsonVal) {
		if (!a.json_val || !b.json_val) return a.json_val == b.json_val;
		return jsonValuesEqualState(a.json_val, b.json_val) == 1;
	}

	// Both date/time types: compare string values
	if (isDateTimeType(a) && isDateTimeType(b)) {
		auto at = temporalValueType(a);
		auto bt = temporalValueType(b);
		if (isDateVsDateTimePair(at, bt)) return false;
		bool a_is_time = (at == FPValue::Type::Time);
		bool b_is_time = (bt == FPValue::Type::Time);
		if (a_is_time != b_is_time) return false;
		return compareDateTimes(fpValueToString(a), fpValueToString(b), at, bt, false, true) == 0;
	}

	// Quantity comparison
	if (a.type == FPValue::Type::Quantity && b.type == FPValue::Type::Quantity) {
		return quantityValuesEqual(a, b);
	}

	// Incompatible types: not equal
	if (at != bt) return false;

	// Same type: compare string representations
	return fpValueToString(a) == fpValueToString(b);
}

static bool requireBooleanValue(const FPValue &item, const std::string &function_name) {
	if (item.type == FPValue::Type::Boolean) {
		return item.bool_val;
	}
	if (item.type == FPValue::Type::JsonVal && item.json_val && yyjson_is_bool(item.json_val)) {
		return yyjson_get_bool(item.json_val);
	}
	throw FHIRPathSpecError(function_name + "() requires a collection of Boolean values");
}

// FP-02 SKEPTIC QA-003 (2026-08-16): UCUM unit-expression exponent algebra.
// FHIRPath §6.6.1 `3 'cm' * 12 'cm2' // 36 'cm3'` and §6.6.2 `12 'cm2' /
// 3 'cm' // 4.0 'cm'` require quantity arithmetic to MERGE base-symbol
// exponents (m.m2 -> m3, m2/m -> m) instead of concatenating unit strings;
// unreduced spellings ('m2/m') must also convert through the base table so
// equality/ordering per §6.1/§6.2 accept them. These helpers parse
// '.'-separated terms with '/'-separated denominators and optional integer
// exponents (m2, s-1); the dimensionless '1' contributes nothing. Rendering
// sorts symbols alphabetically so the native path and the Python fallback
// (nodes.py::_render_unit_exponents) produce byte-identical spellings.
static bool fhirpathSplitUnitTerm(const std::string &term, std::string &symbol, int &exponent) {
	if (term.empty() || term == "1") {
		return term == "1";
	}
	size_t end = term.size();
	while (end > 0 && term[end - 1] >= '0' && term[end - 1] <= '9') {
		--end;
	}
	if (end > 1 && term[end - 1] == '-') {
		// Exponent sign only when a non-empty symbol precedes it ('s-1');
		// std::stoi on the remaining suffix carries the sign.
		--end;
	}
	if (end == 0) {
		return false;
	}
	if (end == term.size()) {
		exponent = 1;
	} else {
		exponent = std::stoi(term.substr(end));
	}
	symbol = term.substr(0, end);
	return !symbol.empty();
}

static bool fhirpathParseUnitExponents(const std::string &unit,
                                       std::vector<std::pair<std::string, int>> &out) {
	out.clear();
	std::string clean = unit;
	if (clean.size() >= 2 && clean.front() == '\'' && clean.back() == '\'') {
		clean = clean.substr(1, clean.size() - 2);
	}
	if (clean.empty() || clean.find_first_of(" \t\r\n") != std::string::npos) {
		return false;
	}
	size_t segment_start = 0;
	bool first_segment = true;
	for (size_t i = 0; i <= clean.size(); ++i) {
		if (i != clean.size() && clean[i] != '/' ) {
			continue;
		}
		std::string segment = clean.substr(segment_start, i - segment_start);
		segment_start = i + 1;
		if (segment.empty()) {
			return false;
		}
		size_t term_start = 0;
		for (size_t j = 0; j <= segment.size(); ++j) {
			if (j != segment.size() && segment[j] != '.') {
				continue;
			}
			std::string term = segment.substr(term_start, j - term_start);
			term_start = j + 1;
			if (term.empty()) {
				return false;
			}
			if (term == "1") {
				continue; // dimensionless term ('1', or numerator of '1/s')
			}
			std::string symbol;
			int exponent = 1;
			if (!fhirpathSplitUnitTerm(term, symbol, exponent)) {
				return false;
			}
			int signed_exponent = first_segment ? exponent : -exponent;
			bool found = false;
			for (auto &entry : out) {
				if (entry.first == symbol) {
					entry.second += signed_exponent;
					found = true;
					break;
				}
			}
			if (!found) {
				out.emplace_back(symbol, signed_exponent);
			}
		}
		first_segment = false;
	}
	out.erase(std::remove_if(out.begin(), out.end(),
	                         [](const std::pair<std::string, int> &e) { return e.second == 0; }),
	          out.end());
	return true;
}

static std::string fhirpathRenderUnitExponents(std::vector<std::pair<std::string, int>> exponents) {
	std::sort(exponents.begin(), exponents.end(),
	          [](const std::pair<std::string, int> &a, const std::pair<std::string, int> &b) {
		          return a.first < b.first;
	          });
	std::string numerator, denominator;
	for (const auto &entry : exponents) {
		if (entry.second == 0) {
			continue;
		}
		int magnitude = entry.second < 0 ? -entry.second : entry.second;
		std::string term = entry.first + (magnitude != 1 ? std::to_string(magnitude) : "");
		if (entry.second > 0) {
			if (!numerator.empty()) numerator += ".";
			numerator += term;
		} else {
			if (!denominator.empty()) denominator += ".";
			denominator += term;
		}
	}
	if (numerator.empty() && denominator.empty()) return "1";
	if (numerator.empty()) return "1/" + denominator;
	if (denominator.empty()) return numerator;
	return numerator + "/" + denominator;
}

static std::string fhirpathComposeQuantityUnits(const std::string &left, const std::string &right,
                                                bool divide) {
	std::vector<std::pair<std::string, int>> left_terms, right_terms;
	if (fhirpathParseUnitExponents(left, left_terms) &&
	    fhirpathParseUnitExponents(right, right_terms)) {
		for (const auto &entry : right_terms) {
			int signed_exponent = divide ? -entry.second : entry.second;
			bool found = false;
			for (auto &left_entry : left_terms) {
				if (left_entry.first == entry.first) {
					left_entry.second += signed_exponent;
					found = true;
					break;
				}
			}
			if (!found) {
				left_terms.emplace_back(entry.first, signed_exponent);
			}
		}
		return fhirpathRenderUnitExponents(left_terms);
	}
	// FP-02 SKEPTIC QA-003: unparseable units keep the legacy concatenation.
	return divide ? (left + "/" + right) : (left + "." + right);
}

// FP-02 HISTORIAN QA-004 (2026-08-16): curated UCUM derived units the
// shared table does not carry. Kept FHIRPath-LOCAL: the shared
// ucum_units.hpp stays byte-identical so the CQL extension does not need
// a rebuild (FHIRPath-specific semantics live at consumer sites). Base
// forms use the SAME sorted, unquoted spelling that
// fhirpathRenderUnitExponents produces so direct entries and multi-term
// reductions agree on one canonical string (N1 §6.1.1 "converted to the
// same unit, or a common unit"): 1 J = 1 kg.m2/s2 = 1000 g.m2/s2,
// 1 N = 1000 g.m/s2, 1 W = 1000 g.m2/s3, 1 V = 1000 A.g.m2/s3.
static const std::unordered_map<std::string, fhir::UnitConversion> &FhirpathDerivedUnitTable() {
	static const std::unordered_map<std::string, fhir::UnitConversion> table = {
	    {"J", {"g.m2/s2", 1000.0}},
	    {"'J'", {"g.m2/s2", 1000.0}},
	    {"kJ", {"g.m2/s2", 1000000.0}},
	    {"'kJ'", {"g.m2/s2", 1000000.0}},
	    {"N", {"g.m/s2", 1000.0}},
	    {"'N'", {"g.m/s2", 1000.0}},
	    {"kN", {"g.m/s2", 1000000.0}},
	    {"'kN'", {"g.m/s2", 1000000.0}},
	    {"W", {"g.m2/s3", 1000.0}},
	    {"'W'", {"g.m2/s3", 1000.0}},
	    {"kW", {"g.m2/s3", 1000000.0}},
	    {"'kW'", {"g.m2/s3", 1000000.0}},
	    {"mW", {"g.m2/s3", 1.0}},
	    {"'mW'", {"g.m2/s3", 1.0}},
	    {"A", {"A", 1.0}},
	    {"'A'", {"A", 1.0}},
	    {"mA", {"A", 0.001}},
	    {"'mA'", {"A", 0.001}},
	    {"V", {"g.m2/A.s3", 1000.0}},
	    {"'V'", {"g.m2/A.s3", 1000.0}},
	    {"kV", {"g.m2/A.s3", 1000000.0}},
	    {"'kV'", {"g.m2/A.s3", 1000000.0}},
	    {"mV", {"g.m2/A.s3", 1.0}},
	    {"'mV'", {"g.m2/A.s3", 1.0}},
	};
	return table;
}

static const fhir::UnitConversion *fhirpathFindUnitConversion(const std::string &unit) {
	const auto &table = fhir::GetUcumUnitTable();
	auto it = table.find(unit);
	if (it != table.end()) {
		return &it->second;
	}
	const auto &derived = FhirpathDerivedUnitTable();
	auto dt = derived.find(unit);
	if (dt != derived.end()) {
		return &dt->second;
	}
	return nullptr;
}

static double convertQuantityToBase(double value, const std::string &unit, std::string &base_unit) {
	std::string clean_unit = unit;
	if (clean_unit.size() >= 2 && clean_unit.front() == '\'' && clean_unit.back() == '\'') {
		clean_unit = clean_unit.substr(1, clean_unit.size() - 2);
	}
	const fhir::UnitConversion *direct = fhirpathFindUnitConversion(unit);
	if (direct == nullptr) {
		direct = fhirpathFindUnitConversion(clean_unit);
	}
	if (direct != nullptr) {
		base_unit = direct->base_unit;
		return value * direct->factor;
	}
	// FP-02 SKEPTIC QA-003: multi-term / exponent-suffixed UCUM expressions
	// ('m2/m', 'm3', 'g.m/s2') convert term-by-term with exponent merging.
	// Sentinel (<= 0) factors mark offset temperatures handled specially by
	// callers and never participate in multiplicative reduction.
	std::vector<std::pair<std::string, int>> terms;
	if (fhirpathParseUnitExponents(clean_unit, terms)) {
		std::vector<std::pair<std::string, int>> merged;
		double converted = value;
		bool ok = true;
		for (const auto &entry : terms) {
			const fhir::UnitConversion *term_conversion = fhirpathFindUnitConversion(entry.first);
			if (term_conversion == nullptr || term_conversion->factor <= 0.0) {
				ok = false;
				break;
			}
			std::string base_symbol = term_conversion->base_unit;
			if (base_symbol.size() >= 2 && base_symbol.front() == '\'' && base_symbol.back() == '\'') {
				base_symbol = base_symbol.substr(1, base_symbol.size() - 2);
			}
			if (term_conversion->factor != 1.0) {
				converted *= std::pow(term_conversion->factor, entry.second);
			}
			// FP-02 HISTORIAN QA-004 (2026-08-16): derived-unit bases are
			// themselves term expressions ('J' -> 'g.m2/s2'); expand them
			// so multi-term operands ('kg.m2/s2', 'N.m') merge on true
			// base symbols. Single-symbol bases parse to themselves, so
			// this is behavior-preserving for the shared table.
			std::vector<std::pair<std::string, int>> sub_terms;
			if (fhirpathParseUnitExponents(base_symbol, sub_terms) && !sub_terms.empty()) {
				for (const auto &sub_entry : sub_terms) {
					bool sub_found = false;
					for (auto &merged_entry : merged) {
						if (merged_entry.first == sub_entry.first) {
							merged_entry.second += entry.second * sub_entry.second;
							sub_found = true;
							break;
						}
					}
					if (!sub_found) {
						merged.emplace_back(sub_entry.first, entry.second * sub_entry.second);
					}
				}
			} else {
				bool found = false;
				for (auto &merged_entry : merged) {
					if (merged_entry.first == base_symbol) {
						merged_entry.second += entry.second;
						found = true;
						break;
					}
				}
				if (!found) {
					merged.emplace_back(base_symbol, entry.second);
				}
			}
		}
		if (ok) {
			base_unit = fhirpathRenderUnitExponents(merged);
			return converted;
		}
	}
	base_unit = unit;
	return value;
}

static bool isBareDurationKeyword(const std::string &unit) {
	return unit == "year" || unit == "years" || unit == "month" || unit == "months" ||
	       unit == "week" || unit == "weeks" || unit == "day" || unit == "days" ||
	       unit == "hour" || unit == "hours" || unit == "minute" || unit == "minutes" ||
	       unit == "second" || unit == "seconds" ||
	       unit == "millisecond" || unit == "milliseconds";
}

static bool isBareDurationCode(const std::string &unit) {
	return unit == "a" || unit == "mo" || unit == "wk" || unit == "d" ||
	       unit == "h" || unit == "min" || unit == "s" || unit == "ms";
}

// FP-08 EXPLORER (2026-06-28): Calendar-duration vs UCUM-duration group
// separation mirrors the Python fallback's `FP_Quantity.conv_unit_to` at
// fhir4ds/fhirpath/engine/nodes.py:520-553. FHIRPath §4.1.8 / §6.1 / §6.7
// distinguish calendar durations (year/month/week/day/hour/minute/second/
// millisecond — variable-length, calendar semantics) from UCUM definite
// durations ('a'/'mo'/'wk'/'d'/'h'/'min'/'s'/'ms' — fixed-length). Cross-
// category conversion is only defined for the second/millisecond overlap
// (§6.1.1: `1 second = 1 's'` is true; `1 year = 1 'a'` is false).
//
//   _year_month_set: 'a', 'mo', year, years, month, months
//   _weeks_days_time_set: 'wk', 'd', 'h', 'min', 's', 'ms',
//       week, weeks, day, days, hour, hours, minute, minutes,
//       second, seconds, millisecond, milliseconds
//
// Cross-group conversion (e.g. `1 year -> 's'`) must fail because the
// groups represent semantically distinct categories per spec. Without
// this guard, native would compute `1 year -> 31556952 's'` (correct
// arithmetic but spec-category-wrong), producing a parity diff vs the
// fallback's empty result.
static bool isYearMonthDurationUnit(const std::string &unit) {
	// Strip surrounding single quotes for uniform comparison.
	std::string u = unit;
	if (u.size() >= 2 && u.front() == '\'' && u.back() == '\'') {
		u = u.substr(1, u.size() - 2);
	}
	return u == "a" || u == "mo" || u == "year" || u == "years" ||
	       u == "month" || u == "months";
}

static bool isWeeksDaysTimeDurationUnit(const std::string &unit) {
	std::string u = unit;
	if (u.size() >= 2 && u.front() == '\'' && u.back() == '\'') {
		u = u.substr(1, u.size() - 2);
	}
	return u == "wk" || u == "d" || u == "h" || u == "min" || u == "s" || u == "ms" ||
	       u == "week" || u == "weeks" || u == "day" || u == "days" ||
	       u == "hour" || u == "hours" || u == "minute" || u == "minutes" ||
	       u == "second" || u == "seconds" ||
	       u == "millisecond" || u == "milliseconds";
}

// FP-08 EXPLORER (2026-06-28): Offset-based temperature units (Cel, [degF],
// degF, K) cannot be converted via a simple multiplicative factor — UCUM
// defines them with affine offsets (°F = °C × 9/5 + 32). The native
// `ucum_units.hpp` table marks these with a sentinel factor of -1.0
// ("sentinel: handled specially by caller"), but no special offset-handling
// branch existed, so `convertQuantityUnit` produced arithmetically wrong
// values (e.g. `(1 'Cel').toQuantity('[degF]')` returned `-1 '[degF]'`
// instead of either the correct `33.8 '[degF]'` or empty). The FHIRPath
// §5.5.7 MAY clause permits returning empty when units differ, so we
// align with the Python fallback (which has no entries for these units
// in any conversion group) by rejecting all cross-unit temperature
// conversions. Same-unit passthrough was already handled earlier in
// `convertQuantityUnit` and never reaches this helper.
static bool isOffsetTemperatureUnit(const std::string &unit) {
	std::string u = unit;
	if (u.size() >= 2 && u.front() == '\'' && u.back() == '\'') {
		u = u.substr(1, u.size() - 2);
	}
	return u == "Cel" || u == "[degF]" || u == "degF" || u == "K" ||
	       u == "degC" || u == "[degC]" || u == "degRe" || u == "[degRe]";
}

// FP-08 SKEPTIC QA-001/QA-002 (2026-08-17): §5.5.7 toQuantity() defines
// its own canonical conversion-factor table ("1 year = 12 months or 365
// days", "1 month = 30 days", "1 day = 24 hours", "1 hour = 60 minutes",
// "1 minute = 60 seconds"). The equality-oriented calendar-vs-UCUM group
// guard below must not block calendar-keyword to calendar-keyword
// conversion in toQuantity(), and converted values must carry Decimal
// semantics (§4.1.4: 28 significant digits, half-even), not the
// binary64 15-significant-digit shortest-round-trip mask. Magnitudes:
// kind 1 = year/month group (magnitude in months), kind 2 = seconds
// group (exact rationals). Mirrors FP_Quantity.conv_duration_to_spec in
// fhir4ds/fhirpath/engine/nodes.py — used ONLY by the toQuantity/
// convertsToQuantity path, never by equality/ordering/arithmetic.
struct DurationSpecMagnitude {
	int kind;       // 0 = not a duration unit, 1 = year/month, 2 = seconds
	long long num;  // numerator of magnitude
	long long den;  // denominator of magnitude
};

static DurationSpecMagnitude durationSpecMagnitude(const std::string &unit) {
	std::string u = unit;
	if (u.size() >= 2 && u.front() == '\'' && u.back() == '\'') {
		u = u.substr(1, u.size() - 2);
	}
	if (u == "year" || u == "years" || u == "a") return {1, 12, 1};
	if (u == "month" || u == "months" || u == "mo") return {1, 1, 1};
	if (u == "week" || u == "weeks" || u == "wk") return {2, 604800, 1};
	if (u == "day" || u == "days" || u == "d") return {2, 86400, 1};
	if (u == "hour" || u == "hours" || u == "h") return {2, 3600, 1};
	if (u == "minute" || u == "minutes" || u == "min") return {2, 60, 1};
	if (u == "second" || u == "seconds" || u == "s") return {2, 1, 1};
	if (u == "millisecond" || u == "milliseconds" || u == "ms") return {2, 1, 1000};
	return {0, 0, 1};
}

static bool isBareCalendarKeywordForm(const std::string &unit) {
	std::string u = unit;
	if (u.size() >= 2 && u.front() == '\'' && u.back() == '\'') {
		u = u.substr(1, u.size() - 2);
	}
	return isBareDurationKeyword(u);
}

// Compute value_text * num/den exactly (long division) and render with at
// most 28 significant digits (ROUND_HALF_EVEN), mirroring the Python
// fallback's 28-digit Decimal context. Returns "" when guards fail
// (caller falls back to the binary64 path). out_value receives strtod of
// the produced text so quantity_value matches the rendered Decimal.
static std::string exactDecimalRatioText(const std::string &value_text, long long num, long long den,
                                         double &out_value) {
	out_value = 0.0;
	if (num == 0 || den == 0) {
		return "";
	}
	bool negative = false;
	std::string digits;
	int scale = 0;
	bool seen_dot = false;
	for (char c : value_text) {
		if (c == '-') {
			negative = !negative;
		} else if (c == '+') {
			// ignore
		} else if (c == '.') {
			if (seen_dot) {
				return "";
			}
			seen_dot = true;
		} else if (c >= '0' && c <= '9') {
			digits.push_back(c);
			if (seen_dot) {
				scale++;
			}
		} else {
			return ""; // scientific or other forms: guard
		}
	}
	if (digits.empty() || digits.size() > 25 || scale > 20) {
		return "";
	}
	// Strip leading zeros (value-preserving).
	size_t first_nz = digits.find_first_not_of('0');
	if (first_nz == std::string::npos) {
		// zero value: exact result is zero
		out_value = negative ? -0.0 : 0.0;
		return "0";
	}
	digits = digits.substr(first_nz);
	unsigned __int128 n = 0;
	for (char c : digits) {
		n = n * 10 + (unsigned)(c - '0');
	}
	unsigned __int128 ratio_num = (unsigned __int128)(num > 0 ? num : -num);
	unsigned __int128 d = (unsigned __int128)den;
	for (int i = 0; i < scale; ++i) {
		d *= 10;
	}
	n *= ratio_num;
	// Long division: integer part then up to 60 fractional digits.
	std::string ip = "";
	unsigned __int128 q = n / d;
	unsigned __int128 rem = n % d;
	if (q == 0) {
		ip = "0";
	} else {
		while (q > 0) {
			ip.push_back('0' + (int)(q % 10));
			q /= 10;
		}
		std::reverse(ip.begin(), ip.end());
	}
	std::string frac;
	bool exact = true;
	while (rem != 0) {
		if (frac.size() >= 60) {
			exact = false;
			break;
		}
		rem *= 10;
		frac.push_back('0' + (int)(rem / d));
		rem %= d;
	}
	std::string all = ip + frac;
	size_t ip_len = ip.size();
	// Round `all` to 28 significant digits, half-even.
	size_t first_sig = all.find_first_not_of('0');
	if (first_sig == std::string::npos) {
		out_value = negative ? -0.0 : 0.0;
		return "0";
	}
	size_t sig_count = all.size() - first_sig;
	std::string rounded = all;
	size_t new_ip_len = ip_len;
	bool needs_point = frac.size() > 0;
	if (sig_count > 28) {
		size_t cut = first_sig + 28;
		char next = all[cut];
		bool round_up;
		if (next > '5') {
			round_up = true;
		} else if (next < '5') {
			round_up = false;
		} else {
			bool rest_nonzero = false;
			for (size_t i = cut + 1; i < all.size(); ++i) {
				if (all[i] != '0') {
					rest_nonzero = true;
					break;
				}
			}
			round_up = rest_nonzero || ((all[cut - 1] - '0') % 2 == 1);
		}
		rounded = all.substr(0, cut);
		if (round_up) {
			int i = (int)cut - 1;
			for (; i >= 0; --i) {
				if (rounded[i] == '9') {
					rounded[i] = '0';
				} else {
					rounded[i] = (char)(rounded[i] + 1);
					break;
				}
			}
			if (i < 0) {
				rounded = "1" + rounded;
				new_ip_len += 1;
			}
		}
		// Re-locate the decimal point: if cut <= ip_len the result is
		// integer-valued; otherwise fractional digits remain.
		if (new_ip_len == ip_len && ip_len > cut) {
			needs_point = false;
		}
	}
	// Assemble text.
	std::string text;
	if (new_ip_len >= rounded.size()) {
		// integer result (possibly all digits consumed by carry)
		text = rounded;
		if (new_ip_len > rounded.size()) {
			text.insert(0, new_ip_len - rounded.size(), '0');
		}
	} else {
		text = rounded.substr(0, new_ip_len);
		std::string frac_part = rounded.substr(new_ip_len);
		// Strip trailing zeros for exact results (Python Decimal division
		// trims to the ideal exponent); keep them for rounded results only
		// when they are significant.
		if (exact) {
			while (!frac_part.empty() && frac_part.back() == '0') {
				frac_part.pop_back();
			}
		}
		if (frac_part.empty()) {
			needs_point = false;
		} else {
			text += "." + frac_part;
		}
	}
	(void)needs_point;
	if (negative) {
		text = "-" + text;
	}
	out_value = std::strtod(text.c_str(), nullptr);
	return text;
}

// FP-08 EXPLORER QA-002 (2026-08-17; re-landed 2026-08-19 after a
// sibling-session whole-file clobber): convert a plain-decimal conversion
// factor (stored as binary64 in the shared ucum_units.hpp table) into an
// exact integer numerator/denominator ratio using its shortest round-trip
// decimal text — mirroring the Python fallback, which multiplies by
// Decimal(str(factor)) with the literal decimal digits. Integral factors
// map to den=1. Guards (positive finite factor, ≤15 significant digits,
// ≤12 fractional digits) reject exotic inputs so the caller falls back to
// the binary64 path. Spec anchor: §4.1.4 System.Decimal, §5.5.7
// toQuantity unit conversion.
static bool decimalFactorRatio(double factor, long long &num, long long &den) {
	num = 0;
	den = 1;
	if (!(factor > 0.0) || !std::isfinite(factor) || factor >= 1e15) {
		return false;
	}
	// Shortest round-trip text: the smallest %.*g precision whose strtod
	// reproduces the double. For table literals like 133.322 this yields
	// the authored decimal digits, not binary64 expansion noise.
	char buf[64];
	buf[0] = '\0';
	for (int prec = 1; prec <= 17; ++prec) {
		std::snprintf(buf, sizeof(buf), "%.*g", prec, factor);
		if (std::strtod(buf, nullptr) == factor) {
			break;
		}
	}
	std::string s = buf;
	if (s.find('e') != std::string::npos || s.find('E') != std::string::npos) {
		// %g renders round magnitudes (1000 -> "1e+03") in scientific form.
		// Integral factors convert exactly via (long long); non-integral
		// scientific factors keep the guard (fall back to binary64).
		double int_part;
		if (std::modf(factor, &int_part) != 0.0) {
			return false;
		}
		num = static_cast<long long>(int_part);
		den = 1;
		return num > 0;
	}
	std::string digits;
	int scale = 0;
	bool seen_dot = false;
	for (char c : s) {
		if (c >= '0' && c <= '9') {
			digits.push_back(c);
			if (seen_dot) {
				scale++;
			}
		} else if (c == '.') {
			if (seen_dot) {
				return false;
			}
			seen_dot = true;
		} else if (c != '+') {
			return false;
		}
	}
	if (digits.empty() || digits.size() > 15 || scale > 12) {
		return false;
	}
	long long n = 0;
	for (char c : digits) {
		n = n * 10 + (c - '0');
	}
	long long d = 1;
	for (int i = 0; i < scale; ++i) {
		d *= 10;
	}
	num = n;
	den = d;
	return true;
}

static bool convertQuantityUnit(const FPValue &quantity, const std::string &to_unit, FPValue &out) {
	if (to_unit.empty() || quantity.quantity_unit == to_unit) {
		out = quantity;
		return true;
	}

	// FP-08 EXPLORER (2026-06-28): Reject offset-based temperature cross-
	// conversions (Cel ↔ [degF], etc.) — see isOffsetTemperatureUnit doc.
	// The native UCUM table's sentinel factor of -1.0 is not a usable
	// multiplier; without this guard the function produces nonsense values
	// like -1 '[degF]' for (1 'Cel').toQuantity('[degF]').
	if (isOffsetTemperatureUnit(quantity.quantity_unit) ||
	    isOffsetTemperatureUnit(to_unit)) {
		return false;
	}

	// FP-08 SKEPTIC QA-001/QA-002 (2026-08-17): §5.5.7 conversion-factor
	// table path for duration units. Calendar-keyword to calendar-keyword
	// conversion is allowed across the year/month vs day-and-below boundary
	// using the direct table rows (1 year = 365 days, 1 month = 30 days;
	// year<->month keeps the direct factor 12). Calendar-vs-UCUM cross
	// conversions keep the §6.1 category rejection below. Values are
	// computed with exact long division and rendered at 28 significant
	// digits (§4.1.4), matching the Python fallback's Decimal context.
	{
		DurationSpecMagnitude fm = durationSpecMagnitude(quantity.quantity_unit);
		DurationSpecMagnitude tm = durationSpecMagnitude(to_unit);
		if (fm.kind != 0 && tm.kind != 0) {
			bool from_ym = fm.kind == 1;
			bool to_ym = tm.kind == 1;
			bool allowed = true;
			long long fnum = fm.num, fden = fm.den;
			long long tnum = tm.num, tden = tm.den;
			if (from_ym != to_ym) {
				bool from_bare = isBareCalendarKeywordForm(quantity.quantity_unit);
				bool to_bare = isBareCalendarKeywordForm(to_unit);
				if (!from_bare || !to_bare) {
					allowed = false; // fall through to the group guard below (rejects)
				} else if (from_ym) {
					fnum = (fm.num == 12) ? 365LL * 86400 : 30LL * 86400;
					fden = 1;
				} else {
					tnum = (tm.num == 12) ? 365LL * 86400 : 30LL * 86400;
					tden = 1;
				}
			}
			if (allowed) {
				// result = value * fnum/fden * tden/tnum
				std::string value_text = quantity.source_text;
				if (value_text.empty()) {
					char buf[64];
					for (int prec = 1; prec <= 17; ++prec) {
						std::snprintf(buf, sizeof(buf), "%.*g", prec, quantity.quantity_value);
						if (std::strtod(buf, nullptr) == quantity.quantity_value) {
							break;
						}
					}
					value_text = buf;
				}
				double nv = 0.0;
				std::string text = exactDecimalRatioText(value_text, fnum * tden, fden * tnum, nv);
				if (!text.empty()) {
					out = quantity;
					out.quantity_value = nv;
					out.quantity_unit = to_unit;
					out.source_text = text;
					return true;
				}
				// Exact-math guard failed (unusual input shape): fall
				// through to the binary64 path rather than failing.
			}
		}
	}

	// FP-08 EXPLORER (2026-06-28): Apply calendar-vs-UCUM group separation
	// for time-valued durations per §4.1.8/§6.1/§6.7. Year/month durations
	// are in a distinct group from weeks/days/time durations; cross-group
	// conversion (e.g. `1 year -> 's'`) must fail to match the Python
	// fallback's group-based rejection.
	bool from_in_ym = isYearMonthDurationUnit(quantity.quantity_unit);
	bool to_in_ym = isYearMonthDurationUnit(to_unit);
	bool from_in_wdt = isWeeksDaysTimeDurationUnit(quantity.quantity_unit);
	bool to_in_wdt = isWeeksDaysTimeDurationUnit(to_unit);
	if ((from_in_ym || to_in_ym) && (from_in_ym != to_in_ym)) {
		// One side is in year/month group and the other is not — reject.
		// This catches `1 year -> 's'` (year in YM, 's' in WDT) and
		// `1 's' -> year` ('s' in WDT, year in YM) but allows
		// `1 year -> 'a'` (both in YM) and `1 second -> 's'` (both in WDT).
		return false;
	}

	std::string from_base;
	double from_base_value = convertQuantityToBase(quantity.quantity_value, quantity.quantity_unit, from_base);
	std::string to_base;
	double to_base_factor = convertQuantityToBase(1.0, to_unit, to_base);
	if (from_base != to_base || to_base_factor == 0.0) {
		return false;
	}

	// FP-08 EXPLORER QA-002 (2026-08-17; re-landed 2026-08-19): exact
	// 28-sig-digit ROUND_HALF_EVEN rendering for the metric base path.
	// Route the conversion through exactDecimalRatioText with the exact
	// integer num/den ratios of both conversion factors (§4.1.4), instead
	// of the binary64 quotient below that only carries 15 significant
	// digits. Guards fall back to the previous binary64 path for exotic
	// inputs (scientific-notation value text, oversized factors).
	{
		// Compute the from-factor directly (not from_base_value/value, whose
		// quotient can carry binary64 division noise like 1000.0000000000001
		// that would fail the exact-ratio guard below).
		std::string from_factor_base;
		double from_factor = convertQuantityToBase(1.0, quantity.quantity_unit, from_factor_base);
		(void)from_base_value;
		long long fnum = 0, fden = 1, tnum = 0, tden = 1;
		if (decimalFactorRatio(from_factor, fnum, fden) &&
		    decimalFactorRatio(to_base_factor, tnum, tden) && fnum != 0 && tnum != 0 &&
		    fnum <= LLONG_MAX / tden &&
		    fden <= LLONG_MAX / tnum) {
			long long rnum = fnum * tden;
			long long rden = fden * tnum;
			std::string value_text = quantity.source_text;
			if (value_text.empty()) {
				char vbuf[64];
				for (int prec = 1; prec <= 17; ++prec) {
					std::snprintf(vbuf, sizeof(vbuf), "%.*g", prec, quantity.quantity_value);
					if (std::strtod(vbuf, nullptr) == quantity.quantity_value) {
						break;
					}
				}
				value_text = vbuf;
			}
			double nv = 0.0;
			std::string text = exactDecimalRatioText(value_text, rnum, rden, nv);
			if (!text.empty()) {
				out = quantity;
				out.quantity_value = nv;
				out.quantity_unit = to_unit;
				out.source_text = text;
				return true;
			}
		}
		// Exact-math guard failed (unusual input shape): fall through to
		// the binary64 path rather than failing.
	}

	out = quantity;
	out.quantity_value = from_base_value / to_base_factor;
	out.quantity_unit = to_unit;
	// FP-08 EXPLORER (2026-06-28): converted Quantity values lose precision
	// when materialized as Decimal via `.value` or `toString()` because
	// `formatDecimalNumber` falls back to `std::setprecision(17)` rendering
	// of the IEEE 754 binary64 result (e.g. 5/1000 → 0.0050000000000000001
	// instead of 0.005). The Python fallback avoids this by computing the
	// conversion via `Decimal(str(value)) * factor` which yields the
	// shortest round-trip string. Mirror that by setting `source_text` to
	// the shortest round-trip representation of the converted double: find
	// the smallest precision `*g` format whose `strtod` round-trips back
	// to the same double value, then mirror the Python fallback's
	// `_normalize_quantity_value` rule: integer-valued Decimals (e.g. 100.0
	// from `(1 'm').toQuantity('cm')`) are quantized to integral text
	// (`100`), while non-integer values preserve their shortest non-sci
	// form. Spec citations: §5.5.7 toQuantity unit conversion, §4.1.4
	// fixed-precision decimal formats, §4.1.8 Quantity value is Decimal.
	// Same binary64-drift bug class as FP-07 SKEPTIC/HISTORIAN/EXPLORER
	// (fn_toDecimal) and FP-08 HISTORIAN (String-decimal toQuantity) —
	// conversion-arithmetic path was the missed sibling.
	char buf[64];
	std::string shortest_text;
	// FP-08 SKEPTIC (2026-06-28): Cap shortest-round-trip search at precision
	// 15 (IEEE 754 double's guaranteed-unique significant digits). The 16th
	// and 17th digits are sometimes binary64 representation noise rather
	// than author-intended Decimal precision. The Python fallback never
	// produces this noise because its Quantity arithmetic is Decimal-exact
	// (`Decimal('0.1') + Decimal('0.2') == Decimal('0.3')`), so the native
	// `(0.1 'g' + 0.2 'g').toQuantity('mg')` was rendering as
	// `"300.00000000000006 'mg'"` while the fallback rendered
	// `"300 'mg'"`. Capping at 15 sig figs (and falling back to a 15-sig-fig
	// render when no shorter precision round-trips) drops the noise to
	// match the fallback. Spec citations: §5.5.7 toQuantity unit conversion,
	// §4.1.4 System.Decimal ("rational number with implicit precision" —
	// not binary64 noise), §4.1.8 Quantity value is Decimal. The root
	// cause is §5.7 native Quantity arithmetic using `double` instead of
	// `Decimal` (evaluator.cpp:6940-6998, FP-11 scope); this surgical
	// mask only addresses the §5.5.7 boundary symptom.
	for (int prec = 1; prec <= 15; ++prec) {
		std::snprintf(buf, sizeof(buf), "%.*g", prec, out.quantity_value);
		double parsed = std::strtod(buf, nullptr);
		if (parsed == out.quantity_value) {
			shortest_text = buf;
			break;
		}
	}
	if (shortest_text.empty()) {
		// No precision 1..15 round-trips exactly. The value likely came
		// from binary64 arithmetic (e.g. 0.1 + 0.2 = 0.30000000000000004)
		// and carries noise in the 16th/17th digits. Round to 15 sig figs
		// to drop the noise and match the Python fallback's Decimal
		// rendering.
		std::snprintf(buf, sizeof(buf), "%.15g", out.quantity_value);
		shortest_text = buf;
	}
	if (!shortest_text.empty()) {
		// Mirror Python FP_Quantity._normalize_quantity_value: if the value
		// is integer-valued, render as integral text (e.g. "100" not
		// "100.0"). Otherwise ensure at least one fractional digit per
		// §4.1.4 Decimal format `(-)?#0.0#`.
		double int_part;
		bool is_integer = (std::modf(out.quantity_value, &int_part) == 0.0) &&
		                  !std::isnan(out.quantity_value) && !std::isinf(out.quantity_value);
		if (is_integer) {
			// Render as fixed integer (no sci notation, no .0).
			// `shortest_text` may be in scientific form (e.g. "1e+02"),
			// so use a large fixed-precision render then strip the .0.
			std::ostringstream fixed_int;
			fixed_int << std::fixed << std::setprecision(0) << out.quantity_value;
			out.source_text = fixed_int.str();
		} else {
			// For non-integer values, normalize: %g may emit scientific
			// notation for very small/large values; expand via
			// formatDecimalNumber which falls back to fixed notation.
			out.source_text = formatDecimalNumber(out.quantity_value, shortest_text);
		}
	} else {
		// Fallback (shouldn't happen for finite doubles): clear source_text
		// so downstream rendering uses the default binary64 path.
		out.source_text.clear();
	}
	return true;
}

// FP-11 SKEPTIC (2026-06-28): Produce a Decimal-shaped `source_text` for a
// Quantity arithmetic result so that the raw binary64 `double` does not
// leak through `.value` projection or `toString()` materialization. Mirrors
// the precision-15 shortest-round-trip mask used by `convertQuantityUnit`
// above (FP-08 SKEPTIC), but in a reusable form for the §5.7.1 arithmetic
// paths at evaluator.cpp:7107-7166.
//
// Spec citations: FHIRPath v2.0.0 §5.7.1 (arithmetic on Quantity operands
// requires Decimal semantics, matching the Python fallback's Decimal-exact
// arithmetic); §4.1.4 (System.Decimal is "rational number with implicit
// precision" — not IEEE 754 binary64 noise); §4.1.8 (Quantity.value is
// Decimal). Without this normalization, `(0.1 'mg' + 0.2 'mg').value`
// returns 0.30000000000000004 (native) vs 0.3 (fallback) because native
// Quantity +/-/* at evaluator.cpp:7107-7166 uses `double` arithmetic and
// the result FPValue carries empty `source_text`, so the `.value` projection
// at evaluator.cpp:2576-2599 cannot normalize. The Python fallback avoids
// the drift entirely via `Decimal('0.1') + Decimal('0.2') == Decimal('0.3')`
// at fhir4ds/fhirpath/engine/invocations/math.py:_quantity_add_or_sub.
//
// Same binary64-drift bug class as FP-07 SKEPTIC/HISTORIAN/EXPLORER
// (fn_toDecimal branches) and FP-08 EXPLORER/HISTORIAN/SKEPTIC
// (convertQuantityUnit); this helper addresses the §5.7.1 arithmetic
// sibling.
//
// The helper also re-parses the normalized text back to a `double` via
// `strtod` and writes it through the by-reference `value` parameter. The
// re-parse step is required because the Python fallback's `float(Decimal)`
// yields a different (smaller-magnitude) double than the original binary64
// arithmetic result. For example, `float(Decimal('0.3'))` is the nearest
// double to 0.3 (`0x3FD3333333333333`), but `0.1 + 0.2` (binary64 arithmetic)
// is one ULP larger (`0x3FD3333333333334`). The re-parse ensures that the
// `quantity_value` field exposed through `.value` projection and the
// `decimal_val` field set at evaluator.cpp:2649 match the Python fallback's
// nearest-double, not the original binary64 noise. The `.value` projection
// at evaluator.cpp:2646-2669 then copies `item.quantity_value` into
// `v.decimal_val` and copies `item.source_text` into `v.source_text`, and
// `toNumber()` at evaluator.cpp:7590-7597 returns `decimal_val` directly,
// so both fields must be the normalized double.
//
// The `apply_integral_normalize` parameter mirrors the Python fallback's
// `_normalize_quantity_value` policy: `+`/`-` Quantity arithmetic at
// `fhir4ds/fhirpath/engine/invocations/math.py:_quantity_add_or_sub` calls
// `_normalize_quantity_value`, which quantizes integer-valued Decimal
// results to integral form (e.g. `Decimal('1.0')` → `Decimal('1')`). The
// `*`/`/` Quantity arithmetic at `FP_Quantity.__mul__`/`__truediv__` does
// NOT call `_normalize_quantity_value`, so `(0.1 'mg' * 10)` renders as
// "1.0 'mg'" in the fallback (preserving 1 fractional digit). Set
// `apply_integral_normalize=true` for `+`/`-` paths; set `false` for
// `*`/`/` paths.
static std::string normalizeQuantityArithmeticSourceText(double &value,
                                                          bool apply_integral_normalize = true,
                                                          bool preserve_decimal_point = false) {
	if (std::isnan(value) || std::isinf(value)) {
		// Caller should have already filtered NaN/inf; return empty so
		// downstream rendering falls back to the default path.
		return {};
	}
	char buf[64];
	std::string shortest_text;
	// Cap shortest-round-trip search at precision 15 (IEEE 754 double's
	// guaranteed-unique significant digits). The 16th/17th digits are
	// sometimes binary64 representation noise rather than author-intended
	// Decimal precision. The Python fallback never produces this noise
	// because its Quantity arithmetic is Decimal-exact.
	//
	// FP-18 SKEPTIC (2026-06-30): When the value is integer-valued and
	// within int64 range, prefer a non-scientific integer rendering over
	// the %g scientific form. Otherwise `%g` prec=1 produces "5e+01" for
	// value 50, and formatDecimalNumber then renders it as "50.0" (with
	// unwanted decimal point) instead of "50" (Integer form).
	double int_part_check;
	bool value_is_integer = (std::modf(value, &int_part_check) == 0.0) &&
	                        !std::isnan(value) && !std::isinf(value) &&
	                        std::fabs(value) < 9.2e18;  // int64 range
	if (value_is_integer) {
		std::snprintf(buf, sizeof(buf), "%.0f", value);
		shortest_text = buf;
	} else {
		for (int prec = 1; prec <= 15; ++prec) {
			std::snprintf(buf, sizeof(buf), "%.*g", prec, value);
			double parsed = std::strtod(buf, nullptr);
			if (parsed == value) {
				shortest_text = buf;
				break;
			}
		}
		if (shortest_text.empty()) {
			// No precision 1..15 round-trips exactly. The value likely came
			// from binary64 arithmetic (e.g. 0.1 + 0.2 = 0.30000000000000004)
			// and carries noise in the 16th/17th digits. Round to 15 sig figs
			// to drop the noise and match the Python fallback's Decimal
			// rendering.
			std::snprintf(buf, sizeof(buf), "%.15g", value);
			shortest_text = buf;
		}
	}
	// Re-parse the shortest text back to double. This re-anchoring to the
	// nearest-double of the rounded text is what matches the Python
	// fallback's `float(Decimal('0.3'))`. Without this step, `quantity_value`
	// would still hold the original binary64 noise (e.g. 0.30000000000000004)
	// even though `source_text` reads "0.3", and `fhirpath_number` /
	// `.value` projection would return the noise.
	value = std::strtod(shortest_text.c_str(), nullptr);
	double int_part;
	bool is_integer = (std::modf(value, &int_part) == 0.0) &&
	                  !std::isnan(value) && !std::isinf(value);
	if (is_integer && apply_integral_normalize) {
		// Mirror Python FP_Quantity._normalize_quantity_value: integer-
		// valued Decimals quantize to integral text (e.g. "300" not
		// "300.0"). Use a large fixed-precision render then strip ".0".
		std::ostringstream fixed_int;
		fixed_int << std::fixed << std::setprecision(0) << value;
		return fixed_int.str();
	}
	// FP-18 SKEPTIC (2026-06-30): For scalar Quantity * number paths
	// (preserve_decimal_point=true), Python's __mul__/__truediv__ over
	// scalars does NOT call _normalize_quantity_value, so Decimal scale
	// is preserved — `Decimal('5.0') * 3 = Decimal('15.0')`. When the
	// result is integer-valued and shortest_text from %g formatting is
	// e.g. "5", we must append ".0" to mirror Python's "5.0" rendering.
	// Spec: §4.1.8 Quantity.value is Decimal; §5.5.8 Quantity toString
	// format `(-)?#0.0# (('«unit»')|(«unit»))` requires at least one
	// fractional digit.
	std::string rendered = formatDecimalNumber(value, shortest_text);
	if (preserve_decimal_point && is_integer &&
	    rendered.find('.') == std::string::npos &&
	    rendered.find('e') == std::string::npos &&
	    rendered.find('E') == std::string::npos &&
	    !rendered.empty()) {
		rendered += ".0";
	}
	return rendered;
}

// FP-11 HISTORIAN (2026-06-28): Produce a Decimal-shaped `source_text` for
// a §5.7 Math (STU) function result (ln/exp/sqrt/log) so that the raw
// binary64 `double` does not leak through `fhirpath_text` serialization.
//
// Without this normalization, `(10).ln()` renders as "2.3025850929940459"
// (17 sig digits — full IEEE 754 binary64 expansion) via the
// `std::setprecision(17)` fallback in `Evaluator::toString()` at line 7603.
// The Python fallback at
// `fhir4ds/fhirpath/engine/invocations/math.py:310` (`ln`), `:324` (`log`),
// `:396` (`sqrt`) returns a raw Python `float`, which Python's `str()`
// serializes via the shortest-round-trip algorithm (David Gay's algorithm),
// producing "2.302585092994046" (16 sig digits). The numerical value is
// identical between paths; the divergence is observable only through
// `fhirpath_text` (toString serialization).
//
// Spec citations: FHIRPath v2.0.0 §5.7.5 ln(), §5.7.3 exp(), §5.7.9 sqrt(),
// §5.7.6 log(base) — these return Decimal; §4.1.4 System.Decimal
// ("rational number with implicit precision" — not IEEE 754 binary64 noise,
// "implementations should use fixed-precision decimal formats"); §5.5.8
// Decimal toString format `(-)?#0.0#` requires at least one digit before
// and after the decimal point.
//
// Same binary64-drift bug class as FP-07 SKEPTIC/HISTORIAN/EXPLORER
// (fn_toDecimal branches), FP-08 EXPLORER/HISTORIAN/SKEPTIC
// (convertQuantityUnit), and FP-11 SKEPTIC (Quantity +/-/*); this helper
// addresses the §5.7 Decimal-returning math sibling.
//
// The helper also re-parses the normalized text back to a `double` via
// `strtod` and writes it through the by-reference `value` parameter. The
// re-parse step is required because the Python fallback returns
// `math.log(float(num))` which is the nearest-double to the true
// mathematical value; C++ `std::log(num)` may produce a different (also
// valid) nearest-double. The re-parse ensures the `decimal_val` field set
// on the result FPValue matches the Python fallback's nearest-double, so
// `fhirpath_number` (which returns `decimal_val` directly) agrees with
// `fhirpath_text` (which serializes `source_text`).
//
// Decimal shape rule: §5.5.8 toString format `(-)?#0.0#` requires at least
// one fractional digit. For integer-valued results (e.g. `(16).log(2) ==
// 4.0`, `(81).sqrt() == 9.0`, `(1).ln() == 0.0`), append `.0` so the
// rendered text is "4.0" / "9.0" / "0.0" — matching the Python fallback's
// `str(float)` rendering of integer-valued floats.
static std::string normalizeDecimalMathSourceText(double &value) {
	if (std::isnan(value) || std::isinf(value)) {
		// Caller should have already filtered NaN/inf; return empty so
		// downstream rendering falls back to the default path.
		return {};
	}
	char buf[64];
	std::string shortest_text;
	// Search for the shortest precision that round-trips back to the same
	// double. This mirrors Python's `str(float)` algorithm (David Gay's
	// shortest-round-trip rendering), which is what the Python fallback
	// produces for `ln`/`log`/`sqrt` (and now `exp` after FP-11 HISTORIAN).
	// Cap at 17 (IEEE 754 double's maximum significant digits); most values
	// round-trip at 15-16 digits.
	for (int prec = 1; prec <= 17; ++prec) {
		std::snprintf(buf, sizeof(buf), "%.*g", prec, value);
		double parsed = std::strtod(buf, nullptr);
		if (parsed == value) {
			shortest_text = buf;
			break;
		}
	}
	if (shortest_text.empty()) {
		// Should not happen for finite doubles; fall back to 17 sig figs.
		std::snprintf(buf, sizeof(buf), "%.17g", value);
		shortest_text = buf;
	}
	// FP-11 EXPLORER (2026-06-29): For integer-valued doubles where `%.*g`
	// produced scientific notation (e.g. -1e+01 for -10.0), re-render in
	// fixed-point form so the source_text passes formatDecimalNumber's
	// "no scientific notation" check and renders as "-10.0" to match the
	// Python fallback `str(-10.0) == "-10.0"`. This also handles
	// 1e+20 → 100000000000000000000 → +.0 suffix.
	if (shortest_text.find('e') != std::string::npos ||
	    shortest_text.find('E') != std::string::npos) {
		// Try fixed-point rendering. If the magnitude is small enough to
		// fit in a sane fixed-point text (< 1e16), use snprintf("%.*f").
		// Otherwise, the source_text keeps scientific notation but at
		// least the round-trip is preserved.
		double abs_value = std::fabs(value);
		if (abs_value < 1e16 && value == std::floor(value)) {
			// Integer-valued; render with snprintf("%.*f", 0, value) to get
			// the canonical fixed-point text.
			std::snprintf(buf, sizeof(buf), "%.0f", value);
			shortest_text = buf;
		} else if (abs_value < 1e-300) {
			// Subnormal — preserve the scientific notation as the only
			// meaningful representation. Caller (formatDecimalNumber) will
			// reject this and fall through to its default branch, which we
			// also need to fix. Keep shortest_text as-is here.
		}
	}
	// Note: unlike normalizeQuantityArithmeticSourceText, we do NOT re-parse
	// the shortest text back to double here. The C++ standard library
	// `std::log`/`std::exp`/`std::sqrt` produce the same IEEE 754 nearest-
	// double as Python's `math.log`/`math.exp`/`math.sqrt` (both are IEEE
	// 754 compliant), so the original `value` is already correct. Re-parsing
	// the precision-15 text would actually INTRODUCE drift (e.g.
	// `std::log(10.0) == 2.302585092994046` but `strtod("2.30258509299405")
	// == 2.30258509299405`), causing `fhirpath_number` to diverge from the
	// Python fallback. The Quantity-arithmetic helper re-parses because
	// `0.1 + 0.2` produces a double that is 1 ULP off from
	// `float(Decimal('0.3'))`; that is NOT the case for `std::log` et al.
	//
	// Ensure §5.5.8 Decimal toString format `(-)?#0.0#`: append `.0` for
	// integer-valued results so "4" becomes "4.0", matching Python's
	// `str(4.0) == "4.0"`.
	if (shortest_text.find('.') == std::string::npos &&
	    shortest_text.find('e') == std::string::npos &&
	    shortest_text.find('E') == std::string::npos) {
		shortest_text += ".0";
	}
	return shortest_text;
}

// Try to convert a JSON value to a Quantity if it looks like one (has value, code/unit fields)
static bool tryJsonToQuantity(const FPValue &v, double &out_value, std::string &out_unit) {
	if (v.type != FPValue::Type::JsonVal || !v.json_val || !yyjson_is_obj(v.json_val)) return false;
	yyjson_val *val_field = yyjson_obj_get(v.json_val, "value");
	if (!val_field) return false;
	if (yyjson_is_num(val_field)) {
		out_value = yyjson_get_num(val_field);
		if (std::isnan(out_value) || std::isinf(out_value)) return false;
	} else if (yyjson_is_str(val_field)) {
		try {
			std::string raw = yyjson_get_str(val_field);
			size_t pos = 0;
			out_value = std::stod(raw, &pos);
			if (pos != raw.size() || std::isnan(out_value) || std::isinf(out_value)) return false;
		}
		catch (const std::exception &) { return false; }
	} else return false;
	yyjson_val *code_field = yyjson_obj_get(v.json_val, "code");
	if (code_field && yyjson_is_str(code_field)) {
		out_unit = yyjson_get_str(code_field);
	} else {
		yyjson_val *unit_field = yyjson_obj_get(v.json_val, "unit");
		if (unit_field && yyjson_is_str(unit_field)) out_unit = yyjson_get_str(unit_field);
		else return false;
	}
	return true;
}

static bool isQuantityLike(const FPValue &v) {
	if (v.type == FPValue::Type::Quantity) return true;
	if (v.type != FPValue::Type::JsonVal || !v.json_val || !yyjson_is_obj(v.json_val)) return false;
	if (!v.fhir_type.empty() && fhirTypeIsA(v.fhir_type, "Quantity")) return true;
	return yyjson_obj_get(v.json_val, "value") &&
	       (yyjson_obj_get(v.json_val, "code") || yyjson_obj_get(v.json_val, "unit"));
}

static bool fpValueAsQuantity(const FPValue &v, FPValue &out) {
	if (v.type == FPValue::Type::Quantity) {
		out = v;
		return true;
	}
	if (!isQuantityLike(v)) return false;
	double value;
	std::string unit;
	if (!tryJsonToQuantity(v, value, unit)) return false;
	out = FPValue();
	out.type = FPValue::Type::Quantity;
	out.quantity_value = value;
	out.quantity_unit = unit;
	yyjson_val *value_field = yyjson_obj_get(v.json_val, "value");
	if (value_field && yyjson_is_str(value_field)) {
		out.source_text = yyjson_get_str(value_field);
	} else if (value_field && yyjson_is_num(value_field)) {
		char *json = yyjson_val_write(value_field, 0, nullptr);
		if (json) {
			out.source_text = json;
			free(json);
		}
	}
	return true;
}

static std::string canonicalJsonForRepeatKey(yyjson_val *val) {
	if (!val) return "null";
	if (yyjson_is_null(val)) return "null";
	if (yyjson_is_bool(val)) return yyjson_get_bool(val) ? "true" : "false";
	if (yyjson_is_num(val)) {
		std::ostringstream oss;
		oss << std::setprecision(17) << yyjson_get_num(val);
		return oss.str();
	}
	if (yyjson_is_str(val)) {
		return "\"" + escapeJsonString(yyjson_get_str(val)) + "\"";
	}
	if (yyjson_is_arr(val)) {
		std::string out = "[";
		size_t idx, max;
		yyjson_val *elem;
		bool first = true;
		yyjson_arr_foreach(val, idx, max, elem) {
			if (!first) out += ",";
			first = false;
			out += canonicalJsonForRepeatKey(elem);
		}
		out += "]";
		return out;
	}
	if (yyjson_is_obj(val)) {
		std::vector<std::pair<std::string, std::string>> entries;
		yyjson_obj_iter iter;
		yyjson_obj_iter_init(val, &iter);
		yyjson_val *key;
		while ((key = yyjson_obj_iter_next(&iter))) {
			const char *key_str = yyjson_get_str(key);
			if (!key_str) continue;
			yyjson_val *child = yyjson_obj_iter_get_val(key);
			entries.push_back(std::make_pair(std::string(key_str), canonicalJsonForRepeatKey(child)));
		}
		std::sort(entries.begin(), entries.end(),
		          [](const std::pair<std::string, std::string> &a,
		             const std::pair<std::string, std::string> &b) {
			          return a.first < b.first;
		          });
		std::string out = "{";
		for (size_t i = 0; i < entries.size(); i++) {
			if (i > 0) out += ",";
			out += "\"" + escapeJsonString(entries[i].first) + "\":" + entries[i].second;
		}
		out += "}";
		return out;
	}
	return "";
}

static std::string fpValueRepeatKey(const FPValue &v) {
	FPValue quantity;
	if (fpValueAsQuantity(v, quantity)) {
		std::string base_unit;
		double base_value = convertQuantityToBase(quantity.quantity_value, quantity.quantity_unit, base_unit);
		std::ostringstream oss;
		oss << std::setprecision(17);
		if (!base_unit.empty()) {
			oss << "quantity:" << base_unit << ":" << base_value;
		} else {
			oss << "quantity:" << quantity.quantity_unit << ":" << quantity.quantity_value;
		}
		return oss.str();
	}

	if (isNumericType(v)) {
		std::ostringstream oss;
		oss << std::setprecision(17) << getNumericValue(v);
		return "number:" + oss.str();
	}

	if (v.type == FPValue::Type::JsonVal && v.json_val) {
		if (yyjson_is_null(v.json_val)) return "json:null";
		if (yyjson_is_bool(v.json_val)) return std::string("boolean:") + (yyjson_get_bool(v.json_val) ? "true" : "false");
		if (yyjson_is_num(v.json_val)) {
			std::ostringstream oss;
			oss << std::setprecision(17) << yyjson_get_num(v.json_val);
			return "number:" + oss.str();
		}
		if (yyjson_is_str(v.json_val)) return std::string("string:") + yyjson_get_str(v.json_val);
		if (yyjson_is_obj(v.json_val) || yyjson_is_arr(v.json_val)) {
			return std::string("json:") + canonicalJsonForRepeatKey(v.json_val);
		}
	}

	if (isDateTimeType(v)) {
		return std::string("temporal:") + fpValueToString(v);
	}
	if (v.type == FPValue::Type::Boolean) {
		return std::string("boolean:") + (v.bool_val ? "true" : "false");
	}
	return std::string("value:") + fpValueToString(v);
}

// FHIR field name to primitive type mapping for common fields
static const char* fhirFieldType(const std::string &field_name) {
	// code fields
	if (field_name == "gender" || field_name == "status" || field_name == "use" ||
	    field_name == "type" || field_name == "intent" || field_name == "priority" ||
	    field_name == "language" || field_name == "mode" || field_name == "code" ||
	    field_name == "comparator" || field_name == "direction" || field_name == "linkId" ||
	    field_name == "contentType" || field_name == "subjectType")
		return "code";
	// uri fields
	// FP-20 HISTORIAN QA-001 (2026-08-18): Meta.profile is `canonical`, not
	// `uri` (R4 canonical is a uri subtype; the `hierarchy` map carries
	// canonical -> uri), and Meta.source is `uri`. Keep in lockstep with the
	// `.profile`/`.source` suffix entries in
	// fhir4ds/fhirpath/models/r4/fhir_path_to_type.json.
	if (field_name == "url" || field_name == "system" || field_name == "reference" ||
	    field_name == "source" || field_name == "instantiatesUri" || field_name == "implicitRules")
		return "uri";
	// canonical fields
	if (field_name == "profile")
		return "canonical";
	// id fields
	if (field_name == "id" || field_name == "versionId")
		return "id";
	// string fields
	if (field_name == "display" || field_name == "family" || field_name == "text" ||
	    field_name == "description" || field_name == "comment" || field_name == "version" ||
	    field_name == "name" || field_name == "title" || field_name == "publisher" ||
	    field_name == "city" || field_name == "state" || field_name == "country" ||
	    field_name == "district" || field_name == "postalCode")
		return "string";
	// boolean fields
	if (field_name == "active" || field_name == "experimental" || field_name == "abstract" ||
	    field_name == "required" || field_name == "repeats" || field_name == "readOnly" ||
	    field_name == "immutable" || field_name == "deceasedBoolean" ||
	    field_name == "multipleBirthBoolean")
		return "boolean";
	// dateTime fields
	// FP-02 EXPLORER QA-002 (2026-08-16): `issued` is FHIR R4 `instant`
	// (Observation.issued, DiagnosticReport.issued), NOT dateTime — instant
	// and dateTime are sibling primitives, so `issued is dateTime` must be
	// false and `issued is instant` true. `authoredOn` is R4 dateTime
	// (MedicationRequest/Task/ServiceRequest/...).
	if (field_name == "created" || field_name == "authored" || field_name == "authoredOn" ||
	    field_name == "date")
		return "dateTime";
	// instant fields
	// FP-15 EXPLORER QA-002/QA-003 (2026-08-18): AuditEvent/Provenance.recorded
	// and Meta.lastUpdated are R4 `instant` (sibling of dateTime), so
	// `recorded is FHIR.instant` / `meta.lastUpdated is FHIR.instant` are true
	// and `lastUpdated is dateTime` is false.
	if (field_name == "issued" || field_name == "recorded" || field_name == "lastUpdated")
		return "instant";
	// date fields
	if (field_name == "birthDate")
		return "date";
	return nullptr; // unknown
}

// Structural complex-type inference for JSON objects reached through
// unmodelled fields (no choice-type resolution, no field metadata).
// Mirrors the Python fallback's value-based inference in
// fhir4ds/fhirpath/engine/nodes.py TypeInfo.create_by_value_in_namespace
// so `is`/`as`/`ofType`/`type()` agree across engines
// (FHIRPath §5.2.4, §6.3.1, §6.3.3; FP-04 SKEPTIC QA-001, 2026-08-17).
static const char* structuralFHIRComplexType(yyjson_val *obj, const std::string &field_name) {
	bool has_coding = yyjson_obj_get(obj, "coding") != nullptr;
	bool has_system = yyjson_obj_get(obj, "system") != nullptr;
	bool has_code = yyjson_obj_get(obj, "code") != nullptr;
	bool has_value = yyjson_obj_get(obj, "value") != nullptr;
	bool has_unit = yyjson_obj_get(obj, "unit") != nullptr;
	bool has_low = yyjson_obj_get(obj, "low") != nullptr;
	bool has_high = yyjson_obj_get(obj, "high") != nullptr;
	bool has_start = yyjson_obj_get(obj, "start") != nullptr;
	bool has_end = yyjson_obj_get(obj, "end") != nullptr;
	if (has_coding) return "CodeableConcept";
	if (has_system && has_code && !has_value) return "Coding";
	if (has_value && (has_unit || has_code)) return "Quantity";
	if (yyjson_obj_get(obj, "reference")) return "Reference";
	if (yyjson_obj_get(obj, "contentType")) return "Attachment";
	if (has_low || has_high) return "Range";
	if (has_start || has_end) return "Period";
	// Known FHIR backbone-element fields keep BackboneElement, matching the
	// Python fallback's path metadata (models/r4/fhir_path_to_type.json
	// full-path entries such as Patient.contact -> Patient.contact). The
	// previous blanket default for ANY field name diverged from the fallback.
	// FP-12 EXPLORER QA-002 (2026-08-17): extension-array elements are
	// FHIR.Extension regardless of their internal value fields, matching the
	// Python fallback (navigation special-cases childPath "Extension").
	if (field_name == "extension" || field_name == "modifierExtension") return "Extension";
	if (field_name == "communication" || field_name == "component" || field_name == "compose" ||
	    field_name == "contact" || field_name == "expansion" || field_name == "item" ||
	    field_name == "link") {
		return "BackboneElement";
	}
	return nullptr;
}

// BEGIN GENERATED FHIR R4 ELEMENT-NAME TYPES
// Two tables rendered from fhir4ds/fhirpath/models/r4/path2Type.json (the
// same model the Python fallback reads), so the native engine names a
// complex element from the model instead of from its JSON shape alone.
//   kFhirElementNameTypes  `element:Type,Type;...`  the complex types the
//                          model gives an element of that name, over every
//                          R4 path (`category` -> CodeableConcept | Coding)
//   kFhirTypeChildren      `Type:child,child;...`   the element names of
//                          each datatype (`Coding` -> code, display, ...)
// v0.0.33 QA-D01-003: the shape-only heuristic answered `object` for a
// CodeableConcept that carries just `text` (`Observation.category` is a
// CodeableConcept with or without `coding`). Never hand-edit these tables.
static const char *kFhirElementNameTypes =
	"abatementAge:Age;abatementPeriod:Period;abatementRange:Range;abnormalCodedValueSet:Reference;about:Reference;accessionIdentifier:Identifier;account:Reference;achievementStatus:CodeableConcept;action:CodeableConcept;activity:CodeableConcept;actor:Reference;additionalCharacteristic:CodeableConcept;additionalClassification:CodeableConcept;additionalIdentifier:Identifier;additionalInstruction:CodeableConcept;additionalMonitoringIndicator:CodeableConcept;additive:Reference;additiveCodeableConcept:CodeableConcept;additiveReference:Reference;additiveType:CodeableConcept;address:Address;addresses:CodeableConcept,Reference;adjustment:Money;adjustmentReason:CodeableConcept;administeredBy:Reference;administrableDoseForm:CodeableConcept;admitSource:CodeableConcept;age:Range;ageAge:Age;ageCodeableConcept:CodeableConcept;ageRange:Range;allergyIntolerance:Reference;allowedCodeableConcept:CodeableConcept;allowedMoney:Money;alternateMaterial:CodeableConcept;amount:Money,Quantity,Ratio,SubstanceAmount;amountQuantity:Quantity;amountRange:Range;amountRatio:Ratio;amountRatioLowLimit:Ratio;amountType:CodeableConcept;answerCoding:Coding;answerQuantity:Quantity;answerReference:Reference;applicability:CodeableConcept;applies:Period;appliesTo:CodeableConcept;appointment:Reference;appointmentType:CodeableConcept;areaUnderCurve:Quantity;asNeededCodeableConcept:CodeableConcept;asserter:Reference;assessment:CodeableConcept,Reference;assessor:Reference;assigner:Reference;associatedMedication:Reference;attachedDocument:Reference;attachment:Attachment;attestationSignature:Signature;authenticator:Reference;author:ContactDetail,Reference;authorReference:Reference;authorType:CodeableConcept;authorisationReferenceNumber:Identifier;authority:CodeableConcept,Reference;authorizationSupporting:CodeableConcept;authorizingPrescription:Reference;baseFormulaType:CodeableConcept;basedOn:Reference;basis:Reference;beneficiary:Reference;benefitPeriod:Period;billablePeriod:Period;bodySite:CodeableConcept,Coding;bodysite:CodeableConcept;bornPeriod:Period;boundsDuration:Duration;boundsPeriod:Period;boundsRange:Range;businessStatus:CodeableConcept;cTerminalModificationId:Identifier;caloricDensity:Quantity;canPushUpdates:CodeableConcept;cancelationReason:CodeableConcept;candidate:Reference;cap:CodeableConcept;capacity:Quantity;careManager:Reference;careTeam:Reference;category:CodeableConcept,Coding;characteristic:CodeableConcept;characteristicCodeableConcept:CodeableConcept;characteristicQuantity:Quantity;chargeItemCodeableConcept:CodeableConcept;chargeItemReference:Reference;chromosome:CodeableConcept;claim:Reference;claimResponse:Reference;class:CodeableConcept,Coding;classification:CodeableConcept,Coding;clinicalStatus:CodeableConcept;clinicalTrial:Reference;code:CodeableConcept,Coding;codeCodeableConcept:CodeableConcept;codeReference:Reference;coding:Coding;collectedPeriod:Period;collection:CodeableConcept;collector:Reference;combinedPharmaceuticalDoseForm:CodeableConcept;communication:CodeableConcept;communicationMethod:CodeableConcept;communicationRequest:Reference;comorbidity:CodeableConcept;complication:CodeableConcept;complicationDetail:Reference;component:Identifier;compositeScoring:CodeableConcept;concentration:Ratio;concentrationLowLimit:Ratio;conclusionCode:CodeableConcept;condition:CodeableConcept,Expression,Reference;confidentiality:CodeableConcept;confidentialityIndicator:CodeableConcept;connectionType:Coding;consent:Reference;contact:ContactDetail,ContactPoint,Reference;content:Attachment,Reference;contentAttachment:Attachment;contentDerivative:CodeableConcept;contentReference:Reference;context:CodeableConcept,Reference;contract:Reference;contraindicatedVaccineCode:CodeableConcept;contraindication:Reference;contributor:Reference;control:Coding;copolymerConnectivity:CodeableConcept;cost:Money;costCenter:Reference;country:CodeableConcept;countryOfOrigin:CodeableConcept;courseOfTherapyType:CodeableConcept;coverage:Reference;coverageArea:Reference;createdPeriod:Period;criteria:Expression;criticalCodedValueSet:Reference;crossReference:Identifier;custodian:Reference;customaryUnit:CodeableConcept;dailyAmount:Quantity;data:DataRequirement;dataAbsentReason:CodeableConcept;dataExclusivityPeriod:Period;dataPeriod:Period;dataRequirement:DataRequirement;datePeriod:Period;dateRange:Period;daysSupply:Quantity;deceasedAge:Age;deceasedRange:Range;decision:CodeableConcept;decisionMode:CodeableConcept;defaultValueAddress:Address;defaultValueAge:Age;defaultValueAnnotation:Annotation;defaultValueAttachment:Attachment;defaultValueCodeableConcept:CodeableConcept;defaultValueCoding:Coding;defaultValueContactDetail:ContactDetail;defaultValueContactPoint:ContactPoint;defaultValueContributor:Contributor;defaultValueCount:Count;defaultValueDataRequirement:DataRequirement;defaultValueDistance:Distance;defaultValueDosage:Dosage;defaultValueDuration:Duration;defaultValueExpression:Expression;defaultValueHumanName:HumanName;defaultValueIdentifier:Identifier;defaultValueMeta:Meta;defaultValueMoney:Money;defaultValueParameterDefinition:ParameterDefinition;defaultValuePeriod:Period;defaultValueQuantity:Quantity;defaultValueRange:Range;defaultValueRatio:Ratio;defaultValueReference:Reference;defaultValueRelatedArtifact:RelatedArtifact;defaultValueSampledData:SampledData;defaultValueSignature:Signature;defaultValueTiming:Timing;defaultValueTriggerDefinition:TriggerDefinition;defaultValueUsageContext:UsageContext;definingSubstanceCodeableConcept:CodeableConcept;definingSubstanceReference:Reference;definition:Reference;definitionCodeableConcept:CodeableConcept;definitionDataRequirement:DataRequirement;definitionExpression:Expression;definitionReference:Reference;definitionTriggerDefinition:TriggerDefinition;degree:CodeableConcept;deliverFrom:Reference;deliverTo:Reference;denominator:Quantity;depth:Quantity;derivedFrom:Reference;description:CodeableConcept;destination:Reference;detail:Reference;detailCodeableConcept:CodeableConcept;detailQuantity:Quantity;detailRange:Range;detailRatio:Ratio;details:CodeableConcept,Reference;detectedIssue:Reference;developmentStage:CodeableConcept;device:Reference;diagnosisCodeableConcept:CodeableConcept;diagnosisReference:Reference;dietPreference:CodeableConcept;dischargeDisposition:CodeableConcept;disease:CodeableConcept;diseaseStatus:CodeableConcept;diseaseSymptomProcedure:CodeableConcept;dispenseInterval:Duration;document:Attachment;documentation:RelatedArtifact;domain:CodeableConcept,Coding,Reference;dosage:Dosage;dosageInstruction:Dosage;dose:Quantity;doseForm:CodeableConcept;doseQuantity:Quantity;doseRange:Range;doseStatus:CodeableConcept;doseStatusReason:CodeableConcept;due:Duration;dueDuration:Duration;duration:Duration,Period,Quantity;during:Period;editor:ContactDetail;effect:CodeableConcept;effectivePeriod:Period;effectiveTiming:Timing;element:ElementDefinition,Identifier;emptyReason:CodeableConcept;encounter:Reference;endorser:ContactDetail;endpoint:Reference;enrollment:Reference;enterer:Reference;entity:Reference;entityCodeableConcept:CodeableConcept;entityReference:Reference;entry:Reference;episodeOfCare:Reference;evaluatedResource:Reference;evaluationMessage:Reference;event:CodeableConcept;eventCoding:Coding;eventHistory:Reference;excludeFoodModifier:CodeableConcept;executionPeriod:Period;expectedSupplyDuration:Duration;expirationType:CodeableConcept;exposure:Reference;exposureAlternative:Reference;exposureBackground:Reference;exposureRoute:CodeableConcept;exposureVariant:Reference;expressedBy:Reference;expression:Expression;extension:Extension;externalDiameter:Quantity;facility:Reference;facilityType:CodeableConcept;failureAction:CodeableConcept;family:CodeableConcept;fastingStatusCodeableConcept:CodeableConcept;fastingStatusDuration:Duration;firstDose:Quantity;fivePrime:CodeableConcept;fixedAddress:Address;fixedAge:Age;fixedAnnotation:Annotation;fixedAttachment:Attachment;fixedCodeableConcept:CodeableConcept;fixedCoding:Coding;fixedContactDetail:ContactDetail;fixedContactPoint:ContactPoint;fixedContributor:Contributor;fixedCount:Count;fixedDataRequirement:DataRequirement;fixedDistance:Distance;fixedDosage:Dosage;fixedDuration:Duration;fixedExpression:Expression;fixedHumanName:HumanName;fixedIdentifier:Identifier;fixedMeta:Meta;fixedMoney:Money;fixedParameterDefinition:ParameterDefinition;fixedPeriod:Period;fixedQuantity:Quantity;fixedRange:Range;fixedRatio:Ratio;fixedReference:Reference;fixedRelatedArtifact:RelatedArtifact;fixedSampledData:SampledData;fixedSignature:Signature;fixedTiming:Timing;fixedTriggerDefinition:TriggerDefinition;fixedUsageContext:UsageContext;flag:CodeableConcept;fluidConsistencyType:CodeableConcept;focus:CodeableConcept,Reference;followUp:CodeableConcept;foodPreferenceModifier:CodeableConcept;foodType:CodeableConcept;for:Reference;forecastReason:CodeableConcept;forecastStatus:CodeableConcept;form:Attachment,CodeableConcept;formCode:CodeableConcept;format:Coding;frequency:Timing;frequencyOfOccurrence:CodeableConcept;function:CodeableConcept;fundingSource:CodeableConcept;fundsReserve:CodeableConcept;fundsReserveRequested:CodeableConcept;gender:CodeableConcept;gene:CodeableConcept;geneSequenceOrigin:CodeableConcept;generalPractitioner:Reference;genus:CodeableConcept;geometry:CodeableConcept;gestationalAge:Range;goal:Reference;group:CodeableConcept;groupIdentifier:Identifier;halfLife:Quantity;halfLifePeriod:Duration;hasMember:Reference;healthcareService:Reference;height:Quantity;high:Quantity;highLimit:Quantity;holder:Reference;hybridType:CodeableConcept;identifiedPeriod:Period;identifier:Identifier;image:Attachment;imagingStudy:Reference;immediatePackaging:Identifier;immunizationEvent:Reference;implicated:Reference;improvementNotation:CodeableConcept;inResponseTo:Reference;incidence:CodeableConcept;indicationCodeableConcept:CodeableConcept;indicationReference:Reference;individual:Reference;information:Reference;informationSource:Reference;ingredient:Reference;input:DataRequirement;instance:Reference;instantiatesCanonical:Reference;insurance:Reference;insurer:Reference;intendedEffect:CodeableConcept;intendedRoute:CodeableConcept;intendedUse:CodeableConcept;intent:CodeableConcept;interaction:CodeableConcept;interpretation:CodeableConcept;interpreter:Reference;intraspecificType:CodeableConcept;issuer:Reference;item:Reference;itemCodeableConcept:CodeableConcept;itemReference:Reference;jurisdiction:CodeableConcept;keyword:CodeableConcept,Coding;kingdom:CodeableConcept;language:CodeableConcept;languageCode:CodeableConcept;laterality:Coding;legalBasis:CodeableConcept;legalState:CodeableConcept;legalStatusOfSupply:CodeableConcept;legallyBindingAttachment:Attachment;legallyBindingReference:Reference;length:Duration;lethalDose50:Quantity;lifecycle:Coding;link:Reference;location:CodeableConcept,Reference;locationAddress:Address;locationCode:CodeableConcept;locationCodeableConcept:CodeableConcept;locationQualifier:CodeableConcept;locationReference:Reference;low:Quantity;lowLimit:Quantity;management:CodeableConcept;managingEntity:Reference;managingOrganization:Reference;manifestation:CodeableConcept;manipulated:Reference;manufacturedDoseForm:CodeableConcept;manufacturedItem:Reference;manufacturer:Reference;manufacturerReference:Reference;maritalStatus:CodeableConcept;marketingAuthorization:Reference;marketingStatus:MarketingStatus;masterFile:Reference;masterIdentifier:Identifier;material:CodeableConcept;materialType:CodeableConcept;maxDosePerAdministration:Quantity;maxDosePerDay:Quantity;maxDosePerLifetime:Quantity;maxDosePerPeriod:Ratio;maxDosePerTreatmentPeriod:Ratio;maxDuration:Duration;maxSingleDose:Quantity;maxTreatmentPeriod:Duration;maxValueQuantity:Quantity;maxVolumeToDeliver:Quantity;measure:CodeableConcept;measureScore:Quantity;measurementPeriod:Timing;media:Coding;medicationCodeableConcept:CodeableConcept;medicationReference:Reference;medium:CodeableConcept;member:Reference;meta:Meta;method:CodeableConcept;minValueQuantity:Quantity;minimumVolumeQuantity:Quantity;modality:CodeableConcept,Coding;modifier:CodeableConcept;modifierExtension:Extension;moduleCodeableConcept:CodeableConcept;morphology:CodeableConcept;nTerminalModificationId:Identifier;name:CodeableConcept,HumanName;nameReference:Reference;need:CodeableConcept;net:Money;network:CodeableConcept,Reference;nominalVolume:Quantity;normalCodedValueSet:Reference;note:Annotation;nucleicAcid:Reference;numerator:Quantity;observationRequirement:Reference;observationResultRequirement:Reference;observer:Reference;occurredPeriod:Period;occurrencePeriod:Period;occurrenceTiming:Timing;offsetDuration:Duration;offsetRange:Range;oligoNucleotideType:CodeableConcept;onAdmission:CodeableConcept;onBehalfOf:Reference;onsetAge:Age;onsetPeriod:Period;onsetRange:Range;operationType:CodeableConcept;operationalStatus:Coding;operator:Reference;opticalActivity:CodeableConcept;order:CodeableConcept;orderDetail:CodeableConcept;orderedBy:CodeableConcept;orderer:Reference;organism:CodeableConcept;organismId:Identifier;organismType:CodeableConcept;organization:Reference;orientationOfPolymerisation:CodeableConcept;origin:Quantity,Reference;originalPrescription:Reference;other:Reference;otherCharacteristics:CodeableConcept;outcome:CodeableConcept,Reference;outcomeCode:CodeableConcept;outcomeCodeableConcept:CodeableConcept;outcomeReference:Reference;outerPackaging:Identifier;output:DataRequirement;outputParameters:Reference;ownedBy:Reference;owner:Reference;packageCode:CodeableConcept;packagedMedicinalProduct:Reference;paediatricUseIndicator:CodeableConcept;parameter:ParameterDefinition;parent:Reference;parentDevice:Reference;parentSubstanceId:Identifier;part:CodeableConcept;partLocation:CodeableConcept;partOf:Reference;participant:Reference;participantEffectiveDuration:Duration;participantEffectivePeriod:Period;participantEffectiveTimeFromStart:Duration;participantEffectiveTiming:Timing;participantType:CodeableConcept;participatingOrganization:Reference;party:Reference;patient:Reference;patientPreparation:CodeableConcept;patternAddress:Address;patternAge:Age;patternAnnotation:Annotation;patternAttachment:Attachment;patternCodeableConcept:CodeableConcept;patternCoding:Coding;patternContactDetail:ContactDetail;patternContactPoint:ContactPoint;patternContributor:Contributor;patternCount:Count;patternDataRequirement:DataRequirement;patternDistance:Distance;patternDosage:Dosage;patternDuration:Duration;patternExpression:Expression;patternHumanName:HumanName;patternIdentifier:Identifier;patternMeta:Meta;patternMoney:Money;patternParameterDefinition:ParameterDefinition;patternPeriod:Period;patternQuantity:Quantity;patternRange:Range;patternRatio:Ratio;patternReference:Reference;patternRelatedArtifact:RelatedArtifact;patternSampledData:SampledData;patternSignature:Signature;patternTiming:Timing;patternTriggerDefinition:TriggerDefinition;patternUsageContext:UsageContext;payee:Reference;payeeType:CodeableConcept;payloadType:CodeableConcept;payment:Reference;paymentAmount:Money;paymentIdentifier:Identifier;paymentIssuer:Reference;paymentStatus:CodeableConcept;payor:Reference;performedAge:Age;performedPeriod:Period;performedRange:Range;performer:Reference;performerRole:CodeableConcept;performerType:CodeableConcept;performingOrganization:Reference;period:Duration,Period,Quantity;periodType:CodeableConcept;pharmaceuticalProduct:Reference;phase:CodeableConcept;photo:Attachment;phylum:CodeableConcept;physicalCharacteristics:ProdCharacteristic;physicalType:CodeableConcept;physiologicalCondition:CodeableConcept;planningHorizon:Period;pointer:Reference;policyHolder:Reference;policyRule:CodeableConcept;polymer:Reference;population:Population,Reference;practiceSetting:CodeableConcept;practitioner:Reference;preAdmissionIdentifier:Identifier;preAuthPeriod:Period;preAuthRefPeriod:Period;predecessor:Identifier;prescriber:Reference;prescription:Reference;presentation:Ratio;presentationLowLimit:Ratio;presentedForm:Attachment;previous:Reference;priceOverride:Money;primaryPurposeType:CodeableConcept;principalInvestigator:Reference;priorPrescription:Reference;priorRequest:Reference;priority:CodeableConcept;probabilityRange:Range;problem:Reference;procedure:CodeableConcept;procedureCode:CodeableConcept;procedureCodeableConcept:CodeableConcept;procedureReference:Reference;product:CodeableConcept;productClassification:CodeableConcept;productCode:CodeableConcept;productCodeableConcept:CodeableConcept;productOrService:CodeableConcept;productReference:Reference;productType:CodeableConcept;profile:Coding,Reference;prognosisCodeableConcept:CodeableConcept;prognosisReference:Reference;program:CodeableConcept;programCode:CodeableConcept;programEligibility:CodeableConcept;progress:Annotation;protein:Reference;protocol:Coding,Reference;providedBy:Reference;provider:Reference;proxySignature:Signature;publisher:Reference;purpose:CodeableConcept,Coding;purposeOfEvent:CodeableConcept;purposeOfUse:CodeableConcept;pushTypeAvailable:CodeableConcept;qualification:CodeableConcept;qualifiers:CodeableConcept;qualitativeRisk:CodeableConcept;quantity:Quantity,Ratio;quantityQuantity:Quantity;quantityRange:Range;quantityRatio:Ratio;race:CodeableConcept;range:Range;rateQuantity:Quantity;rateRange:Range;rateRatio:Ratio;rating:CodeableConcept;ratioType:CodeableConcept;reAdmission:CodeableConcept;reason:CodeableConcept,Coding;reasonCode:CodeableConcept;reasonReference:Reference;reasonStopped:CodeableConcept;receiver:Reference;recipient:Reference;recorder:Reference;ref:Reference;reference:Identifier,Reference;referenceDocument:Reference;referenceInformation:Reference;referenceSeqId:CodeableConcept;referenceSeqPointer:Reference;referencedItem:Reference;referral:Reference;referralMethod:CodeableConcept;referralRequest:Reference;referrer:Reference;regulator:Reference;regulatoryAuthority:Reference;rejectionCriterion:CodeableConcept;related:Reference;relatedArtifact:RelatedArtifact;relationship:CodeableConcept,Coding;relevantHistory:Reference;repeatUnitAmountType:CodeableConcept;replaces:Reference;report:Reference;reportOrigin:CodeableConcept;reportedReference:Reference;reporter:Reference;request:Reference;requestIdentifier:Identifier;requestProvider:Reference;requestedPeriod:Period;requester:Reference;requestingOrganization:Reference;requestor:Reference;requisition:Identifier;resource:Reference;response:Reference;responsible:Reference;responsibleParty:Reference;result:Reference;resultingCondition:Reference;resultsInterpreter:Reference;retentionTime:Duration;revenue:CodeableConcept;reviewer:ContactDetail;riskEvidenceSynthesis:Reference;role:CodeableConcept,Coding;route:CodeableConcept;routeofAdministration:CodeableConcept;safety:CodeableConcept;schedule:CodeableConcept,Reference,Timing;scheduledPeriod:Period;scheduledTiming:Timing;scope:CodeableConcept;score:Quantity;scoring:CodeableConcept;security:Coding;securityContext:Reference;securityLabel:CodeableConcept,Coding;sender:Reference;sequenceAttachment:Attachment;sequenceType:CodeableConcept;seriousness:CodeableConcept;service:CodeableConcept,Reference;serviceCategory:CodeableConcept;servicePeriod:Period;serviceProvider:Reference;serviceProvisionCode:CodeableConcept;serviceType:CodeableConcept;servicedPeriod:Period;severity:CodeableConcept;sex:CodeableConcept;shelfLifeStorage:ProductShelfLife;signature:Signature;site:CodeableConcept,Reference;slot:Reference;sopClass:Coding;source:Reference;sourceAttachment:Attachment;sourceMaterial:Reference;sourceMaterialClass:CodeableConcept;sourceMaterialState:CodeableConcept;sourceMaterialType:CodeableConcept;sourcePatientInfo:Reference;sourceReference:Reference;sourceSignature:Signature;specialArrangement:CodeableConcept;specialCourtesy:CodeableConcept;specialPrecautionsForStorage:CodeableConcept;specialty:CodeableConcept;species:CodeableConcept;specimen:Reference;specimenQuantity:Quantity;specimenRequirement:Reference;sponsor:Reference;standardSequence:CodeableConcept;start:CodeableConcept;startCodeableConcept:CodeableConcept;status:CodeableConcept;statusReason:CodeableConcept;statusReasonCodeableConcept:CodeableConcept;statusReasonReference:Reference;stereochemistry:CodeableConcept;strength:Ratio;strengthLowLimit:Ratio;study:Reference;studyEffectiveDuration:Duration;studyEffectivePeriod:Period;studyEffectiveTimeFromStart:Duration;studyEffectiveTiming:Timing;studyType:CodeableConcept;subSite:CodeableConcept;subType:CodeableConcept;subject:Reference;subjectCodeableConcept:CodeableConcept;subjectMedicalHistory:Reference;subjectReference:Reference;subjectResults:Reference;submitter:Reference;subpotentReason:CodeableConcept;subscriber:Reference;substance:CodeableConcept;substanceCodeableConcept:CodeableConcept;substanceReference:Reference;substitution:CodeableConcept;subtype:CodeableConcept,Coding;summary:CodeableConcept;supplier:Reference;supportingImmunization:Reference;supportingInfo:Reference;supportingInformation:Reference;supportingPatientInformation:Reference;symptomConditionEffect:CodeableConcept;synthesisType:CodeableConcept;systemType:CodeableConcept;tag:Coding;target:Identifier,Reference;targetDisease:CodeableConcept;targetIdentifier:Identifier;targetReference:Reference;team:Reference;telecom:ContactPoint;temperatureQualifier:CodeableConcept;temperatureRange:Range;term:CodeableConcept;testScript:Reference;text:Narrative;therapeuticIndication:Reference;therapyRelationshipType:CodeableConcept;threePrime:CodeableConcept;timeFromStart:Duration;timePeriod:Period;timing:Timing;timingAge:Age;timingDuration:Duration;timingPeriod:Period;timingRange:Range;timingReference:Reference;timingTiming:Timing;tissue:CodeableConcept;topic:CodeableConcept,Reference;topicCodeableConcept:CodeableConcept;topicReference:Reference;total:Money;totalGross:Money;totalNet:Money;trigger:TriggerDefinition;type:CodeableConcept,Coding;typeCollected:CodeableConcept;typeReference:Reference;udi:Reference;undesirableEffect:Reference;unit:CodeableConcept;unitOfMeasure:CodeableConcept;unitOfPresentation:CodeableConcept;unitPrice:Money;usage:CodeableConcept;usageContext:UsageContext;use:CodeableConcept,Coding;useContext:UsageContext;usePeriod:Period;usedCode:CodeableConcept;usedMoney:Money;usedReference:Reference;vaccineCode:CodeableConcept;validCodedValueSet:Reference;validationProcess:CodeableConcept;validationStatus:CodeableConcept;validationType:CodeableConcept;validityPeriod:Period;value:CodeableConcept,Quantity;valueAddress:Address;valueAge:Age;valueAnnotation:Annotation;valueAttachment:Attachment;valueCode:CodeableConcept;valueCodeableConcept:CodeableConcept;valueCoding:Coding;valueContactDetail:ContactDetail;valueContactPoint:ContactPoint;valueContributor:Contributor;valueCount:Count;valueDataRequirement:DataRequirement;valueDistance:Distance;valueDosage:Dosage;valueDuration:Duration;valueExpression:Expression;valueHumanName:HumanName;valueIdentifier:Identifier;valueMeta:Meta;valueMoney:Money;valueParameterDefinition:ParameterDefinition;valuePeriod:Period;valueQuantity:Quantity;valueRange:Range;valueRatio:Ratio;valueReference:Reference;valueRelatedArtifact:RelatedArtifact;valueSampledData:SampledData;valueSignature:Signature;valueTiming:Timing;valueTriggerDefinition:TriggerDefinition;valueUsageContext:UsageContext;variantPointer:Reference;variantState:CodeableConcept;variantType:CodeableConcept;verificationStatus:CodeableConcept;verifiedWith:Reference;view:CodeableConcept;weight:Quantity;what:Reference;whenPeriod:Period;whenRange:Range;who:Reference;width:Quantity";
static const char *kFhirTypeChildren =
	"Address:city,country,district,extension,id,line,period,postalCode,state,text,type,use;Age:code,comparator,extension,id,system,unit,value;Annotation:authorReference,authorString,extension,id,text,time;Attachment:contentType,creation,data,extension,hash,id,language,size,title,url;BackboneElement:extension,id,modifierExtension;CodeableConcept:coding,extension,id,text;Coding:code,display,extension,id,system,userSelected,version;ContactDetail:extension,id,name,telecom;ContactPoint:extension,id,period,rank,system,use,value;Contributor:contact,extension,id,name,type;Count:code,comparator,extension,id,system,unit,value;DataRequirement:extension,id,limit,mustSupport,profile,subjectCodeableConcept,subjectReference,type;Distance:code,comparator,extension,id,system,unit,value;Dosage:additionalInstruction,asNeededBoolean,asNeededCodeableConcept,extension,id,maxDosePerAdministration,maxDosePerLifetime,maxDosePerPeriod,method,modifierExtension,patientInstruction,route,sequence,site,text,timing;Duration:code,comparator,extension,id,system,unit,value;Element:extension,id;ElementDefinition:alias,code,comment,condition,contentReference,defaultValueAddress,defaultValueAge,defaultValueAnnotation,defaultValueAttachment,defaultValueBase64Binary,defaultValueBoolean,defaultValueCanonical,defaultValueCode,defaultValueCodeableConcept,defaultValueCoding,defaultValueContactDetail,defaultValueContactPoint,defaultValueContributor,defaultValueCount,defaultValueDataRequirement,defaultValueDate,defaultValueDateTime,defaultValueDecimal,defaultValueDistance,defaultValueDosage,defaultValueDuration,defaultValueExpression,defaultValueHumanName,defaultValueId,defaultValueIdentifier,defaultValueInstant,defaultValueInteger,defaultValueMarkdown,defaultValueMeta,defaultValueMoney,defaultValueOid,defaultValueParameterDefinition,defaultValuePeriod,defaultValuePositiveInt,defaultValueQuantity,defaultValueRange,defaultValueRatio,defaultValueReference,defaultValueRelatedArtifact,defaultValueSampledData,defaultValueSignature,defaultValueString,defaultValueTime,defaultValueTiming,defaultValueTriggerDefinition,defaultValueUnsignedInt,defaultValueUri,defaultValueUrl,defaultValueUsageContext,defaultValueUuid,definition,extension,fixedAddress,fixedAge,fixedAnnotation,fixedAttachment,fixedBase64Binary,fixedBoolean,fixedCanonical,fixedCode,fixedCodeableConcept,fixedCoding,fixedContactDetail,fixedContactPoint,fixedContributor,fixedCount,fixedDataRequirement,fixedDate,fixedDateTime,fixedDecimal,fixedDistance,fixedDosage,fixedDuration,fixedExpression,fixedHumanName,fixedId,fixedIdentifier,fixedInstant,fixedInteger,fixedMarkdown,fixedMeta,fixedMoney,fixedOid,fixedParameterDefinition,fixedPeriod,fixedPositiveInt,fixedQuantity,fixedRange,fixedRatio,fixedReference,fixedRelatedArtifact,fixedSampledData,fixedSignature,fixedString,fixedTime,fixedTiming,fixedTriggerDefinition,fixedUnsignedInt,fixedUri,fixedUrl,fixedUsageContext,fixedUuid,id,isModifier,isModifierReason,isSummary,label,max,maxLength,maxValueDate,maxValueDateTime,maxValueDecimal,maxValueInstant,maxValueInteger,maxValuePositiveInt,maxValueQuantity,maxValueTime,maxValueUnsignedInt,meaningWhenMissing,min,minValueDate,minValueDateTime,minValueDecimal,minValueInstant,minValueInteger,minValuePositiveInt,minValueQuantity,minValueTime,minValueUnsignedInt,modifierExtension,mustSupport,orderMeaning,path,patternAddress,patternAge,patternAnnotation,patternAttachment,patternBase64Binary,patternBoolean,patternCanonical,patternCode,patternCodeableConcept,patternCoding,patternContactDetail,patternContactPoint,patternContributor,patternCount,patternDataRequirement,patternDate,patternDateTime,patternDecimal,patternDistance,patternDosage,patternDuration,patternExpression,patternHumanName,patternId,patternIdentifier,patternInstant,patternInteger,patternMarkdown,patternMeta,patternMoney,patternOid,patternParameterDefinition,patternPeriod,patternPositiveInt,patternQuantity,patternRange,patternRatio,patternReference,patternRelatedArtifact,patternSampledData,patternSignature,patternString,patternTime,patternTiming,patternTriggerDefinition,patternUnsignedInt,patternUri,patternUrl,patternUsageContext,patternUuid,representation,requirements,short,sliceIsConstraining,sliceName;Expression:description,expression,extension,id,language,name,reference;Extension:extension,id,url,valueAddress,valueAge,valueAnnotation,valueAttachment,valueBase64Binary,valueBoolean,valueCanonical,valueCode,valueCodeableConcept,valueCoding,valueContactDetail,valueContactPoint,valueContributor,valueCount,valueDataRequirement,valueDate,valueDateTime,valueDecimal,valueDistance,valueDosage,valueDuration,valueExpression,valueHumanName,valueId,valueIdentifier,valueInstant,valueInteger,valueMarkdown,valueMeta,valueMoney,valueOid,valueParameterDefinition,valuePeriod,valuePositiveInt,valueQuantity,valueRange,valueRatio,valueReference,valueRelatedArtifact,valueSampledData,valueSignature,valueString,valueTime,valueTiming,valueTriggerDefinition,valueUnsignedInt,valueUri,valueUrl,valueUsageContext,valueUuid;HumanName:extension,family,given,id,period,prefix,suffix,text,use;Identifier:assigner,extension,id,period,system,type,use,value;MarketingStatus:country,dateRange,extension,id,jurisdiction,modifierExtension,restoreDate,status;Meta:extension,id,lastUpdated,profile,security,source,tag,versionId;MetadataResource:contact,contained,date,description,experimental,extension,id,implicitRules,jurisdiction,language,meta,modifierExtension,name,publisher,status,text,title,url,useContext,version;Money:currency,extension,id,value;Narrative:div,extension,id,status;ParameterDefinition:documentation,extension,id,max,min,name,profile,type,use;Period:end,extension,id,start;Population:ageCodeableConcept,ageRange,extension,gender,id,modifierExtension,physiologicalCondition,race;ProdCharacteristic:color,depth,extension,externalDiameter,height,id,image,imprint,modifierExtension,nominalVolume,scoring,shape,weight,width;ProductShelfLife:extension,id,identifier,modifierExtension,period,specialPrecautionsForStorage,type;Quantity:code,comparator,extension,id,system,unit,value;Range:extension,high,id,low;Ratio:denominator,extension,id,numerator;Reference:display,extension,id,identifier,reference,type;RelatedArtifact:citation,display,document,extension,id,label,resource,type,url;SampledData:data,dimensions,extension,factor,id,lowerLimit,origin,period,upperLimit;Signature:data,extension,id,onBehalfOf,sigFormat,targetFormat,type,when,who;SubstanceAmount:amountQuantity,amountRange,amountString,amountText,amountType,extension,id,modifierExtension;Timing:code,event,extension,id,modifierExtension;TriggerDefinition:condition,data,extension,id,name,timingDate,timingDateTime,timingReference,timingTiming,type;UsageContext:code,extension,id,valueCodeableConcept,valueQuantity,valueRange,valueReference";
// END GENERATED FHIR R4 ELEMENT-NAME TYPES

struct FhirTypeModel {
	std::unordered_map<std::string, std::vector<std::string>> element_types;
	std::unordered_map<std::string, std::unordered_set<std::string>> children;
};

static void splitFhirTypeModelEntries(const char *blob,
                                      std::function<void(const std::string &, const std::string &)> emit) {
	std::istringstream stream(blob);
	std::string entry;
	while (std::getline(stream, entry, ';')) {
		size_t colon = entry.find(':');
		if (colon == std::string::npos) continue;
		emit(entry.substr(0, colon), entry.substr(colon + 1));
	}
}

static const FhirTypeModel &fhirTypeModel() {
	static const FhirTypeModel model = [] {
		FhirTypeModel m;
		splitFhirTypeModelEntries(kFhirElementNameTypes, [&](const std::string &name, const std::string &types) {
			auto &out = m.element_types[name];
			std::istringstream stream(types);
			std::string type;
			while (std::getline(stream, type, ',')) out.push_back(type);
		});
		splitFhirTypeModelEntries(kFhirTypeChildren, [&](const std::string &type, const std::string &names) {
			auto &out = m.children[type];
			std::istringstream stream(names);
			std::string name;
			while (std::getline(stream, name, ',')) out.insert(name);
		});
		return m;
	}();
	return model;
}

// The FHIR type of a JSON object reached through `field_name`: the model's
// answer (modelComplexType), else the structural heuristic, else "".
static std::string inferredFHIRComplexType(yyjson_val *obj, const std::string &field_name);

// Names a JSON object reached through `field_name` from the R4 model: the
// element-name candidates whose declared child elements cover every key
// the object carries. One candidate left -> that type; several -> the
// structural heuristic may pick one of them; none -> "" (the caller falls
// back to the structural heuristic). An object key that starts with `_`
// is a primitive-extension companion, not an element.
static std::string modelComplexType(yyjson_val *obj, const std::string &field_name) {
	const FhirTypeModel &model = fhirTypeModel();
	auto candidates = model.element_types.find(field_name);
	if (candidates == model.element_types.end()) return "";
	std::unordered_set<std::string> keys;
	yyjson_obj_iter it;
	yyjson_obj_iter_init(obj, &it);
	yyjson_val *key;
	while ((key = yyjson_obj_iter_next(&it))) {
		const char *key_text = yyjson_get_str(key);
		if (!key_text || key_text[0] == '_') continue;
		keys.insert(key_text);
	}
	std::vector<std::string> compatible;
	for (const auto &type : candidates->second) {
		auto children = model.children.find(type);
		if (children == model.children.end()) continue;
		bool covers = true;
		for (const auto &k : keys) {
			if (children->second.find(k) == children->second.end()) {
				covers = false;
				break;
			}
		}
		if (covers) compatible.push_back(type);
	}
	if (compatible.size() == 1) return compatible[0];
	if (compatible.size() > 1) {
		const char *structural = structuralFHIRComplexType(obj, field_name);
		if (structural) {
			for (const auto &type : compatible) {
				if (type == structural) return type;
			}
		}
	}
	return "";
}

static std::string inferredFHIRComplexType(yyjson_val *obj, const std::string &field_name) {
	std::string modeled = modelComplexType(obj, field_name);
	if (!modeled.empty()) return modeled;
	// The model named nothing (no candidate, or several it cannot split):
	// keep the field-name and marker-key rules that predates it.
	const char *named = nullptr;
	if (field_name == "name") named = "HumanName";
	else if (field_name == "address") named = "Address";
	else if (field_name == "identifier") named = "Identifier";
	else if (field_name == "telecom") named = "ContactPoint";
	else if (field_name == "coding") named = "Coding";
	else if (field_name == "code") named = "CodeableConcept";
	else if (field_name == "extension" || field_name == "modifierExtension") named = "Extension";
	else if (yyjson_obj_get(obj, "reference")) named = "Reference";
	else if (yyjson_obj_get(obj, "contentType")) named = "Attachment";
	if (named) return named;
	const char *structural = structuralFHIRComplexType(obj, field_name);
	return structural ? structural : "";
}

FPCollection Evaluator::evaluate(const ASTNode &ast, yyjson_doc *doc, yyjson_val *root) {
	current_doc_ = doc;
	resource_context_ = root;
	current_time_cached_ = false;
	current_time_ = 0;
	FPCollection input;
	if (root) {
		input.push_back(FPValue::FromJson(root));
	}
	FPCollection results = eval(ast, input, doc);
	// FHIR4-117: an element synthesized from `_field` metadata (a primitive
	// carrying id/extension but no scalar value) participates in the expression
	// — it counts, it exists, its extensions navigate — but it contributes no
	// output VALUE. Drop it here, at the single place the expression's result
	// leaves the engine, exactly like the Python fallback's top-level
	// `_is_shadow_extension` filter. Dropping it any earlier would make
	// `birthDate.count()` lose the element.
	if (!results.empty()) {
		bool any_shadow = false;
		for (const auto &v : results) {
			if (v.is_shadow_extension) {
				any_shadow = true;
				break;
			}
		}
		if (any_shadow) {
			FPCollection visible;
			visible.reserve(results.size());
			for (const auto &v : results) {
				if (!v.is_shadow_extension) {
					visible.push_back(v);
				}
			}
			return visible;
		}
	}
	return results;
}

Evaluator::~Evaluator() {
	for (size_t i = 0; i < owned_docs_.size(); i++) {
		yyjson_doc_free(owned_docs_[i]);
	}
}

time_t Evaluator::currentTime() {
	// The evaluation request instant (FHIR4-167): the fixed timestamp when one
	// is set, else the live clock - read ONCE per evaluation through the ONE
	// shared clock reader, so now() = now() within an expression.
	if (!current_time_cached_) {
		// Whole seconds, floored: integer division truncates toward zero, so
		// an instant before 1970 (1969-12-31T23:59:59.500Z) would otherwise
		// land one second AFTER the fallback's answer.
		const int64_t epoch_ms = fhir4ds::evaluation_now_epoch_ms();
		current_time_ = static_cast<time_t>((epoch_ms >= 0 ? epoch_ms : epoch_ms - 999) / 1000);
		current_time_cached_ = true;
	}
	return current_time_;
}

FPCollection Evaluator::eval(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	switch (node.type) {
	case NodeType::IntegerLiteral: {
		int64_t ival = node_value_get<int64_t>(node.value);
		if (ival > 2147483647LL) {
			throw FHIRPathSpecError("Integer literal out of range");
		}
		return {FPValue::FromInteger(ival)};
	}
	case NodeType::LongLiteral: {
		int64_t ival = node_value_get<int64_t>(node.value);
		std::string source = node.value.string_val;
		if (source == "9223372036854775808L") {
			// Unsigned 2^63 overflows Long; the bare literal is invalid. Only
			// the unary-minus wrapper (evalUnaryOp special case) re-interprets
			// it as INT64_MIN, matching the fallback and the fp07/fp18
			// conversion contracts.
			throw FHIRPathSpecError("Long literal out of range");
		}
		FPValue v = FPValue::FromInteger(ival);
		if (!source.empty() && source[source.size() - 1] == 'L') {
			v.source_text = source.substr(0, source.size() - 1) + ".0";
		}
		return {v};
	}
	case NodeType::DecimalLiteral: {
		auto v = FPValue::FromDecimal(node_value_get<double>(node.value));
		v.source_text = node.value.string_val;
		return {v};
	}
	case NodeType::StringLiteral:
		return {FPValue::FromString(node_value_get<std::string>(node.value))};
	case NodeType::BooleanLiteral:
		return {FPValue::FromBoolean(node_value_get<bool>(node.value))};
	case NodeType::DateLiteral:
	case NodeType::DateTimeLiteral:
	case NodeType::TimeLiteral: {
		FPValue v;
		v.type = (node.type == NodeType::DateLiteral)      ? FPValue::Type::Date
		         : (node.type == NodeType::DateTimeLiteral) ? FPValue::Type::DateTime
		                                                    : FPValue::Type::Time;
		v.string_val = node_value_get<std::string>(node.value);
		if (node.type == NodeType::DateLiteral && !parseDateTimeParts(v.string_val).valid) {
			throw FHIRPathSpecError("Invalid Date literal: " + v.string_val);
		}
		if (node.type == NodeType::DateTimeLiteral && !parseDateTimeParts(v.string_val).valid) {
			throw FHIRPathSpecError("Invalid DateTime literal: " + v.string_val);
		}
		if (node.type == NodeType::TimeLiteral) {
			DateTimeParts parts = parseTimeParts(v.string_val);
			if (!parts.valid) {
				throw FHIRPathSpecError("Invalid Time literal: " + v.string_val);
			}
			v.string_val = normalizeTimeLiteralString(v.string_val);
		}
		return {v};
	}
	case NodeType::QuantityLiteral: {
		auto qv = node_value_get<QuantityValue>(node.value);
		if (qv.unit.empty()) {
			throw FHIRPathSpecError("Quantity literal unit must not be empty");
		}
		FPValue v;
		v.type = FPValue::Type::Quantity;
		v.quantity_value = qv.value;
		v.quantity_unit = qv.unit;
		v.source_text = node.value.string_val;
		return {v};
	}

	case NodeType::MemberAccess: {
		FPCollection source_collection = input;
		if (node.source) {
			source_collection = eval(*node.source, input, doc);
		}
		return evalMemberAccess(node, source_collection, doc);
	}
	case NodeType::Indexer:
		return evalIndexer(node, input, doc);

	case NodeType::WhereCall:
		return evalWhere(node, node.source ? eval(*node.source, input, doc) : input, doc);
	case NodeType::ExistsCall:
		return evalExists(node, node.source ? eval(*node.source, input, doc) : input, doc);
	case NodeType::OfTypeCall:
		return evalOfType(node, node.source ? eval(*node.source, input, doc) : input, doc);
	case NodeType::ExtensionCall: {
		auto source_col = node.source ? eval(*node.source, input, doc) : input;
		FPCollection url_arg;
		if (!node.children.empty()) {
			url_arg = eval(*node.children[0], input, doc);
		}
		return fn_extension(source_col, url_arg);
	}

	case NodeType::FunctionCall: {
		auto source_col = node.source ? eval(*node.source, input, doc) : input;
		return evalFunction(node, source_col, doc, node.source ? &input : nullptr);
	}

	case NodeType::BinaryOp:
		return evalBinaryOp(node, input, doc);
	case NodeType::UnaryOp:
		return evalUnaryOp(node, input, doc);
	case NodeType::UnionOp: {
		FHIRPATH_REQUIRE_CHILDREN(node, 2);
		// Save variable scope for union branches
		auto saved_vars = defined_variables_;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto left = eval(*node.children[0], input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		auto right = eval(*node.children[1], input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		return fn_union(left, right);
	}

	case NodeType::TypeExpression: {
		FHIRPATH_REQUIRE_CHILDREN(node, 1);
		auto source_col = eval(*node.children[0], input, doc);
		if (node.op == "is") {
			return fn_isType(source_col, node.name);
		} else if (node.op == "as") {
			return fn_asType(source_col, node.name);
		}
		return {};
	}

	case NodeType::EnvVariable:
		if (node.name == "%resource" || node.name == "%context" || node.name == "%rootResource") {
			if (resource_context_) {
				return {FPValue::FromJson(resource_context_)};
			}
		}
		// Well-known terminology URIs
		if (node.name == "%sct") return {FPValue::FromString("http://snomed.info/sct")};
		if (node.name == "%loinc") return {FPValue::FromString("http://loinc.org")};
		if (node.name == "%ucum") return {FPValue::FromString("http://unitsofmeasure.org")};
		if (node.name == "%vs-administrative-gender") return {FPValue::FromString("http://hl7.org/fhir/ValueSet/administrative-gender")};
		if (node.name == "%ext-patient-birthTime") return {FPValue::FromString("http://hl7.org/fhir/StructureDefinition/patient-birthTime")};
		// Check user-defined variables
		{
			std::string var_name = node.name;
			if (!var_name.empty() && var_name[0] == '%') var_name = var_name.substr(1);
			auto it = defined_variables_.find(var_name);
			if (it != defined_variables_.end()) {
				return it->second;
			}
			// If it looks like a user variable (not a known system var), throw.
			// Environment variables must be provided explicitly; do not fabricate
			// arbitrary %vs-* or %ext-* values at the public DuckDB surface.
			if (node.name != "%resource" && node.name != "%context" && node.name != "%rootResource" &&
			    node.name != "%sct" && node.name != "%loinc" && node.name != "%ucum" &&
			    node.name != "%vs-administrative-gender" && node.name != "%ext-patient-birthTime") {
				throw FHIRPathSpecError("Undefined variable: " + node.name);
			}
		}
		return {};

	case NodeType::This:
		return input;
	case NodeType::Total:
		return total_context_;
	case NodeType::Index:
		if (index_context_ >= 0) {
			return {FPValue::FromInteger(index_context_)};
		}
		return {};

	default:
		return {};
	}
}

static std::string infer_fhir_type(const std::string &field_name) {
	// Common FHIR type suffixes for choice types [x]. 
	// This ensures direct access like valueQuantity sets fhir_type metadata.
	static const char* suffixes[] = {
		"Boolean", "Integer", "Decimal", "String", "Date", "DateTime", "Time", "Instant",
		"Quantity",
		"Attachment", "Identifier", "CodeableConcept", "Coding", "Reference", "Period",
		"Range", "Ratio", "SampledData", "Signature", "HumanName", "Address", "ContactPoint", "Timing",
		"Uri", "Url", "Canonical", "Base64Binary", "Code", "Id", "Oid", "UnsignedInt", "PositiveInt",
		"Markdown", "Uuid", "Age", "Distance", "Duration", "Count", "Money", nullptr
	};
	for (int i = 0; suffixes[i]; ++i) {
		std::string s = suffixes[i];
		if (field_name.size() > s.size() && field_name.substr(field_name.size() - s.size()) == s) {
			// Check if it follows camelCase (e.g. valueQuantity)
			if (std::islower(static_cast<unsigned char>(field_name[field_name.size() - s.size() - 1]))) {
				return s;
			}
		}
	}
	return "";
}

// ---------------------------------------------------------------------------
// FHIR4-120: the model's DECLARED choice arms.
//
// A FHIR `element[x]` is serialised as `element` + TypeName (`valueQuantity`),
// and member access on the base name has to find that key. The JSON cannot
// answer whether a key IS such an arm: `birthDate` is an ordinary Patient
// element, not the arm `Date` of a choice `birth`; `referenceRange` is an
// ordinary BackboneElement, not the arm `Range` of `reference`. Matching
// "base followed by an uppercase letter" is wrong for both — and a prefix
// match can only ever be right by accident. The match is therefore exact
// against the arms the model declares.
//
// The table is GENERATED from fhir4ds/fhirpath/models/r4/choiceTypePaths.json
// (base name -> union of that name's declared arm types, because backbone
// elements are navigated without a path). Regenerate with
// `python3 scripts/build_fhirpath_choice_arms.py`; the tripwire test
// fhir4ds/fhirpath/duckdb/tests/integration/test_fhir4_120_choice_arms.py
// fails when this blob and the model disagree.
static const char *kFhirChoiceArms =
// BEGIN GENERATED FHIR4-120 CHOICE ARMS
	"abatement:Age,DateTime,Period,Range,String;additive:CodeableConcept,Reference;age:Age,CodeableConcept,Range,String;allowed:Boolean,CodeableConcept,Money,String,UnsignedInt;amount:Quantity,Range,Ratio,String;answer:Boolean,Coding,Date,DateTime,Decimal,Integer,Quantity,Reference,String,Time;asNeeded:Boolean,CodeableConcept;author:Reference,String;born:Date,Period,String;bounds:Duration,Period,Range;characteristic:CodeableConcept,Quantity;chargeItem:CodeableConcept,Reference;code:CodeableConcept,Reference;collected:DateTime,Period;content:Attachment,Reference,String;created:DateTime,Period;date:DateTime,Period;deceased:Age,Boolean,Date,DateTime,Range,String;defaultValue:Address,Age,Annotation,Attachment,Base64Binary,Boolean,Canonical,Code,CodeableConcept,Coding,ContactDetail,ContactPoint,Contributor,Count,DataRequirement,Date,DateTime,Decimal,Distance,Dosage,Duration,Expression,HumanName,Id,Identifier,Instant,Integer,Markdown,Meta,Money,Oid,ParameterDefinition,Period,PositiveInt,Quantity,Range,Ratio,Reference,RelatedArtifact,SampledData,Signature,String,Time,Timing,TriggerDefinition,UnsignedInt,Uri,Url,UsageContext,Uuid;definingSubstance:CodeableConcept,Reference;definition:Canonical,CodeableConcept,DataRequirement,Expression,Reference,TriggerDefinition,Uri;detail:Boolean,CodeableConcept,Integer,Quantity,Range,Ratio,String;diagnosis:CodeableConcept,Reference;dose:Quantity,Range;doseNumber:PositiveInt,String;due:Date,Duration;effective:DateTime,Instant,Period,Timing;entity:CodeableConcept,Reference;event:Coding,Uri;example:Boolean,Canonical;fastingStatus:CodeableConcept,Duration;fixed:Address,Age,Annotation,Attachment,Base64Binary,Boolean,Canonical,Code,CodeableConcept,Coding,ContactDetail,ContactPoint,Contributor,Count,DataRequirement,Date,DateTime,Decimal,Distance,Dosage,Duration,Expression,HumanName,Id,Identifier,Instant,Integer,Markdown,Meta,Money,Oid,ParameterDefinition,Period,PositiveInt,Quantity,Range,Ratio,Reference,RelatedArtifact,SampledData,Signature,String,Time,Timing,TriggerDefinition,UnsignedInt,Uri,Url,UsageContext,Uuid;identified:DateTime,Period;indication:CodeableConcept,Reference;item:CodeableConcept,Reference;legallyBinding:Attachment,Reference;location:Address,CodeableConcept,Reference;manufacturer:Reference,String;maxValue:Date,DateTime,Decimal,Instant,Integer,PositiveInt,Quantity,Time,UnsignedInt;medication:CodeableConcept,Reference;minValue:Date,DateTime,Decimal,Instant,Integer,PositiveInt,Quantity,Time,UnsignedInt;minimumVolume:Quantity,String;module:Canonical,CodeableConcept,Uri;multipleBirth:Boolean,Integer;name:Reference,Url;occurred:DateTime,Period;occurrence:DateTime,Period,String,Timing;offset:Duration,Range;onset:Age,DateTime,Period,Range,String;participantEffective:DateTime,Duration,Period,Timing;pattern:Address,Age,Annotation,Attachment,Base64Binary,Boolean,Canonical,Code,CodeableConcept,Coding,ContactDetail,ContactPoint,Contributor,Count,DataRequirement,Date,DateTime,Decimal,Distance,Dosage,Duration,Expression,HumanName,Id,Identifier,Instant,Integer,Markdown,Meta,Money,Oid,ParameterDefinition,Period,PositiveInt,Quantity,Range,Ratio,Reference,RelatedArtifact,SampledData,Signature,String,Time,Timing,TriggerDefinition,UnsignedInt,Uri,Url,UsageContext,Uuid;performed:Age,DateTime,Period,Range,String;probability:Decimal,Range;procedure:CodeableConcept,Reference;product:CodeableConcept,Reference;quantity:Quantity,Range,Ratio;rate:Quantity,Range,Ratio;reported:Boolean,Reference;scheduled:Period,String,Timing;seriesDoses:PositiveInt,String;serviced:Date,Period;source:Attachment,Canonical,Reference,Uri;start:CodeableConcept,Date;statusReason:CodeableConcept,Reference;studyEffective:DateTime,Duration,Period,Timing;subject:CodeableConcept,Reference;substance:CodeableConcept,Reference;target:Canonical,Identifier,Reference,Uri;time:DateTime,Period;timing:Age,Date,DateTime,Duration,Period,Range,Reference,Timing;topic:CodeableConcept,Reference;used:Money,String,UnsignedInt;value:Address,Age,Annotation,Attachment,Base64Binary,Boolean,Canonical,Code,CodeableConcept,Coding,ContactDetail,ContactPoint,Contributor,Count,DataRequirement,Date,DateTime,Decimal,Distance,Dosage,Duration,Expression,HumanName,Id,Identifier,Instant,Integer,Markdown,Meta,Money,Oid,ParameterDefinition,Period,PositiveInt,Quantity,Range,Ratio,Reference,RelatedArtifact,SampledData,Signature,String,Time,Timing,TriggerDefinition,UnsignedInt,Uri,Url,UsageContext,Uuid;when:Period,Range";
// END GENERATED FHIR4-120 CHOICE ARMS

// Parsed once, on first choice-looking member access (C++11 thread-safe
// function-local static initialisation).
static const std::map<std::string, std::set<std::string>> &fhirChoiceArmMap() {
	static const std::map<std::string, std::set<std::string>> table = [] {
		std::map<std::string, std::set<std::string>> parsed;
		std::string blob(kFhirChoiceArms);
		size_t pos = 0;
		while (pos < blob.size()) {
			size_t end = blob.find(';', pos);
			if (end == std::string::npos) {
				end = blob.size();
			}
			std::string entry = blob.substr(pos, end - pos);
			size_t colon = entry.find(':');
			if (colon != std::string::npos) {
				std::string base = entry.substr(0, colon);
				std::string arms = entry.substr(colon + 1);
				size_t arm_pos = 0;
				while (arm_pos <= arms.size()) {
					size_t arm_end = arms.find(',', arm_pos);
					if (arm_end == std::string::npos) {
						arm_end = arms.size();
					}
					parsed[base].insert(arms.substr(arm_pos, arm_end - arm_pos));
					if (arm_end == arms.size()) {
						break;
					}
					arm_pos = arm_end + 1;
				}
			}
			pos = end + 1;
		}
		return parsed;
	}();
	return table;
}

// The declared arms of choice element `base`, or nullptr when `base` is not a
// choice element at all (`birth`, `reference`, ... are not).
const std::set<std::string> *FhirChoiceArmsFor(const std::string &base) {
	const auto &table = fhirChoiceArmMap();
	auto it = table.find(base);
	return it == table.end() ? nullptr : &it->second;
}

FPCollection Evaluator::evalMemberAccess(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	FPCollection result;
	const auto &field_name = node.name;

	std::function<void(yyjson_val*, const std::string&, const std::string&, yyjson_val*)> add_flattened =
		[&](yyjson_val *v, const std::string &fname, const std::string &ftype, yyjson_val *shadow) {
			if (yyjson_is_arr(v)) {
				// v0.0.33 QA-D02-006: `v` is already one element SLOT of
				// `fname` (add_element_slots walked the repeating array), so
				// an array here is an array item — a shape FHIR JSON never
				// produces (R4 JSON: array items are objects or primitives).
				// It is one item of the collection, not a level to flatten
				// away: the Python fallback and children() keep it whole, so
				// `ll.count()` is 2 for `"ll": [[1,2],[3]]`, not 3.
				FPValue fpv = FPValue::FromJson(v);
				if (!fname.empty()) fpv.field_name = fname;
				if (!ftype.empty()) fpv.fhir_type = ftype;
				result.push_back(fpv);
			} else if (!yyjson_is_null(v)) {
				// FHIRPath §2.1.1: null values from navigation produce empty collections.
				// Skip null JSON values to maintain consistency across all existence functions.
				FPValue fpv = FPValue::FromJson(v);
				if (shadow && yyjson_is_obj(shadow)) fpv.primitive_shadow = shadow;
				if (yyjson_is_num(v)) fpv.source_text = jsonNumberText(v);
				if (!fname.empty()) fpv.field_name = fname;
				if (!ftype.empty()) fpv.fhir_type = ftype;
				result.push_back(fpv);
			}
		};

	// FHIR4-117: an element slot with only its `_field` companion is still an
	// element — it carries id/extension but no scalar value. Its content is the
	// shadow metadata (so `.extension`, `.id` and `children()` navigate it
	// through the existing primitive_shadow path) and the provenance flag keeps
	// it value-less and out of the FINAL result (see Evaluator::evaluate).
	// Decided by provenance, never by the JSON's shape: a genuine element whose
	// only member happens to be `extension` is a VALUE, not a shadow.
	auto add_shadow_only = [&](yyjson_val *shadow, const std::string &fname, const std::string &ftype) {
		FPValue fpv = FPValue::FromJson(shadow);
		fpv.primitive_shadow = shadow;
		fpv.is_shadow_extension = true;
		if (!fname.empty()) fpv.field_name = fname;
		if (!ftype.empty()) fpv.fhir_type = ftype;
		result.push_back(fpv);
	};

	// Emit every element slot of `fname` from its value and its `_field`
	// companion, slot by slot. A primitive whose value is absent (`field`
	// missing or JSON null) but whose `_field` exists is one element, not zero;
	// and a `_field` array longer than the value array marks elements past the
	// last value slot. Zipping both arrays is the only shape that keeps them.
	std::function<void(yyjson_val*, yyjson_val*, const std::string&, const std::string&)> add_element_slots =
		[&](yyjson_val *value, yyjson_val *shadow, const std::string &fname, const std::string &ftype) {
			bool value_is_arr = value && yyjson_is_arr(value);
			bool shadow_is_arr = shadow && yyjson_is_arr(shadow);
			if (!value_is_arr && !shadow_is_arr) {
				if (value && !yyjson_is_null(value)) {
					add_flattened(value, fname, ftype, (shadow && yyjson_is_obj(shadow)) ? shadow : nullptr);
				} else if (shadow && yyjson_is_obj(shadow)) {
					add_shadow_only(shadow, fname, ftype);
				}
				return;
			}
			size_t value_len =
				value_is_arr ? yyjson_arr_size(value) : ((value && !yyjson_is_null(value)) ? 1 : 0);
			size_t shadow_len =
				shadow_is_arr ? yyjson_arr_size(shadow) : ((shadow && yyjson_is_obj(shadow)) ? 1 : 0);
			size_t slots = std::max(value_len, shadow_len);
			for (size_t i = 0; i < slots; ++i) {
				yyjson_val *slot_value = nullptr;
				if (i < value_len) {
					slot_value = value_is_arr ? yyjson_arr_get(value, i) : value;
				}
				yyjson_val *slot_shadow = nullptr;
				if (i < shadow_len) {
					slot_shadow = shadow_is_arr ? yyjson_arr_get(shadow, i) : shadow;
				}
				if (slot_value && !yyjson_is_null(slot_value)) {
					add_flattened(slot_value, fname, ftype,
					              (slot_shadow && yyjson_is_obj(slot_shadow)) ? slot_shadow : nullptr);
				} else if (slot_shadow && yyjson_is_obj(slot_shadow)) {
					add_shadow_only(slot_shadow, fname, ftype);
				}
			}
		};

	for (const auto &item : input) {
		// FHIRPath §4.1.8: Quantity values expose `value` (Decimal) and `unit`
		// (String) as named members. Resource-backed FHIR Quantity values are
		// JSON objects and fall through to the JsonVal branch below; Quantity
		// literals (and any other typed FPValue carrying Quantity data) need an
		// explicit branch so member access does not silently drop them.
		if (item.type == FPValue::Type::Quantity) {
			if (field_name == "value") {
				FPValue v;
				v.type = FPValue::Type::Decimal;
				v.decimal_val = item.quantity_value;
				// §4.1.8: the value component is always a Decimal. Preserve
				// authored precision if the literal text already had a decimal
				// point (e.g. `5.5 'mg'`); otherwise normalize so the Decimal
				// surface always shows at least one fractional digit (e.g.
				// `5 'mg'.value` serializes as `5.0`, not the Integer surface `5`).
				if (item.source_text.find('.') != std::string::npos) {
					v.source_text = item.source_text;
				} else {
					std::string normalized = item.source_text;
					if (normalized.empty()) {
						// Fall back to a high-precision Decimal rendering.
					} else if (normalized.find('e') == std::string::npos &&
					           normalized.find('E') == std::string::npos) {
						normalized += ".0";
						v.source_text = normalized;
					}
				}
				v.field_name = "value";
				v.fhir_type = "decimal";
				result.push_back(v);
			} else if (field_name == "unit") {
				FPValue v;
				v.type = FPValue::Type::String;
				v.string_val = item.quantity_unit;
				v.field_name = "unit";
				v.fhir_type = "string";
				result.push_back(v);
			}
			// `.code`, `.system`, and any other members are not present on a
			// literal Quantity — return empty (matches the FHIRPath §4.1.8 model
			// where Quantity literals have only value+unit).
			continue;
		}
		if (item.type != FPValue::Type::JsonVal || !item.json_val) {
			continue;
		}

		yyjson_val *val = item.json_val;

		if (item.primitive_shadow && yyjson_is_obj(item.primitive_shadow)) {
			yyjson_val *shadow_child = yyjson_obj_get(item.primitive_shadow, field_name.c_str());
			if (shadow_child) {
				add_flattened(shadow_child, field_name, infer_fhir_type(field_name), nullptr);
			}
			continue;
		}

		if (yyjson_is_obj(val)) {
			// FHIRPath type-qualified access: if field_name matches resourceType, return the object itself
			yyjson_val *rt = yyjson_obj_get(val, "resourceType");
			if (rt && yyjson_is_str(rt) && std::string(yyjson_get_str(rt)) == field_name) {
				result.push_back(item);
				continue;
			}

			yyjson_val *child = yyjson_obj_get(val, field_name.c_str());
			std::string shadow_name = "_" + field_name;
			yyjson_val *field_shadow = yyjson_obj_get(val, shadow_name.c_str());
			if (child || field_shadow) {
				// FHIR4-117: `_field` is the id/extension companion of the
				// primitive element `field`. It carries element slots even when
				// the scalar value is absent (`birthDate: null`, or no
				// `birthDate` key at all), and a longer `_field` array marks
				// elements beyond the value array's last slot. Zipping the two
				// slot-by-slot is the only shape that keeps every element.
				add_element_slots(child, field_shadow, field_name, infer_fhir_type(field_name));
			} else if (!field_name.empty()) {
				// Choice element (`value[x]`): resolve the base name against
				// the model's DECLARED arms only (FHIR4-120). A name-prefix
				// match would read `birthDate` as the arm `Date` of `birth`
				// and `referenceRange` as the arm `Range` of `reference`.
				const std::set<std::string> *arms = FhirChoiceArmsFor(field_name);
				if (arms) {
					for (const auto &arm : *arms) {
						std::string key = field_name + arm;
						yyjson_val *choice_val = yyjson_obj_get(val, key.c_str());
						std::string choice_shadow_name = "_" + key;
						yyjson_val *choice_shadow = yyjson_obj_get(val, choice_shadow_name.c_str());
						if (!choice_val && !choice_shadow) {
							continue;
						}
						add_element_slots(choice_val, choice_shadow, field_name, arm);
						break;
					}
				}
			}
		} else if (yyjson_is_arr(val)) {
			size_t idx2, max2;
			yyjson_val *elem;
			yyjson_arr_foreach(val, idx2, max2, elem) {
				if (yyjson_is_obj(elem)) {
					yyjson_val *child = yyjson_obj_get(elem, field_name.c_str());
					std::string shadow_name = "_" + field_name;
					yyjson_val *shadow = yyjson_obj_get(elem, shadow_name.c_str());
					if (child || shadow) {
						add_element_slots(child, shadow, field_name, infer_fhir_type(field_name));
					}
				}
			}
		} else if ((yyjson_is_str(val) || yyjson_is_num(val) || yyjson_is_bool(val)) &&
		           field_name == "value") {
			// FHIR object-model idiom over raw JSON: in the object model a
			// FHIR primitive (FHIR.code, FHIR.string, ...) is a wrapper whose
			// `.value` is the scalar; raw FHIR JSON flattens the primitive to
			// the scalar itself. `.value` on a scalar node therefore resolves
			// to the node (identity) — inlined FHIRHelpers conversions
			// navigate `coding.code.value` on raw Coding JSON (CMS156
			// medication strength matching produced null codes without
			// this). Mirrors the Python engine branch in
			// create_reduce_member_invocation.
			//
			// Numbers and booleans belong here too: the Python engine unwraps
			// `.value` on str/int/float/bool alike, so restricting this to
			// strings made `valueInteger.value + 1` empty natively while the
			// fallback returned 6, and fhirpath_bool(valueBoolean.value) NULL
			// vs true (review REV-009).
			result.push_back(item);
		}
	}
	return result;
}

FPCollection Evaluator::evalIndexer(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	auto source_col = node.source ? eval(*node.source, input, doc) : input;
	if (node.children.empty()) {
		return {};
	}
	auto index_col = eval(*node.children[0], input, doc);
	if (index_col.empty()) {
		return {};
	}
	if (index_col.size() > 1) {
		throw FHIRPathSpecError("Indexer requires a single integer index");
	}

	int64_t idx = 0;
	if (!extractStrictInteger(index_col[0], idx)) {
		throw FHIRPathSpecError("Indexer requires an integer index");
	}

	if (idx >= 0 && static_cast<size_t>(idx) < source_col.size()) {
		return {source_col[static_cast<size_t>(idx)]};
	}
	return {};
}

FPCollection Evaluator::evalWhere(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	if (node.children.size() != 1) {
		throw FHIRPathSpecError("where() takes exactly 1 criteria argument");
	}
	FPCollection result;
	int64_t idx = 0;
	auto saved_chain_vars = chain_defined_vars_;
	auto saved_defined_vars = defined_variables_;
	for (const auto &item : input) {
		FPCollection single = {item};
		int64_t old_index = index_context_;
		index_context_ = idx;
		chain_defined_vars_ = saved_chain_vars;
		defined_variables_ = saved_defined_vars;
		auto criteria_result = eval(*node.children[0], single, doc);
		index_context_ = old_index;
		defined_variables_ = saved_defined_vars;
		if (isCriteriaTrue(criteria_result, "where")) {
			result.push_back(item);
		}
		++idx;
	}
	chain_defined_vars_ = saved_chain_vars;
	defined_variables_ = saved_defined_vars;
	return result;
}

FPCollection Evaluator::evalExists(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	if (node.children.size() > 1) {
		throw FHIRPathSpecError("exists() takes at most 1 criteria argument");
	}
	if (node.children.empty()) {
		return {FPValue::FromBoolean(!input.empty())};
	}
	// exists(criteria) is specified as where(criteria).exists(), so validate
	// every criteria result before returning whether any item matched.
	auto saved_chain_vars = chain_defined_vars_;
	auto saved_index_context = index_context_;
	auto saved_defined_vars = defined_variables_;
	int64_t idx = 0;
	bool any_match = false;
	try {
		for (const auto &item : input) {
			FPCollection single = {item};
			chain_defined_vars_ = saved_chain_vars;
			index_context_ = idx;
			defined_variables_ = saved_defined_vars;
			auto criteria_result = eval(*node.children[0], single, doc);
			if (isCriteriaTrue(criteria_result, "exists")) {
				any_match = true;
			}
			++idx;
		}
	} catch (const std::exception &) {
		chain_defined_vars_ = saved_chain_vars;
		index_context_ = saved_index_context;
		defined_variables_ = saved_defined_vars;
		throw;
	}
	chain_defined_vars_ = saved_chain_vars;
	index_context_ = saved_index_context;
	defined_variables_ = saved_defined_vars;
	return {FPValue::FromBoolean(any_match)};
}

FPCollection Evaluator::evalOfType(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	if (node.children.size() != 1) {
		throw FHIRPathSpecError("ofType() takes exactly 1 type argument");
	}
	// Build qualified type name
	std::string target_type;
	if (node.children[0]->type == NodeType::MemberAccess && node.children[0]->source) {
		// Qualified: Namespace.Type (e.g., FHIR.Patient)
		std::string prefix;
		ASTNode *n = node.children[0]->source.get();
		while (n && n->type == NodeType::MemberAccess && n->source) {
			prefix = n->name + "." + prefix;
			n = n->source.get();
		}
		if (n && n->type == NodeType::MemberAccess) {
			prefix = n->name + "." + prefix;
		}
		target_type = prefix + node.children[0]->name;
	} else if (node.children[0]->type == NodeType::MemberAccess) {
		target_type = node.children[0]->name;
	} else if (node.children[0]->type == NodeType::StringLiteral) {
		throw FHIRPathSpecError("ofType() argument must be a type specifier");
	} else {
		target_type = node.children[0]->name;
	}

	FPCollection result;
	std::string base_target = target_type;
	auto dot_pos = base_target.find('.');
	if (dot_pos != std::string::npos) {
		base_target = base_target.substr(dot_pos + 1);
	}
	if (base_target.size() >= 2 && base_target.front() == '`' && base_target.back() == '`') {
		base_target = base_target.substr(1, base_target.size() - 2);
	}
	bool exact = !base_target.empty() && std::islower(static_cast<unsigned char>(base_target[0]));
	// FHIRPath §5.2.4 requires the type argument to resolve to a model type.
	// Validate before iterating so empty inputs cannot mask unknown types.
	(void)fn_isType({}, target_type, exact);
	for (const auto &item : input) {
		FPCollection single = {item};
		auto is_result = fn_isType(single, target_type, exact);
		if (!is_result.empty() && is_result[0].type == FPValue::Type::Boolean && is_result[0].bool_val) {
			result.push_back(item);
		}
	}
	return result;
}

// v0.0.33 QA-D01-002/004: the §5.6 preamble rule shared by the string
// functions that take one String argument — "if there is more than one
// item, or an item that is not a String, the evaluation of the expression
// will end and signal an error". Empty operands are the caller's job
// (§4.4.2 propagates them before any type is looked at).
static void requireStringFunctionOperands(const std::string &name, const FPCollection &input,
                                          const FPCollection &arg) {
	if (input.size() > 1) {
		throw FHIRPathSpecError(name + "() requires a single item input collection");
	}
	if (!input.empty() && effectiveType(input[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError(name + "() requires a String input");
	}
	if (arg.size() > 1) {
		throw FHIRPathSpecError(name + "() requires a single String argument");
	}
	if (!arg.empty() && effectiveType(arg[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError(name + "() requires a single String argument");
	}
}

// Helper: evaluate function argument with chain scope isolation
FPCollection Evaluator::evalArgIsolated(const ASTNode &arg_node, const FPCollection &ctx, yyjson_doc *doc) {
	auto saved_chain = chain_defined_vars_;
	chain_defined_vars_.clear();
	auto result = eval(arg_node, ctx, doc);
	chain_defined_vars_ = saved_chain;
	return result;
}

FPCollection Evaluator::evalFunction(const ASTNode &node, const FPCollection &input, yyjson_doc *doc, const FPCollection *outer_input) {
	const auto &name = node.name;

	// Factory method dispatch
	if (!input.empty() && input[0].type == FPValue::Type::String && input[0].string_val == "__fhirpath_factory__") {
		return evalFactoryMethod(node, doc);
	}

	const size_t arg_count = node.children.size();
	if ((name == "single" || name == "first" || name == "last" || name == "tail") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if (name == "not" && arg_count != 0) {
		throw FHIRPathSpecError("not() takes no arguments");
	}
	if ((name == "skip" || name == "take" || name == "intersect" ||
	     name == "exclude" || name == "union") && arg_count != 1) {
		throw FHIRPathSpecError(name + "() takes exactly 1 argument");
	}
	if (name == "combine" && !(arg_count == 1 || arg_count == 2)) {
		throw FHIRPathSpecError("combine() takes 1 or 2 arguments");
	}
	if ((name == "indexOf" || name == "startsWith" || name == "endsWith" || name == "contains") &&
	    arg_count != 1) {
		throw FHIRPathSpecError(name + "() takes exactly 1 argument");
	}
	if (name == "substring" && !(arg_count == 1 || arg_count == 2)) {
		throw FHIRPathSpecError("substring() takes 1 or 2 arguments");
	}
	if ((name == "upper" || name == "lower" || name == "trim" || name == "length" || name == "toChars") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if (name == "matches" && !(arg_count == 1 || arg_count == 2)) {
		throw FHIRPathSpecError("matches() takes 1 or 2 arguments");
	}
	if (name == "replace" && arg_count != 2) {
		throw FHIRPathSpecError(name + "() takes exactly 2 arguments");
	}
	if (name == "join" && arg_count > 1) {
		throw FHIRPathSpecError("join() takes at most 1 argument");
	}
	if ((name == "split" || name == "encode" || name == "decode" || name == "escape" ||
	     name == "unescape") && arg_count != 1) {
		// v0.0.33 QA-D01-004: signatures are split(separator: String),
		// encode(format: String), decode(format: String),
		// escape(target: String), unescape(target: String).
		throw FHIRPathSpecError(name + "() takes exactly 1 argument");
	}
	if (name == "replaceMatches" && !(arg_count == 2 || arg_count == 3)) {
		throw FHIRPathSpecError("replaceMatches() takes 2 or 3 arguments");
	}
	if (name == "iif" && !(arg_count == 2 || arg_count == 3)) {
		throw FHIRPathSpecError("iif() takes 2 or 3 arguments");
	}
	if (name == "aggregate" && !(arg_count == 1 || arg_count == 2)) {
		throw FHIRPathSpecError("aggregate() takes 1 or 2 arguments");
	}
	if (name == "where" && arg_count != 1) {
		throw FHIRPathSpecError("where() takes exactly 1 criteria argument");
	}
	if ((name == "empty" || name == "count" || name == "distinct" || name == "isDistinct" ||
	     name == "hasValue" ||
	     name == "allTrue" || name == "anyTrue" || name == "allFalse" || name == "anyFalse") &&
	    arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if (name == "exists" && arg_count > 1) {
		throw FHIRPathSpecError("exists() takes at most 1 criteria argument");
	}
	if ((name == "all" || name == "subsetOf" || name == "supersetOf") && arg_count != 1) {
		throw FHIRPathSpecError(name + "() takes exactly 1 argument");
	}
	if ((name == "toBoolean" || name == "toInteger") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if (name == "toDecimal" && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if ((name == "toDate" || name == "toDateTime") && arg_count > 1) {
		throw FHIRPathSpecError(name + "() takes at most 1 argument");
	}
	if ((name == "toString" || name == "toTime" ||
	     name == "convertsToString" || name == "convertsToTime") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if ((name == "toQuantity" || name == "convertsToQuantity") && arg_count > 1) {
		throw FHIRPathSpecError(name + "() takes at most 1 argument");
	}
	if ((name == "convertsToBoolean" || name == "convertsToInteger") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if (name == "convertsToDecimal" && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if ((name == "convertsToDate" || name == "convertsToDateTime") && arg_count > 1) {
		throw FHIRPathSpecError(name + "() takes at most 1 argument");
	}
	if ((name == "abs" || name == "ceiling" || name == "exp" || name == "floor" ||
	     name == "ln" || name == "sqrt" || name == "truncate") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if ((name == "log" || name == "power") && arg_count != 1) {
		throw FHIRPathSpecError(name + "() takes exactly 1 argument");
	}
	if (name == "round" && !(arg_count == 0 || arg_count == 1)) {
		throw FHIRPathSpecError("round() takes 0 or 1 arguments");
	}
	if ((name == "children" || name == "descendants" || name == "now" ||
	     name == "today" || name == "timeOfDay") && arg_count != 0) {
		throw FHIRPathSpecError(name + "() takes no arguments");
	}
	if (name == "trace" && !(arg_count == 1 || arg_count == 2)) {
		throw FHIRPathSpecError("trace() takes 1 or 2 arguments");
	}
	if (name == "defineVariable" && !(arg_count == 1 || arg_count == 2)) {
		throw FHIRPathSpecError("defineVariable() takes 1 or 2 arguments");
	}

	// Singleton Enforcement (FHIRPath 5.2, 5.3, 5.4)
	if (input.size() > 1) {
		if (name == "indexOf" || name == "substring" || name == "startsWith" || name == "endsWith" || 
		    name == "contains" || name == "upper" || name == "lower" || name == "trim" || name == "replace" ||
		    name == "matches" || name == "replaceMatches" || name == "length" || name == "toChars" ||
		    name == "abs" || name == "ceiling" || name == "exp" || name == "floor" || name == "ln" || 
		    name == "log" || name == "power" || name == "round" || name == "sqrt" || name == "truncate" ||
		    name == "toInteger" || name == "toDecimal" || name == "toString" || name == "toDate" || 
		    name == "toDateTime" || name == "toTime" || name == "toQuantity" || name == "toBoolean" ||
		    name == "convertsToInteger" || name == "convertsToDecimal" || name == "convertsToString" || 
		    name == "convertsToDate" || name == "convertsToDateTime" || name == "convertsToTime" || 
		    name == "convertsToQuantity" || name == "convertsToBoolean" || name == "iif" ||
		    name == "split" || name == "encode" || name == "decode" || name == "escape" ||
		    name == "unescape" || name == "precision") {
			throw FHIRPathSpecError(name + "() requires a single item input collection");
		}
	}

	// No-argument functions
	if (name == "count") {
		return fn_count(input);
	}
	if (name == "first") {
		return fn_first(input);
	}
	if (name == "last") {
		return fn_last(input);
	}
	if (name == "single") {
		return fn_single(input);
	}
	if (name == "empty") {
		return fn_empty(input);
	}
	if (name == "hasValue") {
		return fn_hasValue(input);
	}
	if (name == "not") {
		return fn_not(input);
	}
	if (name == "where") {
		return evalWhere(node, input, doc);
	}
	// Bare no-source form `exists([criteria])`: the method form
	// `source.exists(...)` is parsed as NodeType::ExistsCall and goes through
	// evalExists at the NodeType switch above; the bare form falls through
	// here. Per FHIRPath §5.1.2 the no-arg form is equivalent to
	// `count() > 0`, so dispatch through evalExists to keep parity.
	if (name == "exists") {
		return evalExists(node, input, doc);
	}
	if (name == "allTrue") {
		return fn_allTrue(input);
	}
	if (name == "anyTrue") {
		return fn_anyTrue(input);
	}
	if (name == "allFalse") {
		return fn_allFalse(input);
	}
	if (name == "anyFalse") {
		return fn_anyFalse(input);
	}
	if (name == "length") {
		return fn_length(input);
	}
	if (name == "upper") {
		return fn_upper(input);
	}
	if (name == "lower") {
		return fn_lower(input);
	}
	if (name == "trim") {
		return fn_trim(input);
	}
	if (name == "toInteger") {
		return fn_toInteger(input);
	}
	if (name == "toDecimal") {
		return fn_toDecimal(input);
	}
	if (name == "toString") {
		return fn_toString(input);
	}
	if (name == "toDate" || name == "toDateTime") {
		std::string format;
		if (!node.children.empty()) {
			// v0.0.33 round 2 (QA-D01-005): §4.4.1 "If a single-input
			// operator or function is passed an empty collection as an
			// argument, the result is an empty collection" — whatever the
			// input type. The format itself is only read for a String input
			// (the Python engine's `_format_argument`, QA-14-002).
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			if (arg.empty()) return {};
			if (!input.empty() && effectiveType(input[0]) == FPValue::Type::String) {
				if (arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
					throw FHIRPathSpecError(name + "() format argument must be a single String");
				}
				format = toString(arg[0]);
			}
		}
		return name == "toDate" ? fn_toDate(input, format) : fn_toDateTime(input, format);
	}
	if (name == "toBoolean") {
		return fn_toBoolean(input);
	}
	if (name == "toQuantity") {
		std::string to_unit;
		if (!node.children.empty()) {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			if (arg.empty()) return {};
			if (arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("toQuantity() unit argument must be a single String");
			}
			to_unit = toString(arg[0]);
		}
		return fn_toQuantity(input, to_unit);
	}
	if (name == "abs") {
		return fn_abs(input);
	}
	if (name == "ceiling") {
		return fn_ceiling(input);
	}
	if (name == "floor") {
		return fn_floor(input);
	}
	if (name == "sqrt") {
		return fn_sqrt(input);
	}
	if (name == "truncate") {
		return fn_truncate(input);
	}
	if (name == "distinct") {
		return fn_distinct(input);
	}
	if (name == "trace") {
		FPCollection label_ctx = outer_input ? *outer_input : input;
		auto label = evalArgIsolated(*node.children[0], label_ctx, doc);
		// QA-D02-007 (v0.0.30): §5.9.1 imposes no constraint on the name, and
		// §4.4.1 propagates the INPUT unchanged; an empty label
		// (`trace({})`, `trace(missing)`) is only a missing log line.
		if (!label.empty() &&
		    (label.size() > 1 || effectiveType(label[0]) != FPValue::Type::String)) {
			throw FHIRPathSpecError("trace() name argument must be a single String");
		}
		if (node.children.size() == 2) {
			auto saved_chain_vars = chain_defined_vars_;
			auto saved_defined_vars = defined_variables_;
			int64_t saved_index = index_context_;
			try {
				for (size_t i = 0; i < input.size(); i++) {
					chain_defined_vars_ = saved_chain_vars;
					defined_variables_ = saved_defined_vars;
					index_context_ = static_cast<int64_t>(i);
					FPCollection single = {input[i]};
					(void)evalArgIsolated(*node.children[1], single, doc);
				}
			} catch (const std::exception &) {
				chain_defined_vars_ = saved_chain_vars;
				defined_variables_ = saved_defined_vars;
				index_context_ = saved_index;
				throw;
			}
			chain_defined_vars_ = saved_chain_vars;
			defined_variables_ = saved_defined_vars;
			index_context_ = saved_index;
		}
		return fn_trace(input);
	}
	if (name == "tail") {
		return fn_tail(input);
	}
	if (name == "join" && node.children.empty()) {
		// v0.0.33 QA-D01-002: the zero-argument form takes the same guards
		// as the separator form (fn_join) — it used to coerce every item via
		// toString and to return '' for an empty input.
		return fn_join(input, nullptr);
	}
	if (name == "empty_collection") {
		return {};
	}
	if (name == "children") {
		return fn_children(input);
	}
	if (name == "descendants") {
		return fn_descendants(input);
	}
	if (name == "convertsToBoolean") {
		return fn_convertsToBoolean(input);
	}
	if (name == "convertsToInteger") {
		return fn_convertsToInteger(input);
	}
	if (name == "convertsToDecimal") {
		return fn_convertsToDecimal(input);
	}
	if (name == "convertsToString") {
		return fn_convertsToString(input);
	}
	if (name == "convertsToDate" || name == "convertsToDateTime") {
		std::string format;
		if (!node.children.empty()) {
			// §4.4.1: an empty argument gives an empty result (as toDate/toDateTime).
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			if (arg.empty()) return {};
			if (!input.empty() && effectiveType(input[0]) == FPValue::Type::String) {
				if (arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
					throw FHIRPathSpecError(name + "() format argument must be a single String");
				}
				format = toString(arg[0]);
			}
		}
		return name == "convertsToDate" ? fn_convertsToDate(input, format)
		                                : fn_convertsToDateTime(input, format);
	}
	if (name == "convertsToTime") {
		return fn_convertsToTime(input);
	}
	if (name == "convertsToQuantity") {
		std::string to_unit;
		if (!node.children.empty()) {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			if (arg.empty()) return {};
			if (arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("convertsToQuantity() unit argument must be a single String");
			}
			to_unit = toString(arg[0]);
		}
		return fn_convertsToQuantity(input, to_unit);
	}
	if (name == "toTime") {
		return fn_toTime(input);
	}
	if (name == "type") {
		if (!node.children.empty()) {
			throw FHIRPathSpecError("type() takes no arguments");
		}
		if (input.empty()) return {};
		FPCollection result;
		for (const auto &val : input) {
			auto t = effectiveType(val);
			std::string ns, nm;
			bool is_fhir = (val.type == FPValue::Type::JsonVal);
			if (is_fhir && !val.fhir_type.empty()) {
				ns = "FHIR";
				nm = normalizeFHIRChoiceTypeName(val.fhir_type);
			} else {
				switch (t) {
				case FPValue::Type::Boolean:
					if (is_fhir) { ns = "FHIR"; nm = "boolean"; } else { ns = "System"; nm = "Boolean"; }
					break;
				case FPValue::Type::Integer:
					if (is_fhir) { ns = "FHIR"; nm = "integer"; } else { ns = "System"; nm = "Integer"; }
					break;
				case FPValue::Type::Decimal:
					if (is_fhir) { ns = "FHIR"; nm = "decimal"; } else { ns = "System"; nm = "Decimal"; }
					break;
				case FPValue::Type::String:
					if (is_fhir) {
						ns = "FHIR";
						const char *actual_type = fhirFieldType(val.field_name);
						nm = actual_type ? actual_type : "string";
					} else {
						ns = "System";
						nm = "String";
					}
					break;
				case FPValue::Type::Date:
					if (is_fhir) { ns = "FHIR"; nm = "date"; } else { ns = "System"; nm = "Date"; }
					break;
				case FPValue::Type::DateTime:
					if (is_fhir) { ns = "FHIR"; nm = "dateTime"; } else { ns = "System"; nm = "DateTime"; }
					break;
				case FPValue::Type::Time:
					if (is_fhir) { ns = "FHIR"; nm = "time"; } else { ns = "System"; nm = "Time"; }
					break;
				case FPValue::Type::Quantity:
					ns = "System"; nm = "Quantity";
					break;
				default:
					if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_obj(val.json_val)) {
						yyjson_val *rt = yyjson_obj_get(val.json_val, "resourceType");
						if (rt && yyjson_is_str(rt)) {
							ns = "FHIR";
							nm = yyjson_get_str(rt);
						} else if (yyjson_obj_get(val.json_val, "reference")) {
							ns = "FHIR";
							nm = "Reference";
						} else if (yyjson_obj_get(val.json_val, "contentType")) {
							ns = "FHIR";
							nm = "Attachment";
						} else if (val.field_name == "name") {
							ns = "FHIR";
							nm = "HumanName";
						} else if (val.field_name == "address") {
							ns = "FHIR";
							nm = "Address";
						} else if (val.field_name == "identifier") {
							ns = "FHIR";
							nm = "Identifier";
						} else if (val.field_name == "telecom") {
							ns = "FHIR";
							nm = "ContactPoint";
						} else {
							ns = "FHIR";
							// v0.0.33 QA-D01-003: one inference for is/as/ofType/
							// type(): the R4 model's element-name candidates
							// narrowed by the object's keys, else the former
							// field-name rules and structural heuristic
							// (inferredFHIRComplexType). A `code` object is
							// CodeableConcept OR Coding in the model, so its
							// keys decide now.
							//
							// Match the Python fallback's value-based inference:
							// unknown objects report FHIR.object, not BackboneElement.
							nm = inferredFHIRComplexType(val.json_val, val.field_name);
						}
					}
					// An object the model and the heuristics cannot name is
					// still an object: the Python fallback's value-based
					// inference reports FHIR.object (the type() name was
					// empty for a `name` element of a JSON-typed column).
					if (nm.empty() && yyjson_is_obj(val.json_val)) {
						nm = "object";
					}
					break;
				}
			}
			std::string json_str = "{\"name\":\"" + escapeJsonString(nm) + "\",\"namespace\":\"" + escapeJsonString(ns) + "\"}";
			yyjson_doc *type_doc = yyjson_read(json_str.c_str(), json_str.size(), 0);
			if (type_doc) {
				owned_docs_.push_back(type_doc);
				yyjson_val *type_root = yyjson_doc_get_root(type_doc);
				result.push_back(FPValue::FromJson(type_root));
			}
		}
		return result;
	}
	if (name == "conformsTo") {
		if (node.children.empty()) return {};
		FPCollection arg_ctx = outer_input ? *outer_input : input;
		auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
		if (arg.empty() || input.empty()) return {};
		std::string profile = toString(arg[0]);
		for (const auto &item : input) {
			if (item.type == FPValue::Type::JsonVal && item.json_val && yyjson_is_obj(item.json_val)) {
				yyjson_val *rt = yyjson_obj_get(item.json_val, "resourceType");
				if (rt && yyjson_is_str(rt)) {
					std::string rtype = yyjson_get_str(rt);
					auto lastSlash = profile.rfind('/');
					if (lastSlash != std::string::npos) {
						std::string profileType = profile.substr(lastSlash + 1);
						if (rtype == profileType) return {FPValue::FromBoolean(true)};
						// Known FHIR StructureDefinition URL format - we can determine it's a different type
						if (profile.find("hl7.org/fhir/StructureDefinition/") != std::string::npos) {
							return {FPValue::FromBoolean(false)};
						}
					}
				}
			}
		}
		return {};
	}
	if (name == "htmlChecks" || name == "htmlChecks2") {
		if (input.empty()) return {};
		std::string html = toString(input[0]);
		static const char* blocked_tags[] = {
			"script", "style", "iframe", "object", "embed", "applet",
			"form", "input", "button", "select", "textarea",
			"frame", "frameset", "link", "meta", "base", NULL
		};
		bool valid = true;
		for (size_t pos = 0; pos < html.size() && valid; pos++) {
			if (html[pos] == '<' && pos + 1 < html.size() && html[pos+1] != '/' && html[pos+1] != '!') {
				size_t start = pos + 1;
				size_t end = start;
				while (end < html.size() && html[end] != ' ' && html[end] != '>' && html[end] != '/' && html[end] != '\t' && html[end] != '\n') {
					end++;
				}
				std::string tag;
				for (size_t j = start; j < end; j++) {
					tag += (char)std::tolower((unsigned char)html[j]);
				}
				for (int k = 0; blocked_tags[k]; k++) {
					if (tag == blocked_tags[k]) {
						valid = false;
						break;
					}
				}
				if (valid && end < html.size()) {
					size_t attr_end = html.find('>', end);
					if (attr_end != std::string::npos) {
						std::string attrs = html.substr(end, attr_end - end);
						std::string lower_attrs;
						for (size_t j = 0; j < attrs.size(); j++) {
							lower_attrs += (char)std::tolower((unsigned char)attrs[j]);
						}
						size_t opos = 0;
						while ((opos = lower_attrs.find(" on", opos)) != std::string::npos) {
							size_t eq = lower_attrs.find('=', opos + 3);
							if (eq != std::string::npos) {
								bool is_attr = true;
								for (size_t j = opos + 3; j < eq; j++) {
									if (!std::isalpha((unsigned char)lower_attrs[j])) {
										is_attr = false;
										break;
									}
								}
								if (is_attr && eq > opos + 3) {
									valid = false;
									break;
								}
							}
							opos += 3;
						}
					}
				}
			}
		}
		return {FPValue::FromBoolean(valid)};
	}
	if (name == "getValue") {
		// Returns the FHIR primitive value
		if (input.empty()) return {};
		return input;
	}
	if (name == "getResourceKey") {
		if (!node.children.empty()) {
			throw FHIRPathSpecError("getResourceKey() takes no arguments");
		}
		FPCollection result;
		for (const auto &item : input) {
			if (item.type != FPValue::Type::JsonVal || !item.json_val || !yyjson_is_obj(item.json_val)) {
				continue;
			}
			yyjson_val *resource_type = yyjson_obj_get(item.json_val, "resourceType");
			yyjson_val *id = yyjson_obj_get(item.json_val, "id");
			if (resource_type && yyjson_is_str(resource_type) && id && yyjson_is_str(id)) {
				result.push_back(FPValue::FromString(
				    std::string(yyjson_get_str(resource_type)) + "/" + yyjson_get_str(id)));
			}
		}
		return result;
	}
	if (name == "getReferenceKey") {
		if (node.children.size() > 1) {
			throw FHIRPathSpecError("getReferenceKey() takes at most one type argument");
		}
		std::string type_filter;
		if (!node.children.empty()) {
			type_filter = typeNameFromSpecifierNode(*node.children[0]);
			fn_isType({}, type_filter);
			auto dot_pos = type_filter.find('.');
			if (dot_pos != std::string::npos) {
				type_filter = type_filter.substr(dot_pos + 1);
			}
			if (type_filter.size() >= 2 && type_filter.front() == '`' && type_filter.back() == '`') {
				type_filter = type_filter.substr(1, type_filter.size() - 2);
			}
		}
		FPCollection result;
		for (const auto &item : input) {
			if (item.type != FPValue::Type::JsonVal || !item.json_val || !yyjson_is_obj(item.json_val)) {
				continue;
			}
			yyjson_val *reference = yyjson_obj_get(item.json_val, "reference");
			if (!reference || !yyjson_is_str(reference)) {
				continue;
			}
			std::string ref = yyjson_get_str(reference);
			if (!type_filter.empty() && ref.find(type_filter + "/") != 0) {
				continue;
			}
			result.push_back(FPValue::FromString(ref));
		}
		return result;
	}
	if (name == "checkModifiers") {
		if (input.empty()) return {};
		std::vector<std::string> allowed;
		for (size_t ci = 0; ci < node.children.size(); ci++) {
			auto child_result = eval(*node.children[ci], input, doc);
			for (const auto &a : child_result) {
				allowed.push_back(toString(a));
			}
		}
		for (const auto &item : input) {
			if (item.type == FPValue::Type::JsonVal && item.json_val && yyjson_is_obj(item.json_val)) {
				yyjson_val *mod_ext = yyjson_obj_get(item.json_val, "modifierExtension");
				if (mod_ext && yyjson_is_arr(mod_ext)) {
					size_t idx3, max3;
					yyjson_val *ext;
					yyjson_arr_foreach(mod_ext, idx3, max3, ext) {
						yyjson_val *url_val = yyjson_obj_get(ext, "url");
						if (url_val && yyjson_is_str(url_val)) {
							std::string url = yyjson_get_str(url_val);
							bool found = false;
							for (const auto &a : allowed) {
								if (a == url) { found = true; break; }
							}
							if (!found) {
								throw FHIRPathSpecError("Unknown modifier extension: " + url);
							}
						}
					}
				}
			}
		}
		return input;
	}
	if (name == "hasTemplateIdOf") {
		if (input.empty()) return {};
		if (node.children.empty()) return {};
		auto arg_result = eval(*node.children[0], input, doc);
		if (arg_result.empty()) return {};
		std::string profile_url = toString(arg_result[0]);

		for (size_t i = 0; i < input.size(); i++) {
			const auto &item = input[i];
			if (item.type != FPValue::Type::JsonVal || !item.json_val || !yyjson_is_obj(item.json_val))
				continue;

			// Check explicit templateId field
			yyjson_val *tmpl_arr = yyjson_obj_get(item.json_val, "templateId");
			if (tmpl_arr) {
				if (yyjson_is_arr(tmpl_arr)) {
					size_t idx4, max4;
					yyjson_val *tmpl;
					yyjson_arr_foreach(tmpl_arr, idx4, max4, tmpl) {
						if (yyjson_is_obj(tmpl)) {
							yyjson_val *root_val = yyjson_obj_get(tmpl, "root");
							if (!root_val) root_val = yyjson_obj_get(tmpl, "@root");
							if (root_val && yyjson_is_str(root_val) && std::string(yyjson_get_str(root_val)) == profile_url) {
								return {FPValue::FromBoolean(true)};
							}
						} else if (yyjson_is_str(tmpl)) {
							if (std::string(yyjson_get_str(tmpl)) == profile_url) {
								return {FPValue::FromBoolean(true)};
							}
						}
					}
				} else if (yyjson_is_obj(tmpl_arr)) {
					yyjson_val *root_val = yyjson_obj_get(tmpl_arr, "root");
					if (!root_val) root_val = yyjson_obj_get(tmpl_arr, "@root");
					if (root_val && yyjson_is_str(root_val) && std::string(yyjson_get_str(root_val)) == profile_url) {
						return {FPValue::FromBoolean(true)};
					}
				}
			}

			// Structural matching fallback for known CDA types
			if (profile_url.find("ContinuityofCareDocumentCCD") != std::string::npos) {
				yyjson_val *rt = yyjson_obj_get(item.json_val, "resourceType");
				bool is_clinical_doc = (rt && yyjson_is_str(rt) && std::string(yyjson_get_str(rt)) == "ClinicalDocument");
				if (is_clinical_doc) {
					bool has_component = yyjson_obj_get(item.json_val, "component") != nullptr;
					bool has_record_target = yyjson_obj_get(item.json_val, "recordTarget") != nullptr;
					bool has_title = yyjson_obj_get(item.json_val, "title") != nullptr;
					if (has_component && has_record_target && has_title) {
						return {FPValue::FromBoolean(true)};
					}
				}
			}
		}
		return {FPValue::FromBoolean(false)};
	}
	if (name == "isDistinct") {
		return fn_isDistinct(input);
	}
	if (name == "resolve") {
		if (input.empty()) return {};
		FPCollection result;
		for (size_t idx = 0; idx < input.size(); idx++) {
			const auto &item = input[idx];
			std::string ref;
			if (item.type == FPValue::Type::JsonVal && item.json_val && yyjson_is_obj(item.json_val)) {
				yyjson_val *ref_val = yyjson_obj_get(item.json_val, "reference");
				if (ref_val && yyjson_is_str(ref_val)) {
					ref = yyjson_get_str(ref_val);
				}
			} else if (item.type == FPValue::Type::String) {
				ref = item.string_val;
			} else if (item.type == FPValue::Type::JsonVal && item.json_val && yyjson_is_str(item.json_val)) {
				ref = yyjson_get_str(item.json_val);
			}
			if (ref.empty()) continue;

			if (ref[0] == '#') {
				// Contained reference
				std::string target_id = ref.substr(1);
				if (resource_context_ && yyjson_is_obj(resource_context_)) {
					yyjson_val *contained = yyjson_obj_get(resource_context_, "contained");
					if (contained && yyjson_is_arr(contained)) {
						size_t ci, cmax;
						yyjson_val *cres;
						yyjson_arr_foreach(contained, ci, cmax, cres) {
							if (yyjson_is_obj(cres)) {
								yyjson_val *id_val = yyjson_obj_get(cres, "id");
								if (id_val && yyjson_is_str(id_val) &&
								    std::string(yyjson_get_str(id_val)) == target_id) {
									result.push_back(FPValue::FromJson(cres));
									break;
								}
							}
						}
					}
				}
			} else if (ref.find('/') != std::string::npos) {
				// Bundle reference: Type/id or full URL
				std::string ref_type, ref_id;
				size_t slash = ref.rfind('/');
				ref_id = ref.substr(slash + 1);
				std::string before_slash = ref.substr(0, slash);
				size_t prev_slash = before_slash.rfind('/');
				if (prev_slash != std::string::npos) {
					ref_type = before_slash.substr(prev_slash + 1);
				} else {
					ref_type = before_slash;
				}

				if (resource_context_ && yyjson_is_obj(resource_context_)) {
					yyjson_val *rt = yyjson_obj_get(resource_context_, "resourceType");
					if (rt && yyjson_is_str(rt) && std::string(yyjson_get_str(rt)) == "Bundle") {
						yyjson_val *entries = yyjson_obj_get(resource_context_, "entry");
						if (entries && yyjson_is_arr(entries)) {
							size_t ei, emax;
							yyjson_val *entry;
							bool found = false;
							yyjson_arr_foreach(entries, ei, emax, entry) {
								if (!yyjson_is_obj(entry)) continue;
								yyjson_val *eres = yyjson_obj_get(entry, "resource");
								if (!eres || !yyjson_is_obj(eres)) continue;
								yyjson_val *ert = yyjson_obj_get(eres, "resourceType");
								yyjson_val *eid = yyjson_obj_get(eres, "id");
								if (ert && yyjson_is_str(ert) && eid && yyjson_is_str(eid)) {
									if (std::string(yyjson_get_str(ert)) == ref_type &&
									    std::string(yyjson_get_str(eid)) == ref_id) {
										result.push_back(FPValue::FromJson(eres));
										found = true;
										break;
									}
								}
								if (!found) {
									yyjson_val *full_url = yyjson_obj_get(entry, "fullUrl");
									if (full_url && yyjson_is_str(full_url) &&
									    std::string(yyjson_get_str(full_url)) == ref) {
										result.push_back(FPValue::FromJson(eres));
										found = true;
										break;
									}
								}
							}
						}
					}
				}
			}
		}
		return result;
	}
	if (name == "sort") {
		if (node.children.empty()) {
			std::vector<const ASTNode *> empty_criteria;
			return fn_sort(empty_criteria, input, doc);
		}
	}
	if (name == "toChars") {
		if (input.empty()) return {};
		if (input.size() > 1) {
			throw FHIRPathSpecError("toChars() requires a single item input");
		}
		if (effectiveType(input[0]) != FPValue::Type::String) {
			throw FHIRPathSpecError("toChars() requires a String input");
		}
		std::string s = toString(input[0]);
		FPCollection result;
		size_t byte = 0;
		while (byte < s.size()) {
			unsigned char c = static_cast<unsigned char>(s[byte]);
			size_t char_bytes;
			if (c < 0x80)      char_bytes = 1;
			else if (c < 0xE0) char_bytes = 2;
			else if (c < 0xF0) char_bytes = 3;
			else               char_bytes = 4;
			result.push_back(FPValue::FromString(s.substr(byte, char_bytes)));
			byte += char_bytes;
		}
		return result;
	}
	// FHIRPath §5.9.2 now()/today()/timeOfDay(): the evaluation request
	// timestamp (FHIR4-167; extensions/common/evaluation_request.hpp) - the
	// fixed timestamp when one is set, else the live clock - rendered at the
	// request's offset.  One instant per evaluation (currentTime() caches), so
	// now() = now() within an expression.  Second precision, as before.
	if (name == "now" || name == "today" || name == "timeOfDay") {
		const auto c = fhir4ds::evaluation_now_components(currentTime() * 1000);
		char buf[64];
		FPValue v;
		if (name == "now") {
			std::snprintf(buf, sizeof(buf), "%04d-%02u-%02uT%02u:%02u:%02u", c.year, c.month, c.day, c.hour, c.minute,
			              c.second);
			v.type = FPValue::Type::DateTime;
			v.string_val = std::string(buf) + fhir4ds::evaluation_offset_suffix();
		} else if (name == "today") {
			std::snprintf(buf, sizeof(buf), "%04d-%02u-%02u", c.year, c.month, c.day);
			v.type = FPValue::Type::Date;
			v.string_val = buf;
		} else {
			std::snprintf(buf, sizeof(buf), "%02u:%02u:%02u.000", c.hour, c.minute, c.second);
			v.type = FPValue::Type::Time;
			v.string_val = buf;
		}
		return {v};
	}

	// Date/DateTime component extraction functions
	if (name == "yearOf" || name == "monthOf" || name == "dayOf" ||
	    name == "hourOf" || name == "minuteOf" || name == "secondOf" || name == "millisecondOf" ||
	    name == "timezoneOffsetOf") {
		// These are singleton functions - return empty for non-singleton input
		if (input.size() != 1) return {};
		auto &item = input[0];
		std::string dt_str;
		auto t = effectiveType(item);
		if (t == FPValue::Type::Date || t == FPValue::Type::DateTime || t == FPValue::Type::Time || t == FPValue::Type::String) {
			dt_str = toString(item);
		} else return {};
		if (dt_str.empty()) return {};

		// Strip leading 'T' for time values
		std::string time_str = dt_str;
		if (t == FPValue::Type::Time && !time_str.empty() && time_str[0] == 'T') {
			time_str = time_str.substr(1);
		}

		if (name == "yearOf") {
			if (t == FPValue::Type::Time) return {};
			if (dt_str.size() >= 4) return {FPValue::FromInteger(std::stoi(dt_str.substr(0, 4)))};
		} else if (name == "monthOf") {
			if (t == FPValue::Type::Time) return {};
			if (dt_str.size() >= 7) return {FPValue::FromInteger(std::stoi(dt_str.substr(5, 2)))};
		} else if (name == "dayOf") {
			if (t == FPValue::Type::Time) return {};
			if (dt_str.size() >= 10) return {FPValue::FromInteger(std::stoi(dt_str.substr(8, 2)))};
		} else if (name == "hourOf") {
			if (t == FPValue::Type::Time) {
				if (time_str.size() >= 2) return {FPValue::FromInteger(std::stoi(time_str.substr(0, 2)))};
			} else {
				auto tpos = dt_str.find('T');
				if (tpos != std::string::npos && dt_str.size() >= tpos + 3)
					return {FPValue::FromInteger(std::stoi(dt_str.substr(tpos + 1, 2)))};
			}
		} else if (name == "minuteOf") {
			if (t == FPValue::Type::Time) {
				if (time_str.size() >= 5) return {FPValue::FromInteger(std::stoi(time_str.substr(3, 2)))};
			} else {
				auto tpos = dt_str.find('T');
				if (tpos != std::string::npos && dt_str.size() >= tpos + 6)
					return {FPValue::FromInteger(std::stoi(dt_str.substr(tpos + 4, 2)))};
			}
		} else if (name == "secondOf") {
			if (t == FPValue::Type::Time) {
				if (time_str.size() >= 8) return {FPValue::FromInteger(std::stoi(time_str.substr(6, 2)))};
			} else {
				auto tpos = dt_str.find('T');
				if (tpos != std::string::npos && dt_str.size() >= tpos + 9)
					return {FPValue::FromInteger(std::stoi(dt_str.substr(tpos + 7, 2)))};
			}
		} else if (name == "millisecondOf") {
			std::string search_str = (t == FPValue::Type::Time) ? time_str : dt_str;
			if (t != FPValue::Type::Time) {
				auto tpos = dt_str.find('T');
				if (tpos == std::string::npos) return {};
				search_str = dt_str.substr(tpos);
			}
			auto dotpos = search_str.find('.');
			if (dotpos != std::string::npos) {
				std::string ms_str;
				for (size_t i = dotpos + 1; i < search_str.size() && std::isdigit((unsigned char)search_str[i]); ++i)
					ms_str += search_str[i];
				while (ms_str.size() < 3) ms_str += '0';
				ms_str = ms_str.substr(0, 3);
				return {FPValue::FromInteger(std::stoi(ms_str))};
			}
		} else if (name == "timezoneOffsetOf") {
			// Return timezone offset in minutes as a Decimal
			size_t search_start = 0;
			auto tpos = dt_str.find('T');
			if (tpos != std::string::npos) search_start = tpos;
			for (size_t i = search_start; i < dt_str.size(); ++i) {
				if (dt_str[i] == 'Z') {
					return {FPValue::FromDecimal(0.0)};
				} else if ((dt_str[i] == '+' || dt_str[i] == '-') && i > search_start) {
					std::string tz = dt_str.substr(i);
					int sign = (tz[0] == '-') ? -1 : 1;
					int hours = 0, minutes = 0;
					if (tz.size() >= 3) hours = std::stoi(tz.substr(1, 2));
					if (tz.size() >= 6) minutes = std::stoi(tz.substr(4, 2));
					return {FPValue::FromDecimal(sign * (hours * 60 + minutes))};
				}
			}
		}
		return {};
	}

	// exp() and ln() math functions
	if (name == "exp") {
		if (input.empty()) return {};
		auto &val = input[0];
		if (!isNumericType(val)) {
			throw FHIRPathSpecError("exp() requires a numeric input");
		}
		double n = getNumericValue(val);
		double result = std::exp(n);
		if (std::isnan(result) || std::isinf(result)) return {};
		// FP-11 HISTORIAN (2026-06-28): set source_text to shortest-round-
		// trip text and re-anchor decimal_val so the result matches the
		// Python fallback's `Decimal(format(math.exp(n), ".17g"))` shape
		// and `str(float)` precision. See normalizeDecimalMathSourceText.
		auto v = FPValue::FromDecimal(result);
		v.source_text = normalizeDecimalMathSourceText(v.decimal_val);
		return {v};
	}
	if (name == "ln") {
		if (input.empty()) return {};
		auto &val = input[0];
		if (!isNumericType(val)) {
			throw FHIRPathSpecError("ln() requires a numeric input");
		}
		double n = getNumericValue(val);
		if (n <= 0) return {};
		// FP-11 HISTORIAN (2026-06-28): set source_text to shortest-round-
		// trip text and re-anchor decimal_val so the result matches the
		// Python fallback's `str(math.log(n))` precision. See
		// normalizeDecimalMathSourceText.
		auto v = FPValue::FromDecimal(std::log(n));
		v.source_text = normalizeDecimalMathSourceText(v.decimal_val);
		return {v};
	}
	if (name == "log") {
		if (input.empty()) return {};
		FPCollection arg_ctx = outer_input ? *outer_input : input;
		auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
		if (arg.empty()) return {};
		if (arg.size() > 1) {
			throw FHIRPathSpecError("log() base argument requires a single item collection");
		}
		auto &logVal = input[0];
		auto &baseVal = arg[0];
		if (!isNumericType(logVal)) {
			throw FHIRPathSpecError("log() requires a numeric input");
		}
		if (!isNumericType(baseVal)) {
			throw FHIRPathSpecError("log() base argument must be numeric");
		}
		double val = getNumericValue(logVal);
		double base = getNumericValue(baseVal);
		if (val <= 0 || base <= 0 || base == 1.0) return {};
		// FP-11 HISTORIAN (2026-06-28): set source_text to shortest-round-
		// trip text and re-anchor decimal_val so the result matches the
		// Python fallback's `str(math.log(val)/math.log(base))` precision.
		// See normalizeDecimalMathSourceText.
		auto v = FPValue::FromDecimal(std::log(val) / std::log(base));
		v.source_text = normalizeDecimalMathSourceText(v.decimal_val);
		return {v};
	}

	// escape() and unescape() for HTML
	if (name == "escape") {
		if (input.empty()) return {};
		if (node.children.empty()) return {};
		auto arg = evalArgIsolated(*node.children[0], input, doc);
		if (arg.empty()) return {};
		// v0.0.33 QA-D01-004: escape(target: String) / unescape(target: String)
		// take single Strings on both sides (§5.6 preamble).
		requireStringFunctionOperands("escape", input, arg);
		std::string mode = toString(arg[0]);
		std::string s = toString(input[0]);
		if (mode == "html") {
			std::string result;
			for (size_t i = 0; i < s.size(); ++i) {
				switch (s[i]) {
				case '&': result += "&amp;"; break;
				case '<': result += "&lt;"; break;
				case '>': result += "&gt;"; break;
				case '"': result += "&quot;"; break;
				case '\'': result += "&#39;"; break;
				default: result += s[i]; break;
				}
			}
			return {FPValue::FromString(result)};
		}
		if (mode == "json") {
			std::string result;
			for (size_t i = 0; i < s.size(); ++i) {
				unsigned char c = static_cast<unsigned char>(s[i]);
				switch (c) {
				case '"':  result += "\\\""; break;
				case '\\': result += "\\\\"; break;
				case '\b': result += "\\b"; break;
				case '\f': result += "\\f"; break;
				case '\n': result += "\\n"; break;
				case '\r': result += "\\r"; break;
				case '\t': result += "\\t"; break;
				default:
					if (c < 0x20) {
						char buf[8];
						snprintf(buf, sizeof(buf), "\\u%04x", c);
						result += buf;
					} else {
						result += s[i];
					}
					break;
				}
			}
			return {FPValue::FromString(result)};
		}
		return {FPValue::FromString(s)};
	}
	if (name == "unescape") {
		if (input.empty()) return {};
		if (node.children.empty()) return {};
		auto arg = evalArgIsolated(*node.children[0], input, doc);
		if (arg.empty()) return {};
		// v0.0.33 QA-D01-004 (see escape()).
		requireStringFunctionOperands("unescape", input, arg);
		std::string mode = toString(arg[0]);
		std::string s = toString(input[0]);
		if (mode == "html") {
			std::string result;
			for (size_t i = 0; i < s.size(); ++i) {
				if (s[i] == '&') {
					if (s.compare(i, 4, "&lt;") == 0) { result += '<'; i += 3; }
					else if (s.compare(i, 4, "&gt;") == 0) { result += '>'; i += 3; }
					else if (s.compare(i, 5, "&amp;") == 0) { result += '&'; i += 4; }
					else if (s.compare(i, 6, "&quot;") == 0) { result += '"'; i += 5; }
					else if (s.compare(i, 5, "&#39;") == 0) { result += '\''; i += 4; }
					else if (s.compare(i, 6, "&apos;") == 0) { result += '\''; i += 5; }
					else result += s[i];
				} else {
					result += s[i];
				}
			}
			return {FPValue::FromString(result)};
		}
		if (mode == "json") {
			// FHIR4-58: reverse of escape('json') — the JSON string escape table
			// (`\"`, `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t`, `\uXXXX` with
			// surrogate pairs). Official fixtures testUnescapeJson2/3/4 pinned
			// this and the native path used to return its input unchanged. A
			// malformed escape keeps the input unchanged, mirroring the Python
			// authority's `json.JSONDecodeError -> return string` fallback.
			std::string result;
			bool ok = true;
			for (size_t i = 0; i < s.size() && ok; ++i) {
				unsigned char c = static_cast<unsigned char>(s[i]);
				if (c < 0x20) { ok = false; break; }  // raw control char: invalid JSON string
				if (c != '\\') { result += s[i]; continue; }
				if (i + 1 >= s.size()) { ok = false; break; }
				char e = s[i + 1];
				switch (e) {
				case '"': result += '"'; i += 1; break;
				case '\\': result += '\\'; i += 1; break;
				case '/': result += '/'; i += 1; break;
				case 'b': result += '\b'; i += 1; break;
				case 'f': result += '\f'; i += 1; break;
				case 'n': result += '\n'; i += 1; break;
				case 'r': result += '\r'; i += 1; break;
				case 't': result += '\t'; i += 1; break;
				case 'u': {
					if (i + 6 > s.size()) { ok = false; break; }
					long cp = 0;
					for (size_t k = 0; k < 4; k++) {
						char h = s[i + 2 + k];
						int v;
						if (h >= '0' && h <= '9') v = h - '0';
						else if (h >= 'a' && h <= 'f') v = h - 'a' + 10;
						else if (h >= 'A' && h <= 'F') v = h - 'A' + 10;
						else { ok = false; v = 0; }
						if (!ok) break;
						cp = cp * 16 + v;
					}
					if (!ok) break;
					i += 6;
					if (cp >= 0xD800 && cp <= 0xDBFF) {
						// high surrogate: a low surrogate must follow
						if (i + 6 > s.size() || s[i] != '\\' || s[i + 1] != 'u') { ok = false; break; }
						long lo = 0;
						for (size_t k = 0; k < 4; k++) {
							char h = s[i + 2 + k];
							int v;
							if (h >= '0' && h <= '9') v = h - '0';
							else if (h >= 'a' && h <= 'f') v = h - 'a' + 10;
							else if (h >= 'A' && h <= 'F') v = h - 'A' + 10;
							else { ok = false; v = 0; }
							if (!ok) break;
							lo = lo * 16 + v;
						}
						if (!ok) break;
						if (lo < 0xDC00 || lo > 0xDFFF) { ok = false; break; }
						cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
						i += 6;
					} else if (cp >= 0xDC00 && cp <= 0xDFFF) {
						ok = false;  // lone low surrogate
						break;
					}
					if (cp < 0x80) {
						result += static_cast<char>(cp);
					} else if (cp < 0x800) {
						result += static_cast<char>(0xC0 | (cp >> 6));
						result += static_cast<char>(0x80 | (cp & 0x3F));
					} else if (cp < 0x10000) {
						result += static_cast<char>(0xE0 | (cp >> 12));
						result += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
						result += static_cast<char>(0x80 | (cp & 0x3F));
					} else {
						result += static_cast<char>(0xF0 | (cp >> 18));
						result += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
						result += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
						result += static_cast<char>(0x80 | (cp & 0x3F));
					}
					// the loop's ++i advances past the last consumed hex digit
					i -= 1;
					break;
				}
				default:
					ok = false;
					break;
				}
			}
			return {FPValue::FromString(ok ? result : s)};
		}
		return {FPValue::FromString(s)};
	}

	// comparable() for quantities
	if (name == "comparable") {
		if (input.empty()) return {};
		if (node.children.empty()) return {};
		auto arg = evalArgIsolated(*node.children[0], input, doc);
		if (arg.empty()) return {FPValue::FromBoolean(false)};
		auto t1 = effectiveType(input[0]);
		auto t2 = effectiveType(arg[0]);
		// Two quantities are comparable if they have the same unit type
		if (t1 == FPValue::Type::Quantity && t2 == FPValue::Type::Quantity) {
			// For now, check if units are the same or convertible
			std::string u1, u2;
			if (input[0].type == FPValue::Type::Quantity) u1 = input[0].quantity_unit;
			if (arg[0].type == FPValue::Type::Quantity) u2 = arg[0].quantity_unit;
			// Simple: same unit = comparable
			if (u1 == u2) return {FPValue::FromBoolean(true)};
			// Check UCUM conversion table
			std::string b1, b2;
			convertQuantityToBase(input[0].quantity_value, u1, b1);
			convertQuantityToBase(arg[0].quantity_value, u2, b2);
			return {FPValue::FromBoolean(b1 == b2 && !b1.empty())};
		}
		return {FPValue::FromBoolean(false)};
	}

	if (name == "select") {
		if (node.children.size() != 1) {
			throw FHIRPathSpecError("select() takes exactly 1 projection argument");
		}
		auto saved_vars = defined_variables_;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto result = fn_select(*node.children[0], input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		return result;
	}
	if (name == "repeat") {
		if (node.children.size() != 1) {
			throw FHIRPathSpecError("repeat() takes exactly 1 projection argument");
		}
		auto saved_vars = defined_variables_;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto result = fn_repeat(*node.children[0], input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		return result;
	}
	if (name == "repeatAll") {
		if (node.children.size() != 1) {
			throw FHIRPathSpecError("repeatAll() takes exactly 1 projection argument");
		}
		auto saved_vars = defined_variables_;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto result = fn_repeat_all(*node.children[0], input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		return result;
	}

	// Single-argument functions
	if (!node.children.empty()) {
		if (name == "all") {
			return fn_all(*node.children[0], input, doc);
		}
		if (name == "trace") {
			return fn_trace(input);
		}
		if (name == "aggregate") {
			return fn_aggregate(node, input, doc, outer_input);
		}
		if (name == "sort") {
			// Collect all sort criteria
			std::vector<const ASTNode *> criteria;
			for (size_t i = 0; i < node.children.size(); i++) {
				criteria.push_back(&(*node.children[i]));
			}
			return fn_sort(criteria, input, doc);
		}
		if (name == "coalesce") {
			return fn_coalesce(node, input, doc);
		}

		if (name == "is") {
			if (node.children.size() != 1) {
				throw FHIRPathSpecError("is() takes exactly 1 type argument");
			}
			return fn_isType(input, typeNameFromSpecifierNode(*node.children[0]));
		}
		if (name == "as") {
			if (node.children.size() != 1) {
				throw FHIRPathSpecError("as() takes exactly 1 type argument");
			}
			return fn_asType(input, typeNameFromSpecifierNode(*node.children[0]));
		}
		// QA-D02-001 (v0.0.30): dispatch iif() BEFORE the generic eager
		// argument evaluation below. Evaluating node.children[0] against
		// outer_input broke every sourced `<expr>.iif($this ...)` whose
		// criterion threw on outer_input (e.g. `age.iif($this > 0, ...)`).
		if (name == "iif") {
			if (node.children.size() >= 2) {
				return fn_iif(*node.children[0], *node.children[1],
				              node.children.size() >= 3 ? node.children[2].get() : nullptr, input, doc);
			}
			return {};
		}

		if (name == "startsWith") {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			return fn_startsWith(input, arg);
		}
		if (name == "endsWith") {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			return fn_endsWith(input, arg);
		}
		if (name == "contains") {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			return fn_contains_fn(input, arg);
		}
		if (name == "indexOf") {
			// indexOf(substring) -> integer. Evaluate ordinary value arguments
			// against the outer focus for sourced calls such as s.indexOf(term).
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			if (arg.empty()) {
				return {};
			}
			if (arg.size() > 1) {
				throw FHIRPathSpecError("indexOf() requires a single substring argument");
			}
			auto arg_t = effectiveType(arg[0]);
			if (arg_t != FPValue::Type::String) {
				throw FHIRPathSpecError("indexOf() requires a String substring argument");
			}
			if (input.empty()) {
				return {};
			}
			if (input.size() > 1) {
				throw FHIRPathSpecError("indexOf() requires a single item input");
			}
			auto t = effectiveType(input[0]);
			if (t != FPValue::Type::String) {
				throw FHIRPathSpecError("indexOf() requires a String input");
			}
			std::string s = toString(input[0]);
			std::string sub = toString(arg[0]);
			auto pos = s.find(sub);
			if (pos == std::string::npos) {
				return {FPValue::FromInteger(-1)};
			}
			return {FPValue::FromInteger(static_cast<int64_t>(utf8ByteToChar(s, pos)))};
		}
		if (name == "substring") {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			if (node.children.size() >= 2) {
				auto length_arg = evalArgIsolated(*node.children[1], arg_ctx, doc);
				return fn_substring(input, arg, &length_arg);
			}
			return fn_substring(input, arg, nullptr);
		}

		FPCollection string_arg_ctx = outer_input ? *outer_input : input;
		auto arg = evalArgIsolated(*node.children[0], string_arg_ctx, doc);

		if (name == "matches") {
			FPCollection flags;
			if (node.children.size() >= 2) {
				flags = evalArgIsolated(*node.children[1], string_arg_ctx, doc);
				return fn_matches(input, arg, &flags);
			}
			return fn_matches(input, arg, nullptr);
		}
		if (name == "matchesFull") {
			if (arg.empty()) return {};
			if (arg.size() > 1) {
				throw FHIRPathSpecError("matchesFull() requires a single regex argument");
			}
			if (effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("matchesFull() requires a String regex argument");
			}
			std::string pattern = toString(arg[0]);
			std::string fullmatch_flags;
			pattern = absorbLeadingInlineRegexFlags(pattern, fullmatch_flags);
			validateFHIRPathRegex(pattern, fullmatch_flags);
			if (input.empty()) return {};
			if (input.size() > 1) {
				throw FHIRPathSpecError("matchesFull() requires a single item input");
			}
			if (effectiveType(input[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("matchesFull() requires a String input");
			}
			try {
				std::string s = toString(input[0]);
				const auto &re = get_cached_regex(
				    normalizeFHIRPathRegex(pattern, fhirpathRegexMultiline(fullmatch_flags),
				                           fhirpathRegexIgnoreCase(fullmatch_flags)),
				    fhirpathRegexCompileOptions(fullmatch_flags));
				return {FPValue::FromBoolean(std::regex_match(s, re))};
			} catch (const std::regex_error &e) {
				throw FHIRPathSpecError(std::string("matchesFull() invalid regular expression: ") + e.what());
			}
		}
		if (name == "replaceMatches") {
			if (arg.empty()) return {};
			if (arg.size() > 1) {
				throw FHIRPathSpecError("replaceMatches() requires a single regex argument");
			}
			if (effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("replaceMatches() requires a String regex argument");
			}
			auto sub_col = evalArgIsolated(*node.children[1], string_arg_ctx, doc);
			if (sub_col.empty()) return {};  // empty substitution → empty result
			if (sub_col.size() > 1) {
				throw FHIRPathSpecError("replaceMatches() requires a single substitution argument");
			}
			if (effectiveType(sub_col[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("replaceMatches() requires a String substitution argument");
			}
			std::string flags_text;
			if (node.children.size() >= 3) {
				auto flags_col = evalArgIsolated(*node.children[2], string_arg_ctx, doc);
				if (flags_col.empty()) return {};
				if (flags_col.size() > 1) {
					throw FHIRPathSpecError("replaceMatches() requires a single flags argument");
				}
				if (effectiveType(flags_col[0]) != FPValue::Type::String) {
					throw FHIRPathSpecError("replaceMatches() requires a String flags argument");
				}
				flags_text = toString(flags_col[0]);
			}
			std::string pattern = absorbLeadingInlineRegexFlags(toString(arg[0]), flags_text);
			if (!pattern.empty()) {
				validateFHIRPathRegex(pattern, flags_text);
			} else {
				fhirpathRegexCompileOptions(flags_text);
			}
			if (input.empty()) return {};
			if (input.size() > 1) {
				throw FHIRPathSpecError("replaceMatches() requires a single item input");
			}
			if (effectiveType(input[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("replaceMatches() requires a String input");
			}
			std::string s = toString(input[0]);
			std::string sub = translateNamedGroupSubstitution(
			    toString(sub_col[0]), fhirpathNamedGroupNumbers(pattern));
			if (pattern.empty()) return {FPValue::FromString(s)};
			try {
				auto options = fhirpathRegexCompileOptions(flags_text);
				if (fhirpathRegexMultiline(flags_text) && hasLineAnchors(pattern)) {
					const auto &line_re = get_cached_regex(
					    normalizeFHIRPathRegex(pattern, false, fhirpathRegexIgnoreCase(flags_text)), options);
					std::string result;
					size_t start = 0;
					while (start <= s.size()) {
						size_t end = start;
						while (end < s.size() && s[end] != '\r' && s[end] != '\n') {
							++end;
						}
						result += std::regex_replace(s.substr(start, end - start), line_re, sub);
						if (end >= s.size()) {
							break;
						}
						if (s[end] == '\r' && end + 1 < s.size() && s[end + 1] == '\n') {
							result += "\r\n";
							start = end + 2;
						} else {
							result += s.substr(end, 1);
							start = end + 1;
						}
					}
					return {FPValue::FromString(result)};
				}
				const auto &re = get_cached_regex(
				    normalizeFHIRPathRegex(pattern, fhirpathRegexMultiline(flags_text),
				                           fhirpathRegexIgnoreCase(flags_text)),
				    options);
				return {FPValue::FromString(std::regex_replace(s, re, sub))};
			} catch (const std::regex_error &e) {
				throw FHIRPathSpecError(std::string("replaceMatches() invalid regular expression: ") + e.what());
			}
		}
		if (name == "join") {
			// v0.0.33 QA-D01-001: an empty separator argument is the empty
			// collection (§4.4.2), never a read of arg[0] (segfault); a
			// non-String or multi-item separator signals an error (§5.6).
			if (arg.empty()) {
				return {};
			}
			if (arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("join() requires a single String separator");
			}
			std::string separator = toString(arg[0]);
			return fn_join(input, &separator);
		}
		if (name == "take") {
			return fn_take(input, arg);
		}
		if (name == "skip") {
			return fn_skip(input, arg);
		}
		if (name == "combine" || name == "intersect" || name == "exclude" || name == "union") {
			// Evaluate argument against the outer invocation context (for select/where),
			// falling back to root resource context
			FPCollection eval_ctx;
			if (outer_input && !outer_input->empty()) {
				eval_ctx = *outer_input;
			} else if (resource_context_) {
				eval_ctx.push_back(FPValue::FromJson(resource_context_));
			}
			auto coll_arg = evalArgIsolated(*node.children[0], eval_ctx, doc);
			if (name == "combine") {
				if (node.children.size() == 2) {
					auto preserve_arg = evalArgIsolated(*node.children[1], eval_ctx, doc);
					if (preserve_arg.empty()) return {};
					if (preserve_arg.size() > 1 || effectiveType(preserve_arg[0]) != FPValue::Type::Boolean) {
						throw FHIRPathSpecError("combine() preserveOrder argument must be a single Boolean");
					}
				}
				return fn_combine(input, coll_arg);
			}
			if (name == "intersect") return fn_intersect(input, coll_arg);
			if (name == "exclude") return fn_exclude(input, coll_arg);
			return fn_union(input, coll_arg);
		}
		if (name == "subsetOf") {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto subset_arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			return fn_subsetOf(input, subset_arg);
		}
		if (name == "supersetOf") {
			FPCollection arg_ctx = outer_input ? *outer_input : input;
			auto superset_arg = evalArgIsolated(*node.children[0], arg_ctx, doc);
			return fn_supersetOf(input, superset_arg);
		}

		if (name == "round") {
			return fn_round(input, &arg);
		}
		if (name == "log") {
			return fn_log(input, arg);
		}
		if (name == "power") {
			return fn_power(input, arg);
		}
		if (name == "ln") {
			return fn_ln(input);
		}

		if (name == "replace") {
			auto substitution = evalArgIsolated(*node.children[1], string_arg_ctx, doc);
			return fn_replace(input, arg, substitution);
		}
		if (name == "split" || name == "encode" || name == "decode") {
			// v0.0.33 QA-D01-004: §5.6 preamble — the input and the argument
			// are single Strings; anything else signals an error instead of
			// being coerced through toString.
			if (input.empty()) return {};
			if (effectiveType(input[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError(name + "() requires a String input");
			}
			if (arg.empty()) return {};
			if (arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError(name + "() requires a single String argument");
			}
			if (name == "split") return fn_split(input, arg);
			if (name == "encode") return fn_encode(input, arg);
			return fn_decode(input, arg);
		}
		if (name == "lowBoundary") {
			return fn_lowBoundary(input, &arg, doc);
		}
		if (name == "highBoundary") {
			return fn_highBoundary(input, &arg, doc);
		}
		if (name == "defineVariable") {
			// defineVariable('name', expr) - sets variable and returns input
			if (arg.empty() || arg.size() > 1 || effectiveType(arg[0]) != FPValue::Type::String) {
				throw FHIRPathSpecError("defineVariable() name argument must be a single String");
			}
			std::string var_name = toString(arg[0]);
			// Cannot overwrite system variables
			static const char* system_vars[] = {
				"context", "resource", "rootResource", "ucum", "sct", "loinc",
				"vs-administrative-gender", "ext-patient-birthTime", nullptr
			};
			for (int i = 0; system_vars[i]; ++i) {
				if (var_name == system_vars[i]) {
					throw FHIRPathSpecError("Cannot overwrite system variable %" + var_name);
				}
			}
			// Check for redefinition in same chain
			if (chain_defined_vars_.count(var_name)) {
				throw FHIRPathSpecError("Variable %" + var_name + " is already defined in this scope");
			}
			chain_defined_vars_.insert(var_name);
			FPCollection var_value = input;
			if (node.children.size() >= 2) {
				// Save/restore scope for value expression evaluation
				auto saved_vars = defined_variables_;
				auto saved_chain = chain_defined_vars_;
				chain_defined_vars_.clear();
				var_value = eval(*node.children[1], input, doc);
				defined_variables_ = saved_vars;
				chain_defined_vars_ = saved_chain;
			}
			defined_variables_[var_name] = var_value;
			return input;
		}
	}

	if ((name == "is" || name == "as") && node.children.empty()) {
		throw FHIRPathSpecError(name + "() takes exactly 1 type argument");
	}

	// No-argument functions that weren't handled above
	if (name == "round" && node.children.empty()) {
		return fn_round(input, nullptr);
	}
	if (name == "lowBoundary" && node.children.empty()) {
		return fn_lowBoundary(input, nullptr, doc);
	}
	if (name == "highBoundary" && node.children.empty()) {
		return fn_highBoundary(input, nullptr, doc);
	}
	if (name == "precision" && node.children.empty()) {
		return fn_precision(input);
	}

	// Fallback: return empty collection for unknown functions
	return {};
}

// --- Function implementations ---

FPCollection Evaluator::fn_count(const FPCollection &input) {
	return {FPValue::FromInteger(static_cast<int64_t>(input.size()))};
}

FPCollection Evaluator::fn_first(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	return {input[0]};
}

FPCollection Evaluator::fn_last(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	return {input.back()};
}

FPCollection Evaluator::fn_single(const FPCollection &input) {
	if (input.size() == 1) {
		return {input[0]};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("single() called on collection with multiple elements");
	}
	return {};
}

FPCollection Evaluator::fn_empty(const FPCollection &input) {
	return {FPValue::FromBoolean(input.empty())};
}

FPCollection Evaluator::fn_hasValue(const FPCollection &input) {
	if (input.empty() || input.size() > 1) {
		return {FPValue::FromBoolean(false)};
	}
	auto &val = input[0];
	bool is_primitive = (val.type != FPValue::Type::JsonVal) || 
	                    (val.json_val && !yyjson_is_obj(val.json_val) && !yyjson_is_arr(val.json_val));
	return {FPValue::FromBoolean(is_primitive)};
}

FPCollection Evaluator::fn_not(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	if (input.size() != 1) {
		throw FHIRPathSpecError("not() requires a single boolean item input");
	}
	auto &val = input[0];
	// FHIRPath singleton boolean evaluation:
	// - Boolean true/false → use as-is
	// - Any other single value → truthy (true)
	bool bool_val;
	if (val.type == FPValue::Type::Boolean) {
		bool_val = val.bool_val;
	} else if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_bool(val.json_val)) {
		bool_val = yyjson_get_bool(val.json_val);
	} else {
		bool_val = true;
	}
	return {FPValue::FromBoolean(!bool_val)};
}

FPCollection Evaluator::fn_all(const ASTNode &criteria, const FPCollection &input, yyjson_doc *doc) {
	auto saved_chain_vars = chain_defined_vars_;
	auto saved_index_context = index_context_;
	auto saved_defined_vars = defined_variables_;
	int64_t idx = 0;
	for (const auto &item : input) {
		FPCollection single = {item};
		chain_defined_vars_ = saved_chain_vars;
		index_context_ = idx;
		defined_variables_ = saved_defined_vars;
		auto result = eval(criteria, single, doc);
		if (!isCriteriaTrue(result, "all")) {
			chain_defined_vars_ = saved_chain_vars;
			index_context_ = saved_index_context;
			defined_variables_ = saved_defined_vars;
			return {FPValue::FromBoolean(false)};
		}
		++idx;
	}
	chain_defined_vars_ = saved_chain_vars;
	index_context_ = saved_index_context;
	defined_variables_ = saved_defined_vars;
	return {FPValue::FromBoolean(true)};
}

FPCollection Evaluator::fn_allTrue(const FPCollection &input) {
	// FHIRPath §5.1.4: If the input is empty, the result is true
	if (input.empty()) return {FPValue::FromBoolean(true)};
	std::vector<bool> values;
	for (const auto &item : input) {
		values.push_back(requireBooleanValue(item, "allTrue"));
	}
	for (bool value : values) {
		if (!value) return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(true)};
}

FPCollection Evaluator::fn_anyTrue(const FPCollection &input) {
	// FHIRPath §5.1.5: If the input is empty, the result is false
	if (input.empty()) return {FPValue::FromBoolean(false)};
	std::vector<bool> values;
	for (const auto &item : input) {
		values.push_back(requireBooleanValue(item, "anyTrue"));
	}
	for (bool value : values) {
		if (value) return {FPValue::FromBoolean(true)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_allFalse(const FPCollection &input) {
	// FHIRPath §5.1.6: If the input is empty, the result is true
	if (input.empty()) return {FPValue::FromBoolean(true)};
	std::vector<bool> values;
	for (const auto &item : input) {
		values.push_back(requireBooleanValue(item, "allFalse"));
	}
	for (bool value : values) {
		if (value) return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(true)};
}

FPCollection Evaluator::fn_anyFalse(const FPCollection &input) {
	// FHIRPath §5.1.7: If the input is empty, the result is false
	if (input.empty()) return {FPValue::FromBoolean(false)};
	std::vector<bool> values;
	for (const auto &item : input) {
		values.push_back(requireBooleanValue(item, "anyFalse"));
	}
	for (bool value : values) {
		if (!value) return {FPValue::FromBoolean(true)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_startsWith(const FPCollection &input, const FPCollection &arg) {
	if (arg.empty()) {
		return {};
	}
	if (arg.size() > 1) {
		throw FHIRPathSpecError("startsWith() requires a single prefix argument");
	}
	auto arg_t = effectiveType(arg[0]);
	if (arg_t != FPValue::Type::String) {
		throw FHIRPathSpecError("startsWith() requires a String prefix argument");
	}
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("startsWith() requires a single item input");
	}
	// FHIRPath spec: startsWith() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("startsWith() requires a String input");
	}
	std::string s = toString(input[0]);
	std::string prefix = toString(arg[0]);
	return {FPValue::FromBoolean(s.size() >= prefix.size() && s.substr(0, prefix.size()) == prefix)};
}

FPCollection Evaluator::fn_endsWith(const FPCollection &input, const FPCollection &arg) {
	if (arg.empty()) {
		return {};
	}
	if (arg.size() > 1) {
		throw FHIRPathSpecError("endsWith() requires a single suffix argument");
	}
	auto arg_t = effectiveType(arg[0]);
	if (arg_t != FPValue::Type::String) {
		throw FHIRPathSpecError("endsWith() requires a String suffix argument");
	}
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("endsWith() requires a single item input");
	}
	// FHIRPath spec: endsWith() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("endsWith() requires a String input");
	}
	std::string s = toString(input[0]);
	std::string suffix = toString(arg[0]);
	return {FPValue::FromBoolean(s.size() >= suffix.size() &&
	                             s.substr(s.size() - suffix.size()) == suffix)};
}

FPCollection Evaluator::fn_contains_fn(const FPCollection &input, const FPCollection &arg) {
	if (arg.empty()) {
		return {};
	}
	if (arg.size() > 1) {
		throw FHIRPathSpecError("contains() requires a single substring argument");
	}
	auto arg_t = effectiveType(arg[0]);
	if (arg_t != FPValue::Type::String) {
		throw FHIRPathSpecError("contains() requires a String substring argument");
	}
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("contains() requires a single item input");
	}
	// FHIRPath spec: contains() in this section requires String input and argument.
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("contains() requires a String input");
	}
	std::string s = toString(input[0]);
	std::string sub = toString(arg[0]);
	return {FPValue::FromBoolean(s.find(sub) != std::string::npos)};
}

FPCollection Evaluator::fn_matches(const FPCollection &input, const FPCollection &arg, const FPCollection *flags) {
	if (arg.empty()) {
		return {};
	}
	if (arg.size() > 1) {
		throw FHIRPathSpecError("matches() requires a single regex argument");
	}
	if (effectiveType(arg[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError("matches() requires a String regex argument");
	}
	std::string pattern = toString(arg[0]);
	std::string flags_text;
	if (flags && !flags->empty()) {
		if (flags->size() > 1) {
			throw FHIRPathSpecError("matches() requires a single flags argument");
		}
		if (effectiveType((*flags)[0]) != FPValue::Type::String) {
			throw FHIRPathSpecError("matches() requires a String flags argument");
		}
		flags_text = toString((*flags)[0]);
	}
	pattern = absorbLeadingInlineRegexFlags(pattern, flags_text);
	validateFHIRPathRegex(pattern, flags_text);
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("matches() requires a single item input");
	}
	if (effectiveType(input[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError("matches() requires a String input");
	}
	try {
		std::string s = toString(input[0]);
		std::string normalized_pattern = normalizeFHIRPathRegex(pattern, fhirpathRegexMultiline(flags_text),
		                                                        fhirpathRegexIgnoreCase(flags_text));
		const auto &re2 = get_cached_regex(normalized_pattern, fhirpathRegexCompileOptions(flags_text));
		return {FPValue::FromBoolean(std::regex_search(s, re2))};
	} catch (const std::regex_error &e) {
		throw FHIRPathSpecError(std::string("matches() invalid regular expression: ") + e.what());
	}
}

FPCollection Evaluator::fn_replace(const FPCollection &input, const FPCollection &pattern,
                                   const FPCollection &substitution) {
	if (pattern.empty() || substitution.empty()) {
		return {};
	}
	if (pattern.size() > 1) {
		throw FHIRPathSpecError("replace() requires a single pattern argument");
	}
	if (substitution.size() > 1) {
		throw FHIRPathSpecError("replace() requires a single substitution argument");
	}
	// FHIRPath spec: replace() requires a String input
	if (effectiveType(pattern[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError("replace() requires a String pattern argument");
	}
	if (effectiveType(substitution[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError("replace() requires a String substitution argument");
	}
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("replace() requires a single item input");
	}
	if (effectiveType(input[0]) != FPValue::Type::String) {
		throw FHIRPathSpecError("replace() requires a String input");
	}
	std::string s = toString(input[0]);
	std::string pat = toString(pattern[0]);
	std::string sub = substitution.empty() ? "" : toString(substitution[0]);
	if (pat.empty()) {
		// FHIRPath spec: replace with empty pattern inserts between each character (Unicode code point)
		std::string result;
		result += sub;
		size_t byte = 0;
		while (byte < s.size()) {
			unsigned char c = static_cast<unsigned char>(s[byte]);
			size_t char_bytes;
			if (c < 0x80)      char_bytes = 1;
			else if (c < 0xE0) char_bytes = 2;
			else if (c < 0xF0) char_bytes = 3;
			else               char_bytes = 4;
			result += s.substr(byte, char_bytes);
			result += sub;
			byte += char_bytes;
		}
		return {FPValue::FromString(result)};
	}
	std::string result;
	size_t pos = 0;
	while (true) {
		size_t found = s.find(pat, pos);
		if (found == std::string::npos) {
			result += s.substr(pos);
			break;
		}
		result += s.substr(pos, found - pos) + sub;
		pos = found + pat.size();
	}
	return {FPValue::FromString(result)};
}

FPCollection Evaluator::fn_substring(const FPCollection &input, const FPCollection &start,
                                     const FPCollection *length) {
	if (start.empty()) {
		return {};
	}
	if (start.size() > 1) {
		throw FHIRPathSpecError("substring() requires a single start argument");
	}
	int64_t start_idx = 0;
	if (!extractStrictInteger(start[0], start_idx)) {
		throw FHIRPathSpecError("substring() requires an Integer start argument");
	}
	if (length && !length->empty()) {
		if (length->size() > 1) {
			throw FHIRPathSpecError("substring() requires a single length argument");
		}
		int64_t len_probe = 0;
		if (!extractStrictInteger((*length)[0], len_probe)) {
			throw FHIRPathSpecError("substring() requires an Integer length argument");
		}
	}
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("substring() requires a single item input");
	}
	// FHIRPath spec: substring() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("substring() requires a String input");
	}
	std::string s = toString(input[0]);

	// FHIRPath 5.2. substring: If startIndex is less than 0, the result is empty.
	if (start_idx < 0) {
		return {};
	}

	// Use Unicode code-point length for boundary check
	size_t char_len = utf8Len(s);
	if (static_cast<size_t>(start_idx) >= char_len) {
		return {};
	}

	// Convert character start to byte offset
	size_t byte_start = utf8CharToByte(s, static_cast<size_t>(start_idx));

	if (length && !length->empty()) {
		int64_t len = 0;
		extractStrictInteger((*length)[0], len);
		// Spec: "If a negative or zero length is provided, the function
		// returns an empty string ('')" — NOT an empty collection.
		if (len <= 0) {
			return {FPValue::FromString("")};
		}
		// Convert character length to byte length
		size_t byte_end = utf8CharToByte(s, static_cast<size_t>(start_idx + len));
		return {FPValue::FromString(s.substr(byte_start, byte_end - byte_start))};
	}
	return {FPValue::FromString(s.substr(byte_start))};
}

FPCollection Evaluator::fn_length(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("length() requires a single item input");
	}
	// FHIRPath spec: length() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("length() requires a String input");
	}
	std::string s = toString(input[0]);
	// FHIRPath length counts Unicode code-points, not bytes
	return {FPValue::FromInteger(static_cast<int64_t>(utf8Len(s)))};
}

FPCollection Evaluator::fn_upper(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("upper() requires a single item input");
	}
	// FHIRPath spec: upper() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("upper() requires a String input");
	}
	std::string s = toString(input[0]);
	std::string result;
	result.reserve(s.size());
	size_t byte = 0;
	while (byte < s.size()) {
		int char_bytes = 0;
		int32_t cp = readUtf8Codepoint(s, byte, char_bytes);
		appendCaseMappedCodepoint(result, cp, true);
		byte += static_cast<size_t>(char_bytes);
	}
	return {FPValue::FromString(result)};
}

FPCollection Evaluator::fn_lower(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("lower() requires a single item input");
	}
	// FHIRPath spec: lower() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		throw FHIRPathSpecError("lower() requires a String input");
	}
	std::string s = toString(input[0]);
	std::string result;
	result.reserve(s.size());
	size_t byte = 0;
	while (byte < s.size()) {
		int char_bytes = 0;
		int32_t cp = readUtf8Codepoint(s, byte, char_bytes);
		appendCaseMappedCodepoint(result, cp, false);
		byte += static_cast<size_t>(char_bytes);
	}
	return {FPValue::FromString(result)};
}

FPCollection Evaluator::fn_trim(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("trim() requires a single string item input");
	}
	// FHIRPath spec: trim() requires a String input
	auto t = effectiveType(input[0]);
	if (t != FPValue::Type::String) {
		return {};
	}
	std::string s = toString(input[0]);
	size_t start = s.find_first_not_of(" \t\n\r");
	size_t end = s.find_last_not_of(" \t\n\r");
	if (start == std::string::npos) {
		return {FPValue::FromString("")};
	}
	return {FPValue::FromString(s.substr(start, end - start + 1))};
}

FPCollection Evaluator::fn_toInteger(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	try {
		auto &val = input[0];
		// FHIRPath spec: Integer is 32-bit signed (-2^31 to 2^31-1)
		constexpr int64_t INT32_MIN_VAL = -2147483648LL;
		constexpr int64_t INT32_MAX_VAL = 2147483647LL;
		auto t = effectiveType(val);
		if (t == FPValue::Type::Integer) {
			int64_t iv = static_cast<int64_t>(getNumericValue(val));
			if (iv < INT32_MIN_VAL || iv > INT32_MAX_VAL) return {};
			return {FPValue::FromInteger(iv)};
		}
		if (t == FPValue::Type::Boolean) {
			bool b = val.type == FPValue::Type::Boolean ? val.bool_val :
			         (val.json_val && yyjson_get_bool(val.json_val));
			return {FPValue::FromInteger(b ? 1 : 0)};
		}
		if (t != FPValue::Type::String) return {};
		std::string s = toString(val);
		// First try: pure integer string (optional sign + digits only)
		if (!isFHIRPathIntegerString(s)) return {};
		{
			size_t idx = 0;
			long long result = std::stoll(s, &idx);
			if (idx == s.size()) {
				// All characters consumed → pure integer string
				if (result < INT32_MIN_VAL || result > INT32_MAX_VAL) return {};
				return {FPValue::FromInteger(static_cast<int64_t>(result))};
			}
		}
		return {};
	} catch (const std::exception &) {
		return {};
	}
}

FPCollection Evaluator::fn_toDecimal(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	try {
		auto &val = input[0];
		if (val.type == FPValue::Type::Decimal) {
			return {val};
		}
		if (val.type == FPValue::Type::Integer) {
			FPValue out = FPValue::FromDecimal(static_cast<double>(val.int_val));
			if (!val.source_text.empty()) {
				out.source_text = val.source_text;
			}
			return {out};
		}
		auto t = effectiveType(val);
		if (t == FPValue::Type::Boolean) {
			bool b = (val.type == FPValue::Type::Boolean) ? val.bool_val :
			         (val.json_val && yyjson_get_bool(val.json_val));
			return {FPValue::FromDecimal(b ? 1.0 : 0.0)};
		}
		if (t == FPValue::Type::Integer) {
			// JsonVal-wrapped FHIR integer primitive or native Integer literal
			// promoted to Decimal per §5.5.6. Per §4.1.4 'implementations should
			// use fixed-precision decimal formats to ensure that decimal values
			// are accurately represented'. The double decimal_val loses precision
			// above 2^53, so we MUST preserve canonical integer text via
			// source_text for downstream toString/equality/comparison paths.
			// Without this, big.toDecimal().toString() renders scientific
			// notation (9.2233720368547758e+18) and 9007199254740993 rounds
			// down to 9007199254740992 (FP-07 HISTORIAN QA-001).
			FPValue out = FPValue::FromDecimal(getNumericValue(val));
			std::string raw_text;
			if (val.type == FPValue::Type::JsonVal && val.json_val) {
				raw_text = jsonNumberText(val.json_val);
			} else if (!val.source_text.empty()) {
				raw_text = val.source_text;
			} else {
				raw_text = std::to_string(static_cast<long long>(getNumericValue(val)));
			}
			// Decimal surface must carry a fractional digit per §4.1.8.
			if (raw_text.find('.') == std::string::npos) {
				raw_text += ".0";
			}
			out.source_text = raw_text;
			return {out};
		}
		if (t == FPValue::Type::Decimal) {
			// JsonVal-wrapped FHIR decimal primitive (e.g. Observation.valueDecimal).
			// Per §5.5.6 toDecimal() returns the value as Decimal. Must preserve
			// canonical JSON numeric text for downstream precision semantics
			// (§4.1.4: 'implementations should use fixed-precision decimal
			// formats to ensure that decimal values are accurately represented').
			FPValue out = FPValue::FromDecimal(getNumericValue(val));
			if (val.type == FPValue::Type::JsonVal && val.json_val) {
				out.source_text = jsonNumberText(val.json_val);
			} else if (!val.source_text.empty()) {
				out.source_text = val.source_text;
			}
			return {out};
		}
		if (t != FPValue::Type::String) {
			return {};
		}
		std::string s = toString(val);
		bool string_long = isFHIRPathLongDecimalString(s);
		if (!isFHIRPathDecimalString(s) && !string_long) return {};
		if (string_long) s = s.substr(0, s.size() - 1);
		size_t idx = 0;
		double d = std::stod(s, &idx);
		if (idx != s.size()) return {};
		// Reject NaN and Infinity - not valid FHIRPath decimals
		if (std::isnan(d) || std::isinf(d)) return {};
		// Preserve the parsed source text so downstream equality/comparison/
		// toString observe canonical decimal text instead of binary64 drift.
		// Per §4.1.4 implementations should use fixed-precision decimal formats.
		// Normalize the text the same way Python's Decimal(str) does: drop a
		// leading '+' and collapse leading zeros in the integer part so
		// '+5' -> '5.0' and '00' -> '0.0' (parity with fallback).
		FPValue out = FPValue::FromDecimal(d);
		std::string normalized = s;
		// Drop leading '+'
		if (normalized.size() > 0 && normalized[0] == '+') {
			normalized.erase(0, 1);
		}
		// Collapse leading zeros in the integer part (preserve '-0' and the
		// decimal point boundary).
		size_t start = 0;
		if (start < normalized.size() && (normalized[start] == '-' || normalized[start] == '+')) {
			++start;
		}
		size_t dot_pos = normalized.find('.', start);
		size_t int_end = (dot_pos == std::string::npos) ? normalized.size() : dot_pos;
		if (int_end > start + 1) {
			size_t first_nonzero = start;
			while (first_nonzero + 1 < int_end && normalized[first_nonzero] == '0') {
				++first_nonzero;
			}
			if (first_nonzero > start) {
				normalized.erase(start, first_nonzero - start);
			}
		}
		if (normalized.find('.') == std::string::npos) {
			normalized += ".0";
		}
		out.source_text = normalized;
		return {out};
	} catch (const std::exception &) {
		return {};
	}
}

FPCollection Evaluator::fn_toString(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	FPValue quantity_value;
	if (fpValueAsQuantity(input[0], quantity_value)) {
		return {FPValue::FromString(toString(quantity_value))};
	}
	if (input[0].type == FPValue::Type::JsonVal && input[0].json_val) {
		if (!(yyjson_is_str(input[0].json_val) || yyjson_is_bool(input[0].json_val) ||
		      yyjson_is_num(input[0].json_val))) {
			return {};
		}
	}
	return {FPValue::FromString(toString(input[0]))};
}

// v0.0.33 QA-D02-005 (§5.5.4 "using the format YYYY-MM-DD"): the lexical
// shape of a String that converts to a Date — YYYY, YYYY-MM or YYYY-MM-DD,
// nothing else (no time part, no trailing 'T', no surrounding text). Range
// validity stays with parseDateTimeParts.
static bool isDateOnlyString(const std::string &s) {
	auto digits = [&s](size_t pos, size_t count) {
		if (pos + count > s.size()) return false;
		for (size_t i = pos; i < pos + count; i++) {
			if (!std::isdigit(static_cast<unsigned char>(s[i]))) return false;
		}
		return true;
	};
	if (!digits(0, 4)) return false;
	size_t pos = 4;
	for (int part = 0; part < 2; part++) {
		if (pos == s.size()) break;
		if (s[pos] != '-' || !digits(pos + 1, 2)) return false;
		pos += 3;
	}
	if (pos != s.size()) return false;
	DateTimeParts dp = parseDateTimeParts(s);
	return dp.valid && dp.precision >= 1;
}

FPCollection Evaluator::fn_toDate(const FPCollection &input, const std::string &format) {
	if (input.empty()) {
		return {};
	}
	auto t = effectiveType(input[0]);
	if (t == FPValue::Type::Date) {
		return input;
	}
	if (t == FPValue::Type::DateTime) {
		// Extract date part (first 10 chars or fewer if partial)
		std::string s = toString(input[0]);
		// Find the 'T' to get just the date portion
		auto tpos = s.find('T');
		if (tpos != std::string::npos) s = s.substr(0, tpos);
		FPValue v; v.type = FPValue::Type::Date; v.string_val = s;
		return {v};
	}
	if (t != FPValue::Type::String) return {};
	std::string s = toString(input[0]);
	if (!format.empty()) {
		std::string parsed;
		if (parseTemporalWithFormat(s, format, false, parsed)) {
			FPValue v; v.type = FPValue::Type::Date; v.string_val = parsed;
			return {v};
		}
		return {};
	}
	// v0.0.33 QA-D02-005: §5.5.4 "If the item is a String, but the string is
	// not convertible to a Date (using the format YYYY-MM-DD), the result is
	// empty." Only a date-shaped String converts; a DateTime-shaped one
	// (`2015-02-04T10:30`) is not truncated (a DateTime VALUE still is).
	if (isDateOnlyString(s)) {
		FPValue v; v.type = FPValue::Type::Date; v.string_val = s;
		return {v};
	}
	return {};
}

FPCollection Evaluator::fn_toDateTime(const FPCollection &input, const std::string &format) {
	if (input.empty()) {
		return {};
	}
	auto t = effectiveType(input[0]);
	if (t == FPValue::Type::DateTime) {
		return input;
	}
	if (t == FPValue::Type::Date) {
		// Date → DateTime preserves date precision and marks DateTime with T.
		FPValue v; v.type = FPValue::Type::DateTime; v.string_val = toString(input[0]) + "T";
		return {v};
	}
	if (t != FPValue::Type::String) return {};
	std::string s = toString(input[0]);
	if (!format.empty()) {
		std::string parsed;
		if (parseTemporalWithFormat(s, format, true, parsed)) {
			FPValue v; v.type = FPValue::Type::DateTime; v.string_val = parsed;
			return {v};
		}
		return {};
	}
	// Validate using parseDateTimeParts for strict format checking
	DateTimeParts dp = parseDateTimeParts(s);
	if (dp.valid) {
		FPValue v; v.type = FPValue::Type::DateTime;
		v.string_val = (s.find('T') == std::string::npos && dp.precision <= 3) ? s + "T" : s;
		return {v};
	}
	return {};
}

FPCollection Evaluator::fn_toBoolean(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	if (val.type == FPValue::Type::Boolean) {
		return {val};
	}
	// FHIRPath §5.1.2: toBoolean on Integer
	if (effectiveType(val) == FPValue::Type::Integer) {
		int64_t iv = static_cast<int64_t>(getNumericValue(val));
		if (iv == 1) return {FPValue::FromBoolean(true)};
		if (iv == 0) return {FPValue::FromBoolean(false)};
		return {};
	}
	// FHIRPath §5.1.2: toBoolean on Decimal
	if (effectiveType(val) == FPValue::Type::Decimal) {
		double dv = getNumericValue(val);
		if (dv == 1.0) return {FPValue::FromBoolean(true)};
		if (dv == 0.0) return {FPValue::FromBoolean(false)};
		return {};
	}
	std::string s = toString(val);
	// FHIRPath §5.1.2: case-insensitive boolean string conversion
	std::string lower;
	for (auto c : s) lower += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
	if (lower == "true" || lower == "t" || lower == "yes" || lower == "y" || lower == "1" || lower == "1.0") {
		return {FPValue::FromBoolean(true)};
	}
	if (lower == "false" || lower == "f" || lower == "no" || lower == "n" || lower == "0" || lower == "0.0") {
		return {FPValue::FromBoolean(false)};
	}
	return {};
}

FPCollection Evaluator::fn_toQuantity(const FPCollection &input, const std::string &to_unit) {
	if (input.empty()) {
		return {};
	}
	auto finish_quantity = [&to_unit](const FPValue &quantity) -> FPCollection {
		FPValue converted;
		if (!convertQuantityUnit(quantity, to_unit, converted)) {
			return {};
		}
		return {converted};
	};
	auto &val = input[0];
	if (val.type == FPValue::Type::Quantity) {
		return finish_quantity(val);
	}
	FPValue quantity_value;
	if (fpValueAsQuantity(val, quantity_value)) {
		return finish_quantity(quantity_value);
	}
	// Handle both native types and JsonVal-wrapped types (the "Decimal Type
	// Blindness" pattern from GLOBAL_KNOWLEDGE: JSON integers/decimals/booleans
	// arrive as FPValue::Type::JsonVal, not as the concrete type).
	auto t = effectiveType(val);
	if (t == FPValue::Type::Integer) {
		FPValue v;
		v.type = FPValue::Type::Quantity;
		v.quantity_value = getNumericValue(val);
		v.quantity_unit = "1";
		if (val.type == FPValue::Type::Integer) {
			v.source_text = std::to_string(val.int_val);
		} else if (!val.source_text.empty()) {
			v.source_text = val.source_text;
		}
		return finish_quantity(v);
	}
	if (t == FPValue::Type::Decimal) {
		FPValue v;
		v.type = FPValue::Type::Quantity;
		v.quantity_value = getNumericValue(val);
		v.quantity_unit = "1";
		v.source_text = formatDecimalNumber(v.quantity_value, val.source_text);
		return finish_quantity(v);
	}
	if (t == FPValue::Type::Boolean) {
		bool b = (val.type == FPValue::Type::Boolean) ? val.bool_val :
		         (val.json_val && yyjson_get_bool(val.json_val));
		FPValue v;
		v.type = FPValue::Type::Quantity;
		v.quantity_value = b ? 1.0 : 0.0;
		v.quantity_unit = "1";
		return finish_quantity(v);
	}
	// String → Quantity: parse "number unit" format
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		// Try to parse as "number" or "number unit"
		size_t idx = 0;
		// Parse number
		size_t num_start = idx;
		if (idx < s.size() && (s[idx] == '+' || s[idx] == '-')) idx++;
		bool has_digit = false;
		while (idx < s.size() && std::isdigit((unsigned char)s[idx])) { idx++; has_digit = true; }
		if (idx < s.size() && s[idx] == '.') {
			idx++;
			bool has_frac = false;
			while (idx < s.size() && std::isdigit((unsigned char)s[idx])) { idx++; has_frac = true; }
			if (!has_frac) return {};
		}
		if (!has_digit) return {};
		// Capture the parsed numeric text BEFORE the unit-parse loop below
		// advances `idx` past whitespace and the unit suffix. This is the
		// exact substring the §5.5.7 regex `(?'value'(\+|-)?\d+(\.\d+)?)`
		// matched and is needed as `source_text` so downstream toString()
		// preserves the input precision (e.g. `'0.0'` stays `0.0`, not `0`).
		// Normalize the text the same way Python's Decimal(str) does: drop a
		// leading '+' and collapse leading zeros in the integer part so
		// `'+5'` -> `'5'` and `'00'` -> `'0'` (parity with fallback). This
		// mirrors the canonical-text normalization in fn_toDecimal.
		std::string num_text = s.substr(num_start, idx - num_start);
		if (!num_text.empty() && num_text[0] == '+') {
			num_text.erase(0, 1);
		}
		size_t nz_start = 0;
		if (nz_start < num_text.size() && (num_text[nz_start] == '-' || num_text[nz_start] == '+')) {
			++nz_start;
		}
		size_t nz_dot = num_text.find('.', nz_start);
		size_t nz_int_end = (nz_dot == std::string::npos) ? num_text.size() : nz_dot;
		if (nz_int_end > nz_start + 1) {
			size_t first_nonzero = nz_start;
			while (first_nonzero + 1 < nz_int_end && num_text[first_nonzero] == '0') {
				++first_nonzero;
			}
			if (first_nonzero > nz_start) {
				num_text.erase(nz_start, first_nonzero - nz_start);
			}
		}
		double num_val;
		try { num_val = std::stod(num_text); } catch (const std::exception &) { return {}; }
		// After number, the next character (if any) must be whitespace or a quote.
		// Reject strings like "42abc" or "0xFF" where non-whitespace/non-quote
		// text immediately follows the number.
		if (idx < s.size() && !std::isspace((unsigned char)s[idx]) && s[idx] != '\'') {
			return {};
		}
		// Skip whitespace
		while (idx < s.size() && std::isspace((unsigned char)s[idx])) idx++;
		std::string unit_str;
		if (idx < s.size()) {
			// Parse unit: either 'quoted' or bare keyword
			if (s[idx] == '\'') {
				idx++; // skip opening quote
				size_t unit_start = idx;
				while (idx < s.size() && s[idx] != '\'') idx++;
				if (idx >= s.size()) return {};
				if (idx == unit_start) return {};
				unit_str = s.substr(unit_start, idx - unit_start);
				idx++; // skip closing quote
				while (idx < s.size() && std::isspace((unsigned char)s[idx])) idx++;
				if (idx != s.size()) return {};
			} else {
				unit_str = s.substr(idx);
				// FHIRPath §5.5.7: the bare-keyword form requires a recognized
				// calendar duration keyword (year/month/week/day/hour/minute/
				// second/millisecond and plurals) with no trailing content
				// (whitespace or otherwise) — the spec regex
				// `(?'value'(\+|-)?\d+(\.\d+)?)\s*('(?'unit'[^']+)'|(?'time'[a-zA-Z]+))?`
				// implies full-match. Any other bare alpha sequence (e.g.
				// "days extra", "abc", "xFF", "days ") must be rejected;
				// UCUM codes must be single-quoted per spec example
				// `'10 \\'mg[Hg]\\''`.
				if (isBareDurationCode(unit_str)) return {};
				if (!isBareDurationKeyword(unit_str)) return {};
				// Calendar duration keywords stay in their keyword form.
			}
		} else {
			unit_str = "1";
		}
		FPValue v;
		v.type = FPValue::Type::Quantity;
		v.quantity_value = num_val;
		v.quantity_unit = unit_str;
		// FHIRPath §5.5.7/§4.1.4/§5.5.8: preserve the parsed number's source
		// text so downstream toString() emits the spec-mandated `(-)?#0.0#`
		// shape (at least one fractional digit for Decimal-shaped values).
		// Without this, `'0.0'.toQuantity().toString()` would render as
		// `"0 '1'"` (stripping the `.0`) instead of `"0.0 '1'"`. `num_text`
		// is the exact substring the regex `(?'value'(\+|-)?\d+(\.\d+)?)`
		// matched.
		v.source_text = num_text;
		return finish_quantity(v);
	}
	return {};
}

static FPValue makeQuantityMathResult(const FPValue &quantity, double value, const std::string &source_text = "") {
	FPValue v;
	v.type = FPValue::Type::Quantity;
	v.quantity_value = value;
	v.quantity_unit = quantity.quantity_unit;
	v.source_text = source_text;
	if (!v.source_text.empty()) {
		std::size_t dot = v.source_text.find('.');
		if (dot != std::string::npos) {
			while (v.source_text.size() > dot && v.source_text.back() == '0') {
				v.source_text.pop_back();
			}
			if (!v.source_text.empty() && v.source_text.back() == '.') {
				v.source_text.pop_back();
			}
		}
		if (v.source_text == "-0" || v.source_text.empty()) {
			v.source_text = "0";
		}
	}
	return v;
}

FPCollection Evaluator::fn_abs(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	FPValue quantity;
	if (fpValueAsQuantity(val, quantity)) {
		return {makeQuantityMathResult(quantity, std::abs(quantity.quantity_value))};
	}
	if (isNumericType(val)) {
		auto et = effectiveType(val);
		if (et == FPValue::Type::Integer) {
			int64_t n = 0;
			if (val.type == FPValue::Type::Integer) {
				n = val.int_val;
			} else if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_int(val.json_val)) {
				n = yyjson_get_sint(val.json_val);
			}
			if (n == LLONG_MIN) {
				return {};
			}
			return {FPValue::FromInteger(n < 0 ? -n : n)};
		}
		double n = getNumericValue(val);
		auto result = FPValue::FromDecimal(std::abs(n));
		if (val.type == FPValue::Type::Decimal && !val.source_text.empty()) {
			if (val.source_text[0] == '-') {
				result.source_text = val.source_text.substr(1);
			} else {
				result.source_text = val.source_text;
			}
		}
		return {result};
	}
	throw FHIRPathSpecError("abs() requires a numeric or Quantity input");
}

FPCollection Evaluator::fn_ceiling(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	FPValue quantity;
	if (fpValueAsQuantity(val, quantity)) {
		// FP-11 EXPLORER (2026-06-29): Route Quantity ceiling through the
		// Decimal-text integral-math path so (a) negative-zero is preserved
		// (per §5.5.8 Decimal-shaped rendering includes authored sign) and
		// (b) large-magnitude Quantity values don't overflow INT64 (per
		// §4.1.8 Quantity value is Decimal — Decimal can represent these
		// exactly; int64 guard over-rejects). If no source_text is available,
		// fall back to the binary64 path.
		std::string exact_text;
		if (!quantity.source_text.empty() &&
		    integralTextFromDecimalSource(quantity.source_text, IntegralMathOp::Ceiling, exact_text)) {
			return {makeQuantityMathResult(quantity, std::ceil(quantity.quantity_value), exact_text)};
		}
		return {makeQuantityMathResult(quantity, std::ceil(quantity.quantity_value))};
	}
	if (isNumericType(val)) {
		std::string exact_text;
		if (!val.source_text.empty() &&
		    integralTextFromDecimalSource(val.source_text, IntegralMathOp::Ceiling, exact_text)) {
			return {makeIntegralMathValueFromText(exact_text)};
		}
		int64_t int_value = 0;
		if (extractStrictInteger(val, int_value)) {
			return {FPValue::FromInteger(int_value)};
		}
		double n = getNumericValue(val);
		if (n > static_cast<double>(INT64_MAX) || n < static_cast<double>(INT64_MIN)) {
			return {};
		}
		return {FPValue::FromInteger(static_cast<int64_t>(std::ceil(n)))};
	}
	throw FHIRPathSpecError("ceiling() requires a numeric input");
}

FPCollection Evaluator::fn_floor(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	FPValue quantity;
	if (fpValueAsQuantity(val, quantity)) {
		return {makeQuantityMathResult(quantity, std::floor(quantity.quantity_value))};
	}
	if (isNumericType(val)) {
		std::string exact_text;
		if (!val.source_text.empty() &&
		    integralTextFromDecimalSource(val.source_text, IntegralMathOp::Floor, exact_text)) {
			return {makeIntegralMathValueFromText(exact_text)};
		}
		int64_t int_value = 0;
		if (extractStrictInteger(val, int_value)) {
			return {FPValue::FromInteger(int_value)};
		}
		double n = getNumericValue(val);
		if (n > static_cast<double>(INT64_MAX) || n < static_cast<double>(INT64_MIN)) {
			return {};
		}
		return {FPValue::FromInteger(static_cast<int64_t>(std::floor(n)))};
	}
	throw FHIRPathSpecError("floor() requires a numeric input");
}

static std::string normalizeRoundedDecimalText(std::string int_part, std::string frac_part, bool negative) {
	size_t first_digit = int_part.find_first_not_of('0');
	if (first_digit == std::string::npos) {
		int_part = "0";
	} else if (first_digit > 0) {
		int_part.erase(0, first_digit);
	}
	while (frac_part.size() > 1 && frac_part.back() == '0') {
		frac_part.pop_back();
	}
	if (frac_part.empty()) {
		frac_part = "0";
	}
	bool zero = (int_part == "0");
	for (char ch : frac_part) {
		if (ch != '0') {
			zero = false;
			break;
		}
	}
	return (negative && !zero ? "-" : "") + int_part + "." + frac_part;
}

static std::string roundDecimalSourceText(const std::string &source_text, int64_t precision) {
	std::string text = source_text;
	bool negative = false;
	if (!text.empty() && (text[0] == '-' || text[0] == '+')) {
		negative = text[0] == '-';
		text.erase(0, 1);
	}
	size_t dot = text.find('.');
	std::string int_part = dot == std::string::npos ? text : text.substr(0, dot);
	std::string frac_part = dot == std::string::npos ? "" : text.substr(dot + 1);
	if (int_part.empty()) {
		int_part = "0";
	}
	if (precision >= static_cast<int64_t>(frac_part.size())) {
		return normalizeRoundedDecimalText(int_part, frac_part, negative);
	}

	std::string kept_frac = frac_part.substr(0, static_cast<size_t>(precision));
	std::string digits = int_part + kept_frac;
	if (digits.empty()) {
		digits = "0";
	}
	bool carry = precision >= 0 && frac_part[static_cast<size_t>(precision)] >= '5';
	for (int i = static_cast<int>(digits.size()) - 1; carry && i >= 0; --i) {
		if (digits[static_cast<size_t>(i)] == '9') {
			digits[static_cast<size_t>(i)] = '0';
		} else {
			digits[static_cast<size_t>(i)]++;
			carry = false;
		}
	}
	if (carry) {
		digits.insert(digits.begin(), '1');
	}

	size_t int_len = int_part.size();
	size_t expected_len = int_part.size() + static_cast<size_t>(precision);
	if (digits.size() > expected_len) {
		int_len += digits.size() - expected_len;
	}
	std::string rounded_int = digits.substr(0, int_len);
	std::string rounded_frac = digits.substr(int_len);
	while (rounded_frac.size() < static_cast<size_t>(precision)) {
		rounded_frac.push_back('0');
	}
	return normalizeRoundedDecimalText(rounded_int, rounded_frac, negative);
}

FPCollection Evaluator::fn_round(const FPCollection &input, const FPCollection *precision) {
	int64_t prec = 0;
	// v0.0.33 round 2 (QA-D01-005): §4.4.1 "an empty collection as an
	// argument -> an empty result" applies to a well-typed call only. The
	// input type is judged first, as the Python engine does: `'ab'.round(2)`
	// and `'ab'.round({})` are the same non-numeric-input error (the official
	// corpus marks a String input to a String/number function
	// `invalid="semantic"`, e.g. testStartsWithNonString1), so
	// `fhirpath_is_valid` says false for both.
	bool precision_empty = false;
	if (precision) {
		if (precision->empty()) {
			precision_empty = true;
		} else if (precision->size() > 1) {
			throw FHIRPathSpecError("round() precision argument requires a single item collection");
		} else if (!extractStrictInteger((*precision)[0], prec)) {
			throw FHIRPathSpecError("round() precision argument must be an Integer");
		} else if (prec < 0) {
			throw FHIRPathSpecError("round() precision argument must be >= 0");
		}
	}
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	FPValue quantity;
	const bool is_quantity = fpValueAsQuantity(val, quantity);
	if (precision_empty && (is_quantity || isNumericType(val))) {
		// well-typed call, empty argument: §4.4.1
		return {};
	}
	if (is_quantity) {
		FPValue dec_val = FPValue::FromDecimal(quantity.quantity_value);
		dec_val.source_text = quantity.source_text;
		FPCollection rounded = fn_round({dec_val}, precision);
		if (rounded.empty()) {
			return {};
		}
		return {makeQuantityMathResult(quantity, rounded[0].decimal_val, rounded[0].source_text)};
	}
	if (isNumericType(val)) {
		// v0.0.33 QA-D01-007: an Integer carries no source text, so it used
		// to take the binary64 branch below, where pow(10, 1000) overflows
		// and `1.round(1000)` rendered '-nan'. Its exact text rounds in the
		// Decimal branch like every other numeric input (parity with the
		// Python fallback's `Decimal(str(1)).quantize(...)`).
		std::string source_text = val.source_text;
		if (source_text.empty() && effectiveType(val) == FPValue::Type::Integer) {
			source_text = std::to_string(static_cast<int64_t>(getNumericValue(val)));
		}
		if (!source_text.empty()) {
			std::string text = roundDecimalSourceText(source_text, prec);
			std::istringstream iss(text);
			double rounded_value = 0.0;
			iss >> rounded_value;
			auto rounded = FPValue::FromDecimal(rounded_value);
			rounded.source_text = text;
			return {rounded};
		}
		double dval = getNumericValue(val);
		double factor = std::pow(10.0, static_cast<double>(prec));
		double result = std::round(dval * factor) / factor;
		auto rounded = FPValue::FromDecimal(result);
		std::ostringstream oss;
		oss << std::fixed << std::setprecision(static_cast<int>(prec)) << result;
		std::string text = oss.str();
		if (prec == 0 && text.find('.') == std::string::npos && text.find('e') == std::string::npos &&
		    text.find('E') == std::string::npos) {
			text += ".0";
		}
		auto dot = text.find('.');
		if (dot != std::string::npos) {
			while (text.size() > dot + 2 && text.back() == '0') {
				text.pop_back();
			}
		}
		rounded.source_text = text;
		return {rounded};
	}
	throw FHIRPathSpecError("round() requires a numeric input");
}

FPCollection Evaluator::fn_ln(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	if (!isNumericType(val)) {
		throw FHIRPathSpecError("ln() requires a numeric input");
	}
	double dval = getNumericValue(val);
	if (dval <= 0) {
		return {};
	}
	// FP-11 HISTORIAN (2026-06-28): set source_text to shortest-round-trip
	// text and re-anchor decimal_val so the result matches the Python
	// fallback's `str(math.log(n))` precision. See
	// normalizeDecimalMathSourceText.
	auto v = FPValue::FromDecimal(std::log(dval));
	v.source_text = normalizeDecimalMathSourceText(v.decimal_val);
	return {v};
}

FPCollection Evaluator::fn_log(const FPCollection &input, const FPCollection &base) {
	if (input.empty() || base.empty()) {
		return {};
	}
	if (base.size() > 1) {
		throw FHIRPathSpecError("log() base argument requires a single item collection");
	}
	auto &val = input[0];
	auto &bval = base[0];
	if (!isNumericType(val)) {
		throw FHIRPathSpecError("log() requires a numeric input");
	}
	if (!isNumericType(bval)) {
		throw FHIRPathSpecError("log() base argument must be numeric");
	}
	double dval = getNumericValue(val);
	double b = getNumericValue(bval);
	if (dval <= 0 || b <= 0 || b == 1.0) {
		return {};
	}
	// FP-11 HISTORIAN (2026-06-28): set source_text to shortest-round-trip
	// text and re-anchor decimal_val so the result matches the Python
	// fallback's `str(math.log(val)/math.log(base))` precision. See
	// normalizeDecimalMathSourceText.
	auto v = FPValue::FromDecimal(std::log(dval) / std::log(b));
	v.source_text = normalizeDecimalMathSourceText(v.decimal_val);
	return {v};
}

// FP-11 EXPLORER (2026-06-29): Arbitrary-precision magnitude multiplication
// for power(integer, non-negative-integer). Returns the decimal magnitude
// (no sign, no leading zeros except "0" for zero) of a * b. Both inputs
// must be non-empty digit strings (signs handled by the caller).
static std::string multiplyIntegerMagnitudes(const std::string &a_in, const std::string &b_in) {
	std::string a = stripLeadingIntegerZeros(a_in);
	std::string b = stripLeadingIntegerZeros(b_in);
	if (a == "0" || b == "0") return "0";
	// Schoolbook multiplication. Inputs are bounded by ~30 digits each for
	// FHIRPath Long literals and ~600 digits for power(2, 1024)-style cases
	// so O(n*m) is fine here.
	std::string product(a.size() + b.size(), '0');
	for (int i = static_cast<int>(a.size()) - 1; i >= 0; --i) {
		int digit_a = a[static_cast<size_t>(i)] - '0';
		int carry = 0;
		for (int j = static_cast<int>(b.size()) - 1; j >= 0; --j) {
			int digit_b = b[static_cast<size_t>(j)] - '0';
			size_t pos = static_cast<size_t>((a.size() - 1 - i) + (b.size() - 1 - j));
			int cur = product[product.size() - 1 - pos] - '0' + digit_a * digit_b + carry;
			product[product.size() - 1 - pos] = static_cast<char>('0' + (cur % 10));
			carry = cur / 10;
		}
		size_t pos = static_cast<size_t>((a.size() - 1 - i) + b.size());
		while (carry > 0 && pos < product.size()) {
			int idx = static_cast<int>(product.size() - 1 - pos);
			int cur = product[static_cast<size_t>(idx)] - '0' + carry;
			product[static_cast<size_t>(idx)] = static_cast<char>('0' + (cur % 10));
			carry = cur / 10;
			++pos;
		}
	}
	return stripLeadingIntegerZeros(product);
}

// FP-14 EXPLORER (2026-06-29): Exact Decimal-text integer addition for
// operands whose source_text is a pure integer magnitude (no fractional
// part). Used to preserve precision for `(2).power(53) + 1` style
// expressions where binary64 cannot represent adjacent integers above
// 2^53. Inputs are unsigned magnitudes (sign handled by caller).
// Algorithm: schoolbook digit-by-digit addition with carry.
static std::string addIntegerMagnitudes(std::string a, std::string b) {
	a = stripLeadingIntegerZeros(a);
	b = stripLeadingIntegerZeros(b);
	// Pad to equal length
	if (a.size() < b.size()) a.swap(b);
	while (b.size() < a.size()) b.insert(b.begin(), '0');
	std::string sum(a.size() + 1, '0');
	int carry = 0;
	for (int i = static_cast<int>(a.size()) - 1; i >= 0; --i) {
		int digit_a = a[static_cast<size_t>(i)] - '0';
		int digit_b = b[static_cast<size_t>(i)] - '0';
		int cur = digit_a + digit_b + carry;
		sum[static_cast<size_t>(i + 1)] = static_cast<char>('0' + (cur % 10));
		carry = cur / 10;
	}
	sum[0] = static_cast<char>('0' + carry);
	return stripLeadingIntegerZeros(sum);
}

// FP-14 EXPLORER (2026-06-29): Exact Decimal-text integer subtraction
// for operands whose source_text is a pure integer magnitude. Returns
// the unsigned magnitude of (|a| - |b|) when |a| >= |b|; the caller
// must inspect the returned `negative` flag for the actual sign when
// |b| > |a|. Returns false if either input contains non-digit chars.
// Used to preserve precision for `(2).power(63) - 1` style expressions.
static bool subtractIntegerMagnitudes(std::string a, std::string b, std::string &out, bool &negative) {
	a = stripLeadingIntegerZeros(a);
	b = stripLeadingIntegerZeros(b);
	for (char ch : a) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
	}
	for (char ch : b) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
	}
	// Compare magnitudes
	negative = false;
	if (a.size() < b.size() || (a.size() == b.size() && a < b)) {
		a.swap(b);
		negative = true;
	}
	while (b.size() < a.size()) b.insert(b.begin(), '0');
	std::string diff(a.size(), '0');
	int borrow = 0;
	for (int i = static_cast<int>(a.size()) - 1; i >= 0; --i) {
		int digit_a = a[static_cast<size_t>(i)] - '0' - borrow;
		int digit_b = b[static_cast<size_t>(i)] - '0';
		if (digit_a < digit_b) {
			digit_a += 10;
			borrow = 1;
		} else {
			borrow = 0;
		}
		diff[static_cast<size_t>(i)] = static_cast<char>('0' + (digit_a - digit_b));
	}
	out = stripLeadingIntegerZeros(diff);
	// If we swapped, the negative flag indicates the true result sign.
	// But if inputs were equal magnitude and we didn't swap, result is 0
	// and negative flag is meaningless.
	if (out == "0") negative = false;
	return true;
}

// FP-14 EXPLORER (2026-06-29): Exact Decimal-text arithmetic for
// integer-valued Decimal operands. Returns the Decimal-shaped source
// text (e.g. "9007199254740993.0") for `+`, `-`, and `*` operations
// where both operands have source_text representing a pure integer
// (fractional part is empty or all-zeros). Returns false if exact
// computation is not applicable (operand missing source_text, source_text
// contains a non-zero fractional part, scientific notation). When this
// returns false, callers fall back to the existing binary64 path.
static bool tryIntegerArithmeticText(const FPValue &lv, const FPValue &rv,
                                     const std::string &op, std::string &out) {
	if (op != "+" && op != "-" && op != "*") return false;
	// Both operands must be numeric and have integer-valued source_text.
	if (!isNumericType(lv) || !isNumericType(rv)) return false;
	std::string l_text, r_text;
	if (lv.type == FPValue::Type::Integer) {
		l_text = std::to_string(lv.int_val);
	} else if (lv.type == FPValue::Type::JsonVal && lv.json_val && yyjson_is_int(lv.json_val)) {
		l_text = jsonNumberText(lv.json_val);
	} else if (!lv.source_text.empty()) {
		l_text = lv.source_text;
	} else {
		return false;
	}
	if (rv.type == FPValue::Type::Integer) {
		r_text = std::to_string(rv.int_val);
	} else if (rv.type == FPValue::Type::JsonVal && rv.json_val && yyjson_is_int(rv.json_val)) {
		r_text = jsonNumberText(rv.json_val);
	} else if (!rv.source_text.empty()) {
		r_text = rv.source_text;
	} else {
		return false;
	}
	// Reject scientific notation; accept Decimal text with all-zero
	// fractional part by stripping it.
	auto stripFractionalZeros = [](std::string &s) -> bool {
		size_t dot = s.find('.');
		if (dot == std::string::npos) return true;
		std::string frac = s.substr(dot + 1);
		for (char ch : frac) {
			if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
			if (ch != '0') return false;  // non-zero fraction: defer to binary64
		}
		s.erase(dot);
		return true;
	};
	// FP-18 SKEPTIC (2026-06-30): Track original fractional-digit count
	// for each operand so we can preserve Decimal scale on `*` (Python
	// Decimal: result scale = sum of operand scales). For `+`/`-`, the
	// result scale is max of operand scales, but since this path only
	// triggers when both operands' fractional parts are all zeros, the
	// max is just the larger of the two zero-fraction counts.
	auto fractionalDigitCount = [](const std::string &s) -> int {
		size_t dot = s.find('.');
		if (dot == std::string::npos) return 0;
		return static_cast<int>(s.size() - dot - 1);
	};
	int l_frac = fractionalDigitCount(l_text);
	int r_frac = fractionalDigitCount(r_text);
	if (l_text.find('e') != std::string::npos || l_text.find('E') != std::string::npos) return false;
	if (r_text.find('e') != std::string::npos || r_text.find('E') != std::string::npos) return false;
	if (!stripFractionalZeros(l_text)) return false;
	if (!stripFractionalZeros(r_text)) return false;
	// Extract signs and magnitudes.
	bool l_neg = false, r_neg = false;
	if (!l_text.empty() && (l_text[0] == '-' || l_text[0] == '+')) {
		l_neg = l_text[0] == '-';
		l_text.erase(0, 1);
	}
	if (!r_text.empty() && (r_text[0] == '-' || r_text[0] == '+')) {
		r_neg = r_text[0] == '-';
		r_text.erase(0, 1);
	}
	for (char ch : l_text) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
	}
	for (char ch : r_text) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
	}
	l_text = stripLeadingIntegerZeros(l_text);
	r_text = stripLeadingIntegerZeros(r_text);

	std::string magnitude;
	bool result_neg = false;
	if (op == "+") {
		if (l_neg == r_neg) {
			magnitude = addIntegerMagnitudes(l_text, r_text);
			result_neg = l_neg && magnitude != "0";
		} else {
			bool swapped_neg = false;
			if (!subtractIntegerMagnitudes(l_text, r_text, magnitude, swapped_neg)) return false;
			// subtractIntegerMagnitudes returns |a-b| with `negative` flag
			// indicating whether |b| > |a|. Combined with input signs: if
			// l was negative and |l| > |r|, result is negative. If r was
			// negative and |r| > |l|, result is negative.
			result_neg = (l_neg && !swapped_neg) || (r_neg && swapped_neg);
			if (magnitude == "0") result_neg = false;
		}
	} else if (op == "-") {
		// a - b = a + (-b): flip r sign and reuse addition logic.
		r_neg = !r_neg;
		if (l_neg == r_neg) {
			magnitude = addIntegerMagnitudes(l_text, r_text);
			result_neg = l_neg && magnitude != "0";
		} else {
			bool swapped_neg = false;
			if (!subtractIntegerMagnitudes(l_text, r_text, magnitude, swapped_neg)) return false;
			result_neg = (l_neg && !swapped_neg) || (r_neg && swapped_neg);
			if (magnitude == "0") result_neg = false;
		}
	} else {  // op == "*"
		magnitude = multiplyIntegerMagnitudes(l_text, r_text);
		result_neg = (l_neg != r_neg) && magnitude != "0";
	}
	// Cap at 10000 digits to prevent OOM (mirrors powerIntegerExactText).
	if (magnitude.size() > 10000) return false;
	// FP-18 SKEPTIC (2026-06-30): Preserve Decimal scale per Python
	// semantics. For `*`, result scale = sum of operand scales. For
	// `+`/`-`, result scale = max of operand scales. Since this path
	// only triggers when both operands' fractional parts are all zeros,
	// the scale is just trailing zeros appended to the integer magnitude.
	int result_frac = 0;
	if (op == "*") {
		result_frac = l_frac + r_frac;
	} else {
		result_frac = std::max(l_frac, r_frac);
	}
	if (result_frac == 0) {
		// Integer-valued operands with no Decimal scale; render as "N.0"
		// per §5.5.8 Decimal toString format (-)?#0.0#.
		out = (result_neg ? "-" : "") + magnitude + ".0";
	} else {
		// Decimal-typed operands; preserve scale. magnitude has no
		// fractional digits (operands had only zeros), so pad with zeros.
		out = (result_neg ? "-" : "") + magnitude + "." + std::string(result_frac, '0');
	}
	return true;
}

// FP-01 EXPLORER QA-001/QA-002 (2026-08-16): Exact Decimal string
// arithmetic mirroring the Python fallback's `decimal` module semantics
// (default context: 28 significant digits, ROUND_HALF_EVEN).
//
// The binary64 paths re-render IEEE 754 doubles at a fixed decimal scale,
// so decimals with more than 16 significant digits were silently corrupted
// by identity operations (`0.6666666666666666 * 1` -> `0.66666666666666663`,
// `0.1 + 1e-28` -> binary64 noise, subtraction catastrophic cancellation to
// `0.0`), and division rendered the double quotient so `2.0 / 3 =
// 0.6666666666666666` evaluated TRUE natively but FALSE in the Python
// fallback. Spec: §4.1.4 "implementations should use fixed-precision
// decimal formats to ensure that decimal values are accurately
// represented"; §6.6.2 "/" — "The result of a division is always Decimal,
// even if the inputs are both Integer". The Python core engine is the R4
// conformance engine, so its Decimal semantics are canonical; these
// helpers reproduce them for the native path.
struct FpDecimalDigits {
	bool neg = false;
	std::string digits;  // decimal digits, leading zeros stripped; "0" for zero
	int exp = 0;         // value = (neg ? -1 : 1) * int(digits) * 10^exp
};

// Parse an FPValue into exact decimal digits. Only Integer values, JSON
// integers, and Decimals carrying a plain (non-scientific) source_text are
// eligible; anything else (JSON reals, text-less Decimals) returns false so
// callers defer to the existing binary64 path.
static bool parseFpDecimalDigits(const FPValue &v, FpDecimalDigits &out) {
	out.neg = false;
	out.digits = "0";
	out.exp = 0;
	std::string text;
	if (v.type == FPValue::Type::Integer) {
		text = std::to_string(v.int_val);
	} else if (v.type == FPValue::Type::JsonVal && v.json_val && yyjson_is_int(v.json_val)) {
		text = jsonNumberText(v.json_val);
	} else if (!v.source_text.empty()) {
		text = v.source_text;
	} else {
		return false;
	}
	if (text.find('e') != std::string::npos || text.find('E') != std::string::npos) return false;
	size_t start = 0;
	if (!text.empty() && (text[0] == '-' || text[0] == '+')) {
		out.neg = text[0] == '-';
		start = 1;
	}
	std::string digits;
	int frac = 0;
	bool seen_dot = false;
	for (size_t i = start; i < text.size(); ++i) {
		char ch = text[i];
		if (ch == '.') {
			if (seen_dot) return false;
			seen_dot = true;
		} else if (std::isdigit(static_cast<unsigned char>(ch))) {
			digits += ch;
			if (seen_dot) ++frac;
		} else {
			return false;
		}
	}
	if (digits.empty()) return false;
	out.digits = stripLeadingIntegerZeros(digits);
	out.exp = -frac;
	return true;
}

// Round to at most 28 significant digits, ROUND_HALF_EVEN (Python decimal
// default context). Carries adjust the exponent.
static void roundFpDecimalTo28(FpDecimalDigits &d) {
	if (d.digits == "0") return;
	size_t n = d.digits.size();
	if (n <= 28) return;
	size_t cut = n - 28;
	std::string kept = d.digits.substr(0, 28);
	char round_digit = d.digits[28];
	bool nonzero_after = false;
	for (size_t i = 29; i < n; ++i) {
		if (d.digits[i] != '0') {
			nonzero_after = true;
			break;
		}
	}
	bool round_up;
	if (round_digit > '5') {
		round_up = true;
	} else if (round_digit < '5') {
		round_up = false;
	} else {
		round_up = nonzero_after || ((kept[27] - '0') % 2 == 1);
	}
	if (round_up) {
		int carry = 1;
		for (int i = 27; i >= 0 && carry; --i) {
			int cur = kept[static_cast<size_t>(i)] - '0' + carry;
			kept[static_cast<size_t>(i)] = static_cast<char>('0' + (cur % 10));
			carry = cur / 10;
		}
		if (carry) {
			// 99..9 -> 100..0: keep 28 significant digits and bump the exponent.
			kept.insert(kept.begin(), '1');
			kept = kept.substr(0, 28);
			d.digits = kept;
			d.exp += static_cast<int>(cut) + 1;
			return;
		}
	}
	d.digits = kept;
	d.exp += static_cast<int>(cut);
}

// a ± b. Mirrors Python decimal add/sub: operands align at min(exponents)
// (the ideal exponent for exact results). Zero-sign rules per IBM decimal
// arithmetic: same-sign operands keep the sign even for zero; opposite-sign
// cancellation yields POSITIVE zero unless both operands were zero, in
// which case the LEFT operand's sign is kept.
static FpDecimalDigits fpDecAddSub(FpDecimalDigits a, FpDecimalDigits b, bool subtract) {
	if (subtract) b.neg = !b.neg;
	int e = std::min(a.exp, b.exp);
	if (a.exp > e) {
		a.digits.append(static_cast<size_t>(a.exp - e), '0');
		a.exp = e;
	}
	if (b.exp > e) {
		b.digits.append(static_cast<size_t>(b.exp - e), '0');
		b.exp = e;
	}
	FpDecimalDigits out;
	out.exp = e;
	if (a.neg == b.neg) {
		out.digits = addIntegerMagnitudes(a.digits, b.digits);
		// Keep the sign even for zero results: Python gives
		// Decimal('-0.0') + Decimal('-0.0') == Decimal('-0.0').
		out.neg = a.neg;
	} else {
		bool swapped_neg = false;
		std::string magnitude;
		if (!subtractIntegerMagnitudes(a.digits, b.digits, magnitude, swapped_neg)) {
			out.digits = "0";
			out.neg = false;
			return out;
		}
		out.digits = magnitude;
		out.neg = (a.neg && !swapped_neg) || (b.neg && swapped_neg);
		if (magnitude == "0") {
			// Opposite-sign cancellation: both-zero operands keep the sign
			// of the LEFT operand (Decimal('-0.0') + Decimal('0.0') ->
			// -0.0), while nonzero operands cancelling to zero give a
			// POSITIVE zero (Decimal('-1') + Decimal('1.0') -> 0.0).
			out.neg = (a.digits == "0" && b.digits == "0") ? a.neg : false;
		}
	}
	roundFpDecimalTo28(out);
	return out;
}

// a * b. Python decimal multiplication keeps the XOR sign even for zero
// results (Decimal('0.0') * -1 -> -0.0) and the ideal exponent ea + eb.
static FpDecimalDigits fpDecMul(const FpDecimalDigits &a, const FpDecimalDigits &b) {
	FpDecimalDigits out;
	out.digits = multiplyIntegerMagnitudes(a.digits, b.digits);
	out.exp = a.exp + b.exp;
	out.neg = (a.neg != b.neg);
	roundFpDecimalTo28(out);
	return out;
}

// a / b (caller guarantees b is non-zero). Long division streams quotient
// digits until the remainder reaches zero (exact) or 28 significant digits
// are available (then ROUND_HALF_EVEN). The exponent falls out naturally:
// value = (a.digits / b.digits) * 10^(a.exp - b.exp - fractional_digits).
// Verified against Python for exact quotients ('2.0 / 2' -> 1.0,
// '10 / 0.1' -> 100.0, '1 / 4' -> 0.25), padded fractions ('1 / 8'),
// leading-fraction zeros ('1 / 1000000' -> 0.000001), and inexact 28-digit
// quotients ('2.0 / 3', '7.0 / 6.0', '12345678901234567890.0 / 7.0').
static FpDecimalDigits fpDecDiv(const FpDecimalDigits &a, const FpDecimalDigits &b) {
	FpDecimalDigits out;
	out.neg = (a.neg != b.neg);  // sign preserved even for zero quotients
	std::string divisor = stripLeadingIntegerZeros(b.digits);
	if (stripLeadingIntegerZeros(a.digits) == "0") {
		out.digits = "0";
		out.exp = a.exp - b.exp;
		return out;
	}
	// Integer part: schoolbook long division over a.digits. Bring down one
	// digit at a time (rem = rem*10 + digit), then peel off the divisor.
	std::string rem = "0";
	std::string sig;
	for (char c : a.digits) {
		rem = (rem == "0") ? std::string(1, c) : (rem + c);
		rem = stripLeadingIntegerZeros(rem);
		int qd = 0;
		while (true) {
			std::string diff;
			bool neg_flag = false;
			if (!subtractIntegerMagnitudes(rem, divisor, diff, neg_flag)) break;
			if (neg_flag) break;
			rem = diff;
			++qd;
		}
		sig += static_cast<char>('0' + qd);
	}
	bool exact = (rem == "0");
	int frac_len = 0;
	// Fractional digit stream until exact or 29 significant digits. The 29th
	// digit is the rounding guard: roundFpDecimalTo28 needs it to round
	// half-even (e.g. `22 / 7` -> 3.142857142857142857142857143, the final
	// 3 carried from the dropped 8).
	while (!exact && stripLeadingIntegerZeros(sig).size() < 29 && frac_len < 128) {
		rem = stripLeadingIntegerZeros(rem + '0');
		int qd = 0;
		while (true) {
			std::string diff;
			bool neg_flag = false;
			if (!subtractIntegerMagnitudes(rem, divisor, diff, neg_flag)) break;
			if (neg_flag) break;
			rem = diff;
			++qd;
		}
		sig += static_cast<char>('0' + qd);
		++frac_len;
		rem = stripLeadingIntegerZeros(rem);
		if (rem == "0") exact = true;
	}
	// Tie-break continuation: when the 29th significant digit (the rounding
	// guard) is exactly '5' and the quotient is not exact, ROUND_HALF_EVEN
	// needs to know whether any nonzero digit follows. A non-exact quotient
	// always produces one within ~log10(divisor) digits (an all-zero tail
	// would force the remainder to zero, i.e. exactness), so this loop
	// terminates quickly; the 512 cap is pure paranoia.
	if (!exact) {
		std::string s29 = stripLeadingIntegerZeros(sig);
		if (s29.size() >= 29 && s29[28] == '5') {
			while (frac_len < 512) {
				rem = stripLeadingIntegerZeros(rem + '0');
				int qd = 0;
				while (true) {
					std::string diff;
					bool neg_flag = false;
					if (!subtractIntegerMagnitudes(rem, divisor, diff, neg_flag)) break;
					if (neg_flag) break;
					rem = diff;
					++qd;
				}
				sig += static_cast<char>('0' + qd);
				++frac_len;
				rem = stripLeadingIntegerZeros(rem);
				if (qd != 0) break;          // nonzero after the guard: round up
				if (rem == "0") {
					exact = true;  // genuine tie at the guard digit
					break;
				}
			}
		}
	}
	out.digits = stripLeadingIntegerZeros(sig);
	out.exp = a.exp - b.exp - frac_len;
	// Python's `decimal` context applies its 28-significant-digit precision
	// to division results unconditionally — even quotients that terminate
	// exactly (e.g. `9999999999999999999999999999.99999999 / 1`) are capped
	// at 28 significant digits with ROUND_HALF_EVEN.
	roundFpDecimalTo28(out);
	return out;
}

// Plain-notation rendering mirroring the Python fallback's
// `format(d, "f")` + `".0"` when no decimal point is present (§5.5.8
// Decimal toString format `(-)?#0.0#` forbids scientific notation).
static std::string fpDecToPlainText(const FpDecimalDigits &d) {
	if (d.digits == "0") {
		// Python `format(Decimal("0E-7"), "f")` -> "0.0000000": zero keeps
		// its ideal-exponent scale (`0 * 0.0000001` -> `0.0000000`).
		if (d.exp >= 0) return d.neg ? "-0.0" : "0.0";
		std::string text = "0." + std::string(static_cast<size_t>(-d.exp) - 1, '0') + "0";
		return (d.neg ? "-" : "") + text;
	}
	const std::string &digits = d.digits;
	std::string text;
	if (d.exp >= 0) {
		text = digits + std::string(static_cast<size_t>(d.exp), '0') + ".0";
	} else {
		size_t frac = static_cast<size_t>(-d.exp);
		if (digits.size() > frac) {
			text = digits.substr(0, digits.size() - frac) + "." + digits.substr(digits.size() - frac);
		} else {
			text = "0." + std::string(frac - digits.size(), '0') + digits;
		}
	}
	return (d.neg ? "-" : "") + text;
}

// Exact decimal digits of a number text (plain or exponent notation).
static bool fpDecFromNumberText(const std::string &text, FpDecimalDigits &out) {
	out.neg = false;
	out.digits = "0";
	out.exp = 0;
	size_t start = 0;
	if (!text.empty() && (text[0] == '-' || text[0] == '+')) {
		out.neg = text[0] == '-';
		start = 1;
	}
	size_t end = text.find_first_of("eE");
	if (end == std::string::npos) end = text.size();
	std::string digits;
	int frac = 0;
	bool seen_dot = false;
	for (size_t i = start; i < end; ++i) {
		char ch = text[i];
		if (ch == '.') {
			if (seen_dot) return false;
			seen_dot = true;
		} else if (std::isdigit(static_cast<unsigned char>(ch))) {
			digits += ch;
			if (seen_dot) ++frac;
		} else {
			return false;
		}
	}
	if (digits.empty()) return false;
	int exponent = 0;
	if (end < text.size()) {
		size_t i = end + 1;
		bool negative = false;
		if (i < text.size() && (text[i] == '-' || text[i] == '+')) {
			negative = text[i] == '-';
			++i;
		}
		if (i >= text.size()) return false;
		for (; i < text.size(); ++i) {
			if (!std::isdigit(static_cast<unsigned char>(text[i]))) return false;
			exponent = exponent * 10 + (text[i] - '0');
		}
		if (negative) exponent = -exponent;
	}
	out.digits = stripLeadingIntegerZeros(digits);
	out.exp = exponent - frac;
	return true;
}

// QA-D02-002 (v0.0.31): cross-unit Quantity equivalence in exact Decimal,
// mirroring the Python fallback (`equality.py::_quantities_equivalent`):
// both values are scaled to the base unit, and the pair is equivalent when
// |left - right| is strictly less than the half-width of the least precise
// operand (§6.1.2, precision of trailing zeroes ignored). The binary64 form
// let rounding noise decide the exact-boundary pairs (`1 'cm' ~ 15 'mm'`
// was TRUE natively and FALSE in the fallback), exactly the defect class
// QA-D02-001 (v0.0.29) fixed for same-unit pairs. Returns -1 when an
// operand carries no exact decimal text, so the caller keeps its binary64
// path.
static int exactCrossUnitQuantityState(const FPValue &left, const FPValue &right, double left_scale,
                                       double right_scale, int left_dp, int right_dp) {
	if (left_dp < 0) left_dp = 0;
	if (right_dp < 0) right_dp = 0;
	std::string left_text, right_text;
	FpDecimalDigits l, r, ls, rs;
	if (!quantityValueTextForComparison(left, left_text) ||
	    !quantityValueTextForComparison(right, right_text) ||
	    !fpDecFromNumberText(left_text, l) || !fpDecFromNumberText(right_text, r) ||
	    !fpDecFromNumberText(shortestRoundTripText(std::abs(left_scale)), ls) ||
	    !fpDecFromNumberText(shortestRoundTripText(std::abs(right_scale)), rs)) {
		return -1;
	}
	FpDecimalDigits left_value = fpDecMul(l, ls);
	FpDecimalDigits right_value = fpDecMul(r, rs);
	FpDecimalDigits five;
	five.digits = "5";
	five.exp = -1;
	FpDecimalDigits left_unit, right_unit;
	left_unit.digits = "1";
	left_unit.exp = -left_dp;
	right_unit.digits = "1";
	right_unit.exp = -right_dp;
	FpDecimalDigits left_half = fpDecMul(fpDecMul(five, left_unit), ls);
	FpDecimalDigits right_half = fpDecMul(fpDecMul(five, right_unit), rs);
	FpDecimalDigits tolerance = left_half;
	if (compareDecimalText(fpDecToPlainText(right_half), fpDecToPlainText(left_half)) > 0) {
		tolerance = right_half;
	}
	FpDecimalDigits diff = fpDecAddSub(left_value, right_value, true);
	diff.neg = false;
	return compareDecimalText(fpDecToPlainText(diff), fpDecToPlainText(tolerance)) < 0 ? 1 : 0;
}

// Exact Decimal arithmetic for +, -, *, / over operands that carry exact
// decimal digits. Returns the canonical plain source text; false defers to
// the binary64 path (division-by-zero is the caller's responsibility).
// Compare non-negative decimal digit strings by numeric magnitude.
// Leading zeros are tolerated on either side.
static int compareDigitMagnitudes(const std::string &a, const std::string &b) {
	size_t as = a.find_first_not_of('0');
	size_t bs = b.find_first_not_of('0');
	if (as == std::string::npos && bs == std::string::npos) return 0;
	if (as == std::string::npos) return -1;
	if (bs == std::string::npos) return 1;
	size_t alen = a.size() - as;
	size_t blen = b.size() - bs;
	if (alen != blen) return alen < blen ? -1 : 1;
	for (size_t i = 0; i < alen; ++i) {
		if (a[as + i] != b[bs + i]) return a[as + i] < b[bs + i] ? -1 : 1;
	}
	return 0;
}

// a -= b in place for digit magnitudes with a >= b.
static void subtractDigitMagnitudesInPlace(std::string &a, const std::string &b) {
	int borrow = 0;
	int ai = static_cast<int>(a.size()) - 1;
	int bi = static_cast<int>(b.size()) - 1;
	while (ai >= 0 || bi >= 0 || borrow) {
		int cur = (ai >= 0 ? a[static_cast<size_t>(ai)] - '0' : 0)
		          - borrow
		          - (bi >= 0 ? b[static_cast<size_t>(bi)] - '0' : 0);
		if (cur < 0) {
			cur += 10;
			borrow = 1;
		} else {
			borrow = 0;
		}
		if (ai >= 0) a[static_cast<size_t>(ai)] = static_cast<char>('0' + cur);
		--ai;
		--bi;
	}
}

// Truncated long division over digit magnitudes: n = q*d + r, 0 <= r < d.
static void divModDigitMagnitudes(const std::string &n, const std::string &d,
                                  std::string &q, std::string &r) {
	q.clear();
	std::string rem;
	for (char ch : n) {
		// Appending a digit to the remainder string is rem*10 + digit.
		rem += ch;
		rem = stripLeadingIntegerZeros(rem);
		int qd = 0;
		while (compareDigitMagnitudes(rem, d) >= 0) {
			subtractDigitMagnitudesInPlace(rem, d);
			rem = stripLeadingIntegerZeros(rem);
			++qd;
		}
		q += static_cast<char>('0' + qd);
	}
	q = stripLeadingIntegerZeros(q);
	r = rem.empty() ? "0" : stripLeadingIntegerZeros(rem);
}

static bool tryDecimalArithmeticText(const FPValue &lv, const FPValue &rv,
                                     const std::string &op, std::string &out) {
	if (op != "+" && op != "-" && op != "*" && op != "/" && op != "div" && op != "mod") return false;
	FpDecimalDigits a, b;
	if (!parseFpDecimalDigits(lv, a)) return false;
	if (!parseFpDecimalDigits(rv, b)) return false;
	if ((op == "/" || op == "div" || op == "mod") && b.digits == "0") return false;
	FpDecimalDigits r;
	if (op == "+") {
		r = fpDecAddSub(a, b, false);
	} else if (op == "-") {
		r = fpDecAddSub(a, b, true);
	} else if (op == "*") {
		r = fpDecMul(a, b);
	} else if (op == "div" || op == "mod") {
		// FHIRPath §6.6.5/§6.6.6 truncated division and its remainder,
		// computed exactly over the operand digit strings (FP-18 doctrine:
		// never through binary64 trunc/fmod, which silently round operands
		// beyond 2^53). Aligned exponents cancel: a = A'*10^e, b = B'*10^e,
		// so a/b = A'/B' exactly; the remainder carries exponent e with the
		// dividend's sign (truncated-division convention, mirroring the
		// Python fallback's Decimal semantics).
		int e = std::min(a.exp, b.exp);
		if (a.exp > e) a.digits.append(static_cast<size_t>(a.exp - e), '0');
		if (b.exp > e) b.digits.append(static_cast<size_t>(b.exp - e), '0');
		std::string qdigits, rdigits;
		divModDigitMagnitudes(a.digits, b.digits, qdigits, rdigits);
		if (op == "div") {
			bool qneg = (a.neg != b.neg) && qdigits != "0";
			out = (qneg ? "-" : "") + qdigits;
			return true;
		}
		FpDecimalDigits m;
		m.neg = a.neg && rdigits != "0";
		m.digits = rdigits;
		m.exp = e;
		out = (e >= 0)
			? (m.neg ? "-" : "") + rdigits
			: fpDecToPlainText(m);
		return true;
	} else {
		r = fpDecDiv(a, b);
		// FP-18 HISTORIAN QA-003 + FP-01 EXPLORER QA-002: the fallback's
		// `div` quantizes integral quotients to exactly one decimal place
		// (§5.5.8 `(-)?#0.0#`): `2 / 0.6666666666666666666666666667`
		// displays '3.0', not '3.000000000000000000000000000'. The quantize
		// requires the coefficient to fit the 28-digit context; beyond that
		// (guarded InvalidOperation in Python) the value passes through and
		// the renderer appends ".0".
		bool integral = (r.digits == "0") || r.exp >= 0;
		if (!integral) {
			size_t frac = static_cast<size_t>(-r.exp);
			if (frac <= r.digits.size()) {
				integral = true;
				for (size_t i = r.digits.size() - frac; i < r.digits.size(); ++i) {
					if (r.digits[i] != '0') {
						integral = false;
						break;
					}
				}
			}
		}
		if (integral) {
			std::string magnitude = r.digits;
			if (r.exp < 0 && static_cast<size_t>(-r.exp) < magnitude.size()) {
				magnitude = magnitude.substr(0, magnitude.size() - static_cast<size_t>(-r.exp));
			} else if (r.exp < 0) {
				magnitude = "0";
			}
			if (r.exp > 0) {
				magnitude += std::string(static_cast<size_t>(r.exp), '0');
			}
			magnitude = stripLeadingIntegerZeros(magnitude);
			if (magnitude.size() + 1 <= 28) {
				r.digits = stripLeadingIntegerZeros(magnitude + "0");
				r.exp = -1;
			}
		}
	}
	out = fpDecToPlainText(r);
	return true;
}


// integer exponents on integer base values. Returns the Decimal-shaped
// source text (e.g. "18446744073709551616.0"). Returns false if exact
// computation is not applicable (negative base, fractional base, exponent
// out of integer range).
// FP-11 SKEPTIC QA-002 (2026-08-17): Round a plain (no-exponent) decimal
// text to at most `sig` significant digits using ROUND_HALF_EVEN, mirroring
// the Python fallback's 28-digit Decimal context so Decimal-base power()
// results rendered by both engines agree digit-for-digit. Same rounding
// core as exactDecimalRatioText above.
static std::string roundDecimalTextHalfEvenSig(const std::string &text, size_t sig = 28) {
	if (text.empty()) return text;
	bool neg = text[0] == '-';
	std::string body = neg ? text.substr(1) : text;
	size_t dot = body.find('.');
	std::string ip = dot == std::string::npos ? body : body.substr(0, dot);
	std::string fp = dot == std::string::npos ? "" : body.substr(dot + 1);
	std::string all = ip + fp;
	size_t first_sig = all.find_first_not_of('0');
	if (first_sig == std::string::npos || all.size() - first_sig <= sig) {
		return text;
	}
	size_t ip_len = ip.size();
	size_t cut = first_sig + sig;
	char next = all[cut];
	bool round_up;
	if (next > '5') {
		round_up = true;
	} else if (next < '5') {
		round_up = false;
	} else {
		bool rest_nonzero = false;
		for (size_t i = cut + 1; i < all.size(); ++i) {
			if (all[i] != '0') {
				rest_nonzero = true;
				break;
			}
		}
		round_up = rest_nonzero || ((all[cut - 1] - '0') % 2 == 1);
	}
	std::string rounded = all.substr(0, cut);
	size_t new_ip_len = ip_len;
	if (round_up) {
		int i = static_cast<int>(cut) - 1;
		for (; i >= 0; --i) {
			if (rounded[static_cast<size_t>(i)] == '9') {
				rounded[static_cast<size_t>(i)] = '0';
			} else {
				rounded[static_cast<size_t>(i)] = static_cast<char>(rounded[static_cast<size_t>(i)] + 1);
				break;
			}
		}
		if (i < 0) {
			rounded = "1" + rounded;
			new_ip_len += 1;
		}
	}
	// Zero-fill the dropped digit positions so the magnitude is preserved,
	// matching the Python fallback's Decimal.normalize() under a 28-digit
	// context (e.g. (2).power(1024) keeps 308 integer digits with the tail
	// beyond 28 significant digits zeroed).
	if (rounded.size() < all.size()) {
		rounded += std::string(all.size() - rounded.size(), '0');
	}
	std::string out;
	if (new_ip_len >= rounded.size()) {
		out = rounded;
	} else {
		out = rounded.substr(0, new_ip_len) + "." + rounded.substr(new_ip_len);
	}
	return (neg ? "-" : "") + out;
}

// Long division of two unsigned integer digit-string magnitudes, producing
// a plain decimal text with up to max_frac fractional digits. `exact` tells
// the caller whether the division terminated (remainder reached zero).
static bool divideIntegerMagnitudeText(const std::string &num, const std::string &den,
                                       size_t max_frac, std::string &out, bool &exact) {
	exact = false;
	std::string d = stripLeadingIntegerZeros(den);
	std::string n = stripLeadingIntegerZeros(num);
	if (d == "0" || d.size() > 10000) return false;
	if (n == "0") {
		out = "0";
		exact = true;
		return true;
	}
	// Schoolbook long division: consume numerator digits one at a time.
	std::string ip;
	std::string rem = "0";
	size_t idx = 0;
	auto bring_down = [&](char digit, std::string &cur) {
		cur = stripLeadingIntegerZeros(cur + digit);
		if (cur.empty()) cur = "0";
	};
	auto compare_magnitudes = [](const std::string &a, const std::string &b) -> int {
		std::string x = stripLeadingIntegerZeros(a);
		std::string y = stripLeadingIntegerZeros(b);
		if (x.size() != y.size()) return x.size() < y.size() ? -1 : 1;
		if (x == y) return 0;
		return x < y ? -1 : 1;
	};
	while (idx < n.size()) {
		bring_down(n[idx], rem);
		++idx;
		int q = 0;
		while (compare_magnitudes(rem, d) >= 0) {
			// subtract d from rem
			std::string a = rem;
			std::string b = d;
			while (b.size() < a.size()) b.insert(b.begin(), '0');
			int borrow = 0;
			for (int i = static_cast<int>(a.size()) - 1; i >= 0; --i) {
				int cur = (a[static_cast<size_t>(i)] - '0') - (b[static_cast<size_t>(i)] - '0') - borrow;
				if (cur < 0) {
					cur += 10;
					borrow = 1;
				} else {
					borrow = 0;
				}
				a[static_cast<size_t>(i)] = static_cast<char>('0' + cur);
			}
			rem = stripLeadingIntegerZeros(a);
			if (rem.empty()) rem = "0";
			++q;
		}
		ip.push_back(static_cast<char>('0' + q));
	}
	ip = stripLeadingIntegerZeros(ip);
	if (ip.empty()) ip = "0";
	std::string frac;
	while (rem != "0") {
		if (frac.size() >= max_frac) {
			out = ip + "." + frac;
			return true;
		}
		bring_down('0', rem);
		int q = 0;
		while (compare_magnitudes(rem, d) >= 0) {
			std::string a = rem;
			std::string b = d;
			while (b.size() < a.size()) b.insert(b.begin(), '0');
			int borrow = 0;
			for (int i = static_cast<int>(a.size()) - 1; i >= 0; --i) {
				int cur = (a[static_cast<size_t>(i)] - '0') - (b[static_cast<size_t>(i)] - '0') - borrow;
				if (cur < 0) {
					cur += 10;
					borrow = 1;
				} else {
					borrow = 0;
				}
				a[static_cast<size_t>(i)] = static_cast<char>('0' + cur);
			}
			rem = stripLeadingIntegerZeros(a);
			if (rem.empty()) rem = "0";
			++q;
		}
		frac.push_back(static_cast<char>('0' + q));
	}
	exact = true;
	out = ip + (frac.empty() ? "" : "." + frac);
	return true;
}

// FP-11 EXPLORER QA-002 (2026-08-17): 28-significant-digit Decimal power for
// plain-decimal bases with integral exponents whose exact magnitude text
// would exceed the 10000-digit anti-DoS cap, whose |exponent| exceeds the
// exact-loop bound, or whose scale·|exponent| exceeds the exact
// long-division bound. The Python fallback computes Decimal pow under a
// 28-digit correctly-rounded context with no magnitude cap, so degrading to
// std::pow here diverged in both value and rendering
// (1.0000001.power(1000000) -> std::pow 1.1051709126143208, wrong at the
// 11th significant digit, vs Decimal 1.105170912549793416638382709;
// 0.000000000000000000000000001.power(2) -> binary64 underflow rendering
// '0.0' vs the exact '1e-54' text). Algorithm: binary exponentiation over a
// 64-digit guarded mantissa plus a dropped-power-of-ten counter (~1e-58
// relative accuracy, far beyond the 28th significant digit), then
// ROUND_HALF_EVEN rounding to 28 significant digits via
// roundDecimalTextHalfEvenSig, mirroring the Python Decimal context.
// Validated against CPython Decimal for positive and negative exponents
// (1.0000001^1000000, 0.5^100000, 0.5^-2000, 0.751^-99999).
static bool powerDecimalGuarded28Text(const std::string &digits, int scale,
                                      int64_t exp_int, bool negative,
                                      std::string &out) {
	if (exp_int == 0) return false;
	int64_t e = exp_int < 0 ? -exp_int : exp_int;
	const size_t K = 64;
	std::string r = "1", b = digits;
	long long r_drop = 0, b_drop = 0;
	auto mul_guarded = [&K](const std::string &a, long long a_drop,
	                        const std::string &b, long long b_drop,
	                        std::string &c, long long &c_drop) {
		std::string p = multiplyIntegerMagnitudes(a, b);
		c_drop = a_drop + b_drop;
		if (p.size() > K) {
			size_t shift = p.size() - K;
			p.resize(K);
			c_drop += static_cast<long long>(shift);
		}
		c = stripLeadingIntegerZeros(p);
	};
	while (e > 0) {
		if (e & 1) mul_guarded(r, r_drop, b, b_drop, r, r_drop);
		e >>= 1;
		if (e > 0) mul_guarded(b, b_drop, b, b_drop, b, b_drop);
	}
	if (r == "0") {
		out = "0";
		return true;
	}
	auto place_point = [](const std::string &d, long long point, std::string &text) -> bool {
		if (point <= 0) {
			if (-point > 1000000) return false;
			text = "0." + std::string(static_cast<size_t>(-point), '0') + d;
		} else if (point >= static_cast<long long>(d.size())) {
			if (point > 1000000) return false;
			text = d + std::string(static_cast<size_t>(point - d.size()), '0');
		} else {
			text = d.substr(0, static_cast<size_t>(point)) + "." +
			       d.substr(static_cast<size_t>(point));
		}
		return true;
	};
	std::string text;
	if (exp_int > 0) {
		// value = digits^e × 10^-(scale·e) = r × 10^(r_drop - scale·e)
		long long point = static_cast<long long>(r.size()) + r_drop -
		                  static_cast<long long>(scale) * exp_int;
		if (!place_point(r, point, text)) return false;
	} else {
		// base^-e = 10^(scale·e - r_drop) / r = (10^k / r) × 10^(P - k)
		long long P = static_cast<long long>(scale) * e - r_drop;
		size_t k = r.size() + 44;
		std::string numerator = "1" + std::string(k, '0');
		std::string qtext;
		bool exact_div = false;
		if (!divideIntegerMagnitudeText(numerator, r, 0, qtext, exact_div)) return false;
		std::string qd;
		for (char ch : qtext) {
			if (std::isdigit(static_cast<unsigned char>(ch))) qd.push_back(ch);
		}
		qd = stripLeadingIntegerZeros(qd);
		if (qd == "0" || qd.empty()) {
			out = "0";
			return true;
		}
		long long point = static_cast<long long>(qd.size()) + P - static_cast<long long>(k);
		if (!place_point(qd, point, text)) return false;
	}
	text = roundDecimalTextHalfEvenSig(text, 28);
	bool result_negative = negative && ((exp_int % 2) != 0);
	out = (result_negative ? "-" : "") + text;
	return true;
}

// FP-11 SKEPTIC QA-002 (2026-08-17): Exact Decimal power for plain-decimal
// bases with integral exponents, superseding the integer-only
// powerIntegerExactText (2026-06-29). std::pow leaked binary64 noise for
// Decimal bases (1.1.power(2) -> 1.2100000000000002) and for negative
// integral exponents (10.power(-1) -> 0.10000000000000001), diverging from
// the Python fallback's Decimal.pow. Computes magnitude^|exp| exactly via
// repeated string multiplication, places the decimal point, and rounds to
// 28 significant digits ROUND_HALF_EVEN (mirroring the Python Decimal
// context). exp_int == 0/1 are handled by the caller. Returns false when
// guards fail (scientific base text, oversized digits, huge |exponent|);
// the caller falls back to the std::pow path.
static bool powerDecimalExactText(const FPValue &baseVal, int64_t exp_int, std::string &out) {
	if (exp_int == 0) {
		out = "1";
		return true;
	}
	// FP-11 EXPLORER QA-002 (2026-08-17): raised from ±1024. Larger integral
	// exponents now route through powerDecimalGuarded28Text (log-time
	// binary exponentiation) when the exact loop would exceed the
	// 10000-digit cap, so Decimal bases no longer silently degrade to
	// std::pow. Beyond ±1e15 keep the binary64 degrade (absurd exponents;
	// anti-DoS bound).
	if (exp_int < -1000000000000000LL || exp_int > 1000000000000000LL) return false;
	std::string base_text;
	if (!baseVal.source_text.empty()) {
		base_text = baseVal.source_text;
	} else if (baseVal.type == FPValue::Type::Integer) {
		base_text = std::to_string(baseVal.int_val);
	} else if (baseVal.type == FPValue::Type::Decimal) {
		base_text = formatDecimalNumber(baseVal.decimal_val, "");
	} else if (baseVal.type == FPValue::Type::JsonVal && baseVal.json_val &&
	           (yyjson_is_int(baseVal.json_val) || yyjson_is_real(baseVal.json_val))) {
		base_text = jsonNumberText(baseVal.json_val);
	} else {
		return false;
	}
	if (base_text.find('e') != std::string::npos || base_text.find('E') != std::string::npos) {
		return false;
	}
	bool negative = false;
	if (!base_text.empty() && (base_text[0] == '-' || base_text[0] == '+')) {
		negative = base_text[0] == '-';
		base_text.erase(0, 1);
	}
	std::string digits;
	int scale = 0;
	bool seen_dot = false;
	for (char c : base_text) {
		if (c == '.') {
			if (seen_dot) return false;
			seen_dot = true;
		} else if (std::isdigit(static_cast<unsigned char>(c))) {
			digits.push_back(c);
			if (seen_dot) scale++;
		} else {
			return false;
		}
	}
	// FP-11 EXPLORER QA-002 (2026-08-17): dropped the `scale > 20` guard.
	// The Python fallback computes Decimal powers for any input scale, and
	// bailing to std::pow for tiny bases diverged (1e-27.power(2) rendered
	// '0.0' vs the exact 1e-54 text). Bounded below by the final-text
	// length guard instead.
	if (digits.empty() || digits.size() > 30) return false;
	digits = stripLeadingIntegerZeros(digits);
	if (digits == "0") {
		out = "0";
		return true;
	}
	int64_t e = exp_int < 0 ? -exp_int : exp_int;
	std::string magnitude = "1";
	bool oversized = false;
	// FP-11 EXPLORER QA-002: 1^e == 1 for any e — skip the loop so huge
	// exponents on tiny bases (1e-27.power(1000000000)) cannot spin.
	if (digits != "1") {
		for (int64_t i = 0; i < e; ++i) {
			magnitude = multiplyIntegerMagnitudes(magnitude, digits);
			// Cap at 10000 digits so a malicious exponent cannot OOM the engine.
			if (magnitude.size() > 10000) {
				oversized = true;
				break;
			}
		}
	}
	if (oversized) {
		// Integer bases with positive exponents keep their full exact digits
		// (engine doctrine, e.g. (2).power(1024)); the 28-sig guarded path
		// cannot reproduce that, so keep the documented binary64 degrade.
		// Decimal bases round to 28 significant digits in the Python
		// fallback anyway, so the guarded path is an exact parity match.
		if (scale == 0 && exp_int > 0) return false;
		return powerDecimalGuarded28Text(digits, scale, exp_int, negative, out);
	}
	bool result_negative = negative && ((e % 2) == 1);
	long long total_scale = static_cast<long long>(scale) * e;
	std::string text;
	if (exp_int > 0) {
		// FP-11 EXPLORER QA-002 (2026-08-17): bound the final fixed-point
		// text at 1M chars (anti-DoS); the Python fallback's Decimal power
		// would expand similarly, so practical inputs never hit this.
		if (static_cast<long long>(magnitude.size()) + total_scale > 1000000LL) return false;
		if (total_scale == 0) {
			text = magnitude;
		} else if (static_cast<size_t>(total_scale) >= magnitude.size()) {
			text = "0." + std::string(static_cast<size_t>(total_scale) - magnitude.size(), '0') + magnitude;
		} else {
			text = magnitude.substr(0, magnitude.size() - static_cast<size_t>(total_scale)) + "." +
			       magnitude.substr(magnitude.size() - static_cast<size_t>(total_scale));
		}
	} else {
		// base^-e = 10^(scale*e) / magnitude^e
		// FP-11 EXPLORER QA-002 (2026-08-17): raised from 100 to 10000;
		// beyond that, the guarded 28-sig path replaces the binary64 degrade.
		if (total_scale > 10000) {
			return powerDecimalGuarded28Text(digits, scale, exp_int, negative, out);
		}
		std::string numerator = "1" + std::string(static_cast<size_t>(total_scale), '0');
		bool exact = false;
		// FP-11 EXPLORER QA-002 (2026-08-17): raised from 60 fractional
		// digits. With the negative-exponent cap raised to 10000, results as
		// small as ~1e-10000 must retain 28 significant digits; 60 digits
		// truncated 2.0.power(-1023) to '0.0'.
		if (!divideIntegerMagnitudeText(numerator, magnitude, 10100, text, exact)) {
			return false;
		}
	}
	// 28-sig rounding mirrors the Python Decimal context, but pure integer
	// bases raised to positive integer exponents keep their full exact text
	// (FP-11 EXPLORER 2026-06-29 doctrine: unbounded Integer powers preserve
	// exact Decimal-shaped digits, e.g. (2).power(1024)).
	if (!(scale == 0 && exp_int > 0)) {
		text = roundDecimalTextHalfEvenSig(text, 28);
	}
	out = (result_negative ? "-" : "") + text;
	return true;
}

FPCollection Evaluator::fn_power(const FPCollection &input, const FPCollection &exponent) {
	if (input.empty() || exponent.empty()) {
		return {};
	}
	if (exponent.size() > 1) {
		throw FHIRPathSpecError("power() exponent argument requires a single item collection");
	}
	auto &baseVal = input[0];
	auto &expVal = exponent[0];
	if (!isNumericType(baseVal)) {
		throw FHIRPathSpecError("power() requires a numeric input");
	}
	if (!isNumericType(expVal)) {
		throw FHIRPathSpecError("power() exponent argument must be numeric");
	}
	double base = getNumericValue(baseVal);
	double exp = getNumericValue(expVal);
	// FHIRPath spec: 0^0 is undefined
	if (base == 0.0 && exp == 0.0) {
		return {};
	}
	// v0.0.33 QA-D01-007: §5.7.7 "If the power cannot be represented …
	// the result is empty" — a zero base raised to a negative exponent is
	// a division by zero, for a Decimal base exactly as for an Integer one.
	if (base == 0.0 && exp < 0.0) {
		return {};
	}
	int64_t exact_exp = 0;
	if (extractStrictInteger(expVal, exact_exp)) {
		// FP-11 SKEPTIC QA-001 (2026-08-17): §5.7 power — "If this function
		// is used with Integers, the result is an Integer" (N1 2.0.0; STU3
		// functions.json typeMapping Integer-Integer). A negative integer
		// exponent on an Integer base cannot be represented as an Integer,
		// so the result is empty (STU3 states this explicitly).
		int64_t base_int_probe = 0;
		bool base_integer_typed = extractStrictInteger(baseVal, base_int_probe);
		if (base_integer_typed && exact_exp < 0) {
			return {};
		}
		std::string exact_text;
		if (exact_exp == 0) {
			exact_text = "1";
		} else if (exact_exp == 1) {
			if (!decimalIdentityTextFromNumericValue(baseVal, exact_text)) {
				exact_text.clear();
			} else if (exact_text.size() >= 2 &&
			           exact_text.compare(exact_text.size() - 2, 2, ".0") == 0) {
				// Strip the identity ".0" suffix; it is re-added below only
				// for Decimal-typed results.
				exact_text.erase(exact_text.size() - 2);
			}
		} else {
			powerDecimalExactText(baseVal, exact_exp, exact_text);
		}
		if (!exact_text.empty()) {
			// Preserve the exact text in source_text so toString returns
			// the exact Decimal-shaped value, not the binary64 round-trip
			// rendering. The decimal_val is the closest double for
			// downstream numeric comparison; the source_text governs the
			// §5.5.8 toString surface.
			if (base_integer_typed) {
				// Integer in, Integer out when the magnitude fits 64 bits.
				// Beyond int64 the result degrades to an exact Decimal-
				// shaped value (engine doctrine: unbounded Integer powers
				// degrade to exact Decimal rather than empty, preserving
				// 10.power(20) semantics).
				int64_t int_result = 0;
				if (integerTextToInt64(exact_text, int_result)) {
					return {FPValue::FromInteger(int_result)};
				}
				auto out = FPValue::FromDecimal(std::strtod(exact_text.c_str(), nullptr));
				out.source_text = exact_text + ".0";
				return {out};
			}
			// Decimal-typed base: normalize like the Python fallback's
			// `format(result.normalize(), "f")` (+ ".0" for integral text).
			size_t dot_pos = exact_text.find('.');
			if (dot_pos != std::string::npos) {
				while (exact_text.size() > dot_pos + 1 && exact_text.back() == '0') {
					exact_text.pop_back();
				}
				if (exact_text.size() == dot_pos + 1) {
					exact_text.pop_back(); // trailing "." -> integral
				}
			}
			if (exact_text.find('.') == std::string::npos) {
				exact_text += ".0";
			}
			// FP-11 EXPLORER QA-002 (2026-08-17): subnormal-scale results
			// (|value| < 1e-300) render via the Python fallback's
			// `str(float(item))` scientific form, not the exact Decimal
			// expansion ((0.5).power(1074) -> '5e-324'; 2.0.power(-1023) ->
			// '1.1125369292536007e-308'; values that underflow binary64
			// entirely -> '0.0').
			double dv = std::strtod(exact_text.c_str(), nullptr);
			auto out = FPValue::FromDecimal(dv);
			bool zero_magnitude = exact_text.find_first_not_of("0.-") == std::string::npos;
			if (!zero_magnitude && std::isfinite(dv) && std::fabs(dv) < 1e-300) {
				out.source_text = (dv == 0.0) ? std::string("0.0")
				                              : shortestRoundTripText(dv);
			} else {
				out.source_text = exact_text;
			}
			return {out};
		}
	}
	double result = std::pow(base, exp);
	if (std::isnan(result) || std::isinf(result)) {
		return {};
	}
	// FP-11 SKEPTIC QA-004 (2026-08-17): Non-integral exponents reach this
	// transcendental path; render with the shortest-round-trip text (and
	// fixed-notation, not scientific) like the sqrt()/ln()/exp() siblings
	// and the Python fallback's `str(float)`.
	auto out = FPValue::FromDecimal(result);
	out.source_text = normalizeDecimalMathSourceText(out.decimal_val);
	return {out};
}

FPCollection Evaluator::fn_sqrt(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	if (!isNumericType(val)) {
		throw FHIRPathSpecError("sqrt() requires a numeric input");
	}
	double dval = getNumericValue(val);
	if (dval < 0) {
		return {};
	}
	// FP-11 HISTORIAN (2026-06-28): set source_text to shortest-round-trip
	// text and re-anchor decimal_val so the result matches the Python
	// fallback's `str(math.sqrt(n))` precision. See
	// normalizeDecimalMathSourceText.
	auto v = FPValue::FromDecimal(std::sqrt(dval));
	v.source_text = normalizeDecimalMathSourceText(v.decimal_val);
	return {v};
}

FPCollection Evaluator::fn_truncate(const FPCollection &input) {
	if (input.empty()) {
		return {};
	}
	auto &val = input[0];
	FPValue quantity;
	if (fpValueAsQuantity(val, quantity)) {
		// FP-11 EXPLORER (2026-06-29): Route Quantity truncate through the
		// Decimal-text integral-math path when source_text is available.
		// Per §5.7.10 truncate() Quantity branch preserves the same unit;
		// per §4.1.8 Quantity value is Decimal — Decimal can represent
		// values above INT64_MAX exactly. The previous int64 overflow
		// guard at this site rejected valid large-magnitude Quantity values
		// like (1e20 'g').truncate() and (1e100 'g').truncate(), diverging
		// from the Python fallback's Decimal-based truncate. For inputs
		// without source_text we still fall back to the binary64 path with
		// the int64 guard (which preserves the prior behavior for legacy
		// non-source-text Quantity values).
		std::string exact_text;
		if (!quantity.source_text.empty() &&
		    integralTextFromDecimalSource(quantity.source_text, IntegralMathOp::Truncate, exact_text)) {
			return {makeQuantityMathResult(quantity, static_cast<double>(static_cast<int64_t>(quantity.quantity_value)), exact_text)};
		}
		double raw_quantity = quantity.quantity_value;
		if (raw_quantity > static_cast<double>(INT64_MAX) || raw_quantity < static_cast<double>(INT64_MIN)) {
			return {};
		}
		return {makeQuantityMathResult(quantity, static_cast<int64_t>(raw_quantity))};
	}
	if (!isNumericType(val)) {
		throw FHIRPathSpecError("truncate() requires a numeric input");
	}
	std::string exact_text;
	if (!val.source_text.empty() &&
	    integralTextFromDecimalSource(val.source_text, IntegralMathOp::Truncate, exact_text)) {
		return {makeIntegralMathValueFromText(exact_text)};
	}
	int64_t int_value = 0;
	if (extractStrictInteger(val, int_value)) {
		return {FPValue::FromInteger(int_value)};
	}
	double raw = getNumericValue(val);
	if (raw > static_cast<double>(INT64_MAX) || raw < static_cast<double>(INT64_MIN)) {
		return {};
	}
	return {FPValue::FromInteger(static_cast<int64_t>(raw))};
}

FPCollection Evaluator::fn_iif(const ASTNode &criterion, const ASTNode &trueResult, const ASTNode *falseResult,
                               const FPCollection &input, yyjson_doc *doc) {
	// Conversion-section functions evaluate against an empty or singleton input.
	if (input.size() > 1) {
		throw FHIRPathSpecError("iif() requires a single item input collection");
	}

	// FP-06 EXPLORER / QA-D02-001: evaluate the criterion against `input`
	// ($this) in the expression's main variable scope so criterion-defined
	// variables persist for the remainder of the expression (§5.2.9, matching
	// Python iif_macro), while isolating chain_defined_vars_. Branch-defined
	// variables remain scoped to their branch below.
	auto saved_criterion_chain = chain_defined_vars_;
	chain_defined_vars_.clear();
	auto cond = eval(criterion, input, doc);
	chain_defined_vars_ = saved_criterion_chain;
	
	if (cond.size() > 1) {
		throw FHIRPathSpecError("iif() criterion requires a single Boolean result");
	}
	// Empty criterion is falsey and selects the otherwise branch when present.
	if (cond.empty()) {
		if (falseResult) {
			auto saved_vars = defined_variables_;
			auto saved_chain = chain_defined_vars_;
			chain_defined_vars_.clear();
			auto result = eval(*falseResult, input, doc);
			defined_variables_ = saved_vars;
			chain_defined_vars_ = saved_chain;
			return result;
		}
		return {};
	}

	if (isTruthy(cond)) {
		auto saved_vars = defined_variables_;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto result = eval(trueResult, input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		return result;
	}
	if (falseResult) {
		auto saved_vars = defined_variables_;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto result = eval(*falseResult, input, doc);
		defined_variables_ = saved_vars;
		chain_defined_vars_ = saved_chain;
		return result;
	}
	return {};
}

// QA-D02-002 (v0.0.29): a repeating element may be encoded as a single JSON
// OBJECT instead of an array (`"extension": {"url": ...}`). FHIR R4 forbids it,
// but the shape is what a strict "one value means scalar" serializer produces,
// and the official R4 fixture testLessThan28 depends on reading it: the fixture
// document carries `_birthDate.extension` as an object. Every other navigation
// tolerates a singleton object (`name`, `given`, `contained`), so `extension`
// must too — skipping it made `extension(url).exists()` FALSE and
// `birthDate.extension(url).valueDateTime` NULL on the native engine only.
static void CollectExtensionMatches(yyjson_val *extensions, const std::string &target_url,
                                   FPCollection &result) {
	if (!extensions) {
		return;
	}
	if (yyjson_is_obj(extensions)) {
		yyjson_val *url_val = yyjson_obj_get(extensions, "url");
		if (url_val && yyjson_is_str(url_val) && target_url == yyjson_get_str(url_val)) {
			result.push_back(FPValue::FromJson(extensions));
		}
		return;
	}
	if (!yyjson_is_arr(extensions)) {
		return;
	}
	size_t idx, max;
	yyjson_val *ext;
	yyjson_arr_foreach(extensions, idx, max, ext) {
		yyjson_val *url_val = yyjson_obj_get(ext, "url");
		if (url_val && yyjson_is_str(url_val) && target_url == yyjson_get_str(url_val)) {
			result.push_back(FPValue::FromJson(ext));
		}
	}
}

FPCollection Evaluator::fn_extension(const FPCollection &input, const FPCollection &url_arg) {
	if (url_arg.empty()) {
		return {};
	}
	std::string target_url = toString(url_arg[0]);

	FPCollection result;
	for (const auto &item : input) {
		if (item.primitive_shadow && yyjson_is_obj(item.primitive_shadow)) {
			yyjson_val *extensions = yyjson_obj_get(item.primitive_shadow, "extension");
			CollectExtensionMatches(extensions, target_url, result);
			continue;
		}

		// For JSON objects, look at direct extension field
		if (item.type == FPValue::Type::JsonVal && item.json_val && yyjson_is_obj(item.json_val)) {
			yyjson_val *extensions = yyjson_obj_get(item.json_val, "extension");
			CollectExtensionMatches(extensions, target_url, result);
			continue;
		}

		// For primitive values, check shadow field (_fieldName) on the parent resource
		if (!item.field_name.empty() && resource_context_ && yyjson_is_obj(resource_context_)) {
			std::string shadow = "_" + item.field_name;
			yyjson_val *shadow_obj = yyjson_obj_get(resource_context_, shadow.c_str());
			if (shadow_obj && yyjson_is_obj(shadow_obj)) {
				yyjson_val *extensions = yyjson_obj_get(shadow_obj, "extension");
				CollectExtensionMatches(extensions, target_url, result);
			}
		}
	}
	return result;
}

FPCollection Evaluator::fn_select(const ASTNode &projection, const FPCollection &input, yyjson_doc *doc) {
	FPCollection result;
	int64_t idx = 0;
	for (const auto &item : input) {
		FPCollection single = {item};
		int64_t old_index = index_context_;
		index_context_ = idx;
		auto saved_chain = chain_defined_vars_;
		chain_defined_vars_.clear();
		auto projected = eval(projection, single, doc);
		chain_defined_vars_ = saved_chain;
		index_context_ = old_index;
		result.insert(result.end(), projected.begin(), projected.end());
		++idx;
	}
	return result;
}

FPCollection Evaluator::fn_repeat(const ASTNode &projection, const FPCollection &input, yyjson_doc *doc) {
	// repeat evaluates expression on each item, adds new results, deduplicates
	FPCollection result;
	FPCollection seen;
	FPCollection work = input;

	size_t iterations = 0;
	while (!work.empty()) {
		FPCollection next;
		for (const auto &item : work) {
			FPCollection single_col = {item};
			auto saved_chain = chain_defined_vars_;
			chain_defined_vars_.clear();
			auto projected = eval(projection, single_col, doc);
			chain_defined_vars_ = saved_chain;
			for (const auto &p : projected) {
				bool is_seen = false;
				for (const auto &s : seen) {
					if (fpValuesEqual(s, p)) {
						is_seen = true;
						break;
					}
				}
				if (!is_seen) {
					seen.push_back(p);
					result.push_back(p);
					next.push_back(p);
				}
			}
		}
		work = next;
		if (++iterations > 1000 || result.size() > 10000) {
			throw FHIRPathSpecError("repeat() infinite loop detected");
		}
	}

	return result;
}

FPCollection Evaluator::fn_repeat_all(const ASTNode &projection, const FPCollection &input, yyjson_doc *doc) {
	// repeatAll (CQL 2.0 Appendix I: Repeat(X, element, true)): identical
	// fixpoint iteration to repeat(), but the RESULT keeps every projection
	// output (duplicates preserved); only the work queue is gated on
	// fpValuesEqual-newness, which guarantees termination.
	FPCollection result;
	FPCollection seen;
	FPCollection work = input;

	size_t iterations = 0;
	while (!work.empty()) {
		FPCollection next;
		for (const auto &item : work) {
			FPCollection single_col = {item};
			auto saved_chain = chain_defined_vars_;
			chain_defined_vars_.clear();
			auto projected = eval(projection, single_col, doc);
			chain_defined_vars_ = saved_chain;
			for (const auto &p : projected) {
				result.push_back(p);
				bool is_seen = false;
				for (const auto &s : seen) {
					if (fpValuesEqual(s, p)) {
						is_seen = true;
						break;
					}
				}
				if (!is_seen) {
					seen.push_back(p);
					next.push_back(p);
				}
			}
		}
		work = next;
		if (++iterations > 1000 || result.size() > 10000) {
			throw FHIRPathSpecError("repeatAll() infinite loop detected");
		}
	}

	return result;
}

FPCollection Evaluator::fn_distinct(const FPCollection &input) {
	// FHIRPath §5.1.2: Uses FHIRPath = operator for comparison
	FPCollection result;
	for (const auto &item : input) {
		bool found = false;
		for (const auto &existing : result) {
			if (fpValuesEqual(item, existing)) {
				found = true;
				break;
			}
		}
		if (!found) {
			result.push_back(item);
		}
	}
	return result;
}

FPCollection Evaluator::fn_trace(const FPCollection &input) {
	return input;
}

FPCollection Evaluator::fn_aggregate(const ASTNode &node, const FPCollection &input, yyjson_doc *doc,
                                     const FPCollection *outer_input) {
	// aggregate(aggregator [, init])
	if (node.children.empty()) {
		return {};
	}
	FPCollection saved_total = total_context_;
	int64_t saved_index = index_context_;
	auto saved_vars = defined_variables_;
	auto saved_chain_vars = chain_defined_vars_;

	if (node.children.size() >= 2) {
		const FPCollection &init_context = outer_input ? *outer_input : input;
		total_context_ = eval(*node.children[1], init_context, doc);
	} else {
		total_context_ = {};
	}

	for (size_t i = 0; i < input.size(); i++) {
		auto iter_vars = defined_variables_;
		auto iter_chain = chain_defined_vars_;
		index_context_ = static_cast<int64_t>(i);
		FPCollection single = {input[i]};
		total_context_ = eval(*node.children[0], single, doc);
		defined_variables_ = iter_vars;
		chain_defined_vars_ = iter_chain;
	}

	FPCollection result = total_context_;
	total_context_ = saved_total;
	index_context_ = saved_index;
	defined_variables_ = saved_vars;
	chain_defined_vars_ = saved_chain_vars;
	return result;
}

FPCollection Evaluator::fn_combine(const FPCollection &input, const FPCollection &other) {
	FPCollection result = input;
	result.insert(result.end(), other.begin(), other.end());
	return result;
}

FPCollection Evaluator::fn_union(const FPCollection &left, const FPCollection &right) {
	FPCollection result;
	// Deduplicate left side first using FHIRPath = operator (fpValuesEqual)
	for (const auto &item : left) {
		bool found = false;
		for (const auto &existing : result) {
			if (fpValuesEqual(item, existing)) { found = true; break; }
		}
		if (!found) result.push_back(item);
	}
	// Add right side elements not already present
	for (const auto &item : right) {
		bool found = false;
		for (const auto &existing : result) {
			if (fpValuesEqual(item, existing)) { found = true; break; }
		}
		if (!found) result.push_back(item);
	}
	return result;
}

FPCollection Evaluator::fn_intersect(const FPCollection &input, const FPCollection &other) {
	FPCollection result;
	for (const auto &item : input) {
		// Check if already in result (dedup) using FHIRPath = operator
		bool dup = false;
		for (const auto &r : result) {
			if (fpValuesEqual(item, r)) { dup = true; break; }
		}
		if (dup) continue;
		// Check if in other collection
		for (const auto &o : other) {
			if (fpValuesEqual(item, o)) {
				result.push_back(item);
				break;
			}
		}
	}
	return result;
}

FPCollection Evaluator::fn_exclude(const FPCollection &input, const FPCollection &other) {
	FPCollection result;
	for (const auto &item : input) {
		bool found = false;
		for (const auto &o : other) {
			if (fpValuesEqual(item, o)) {
				found = true;
				break;
			}
		}
		if (!found) {
			result.push_back(item);
		}
	}
	return result;
}

FPCollection Evaluator::fn_tail(const FPCollection &input) {
	if (input.size() <= 1) {
		return {};
	}
	return FPCollection(input.begin() + 1, input.end());
}

FPCollection Evaluator::fn_take(const FPCollection &input, const FPCollection &count) {
	if (count.empty()) {
		return {};
	}
	if (count.size() > 1) {
		throw FHIRPathSpecError("take() requires a single integer argument");
	}
	int64_t n = 0;
	if (!extractStrictInteger(count[0], n)) {
		throw FHIRPathSpecError("take() requires an integer argument");
	}
	if (input.empty()) {
		return {};
	}
	if (n <= 0) {
		return {};
	}
	size_t take_n = std::min(static_cast<size_t>(n), input.size());
	return FPCollection(input.begin(), input.begin() + static_cast<ptrdiff_t>(take_n));
}

FPCollection Evaluator::fn_skip(const FPCollection &input, const FPCollection &count) {
	if (count.empty()) {
		return {};
	}
	if (count.size() > 1) {
		throw FHIRPathSpecError("skip() requires a single integer argument");
	}
	int64_t n = 0;
	if (!extractStrictInteger(count[0], n)) {
		throw FHIRPathSpecError("skip() requires an integer argument");
	}
	if (input.empty()) {
		return {};
	}
	if (n <= 0) {
		return input;
	}
	if (static_cast<size_t>(n) >= input.size()) {
		return {};
	}
	return FPCollection(input.begin() + n, input.end());
}

// --- Helper: check if an FPCollection represents a boolean value ---
// Per FHIRPath spec, a single non-boolean value is treated as truthy for boolean operators
static bool collectionIsBool(const FPCollection &col, bool &out) {
	if (col.empty()) return false;
	if (col.size() > 1) {
		throw FHIRPathSpecError("Cannot convert a collection with multiple items to a boolean");
	}
	auto &v = col[0];
	if (v.type == FPValue::Type::Boolean) { out = v.bool_val; return true; }
	if (v.type == FPValue::Type::JsonVal && v.json_val && yyjson_is_bool(v.json_val)) {
		out = yyjson_get_bool(v.json_val); return true;
	}
	// Any other singleton value is truthy
	out = true;
	return true;
}

// --- Helper: parse date/datetime string components for comparison ---
static DateTimeParts parseDateTimeParts(const std::string &s) {
	DateTimeParts p;
	p.year = p.month = p.day = p.hour = p.minute = p.second = p.millisecond = 0;
	p.frac_digits.clear();
	p.tz_offset_minutes = INT_MIN;
	p.precision = 0;
	p.valid = false;

	if (s.empty()) return p;

	// Parse year: must be exactly 4 digits at positions 0-3
	if (s.size() < 4) return p;
	if (!std::isdigit((unsigned char)s[0]) || !std::isdigit((unsigned char)s[1]) ||
	    !std::isdigit((unsigned char)s[2]) || !std::isdigit((unsigned char)s[3])) return p;
	p.year = std::atoi(s.substr(0, 4).c_str());
	if (p.year < 1 || p.year > 9999) {
		return p;
	}
	p.precision = 1;
	p.valid = true;
	if (s.size() <= 4) return p;
	if (s[4] == 'T') {
		if (s.size() == 5) return p;
		p.valid = false;
		return p;
	}
	if (s[4] != '-') { p.valid = false; return p; }

	// Parse month: must be exactly 2 digits at positions 5-6
	// If we have a '-' at pos 4, we MUST have at least 2 digit chars at pos 5-6
	if (s.size() < 7) { p.valid = false; return p; }  // Malformed: '-' present but month incomplete
	if (!std::isdigit((unsigned char)s[5]) || !std::isdigit((unsigned char)s[6])) { p.valid = false; return p; }  // Separator commits to month
	p.month = std::atoi(s.substr(5, 2).c_str());
	if (p.month < 1 || p.month > 12) { p.valid = false; return p; }
	p.precision = 2;
	if (s.size() <= 7) return p;
	if (s[7] == 'T') {
		if (s.size() == 8) return p;
		p.valid = false;
		return p;
	}
	if (s[7] != '-') { p.valid = false; return p; }

	// Parse day: must be exactly 2 digits at positions 8-9
	// If we have a '-' at pos 7, we MUST have at least 2 digit chars at pos 8-9
	if (s.size() < 10) { p.valid = false; return p; }  // Malformed: '-' present but day incomplete
	if (!std::isdigit((unsigned char)s[8]) || !std::isdigit((unsigned char)s[9])) { p.valid = false; return p; }
	p.day = std::atoi(s.substr(8, 2).c_str());
	if (p.day < 1 || p.day > 31) { p.valid = false; return p; }
	// Month/day validation with leap-year awareness for February
	static const int days_in_month_common[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	int max_day = days_in_month_common[p.month];
	if (p.month == 2 && p.day == 29) {
		// Leap year check: divisible by 4, except centuries unless divisible by 400
		bool is_leap = (p.year % 4 == 0) && (p.year % 100 != 0 || p.year % 400 == 0);
		if (!is_leap) { p.valid = false; return p; }
	} else if (p.day > max_day) {
		p.valid = false;
		return p;
	}
	p.precision = 3;
	if (s.size() <= 10) return p;
	// Anything after the date portion must be 'T' (datetime) — reject trailing garbage
	if (s[10] != 'T') { p.valid = false; return p; }
	if (s.size() == 11) return p;

	auto consume_timezone = [&](size_t &tz_pos) -> bool {
		size_t pos = tz_pos;
		if (pos >= s.size()) {
			return true;
		}
		if (s[pos] == 'Z') {
			p.tz_offset_minutes = 0;
			pos++;
		} else if (s[pos] == '+' || s[pos] == '-') {
			int sign = (s[pos] == '+') ? 1 : -1;
			if (pos + 6 > s.size() || s[pos + 3] != ':') {
				p.valid = false;
				return false;
			}
			if (!std::isdigit(static_cast<unsigned char>(s[pos + 1])) ||
			    !std::isdigit(static_cast<unsigned char>(s[pos + 2])) ||
			    !std::isdigit(static_cast<unsigned char>(s[pos + 4])) ||
			    !std::isdigit(static_cast<unsigned char>(s[pos + 5]))) {
				p.valid = false;
				return false;
			}
			int tz_h = std::atoi(s.substr(pos + 1, 2).c_str());
			int tz_m = std::atoi(s.substr(pos + 4, 2).c_str());
			if (tz_h > 14 || tz_m > 59 || (tz_h == 14 && tz_m != 0)) {
				p.valid = false;
				return false;
			}
			p.tz_offset_minutes = sign * (tz_h * 60 + tz_m);
			pos += 6;
		} else {
			p.valid = false;
			return false;
		}
		if (pos != s.size()) {
			p.valid = false;
			return false;
		}
		tz_pos = pos;
		return true;
	};

	// Parse hour
	if (s.size() < 13) { p.valid = false; return p; }
	if (!std::isdigit(static_cast<unsigned char>(s[11])) ||
	    !std::isdigit(static_cast<unsigned char>(s[12]))) { p.valid = false; return p; }
	p.hour = std::atoi(s.substr(11, 2).c_str());
	if (p.hour < 0 || p.hour > 23) { p.valid = false; return p; }
	p.precision = 4;
	size_t pos = 13;
	if (pos >= s.size()) {
		// FHIRPath: hour-only precision (e.g. @2018-01-01T10) is precision 4.
		// Do NOT promote to minute-level -- precision mismatch with minute-level
		// DateTime must return empty per spec §6.2.
		return p;
	}
	if (s[pos] == 'Z' || s[pos] == '+' || s[pos] == '-') {
		consume_timezone(pos);
		return p;
	}
	if (s[pos] != ':') { p.valid = false; return p; }

	// Parse minute
	pos++;
	if (pos + 2 > s.size()) { p.valid = false; return p; }
	if (!std::isdigit(static_cast<unsigned char>(s[pos])) ||
	    !std::isdigit(static_cast<unsigned char>(s[pos + 1]))) { p.valid = false; return p; }
	p.minute = std::atoi(s.substr(pos, 2).c_str());
	if (p.minute < 0 || p.minute > 59) { p.valid = false; return p; }
	p.precision = 5;
	pos += 2;
	if (pos >= s.size()) return p;
	if (s[pos] == 'Z' || s[pos] == '+' || s[pos] == '-') {
		consume_timezone(pos);
		return p;
	}
	if (s[pos] != ':') { p.valid = false; return p; }

	// Parse second
	pos++;
	if (pos + 2 > s.size()) { p.valid = false; return p; }
	if (!std::isdigit(static_cast<unsigned char>(s[pos])) ||
	    !std::isdigit(static_cast<unsigned char>(s[pos + 1]))) { p.valid = false; return p; }
	p.second = std::atoi(s.substr(pos, 2).c_str());
	if (p.second < 0 || p.second > 59) { p.valid = false; return p; }
	p.precision = 6;
	pos += 2;

	if (pos < s.size() && s[pos] == '.') {
		pos++;
		std::string ms_str;
		while (pos < s.size() && std::isdigit(static_cast<unsigned char>(s[pos]))) {
			ms_str += s[pos++];
		}
		if (ms_str.empty()) { p.valid = false; return p; }
		p.frac_digits = ms_str;
		while (ms_str.size() < 3) ms_str += '0';
		p.millisecond = std::atoi(ms_str.substr(0, 3).c_str());
		p.precision = 7;
	}

	// Parse timezone
	if (pos < s.size()) {
		consume_timezone(pos);
	}

	return p;
}

static bool readFormatDigits(const std::string &s, size_t &pos, int min_len, int max_len, int &out) {
	size_t start = pos;
	while (pos < s.size() && static_cast<int>(pos - start) < max_len &&
	       std::isdigit(static_cast<unsigned char>(s[pos]))) {
		pos++;
	}
	if (static_cast<int>(pos - start) < min_len) {
		return false;
	}
	out = std::atoi(s.substr(start, pos - start).c_str());
	return true;
}

static bool readFormatAmPm(const std::string &s, size_t &pos, bool &is_pm) {
	std::string upper = s.substr(pos, 2);
	std::transform(upper.begin(), upper.end(), upper.begin(), [](unsigned char c) {
		return static_cast<char>(std::toupper(c));
	});
	if (upper == "AM" || upper == "PM") {
		is_pm = upper == "PM";
		pos += 2;
		return true;
	}
	if (pos < s.size()) {
		char c = static_cast<char>(std::toupper(static_cast<unsigned char>(s[pos])));
		if (c == 'A' || c == 'P') {
			is_pm = c == 'P';
			pos++;
			return true;
		}
	}
	return false;
}

static bool readFormatTimezone(const std::string &s, size_t &pos, std::string &out) {
	if (pos >= s.size()) {
		return false;
	}
	if (s[pos] == 'Z') {
		out = "Z";
		pos++;
		return true;
	}
	if (s[pos] != '+' && s[pos] != '-') {
		return false;
	}
	char sign = s[pos++];
	int hour = 0;
	int minute = 0;
	if (!readFormatDigits(s, pos, 2, 2, hour)) {
		return false;
	}
	if (pos < s.size() && s[pos] == ':') {
		pos++;
	}
	if (!readFormatDigits(s, pos, 2, 2, minute)) {
		return false;
	}
	if (hour > 14 || minute > 59 || (hour == 14 && minute != 0)) {
		return false;
	}
	std::ostringstream oss;
	oss << sign << std::setw(2) << std::setfill('0') << hour << ":"
	    << std::setw(2) << std::setfill('0') << minute;
	out = oss.str();
	return true;
}

static int daysInMonthFor(int year, int month) {
	static const int days[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	if (month < 1 || month > 12) {
		return 0;
	}
	if (month == 2 && (year % 4 == 0) && (year % 100 != 0 || year % 400 == 0)) {
		return 29;
	}
	return days[month];
}

static std::string formatDatePart(int year, int month, int day) {
	std::ostringstream oss;
	if (month == 0) {
		oss << std::setw(4) << std::setfill('0') << year;
	} else if (day == 0) {
		oss << std::setw(4) << std::setfill('0') << year << "-"
		    << std::setw(2) << std::setfill('0') << month;
	} else {
		oss << std::setw(4) << std::setfill('0') << year << "-"
		    << std::setw(2) << std::setfill('0') << month << "-"
		    << std::setw(2) << std::setfill('0') << day;
	}
	return oss.str();
}

static bool parseTemporalWithFormat(const std::string &value, const std::string &format,
                                    bool want_datetime, std::string &out) {
	if (value.empty() || format.empty()) {
		return false;
	}

	int year = 0;
	int month = 0;
	int day = 0;
	int hour = -1;
	int hour12 = -1;
	int minute = -1;
	int second = -1;
	std::string fraction;
	std::string timezone;
	bool has_ampm = false;
	bool is_pm = false;
	size_t pos = 0;
	size_t fpos = 0;

	while (fpos < format.size()) {
		if (format.compare(fpos, 4, "yyyy") == 0) {
			if (!readFormatDigits(value, pos, 4, 4, year)) return false;
			fpos += 4;
		 } else if (format.compare(fpos, 2, "yy") == 0) {
			int yy = 0;
			if (!readFormatDigits(value, pos, 2, 2, yy)) return false;
			year = yy <= 49 ? 2000 + yy : 1900 + yy;
			fpos += 2;
		} else if (format.compare(fpos, 2, "MM") == 0) {
			if (!readFormatDigits(value, pos, 2, 2, month)) return false;
			fpos += 2;
		} else if (format[fpos] == 'M') {
			if (!readFormatDigits(value, pos, 1, 2, month)) return false;
			fpos += 1;
		} else if (format.compare(fpos, 2, "dd") == 0) {
			if (!readFormatDigits(value, pos, 2, 2, day)) return false;
			fpos += 2;
		} else if (format[fpos] == 'd') {
			if (!readFormatDigits(value, pos, 1, 2, day)) return false;
			fpos += 1;
		} else if (format.compare(fpos, 2, "HH") == 0) {
			if (!readFormatDigits(value, pos, 2, 2, hour)) return false;
			fpos += 2;
		} else if (format[fpos] == 'H') {
			if (!readFormatDigits(value, pos, 1, 2, hour)) return false;
			fpos += 1;
		} else if (format.compare(fpos, 2, "hh") == 0) {
			if (!readFormatDigits(value, pos, 2, 2, hour12)) return false;
			fpos += 2;
		} else if (format[fpos] == 'h') {
			if (!readFormatDigits(value, pos, 1, 2, hour12)) return false;
			fpos += 1;
		} else if (format.compare(fpos, 2, "mm") == 0) {
			if (!readFormatDigits(value, pos, 2, 2, minute)) return false;
			fpos += 2;
		} else if (format[fpos] == 'm') {
			if (!readFormatDigits(value, pos, 1, 2, minute)) return false;
			fpos += 1;
		} else if (format.compare(fpos, 2, "ss") == 0) {
			if (!readFormatDigits(value, pos, 2, 2, second)) return false;
			fpos += 2;
		} else if (format[fpos] == 's') {
			if (!readFormatDigits(value, pos, 1, 2, second)) return false;
			fpos += 1;
		} else if (format[fpos] == 'S') {
			size_t start = fpos;
			while (fpos < format.size() && format[fpos] == 'S') {
				fpos++;
			}
			size_t width = fpos - start;
			if (pos + width > value.size()) return false;
			for (size_t i = 0; i < width; ++i) {
				if (!std::isdigit(static_cast<unsigned char>(value[pos + i]))) return false;
			}
			fraction = value.substr(pos, width);
			pos += width;
		} else if (format[fpos] == 'a') {
			if (!readFormatAmPm(value, pos, is_pm)) return false;
			has_ampm = true;
			fpos += 1;
		} else if (format[fpos] == 'Z') {
			if (!readFormatTimezone(value, pos, timezone)) return false;
			fpos += 1;
		} else if (std::string("yMdHhmsaSz").find(format[fpos]) != std::string::npos) {
			return false;
		} else {
			if (pos >= value.size() || value[pos] != format[fpos]) return false;
			pos++;
			fpos++;
		}
	}
	if (pos != value.size() || year == 0 || year < 1 || year > 9999) {
		return false;
	}
	if (month != 0 && (month < 1 || month > 12)) {
		return false;
	}
	if (day != 0 && (month == 0 || day < 1 || day > daysInMonthFor(year, month))) {
		return false;
	}

	std::string date_part = formatDatePart(year, month, day);
	bool has_time = hour >= 0 || hour12 >= 0 || minute >= 0 || second >= 0 || !fraction.empty() || !timezone.empty();
	if (!want_datetime && !has_time) {
		DateTimeParts p = parseDateTimeParts(date_part);
		if (!p.valid) return false;
		out = date_part;
		return true;
	}
	if (!want_datetime) {
		if (month == 0 || day == 0) return false;
		if (hour12 >= 0) {
			if (!has_ampm || hour12 < 1 || hour12 > 12) return false;
			hour = (hour12 % 12) + (is_pm ? 12 : 0);
		}
		if (hour < 0 || hour > 23) return false;
		if (minute > 59 || second > 59 || minute < -1 || second < -1) return false;
		if (second >= 0 && minute < 0) return false;
		if (!fraction.empty() && second < 0) return false;
		DateTimeParts p = parseDateTimeParts(date_part);
		if (!p.valid) return false;
		out = date_part;
		return true;
	}
	if (!has_time) {
		out = date_part + "T";
		DateTimeParts p = parseDateTimeParts(out);
		return p.valid;
	}
	if (month == 0 || day == 0) {
		return false;
	}
	if (hour12 >= 0) {
		if (!has_ampm || hour12 < 1 || hour12 > 12) return false;
		hour = (hour12 % 12) + (is_pm ? 12 : 0);
	}
	if (hour < 0 || hour > 23) return false;
	if (minute > 59 || second > 59 || minute < -1 || second < -1) return false;
	if (second >= 0 && minute < 0) return false;
	if (!fraction.empty() && second < 0) return false;

	std::ostringstream oss;
	oss << date_part << "T" << std::setw(2) << std::setfill('0') << hour;
	if (minute >= 0) {
		oss << ":" << std::setw(2) << std::setfill('0') << minute;
	}
	if (second >= 0) {
		oss << ":" << std::setw(2) << std::setfill('0') << second;
	}
	if (!fraction.empty()) {
		oss << "." << fraction;
	}
	if (!timezone.empty()) {
		oss << timezone;
	}
	out = oss.str();
	DateTimeParts p = parseDateTimeParts(out);
	return p.valid;
}

static DateTimeParts parseTimeParts(const std::string &s) {
	DateTimeParts p;
	p.year = p.month = p.day = p.hour = p.minute = p.second = p.millisecond = 0;
	p.frac_digits.clear();
	p.tz_offset_minutes = INT_MIN;
	p.precision = 0;
	p.valid = false;

	if (s.empty()) return p;
	size_t pos = 0;
	if (s[0] == 'T') pos = 1;

	// Hour: exactly 2 digits
	if (pos + 2 > s.size()) return p;
	if (!std::isdigit(static_cast<unsigned char>(s[pos])) ||
	    !std::isdigit(static_cast<unsigned char>(s[pos + 1]))) return p;
	p.hour = std::atoi(s.substr(pos, 2).c_str());
	if (p.hour < 0 || p.hour > 23) { p.valid = false; return p; }
	p.precision = 4;
	p.valid = true;
	pos += 2;

	if (pos >= s.size()) return p;
	if (s[pos] != ':') { p.valid = false; return p; }
	pos++;
	// Minute: exactly 2 digits
	if (pos + 2 > s.size()) return p;
	if (!std::isdigit(static_cast<unsigned char>(s[pos])) ||
	    !std::isdigit(static_cast<unsigned char>(s[pos + 1]))) return p;
	p.minute = std::atoi(s.substr(pos, 2).c_str());
	if (p.minute < 0 || p.minute > 59) { p.valid = false; return p; }
	p.precision = 5;
	pos += 2;

	if (pos >= s.size()) return p;
	if (s[pos] != ':') { p.valid = false; return p; }
	pos++;
	// Second: exactly 2 digits
	if (pos + 2 > s.size()) return p;
	if (!std::isdigit(static_cast<unsigned char>(s[pos])) ||
	    !std::isdigit(static_cast<unsigned char>(s[pos + 1]))) return p;
	p.second = std::atoi(s.substr(pos, 2).c_str());
	if (p.second < 0 || p.second > 59) { p.valid = false; return p; }
	p.precision = 6;
	pos += 2;

	if (pos < s.size() && s[pos] == '.') {
		pos++;
		std::string ms_str;
		while (pos < s.size() && std::isdigit(static_cast<unsigned char>(s[pos]))) {
			ms_str += s[pos++];
		}
		if (ms_str.empty()) { p.valid = false; return p; }
		p.frac_digits = ms_str;
		while (ms_str.size() < 3) ms_str += '0';
		p.millisecond = std::atoi(ms_str.substr(0, 3).c_str());
		p.precision = 7;
	}

	if (pos != s.size()) {
		p.valid = false;
	}

	return p;
}

// Normalize a DateTimeParts to UTC
static void normalizeToUTC(DateTimeParts &p) {
	if (p.tz_offset_minutes == INT_MIN || p.tz_offset_minutes == 0) return;
	// Subtract offset to get UTC
	int total_minutes = p.hour * 60 + p.minute - p.tz_offset_minutes;
	int day_adj = 0;
	if (total_minutes < 0) { total_minutes += 24 * 60; day_adj = -1; }
	if (total_minutes >= 24 * 60) { total_minutes -= 24 * 60; day_adj = 1; }
	p.hour = total_minutes / 60;
	p.minute = total_minutes % 60;
	p.day += day_adj;
	// Simple month/year rollover
	int days_in_month[] = {31,28,31,30,31,30,31,31,30,31,30,31};
	bool leap = (p.year % 4 == 0 && (p.year % 100 != 0 || p.year % 400 == 0));
	if (leap) days_in_month[1] = 29;
	if (p.day < 1 && p.month > 1) {
		p.month--;
		p.day += days_in_month[p.month - 1];
	} else if (p.day < 1) {
		p.year--;
		p.month = 12;
		p.day += 31;
	}
	if (p.month >= 1 && p.month <= 12 && p.day > days_in_month[p.month - 1]) {
		p.day -= days_in_month[p.month - 1];
		p.month++;
		if (p.month > 12) { p.month = 1; p.year++; }
	}
	p.tz_offset_minutes = 0;
}

// Compare two date/time values. Returns -1, 0, 1, or INT_MIN if incomparable (different precision)
static int compareDateTimes(const std::string &a, const std::string &b,
                            FPValue::Type a_type, FPValue::Type b_type,
                            bool is_equivalence = false, bool is_equality = false) {
	bool a_is_time = (a_type == FPValue::Type::Time);
	bool b_is_time = (b_type == FPValue::Type::Time);

	// Date/DateTime vs Time → incomparable
	if (a_is_time != b_is_time) return INT_MIN;

	DateTimeParts pa, pb;
	if (a_is_time) pa = parseTimeParts(a); else pa = parseDateTimeParts(a);
	if (b_is_time) pb = parseTimeParts(b); else pb = parseDateTimeParts(b);

	if (!pa.valid || !pb.valid) return INT_MIN;

	// Timezone handling
	bool both_have_tz = (pa.tz_offset_minutes != INT_MIN && pb.tz_offset_minutes != INT_MIN);
	bool tz_mismatch = ((pa.tz_offset_minutes != INT_MIN) != (pb.tz_offset_minutes != INT_MIN));
	if (both_have_tz) {
		normalizeToUTC(pa);
		normalizeToUTC(pb);
	} else if (tz_mismatch && (is_equality || is_equivalence)) {
		// QA-D02-004 (v0.0.30): one-sided timezone mismatch cannot match under
		// `=` (empty) OR `~` (false), matching Python fallback and official R4
		// testEquality23 (`@2012-04-15T15:00:00Z ~ @2012-04-15T15:00:00`).
		return INT_MIN;
	}
	// For ordered comparison with TZ mismatch, compare raw values at shared precision

	int min_prec = std::min(pa.precision, pb.precision);
	int max_prec = std::max(pa.precision, pb.precision);

	// Seconds (6) and milliseconds (7) are the SAME precision level in FHIRPath.
	// "31" and "31.0" and "31.100" are all second-level representations.
	int norm_min = (min_prec == 7) ? 6 : min_prec;
	int norm_max = (max_prec == 7) ? 6 : max_prec;
	bool same_precision_level = (norm_min == norm_max);

	// Compare at shared precision first (all fields up to min_prec)
	int fields_a[] = {pa.year, pa.month, pa.day, pa.hour, pa.minute, pa.second, pa.millisecond};
	int fields_b[] = {pb.year, pb.month, pb.day, pb.hour, pb.minute, pb.second, pb.millisecond};
	int start_idx = a_is_time ? 3 : 0;
	// Always compare through milliseconds if both have second-level precision
	int cmp_to = same_precision_level ? max_prec : min_prec;
	// FP-14 HISTORIAN QA-001 (2026-08-18): §6.2 treats seconds and
	// fractional seconds as a single precision compared "using a decimal,
	// with decimal comparison semantics". Compare whole seconds via the
	// field loop, then the fraction digits as decimals (right-padded to
	// equal width) so ".1234" < ".1236" and ".1" == ".100". Comparing only
	// the 3-digit truncated millisecond int lost sub-millisecond precision
	// and diverged from the Python fallback engine.
	int second_end = std::min(cmp_to, 6);
	for (int i = start_idx; i < second_end; i++) {
		if (fields_a[i] < fields_b[i]) return -1;
		if (fields_a[i] > fields_b[i]) return 1;
	}
	// Equal at all compared whole-second fields
	if (same_precision_level) {
		if (norm_min >= 6) {
			// Both second-level precision: compare sub-second fractions
			// with decimal (trailing-zero-insensitive) semantics.
			const std::string fa = pa.frac_digits.empty() ? std::string("0") : pa.frac_digits;
			const std::string fb = pb.frac_digits.empty() ? std::string("0") : pb.frac_digits;
			size_t width = std::max(fa.size(), fb.size());
			std::string ra = fa;
			std::string rb = fb;
			ra.resize(width, '0');
			rb.resize(width, '0');
			if (ra < rb) return -1;
			if (ra > rb) return 1;
		}
		return 0;
	}

	// Different precision levels, equal at shared fields → incomparable
	return INT_MIN;
}

// --- Binary operators ---

// FP-03 SKEPTIC QA-001 (2026-08-16): §6.2 requires the evaluator to "throw
// an error if the types differ" for comparison operands that are not of the
// same type (or implicitly convertible). Returning an empty collection for
// incompatible comparison types is masked at the UDF boundary (error and
// empty both surface as NULL), but it silently changes results inside
// iteration functions: all()/exists()/where()/select()/iif criteria convert
// an empty criteria result to "false"/"no match" instead of propagating the
// evaluation error, so e.g. `{1, 'a'}.all($this > 0)` returned false
// natively while the Python fallback correctly errors to empty. The message
// mirrors the Python core's InequalityExpression form, which
// udf.py::_is_valid_empty_result_error and the native is_valid classifier
// both treat as a valid expression with an execution type error.
static std::string fhirpathTypeNameForCompareError(const FPValue &v) {
	switch (effectiveType(v)) {
	case FPValue::Type::Integer: return "Integer";
	case FPValue::Type::Decimal: return "Decimal";
	case FPValue::Type::String: return "String";
	case FPValue::Type::Boolean: return "Boolean";
	case FPValue::Type::Quantity: return "Quantity";
	case FPValue::Type::Date: return "Date";
	case FPValue::Type::DateTime: return "DateTime";
	case FPValue::Type::Time: return "Time";
	default: return "ComplexType";
	}
}

static void throwIncompatibleComparison(const FPValue &lv, const FPValue &rv) {
	throw FHIRPathSpecError("Type of \"" + fpValueToString(lv) + "\" (" +
	                        fhirpathTypeNameForCompareError(lv) +
	                        ") did not match type of \"" + fpValueToString(rv) + "\" (" +
	                        fhirpathTypeNameForCompareError(rv) + "). InequalityExpression");
}

static std::string stripQuantityUnitQuotes(const std::string &unit);

FPCollection Evaluator::evalBinaryOp(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	const auto &op = node.op;

	FHIRPATH_REQUIRE_CHILDREN(node, 2);

	// Boolean operators with three-valued logic (empty = unknown)
	if (op == "and") {
		auto left = eval(*node.children[0], input, doc);
		auto right = eval(*node.children[1], input, doc);
		bool l_val, r_val;
		bool l_has = collectionIsBool(left, l_val);
		bool r_has = collectionIsBool(right, r_val);

		if (l_has && r_has) return {FPValue::FromBoolean(l_val && r_val)};
		if (l_has && !l_val) return {FPValue::FromBoolean(false)};  // false and {} = false
		if (r_has && !r_val) return {FPValue::FromBoolean(false)};  // {} and false = false
		return {};  // true and {} = {}, {} and {} = {}
	}
	if (op == "or") {
		auto left = eval(*node.children[0], input, doc);
		auto right = eval(*node.children[1], input, doc);
		bool l_val, r_val;
		bool l_has = collectionIsBool(left, l_val);
		bool r_has = collectionIsBool(right, r_val);

		if (l_has && r_has) return {FPValue::FromBoolean(l_val || r_val)};
		if (l_has && l_val) return {FPValue::FromBoolean(true)};   // true or {} = true
		if (r_has && r_val) return {FPValue::FromBoolean(true)};   // {} or true = true
		return {};  // false or {} = {}, {} or {} = {}
	}
	if (op == "xor") {
		auto left = eval(*node.children[0], input, doc);
		auto right = eval(*node.children[1], input, doc);
		bool l_val, r_val;
		bool l_has = collectionIsBool(left, l_val);
		bool r_has = collectionIsBool(right, r_val);

		if (l_has && r_has) return {FPValue::FromBoolean(l_val != r_val)};
		return {};  // any empty → empty
	}
	if (op == "implies") {
		auto left = eval(*node.children[0], input, doc);
		bool l_val;
		bool l_has = collectionIsBool(left, l_val);

		auto right = eval(*node.children[1], input, doc);
		bool r_val;
		bool r_has = collectionIsBool(right, r_val);

		if (l_has && !l_val) return {FPValue::FromBoolean(true)};  // false implies X = true

		if (!l_has) {
			// {} implies true = true, {} implies false/empty = empty
			if (r_has && r_val) return {FPValue::FromBoolean(true)};
			return {};
		}
		// l_val is true
		if (r_has) return {FPValue::FromBoolean(r_val)};
		return {};  // true implies {} = {}
	}

	auto left = eval(*node.children[0], input, doc);
	auto right = eval(*node.children[1], input, doc);

	// String concatenation (&) - empty treated as empty string, not propagated
	if (op == "&") {
		if (left.size() > 1 || right.size() > 1) {
			throw FHIRPathSpecError("String concatenation requires collections with at most one item");
		}
		std::string l_str = left.empty() ? "" : toString(left[0]);
		std::string r_str = right.empty() ? "" : toString(right[0]);
		return {FPValue::FromString(l_str + r_str)};
	}

	// Membership operators (use fpValuesEqual per FHIRPath = semantics)
	// Spec §6.4.2: in returns true if the left element is equal to an item in the right
	// Spec §6.4.3: contains returns true if an item in the left is equal to the right element
	if (op == "in") {
		if (left.empty()) return {};
		if (left.size() > 1) {
			throw FHIRPathSpecError("in requires the left operand to contain at most one item");
		}
		// Single element in empty collection → false
		if (right.empty()) return {FPValue::FromBoolean(false)};
		for (const auto &item : right) {
			if (fpValuesEqual(item, left[0])) {
				return {FPValue::FromBoolean(true)};
			}
		}
		return {FPValue::FromBoolean(false)};
	}
	if (op == "contains") {
		if (right.empty()) return {};
		if (right.size() > 1) {
			throw FHIRPathSpecError("contains requires the right operand to contain at most one item");
		}
		// Empty collection contains single element → false
		if (left.empty()) return {FPValue::FromBoolean(false)};
		for (const auto &item : left) {
			if (fpValuesEqual(item, right[0])) {
				return {FPValue::FromBoolean(true)};
			}
		}
		return {FPValue::FromBoolean(false)};
	}

	// Empty propagation for equality, comparison, arithmetic
	if (left.empty() || right.empty()) {
		// Equivalence operators handle empty differently
		if (op == "~") {
			return {FPValue::FromBoolean(left.empty() && right.empty())};
		}
		if (op == "!~") {
			return {FPValue::FromBoolean(!(left.empty() && right.empty()))};
		}
		// v0.0.33 round 2 (QA-D01-005): §4.5 — a multi-item operand to a
		// single-input arithmetic operator is an error whatever the other
		// operand holds (`(1|2) + {}` is as invalid as `(1|2) + 2`); the
		// empty operand must not short-circuit past the cardinality check.
		if (op == "+" || op == "-" || op == "*" || op == "/" || op == "div" || op == "mod") {
			if (left.size() > 1 || right.size() > 1) {
				throw FHIRPathSpecError(std::string("Operator '") + op + "' requires a single item input collection");
			}
		}
		return {};
	}

	// Convert JSON Quantity objects to FPValue::Quantity for comparison
	auto maybeConvertQuantity = [](FPCollection &col) {
		if (col.size() == 1 && col[0].type == FPValue::Type::JsonVal) {
			FPValue q;
			if (fpValueAsQuantity(col[0], q)) {
				col[0] = q;
			}
		}
	};
	if (op == "=" || op == "~" || op == "!=" || op == "!~" ||
	    op == "<" || op == ">" || op == "<=" || op == ">=") {
		if ((left.size() == 1 && isQuantityLike(left[0])) ||
		    (right.size() == 1 && isQuantityLike(right[0]))) {
			maybeConvertQuantity(left);
			maybeConvertQuantity(right);
		}
	}

	// Equality
	if (op == "=" || op == "~" || op == "!=" || op == "!~") {
		bool is_equiv = (op == "~" || op == "!~");
		auto valuesEquivalentState = [this](const FPValue &lv, const FPValue &rv) -> int {
			FPValue lq, rq;
			FPValue tmp;
			if ((fpValueAsQuantity(lv, tmp) || fpValueAsQuantity(rv, tmp)) &&
			    valueAsEqualityQuantity(lv, lq) && valueAsEqualityQuantity(rv, rq)) {
				return quantityEquivalentState(lq, rq);
			}
			if (lv.type == FPValue::Type::JsonVal && rv.type == FPValue::Type::JsonVal &&
			    lv.json_val && rv.json_val && yyjson_is_num(lv.json_val) && yyjson_is_num(rv.json_val)) {
				return jsonNumbersEquivalent(lv.json_val, rv.json_val) ? 1 : 0;
			}
			if (isDateTimeType(lv) && isDateTimeType(rv)) {
				auto lt = temporalValueType(lv);
				auto rt = temporalValueType(rv);
				if (isDateVsDateTimePair(lt, rt)) return 0;
				bool l_is_time = (lt == FPValue::Type::Time);
				bool r_is_time = (rt == FPValue::Type::Time);
				if (l_is_time != r_is_time) return 0;
				return compareDateTimes(this->toString(lv), this->toString(rv), lt, rt, true, false) == 0 ? 1 : 0;
			}
			if (isNumericType(lv) && isNumericType(rv)) {
				// FP-13 EXPLORER (2026-06-29): Per §6.1.2 Decimal
				// equivalence "values must be equal, comparison is done
				// on values rounded to the precision of the least precise
				// operand. Trailing zeroes after the decimal are ignored
				// in determining precision." Use source_text-based
				// comparison when both operands have canonical text
				// available; fall back to double-based rounding only when
				// source_text is unavailable (arithmetic results).
				std::string l_text, r_text;
				if (numericTextForComparison(lv, l_text) && numericTextForComparison(rv, r_text)) {
					bool l_neg = false, r_neg = false;
					std::string l_int, l_frac, r_int, r_frac;
					splitCanonicalDecimalText(l_text, l_neg, l_int, l_frac);
					splitCanonicalDecimalText(r_text, r_neg, r_int, r_frac);
					int l_prec = (int)l_frac.size();
					int r_prec = (int)r_frac.size();
					// FP-13 SKEPTIC (2026-08-17): the LEAST precise
					// operand governs — an integral operand (precision 0
					// after trailing-zero stripping) means both sides
					// round to integers (`1.0 ~ 1.0001` -> true,
					// `1 ~ 1.4` -> true). The previous max() fallback
					// made the MORE precise operand win whenever one side
					// was integral, diverging from §6.1.2 and the Python
					// fallback.
					int cmp_prec = std::min(l_prec, r_prec);
					// Round both to cmp_prec digits using half-up semantics
					std::string l_rounded = roundDecimalSourceText(l_text, cmp_prec);
					std::string r_rounded = roundDecimalSourceText(r_text, cmp_prec);
					return compareDecimalText(l_rounded, r_rounded) == 0 ? 1 : 0;
				}
				double l_num = getNumericValue(lv);
				double r_num = getNumericValue(rv);
				int l_prec = 0, r_prec = 0;
				std::string ls = this->toString(lv), rs = this->toString(rv);
				auto l_dot = ls.find('.');
				auto r_dot = rs.find('.');
				if (l_dot != std::string::npos) l_prec = (int)(ls.size() - l_dot - 1);
				if (r_dot != std::string::npos) r_prec = (int)(rs.size() - r_dot - 1);
				int cmp_prec = (l_prec > 0 && r_prec > 0) ? std::min(l_prec, r_prec)
				             : std::max(l_prec, r_prec);
				if (cmp_prec > 0) {
					double scale = std::pow(10.0, cmp_prec);
					return std::round(l_num * scale) == std::round(r_num * scale) ? 1 : 0;
				}
				return ((l_num == r_num) || std::abs(l_num - r_num) < 1e-10) ? 1 : 0;
			}
			if (lv.type == FPValue::Type::JsonVal && rv.type == FPValue::Type::JsonVal &&
			    ((lv.json_val && (yyjson_is_obj(lv.json_val) || yyjson_is_arr(lv.json_val))) ||
			     (rv.json_val && (yyjson_is_obj(rv.json_val) || yyjson_is_arr(rv.json_val))))) {
				return jsonValuesEquivalentState(lv.json_val, rv.json_val);
			}
			if (effectiveType(lv) == FPValue::Type::String && effectiveType(rv) == FPValue::Type::String) {
				return normalizeEquivalentString(this->toString(lv)) ==
				       normalizeEquivalentString(this->toString(rv)) ? 1 : 0;
			}
			if (effectiveType(lv) != effectiveType(rv)) return 0;
			return this->toString(lv) == this->toString(rv) ? 1 : 0;
		};
		auto valuesEqualState = [this](const FPValue &lv, const FPValue &rv) -> int {
			// Return 1 for true, 0 for false, and -1 for empty/indeterminate.
			if (isDateTimeType(lv) && isDateTimeType(rv)) {
				auto lt = temporalValueType(lv);
				auto rt = temporalValueType(rv);
				if (isDateVsDateTimePair(lt, rt)) return -1;
				bool l_is_time = (lt == FPValue::Type::Time);
				bool r_is_time = (rt == FPValue::Type::Time);
				if (l_is_time != r_is_time) return 0;
				int cmp = compareDateTimes(this->toString(lv), this->toString(rv), lt, rt, false, true);
				if (cmp == INT_MIN) return -1;
				return cmp == 0 ? 1 : 0;
			}

			if (isNumericType(lv) && isNumericType(rv)) {
				return fpValuesEqual(lv, rv) ? 1 : 0;
			}

			FPValue lq, rq;
			FPValue tmp;
			if ((fpValueAsQuantity(lv, tmp) || fpValueAsQuantity(rv, tmp)) &&
			    valueAsEqualityQuantity(lv, lq) && valueAsEqualityQuantity(rv, rq)) {
				if (isMixedCalendarUcumYearMonthDuration(lq.quantity_unit, rq.quantity_unit)) {
					// FP-01 HISTORIAN QA-001 (2026-08-16): stays
					// indeterminate per the official R4 toQuantity
					// fixtures; see quantityEqualState.
					return -1;
				}
				// FP-13 HISTORIAN (2026-06-29): Offset-temperature cross-unit
				// conversion (Cel <-> [degF], etc.) is undefined; return empty
				// to match Python fallback. See quantityEqualState comment.
				if (lq.quantity_unit != rq.quantity_unit &&
				    (isOffsetTemperatureUnit(lq.quantity_unit) ||
				     isOffsetTemperatureUnit(rq.quantity_unit))) {
					return -1;
				}
				std::string l_base, r_base;
				convertQuantityToBase(lq.quantity_value, lq.quantity_unit, l_base);
				convertQuantityToBase(rq.quantity_value, rq.quantity_unit, r_base);
				if (l_base != r_base) return -1;
				return quantityValuesEqual(lq, rq) ? 1 : 0;
			}

			if (lv.type == FPValue::Type::JsonVal && rv.type == FPValue::Type::JsonVal &&
			    ((lv.json_val && (yyjson_is_obj(lv.json_val) || yyjson_is_arr(lv.json_val))) ||
			     (rv.json_val && (yyjson_is_obj(rv.json_val) || yyjson_is_arr(rv.json_val))))) {
				return jsonValuesEqualState(lv.json_val, rv.json_val);
			}

			// v0.0.24 it2 (upstream corpus refresh): complex-vs-primitive
			// equality is definitively FALSE — official testEquality29/30
			// (`name.first() = 'Peter'` // false). Carve-out: a bare
			// {"value": ...}-shaped payload vs a numeric keeps the
			// UNCERTAIN semantics (FP-12 milestone-4 pin:
			// `{"value":120} = 120` // empty).
			{
				bool lv_complex = lv.type == FPValue::Type::JsonVal && lv.json_val &&
				                  yyjson_is_obj(lv.json_val);
				bool rv_complex = rv.type == FPValue::Type::JsonVal && rv.json_val &&
				                  yyjson_is_obj(rv.json_val);
				if (lv_complex != rv_complex && !isDateTimeType(lv) && !isDateTimeType(rv)) {
					yyjson_val *obj = lv_complex ? lv.json_val : rv.json_val;
					const FPValue &prim = lv_complex ? rv : lv;
					yyjson_val *vfield = yyjson_obj_get(obj, "value");
					bool numeric_prim = isNumericType(prim);
					if (vfield && numeric_prim) {
						return -1; // unitless quantity payload vs number: uncertain
					}
					return 0; // complex vs primitive: not equal
				}
			}

			if (effectiveType(lv) != effectiveType(rv)) return -1;
			return fpValuesEqual(lv, rv) ? 1 : 0;
		};
		// Multi-element collection comparison
		if (left.size() > 1 || right.size() > 1) {
			if (left.size() != right.size()) {
				if (is_equiv) return {FPValue::FromBoolean(op == "!~")};
				return {FPValue::FromBoolean(op == "!=")};
			}
			if (is_equiv) {
				// §6.1.2: "Each item must be equivalent; Comparison is not
				// order dependent." Equivalence rounds to the least precise
				// operand, so it is not transitive and a greedy first-match
				// pairing can miss an existing order-independent pairing
				// (QA-D02-002 of v0.0.31: `(1.0 | 1.04) ~ (1.0 | 1.06)`).
				// Find a perfect matching instead (Kuhn's augmenting paths,
				// iterative so large collections cannot overflow the stack).
				const size_t n = left.size();
				std::vector<size_t> match_of_right(n, n), match_of_left(n, n);
				std::vector<size_t> parent_left(n, n);
				std::vector<std::pair<size_t, size_t>> stack; // (left item, next right index)
				std::vector<bool> visited(n, false);
				bool all_match = true;
				for (size_t root = 0; root < n && all_match; ++root) {
					std::fill(visited.begin(), visited.end(), false);
					stack.clear();
					stack.emplace_back(root, 0);
					bool augmented = false;
					while (!stack.empty() && !augmented) {
						size_t i = stack.back().first;
						size_t &next = stack.back().second;
						bool advanced = false;
						while (next < n) {
							size_t j = next++;
							if (visited[j]) continue;
							if (valuesEquivalentState(left[i], right[j]) != 1) continue;
							visited[j] = true;
							parent_left[j] = i;
							if (match_of_right[j] == n) {
								for (size_t y = j;;) {
									size_t x = parent_left[y];
									size_t previous = match_of_left[x];
									match_of_right[y] = x;
									match_of_left[x] = y;
									if (previous == n) break;
									y = previous;
								}
								augmented = true;
								advanced = true;
								break;
							}
							stack.emplace_back(match_of_right[j], 0);
							advanced = true;
							break;
						}
						if (!advanced) {
							stack.pop_back();
						}
					}
					if (!augmented) all_match = false;
				}
				if (!all_match) {
					bool saw_empty = false;
					for (size_t i = 0; i < n && !saw_empty; ++i) {
						for (size_t j = 0; j < n; ++j) {
							if (valuesEquivalentState(left[i], right[j]) < 0) {
								saw_empty = true;
								break;
							}
						}
					}
					if (saw_empty) return {};
				}
				return {FPValue::FromBoolean(op == "~" ? all_match : !all_match)};
			} else {
				bool all_match = true;
				for (size_t i = 0; i < left.size(); ++i) {
					int equality_state = valuesEqualState(left[i], right[i]);
					if (equality_state < 0) {
						return {};
					}
					if (equality_state == 0) {
						all_match = false;
						break;
					}
				}
				return {FPValue::FromBoolean(op == "=" ? all_match : !all_match)};
			}
		}

		auto &lv = left[0];
		auto &rv = right[0];
		bool is_eq = false;

		// Date/time equality with precision
		if (isDateTimeType(lv) && isDateTimeType(rv)) {
			auto lt = temporalValueType(lv);
			auto rt = temporalValueType(rv);
			if (isDateVsDateTimePair(lt, rt)) {
				if (op == "=" || op == "!=") return {};
				is_eq = false;
			} else {
				bool l_is_time = (lt == FPValue::Type::Time);
				bool r_is_time = (rt == FPValue::Type::Time);
				// Date/DateTime vs Time → fundamentally different types, not equal
				if (l_is_time != r_is_time) {
					is_eq = false;
				} else {
					bool is_eq_op = (op == "=" || op == "!=");
					int cmp = compareDateTimes(toString(lv), toString(rv), lt, rt, is_equiv, is_eq_op);
					if (cmp == INT_MIN) {
						if (is_eq_op) return {};
						is_eq = false;
					} else {
						is_eq = (cmp == 0);
					}
				}
			}
		} else if (isNumericType(lv) && isNumericType(rv)) {
			if (lv.type == FPValue::Type::JsonVal && rv.type == FPValue::Type::JsonVal &&
			    lv.json_val && rv.json_val && yyjson_is_num(lv.json_val) && yyjson_is_num(rv.json_val)) {
				is_eq = is_equiv ? jsonNumbersEquivalent(lv.json_val, rv.json_val)
				                 : jsonNumbersEqual(lv.json_val, rv.json_val);
			} else {
				// FP-13 EXPLORER (2026-06-29): Per §6.1.1 / §6.1.2 Decimal
				// equality/equivalence combined with §4.1.4 (Decimal value is
				// Decimal, not binary64). Prefer source_text-based comparison
				// when both operands have canonical text available; the
				// double-based branches below lose precision above ~15
				// significant digits.
				std::string l_text_canon, r_text_canon;
				if (numericTextForComparison(lv, l_text_canon) && numericTextForComparison(rv, r_text_canon)) {
					if (is_equiv) {
						// §6.1.2: round to the precision of the least precise operand.
						bool l_neg = false, r_neg = false;
						std::string l_int, l_frac, r_int, r_frac;
						splitCanonicalDecimalText(l_text_canon, l_neg, l_int, l_frac);
						splitCanonicalDecimalText(r_text_canon, r_neg, r_int, r_frac);
						int l_prec = (int)l_frac.size();
						int r_prec = (int)r_frac.size();
						// FP-13 SKEPTIC (2026-08-17): the LEAST precise operand
						// governs, including precision 0 (integral operand after
						// trailing-zero strip): `1.0 ~ 1.0001` and `1 ~ 1.4` are
						// TRUE per §6.1.2. The previous max() fallback let the
						// more precise operand win whenever one side was integral.
						int cmp_prec = std::min(l_prec, r_prec);
						std::string l_rounded = roundDecimalSourceText(l_text_canon, cmp_prec);
						std::string r_rounded = roundDecimalSourceText(r_text_canon, cmp_prec);
						is_eq = (compareDecimalText(l_rounded, r_rounded) == 0);
					} else {
						is_eq = (compareDecimalText(l_text_canon, r_text_canon) == 0);
					}
				} else if (is_equiv) {
					double l_num = getNumericValue(lv);
					double r_num = getNumericValue(rv);
					// FP-13 SKEPTIC (2026-08-17): least-precision rounding
					// including precision 0 (see source_text path above);
					// decimalPlacesFromNumberText strips trailing zeros.
					int cmp_prec = std::min(decimalPlacesFromNumberText(toString(lv)),
					                    decimalPlacesFromNumberText(toString(rv)));
					double scale = std::pow(10.0, cmp_prec);
					is_eq = (std::round(l_num * scale) == std::round(r_num * scale));
				} else {
					double l_num = getNumericValue(lv);
					double r_num = getNumericValue(rv);
					double diff = std::abs(l_num - r_num);
					double maxval = std::max(std::abs(l_num), std::abs(r_num));
					is_eq = (l_num == r_num) || diff < 1e-10 || (maxval > 0 && diff / maxval < 1e-10);
				}
			}
		} else if ([&]() -> bool {
			FPValue lq, rq, tmp;
			if (!((fpValueAsQuantity(lv, tmp) || fpValueAsQuantity(rv, tmp)) &&
			      valueAsEqualityQuantity(lv, lq) && valueAsEqualityQuantity(rv, rq))) {
				return false;
			}
			if (!is_equiv && isMixedCalendarUcumYearMonthDuration(lq.quantity_unit, rq.quantity_unit)) {
				// FP-01 HISTORIAN QA-001 (2026-08-16): `=`/`!=` stay
				// empty for mixed calendar-vs-UCUM year/month pairs per
				// the official R4 toQuantity fixtures (see
				// quantityEqualState); equivalence (~) keeps its §6.1.2
				// true result via the branch below.
				if (op == "=" || op == "!=") {
					return true;
				}
				is_eq = false;
				return true;
			}
			if (is_equiv) {
				int state = quantityEquivalentState(lq, rq);
				if (state < 0) {
					return true;
				}
				is_eq = state == 1;
				return true;
			}
			int state = quantityEqualState(lq, rq);
			if (state < 0) {
				return true;
			}
			is_eq = state == 1;
			return true;
		}()) {
			FPValue lq, rq, tmp;
			bool has_quantity_pair =
			    (fpValueAsQuantity(lv, tmp) || fpValueAsQuantity(rv, tmp)) &&
			    valueAsEqualityQuantity(lv, lq) && valueAsEqualityQuantity(rv, rq);
			if (has_quantity_pair) {
				// FP-01 HISTORIAN QA-001 (2026-08-16): mixed
				// calendar-vs-UCUM year/month quantities keep the empty
				// `=`/`!=` result mandated by the official R4 toQuantity
				// fixtures; other indeterminate states (offset
				// temperatures, incomparable UCUM dimensions) also
				// return empty here.
				if ((!is_equiv && isMixedCalendarUcumYearMonthDuration(lq.quantity_unit, rq.quantity_unit)) ||
				    (is_equiv && quantityEquivalentState(lq, rq) < 0) ||
				    (!is_equiv && quantityEqualState(lq, rq) < 0)) {
					return {};
				}
			}
		} else if (lv.type == FPValue::Type::JsonVal && rv.type == FPValue::Type::JsonVal &&
		           ((lv.json_val && (yyjson_is_obj(lv.json_val) || yyjson_is_arr(lv.json_val))) ||
		            (rv.json_val && (yyjson_is_obj(rv.json_val) || yyjson_is_arr(rv.json_val))))) {
			if (is_equiv) {
				int state = jsonValuesEquivalentState(lv.json_val, rv.json_val);
				if (state < 0) return {};
				is_eq = state == 1;
			} else {
				int state = jsonValuesEqualState(lv.json_val, rv.json_val);
				if (state < 0) return {};
				is_eq = state == 1;
			}
		} else if (is_equiv && effectiveType(lv) == FPValue::Type::String && effectiveType(rv) == FPValue::Type::String) {
			// Equivalence: case-insensitive, whitespace-normalized comparison (FHIRPath §6.5)
			is_eq = (normalizeEquivalentString(toString(lv)) == normalizeEquivalentString(toString(rv)));
		} else {
			// Incompatible types
			auto lt = effectiveType(lv);
			auto rt = effectiveType(rv);
			// v0.0.24 it2 (upstream corpus refresh): complex-vs-primitive
			// equality is definitively FALSE — official testEquality29/30
			// (`name.first() = 'Peter'` // false). Carve-out: a bare
			// {"value": ...}-shaped payload vs a numeric stays UNCERTAIN
			// (FP-12 milestone-4 pin: `{"value":120} = 120` // empty).
			if (lt != rt) {
				bool lv_complex =
				    lv.type == FPValue::Type::JsonVal && lv.json_val && yyjson_is_obj(lv.json_val);
				bool rv_complex =
				    rv.type == FPValue::Type::JsonVal && rv.json_val && yyjson_is_obj(rv.json_val);
				if (lv_complex != rv_complex) {
					yyjson_val *obj = lv_complex ? lv.json_val : rv.json_val;
					const FPValue &prim = lv_complex ? rv : lv;
					yyjson_val *vfield = yyjson_obj_get(obj, "value");
					bool numeric_prim = (prim.type == FPValue::Type::Integer ||
					                    prim.type == FPValue::Type::Decimal ||
					                    prim.type == FPValue::Type::Quantity ||
					                    (prim.type == FPValue::Type::JsonVal && prim.json_val &&
					                     yyjson_is_num(prim.json_val)));
					if (!(vfield && numeric_prim)) {
						// complex vs primitive: not equal (definitive)
						if (op == "=" || op == "~") return {FPValue::FromBoolean(false)};
						return {FPValue::FromBoolean(true)};
					}
				}
				// FHIRPath §6.1: = between incompatible types returns empty
				if (op == "=" || op == "!=") return {};
				// Equivalence (~) between incompatible types returns false
				is_eq = false;
			} else {
				is_eq = (toString(lv) == toString(rv));
			}
		}

		if (op == "=" || op == "~") return {FPValue::FromBoolean(is_eq)};
		return {FPValue::FromBoolean(!is_eq)};
	}

	// Comparison
	if (op == "<" || op == ">" || op == "<=" || op == ">=") {
		if (left.size() > 1 || right.size() > 1) {
			throw FHIRPathSpecError("Comparison operators require singleton operands");
		}
		auto &lv = left[0];
		auto &rv = right[0];

		// Date/time comparison
		if (isDateTimeType(lv) && isDateTimeType(rv)) {
			int cmp = compareDateTimes(toString(lv), toString(rv), temporalValueType(lv), temporalValueType(rv));
			if (cmp == INT_MIN) return {};
			if (op == "<") return {FPValue::FromBoolean(cmp < 0)};
			if (op == ">") return {FPValue::FromBoolean(cmp > 0)};
			if (op == "<=") return {FPValue::FromBoolean(cmp <= 0)};
			return {FPValue::FromBoolean(cmp >= 0)};
		}

		// Quantity comparison with unit conversion
		if (lv.type == FPValue::Type::Quantity && rv.type == FPValue::Type::Quantity) {
			if (isMixedCalendarUcumDurationAboveSeconds(lv.quantity_unit, rv.quantity_unit)) return {};
			// v0.0.24 it2 (upstream corpus refresh): a calendar YEAR
			// keyword does not order against any non-year unit — official
			// pins testLessThan29 (`1 year < 2 months` // {}), testLessOrEqual28
			// (`1 year <= 2 days` // {}), testGreaterThan29 (`1 year > 2
			// months` // {}): "calendar durations in different units are
			// not compared by their values". Month↔day-family ordering
			// (§5.5.7 factors) is unchanged.
			{
				bool l_year = (lv.quantity_unit == "year" || lv.quantity_unit == "years");
				bool r_year = (rv.quantity_unit == "year" || rv.quantity_unit == "years");
				if (l_year != r_year) return {};
			}
			// FP-14 SKEPTIC (2026-06-29): Offset-temperature cross-unit
			// conversion (Cel <-> [degF], Cel <-> K, etc.) is undefined for
			// the multiplicative-only convertQuantityToBase path. UCUM marks
			// [degF] with sentinel factor -1.0; without this guard the
			// §6.2 comparison path produces arithmetically wrong Booleans
			// (e.g. `1 'Cel' < 33.8 '[degF]'` returned False instead of
			// empty). Per spec §6.2 "Attempting to operate on quantities
			// with invalid units will result in empty ({ })" and
			// "Implementations are not required to fully support operations
			// on units, but they must at least respect units, recognizing
			// when units differ." Same-unit passthrough (1 'Cel' < 2 'Cel')
			// still works via the fast-path below. Mirrors FP-13 HISTORIAN
			// fix at line 7290-7294 for the §6.1 equality path.
			if (lv.quantity_unit != rv.quantity_unit &&
			    (isOffsetTemperatureUnit(lv.quantity_unit) ||
			     isOffsetTemperatureUnit(rv.quantity_unit))) {
				return {};
			}
			if (lv.quantity_unit == rv.quantity_unit) {
				std::string l_text, r_text;
				if (quantityValueTextForComparison(lv, l_text) && quantityValueTextForComparison(rv, r_text)) {
					int cmp = compareDecimalText(l_text, r_text);
					if (op == "<") return {FPValue::FromBoolean(cmp < 0)};
					if (op == ">") return {FPValue::FromBoolean(cmp > 0)};
					if (op == "<=") return {FPValue::FromBoolean(cmp <= 0)};
					return {FPValue::FromBoolean(cmp >= 0)};
				}
			}
			std::string l_base, r_base;
			// FP-01 SKEPTIC QA-003/QA-004 (2026-08-16): year↔month pairs
			// compare in months (§5.5.7 "1 year = 12 months"); other
			// cross-unit time pairs convert with the §5.5.7 calendar
			// factors (1 month = 30 days, 1 year = 365 days) for calendar
			// keyword year/month operands, per §6.2 "as well as the
			// calendar durations as defined in the toQuantity function".
			double l_months = 0.0, r_months = 0.0;
			double l_conv, r_conv;
			if (yearMonthMonthsFactor(lv.quantity_unit, l_months) &&
			    yearMonthMonthsFactor(rv.quantity_unit, r_months)) {
				l_conv = lv.quantity_value * l_months;
				r_conv = rv.quantity_value * r_months;
				l_base = "mo";
				r_base = "mo";
			} else {
				l_conv = unanchoredDurationSeconds(lv.quantity_value, lv.quantity_unit, l_base);
				r_conv = unanchoredDurationSeconds(rv.quantity_value, rv.quantity_unit, r_base);
			}
			if (l_base != r_base) return {};
			if (op == "<") return {FPValue::FromBoolean(l_conv < r_conv)};
			if (op == ">") return {FPValue::FromBoolean(l_conv > r_conv)};
			if (op == "<=") return {FPValue::FromBoolean(l_conv <= r_conv)};
			return {FPValue::FromBoolean(l_conv >= r_conv)};
		}

		// FHIRPath §6.2 defines ordering for strings, numerics,
		// quantities, dates, datetimes, and times, but not Boolean.
		auto lt = effectiveType(lv);
		auto rt = effectiveType(rv);
		if (lt == FPValue::Type::Boolean && rt == FPValue::Type::Boolean) {
			throw FHIRPathSpecError("Comparison operators are not defined for Boolean operands");
		}

		// Numeric comparison
		if (isNumericType(lv) && isNumericType(rv)) {
			std::string l_text, r_text;
			if (numericTextForComparison(lv, l_text) && numericTextForComparison(rv, r_text)) {
				int cmp = compareDecimalText(l_text, r_text);
				if (op == "<") return {FPValue::FromBoolean(cmp < 0)};
				if (op == ">") return {FPValue::FromBoolean(cmp > 0)};
				if (op == "<=") return {FPValue::FromBoolean(cmp <= 0)};
				return {FPValue::FromBoolean(cmp >= 0)};
			}
			double l_num = getNumericValue(lv);
			double r_num = getNumericValue(rv);
			if (op == "<") return {FPValue::FromBoolean(l_num < r_num)};
			if (op == ">") return {FPValue::FromBoolean(l_num > r_num)};
			if (op == "<=") return {FPValue::FromBoolean(l_num <= r_num)};
			return {FPValue::FromBoolean(l_num >= r_num)};
		}
		// One numeric, one not → incompatible types: §6.2 evaluation error
		// (FP-03 SKEPTIC QA-001; empty here silently corrupted all()/
		// exists()/where()/select()/iif criteria results).
		if (isNumericType(lv) || isNumericType(rv)) {
			throwIncompatibleComparison(lv, rv);
		}

		// String comparison - lexicographic, only between same types.
		// FP-14-F01 (spec-comp 2026-10-02): a metadata-typed temporal field
		// (fhir_type date/dateTime/instant/time — e.g. birthDate) is a
		// Date/DateTime/Time VALUE per §4.1.5-§4.1.7 even though it arrives
		// as a physical String; comparing it against an arbitrary String
		// must NOT fall through to lexicographic ordering (`birthDate <
		// 'a'` returned true). §6.2 comparisons require operands of the
		// same type (String is not implicitly comparable to Date family —
		// §5.5 conversions are explicit-only), so this is the
		// incompatible-types evaluation error -> empty, matching the
		// Python fallback and the arithmetic `+` guard below (Domain 1
		// EXPLORER doctrine: gate on fhir_type metadata, not lexical shape).
		if (lt == FPValue::Type::String && rt == FPValue::Type::String) {
			auto metadataTemporal = [](const FPValue &v) -> bool {
				if (v.fhir_type.empty()) return false;
				std::string ft = v.fhir_type;
				std::transform(ft.begin(), ft.end(), ft.begin(), [](unsigned char c) {
					return static_cast<char>(std::tolower(c));
				});
				return ft == "date" || ft == "datetime" || ft == "instant" || ft == "time";
			};
			if (metadataTemporal(lv) || metadataTemporal(rv)) {
				throwIncompatibleComparison(lv, rv);
			}
			std::string l_str = toString(lv);
			std::string r_str = toString(rv);
			if (op == "<") return {FPValue::FromBoolean(l_str < r_str)};
			if (op == ">") return {FPValue::FromBoolean(l_str > r_str)};
			if (op == "<=") return {FPValue::FromBoolean(l_str <= r_str)};
			return {FPValue::FromBoolean(l_str >= r_str)};
		}
		// Incompatible types → §6.2 evaluation error (FP-03 SKEPTIC QA-001).
		throwIncompatibleComparison(lv, rv);
	}

	// Arithmetic
	if (op == "+" || op == "-" || op == "*" || op == "/" || op == "div" || op == "mod") {
		if (left.size() > 1 || right.size() > 1) {
			throw FHIRPathSpecError(std::string("Operator '") + op + "' requires a single item input collection");
		}
		auto &lv = left[0];
		auto &rv = right[0];

		// String concatenation with +
		// Evolution iter 3 / Domain 1 EXPLORER (2026-09-19): only fire when
		// BOTH operands are SEMANTICALLY Strings. Model-typed temporal fields
		// (birthDate -> fhir_type "date") arrive as physical Strings but are
		// Date/DateTime/Time values per §4.1.5-§4.1.7; concatenating them
		// (`extension.valueString + birthDate` // 'ex2000-02-29') diverged
		// from the Python fallback, which raises the type error -> empty.
		// The gate consults ONLY fhir_type metadata (not lexical shape):
		// plain string fields whose CONTENT looks like a date still concat,
		// mirroring the Python fallback where only path-metadata temporal
		// fields are parsed to FP_Date/FP_DateTime nodes.
		if (op == "+") {
			auto metadataTemporal = [](const FPValue &v) -> bool {
				if (v.fhir_type.empty()) return false;
				std::string ft = v.fhir_type;
				std::transform(ft.begin(), ft.end(), ft.begin(), [](unsigned char c) {
					return static_cast<char>(std::tolower(c));
				});
				return ft == "date" || ft == "datetime" || ft == "instant" || ft == "time";
			};
			if (effectiveType(lv) == FPValue::Type::String && effectiveType(rv) == FPValue::Type::String &&
			    !metadataTemporal(lv) && !metadataTemporal(rv)) {
				return {FPValue::FromString(toString(lv) + toString(rv))};
			}
		}

		// Date/Time ± quantity (date arithmetic)
		if ((op == "+" || op == "-") &&
		    (temporalArithmeticType(lv) == FPValue::Type::Date ||
		     temporalArithmeticType(lv) == FPValue::Type::DateTime ||
		     temporalArithmeticType(lv) == FPValue::Type::Time) &&
		    rv.type == FPValue::Type::Quantity) {
			return fn_dateArith(lv, rv, op == "-");
		}
		if (temporalArithmeticType(lv) == FPValue::Type::Date ||
		    temporalArithmeticType(lv) == FPValue::Type::DateTime ||
		    temporalArithmeticType(lv) == FPValue::Type::Time ||
		    temporalArithmeticType(rv) == FPValue::Type::Date ||
		    temporalArithmeticType(rv) == FPValue::Type::DateTime ||
		    temporalArithmeticType(rv) == FPValue::Type::Time) {
			throw FHIRPathSpecError("Invalid operands for date/time arithmetic");
		}

		// FP-02 HISTORIAN QA-001 (2026-08-16): the N1 §5 conversion table
		// makes Integer/Decimal -> Quantity (unit '1') an IMPLICIT
		// conversion, so `2 + 2 '1'` // 4 '1' — and empty when the units
		// are incommensurate (`2 + 2 'cm'`), which the Quantity±Quantity
		// base-mismatch path below already yields. The mixed `*` and `/`
		// branches already honor this conversion; `+`/`-` previously fell
		// through to the numeric type guard and returned empty while the
		// Python fallback computed the spec value.
		if (op == "+" || op == "-") {
			FPValue converted;
			if (lv.type == FPValue::Type::Quantity && isNumericType(rv) &&
			    numericValueAsUnitQuantity(rv, converted)) {
				rv = converted;
			} else if (rv.type == FPValue::Type::Quantity && isNumericType(lv) &&
			           numericValueAsUnitQuantity(lv, converted)) {
				lv = converted;
			}
		}

		// Quantity arithmetic
		if (lv.type == FPValue::Type::Quantity && rv.type == FPValue::Type::Quantity) {
			if (op == "+" || op == "-") {
				// If units are identical, operate directly and preserve original units
				if (lv.quantity_unit == rv.quantity_unit) {
					double result_val = (op == "+") ? lv.quantity_value + rv.quantity_value
					                                : lv.quantity_value - rv.quantity_value;
					FPValue v;
					v.type = FPValue::Type::Quantity;
					v.quantity_unit = lv.quantity_unit;
					// FP-11 SKEPTIC (2026-06-28): Normalize both source_text
					// AND quantity_value so that .value projection
					// (evaluator.cpp:2646-2669) and toString() do not leak
					// binary64 drift (e.g. 0.1 + 0.2 = 0.30000000000000004).
					// The helper updates result_val in place to the nearest
					// double to the shortest-round-trip text (mirroring
					// Python's float(Decimal('0.3'))), then assigns to
					// quantity_value. Spec: §5.7.1 + §4.1.4 + §4.1.8.
					v.source_text = normalizeQuantityArithmeticSourceText(result_val);
					v.quantity_value = result_val;
					return {v};
				}
				// Different units: convert to base for compatibility check
				std::string l_base, r_base;
				double l_conv = convertQuantityToBase(lv.quantity_value, lv.quantity_unit, l_base);
				double r_conv = convertQuantityToBase(rv.quantity_value, rv.quantity_unit, r_base);
				if (l_base != r_base) return {};
				// FP-02 HISTORIAN QA-002 (2026-08-16): N1 §6.6.3 — convert
				// to the MOST GRANULAR operand unit (`3 'm' + 3 'cm' //
				// 303 'cm'`). The operand whose unit has the smaller base
				// factor is the more granular one; ties prefer the operand
				// already in canonical (base) form so `1 'm2/m' + 1 'm'`
				// still renders 'm'. Mirrors Python math.py
				// _quantity_add_or_sub.
				double l_factor = convertQuantityToBase(1.0, lv.quantity_unit, l_base);
				double r_factor = convertQuantityToBase(1.0, rv.quantity_unit, r_base);
				auto strip_unit_quotes = [](const std::string &u) {
					if (u.size() >= 2 && u.front() == '\'' && u.back() == '\'') {
						return u.substr(1, u.size() - 2);
					}
					return u;
				};
				bool l_canonical = strip_unit_quotes(lv.quantity_unit) == l_base;
				bool r_canonical = strip_unit_quotes(rv.quantity_unit) == r_base;
				bool use_right = std::abs(r_factor) < std::abs(l_factor) ||
				                 (std::abs(r_factor) == std::abs(l_factor) && r_canonical && !l_canonical);
				double sum_base = (op == "+") ? l_conv + r_conv : l_conv - r_conv;
				double result_val = use_right ? sum_base / r_factor : sum_base / l_factor;
				FPValue v;
				v.type = FPValue::Type::Quantity;
				v.quantity_unit = use_right ? rv.quantity_unit : lv.quantity_unit;
				// FP-11 SKEPTIC: same source_text + quantity_value
				// normalization as above.
				v.source_text = normalizeQuantityArithmeticSourceText(result_val);
				v.quantity_value = result_val;
				return {v};
			}
			if (op == "*") {
				// FP-02 HISTORIAN QA-002 (2026-08-16): N1 §6.6.1 composes
				// in OPERAND unit space — `12 'cm' * 3 'cm' // 36 'cm2'`,
				// `3 'cm' * 12 'cm2' // 36 'cm3'` — merging the operand
				// units' term exponents directly and multiplying the
				// operand values. Comparisons still reduce through the
				// base table, so official fixture testQuantity9
				// (`2.0 'cm' * 2.0 'm' = 0.040 'm2'` -> true) keeps holding
				// via 'cm.m' -> m2 reduction.
				double result_val = lv.quantity_value * rv.quantity_value;
				FPValue v; v.type = FPValue::Type::Quantity;
				v.quantity_unit = fhirpathComposeQuantityUnits(lv.quantity_unit, rv.quantity_unit, /*divide=*/false);
				// Mirrors Python __mul__'s _normalize_quantity_value
				// (integral Decimals quantize; 2.0 * 2.0 renders "4").
				v.source_text = normalizeQuantityArithmeticSourceText(result_val, /*apply_integral_normalize=*/true);
				v.quantity_value = result_val;
				return {v};
			}
			if (op == "/") {
				if (rv.quantity_value == 0) return {};
				// FP-02 HISTORIAN QA-002 (2026-08-16): N1 §6.6.2 composes
				// in OPERAND unit space — `12 'cm2' / 3 'cm' // 4.0 'cm'` —
				// merging operand term exponents (cm2/cm -> cm) and
				// dividing the operand values; same units cancel to the
				// UCUM dimensionless '1'.
				double result_val = lv.quantity_value / rv.quantity_value;
				FPValue v; v.type = FPValue::Type::Quantity;
				v.quantity_unit = fhirpathComposeQuantityUnits(lv.quantity_unit, rv.quantity_unit, /*divide=*/true);
				// FP-11 SKEPTIC + FP-18 HISTORIAN QA-003: force
				// preserve_decimal_point=true per §6.6.2 "The result of a
				// division is always Decimal".
				v.source_text = normalizeQuantityArithmeticSourceText(result_val, /*apply_integral_normalize=*/false, /*preserve_decimal_point=*/true);
				v.quantity_value = result_val;
				return {v};
			}
		}
		// Quantity * number or number * quantity
		if ((lv.type == FPValue::Type::Quantity && isNumericType(rv)) ||
		    (isNumericType(lv) && rv.type == FPValue::Type::Quantity)) {
			if (op == "*" || op == "/") {
				double qval, nval;
				std::string qunit;
				// FP-18 SKEPTIC (2026-06-30): Python's FP_Quantity.__mul__
				// over scalars does NOT call _normalize_quantity_value, so
				// Decimal scale is preserved iff the Quantity's value was
				// authored as Decimal. For Quantity literal `4 'mg'`,
				// quantity_value is `Decimal('4')` (integer scale); for
				// `4.0 'mg'` it is `Decimal('4.0')` (decimal scale). The
				// Quantity's source_text captures this distinction
				// ("4" vs "4.0"), so pass preserve_decimal_point=true
				// only when the Quantity's source_text contains a '.'.
				// Spec: §4.1.8 Quantity.value is Decimal; §5.5.8 Quantity
				// toString format `(-)?#0.0# (('«unit»')|(«unit»))`.
				if (lv.type == FPValue::Type::Quantity) {
					qval = lv.quantity_value; qunit = lv.quantity_unit; nval = getNumericValue(rv);
					if (op == "/" && nval == 0) return {};
					FPValue v; v.type = FPValue::Type::Quantity; v.quantity_unit = qunit;
					double result_val = (op == "*") ? qval * nval : qval / nval;
					bool q_has_decimal = !lv.source_text.empty() &&
					                     lv.source_text.find('.') != std::string::npos;
					// FP-18 HISTORIAN QA-003 (2026-06-30): Per §6.6.2
					// "The result of a division is always Decimal, even if
					// the inputs are both Integer". Force preserve_decimal_
					// point=true for division regardless of operand form.
					// Multiplication preserves the FP-18 SKEPTIC rule
					// (honor operand's decimal point).
					bool preserve_dp = (op == "/") ? true : q_has_decimal;
					v.source_text = normalizeQuantityArithmeticSourceText(result_val, /*apply_integral_normalize=*/false, /*preserve_decimal_point=*/preserve_dp);
					v.quantity_value = result_val;
					return {v};
				} else {
					qval = rv.quantity_value; qunit = rv.quantity_unit; nval = getNumericValue(lv);
					if (op == "/" && qval == 0) return {};
					FPValue v; v.type = FPValue::Type::Quantity;
					double result_val;
					if (op == "*") {
						result_val = qval * nval;
						v.quantity_unit = qunit;
					} else {
						result_val = nval / qval;
						// FP-02 SKEPTIC QA-003 (2026-08-16): invert
						// exponents instead of blind "1/" + unit so
						// multi-unit dividends reduce (1 / (10 'g' /
						// 2 's') -> 's/g'); single units keep '1/x'.
						v.quantity_unit = fhirpathComposeQuantityUnits("1", qunit, /*divide=*/true);
					}
					bool q_has_decimal = !rv.source_text.empty() &&
					                     rv.source_text.find('.') != std::string::npos;
					// FP-18 HISTORIAN QA-003 (2026-06-30): Force preserve_
					// decimal_point=true for division per §6.6.2.
					bool preserve_dp = (op == "/") ? true : q_has_decimal;
					v.source_text = normalizeQuantityArithmeticSourceText(result_val, /*apply_integral_normalize=*/false, /*preserve_decimal_point=*/preserve_dp);
					v.quantity_value = result_val;
					return {v};
				}
			}
		}

		// FP-19 EXPLORER QA-001 (2026-08-18): N1 §6.6 math — "If there is
		// more than one item, or an incompatible item, the evaluation of
		// the expression will end and signal an error to the calling
		// environment." Incompatible-type arithmetic operands
		// (1 + 'x', true + false, 1 + {}) must signal an error that
		// aborts parent expressions, matching the Python fallback
		// ("Cannot [1] + ['x']"). Previously this returned an empty
		// collection, so parents kept evaluating: `(1+'x') | 99` returned
		// ['99'] natively but [] on the fallback. String+string, date/time
		// ± quantity, and quantity arithmetic are all handled above, so
		// reaching here with non-numeric operands is genuinely
		// incompatible.
		if (!isNumericType(lv) || !isNumericType(rv)) {
			throw FHIRPathSpecError(std::string("Incompatible operands for arithmetic operator '") + op + "'");
		}

		double l_num = getNumericValue(lv);
		double r_num = getNumericValue(rv);
		if (op == "/" && r_num == 0) {
			// §6.6.2: "If an attempt is made to divide by zero, the result
			// is empty ({ })." Hoisted above the exact-decimal gate so both
			// paths share it.
			return {};
		}
		bool l_is_int_type = (effectiveType(lv) == FPValue::Type::Integer);
		bool r_is_int_type = (effectiveType(rv) == FPValue::Type::Integer);
		// FP-01 EXPLORER QA-001/QA-002 (2026-08-16): exact Decimal string
		// arithmetic mirroring the Python fallback's `decimal` semantics
		// (28 significant digits, ROUND_HALF_EVEN). This supersedes the
		// FP-14 EXPLORER integer-valued-only helper and covers fractional
		// operands, preserving precision where binary64 re-rendering
		// corrupted >16-significant-digit decimals (`0.6666666666666666 *
		// 1` -> `0.66666666666666663`) and flipping equality outcomes
		// (`2.0 / 3 = 0.6666666666666666` was TRUE here, FALSE in the
		// fallback). Division ALWAYS takes this path when operands carry
		// exact digits because §6.6.2 mandates "The result of a division
		// always Decimal, even if the inputs are both Integer". For
		// `+`/`-`/`*`, Integer+Integer stays on the Integer fast path per
		// §4.1.3 (Integer is 32-bit signed); overflow-to-Decimal is handled
		// below. Operands without exact decimal digits (JSON reals,
		// text-less Decimals) still defer to the binary64 path below.
		if (op == "/" || op == "div" || op == "mod" || !(l_is_int_type && r_is_int_type)) {
			std::string exact_text;
			if (tryDecimalArithmeticText(lv, rv, op, exact_text)) {
				// v0.0.26 Domain 1 HISTORIAN (QA-D1H-001): 6.6.5/6.6.6
				// truncated division/remainder over Integer operands
				// returns Integer (spec signatures div(Integer,Integer)
				// : Integer / mod(Integer,Integer) : Integer; FP-18
				// SKEPTIC doctrine: exact int64 div/mod must return
				// FromInteger so 64-bit quotients never render
				// scientific notation). Routing these through
				// FromDecimal here lost the Integer result TYPE: bare
				// `7 div 2` still displayed '3' via source_text, but
				// composed arithmetic rendered '(7 div 2) * 3' as
				// '9.0' and type().name said Decimal. int64 truncated-
				// division overflow (LLONG_MIN div -1) stays empty,
				// mirroring the Python fallback's explicit guard.
				// v0.0.33 round 2 (QA-D01-005): §6.6.5 `div` yields an
				// Integer for Decimal operands too (`5.5 div 0.7 // 7`,
				// `5 div 0 // empty`); only `mod` keeps the operand type.
				// The digit-string quotient is always integral, so any
				// div that fits int64 is an Integer.
				if (op == "div" || (l_is_int_type && r_is_int_type)) {
					errno = 0;
					char *end = nullptr;
					long long q = std::strtoll(exact_text.c_str(), &end, 10);
					if (errno == ERANGE) {
						return {};
					}
					if (end && *end == '\0' && end != exact_text.c_str()) {
						return {FPValue::FromInteger(q)};
					}
					// Unexpected non-integer text: fall through to the
					// Decimal transport below.
				}
				FPValue v = FPValue::FromDecimal(strtod(exact_text.c_str(), nullptr));
				v.source_text = exact_text;
				return {v};
			}
		}
		double result = 0;
		int mod_decimal_places = 0;
		auto decimalPlacesForArithmetic = [this](const FPValue &v) -> int {
			std::string s = v.source_text.empty() ? this->toString(v) : v.source_text;
			auto exp_pos = s.find_first_of("eE");
			if (exp_pos != std::string::npos) s = s.substr(0, exp_pos);
			auto dot = s.find('.');
			if (dot == std::string::npos) return 0;
			return static_cast<int>(s.size() - dot - 1);
		};
		auto decimalWithScaleText = [](double value, int decimal_places) -> FPValue {
			FPValue out = FPValue::FromDecimal(value);
			if (decimal_places > 0 && decimal_places < 16) {
				double scale = std::pow(10.0, decimal_places);
				double rounded = std::round(value * scale) / scale;
				out.decimal_val = rounded;
				std::ostringstream oss;
				oss << std::fixed << std::setprecision(decimal_places) << rounded;
				std::string text = oss.str();
				// FP-18 SKEPTIC (2026-06-30): Do NOT strip trailing zeros.
				// Python's Decimal arithmetic preserves scale: `2.5 * 4.0`
				// returns `Decimal('10.00')` (2 fractional digits = sum of
				// operand scales). Stripping trailing zeros diverges from
				// the Python fallback. Numerically equivalent under
				// §6.1.1 ("trailing zeroes after the decimal are ignored"
				// for equality) but breaks source-text fidelity. Spec:
				// §4.1.4 "implementations should use fixed-precision
				// decimal formats".
				out.source_text = text;
			}
			return out;
		};

		if (op == "+") result = l_num + r_num;
		else if (op == "-") result = l_num - r_num;
		else if (op == "*") result = l_num * r_num;
		else if (op == "/") {
			// Zero-divisor was handled above; this branch only runs when
			// the exact-decimal gate deferred (no exact operand digits).
			result = l_num / r_num;
		} else if (op == "div") {
			if (r_num == 0) return {};
			result = std::trunc(l_num / r_num);
		} else if (op == "mod") {
			if (r_num == 0) return {};
			result = std::fmod(l_num, r_num);
			mod_decimal_places = std::max(decimalPlacesForArithmetic(lv), decimalPlacesForArithmetic(rv));
		}

		// Preserve integer type if both inputs are integer
		bool l_int = (effectiveType(lv) == FPValue::Type::Integer);
		bool r_int = (effectiveType(rv) == FPValue::Type::Integer);
		int decimal_result_places = 0;
		if (op == "+" || op == "-") {
			decimal_result_places = std::max(decimalPlacesForArithmetic(lv), decimalPlacesForArithmetic(rv));
		} else if (op == "*") {
			decimal_result_places = decimalPlacesForArithmetic(lv) + decimalPlacesForArithmetic(rv);
		}
		if (l_int && r_int && op != "/") {
			// FHIRPath Integer is 32-bit signed; promote to Decimal on overflow
			constexpr double INT32_MIN_D = -2147483648.0;
			constexpr double INT32_MAX_D = 2147483647.0;
			if (result < INT32_MIN_D || result > INT32_MAX_D) {
				// FP-18 SKEPTIC (2026-06-30): Integer+Integer overflow to
				// Decimal must preserve exact magnitude via text arithmetic,
				// not binary64. Without this, `2000000000 * 2000000000`
				// renders as "4e+18" (scientific notation, 1 sig digit)
				// instead of the exact "4000000000000000000.0". Same
				// binary64-drift bug class as FP-14 EXPLORER QA-001
				// (Decimal +/-). Spec: §4.1.4 Decimal — fixed-precision
				// formats; §5.5.8 Decimal toString (-)?#0.0# forbids
				// scientific notation.
				std::string exact_text;
				if (tryIntegerArithmeticText(lv, rv, op, exact_text)) {
					FPValue v = FPValue::FromDecimal(strtod(exact_text.c_str(), nullptr));
					v.source_text = exact_text;
					return {v};
				}
				return {FPValue::FromDecimal(result)};
			}
			return {FPValue::FromInteger(static_cast<int64_t>(result))};
		}
		if (op == "div" &&
		    result >= static_cast<double>(LLONG_MIN) &&
		    result <= static_cast<double>(LLONG_MAX)) {
			return {FPValue::FromInteger(static_cast<int64_t>(result))};
		}
		if (op == "mod") {
			return {decimalWithScaleText(result, mod_decimal_places)};
		}
		if (op == "+" || op == "-" || op == "*") {
			return {decimalWithScaleText(result, decimal_result_places)};
		}
		// FP-18 HISTORIAN QA-001 (2026-06-30) — SUPERSEDED for exact-digit
		// operands by the FP-01 EXPLORER tryDecimalArithmeticText gate
		// above. This residual branch runs only when operands lack exact
		// decimal digits (JSON reals, text-less Decimals): render the
		// binary64 quotient shortest-round-trip instead of setprecision(17)
		// noise. NOTE: the original comment's claim that shortest-round-trip
		// "produces the same text as the Python fallback" assumed the
		// fallback uses `float.__truediv__`; the Python engine actually
		// divides Decimals at the 28-significant-digit context, which is why
		// the exact-decimal gate above is required for parity.
		if (op == "/") {
			FPValue v = FPValue::FromDecimal(result);
			v.source_text = normalizeDecimalMathSourceText(result);
			return {v};
		}
		return {FPValue::FromDecimal(result)};
	}

	return {};
}

FPCollection Evaluator::evalUnaryOp(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	if (node.op == "-" && !node.children.empty() &&
	    node.children[0]->type == NodeType::IntegerLiteral &&
	    node_value_get<int64_t>(node.children[0]->value) == 2147483648LL) {
		return {FPValue::FromInteger(-2147483647LL - 1LL)};
	}
	if (node.op == "-" && !node.children.empty() &&
	    node.children[0]->type == NodeType::LongLiteral &&
	    node.children[0]->value.string_val == "9223372036854775808L") {
		FPValue v = FPValue::FromInteger(LLONG_MIN);
		v.source_text = "-9223372036854775808.0";
		return {v};
	}
	auto operand = eval(*node.children[0], input, doc);
	if (operand.empty()) {
		return {};
	}
	if (operand.size() > 1) {
		throw FHIRPathSpecError("Unary " + node.op + " requires a single item input collection");
	}
	if (node.op == "-") {
		auto et = effectiveType(operand[0]);
		if (et == FPValue::Type::Integer) {
			int64_t value = 0;
			if (operand[0].type == FPValue::Type::Integer) {
				value = operand[0].int_val;
			} else if (operand[0].type == FPValue::Type::JsonVal && operand[0].json_val &&
			           yyjson_is_int(operand[0].json_val)) {
				value = yyjson_get_sint(operand[0].json_val);
			}
			if (value == LLONG_MIN) {
				// Unary negation of int64 min overflows into the Decimal
				// domain; 2^63 is exactly representable as binary64 and the
				// fallback renders it exactly (FP-18 dual-engine parity).
				FPValue v = FPValue::FromDecimal(9223372036854775808.0);
				v.source_text = "9223372036854775808.0";
				return {v};
			}
			return {FPValue::FromInteger(-value)};
		}
		if (et == FPValue::Type::Decimal) {
			double negated = -getNumericValue(operand[0]);
			// FP-01 SKEPTIC QA-005 (2026-08-16): Unary negation of a decimal
			// zero normalizes to positive zero. The official R4 test suite
			// requires `-0.0034.highBoundary(1)` -> `0.0` (the unary minus
			// applies to the already-zero boundary result), so authored
			// display text and the binary64 value both drop the negative
			// sign for zero; `-0.0 = 0.0` is unaffected either way.
			if (negated == 0.0) {
				negated = 0.0;
			}
			auto result = FPValue::FromDecimal(negated);
			if (operand[0].type == FPValue::Type::Decimal && !operand[0].source_text.empty()) {
				if (operand[0].source_text[0] == '-') {
					result.source_text = operand[0].source_text.substr(1);
				} else {
					result.source_text = "-" + operand[0].source_text;
				}
				if (negated == 0.0 && !result.source_text.empty() && result.source_text[0] == '-') {
					result.source_text = result.source_text.substr(1);
				}
			}
			return {result};
		}
		if (et == FPValue::Type::Quantity) {
			FPValue v;
			v.type = FPValue::Type::Quantity;
			v.quantity_value = -operand[0].quantity_value;
			v.quantity_unit = operand[0].quantity_unit;
			// FP-01 SKEPTIC QA-005 (2026-08-16): normalize negative zero for
			// Quantity values too, mirroring the Decimal branch above and
			// the Python fallback (`-Decimal('0.0')` is `0.0` there).
			if (v.quantity_value == 0.0) {
				v.quantity_value = 0.0;
			}
			// FP-18 SKEPTIC (2026-06-30): Propagate source_text for unary
			// negation of Quantity so downstream scalar arithmetic can
			// detect Decimal-authored values. Without this, `-2.5 'g' * 2`
			// loses the `.5` decimal-point signal and renders as `-5 'g'`
			// instead of `-5.0 'g'`. Mirrors the Decimal branch above.
			if (!operand[0].source_text.empty()) {
				if (operand[0].source_text[0] == '-') {
					v.source_text = operand[0].source_text.substr(1);
				} else {
					v.source_text = "-" + operand[0].source_text;
				}
				if (v.quantity_value == 0.0 && !v.source_text.empty() &&
				    v.source_text[0] == '-') {
					v.source_text = v.source_text.substr(1);
				}
			}
			return {v};
		}
		throw FHIRPathSpecError("Unary - applied to non-numeric type");
	}
	if (node.op == "+") {
		auto et = effectiveType(operand[0]);
		if (et != FPValue::Type::Integer && et != FPValue::Type::Decimal &&
		    et != FPValue::Type::Quantity) {
			throw FHIRPathSpecError("Unary + applied to non-numeric type");
		}
		return operand;
	}
	return {};
}

// --- Helpers ---

bool Evaluator::isTruthy(const FPCollection &collection) const {
	if (collection.empty()) {
		return false;
	}
	auto &val = collection[0];
	if (val.type == FPValue::Type::Boolean) {
		return val.bool_val;
	}
	if (val.type == FPValue::Type::JsonVal && val.json_val) {
		if (yyjson_is_bool(val.json_val)) {
			return yyjson_get_bool(val.json_val);
		}
		return true; // Non-null JSON value is truthy
	}
	return !collection.empty();
}

bool Evaluator::isCriteriaTrue(const FPCollection &collection, const std::string &function_name) const {
	if (collection.empty()) {
		return false;
	}
	if (collection.size() != 1) {
		throw FHIRPathSpecError(function_name + "() criteria must evaluate to a single Boolean value");
	}
	auto &val = collection[0];
	if (val.type == FPValue::Type::Boolean) {
		return val.bool_val;
	}
	if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_bool(val.json_val)) {
		return yyjson_get_bool(val.json_val);
	}
	throw FHIRPathSpecError(function_name + "() criteria must evaluate to a single Boolean value");
}

static std::string stripTrailingFixedZeros(std::string s) {
	std::size_t dot = s.find('.');
	if (dot != std::string::npos) {
		while (!s.empty() && s.back() == '0') s.pop_back();
		if (!s.empty() && s.back() == '.') s.pop_back();
	}
	if (s == "-0" || s.empty()) return "0";
	return s;
}

// FP-11 EXPLORER QA-001 (2026-08-17): shortest-round-trip decimal text of a
// double, mirroring Python's `str(float)` (David Gay shortest-round-trip).
// Same algorithm as normalizeDecimalMathSourceText's search loop.
static std::string shortestRoundTripText(double value) {
	if (std::isnan(value) || std::isinf(value)) return {};
	char buf[64];
	for (int prec = 1; prec <= 17; ++prec) {
		std::snprintf(buf, sizeof(buf), "%.*g", prec, value);
		if (std::strtod(buf, nullptr) == value) return buf;
	}
	std::snprintf(buf, sizeof(buf), "%.17g", value);
	return buf;
}

// FP-11 EXPLORER QA-001 (2026-08-17): expand a scientific-notation decimal
// text like "3.1622776601683796e-14" into plain fixed-point notation,
// mirroring the Python fallback's canonical rendering of computed Decimal
// results: `format(Decimal(str(value)), "f")`. Returns empty on parse
// failure so callers can fall back to the legacy path.
static std::string expandScientificToFixed(const std::string &sci) {
	if (sci.empty()) return {};
	size_t epos = sci.find_first_of("eE");
	if (epos == std::string::npos) return {};
	std::string mantissa = sci.substr(0, epos);
	std::string expstr = sci.substr(epos + 1);
	bool neg_value = false;
	if (!mantissa.empty() && (mantissa[0] == '-' || mantissa[0] == '+')) {
		neg_value = mantissa[0] == '-';
		mantissa.erase(0, 1);
	}
	bool neg_exp = false;
	if (!expstr.empty() && (expstr[0] == '-' || expstr[0] == '+')) {
		neg_exp = expstr[0] == '-';
		expstr.erase(0, 1);
	}
	long long exp10 = 0;
	for (char ch : expstr) {
		if (!std::isdigit(static_cast<unsigned char>(ch))) return {};
		exp10 = exp10 * 10 + (ch - '0');
		if (exp10 > 2000000LL) return {};
	}
	if (neg_exp) exp10 = -exp10;
	std::string digits;
	size_t int_len = 0;
	bool seen_dot = false;
	for (char ch : mantissa) {
		if (ch == '.') {
			if (seen_dot) return {};
			seen_dot = true;
		} else if (std::isdigit(static_cast<unsigned char>(ch))) {
			digits.push_back(ch);
			if (!seen_dot) int_len++;
		} else {
			return {};
		}
	}
	if (digits.empty()) return {};
	long long point = static_cast<long long>(int_len) + exp10;
	std::string out;
	if (point <= 0) {
		out = "0." + std::string(static_cast<size_t>(-point), '0') + digits;
	} else if (point >= static_cast<long long>(digits.size())) {
		out = digits + std::string(static_cast<size_t>(point - digits.size()), '0') + ".0";
	} else {
		out = digits.substr(0, static_cast<size_t>(point)) + "." +
		      digits.substr(static_cast<size_t>(point));
	}
	return neg_value ? "-" + out : out;
}

static std::string formatQuantityNumber(double value) {
	if (std::isnan(value) || std::isinf(value)) {
		std::ostringstream special;
		special << value;
		return special.str();
	}
	if (value == std::floor(value) && std::abs(value) < 1e15) {
		std::ostringstream integer;
		integer << static_cast<int64_t>(value);
		return integer.str();
	}
	std::ostringstream oss;
	oss << value;
	std::string s = oss.str();
	if (s.find('e') == std::string::npos && s.find('E') == std::string::npos) {
		return s;
	}
	std::ostringstream fixed;
	fixed << std::fixed << std::setprecision(15) << value;
	return stripTrailingFixedZeros(fixed.str());
}

static std::string formatDecimalNumber(double value, const std::string &source_text) {
	if (!source_text.empty() &&
	    source_text.find('e') == std::string::npos &&
	    source_text.find('E') == std::string::npos) {
		return source_text;
	}
	if (std::isnan(value) || std::isinf(value)) {
		std::ostringstream special;
		special << value;
		return special.str();
	}
	std::ostringstream oss;
	oss << std::setprecision(17) << value;
	std::string s = oss.str();
	if (s.find('e') == std::string::npos && s.find('E') == std::string::npos) {
		if (s.find('.') == std::string::npos) s += ".0";
		return s;
	}
	// FP-11 EXPLORER (2026-06-29): For very small subnormal values where
	// `setprecision(15) << std::fixed` collapses the value to "0.000000000000000",
	// return the source_text from normalizeDecimalMathSourceText (which is
	// already the shortest-round-trip rendering) instead. This matches
	// Python's `str(math.exp(-710)) == '4.47628622567513e-309'` rendering.
	// The check is: if the value is in subnormal range (< 1e-300, well below
	// the smallest normal double ~2.225e-308) and the fixed-point rendering
	// rounds to "0", preserve the source_text scientific form. We must NOT
	// trigger this for normal small values like 1e-6 where the Python
	// fallback uses fixed-point "0.000001".
	std::ostringstream fixed;
	fixed << std::fixed << std::setprecision(15) << value;
	s = stripTrailingFixedZeros(fixed.str());
	if (value != 0.0 && !std::isnan(value) && !std::isinf(value) &&
	    std::fabs(value) < 1e-300) {
		// Subnormal range — return the source_text if it round-trips, else
		// fall back to the 17-sig-digit scientific form.
		if (!source_text.empty()) {
			// FP-11 EXPLORER (2026-06-29): Use strtod instead of std::stod
			// because std::stod throws std::out_of_range for subnormal
			// values even when they're representable. strtod returns the
			// correct subnormal value without throwing.
			double parsed = std::strtod(source_text.c_str(), nullptr);
			if (parsed == value) {
				return source_text;
			}
		}
		std::ostringstream sci;
		sci << std::setprecision(17) << value;
		return sci.str();
	}
	// FP-11 EXPLORER QA-001 (2026-08-17): Non-subnormal scientific values —
	// expand the shortest-round-trip text into fixed notation, matching the
	// Python fallback's `format(Decimal(str(value)), "f")` canonical
	// rendering. The previous `std::fixed << std::setprecision(15)` path
	// truncated significant digits behind leading fractional zeros
	// (0.000000000000001.sqrt() rendered '0.000000031622777' vs the
	// fallback '0.00000003162277660168379'; 1e-27.sqrt() rendered
	// '0.000000000000032', a ~1% error; 1e-28.sqrt() collapsed to '0.0'),
	// and rendered large values as the exact binary64 expansion instead of
	// the fallback's shortest-round-trip expansion.
	{
		std::string expanded = expandScientificToFixed(shortestRoundTripText(value));
		if (!expanded.empty()) return expanded;
	}
	if (s.find('.') == std::string::npos) s += ".0";
	return s;
}

std::string Evaluator::toString(const FPValue &val) const {
	// FHIR4-117: an element synthesized from `_field` metadata has no value, so
	// it stringifies to the empty string (like the Python fallback) even though
	// its id/extension metadata is navigable.
	if (val.is_shadow_extension) {
		return "";
	}
	switch (val.type) {
	case FPValue::Type::String:
	case FPValue::Type::Date:
	case FPValue::Type::DateTime:
	case FPValue::Type::Time:
		return val.string_val;
	case FPValue::Type::Integer:
		return std::to_string(val.int_val);
	case FPValue::Type::Decimal: {
		// Use source_text for literal decimals to preserve exact input precision.
		// Otherwise use high-precision output (17 significant digits) to preserve
		// double precision for computed results, per CQL spec requirement of
		// at least 18 digits of precision for Decimal values.
		if (!val.source_text.empty()) return formatDecimalNumber(val.decimal_val, val.source_text);
		std::ostringstream oss;
		oss << std::setprecision(17) << val.decimal_val;
		std::string s = oss.str();
		// Ensure decimal always has a decimal point
		if (s.find('.') == std::string::npos && s.find('e') == std::string::npos && s.find('E') == std::string::npos) {
			s += ".0";
		}
		return s;
	}
	case FPValue::Type::Boolean:
		return val.bool_val ? "true" : "false";
	case FPValue::Type::Quantity: {
		std::string u = val.quantity_unit;
		static const char* keyword_units[] = {
			"year", "years", "month", "months", "week", "weeks", "day", "days",
			"hour", "hours", "minute", "minutes", "second", "seconds",
			"millisecond", "milliseconds", nullptr
		};
		bool is_keyword = false;
		for (int i = 0; keyword_units[i]; ++i) {
			if (u == keyword_units[i]) { is_keyword = true; break; }
		}
		// Format number: use source_text if available for precision-preserving output
		std::string num_str;
		if (!val.source_text.empty()) {
			num_str = val.source_text;
		} else {
			num_str = formatQuantityNumber(val.quantity_value);
		}
		if (is_keyword) {
			return num_str + " " + u;
		}
		return num_str + " '" + u + "'";
	}
	case FPValue::Type::Null:
		return "";
	case FPValue::Type::JsonVal:
		return jsonValToString(val.json_val);
	default:
		return "";
	}
}

double Evaluator::toNumber(const FPValue &val) const {
	switch (val.type) {
	case FPValue::Type::Integer:
		return static_cast<double>(val.int_val);
	case FPValue::Type::Decimal:
		return val.decimal_val;
	case FPValue::Type::Quantity:
		return val.quantity_value;
	case FPValue::Type::Boolean:
		return val.bool_val ? 1.0 : 0.0;
	case FPValue::Type::String:
		try {
			return std::stod(val.string_val);
		} catch (const std::exception &) {
			return 0.0;
		}
	case FPValue::Type::JsonVal:
		if (val.json_val) {
			if (yyjson_is_int(val.json_val)) {
				return static_cast<double>(yyjson_get_sint(val.json_val));
			}
			if (yyjson_is_real(val.json_val)) {
				return yyjson_get_real(val.json_val);
			}
			if (yyjson_is_num(val.json_val)) {
				return yyjson_get_num(val.json_val);
			}
			if (yyjson_is_bool(val.json_val)) {
				return yyjson_get_bool(val.json_val) ? 1.0 : 0.0;
			}
			if (yyjson_is_str(val.json_val)) {
				try {
					return std::stod(yyjson_get_str(val.json_val));
				} catch (const std::exception &) {
					return 0.0;
				}
			}
		}
		return 0.0;
	default:
		return 0.0;
	}
}

bool Evaluator::toBoolean(const FPValue &val) const {
	switch (val.type) {
	case FPValue::Type::Boolean:
		return val.bool_val;
	case FPValue::Type::Integer:
		// FHIRPath §6.4: only 0 and 1 convert to boolean
		if (val.int_val == 0) return false;
		if (val.int_val == 1) return true;
		throw FHIRPathSpecError("Cannot convert integer " + std::to_string(val.int_val) + " to boolean (only 0 and 1 are valid)");
	case FPValue::Type::String: {
		std::string lower;
		for (auto c : val.string_val) lower += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
		if (lower == "true" || lower == "t" || lower == "yes" || lower == "y" || lower == "1") {
			return true;
		}
		if (lower == "false" || lower == "f" || lower == "no" || lower == "n" || lower == "0") {
			return false;
		}
		throw FHIRPathSpecError("Cannot convert string '" + val.string_val + "' to boolean");
	}
	case FPValue::Type::JsonVal:
		if (val.json_val) {
			if (yyjson_is_bool(val.json_val)) {
				return yyjson_get_bool(val.json_val);
			}
			if (yyjson_is_str(val.json_val)) {
				std::string s = yyjson_get_str(val.json_val);
				std::string lower;
				for (auto c : s) lower += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
				if (lower == "true" || lower == "t" || lower == "yes" || lower == "y" || lower == "1") return true;
				if (lower == "false" || lower == "f" || lower == "no" || lower == "n" || lower == "0") return false;
				throw FHIRPathSpecError("Cannot convert string '" + s + "' to boolean");
			}
			if (yyjson_is_int(val.json_val)) {
				int64_t v = yyjson_get_sint(val.json_val);
				if (v == 0) return false;
				if (v == 1) return true;
				throw FHIRPathSpecError("Cannot convert integer to boolean (only 0 and 1 are valid)");
			}
		}
		throw FHIRPathSpecError("Cannot convert value to boolean");
	default:
		throw FHIRPathSpecError("Cannot convert value to boolean");
	}
}

std::string Evaluator::jsonValToString(yyjson_val *val) const {
	if (!val) {
		return "";
	}
	if (yyjson_is_str(val)) {
		return yyjsonStringToStd(val);
	}
	if (yyjson_is_int(val)) {
		return std::to_string(yyjson_get_sint(val));
	}
	if (yyjson_is_real(val)) {
		return formatDecimalNumber(yyjson_get_real(val), jsonNumberText(val));
	}
	if (yyjson_is_bool(val)) {
		return yyjson_get_bool(val) ? "true" : "false";
	}
	if (yyjson_is_null(val)) {
		return "";
	}
	// For objects and arrays, serialize to JSON string
	char *json = yyjson_val_write(val, 0, nullptr);
	if (json) {
		std::string result(json);
		free(json);
		return result;
	}
	return "";
}

FPCollection Evaluator::jsonValToCollection(yyjson_val *val) const {
	if (!val) {
		return {};
	}
	if (yyjson_is_arr(val)) {
		FPCollection result;
		size_t idx2, max2;
		yyjson_val *elem;
		yyjson_arr_foreach(val, idx2, max2, elem) {
			result.push_back(FPValue::FromJson(elem));
		}
		return result;
	}
	return {FPValue::FromJson(val)};
}

// --- Phase 3: convertsTo* functions ---

FPCollection Evaluator::fn_convertsToBoolean(const FPCollection &input) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	if (t == FPValue::Type::Boolean) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::Integer) {
		int64_t iv = (val.type == FPValue::Type::Integer) ? val.int_val :
		             static_cast<int64_t>(getNumericValue(val));
		return {FPValue::FromBoolean(iv == 0 || iv == 1)};
	}
	if (t == FPValue::Type::Decimal) {
		double dv = getNumericValue(val);
		return {FPValue::FromBoolean(dv == 0.0 || dv == 1.0)};
	}
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		// Convert to lowercase for comparison
		std::string lower;
		for (auto c : s) lower += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
		if (lower == "true" || lower == "false" || lower == "1" || lower == "0" ||
		    lower == "t" || lower == "f" || lower == "yes" || lower == "no" ||
		    lower == "y" || lower == "n" || lower == "1.0" || lower == "0.0") {
			return {FPValue::FromBoolean(true)};
		}
		return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToInteger(const FPCollection &input) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	// FHIRPath spec: Integer is 32-bit signed (-2^31 to 2^31-1)
	constexpr int64_t INT32_MIN_VAL = -2147483648LL;
	constexpr int64_t INT32_MAX_VAL = 2147483647LL;
	if (t == FPValue::Type::Integer) {
		int64_t iv = (val.type == FPValue::Type::Integer) ? val.int_val :
		             static_cast<int64_t>(getNumericValue(val));
		return {FPValue::FromBoolean(iv >= INT32_MIN_VAL && iv <= INT32_MAX_VAL)};
	}
	if (t == FPValue::Type::Boolean) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		if (!isFHIRPathIntegerString(s)) {
			return {FPValue::FromBoolean(false)};
		}
		try {
			size_t pos;
			long long result = std::stoll(s, &pos);
			if (pos == s.size() && result >= INT32_MIN_VAL && result <= INT32_MAX_VAL) {
				return {FPValue::FromBoolean(true)};
			}
		} catch (const std::exception &) {}
		return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToDecimal(const FPCollection &input) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	if (t == FPValue::Type::Decimal || t == FPValue::Type::Integer) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::Boolean) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		bool string_long = isFHIRPathLongDecimalString(s);
		if (!isFHIRPathDecimalString(s) && !string_long) return {FPValue::FromBoolean(false)};
		if (string_long) s = s.substr(0, s.size() - 1);
		try {
			size_t pos;
			double d = std::stod(s, &pos);
			if (pos == s.size() && !std::isnan(d) && !std::isinf(d)) return {FPValue::FromBoolean(true)};
		} catch (const std::exception &) {}
		return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToString(const FPCollection &input) {
	if (input.empty() || input.size() != 1) return {};
	// Everything can be converted to string
	auto t = effectiveType(input[0]);
	if (t == FPValue::Type::String || t == FPValue::Type::Boolean ||
	    t == FPValue::Type::Integer || t == FPValue::Type::Decimal ||
	    t == FPValue::Type::Date || t == FPValue::Type::DateTime ||
	    t == FPValue::Type::Time || t == FPValue::Type::Quantity) {
		return {FPValue::FromBoolean(true)};
	}
	FPValue quantity_value;
	if (fpValueAsQuantity(input[0], quantity_value)) {
		return {FPValue::FromBoolean(true)};
	}
	// JSON primitive values
	if (input[0].type == FPValue::Type::JsonVal && input[0].json_val) {
		if (yyjson_is_str(input[0].json_val) || yyjson_is_bool(input[0].json_val) ||
		    yyjson_is_num(input[0].json_val)) {
			return {FPValue::FromBoolean(true)};
		}
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToDate(const FPCollection &input, const std::string &format) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	if (t == FPValue::Type::Date) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::DateTime) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		if (!format.empty()) {
			std::string parsed;
			return {FPValue::FromBoolean(parseTemporalWithFormat(s, format, false, parsed))};
		}
		// v0.0.33 QA-D02-005 (§5.5.4): a String converts to a Date only in the
		// YYYY-MM-DD family; a DateTime-shaped String does not.
		return {FPValue::FromBoolean(isDateOnlyString(s))};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToDateTime(const FPCollection &input, const std::string &format) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	if (t == FPValue::Type::DateTime) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::Date) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		if (!format.empty()) {
			std::string parsed;
			return {FPValue::FromBoolean(parseTemporalWithFormat(s, format, true, parsed))};
		}
		if (s.size() >= 4 && std::isdigit(static_cast<unsigned char>(s[0]))) {
			DateTimeParts p = parseDateTimeParts(s);
			if (p.valid) return {FPValue::FromBoolean(true)};
		}
		return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToTime(const FPCollection &input) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	if (t == FPValue::Type::Time) return {FPValue::FromBoolean(true)};
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		if (s.size() >= 2 && (s[0] == 'T' || std::isdigit(static_cast<unsigned char>(s[0])))) {
			DateTimeParts p = parseTimeParts(s);
			if (!p.valid) return {FPValue::FromBoolean(false)};
			// Validate ranges
			if (p.hour < 0 || p.hour > 23) return {FPValue::FromBoolean(false)};
			if (p.precision >= 5 && p.minute > 59) return {FPValue::FromBoolean(false)};
			if (p.precision >= 6 && p.second > 59) return {FPValue::FromBoolean(false)};
			// Reject timezone suffixes. FHIRPath §5.5.9 format `hh:mm:ss.fff`
			// requires exactly 2 digits after each ':' separator. A dangling
			// ':' without the 2 trailing digits is malformed (e.g. '10:').
			size_t check_pos = (s[0] == 'T') ? 1 : 0;
			if (check_pos + 2 > s.size() ||
			    !std::isdigit(static_cast<unsigned char>(s[check_pos])) ||
			    !std::isdigit(static_cast<unsigned char>(s[check_pos + 1]))) return {FPValue::FromBoolean(false)};
			check_pos += 2; // HH
			if (check_pos < s.size() && s[check_pos] == ':') {
				check_pos++;
				if (check_pos + 2 > s.size() ||
				    !std::isdigit(static_cast<unsigned char>(s[check_pos])) ||
				    !std::isdigit(static_cast<unsigned char>(s[check_pos + 1]))) return {FPValue::FromBoolean(false)};
				check_pos += 2; // :MM
			}
			if (check_pos < s.size() && s[check_pos] == ':') {
				check_pos++;
				if (check_pos + 2 > s.size() ||
				    !std::isdigit(static_cast<unsigned char>(s[check_pos])) ||
				    !std::isdigit(static_cast<unsigned char>(s[check_pos + 1]))) return {FPValue::FromBoolean(false)};
				check_pos += 2; // :SS
			}
			if (check_pos < s.size() && s[check_pos] == '.') {
				check_pos++;
				bool has_frac = false;
				while (check_pos < s.size() && std::isdigit((unsigned char)s[check_pos])) { check_pos++; has_frac = true; }
				if (!has_frac) return {FPValue::FromBoolean(false)};
			} // .sss
			if (check_pos < s.size()) return {FPValue::FromBoolean(false)};
			return {FPValue::FromBoolean(true)};
		}
		return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_convertsToQuantity(const FPCollection &input, const std::string &to_unit) {
	if (input.empty() || input.size() != 1) return {};
	auto &val = input[0];
	auto t = effectiveType(val);
	if (isQuantityLike(val) || t == FPValue::Type::Quantity || t == FPValue::Type::Integer ||
	    t == FPValue::Type::Decimal || t == FPValue::Type::Boolean) {
		return {FPValue::FromBoolean(!fn_toQuantity(input, to_unit).empty())};
	}
	if (t == FPValue::Type::String) {
		return {FPValue::FromBoolean(!fn_toQuantity(input, to_unit).empty())};
	}
	return {FPValue::FromBoolean(false)};
}

// --- Phase 4: is()/as() type operations ---

FPCollection Evaluator::fn_isType(const FPCollection &input, const std::string &type_name, bool exact) {
	// Parse namespace from qualified type name (e.g., "FHIR.boolean", "System.Boolean")
	std::string ns, target;
	auto dot_pos = type_name.find('.');
	bool explicit_namespace = dot_pos != std::string::npos;
	if (dot_pos != std::string::npos) {
		ns = type_name.substr(0, dot_pos);
		target = type_name.substr(dot_pos + 1);
		if (target.size() >= 2 && target.front() == '`' && target.back() == '`') {
			target = target.substr(1, target.size() - 2);
		}
	} else {
		target = type_name;
		if (target.size() >= 2 && target.front() == '`' && target.back() == '`') {
			target = target.substr(1, target.size() - 2);
		}
		// Determine namespace for unqualified type names
		if (isDistinctSystemTypeName(target)) {
			ns = "System";
		} else if (!target.empty() && std::islower(static_cast<unsigned char>(target[0]))) {
			ns = "FHIR";
		} else if (isKnownFHIRType(target) || isKnownSystemType(target)) {
			ns = "FHIR";
		}
	}
	if (!isKnownTypeSpecifier(ns, target)) {
		throw FHIRPathSpecError("Unknown type: " + type_name);
	}
	if (input.empty()) {
		// FHIRPath §5.1 empty-collection propagation: any function whose
		// input is the empty collection returns the empty collection.
		// Previously this returned [false] for System/complex types, which
		// violated the rule and broke `is(Integer)` on empty input.
		return {};
	}
	if (input.size() > 1) {
		throw FHIRPathSpecError("is() requires a singleton input collection");
	}
	auto &val = input[0];

	if (target == "Any") {
		return {FPValue::FromBoolean(true)};
	}

	auto t = effectiveType(val);
	bool is_fhir = (val.type == FPValue::Type::JsonVal);

	// Check fhir_type from choice type resolution first
	if (!val.fhir_type.empty()) {
		if (ns == "FHIR" || !explicit_namespace) {
			// Case-insensitive compare (fhir_type is capitalized suffix like "Integer", target may be "integer")
			std::string ft_lower = val.fhir_type;
			std::string tg_lower = target;
			for (auto &c : ft_lower) c = std::tolower(static_cast<unsigned char>(c));
			for (auto &c : tg_lower) c = std::tolower(static_cast<unsigned char>(c));
			if (ft_lower == tg_lower) return {FPValue::FromBoolean(true)};
			if (!exact) {
				if (fhirTypeIsA(val.fhir_type, target) || fhirTypeIsA(ft_lower, tg_lower)) {
					return {FPValue::FromBoolean(true)};
				}
			}
		}
	}

	// System type checks — effectiveType resolves JSON primitives to their System type
	// FHIR-typed values (from JSON fields) should NOT match System types
	if (ns == "System") {
		if (is_fhir) return {FPValue::FromBoolean(false)};
		if (target == "Boolean") return {FPValue::FromBoolean(t == FPValue::Type::Boolean)};
		if (target == "Integer") return {FPValue::FromBoolean(t == FPValue::Type::Integer)};
		if (target == "Decimal") return {FPValue::FromBoolean(t == FPValue::Type::Decimal)};
		if (target == "String") return {FPValue::FromBoolean(t == FPValue::Type::String)};
		if (target == "Date") return {FPValue::FromBoolean(t == FPValue::Type::Date)};
		if (target == "DateTime") return {FPValue::FromBoolean(t == FPValue::Type::DateTime)};
		if (target == "Time") return {FPValue::FromBoolean(t == FPValue::Type::Time)};
		if (target == "Quantity") return {FPValue::FromBoolean(t == FPValue::Type::Quantity)};
		return {FPValue::FromBoolean(false)};
	}

	// FHIR type checks
	if (ns == "FHIR") {
			if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_obj(val.json_val)) {
				// v0.0.33 QA-D01-003: is()/as()/ofType() and type() share
				// inferredFHIRComplexType (model first, then structure), so
				// `x is T` and `x.type().name` can no longer disagree.
				std::string modeled = inferredFHIRComplexType(val.json_val, val.field_name);
				const char *inferred_type = modeled.empty() ? nullptr : modeled.c_str();
				if (inferred_type) {
					if (target == inferred_type) return {FPValue::FromBoolean(true)};
				if (!exact && fhirTypeIsA(inferred_type, target)) return {FPValue::FromBoolean(true)};
			}
		}
		// FHIR resource types - check resourceType
		if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_obj(val.json_val)) {
			yyjson_val *rt = yyjson_obj_get(val.json_val, "resourceType");
			if (rt && yyjson_is_str(rt)) {
				std::string actual_type = yyjson_get_str(rt);
				if (actual_type == target) return {FPValue::FromBoolean(true)};
				if (!exact && fhirTypeIsA(actual_type, target)) return {FPValue::FromBoolean(true)};
			}

			// FHIR complex types must rely on fhir_type metadata.
			// Heuristic structural detection has been removed to prevent schema coupling
			// and false positives on generic JSON objects.
		}
		// FHIR primitive types from JSON values
		if (is_fhir) {
			// FHIR R4: every primitive datatype (boolean, integer, decimal,
			// string, date, dateTime, time, code, id, uri, etc.) inherits from
			// Element. `<primitive> is Element` must return true.
			// See https://hl7.org/fhir/R4/datatypes.html and FHIRPath §6.3.1.
			// v0.0.33 round 2: `as`/`ofType` reach here with exact=false for the
			// datatype specifier `Element` (QA-D01-003), so `id as Element` is
			// the value on both engines; only a primitive specifier stays exact.
			// Scope: only fire when the effective type is a System primitive
			// (Boolean/Integer/Decimal/String/Date/DateTime/Time). Resource
			// objects (JsonVal with resourceType) inherit from DomainResource
			// → Resource, NOT from Element, so `Patient is Element` must
			// remain false.
			// (FP-20 HISTORIAN iter 1, 2026-06-30, QA-001 §11 Type Safety.)
			if (!exact && target == "Element" &&
			    (t == FPValue::Type::Boolean || t == FPValue::Type::Integer ||
			     t == FPValue::Type::Decimal || t == FPValue::Type::String ||
			     t == FPValue::Type::Date || t == FPValue::Type::DateTime ||
			     t == FPValue::Type::Time)) {
				return {FPValue::FromBoolean(true)};
			}
			if (target == "boolean") return {FPValue::FromBoolean(t == FPValue::Type::Boolean)};
			if (target == "integer" || target == "positiveInt" || target == "unsignedInt")
				return {FPValue::FromBoolean(t == FPValue::Type::Integer)};
			if (target == "decimal") return {FPValue::FromBoolean(t == FPValue::Type::Decimal)};
			// FHIR string type hierarchy
			if (t == FPValue::Type::String) {
				const char *actual_type = fhirFieldType(val.field_name);
				if (target == "string") {
					if (exact) {
						// Exact (as/ofType): only match if the actual field type IS string.
						// Subtypes like code, id, uri should NOT match.
						if (actual_type && std::string(actual_type) == "string") return {FPValue::FromBoolean(true)};
						// Choice-type resolution may set fhir_type even when field metadata is absent.
						// Lowercase before comparing so canonical "String" suffix from infer_fhir_type matches.
						if (!val.fhir_type.empty()) {
							std::string fhir_type = val.fhir_type;
							for (auto &c : fhir_type) c = std::tolower(static_cast<unsigned char>(c));
							return {FPValue::FromBoolean(fhir_type == "string")};
						}
						if (!actual_type) return {FPValue::FromBoolean(true)}; // No field info, assume string
						return {FPValue::FromBoolean(false)};
					}
					// Non-exact (is()): string is the parent type for the FHIR R4
					// string-subtype family ONLY (id, code, uri, url, canonical,
					// oid, uuid, markdown). Other JSON-string-encoded primitives
					// (date, dateTime, instant, time, base64Binary) are sibling
					// primitives under Element per FHIR R4 — they are NOT subtypes
					// of string. See FP-15 HISTORIAN iteration 1 (2026-06-29) QA-001
					// and https://hl7.org/fhir/R4/datatypes.html.
					if (actual_type) {
						// Field metadata available — match if the field type IS
						// string or is one of its declared subtypes (already in
						// the fhirTypeIsA table at line 1051-1061).
						return {FPValue::FromBoolean(
							std::string(actual_type) == "string" ||
							fhirTypeIsA(actual_type, "string"))};
					}
					if (!val.fhir_type.empty()) {
						std::string fhir_type = val.fhir_type;
						for (auto &c : fhir_type) c = std::tolower(static_cast<unsigned char>(c));
						return {FPValue::FromBoolean(
							fhir_type == "string" || fhirTypeIsA(fhir_type, "string"))};
					}
					// No field info: assume string (preserves legacy behavior for
					// synthetic test inputs without FHIR metadata).
					return {FPValue::FromBoolean(true)};
				}
				// Specific subtype checks: code, id, uri, url, etc.
				// FP-20 HISTORIAN QA-001 (2026-08-18): for non-exact `is`, honor the
				// R4 uri-family subtype chain (canonical/url/uuid/oid -> uri, pinned
				// by official fixture testTypeA4 `valueUuid is FHIR.uri` // true) via
				// fhirTypeIsA. Exact (`as`/`ofType`) stays exact-only per the FP-15
				// fixture pin (testFHIRPathAsFunction11).
				if (target == "code" || target == "id" || target == "uri" || target == "url" ||
				    target == "canonical" || target == "uuid" || target == "oid" ||
				    target == "markdown" || target == "xhtml") {
					if (actual_type) {
						if (target == actual_type) return {FPValue::FromBoolean(true)};
						if (!exact && fhirTypeIsA(actual_type, target))
							return {FPValue::FromBoolean(true)};
					}
					return {FPValue::FromBoolean(false)};
				}
			}
			if (target == "date") {
				if (t == FPValue::Type::Date) return {FPValue::FromBoolean(true)};
				// FHIR date fields arrive as JSON strings — check field metadata
				if (t == FPValue::Type::String) {
					const char *actual_type = fhirFieldType(val.field_name);
					if (actual_type && std::string(actual_type) == "date") return {FPValue::FromBoolean(true)};
				}
				// FP-02 EXPLORER QA-002 (2026-08-16): lexical shape sniffing
				// removed. `is` operates on the operand's TYPE (§6.3.1), not
				// its lexical content: guessing "looks like a date" made
				// model-unknown string fields match `is date`/`is FHIR.date`
				// while type().name said 'string' (self-contradiction) and
				// the Python fallback (metadata-driven typing) said false.
				// Parity contract: unknown fields are FHIR.string.
				return {FPValue::FromBoolean(false)};
			}
			if (target == "dateTime" || target == "instant") {
				if (t == FPValue::Type::DateTime) return {FPValue::FromBoolean(true)};
				// FHIR dateTime fields arrive as JSON strings — check field metadata
				if (t == FPValue::Type::String) {
					const char *actual_type = fhirFieldType(val.field_name);
					// FP-02 EXPLORER QA-002 (2026-08-16): instant and
					// dateTime are SIBLING FHIR R4 primitives — match them
					// exactly per fhirFieldType instead of lumping them, so
					// `Observation.issued is dateTime` is false while
					// `issued is instant` is true (mirrors the Python
					// fallback's metadata typing).
					if (actual_type && std::string(actual_type) == target)
						return {FPValue::FromBoolean(true)};
				}
				return {FPValue::FromBoolean(false)};
			}
			if (target == "time") return {FPValue::FromBoolean(t == FPValue::Type::Time)};
		}
		// System literals that map to FHIR types
		if (!is_fhir) {
			// A literal Quantity (e.g., `5 'mg'`) is System.Quantity. The base
			// `Quantity` type matches, but FHIR profiles on Quantity such as
			// Age, Distance, Duration, Count, Money, and SimpleQuantity do NOT
			// — those require specific UCUM unit categories per FHIR R4
			// (FP-15 SKEPTIC QA-001 §6.3.1/§4.1.8). `5 'mg'` is mass, not an
			// Age or Duration.
			// FP-15 SKEPTIC QA-002 (2026-08-18): only the UNQUALIFIED
			// `Quantity` specifier matches a literal (System.Quantity)
			// Quantity (shared engine convention, parity-tested). An
			// explicitly FHIR-qualified `FHIR.Quantity` must NOT match a
			// System.Quantity literal: FHIR.* and System.* namespaces are
			// distinct for is() per fixtures testType12/testType14 and
			// §6.3.1, mirroring the Python fallback.
			if (target == "Quantity" && !explicit_namespace) {
				return {FPValue::FromBoolean(t == FPValue::Type::Quantity)};
			}
		}
		return {FPValue::FromBoolean(false)};
	}

	return {FPValue::FromBoolean(false)};
}

FPCollection Evaluator::fn_asType(const FPCollection &input, const std::string &type_name) {
	std::string ns, target;
	auto dot_pos = type_name.find('.');
	if (dot_pos != std::string::npos) {
		ns = type_name.substr(0, dot_pos);
		target = type_name.substr(dot_pos + 1);
		if (target.size() >= 2 && target.front() == '`' && target.back() == '`') {
			target = target.substr(1, target.size() - 2);
		}
	} else {
		target = type_name;
		if (target.size() >= 2 && target.front() == '`' && target.back() == '`') {
			target = target.substr(1, target.size() - 2);
		}
		if (isDistinctSystemTypeName(target)) {
			ns = "System";
		} else if (!target.empty() && std::islower(static_cast<unsigned char>(target[0]))) {
			ns = "FHIR";
		} else if (isKnownFHIRType(target) || isKnownSystemType(target)) {
			ns = "FHIR";
		}
	}
	if (!isKnownTypeSpecifier(ns, target)) {
		throw FHIRPathSpecError("Unknown type: " + type_name);
	}
	if (input.empty()) return {};
	if (input.size() > 1) {
		throw FHIRPathSpecError("as() requires a singleton input collection");
	}

	// v0.0.33 round 2 (QA-D01-003): the exactness is a property of the
	// SPECIFIER, as for ofType() and the Python engine (`types.py::as_fn`):
	// a primitive specifier (string, code, id, …) matches exactly, a datatype
	// specifier is the §5.2.4/§6.3.1 subclass test — R4 primitives derive
	// from Element, so `id as Element` is `id` (it used to be empty although
	// `id is Element` was already true). A System literal keeps the exact rule
	// (`'x' as Element` stays empty, as native `is` does for literals).
	bool exact;
	if (input[0].type != FPValue::Type::JsonVal) {
		exact = true;
	} else {
		exact = (ns == "System" || isFHIRPrimitiveTypeName(target));
	}

	auto is_result = fn_isType(input, type_name, exact);
	if (!is_result.empty() && is_result[0].type == FPValue::Type::Boolean && is_result[0].bool_val) {
		return input;
	}
	return {};
}

// --- Phase 5: split() ---

FPCollection Evaluator::fn_split(const FPCollection &input, const FPCollection &delimiter) {
	if (input.empty() || delimiter.empty()) return {};
	std::string s = toString(input[0]);
	std::string delim = toString(delimiter[0]);
	FPCollection result;
	if (delim.empty()) {
		// Split into individual characters
		for (size_t i = 0; i < s.size(); i++) {
			result.push_back(FPValue::FromString(std::string(1, s[i])));
		}
		return result;
	}
	size_t pos = 0;
	while (true) {
		size_t found = s.find(delim, pos);
		if (found == std::string::npos) {
			result.push_back(FPValue::FromString(s.substr(pos)));
			break;
		}
		result.push_back(FPValue::FromString(s.substr(pos, found - pos)));
		pos = found + delim.size();
	}
	return result;
}

// v0.0.33 QA-D01-001/002: one implementation for `join()` and `join(sep)`.
// N1 §join: the input is a collection of Strings (anything else signals an
// error, it is NOT coerced), an empty input gives an empty result (official
// pin testJoinEmpty) and no separator means direct concatenation.
FPCollection Evaluator::fn_join(const FPCollection &input, const std::string *separator) {
	if (input.empty()) return {};
	std::string result;
	for (size_t i = 0; i < input.size(); i++) {
		const auto &item = input[i];
		if (effectiveType(item) != FPValue::Type::String) {
			throw FHIRPathSpecError("join() requires a collection of strings");
		}
		if (i > 0 && separator) result += *separator;
		result += toString(item);
	}
	return {FPValue::FromString(result)};
}

// --- Phase 5: toTime() ---

FPCollection Evaluator::fn_toTime(const FPCollection &input) {
	if (input.empty()) return {};
	auto &val = input[0];
	if (val.type == FPValue::Type::Time) return {val};
	auto t = effectiveType(val);
	// Only strings (and time, already handled) can be converted to time.
	// Integers, decimals, booleans, objects, arrays are not valid inputs.
	if (t != FPValue::Type::String) return {};
	std::string s = toString(val);
	// Validate the time string using parseTimeParts.
	// parseTimeParts accepts HH, HH:MM, HH:MM:SS, HH:MM:SS.sss with optional T prefix.
	// Reject timezone suffixes (FHIRPath time type does not include timezone).
	DateTimeParts p = parseTimeParts(s);
	if (!p.valid) return {};
	// Validate hour/minute/second ranges (parseTimeParts parses but doesn't validate ranges)
	if (p.hour < 0 || p.hour > 23) return {};
	if (p.precision >= 5 && (p.minute < 0 || p.minute > 59)) return {};
	if (p.precision >= 6 && (p.second < 0 || p.second > 59)) return {};
	// Reject timezone suffixes: if the string has '+' or 'Z' after the time part, reject
	size_t check_pos = (s[0] == 'T') ? 1 : 0;
	// Skip past HH:MM:SS.sss. FHIRPath §5.5.9 format `hh:mm:ss.fff` requires
	// exactly 2 digits after each ':' separator. A dangling ':' without the
	// 2 trailing digits is malformed and must be rejected (e.g. '10:', '10:30:').
	if (check_pos + 2 > s.size() ||
	    !std::isdigit((unsigned char)s[check_pos]) ||
	    !std::isdigit((unsigned char)s[check_pos + 1])) return {};
	check_pos += 2; // HH
	if (check_pos < s.size() && s[check_pos] == ':') {
		check_pos++;
		if (check_pos + 2 > s.size() ||
		    !std::isdigit((unsigned char)s[check_pos]) ||
		    !std::isdigit((unsigned char)s[check_pos + 1])) return {};
		check_pos += 2; // :MM
	}
	if (check_pos < s.size() && s[check_pos] == ':') {
		check_pos++;
		if (check_pos + 2 > s.size() ||
		    !std::isdigit((unsigned char)s[check_pos]) ||
		    !std::isdigit((unsigned char)s[check_pos + 1])) return {};
		check_pos += 2; // :SS
	}
	if (check_pos < s.size() && s[check_pos] == '.') {
		check_pos++;
		bool has_frac = false;
		while (check_pos < s.size() && std::isdigit((unsigned char)s[check_pos])) { check_pos++; has_frac = true; }
		if (!has_frac) return {}; // dangling '.' with no digits
	} // .sss
	// If there's anything left (timezone), reject
	if (check_pos < s.size()) return {};
	FPValue v;
	v.type = FPValue::Type::Time;
	v.string_val = normalizeTimeLiteralString(s);
	return {v};
}

// --- Phase 6: Boundary functions ---

static int countDecimalPlaces(const FPValue &val) {
	// Use source_text if available (preserves trailing zeros like "12.500")
	std::string s = val.source_text.empty() ? "" : val.source_text;
	if (s.empty()) {
		// Fall back to toString
		if (val.type == FPValue::Type::Decimal) {
			std::ostringstream oss;
			oss << val.decimal_val;
			s = oss.str();
		} else if (val.type == FPValue::Type::Integer) {
			return 0;
		}
	}
	auto dot = s.find('.');
	if (dot == std::string::npos) return 0;
	return static_cast<int>(s.size() - dot - 1);
}

static int countDigits(const std::string &s) {
	int count = 0;
	for (size_t i = 0; i < s.size(); i++) {
		if (s[i] >= '0' && s[i] <= '9') count++;
	}
	return count;
}

// v0.0.24 it4 (SKEPTIC): exact string-arithmetic decimal boundaries,
// mirroring the Python Decimal authority (invocations/datetime.py).
// Unified half-unit rule (it2): half = 0.5 * 10^Decimal-exponent, where
// the exponent is mantissa-fraction-length minus e-notation exponent and
// mantissa trailing zeros are PRESERVED ("12.500" -> 0.0005, "9.5e2" -> 5).
// The previous double floor/ceil produced last-digit noise
// (-2.5e-3.lowBoundary(8) -> -0.00255001) and the near-zero early return
// skipped precision padding (highBoundary(2) -> "0.0" not "0.00").
static bool _pj_parse_decimal_text(std::string text, bool &negative,
                                   std::string &digits, int &e10) {
	negative = false;
	if (!text.empty() && (text[0] == '+' || text[0] == '-')) {
		negative = text[0] == '-';
		text = text.substr(1);
	}
	size_t exp_pos = text.find_first_of("eE");
	int exp = 0;
	if (exp_pos != std::string::npos) {
		try {
			exp = std::stoi(text.substr(exp_pos + 1));
		} catch (const std::exception &) {
			return false;
		}
		text = text.substr(0, exp_pos);
	}
	size_t dot = text.find('.');
	std::string int_part = dot == std::string::npos ? text : text.substr(0, dot);
	std::string frac_part = dot == std::string::npos ? std::string() : text.substr(dot + 1);
	digits = int_part + frac_part;
	// strip leading zeros (keep at least one digit)
	size_t fnz = digits.find_first_not_of('0');
	digits = fnz == std::string::npos ? "0" : digits.substr(fnz);
	// Decimal-as_tuple exponent: e-notation exponent minus mantissa
	// fraction length ("9.5e2" -> 2-1 = +1; "-2.5e-3" -> -3-1 = -4;
	// "12.500" -> 0-3 = -3).
	e10 = exp - static_cast<int>(frac_part.size());
	return !digits.empty() &&
	       digits.find_first_not_of("0123456789") == std::string::npos;
}

static bool _pj_str_add1(std::string &d) { // decimal digit string += 1
	int carry = 1;
	for (int i = static_cast<int>(d.size()) - 1; i >= 0 && carry; --i) {
		if (d[static_cast<size_t>(i)] == '9') {
			d[static_cast<size_t>(i)] = '0';
		} else {
			d[static_cast<size_t>(i)]++;
			carry = 0;
		}
	}
	if (carry) d.insert(d.begin(), '1');
	return true;
}

static void _pj_str_add_small(std::string &d, const std::string &small) {
	// d += small (non-negative decimal strings)
	int carry = 0;
	int sj = static_cast<int>(small.size()) - 1;
	for (int i = static_cast<int>(d.size()) - 1; i >= 0 || carry || sj >= 0; --i) {
		int a = i >= 0 ? d[static_cast<size_t>(i)] - '0' : 0;
		int b = sj >= 0 ? small[static_cast<size_t>(sj--)] - '0' : 0;
		int v = a + b + carry;
		carry = v / 10;
		v %= 10;
		if (i >= 0) d[static_cast<size_t>(i)] = static_cast<char>('0' + v);
		else d.insert(d.begin(), static_cast<char>('0' + v));
	}
	size_t fnz = d.find_first_not_of('0');
	d = fnz == std::string::npos ? "0" : d.substr(fnz);
}

static bool _pj_str_sub_small(std::string &d, const std::string &small) {
	// d -= small (both non-negative decimal strings, d >= small)
	int borrow = 0;
	int sj = static_cast<int>(small.size()) - 1;
	for (int i = static_cast<int>(d.size()) - 1; i >= 0; --i) {
		int a = d[static_cast<size_t>(i)] - '0';
		int b = sj >= 0 ? small[static_cast<size_t>(sj--)] - '0' : 0;
		int v = a - b - borrow;
		if (v < 0) { v += 10; borrow = 1; } else { borrow = 0; }
		d[static_cast<size_t>(i)] = static_cast<char>('0' + v);
	}
	size_t fnz = d.find_first_not_of('0');
	d = fnz == std::string::npos ? "0" : d.substr(fnz);
	return true;
}

static int _pj_str_cmp(const std::string &a, const std::string &b) {
	// compare non-negative decimal strings numerically
	std::string x = a, y = b;
	size_t fx = x.find_first_not_of('0'); x = fx == std::string::npos ? "0" : x.substr(fx);
	size_t fy = y.find_first_not_of('0'); y = fy == std::string::npos ? "0" : y.substr(fy);
	if (x.size() != y.size()) return x.size() < y.size() ? -1 : 1;
	return x < y ? -1 : (x > y ? 1 : 0);
}

static std::string _pj_format_at_scale(const std::string &q_magnitude, bool q_negative, int P) {
	// render |q| (integer string) at scale P with sign; keeps P fractional
	// digits; negative zero is rendered signed only when magnitude is zero
	// AND q_negative is set by the caller (near-zero spelling "-0.00").
	std::string mag = q_magnitude;
	size_t fnz = mag.find_first_not_of('0');
	mag = fnz == std::string::npos ? "0" : mag.substr(fnz);
	bool zero = (mag == "0");
	std::string int_part, frac_part;
	if (P <= 0) {
		int_part = mag;
		frac_part = "";
	} else {
		if (static_cast<int>(mag.size()) <= P) {
			int_part = "0";
			frac_part = std::string(static_cast<size_t>(P) - mag.size(), '0') + mag;
		} else {
			int_part = mag.substr(0, mag.size() - static_cast<size_t>(P));
			frac_part = mag.substr(mag.size() - static_cast<size_t>(P));
		}
	}
	std::string out = P > 0 ? int_part + "." + frac_part : int_part;
	if (q_negative && !zero) {
		out.insert(out.begin(), '-');
	}
	return out;
}

static FPCollection decimalBoundary(const FPValue &val, const FPCollection *precision_arg, bool is_high,
                                   const std::string *authored_text = nullptr) {
	int out_prec = 8;
	if (precision_arg && !precision_arg->empty()) {
		out_prec = static_cast<int>((*precision_arg)[0].type == FPValue::Type::Integer ?
		    (*precision_arg)[0].int_val : static_cast<int64_t>((*precision_arg)[0].decimal_val));
	}
	if (out_prec < 0 || out_prec > 28) return {};

	// Preferred: exact text path (source text, incl. e-notation spellings).
	// Navigation stamps a JSON number's source_text with yyjson's re-rendered
	// text ("950.0" for `9.5e2`), so for a JSON number the AUTHORED spelling
	// must win when the host supplied the document text (FHIR4-58).
	std::string text = val.source_text;
	bool parsed_ok = false, negative = false;
	std::string digits;
	int e10 = 0;
	if (val.type == FPValue::Type::JsonVal && val.json_val && authored_text &&
	    !authored_text->empty()) {
		// FHIR4-58: a Decimal's precision is its authored digit count, mantissa
		// exponent included (`9.5e2` has one mantissa fraction digit => boundary
		// half-unit 5, official fixtures parameters-example-decimals), and
		// yyjson discards that spelling on parse. See
		// Evaluator::authoredNumberText.
		parsed_ok = _pj_parse_decimal_text(*authored_text, negative, digits, e10);
	} else if (!text.empty()) {
		parsed_ok = _pj_parse_decimal_text(text, negative, digits, e10);
	} else if (val.type == FPValue::Type::Integer) {
		digits = std::to_string(val.int_val);
		negative = val.int_val < 0;
		if (negative) digits.erase(0, 1);
		e10 = 0;
		parsed_ok = true;
	} else if (val.type == FPValue::Type::JsonVal && val.json_val && yyjson_is_int(val.json_val)) {
		long long iv = yyjson_get_sint(val.json_val);
		digits = std::to_string(llabs(iv));
		negative = iv < 0;
		e10 = 0;
		parsed_ok = true;
	}
	if (parsed_ok) {
		// boundary = B * 10^(e10-1) where B = coeff*10 +/- 5 exactly:
		//   high, value >= 0 :  B =  coeff*10 + 5   (positive)
		//   high, value < 0  :  B = -(coeff*10 - 5) (negative; coeff==0 -> +5)
		//   low,  value >= 0 :  B =  coeff*10 - 5   (positive; coeff==0 -> -5)
		//   low,  value < 0  :  B = -(coeff*10 + 5) (negative)
		int S = e10 - 1; // scale of B
		bool b_negative;
		std::string b_mag = digits + "0"; // coeff * 10 (>= 10 when coeff >= 1)
		if (is_high && !negative) {
			_pj_str_add_small(b_mag, std::string("5"));
			b_negative = false;
		} else if (is_high && negative) {
			if (digits == "0") { b_mag = "5"; b_negative = false; }
			else { _pj_str_sub_small(b_mag, std::string("5")); b_negative = true; }
		} else if (!is_high && !negative) {
			if (digits == "0") { b_mag = "5"; b_negative = true; }
			else { _pj_str_sub_small(b_mag, std::string("5")); b_negative = false; }
		} else { // low, negative
			_pj_str_add_small(b_mag, std::string("5"));
			b_negative = true;
		}
		// near-zero: |boundary| <= 0.5 * 10^-P  <=>  |B| <= 5 * 10^(-P-1-S)
		int t = -out_prec - 1 - S;
		bool near_zero = false;
		if (_pj_str_cmp(b_mag, "0") == 0) {
			near_zero = true;
		} else if (t >= 0) {
			std::string threshold = "5" + std::string(static_cast<size_t>(t), '0');
			near_zero = _pj_str_cmp(b_mag, threshold) <= 0;
		} else {
			// threshold fractional (< 5): only exact zero qualifies (handled)
			near_zero = false;
		}
		if (near_zero) {
			// fb doctrine: high -> 0.00 (either side); low from below -> -0.00
			std::string out;
			if (!is_high && b_negative) {
				out = out_prec > 0 ? "-0." + std::string(static_cast<size_t>(out_prec), '0')
				                   : std::string("0");
			} else {
				out = out_prec > 0 ? "0." + std::string(static_cast<size_t>(out_prec), '0')
				                   : std::string("0");
			}
			FPValue rv = FPValue::FromDecimal(std::strtod(out.c_str(), nullptr));
			rv.source_text = out;
			return {rv};
		}
		// q at scale P: q = B * 10^(S+P)
		int k = S + out_prec;
		std::string q_mag = b_mag;
		bool q_negative = b_negative;
		if (k >= 0) {
			q_mag += std::string(static_cast<size_t>(k), '0');
		} else {
			int shift = -k;
			if (static_cast<int>(q_mag.size()) > shift) {
				std::string rem = q_mag.substr(q_mag.size() - static_cast<size_t>(shift));
				q_mag = q_mag.substr(0, q_mag.size() - static_cast<size_t>(shift));
				bool has_rem = rem.find_first_not_of('0') != std::string::npos;
				if (has_rem) {
					if (is_high && !q_negative) _pj_str_add1(q_mag);        // ceil toward +inf
					if (!is_high && q_negative) _pj_str_add1(q_mag);        // floor toward -inf
				}
			} else {
				// everything shifts out; boundary magnitude < 10^-P
				bool has_rem = q_mag.find_first_not_of('0') != std::string::npos;
				q_mag = "0";
				if (has_rem) {
					if (is_high && !q_negative) q_mag = "1";
					if (!is_high && q_negative) { q_mag = "1"; }
					// otherwise rounds to signed zero -> near-zero handled above
				}
			}
		}
		std::string out = _pj_format_at_scale(q_mag, q_negative, out_prec);
		FPValue rv = FPValue::FromDecimal(std::strtod(out.c_str(), nullptr));
		rv.source_text = out;
		return {rv};
	}

	// Fallback (no usable text): legacy double path, unchanged.
	double d;
	if (val.type == FPValue::Type::Integer) {
		d = static_cast<double>(val.int_val);
	} else if (val.type == FPValue::Type::Decimal) {
		d = val.decimal_val;
	} else {
		d = getNumericValue(val);
	}
	int decimal_places = countDecimalPlaces(val);
	double half_unit = 0.5 * std::pow(10.0, -decimal_places);
	double boundary = is_high ? (d + half_unit) : (d - half_unit);
	double out_half = 0.5 * std::pow(10.0, -(out_prec > 0 ? out_prec : 0));
	if (std::abs(boundary) <= out_half) {
		FPValue rv = FPValue::FromDecimal(is_high ? 0.0 : (!is_high && boundary < 0 ? -0.0 : 0.0));
		if (out_prec > 0) {
			std::ostringstream pad_oss;
			pad_oss << std::fixed << std::setprecision(out_prec) << 0.0;
			rv.source_text = pad_oss.str();
		}
		return {rv};
	}
	double factor = std::pow(10.0, out_prec);
	double result = is_high ? (std::ceil(boundary * factor) / factor)
	                        : (std::floor(boundary * factor) / factor);
	FPValue rv = FPValue::FromDecimal(result);
	if (out_prec > 0) {
		std::ostringstream pad_oss;
		pad_oss << std::fixed << std::setprecision(out_prec) << result;
		rv.source_text = pad_oss.str();
	}
	return {rv};
}

static std::string formatDateTimeBoundary(const DateTimeParts &p, int digit_prec, bool is_high,
                                           const std::string &orig_tz, bool is_time,
                                           bool explicit_precision = true) {
	std::ostringstream oss;
	// Time values render without the 'T' on both engines (`@T10:30` -> `10:30`);
	// the boundary keeps that shape.

	if (!is_time) {
		oss << std::setfill('0') << std::setw(4) << p.year;
		if (digit_prec <= 4) return oss.str();
		oss << "-" << std::setfill('0') << std::setw(2)
		    << ((p.precision >= 2) ? p.month : (is_high ? 12 : 1));
		if (digit_prec <= 6) return oss.str();
		int use_month = (p.precision >= 2) ? p.month : (is_high ? 12 : 1);
		int days_in_month[] = {31,28,31,30,31,30,31,31,30,31,30,31};
		bool leap = (p.year % 4 == 0 && (p.year % 100 != 0 || p.year % 400 == 0));
		if (leap) days_in_month[1] = 29;
		int max_day = (use_month >= 1 && use_month <= 12) ? days_in_month[use_month - 1] : 31;
		oss << "-" << std::setfill('0') << std::setw(2)
		    << ((p.precision >= 3) ? p.day : (is_high ? max_day : 1));
		if (digit_prec <= 8) return oss.str();
		oss << "T";
	}

	oss << std::setfill('0') << std::setw(2)
	    << ((p.precision >= 4) ? p.hour : (is_high ? (is_time ? p.hour : 23) : 0));
	if (digit_prec <= (is_time ? 2 : 10)) return oss.str();
	// FHIR4-58: `@2014-01-01T08` is not legal FHIR (a dateTime with an hour has
	// minutes), so the reference implementation reads it as 08:00 and an
	// explicit-precision boundary fills only the components BELOW the authored
	// precision: highBoundary(17) of T08 is 08:00:59.999, not 08:59:59.999
	// (official fixtures HighBoundaryDateTimeMillisecond1/3). A value with NO
	// time at all keeps the whole-day fill (23:59:59.999), and the
	// default-precision form keeps the shared fill template both engines have
	// always produced.
	oss << ":" << std::setfill('0') << std::setw(2)
	    << ((p.precision >= 5) ? p.minute
	        : (is_time ? (is_high ? 59 : 0)
	                   : ((explicit_precision && p.precision >= 4) ? 0 : (is_high ? 59 : 0))));
	if (digit_prec <= (is_time ? 4 : 12)) return oss.str();
	// v0.0.24 it6 (EXPLORER): for Time inputs, preserve components at the
	// input's precision and fill only components below it (§G-5 doctrine,
	// mirroring the Python fallback _time_boundary): highBoundary(12:34:00)
	// = 12:34:00.999; highBoundary(12:34:00.5) = 12:34:00.5 (authored
	// fraction preserved verbatim). DateTime keeps the historical shared
	// fill-from-template behavior (both engines agree; fixture-unpinned).
	oss << ":" << std::setfill('0') << std::setw(2)
	    << ((is_time && p.precision >= 6) ? p.second : (is_high ? 59 : 0));
	if (digit_prec <= (is_time ? 6 : 14)) return oss.str();
	if (is_time && p.precision >= 7 && !p.frac_digits.empty()) {
		oss << "." << p.frac_digits;
	} else {
		oss << "." << std::setfill('0') << std::setw(3)
		    << (is_high ? 999 : 0);
	}

	// Add timezone for high precision
	if (!is_time) {
		if (!orig_tz.empty()) {
			oss << orig_tz;
		} else {
			// For unknown timezone: high gets min offset (-12:00), low gets max offset (+14:00)
			oss << (is_high ? "-12:00" : "+14:00");
		}
	}
	return oss.str();
}

// FHIR4-58: authored (raw JSON) spelling of a number node.
//
// yyjson keeps only the parsed double, so `9.5e2` and `950.0` are
// indistinguishable after yyjson_read — yet a Decimal's precision in FHIRPath is
// its authored digit count, including the mantissa exponent (`9.5e2` has one
// mantissa fraction digit, so its boundary half-unit is 5, not 0.05; official
// fixtures parameters-example-decimals: 9.5e2.highBoundary(0) = 955). The host
// hands us the JSON text the document was parsed from; it is re-parsed ONCE per
// document with YYJSON_READ_NUMBER_AS_RAW — the same text yields the same node
// tree — and both trees are walked in lockstep to record each number node's raw
// spelling. Built lazily, so only an expression that asks a boundary function
// for the precision of a JSON number pays for it.
static void collectAuthoredNumberTexts(yyjson_val *plain, yyjson_val *raw,
                                       std::unordered_map<const yyjson_val *, std::string> &out) {
	std::vector<std::pair<yyjson_val *, yyjson_val *>> stack;
	stack.push_back(std::make_pair(plain, raw));
	while (!stack.empty()) {
		std::pair<yyjson_val *, yyjson_val *> top = stack.back();
		stack.pop_back();
		yyjson_val *p = top.first;
		yyjson_val *r = top.second;
		if (!p || !r) continue;
		if (yyjson_is_num(p)) {
			const char *text = yyjson_get_raw(r);
			if (text) {
				// RAW values carry their length in the tag; copy now, the raw
				// document is freed right after the walk.
				out.insert(std::make_pair(static_cast<const yyjson_val *>(p),
				                          std::string(text, yyjson_get_len(r))));
			}
			continue;
		}
		if (yyjson_is_arr(p) && yyjson_is_arr(r)) {
			size_t n = yyjson_arr_size(p);
			for (size_t i = 0; i < n; i++) {
				stack.push_back(std::make_pair(yyjson_arr_get(p, i), yyjson_arr_get(r, i)));
			}
			continue;
		}
		if (yyjson_is_obj(p) && yyjson_is_obj(r)) {
			yyjson_obj_iter iter;
			yyjson_obj_iter_init(p, &iter);
			yyjson_val *key;
			while ((key = yyjson_obj_iter_next(&iter))) {
				const char *name = yyjson_get_str(key);
				if (!name) continue;
				stack.push_back(std::make_pair(yyjson_obj_iter_get_val(key), yyjson_obj_get(r, name)));
			}
		}
	}
}

const std::string *Evaluator::authoredNumberText(yyjson_doc *doc, yyjson_val *val) {
	if (!doc || !val) return nullptr;
	if (authored_numbers_doc_ != doc) {
		authored_numbers_doc_ = doc;
		authored_numbers_.clear();
		if (authored_source_ && authored_source_len_ > 0) {
			yyjson_doc *raw_doc = yyjson_read(authored_source_, authored_source_len_,
			                                  YYJSON_READ_NUMBER_AS_RAW);
			if (raw_doc) {
				collectAuthoredNumberTexts(yyjson_doc_get_root(doc), yyjson_doc_get_root(raw_doc),
				                           authored_numbers_);
				yyjson_doc_free(raw_doc);
			}
		}
	}
	auto it = authored_numbers_.find(static_cast<const yyjson_val *>(val));
	return it == authored_numbers_.end() ? nullptr : &it->second;
}

FPCollection Evaluator::fn_lowBoundary(const FPCollection &input, const FPCollection *precision_arg,
                                       yyjson_doc *doc) {
	if (input.empty()) return {};
	if (input.size() > 1) {
		// FHIRPath 5.2.8: multiple input items is an error; the public UDF
		// boundary turns it into an empty result (row resilience).
		return {};
	}
	if (precision_arg && !precision_arg->empty()) {
		// Signature: [precision: Integer].
		if (precision_arg->size() > 1 || effectiveType((*precision_arg)[0]) != FPValue::Type::Integer) {
			return {};
		}
	}
	auto &val = input[0];
	auto t = effectiveType(val);

	// Detect date/dateTime strings from JSON
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		std::string fhir_type = val.fhir_type;
		std::transform(fhir_type.begin(), fhir_type.end(), fhir_type.begin(), [](unsigned char c) {
			return static_cast<char>(std::tolower(c));
		});
		const char *field_type = fhirFieldType(val.field_name);
		bool is_time_typed = fhir_type == "time" || (field_type && std::string(field_type) == "time");
		DateTimeParts time_parts = parseTimeParts(s);
		if (time_parts.valid && (is_time_typed || (s.find(':') != std::string::npos && s.find('-') == std::string::npos))) {
			FPValue time_val;
			time_val.type = FPValue::Type::Time;
			time_val.string_val = normalizeTimeLiteralString(s);
			FPCollection single = {time_val};
			return fn_lowBoundary(single, precision_arg, doc);
		}
		if (s.size() >= 4 && std::isdigit((unsigned char)s[0]) && std::isdigit((unsigned char)s[1]) &&
		    std::isdigit((unsigned char)s[2]) && std::isdigit((unsigned char)s[3])) {
			FPValue date_val;
			bool is_datetime_typed = fhir_type == "datetime" || fhir_type == "instant" ||
			                         (field_type && (std::string(field_type) == "dateTime" ||
			                                         std::string(field_type) == "instant"));
			if (s.find('T') != std::string::npos || is_datetime_typed) {
				date_val.type = FPValue::Type::DateTime;
			} else {
				date_val.type = FPValue::Type::Date;
			}
			date_val.string_val = s;
			FPCollection single = {date_val};
			return fn_lowBoundary(single, precision_arg, doc);
		}
	}

	if (t == FPValue::Type::Integer || t == FPValue::Type::Decimal) {
		return decimalBoundary(val, precision_arg, false, authoredNumberText(doc, val.json_val));
	}
	if (t == FPValue::Type::Quantity) {
		FPValue dec_val = FPValue::FromDecimal(val.quantity_value);
		dec_val.source_text = val.source_text;
		auto result = decimalBoundary(dec_val, precision_arg, false);
		if (result.empty()) return {};
		FPValue qv;
		qv.type = FPValue::Type::Quantity;
		qv.quantity_value = result[0].decimal_val;
		qv.quantity_unit = val.quantity_unit;
		qv.source_text = result[0].source_text;
		return {qv};
	}
	// Get target digit precision
	int digit_prec = -1;
	if (precision_arg && !precision_arg->empty()) {
		digit_prec = static_cast<int>(toNumber((*precision_arg)[0]));
	}

	if (t == FPValue::Type::Date || t == FPValue::Type::DateTime) {
		std::string s = toString(val);
		DateTimeParts p = parseDateTimeParts(s);
		if (!p.valid) return {};
		// Extract original timezone
		std::string tz;
		auto tz_pos = s.find_last_of("+-Z");
		if (tz_pos != std::string::npos && tz_pos > 10) tz = s.substr(tz_pos);

		if (digit_prec > 0) {
			std::string result = formatDateTimeBoundary(p, digit_prec, false, tz, false);
			FPValue v;
			v.type = (digit_prec <= 8) ? FPValue::Type::Date : FPValue::Type::DateTime;
			v.string_val = result;
			return {v};
		}
		if (t == FPValue::Type::Date) {
			FPValue v;
			v.type = FPValue::Type::Date;
			v.string_val = formatDateTimeBoundary(p, 8, false, "", false);
			return {v};
		}
		// Default behavior (no precision arg) - return at maximum precision (DateTime)
		FPValue v;
		v.type = FPValue::Type::DateTime;
		v.string_val = formatDateTimeBoundary(p, 17, false, tz, false, false);
		return {v};
	}
	if (t == FPValue::Type::Time) {
		std::string s = toString(val);
		DateTimeParts p = parseTimeParts(s);
		if (!p.valid) return {};
		if (digit_prec > 0) {
			std::string result = formatDateTimeBoundary(p, digit_prec, false, "", true);
			FPValue v; v.type = FPValue::Type::Time; v.string_val = result; return {v};
		}
		// Implicit precision (mirrors Python _time_boundary with low fill
		// 00/000): preserve specified components; zero-fill below precision.
		// lowBoundary(12:34:56) = 12:34:56.000; lowBoundary(12:34) = 12:34:00.000.
		std::ostringstream oss;
		oss << std::setfill('0') << std::setw(2) << p.hour
		    << ":" << std::setfill('0') << std::setw(2)
		    << (p.precision >= 5 ? p.minute : 0)
		    << ":" << std::setfill('0') << std::setw(2)
		    << (p.precision >= 6 ? p.second : 0)
		    << "." << std::setfill('0') << std::setw(3)
		    << (p.precision >= 7 ? p.millisecond : 0);
		FPValue v; v.type = FPValue::Type::Time; v.string_val = oss.str(); return {v};
	}
	return {};
}

FPCollection Evaluator::fn_highBoundary(const FPCollection &input, const FPCollection *precision_arg,
                                        yyjson_doc *doc) {
	if (input.empty()) return {};
	if (input.size() > 1) {
		// FHIRPath 5.2.8: multiple input items is an error; the public UDF
		// boundary turns it into an empty result (row resilience).
		return {};
	}
	if (precision_arg && !precision_arg->empty()) {
		// Signature: [precision: Integer].
		if (precision_arg->size() > 1 || effectiveType((*precision_arg)[0]) != FPValue::Type::Integer) {
			return {};
		}
	}
	auto &val = input[0];
	auto t = effectiveType(val);

	// Detect date/dateTime strings from JSON
	if (t == FPValue::Type::String) {
		std::string s = toString(val);
		std::string fhir_type = val.fhir_type;
		std::transform(fhir_type.begin(), fhir_type.end(), fhir_type.begin(), [](unsigned char c) {
			return static_cast<char>(std::tolower(c));
		});
		const char *field_type = fhirFieldType(val.field_name);
		bool is_time_typed = fhir_type == "time" || (field_type && std::string(field_type) == "time");
		DateTimeParts time_parts = parseTimeParts(s);
		if (time_parts.valid && (is_time_typed || (s.find(':') != std::string::npos && s.find('-') == std::string::npos))) {
			FPValue time_val;
			time_val.type = FPValue::Type::Time;
			time_val.string_val = normalizeTimeLiteralString(s);
			FPCollection single = {time_val};
			return fn_highBoundary(single, precision_arg, doc);
		}
		if (s.size() >= 4 && std::isdigit((unsigned char)s[0]) && std::isdigit((unsigned char)s[1]) &&
		    std::isdigit((unsigned char)s[2]) && std::isdigit((unsigned char)s[3])) {
			FPValue date_val;
			bool is_datetime_typed = fhir_type == "datetime" || fhir_type == "instant" ||
			                         (field_type && (std::string(field_type) == "dateTime" ||
			                                         std::string(field_type) == "instant"));
			if (s.find('T') != std::string::npos || is_datetime_typed) {
				date_val.type = FPValue::Type::DateTime;
			} else {
				date_val.type = FPValue::Type::Date;
			}
			date_val.string_val = s;
			FPCollection single = {date_val};
			return fn_highBoundary(single, precision_arg, doc);
		}
	}

	if (t == FPValue::Type::Integer || t == FPValue::Type::Decimal) {
		return decimalBoundary(val, precision_arg, true, authoredNumberText(doc, val.json_val));
	}
	if (t == FPValue::Type::Quantity) {
		FPValue dec_val = FPValue::FromDecimal(val.quantity_value);
		dec_val.source_text = val.source_text;
		auto result = decimalBoundary(dec_val, precision_arg, true);
		if (result.empty()) return {};
		FPValue qv;
		qv.type = FPValue::Type::Quantity;
		qv.quantity_value = result[0].decimal_val;
		qv.quantity_unit = val.quantity_unit;
		qv.source_text = result[0].source_text;
		return {qv};
	}

	int digit_prec = -1;
	if (precision_arg && !precision_arg->empty()) {
		digit_prec = static_cast<int>(toNumber((*precision_arg)[0]));
	}

	if (t == FPValue::Type::Date || t == FPValue::Type::DateTime) {
		std::string s = toString(val);
		DateTimeParts p = parseDateTimeParts(s);
		if (!p.valid) return {};
		std::string tz;
		auto tz_pos = s.find_last_of("+-Z");
		if (tz_pos != std::string::npos && tz_pos > 10) tz = s.substr(tz_pos);

		if (digit_prec > 0) {
			std::string result = formatDateTimeBoundary(p, digit_prec, true, tz, false);
			FPValue v;
			v.type = (digit_prec <= 8) ? FPValue::Type::Date : FPValue::Type::DateTime;
			v.string_val = result;
			return {v};
		}
		if (t == FPValue::Type::Date) {
			FPValue v;
			v.type = FPValue::Type::Date;
			v.string_val = formatDateTimeBoundary(p, 8, true, "", false);
			return {v};
		}
		// Default (no precision arg) - return at maximum precision (DateTime)
		FPValue v;
		v.type = FPValue::Type::DateTime;
		v.string_val = formatDateTimeBoundary(p, 17, true, tz, false, false);
		return {v};
	}
	if (t == FPValue::Type::Time) {
		std::string s = toString(val);
		DateTimeParts p = parseTimeParts(s);
		if (!p.valid) return {};
		if (digit_prec > 0) {
			std::string result = formatDateTimeBoundary(p, digit_prec, true, "", true);
			FPValue v; v.type = FPValue::Type::Time; v.string_val = result; return {v};
		}
		// Implicit precision (FHIRPath N1 5.7; mirrors the Python fallback
		// _time_boundary): components present in the input are preserved;
		// components BELOW the input's precision are filled with the high
		// boundary value (59 / 999). highBoundary(12:34:00) = 12:34:00.999
		// (seconds specified, fractional filled); highBoundary(12:34) =
		// 12:34:59.999 (seconds+fractional both filled).
		std::ostringstream oss;
		oss << std::setfill('0') << std::setw(2) << p.hour
		    << ":" << std::setfill('0') << std::setw(2)
		    << (p.precision >= 5 ? p.minute : 59)
		    << ":" << std::setfill('0') << std::setw(2)
		    << (p.precision >= 6 ? p.second : 59)
		    << "." << std::setfill('0') << std::setw(3)
		    << (p.precision >= 7 ? p.millisecond : 999);
		FPValue v; v.type = FPValue::Type::Time; v.string_val = oss.str(); return {v};
	}
	return {};
}

FPCollection Evaluator::fn_precision(const FPCollection &input) {
	// v0.0.33 QA-D01-005: §5.9 precision() "can only be used with Decimal,
	// Date, DateTime, and Time values" — an Integer input gives an empty
	// result (parity with the Python fallback), a multi-item input is a
	// singleton violation (enforced in evalFunction).
	if (input.empty()) return {};
	auto &val = input[0];
	auto t = effectiveType(val);

	if (t == FPValue::Type::Integer) {
		return {};
	}
	if (t == FPValue::Type::Decimal) {
		return {FPValue::FromInteger(countDecimalPlaces(val))};
	}
	if (t == FPValue::Type::Date || t == FPValue::Type::DateTime) {
		std::string s = toString(val);
		return {FPValue::FromInteger(countDigits(s))};
	}
	if (t == FPValue::Type::Time) {
		std::string s = toString(val);
		// Strip T prefix
		if (!s.empty() && s[0] == 'T') s = s.substr(1);
		// Strip timezone
		auto tz_pos = s.find_last_of("+-Z");
		if (tz_pos != std::string::npos && tz_pos > 4) s = s.substr(0, tz_pos);
		return {FPValue::FromInteger(countDigits(s))};
	}
	return {};
}

// --- Phase 8: children() and descendants() ---

FPCollection Evaluator::fn_children(const FPCollection &input) {
	FPCollection result;
	for (const auto &item : input) {
		if (item.primitive_shadow && yyjson_is_obj(item.primitive_shadow)) {
			yyjson_obj_iter iter;
			yyjson_obj_iter_init(item.primitive_shadow, &iter);
			yyjson_val *key;
			while ((key = yyjson_obj_iter_next(&iter))) {
				const char *key_str = yyjson_get_str(key);
				if (!key_str || key_str[0] == '_') continue;
				if (std::string(key_str) == "resourceType") continue;
				yyjson_val *val = yyjson_obj_iter_get_val(key);
				if (!val) continue;
				std::string fname(key_str);
				std::string ftype = infer_fhir_type(fname);
				if (yyjson_is_arr(val)) {
					size_t idx2, max2;
					yyjson_val *elem;
					yyjson_arr_foreach(val, idx2, max2, elem) {
						FPValue child = FPValue::FromJson(elem);
						// §5.8.1: children must carry the same model type
						// metadata as direct navigation so §6.3 type operators
						// behave identically on children() vs field access.
						child.field_name = fname;
						if (!ftype.empty()) child.fhir_type = ftype;
						result.push_back(child);
					}
				} else {
					FPValue child = FPValue::FromJson(val);
					child.field_name = fname;
					if (!ftype.empty()) child.fhir_type = ftype;
					result.push_back(child);
				}
			}
			continue;
		}
		if (item.type != FPValue::Type::JsonVal || !item.json_val) continue;
		yyjson_val *obj = item.json_val;
		if (yyjson_is_obj(obj)) {
			yyjson_obj_iter iter;
			yyjson_obj_iter_init(obj, &iter);
			yyjson_val *key;
			while ((key = yyjson_obj_iter_next(&iter))) {
				const char *key_str = yyjson_get_str(key);
				if (!key_str || key_str[0] == '_') continue; // skip primitive extensions
				if (std::string(key_str) == "resourceType") continue; // skip meta
				yyjson_val *val = yyjson_obj_iter_get_val(key);
				if (!val) continue;
				std::string fname(key_str);
				std::string ftype = infer_fhir_type(fname);
				std::string shadow_name = "_" + std::string(key_str);
				yyjson_val *shadow = yyjson_obj_get(obj, shadow_name.c_str());
				if (yyjson_is_arr(val)) {
					size_t idx2, max2;
					yyjson_val *elem;
					yyjson_arr_foreach(val, idx2, max2, elem) {
						FPValue child = FPValue::FromJson(elem);
						if (shadow && yyjson_is_arr(shadow)) {
							yyjson_val *shadow_elem = yyjson_arr_get(shadow, idx2);
							if (shadow_elem && yyjson_is_obj(shadow_elem)) {
								child.primitive_shadow = shadow_elem;
							}
						}
						child.field_name = fname;
						if (!ftype.empty()) child.fhir_type = ftype;
						result.push_back(child);
					}
				} else {
					FPValue child = FPValue::FromJson(val);
					if (shadow && yyjson_is_obj(shadow)) {
						child.primitive_shadow = shadow;
					}
					child.field_name = fname;
					if (!ftype.empty()) child.fhir_type = ftype;
					result.push_back(child);
				}
			}
		} else if (yyjson_is_arr(obj)) {
			size_t idx2, max2;
			yyjson_val *elem;
			yyjson_arr_foreach(obj, idx2, max2, elem) {
				result.push_back(FPValue::FromJson(elem));
			}
		}
	}
	return result;
}

FPCollection Evaluator::fn_descendants(const FPCollection &input) {
	FPCollection result;
	FPCollection current = input;
	std::unordered_set<std::string> seen;
	while (!current.empty()) {
		FPCollection next;
		std::unordered_set<std::string> pending;
		for (const auto &item : current) {
			FPCollection children = fn_children({item});
			for (const auto &child : children) {
				std::string key = fpValueRepeatKey(child);
				if (seen.find(key) == seen.end() && pending.find(key) == pending.end()) {
					next.push_back(child);
					pending.insert(key);
				}
			}
		}
		result.insert(result.end(), next.begin(), next.end());
		seen.insert(pending.begin(), pending.end());
		current = next;
		if (result.size() > 50000) break; // Safety limit
	}
	return result;
}

// --- Phase 8: encode()/decode() ---

static const char BASE64_CHARS[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static std::string base64_encode(const std::string &input) {
	std::string output;
	int val = 0, valb = -6;
	for (unsigned char c : input) {
		val = (val << 8) + c;
		valb += 8;
		while (valb >= 0) {
			output.push_back(BASE64_CHARS[(val >> valb) & 0x3F]);
			valb -= 6;
		}
	}
	if (valb > -6) output.push_back(BASE64_CHARS[((val << 8) >> (valb + 8)) & 0x3F]);
	while (output.size() % 4) output.push_back('=');
	return output;
}

static std::string base64_decode(const std::string &input) {
	std::string output;
	int val = 0, valb = -8;
	for (unsigned char c : input) {
		if (c == '=') break;
		const char *p = std::strchr(BASE64_CHARS, c);
		if (!p) continue;
		val = (val << 6) + static_cast<int>(p - BASE64_CHARS);
		valb += 6;
		if (valb >= 0) {
			output.push_back(static_cast<char>((val >> valb) & 0xFF));
			valb -= 8;
		}
	}
	return output;
}

static std::string hex_encode(const std::string &input) {
	std::string output;
	static const char hex_chars[] = "0123456789abcdef";
	for (unsigned char c : input) {
		output.push_back(hex_chars[c >> 4]);
		output.push_back(hex_chars[c & 0x0F]);
	}
	return output;
}

static std::string hex_decode(const std::string &input) {
	std::string output;
	for (size_t i = 0; i + 1 < input.size(); i += 2) {
		char hi = input[i], lo = input[i + 1];
		auto hex_val = [](char c) -> int {
			if (c >= '0' && c <= '9') return c - '0';
			if (c >= 'a' && c <= 'f') return c - 'a' + 10;
			if (c >= 'A' && c <= 'F') return c - 'A' + 10;
			return 0;
		};
		output.push_back(static_cast<char>((hex_val(hi) << 4) | hex_val(lo)));
	}
	return output;
}

FPCollection Evaluator::fn_encode(const FPCollection &input, const FPCollection &format) {
	if (input.empty() || format.empty()) return {};
	std::string s = toString(input[0]);
	std::string fmt = toString(format[0]);
	if (fmt == "base64") return {FPValue::FromString(base64_encode(s))};
	if (fmt == "urlbase64" || fmt == "base64url") {
		std::string encoded = base64_encode(s);
		for (auto &c : encoded) {
			if (c == '+') c = '-';
			else if (c == '/') c = '_';
		}
		return {FPValue::FromString(encoded)};
	}
	if (fmt == "hex") return {FPValue::FromString(hex_encode(s))};
	return {};
}

FPCollection Evaluator::fn_decode(const FPCollection &input, const FPCollection &format) {
	if (input.empty() || format.empty()) return {};
	std::string s = toString(input[0]);
	std::string fmt = toString(format[0]);
	if (fmt == "base64") return {FPValue::FromString(base64_decode(s))};
	if (fmt == "urlbase64" || fmt == "base64url") {
		std::string decoded = s;
		for (auto &c : decoded) {
			if (c == '-') c = '+';
			else if (c == '_') c = '/';
		}
		return {FPValue::FromString(base64_decode(decoded))};
	}
	if (fmt == "hex") return {FPValue::FromString(hex_decode(s))};
	return {};
}

// --- Sort, coalesce, isDistinct, subsetOf, supersetOf ---

FPCollection Evaluator::fn_sort(const std::vector<const ASTNode *> &criteria, const FPCollection &input, yyjson_doc *doc) {
	if (input.empty()) return {};

	std::vector<size_t> indices(input.size());
	for (size_t i = 0; i < indices.size(); i++) indices[i] = i;

	std::sort(indices.begin(), indices.end(), [&](size_t a_idx, size_t b_idx) {
		for (size_t ci = 0; ci < criteria.size() || ci == 0; ci++) {
			FPCollection a_key, b_key;
			bool descending = false;

			if (ci < criteria.size() && criteria[ci]) {
				const ASTNode *key_node = criteria[ci];
				// Detect UnaryOp '-' for descending
				if (key_node->type == NodeType::UnaryOp && key_node->op == "-" && !key_node->children.empty()) {
					descending = true;
					key_node = key_node->children[0].get();
				}
				FPCollection a_single = {input[a_idx]};
				FPCollection b_single = {input[b_idx]};
				a_key = eval(*key_node, a_single, const_cast<yyjson_doc *>(current_doc_));
				b_key = eval(*key_node, b_single, const_cast<yyjson_doc *>(current_doc_));
			} else {
				a_key = {input[a_idx]};
				b_key = {input[b_idx]};
			}

			if (a_key.empty() && b_key.empty()) {
				continue; // equal at this criterion, try next
			}
			if (a_key.empty()) return true; // empty always sorts first
			if (b_key.empty()) return false;

			auto &av = a_key[0];
			auto &bv = b_key[0];
			bool less;
			if (isNumericType(av) && isNumericType(bv)) {
				double da = getNumericValue(av);
				double db = getNumericValue(bv);
				if (da == db) continue; // equal, try next criterion
				less = da < db;
			} else {
				std::string sa = toString(av);
				std::string sb = toString(bv);
				if (sa == sb) continue; // equal, try next criterion
				less = sa < sb;
			}
			return descending ? !less : less;
		}
		return false; // equal on all criteria
	});

	FPCollection result;
	for (auto idx : indices) {
		result.push_back(input[idx]);
	}
	return result;
}

FPCollection Evaluator::fn_coalesce(const ASTNode &node, const FPCollection &input, yyjson_doc *doc) {
	// coalesce(e1, e2, ...) - returns first non-empty argument
	// If called on a collection (source), check if source is non-empty
	if (node.source) {
		auto source = eval(*node.source, input, doc);
		if (!source.empty()) return source;
	}
	for (size_t i = 0; i < node.children.size(); i++) {
		auto result = eval(*node.children[i], input, doc);
		if (!result.empty()) return result;
	}
	return {};
}

FPCollection Evaluator::fn_isDistinct(const FPCollection &input) {
	// FHIRPath §5.1.3: Uses FHIRPath = operator for comparison
	FPCollection seen;
	for (const auto &item : input) {
		for (const auto &s : seen) {
			if (fpValuesEqual(item, s)) {
				return {FPValue::FromBoolean(false)};
			}
		}
		seen.push_back(item);
	}
	return {FPValue::FromBoolean(true)};
}

FPCollection Evaluator::fn_subsetOf(const FPCollection &input, const FPCollection &other) {
	// FHIRPath §5.1.8: Uses FHIRPath = operator for comparison
	for (const auto &item : input) {
		bool found = false;
		for (const auto &o : other) {
			if (fpValuesEqual(item, o)) { found = true; break; }
		}
		if (!found) return {FPValue::FromBoolean(false)};
	}
	return {FPValue::FromBoolean(true)};
}

FPCollection Evaluator::fn_supersetOf(const FPCollection &input, const FPCollection &other) {
	return fn_subsetOf(other, input);
}

// --- Date arithmetic ---

static bool isLeapYear(int64_t y) {
	return (y % 4 == 0 && y % 100 != 0) || (y % 400 == 0);
}

static int daysInMonth(int64_t y, int64_t m) {
	static const int days[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	if (m == 2 && isLeapYear(y)) return 29;
	if (m >= 1 && m <= 12) return days[m];
	return 30;
}

static std::string stripQuantityUnitQuotes(const std::string &unit) {
	if (unit.size() >= 2 && unit.front() == '\'' && unit.back() == '\'') {
		return unit.substr(1, unit.size() - 2);
	}
	return unit;
}

FPCollection Evaluator::fn_dateArith(const FPValue &date_val, const FPValue &qty_val, bool subtract) {
	std::string dt = toString(date_val);
	double amount = qty_val.quantity_value;
	if (subtract) amount = -amount;
	std::string unit = qty_val.quantity_unit;
	auto orig_type = temporalArithmeticType(date_val);
	bool is_time = (orig_type == FPValue::Type::Time);

	// Normalize unit keywords
	if (unit == "'a'" || unit == "a" || unit == "'mo'" || unit == "mo") {
		throw FHIRPathSpecError("Definite year/month quantities are not valid for date/time arithmetic");
	}
	if (unit == "year" || unit == "years") unit = "year";
	else if (unit == "month" || unit == "months") unit = "month";
	else if (unit == "week" || unit == "weeks" || unit == "'wk'" || unit == "wk") unit = "week";
	else if (unit == "day" || unit == "days" || unit == "'d'" || unit == "d") unit = "day";
	else if (unit == "hour" || unit == "hours" || unit == "'h'" || unit == "h") unit = "hour";
	else if (unit == "minute" || unit == "minutes" || unit == "'min'" || unit == "min") unit = "minute";
	else if (unit == "second" || unit == "seconds" || unit == "'s'" || unit == "s") unit = "second";
	else if (unit == "millisecond" || unit == "milliseconds" || unit == "'ms'" || unit == "ms") unit = "millisecond";
	else throw FHIRPathSpecError("Invalid unit for date/time arithmetic");

	if ((orig_type == FPValue::Type::Date && !(unit == "year" || unit == "month" || unit == "week" || unit == "day")) ||
	    (orig_type == FPValue::Type::Time && !(unit == "hour" || unit == "minute" || unit == "second" || unit == "millisecond"))) {
		throw FHIRPathSpecError("Invalid unit for date/time arithmetic");
	}

	// Prevent overflow in intermediate calculations
	if (amount > 100000.0 || amount < -100000.0) {
		return {};
	}

	// For partial date/time values, determine the highest precision present.
	// If the quantity unit is more precise, convert it to the highest precision
	// of the partial (removing any decimal value), per spec §6.7:
	// "the operation is performed by converting the time-valued quantity to
	//  the highest precision in the partial (removing any decimal value off)"
	//
	// Unit precision hierarchy: year=1, month=2, week=3, day=4, hour=5, minute=6, second=7, millisecond=8
	if (!is_time) {
		// Parse date precision from the string representation
		// (done here before the main parsing block below)
		bool p_has_month = (dt.size() >= 7);
		bool p_has_day = (dt.size() >= 10);
		auto p_tpos = dt.find('T');
		bool p_has_time = (p_tpos != std::string::npos);

		// Determine the precision level of the date/time
		// 1=year, 2=month, 3=day, 5=hour, 6=minute, 7=second, 8=millisecond
		int date_prec = 1; // year only
		if (p_has_month) date_prec = 2;
		if (p_has_day) date_prec = 3;
		if (p_has_time) {
			// Extract time part (before timezone) to determine time precision
			std::string time_part = dt.substr(p_tpos + 1);
			// Strip timezone
			for (size_t i = 0; i < time_part.size(); ++i) {
				if (time_part[i] == '+' || time_part[i] == 'Z' || (time_part[i] == '-' && i > 0)) {
					time_part = time_part.substr(0, i);
					break;
				}
			}
			date_prec = 5; // at least hour
			if (time_part.size() >= 5) date_prec = 6; // has minutes
			if (time_part.size() >= 8) date_prec = 7; // has seconds
			auto pdot = time_part.find('.');
			if (pdot != std::string::npos) date_prec = 8; // has milliseconds
		}

		// Determine the precision level of the quantity unit
		int unit_prec = 0;
		if (unit == "year") unit_prec = 1;
		else if (unit == "month") unit_prec = 2;
		else if (unit == "week") unit_prec = 3;
		else if (unit == "day") unit_prec = 4;
		else if (unit == "hour") unit_prec = 5;
		else if (unit == "minute") unit_prec = 6;
		else if (unit == "second") unit_prec = 7;
		else if (unit == "millisecond") unit_prec = 8;

		// If the quantity is more precise than the date, convert down
		if (unit_prec > date_prec) {
			// Conversion to year
			if (date_prec == 1) {
				if (unit == "month") { amount = std::trunc(amount / 12.0); unit = "year"; }
				else if (unit == "week") { amount = std::trunc(amount * 7.0 / 365.0); unit = "year"; }
				else if (unit == "day") { amount = std::trunc(amount / 365.0); unit = "year"; }
				else if (unit == "hour") { amount = std::trunc(amount / (365.0 * 24.0)); unit = "year"; }
				else if (unit == "minute") { amount = std::trunc(amount / (365.0 * 24.0 * 60.0)); unit = "year"; }
				else if (unit == "second") { amount = std::trunc(amount / (365.0 * 24.0 * 3600.0)); unit = "year"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / (365.0 * 24.0 * 3600000.0)); unit = "year"; }
			}
			// Conversion to month
			else if (date_prec == 2) {
				if (unit == "week") { amount = std::trunc(amount * 7.0 / 30.0); unit = "month"; }
				else if (unit == "day") { amount = std::trunc(amount / 30.0); unit = "month"; }
				else if (unit == "hour") { amount = std::trunc(amount / (30.0 * 24.0)); unit = "month"; }
				else if (unit == "minute") { amount = std::trunc(amount / (30.0 * 24.0 * 60.0)); unit = "month"; }
				else if (unit == "second") { amount = std::trunc(amount / (30.0 * 24.0 * 3600.0)); unit = "month"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / (30.0 * 24.0 * 3600000.0)); unit = "month"; }
			}
			// Conversion to day
			else if (date_prec == 3) {
				if (unit == "hour") { amount = std::trunc(amount / 24.0); unit = "day"; }
				else if (unit == "minute") { amount = std::trunc(amount / (24.0 * 60.0)); unit = "day"; }
				else if (unit == "second") { amount = std::trunc(amount / (24.0 * 3600.0)); unit = "day"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / (24.0 * 3600000.0)); unit = "day"; }
			}
			// Conversion to hour (date_prec == 5, has only hour)
			else if (date_prec == 5) {
				if (unit == "minute") { amount = std::trunc(amount / 60.0); unit = "hour"; }
				else if (unit == "second") { amount = std::trunc(amount / 3600.0); unit = "hour"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / 3600000.0); unit = "hour"; }
			}
			// Conversion to minute (date_prec == 6, has minutes)
			else if (date_prec == 6) {
				if (unit == "second") { amount = std::trunc(amount / 60.0); unit = "minute"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / 60000.0); unit = "minute"; }
			}
			// Conversion to second (date_prec == 7, has seconds)
			else if (date_prec == 7) {
				if (unit == "millisecond") { amount = std::trunc(amount / 1000.0); unit = "second"; }
			}
		}
	}

	if (is_time) {
		// Time arithmetic: parse HH:MM:SS.mmm
		// Strip leading 'T' if present
		std::string time_str = dt;
		if (!time_str.empty() && time_str[0] == 'T') time_str = time_str.substr(1);
		int64_t hour = 0, minute = 0, second = 0, millis = 0;
		bool has_minute = false, has_second = false, has_millis = false;
		if (time_str.size() >= 2) hour = std::stoi(time_str.substr(0, 2));
		if (time_str.size() >= 5) { minute = std::stoi(time_str.substr(3, 2)); has_minute = true; }
		if (time_str.size() >= 8) { second = std::stoi(time_str.substr(6, 2)); has_second = true; }
		auto dotpos = time_str.find('.');
		if (dotpos != std::string::npos) {
			std::string ms = time_str.substr(dotpos + 1);
			while (ms.size() < 3) ms += '0';
			millis = std::stoi(ms.substr(0, 3));
			has_millis = true;
		}

		int time_prec = has_millis ? 4 : (has_second ? 3 : (has_minute ? 2 : 1));
		int unit_prec = 0;
		if (unit == "hour") unit_prec = 1;
		else if (unit == "minute") unit_prec = 2;
		else if (unit == "second") unit_prec = 3;
		else if (unit == "millisecond") unit_prec = 4;

		if (unit_prec > time_prec) {
			if (time_prec == 1) {
				if (unit == "minute") { amount = std::trunc(amount / 60.0); unit = "hour"; }
				else if (unit == "second") { amount = std::trunc(amount / 3600.0); unit = "hour"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / 3600000.0); unit = "hour"; }
			} else if (time_prec == 2) {
				if (unit == "second") { amount = std::trunc(amount / 60.0); unit = "minute"; }
				else if (unit == "millisecond") { amount = std::trunc(amount / 60000.0); unit = "minute"; }
			} else if (time_prec == 3) {
				if (unit == "millisecond") { amount = std::trunc(amount / 1000.0); unit = "second"; }
			}
		}

		int64_t iamount = static_cast<int64_t>(amount);
		if (unit == "hour") hour += iamount;
		else if (unit == "minute") { minute += iamount; has_minute = true; }
		else if (unit == "second") { second += iamount; has_second = true; has_minute = true; }
		else if (unit == "millisecond") { millis += iamount; has_millis = true; has_second = true; has_minute = true; }
		else return {};

		// Normalize
		while (millis >= 1000) { millis -= 1000; second++; }
		while (millis < 0) { millis += 1000; second--; }
		while (second >= 60) { second -= 60; minute++; }
		while (second < 0) { second += 60; minute--; }
		while (minute >= 60) { minute -= 60; hour++; }
		while (minute < 0) { minute += 60; hour--; }
		// Time wraps at 24
		hour = ((hour % 24) + 24) % 24;

		char buf[32];
		FPValue result;
		result.type = FPValue::Type::Time;
		if (!has_minute) {
			std::snprintf(buf, sizeof(buf), "%02d", static_cast<int>(hour));
		} else if (!has_second) {
			std::snprintf(buf, sizeof(buf), "%02d:%02d", static_cast<int>(hour), static_cast<int>(minute));
		} else if (!has_millis) {
			std::snprintf(buf, sizeof(buf), "%02d:%02d:%02d", static_cast<int>(hour), static_cast<int>(minute), static_cast<int>(second));
		} else {
			std::snprintf(buf, sizeof(buf), "%02d:%02d:%02d.%03d", static_cast<int>(hour), static_cast<int>(minute), static_cast<int>(second), static_cast<int>(millis));
		}
		// FP-01 HISTORIAN QA-002 (2026-08-16): canonical Time storage is
		// T-less (see normalizeTimeLiteralString; §5.5.1 toString table
		// renders Time as hh:mm:ss.fff). The arithmetic result previously
		// leaked the literal "T" marker (`T15:04:28`).
		result.string_val = buf;
		return {result};
	}

	// Date/DateTime arithmetic (use int64_t to prevent overflow in day addition loops)
	int64_t year = 0, month = 1, day = 1, hour = 0, minute = 0, second = 0, millis = 0;
	std::string tz;
	bool has_month = false, has_day = false, has_time = false;
	bool has_hour = false, has_minute = false, has_second = false, has_millis = false;

	if (dt.size() >= 4) year = std::stoi(dt.substr(0, 4));
	if (dt.size() >= 7) { month = std::stoi(dt.substr(5, 2)); has_month = true; }
	if (dt.size() >= 10) { day = std::stoi(dt.substr(8, 2)); has_day = true; }

	auto tpos = dt.find('T');
	if (tpos != std::string::npos) {
		has_time = true;
		std::string time_part = dt.substr(tpos + 1);
		// Find timezone
		size_t tz_pos = std::string::npos;
		for (size_t i = 0; i < time_part.size(); ++i) {
			if (time_part[i] == '+' || time_part[i] == 'Z' || (time_part[i] == '-' && i > 0)) {
				tz_pos = i;
				break;
			}
		}
		if (tz_pos != std::string::npos) {
			tz = time_part.substr(tz_pos);
			time_part = time_part.substr(0, tz_pos);
		}
		if (time_part.size() >= 2) { hour = std::stoi(time_part.substr(0, 2)); has_hour = true; }
		if (time_part.size() >= 5) { minute = std::stoi(time_part.substr(3, 2)); has_minute = true; }
		if (time_part.size() >= 8) { second = std::stoi(time_part.substr(6, 2)); has_second = true; }
		auto dot = time_part.find('.');
		if (dot != std::string::npos) {
			std::string ms = time_part.substr(dot + 1);
			while (ms.size() < 3) ms += '0';
			millis = std::stoi(ms.substr(0, 3));
			has_millis = true;
		}
	}

	int64_t iamount = static_cast<int64_t>(amount);

	if (unit == "year") {
		year += iamount;
		// Clamp day for leap year
		if (has_day && day > daysInMonth(year, month)) {
			day = daysInMonth(year, month);
		}
	} else if (unit == "month") {
		month += iamount;
		while (month > 12) { month -= 12; year++; }
		while (month < 1) { month += 12; year--; }
		if (has_day && day > daysInMonth(year, month)) {
			day = daysInMonth(year, month);
		}
	} else if (unit == "week") {
		day += iamount * 7;
		// Normalize days
		while (day > daysInMonth(year, month)) {
			day -= daysInMonth(year, month);
			month++;
			if (month > 12) { month = 1; year++; }
		}
		while (day < 1) {
			month--;
			if (month < 1) { month = 12; year--; }
			day += daysInMonth(year, month);
		}
	} else if (unit == "day") {
		day += iamount;
		while (day > daysInMonth(year, month)) {
			day -= daysInMonth(year, month);
			month++;
			if (month > 12) { month = 1; year++; }
		}
		while (day < 1) {
			month--;
			if (month < 1) { month = 12; year--; }
			day += daysInMonth(year, month);
		}
	} else if (unit == "hour") {
		hour += iamount;
		while (hour >= 24) { hour -= 24; day++; }
		while (hour < 0) { hour += 24; day--; }
		while (day > daysInMonth(year, month)) { day -= daysInMonth(year, month); month++; if (month > 12) { month = 1; year++; } }
		while (day < 1) { month--; if (month < 1) { month = 12; year--; } day += daysInMonth(year, month); }
	} else if (unit == "minute") {
		minute += iamount;
		while (minute >= 60) { minute -= 60; hour++; }
		while (minute < 0) { minute += 60; hour--; }
		while (hour >= 24) { hour -= 24; day++; }
		while (hour < 0) { hour += 24; day--; }
		while (day > daysInMonth(year, month)) { day -= daysInMonth(year, month); month++; if (month > 12) { month = 1; year++; } }
		while (day < 1) { month--; if (month < 1) { month = 12; year--; } day += daysInMonth(year, month); }
	} else if (unit == "second") {
		second += iamount;
		while (second >= 60) { second -= 60; minute++; }
		while (second < 0) { second += 60; minute--; }
		while (minute >= 60) { minute -= 60; hour++; }
		while (minute < 0) { minute += 60; hour--; }
		while (hour >= 24) { hour -= 24; day++; }
		while (hour < 0) { hour += 24; day--; }
		while (day > daysInMonth(year, month)) { day -= daysInMonth(year, month); month++; if (month > 12) { month = 1; year++; } }
		while (day < 1) { month--; if (month < 1) { month = 12; year--; } day += daysInMonth(year, month); }
	} else if (unit == "millisecond") {
		millis += iamount;
		while (millis >= 1000) { millis -= 1000; second++; }
		while (millis < 0) { millis += 1000; second--; }
		while (second >= 60) { second -= 60; minute++; }
		while (second < 0) { second += 60; minute--; }
		while (minute >= 60) { minute -= 60; hour++; }
		while (minute < 0) { minute += 60; hour--; }
		while (hour >= 24) { hour -= 24; day++; }
		while (hour < 0) { hour += 24; day--; }
		while (day > daysInMonth(year, month)) { day -= daysInMonth(year, month); month++; if (month > 12) { month = 1; year++; } }
		while (day < 1) { month--; if (month < 1) { month = 12; year--; } day += daysInMonth(year, month); }
	}

	if (year < 1 || year > 9999) {
		throw FHIRPathSpecError("Date/time arithmetic result year is out of range");
	}

	// Reconstruct the date string with the same precision as input
	char buf[64];
	FPValue result;
	if (orig_type == FPValue::Type::Date) result.type = FPValue::Type::Date;
	else result.type = FPValue::Type::DateTime;

	if (!has_month) {
		std::snprintf(buf, sizeof(buf), "%04d", static_cast<int>(year));
	} else if (!has_day) {
		std::snprintf(buf, sizeof(buf), "%04d-%02d", static_cast<int>(year), static_cast<int>(month));
	} else if (!has_time) {
		std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d", static_cast<int>(year), static_cast<int>(month), static_cast<int>(day));
	} else if (!has_minute) {
		std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d%s", static_cast<int>(year), static_cast<int>(month), static_cast<int>(day), static_cast<int>(hour), tz.c_str());
	} else if (!has_second) {
		std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d%s", static_cast<int>(year), static_cast<int>(month), static_cast<int>(day), static_cast<int>(hour), static_cast<int>(minute), tz.c_str());
	} else if (!has_millis) {
		std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02d%s", static_cast<int>(year), static_cast<int>(month), static_cast<int>(day), static_cast<int>(hour), static_cast<int>(minute), static_cast<int>(second), tz.c_str());
	} else {
		std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02d.%03d%s", static_cast<int>(year), static_cast<int>(month), static_cast<int>(day), static_cast<int>(hour), static_cast<int>(minute), static_cast<int>(second), static_cast<int>(millis), tz.c_str());
	}
	result.string_val = buf;
	return {result};
}

// --- Factory support ---

// Escape a string for safe embedding inside a JSON string literal.
// Handles: " \ / \b \f \n \r \t and control characters.
static std::string escapeJsonString(const std::string &s) {
	std::string out;
	out.reserve(s.size() + 4);
	for (unsigned char c : s) {
		switch (c) {
		case '"':  out += "\\\""; break;
		case '\\': out += "\\\\"; break;
		case '\b': out += "\\b";  break;
		case '\f': out += "\\f";  break;
		case '\n': out += "\\n";  break;
		case '\r': out += "\\r";  break;
		case '\t': out += "\\t";  break;
		default:
			if (c < 0x20) {
				char buf[8];
				std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
				out += buf;
			} else {
				out += static_cast<char>(c);
			}
		}
	}
	return out;
}

static yyjson_val* createOwnedDoc(std::vector<yyjson_doc*> &owned_docs, const std::string &json_str) {
	yyjson_doc *d = yyjson_read(json_str.c_str(), json_str.size(), 0);
	if (!d) return nullptr;
	owned_docs.push_back(d);
	return yyjson_doc_get_root(d);
}

FPCollection Evaluator::evalFactoryMethod(const ASTNode &node, yyjson_doc *doc) {
	const auto &name = node.name;

	if (name == "exists") {
		return {FPValue::FromBoolean(true)};
	}

	// Evaluate all arguments
	std::vector<FPCollection> args;
	for (size_t i = 0; i < node.children.size(); i++) {
		args.push_back(eval(*node.children[i], {FPValue::FromJson(resource_context_)}, doc));
	}

	if (name == "Coding") {
		std::string system_str, code_str, display_str;
		if (args.size() >= 1 && !args[0].empty()) system_str = toString(args[0][0]);
		if (args.size() >= 2 && !args[1].empty()) code_str = toString(args[1][0]);
		if (args.size() >= 3 && !args[2].empty()) display_str = toString(args[2][0]);

		std::string json = "{\"system\":\"" + escapeJsonString(system_str) + "\",\"code\":\"" + escapeJsonString(code_str) + "\"";
		if (!display_str.empty()) {
			json += ",\"display\":\"" + escapeJsonString(display_str) + "\"";
		}
		json += "}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "Extension") {
		std::string url_str, value_str;
		if (args.size() >= 1 && !args[0].empty()) url_str = toString(args[0][0]);
		if (args.size() >= 2 && !args[1].empty()) value_str = toString(args[1][0]);

		std::string json = "{\"url\":\"" + escapeJsonString(url_str) + "\",\"valueString\":\"" + escapeJsonString(value_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "Identifier") {
		std::string system_str, value_str;
		if (args.size() >= 1 && !args[0].empty()) system_str = toString(args[0][0]);
		if (args.size() >= 2 && !args[1].empty()) value_str = toString(args[1][0]);

		std::string json = "{\"system\":\"" + escapeJsonString(system_str) + "\",\"value\":\"" + escapeJsonString(value_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "HumanName") {
		std::string family_str;
		if (args.size() >= 1 && !args[0].empty()) family_str = toString(args[0][0]);

		std::string json = "{\"family\":\"" + escapeJsonString(family_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "ContactPoint") {
		std::string system_str, value_str;
		if (args.size() >= 1 && !args[0].empty()) system_str = toString(args[0][0]);
		if (args.size() >= 2 && !args[1].empty()) value_str = toString(args[1][0]);

		std::string json = "{\"system\":\"" + escapeJsonString(system_str) + "\",\"value\":\"" + escapeJsonString(value_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "Address") {
		std::string city_str, state_str, zip_str, country_str;
		if (args.size() >= 2 && !args[1].empty()) city_str = toString(args[1][0]);
		if (args.size() >= 3 && !args[2].empty()) state_str = toString(args[2][0]);
		if (args.size() >= 4 && !args[3].empty()) zip_str = toString(args[3][0]);
		if (args.size() >= 5 && !args[4].empty()) country_str = toString(args[4][0]);

		std::string json = "{\"line\":[],\"city\":\"" + escapeJsonString(city_str) + "\",\"state\":\"" + escapeJsonString(state_str) +
		                   "\",\"postalCode\":\"" + escapeJsonString(zip_str) + "\",\"country\":\"" + escapeJsonString(country_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "Quantity") {
		std::string system_str, code_str;
		double value_num = 0;
		if (args.size() >= 1 && !args[0].empty()) system_str = toString(args[0][0]);
		if (args.size() >= 2 && !args[1].empty()) code_str = toString(args[1][0]);
		if (args.size() >= 3 && !args[2].empty()) value_num = toNumber(args[2][0]);

		std::string value_str;
		if (value_num == (double)(int64_t)value_num) {
			char buf[64];
			std::snprintf(buf, sizeof(buf), "%lld", (long long)(int64_t)value_num);
			value_str = buf;
		} else {
			char buf[64];
			std::snprintf(buf, sizeof(buf), "%g", value_num);
			value_str = buf;
		}

		std::string json = "{\"system\":\"" + escapeJsonString(system_str) + "\",\"code\":\"" + escapeJsonString(code_str) + "\",\"value\":" + value_str + "}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "CodeableConcept") {
		std::string text_str;
		std::string coding_json = "{}";
		if (args.size() >= 1 && !args[0].empty()) {
			const FPValue &coding_val = args[0][0];
			if (coding_val.type == FPValue::Type::JsonVal && coding_val.json_val) {
				char *s = yyjson_val_write(coding_val.json_val, 0, nullptr);
				if (s) { coding_json = s; free(s); }
			}
		}
		if (args.size() >= 2 && !args[1].empty()) text_str = toString(args[1][0]);

		std::string json = "{\"coding\":[" + coding_json + "],\"text\":\"" + escapeJsonString(text_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "create") {
		std::string rt_str;
		if (args.size() >= 1 && !args[0].empty()) rt_str = toString(args[0][0]);

		std::string json = "{\"resourceType\":\"" + escapeJsonString(rt_str) + "\"}";
		yyjson_val *root = createOwnedDoc(owned_docs_, json);
		if (root) return {FPValue::FromJson(root)};
		return {};
	}

	if (name == "withProperty") {
		if (args.size() < 3) return {};
		std::string instance_json = "{}";
		if (!args[0].empty()) {
			const FPValue &inst = args[0][0];
			if (inst.type == FPValue::Type::JsonVal && inst.json_val) {
				char *s = yyjson_val_write(inst.json_val, 0, nullptr);
				if (s) { instance_json = s; free(s); }
			}
		}
		std::string prop_name;
		if (!args[1].empty()) prop_name = toString(args[1][0]);

		std::string value_json;
		if (!args[2].empty()) {
			const FPValue &val = args[2][0];
			FPValue::Type vt = effectiveType(val);
			if (vt == FPValue::Type::Boolean) {
				value_json = toBoolean(val) ? "true" : "false";
			} else if (vt == FPValue::Type::Integer) {
				char buf[64];
				std::snprintf(buf, sizeof(buf), "%lld", (long long)val.int_val);
				value_json = buf;
			} else if (vt == FPValue::Type::Decimal) {
				char buf[64];
				std::snprintf(buf, sizeof(buf), "%g", val.decimal_val);
				value_json = buf;
			} else if (val.type == FPValue::Type::JsonVal && val.json_val) {
				if (yyjson_is_bool(val.json_val)) {
					value_json = yyjson_get_bool(val.json_val) ? "true" : "false";
				} else {
					char *s = yyjson_val_write(val.json_val, 0, nullptr);
					if (s) { value_json = s; free(s); }
				}
			} else {
				value_json = "\"" + escapeJsonString(toString(val)) + "\"";
			}
		}

		if (instance_json.size() >= 2 && instance_json.back() == '}') {
			std::string new_json = instance_json.substr(0, instance_json.size() - 1);
			if (new_json.size() > 1) new_json += ",";
			new_json += "\"" + escapeJsonString(prop_name) + "\":" + value_json + "}";
			yyjson_val *root = createOwnedDoc(owned_docs_, new_json);
			if (root) return {FPValue::FromJson(root)};
		}
		return {};
	}

	if (name == "withExtension") {
		if (args.size() < 3) return {};
		std::string instance_json = "{}";
		if (!args[0].empty()) {
			const FPValue &inst = args[0][0];
			if (inst.type == FPValue::Type::JsonVal && inst.json_val) {
				char *s = yyjson_val_write(inst.json_val, 0, nullptr);
				if (s) { instance_json = s; free(s); }
			}
		}
		std::string ext_url;
		if (!args[1].empty()) ext_url = toString(args[1][0]);
		std::string ext_val;
		if (!args[2].empty()) ext_val = toString(args[2][0]);

		std::string ext_json = "{\"url\":\"" + escapeJsonString(ext_url) + "\",\"valueString\":\"" + escapeJsonString(ext_val) + "\"}";
		if (instance_json.size() >= 2 && instance_json.back() == '}') {
			std::string new_json = instance_json.substr(0, instance_json.size() - 1);
			if (new_json.size() > 1) new_json += ",";
			new_json += "\"extension\":[" + ext_json + "]}";
			yyjson_val *root = createOwnedDoc(owned_docs_, new_json);
			if (root) return {FPValue::FromJson(root)};
		}
		return {};
	}

	return {};
}

} // namespace fhirpath
