#define DUCKDB_EXTENSION_MAIN

#include "cql_extension.hpp"

// DuckDB 1.5.6 replaced the plain-string function-registration name with
// `Identifier` (duckdb/common/identifier.hpp). One source tree must build the
// 1.5.5, 1.5.6 and 2.0 bundles, so adapt at compile time instead of keeping
// divergent copies of this file.
#if __has_include("duckdb/common/identifier.hpp")
#define CQL_FN_IDENTIFIER(name) Identifier(name)
#else
#define CQL_FN_IDENTIFIER(name) (name)
#endif
#include "duckdb_compat.hpp"
#include "evaluation_request.hpp"
#include "evaluation_request_setters.hpp"
#include "cql/age.hpp"
#include "cql/aggregate.hpp"
#include "cql/boundary.hpp"
#include "cql/clinical.hpp"
#include "cql/datetime.hpp"
#include "cql/interval.hpp"
#include "cql/math.hpp"
#include "cql/logical.hpp"
#include "cql/quantity.hpp"
#include "cql/ratio.hpp"
#include "cql/valueset.hpp"
#include "yyjson.hpp"

#include "duckdb.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/types/value.hpp"
#include "duckdb/common/types/vector.hpp"
#include "duckdb/function/scalar_function.hpp"
#include <algorithm>
#include <memory>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <iomanip>
#include <limits>
#include <mutex>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <unordered_map>
#include <vector>
#if __cplusplus >= 201703L
#include <shared_mutex>
#else
// duckdb's re2 third_party dir appends a directory-scoped -std=c++11 that can
// land AFTER our target-level C++17 re-assert (last flag wins), so this TU may
// compile as C++11. std::shared_mutex is C++17-only; shim it with a pthread
// rwlock to stay flag-order-independent while keeping shared/exclusive
// concurrency semantics for the valueset cache.
#include <pthread.h>
namespace std {
class shared_mutex {
	pthread_rwlock_t rw_ = PTHREAD_RWLOCK_INITIALIZER;

public:
	void lock() {
		pthread_rwlock_wrlock(&rw_);
	}
	void unlock() {
		pthread_rwlock_unlock(&rw_);
	}
	void lock_shared() {
		pthread_rwlock_rdlock(&rw_);
	}
	void unlock_shared() {
		pthread_rwlock_unlock(&rw_);
	}
};
template <typename M>
class shared_lock {
	M &m_;

public:
	explicit shared_lock(M &m) : m_(m) {
		m_.lock_shared();
	}
	~shared_lock() {
		m_.unlock_shared();
	}
	shared_lock(const shared_lock &) = delete;
	shared_lock &operator=(const shared_lock &) = delete;
};
} // namespace std
#endif

namespace duckdb {

// =====================================================================
// Named constants for CQL datetime/duration calculations
// =====================================================================
static const std::string CQL_MIN_DATETIME = "0001-01-01T00:00:00.000+00:00";
static const std::string CQL_MAX_DATETIME = "9999-12-31T23:59:59.999+00:00";
static const std::string CQL_MIN_DATE = "0001-01-01";
static const std::string CQL_MAX_DATE = "9999-12-31";
static const std::string CQL_MIN_TIME = "T00:00:00.000";
static const std::string CQL_MAX_TIME = "T23:59:59.999";
static const std::string CQL_MIN_INTEGER = "-2147483648";
static const std::string CQL_MAX_INTEGER = "2147483647";
static const std::string CQL_MIN_LONG = "-9223372036854775808";
static const std::string CQL_MAX_LONG = "9223372036854775807";
static const std::string CQL_MIN_DECIMAL = "-99999999999999999999.99999999";
static const std::string CQL_MAX_DECIMAL = "99999999999999999999.99999999";

// =====================================================================
// Named constants for time unit conversions (replacing magic numbers)
// =====================================================================
static constexpr int64_t MS_PER_SECOND = 1000LL;
static constexpr int64_t MS_PER_MINUTE = 60000LL;
static constexpr int64_t MS_PER_HOUR = 3600000LL;
static constexpr int64_t MS_PER_DAY = 86400000LL;
static constexpr double DAYS_PER_YEAR = 365.25;
static constexpr double DAYS_PER_MONTH = 30.4375;

static int CqlDaysInMonth(int year, int month) {
	static const int dim[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	if (month < 1 || month > 12) {
		return 0;
	}
	if (month == 2 && (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0))) {
		return 29;
	}
	return dim[month];
}

static int64_t FloorDiv(int64_t a, int64_t b) {
	int64_t q = a / b;
	int64_t r = a % b;
	if (r != 0 && ((r > 0) != (b > 0))) {
		--q;
	}
	return q;
}

static cql::DateTimeValue AddCalendarMonths(const cql::DateTimeValue &value, int64_t months) {
	cql::DateTimeValue result = value;
	int64_t month_index = static_cast<int64_t>(value.year) * 12 + (value.month - 1) + months;
	int64_t year = FloorDiv(month_index, 12);
	int64_t month_zero = month_index - year * 12;
	result.year = static_cast<int32_t>(year);
	result.month = static_cast<int32_t>(month_zero + 1);
	result.day = std::min<int32_t>(value.day, CqlDaysInMonth(result.year, result.month));
	return result;
}

static int64_t DurationInCalendarMonths(const cql::DateTimeValue &start, const cql::DateTimeValue &end) {
	if (end < start) {
		return -DurationInCalendarMonths(end, start);
	}
	int64_t months = (static_cast<int64_t>(end.year) - start.year) * 12 + (end.month - start.month);
	if (AddCalendarMonths(start, months) > end) {
		--months;
	}
	return months;
}

static int64_t DurationInCalendarYears(const cql::DateTimeValue &start, const cql::DateTimeValue &end) {
	if (end < start) {
		return -DurationInCalendarYears(end, start);
	}
	int64_t years = static_cast<int64_t>(end.year) - start.year;
	if (AddCalendarMonths(start, years * 12) > end) {
		--years;
	}
	return years;
}

static int64_t ToEpochMillisForElapsed(const cql::DateTimeValue &value) {
	int64_t millis = value.to_epoch_millis();
	if (value.has_tz) {
		millis -= static_cast<int64_t>(value.tz_offset_minutes) * MS_PER_MINUTE;
	}
	return millis;
}

// CQL 1.5 §ToDateTime (and §DateTime): "If no timezone offset is supplied,
// the timezone offset of the evaluation request timestamp is assumed."  An
// offset-less operand in an elapsed-time calculation is therefore written in
// the evaluation zone, not an incomparable value: it takes the request
// offset, so `duration in hours between @2024-01-15T10:30:00 and
// @2024-01-15T10:30:00Z` is 0 instead of null, and an offset-bearing operand
// against an offset-less one no longer shifts by the offset (QA-D22-004 /
// QA-D22-005; Python `_assume_request_offset`).
static cql::DateTimeValue AssumeRequestOffset(cql::DateTimeValue value) {
	if (!value.has_tz) {
		value.has_tz = true;
		value.tz_offset_minutes = cql::evaluation_request_offset_minutes();
	}
	return value;
}

// Floor division for int64 (C++ integer division truncates toward zero).
static int64_t FloorDivInt64(int64_t a, int64_t b) {
	int64_t q = a / b;
	int64_t r = a % b;
	if (r != 0 && ((r < 0) != (b < 0))) {
		--q;
	}
	return q;
}

static cql::DateTimeValue AddYears(const cql::DateTimeValue &dt, int32_t years);
static cql::DateTimeValue AddMonths(const cql::DateTimeValue &dt, int32_t months);
static cql::DateTimeValue AddDays(const cql::DateTimeValue &dt, int64_t days);
static cql::DateTimeValue AddMilliseconds(const cql::DateTimeValue &dt, int64_t millis);

// =====================================================================
// CQL regex helpers
// =====================================================================
static bool CqlRegexHasReDoSRisk(const std::string &pattern) {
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

static bool CqlRegexAllowed(const std::string &pattern) {
	static constexpr size_t MAX_CQL_REGEX_LENGTH = 1000;
	return pattern.size() <= MAX_CQL_REGEX_LENGTH && !CqlRegexHasReDoSRisk(pattern);
}

static std::string NormalizeCqlRegex(const std::string &pattern) {
	static const std::string utf8_codepoint =
	    "(?:[\\x00-\\x7F]|[\\xC2-\\xDF][\\x80-\\xBF]|[\\xE0-\\xEF][\\x80-\\xBF]{2}|[\\xF0-\\xF4][\\x80-\\xBF]{3})";
	std::string normalized;
	bool in_bracket = false;
	for (size_t i = 0; i < pattern.size(); ++i) {
		if (pattern[i] == '\\' && i + 1 < pattern.size()) {
			normalized += pattern[i];
			normalized += pattern[i + 1];
			++i;
		} else if (pattern[i] == '[') {
			in_bracket = true;
			normalized += pattern[i];
		} else if (pattern[i] == ']') {
			in_bracket = false;
			normalized += pattern[i];
		} else if (pattern[i] == '.' && !in_bracket) {
			normalized += utf8_codepoint;
		} else {
			normalized += pattern[i];
		}
	}
	return normalized;
}

static cql::Optional<std::regex> CompileCqlRegex(const std::string &pattern) {
	if (!CqlRegexAllowed(pattern)) {
		return cql::NullOpt<std::regex>();
	}
	try {
		return cql::MakeOptional(std::regex(NormalizeCqlRegex(pattern), std::regex_constants::ECMAScript));
	} catch (const std::exception &) {
		return cql::NullOpt<std::regex>();
	}
}

static size_t NextUtf8Codepoint(const std::string &s, size_t pos) {
	if (pos >= s.size()) {
		return pos;
	}
	unsigned char c = static_cast<unsigned char>(s[pos]);
	if (c < 0x80) {
		return pos + 1;
	}
	if ((c & 0xE0) == 0xC0 && pos + 1 < s.size()) {
		return pos + 2;
	}
	if ((c & 0xF0) == 0xE0 && pos + 2 < s.size()) {
		return pos + 3;
	}
	if ((c & 0xF8) == 0xF0 && pos + 3 < s.size()) {
		return pos + 4;
	}
	return pos + 1;
}

static std::string CqlReplacementToStdRegex(const std::string &replacement) {
	std::string out;
	for (size_t i = 0; i < replacement.size(); ++i) {
		char c = replacement[i];
		if (c == '\\' && i + 1 < replacement.size()) {
			char next = replacement[i + 1];
			if (next == '$') {
				out += "$$";
			} else if (next == '\\') {
				out += "\\";
			} else {
				out += "\\";
				out += next;
			}
			++i;
		} else if (c == '$') {
			if (i + 1 < replacement.size() && std::isdigit(static_cast<unsigned char>(replacement[i + 1]))) {
				out += c;
			} else {
				out += "$$";
			}
		} else {
			out += c;
		}
	}
	return out;
}

static void CqlRegexMatchesFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat s_data, pattern_data;
	args.data[0].ToUnifiedFormat(count, s_data);
	args.data[1].ToUnifiedFormat(count, pattern_data);
	auto s_vals = UnifiedVectorFormat::GetData<string_t>(s_data);
	auto pattern_vals = UnifiedVectorFormat::GetData<string_t>(pattern_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto s_idx = s_data.sel->get_index(i);
		auto p_idx = pattern_data.sel->get_index(i);
		if (!s_data.validity.RowIsValid(s_idx) || !pattern_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto re = CompileCqlRegex(pattern_vals[p_idx].GetString());
		if (!re) {
			result_mask.SetInvalid(i);
			continue;
		}
		try {
			std::string input = s_vals[s_idx].GetString();
			result_data[i] = std::regex_search(input, *re);
		} catch (const std::exception &) {
			result_mask.SetInvalid(i);
		}
	}
}

static void CqlRegexReplaceMatchesFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat s_data, pattern_data, replacement_data;
	args.data[0].ToUnifiedFormat(count, s_data);
	args.data[1].ToUnifiedFormat(count, pattern_data);
	args.data[2].ToUnifiedFormat(count, replacement_data);
	auto s_vals = UnifiedVectorFormat::GetData<string_t>(s_data);
	auto pattern_vals = UnifiedVectorFormat::GetData<string_t>(pattern_data);
	auto replacement_vals = UnifiedVectorFormat::GetData<string_t>(replacement_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto s_idx = s_data.sel->get_index(i);
		auto p_idx = pattern_data.sel->get_index(i);
		auto r_idx = replacement_data.sel->get_index(i);
		if (!s_data.validity.RowIsValid(s_idx) || !pattern_data.validity.RowIsValid(p_idx) ||
		    !replacement_data.validity.RowIsValid(r_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto re = CompileCqlRegex(pattern_vals[p_idx].GetString());
		if (!re) {
			result_mask.SetInvalid(i);
			continue;
		}
		try {
			std::string input = s_vals[s_idx].GetString();
			auto replacement = CqlReplacementToStdRegex(replacement_vals[r_idx].GetString());
			auto replaced = std::regex_replace(input, *re, replacement);
			result_data[i] = StringVector::AddString(result, replaced);
		} catch (const std::exception &) {
			result_mask.SetInvalid(i);
		}
	}
}

static void CqlRegexSplitOnMatchesFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat s_data, pattern_data;
	args.data[0].ToUnifiedFormat(count, s_data);
	args.data[1].ToUnifiedFormat(count, pattern_data);
	auto s_vals = UnifiedVectorFormat::GetData<string_t>(s_data);
	auto pattern_vals = UnifiedVectorFormat::GetData<string_t>(pattern_data);
	auto &result_mask = fhir4ds_compat::validity(result);
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_null(count, false);
	idx_t total_size = 0;
	for (idx_t i = 0; i < count; i++) {
		auto s_idx = s_data.sel->get_index(i);
		auto p_idx = pattern_data.sel->get_index(i);
		if (!s_data.validity.RowIsValid(s_idx) || !pattern_data.validity.RowIsValid(p_idx)) {
			row_offsets[i] = total_size;
			row_counts[i] = 0;
			row_null[i] = true;
			continue;
		}
		std::string s = s_vals[s_idx].GetString();
		std::string pattern = pattern_vals[p_idx].GetString();
		row_offsets[i] = total_size;
		try {
			if (pattern.empty()) {
				size_t pos = 0;
				while (pos < s.size()) {
					size_t next = NextUtf8Codepoint(s, pos);
					ListVector::PushBack(result, Value(s.substr(pos, next - pos)));
					pos = next;
					total_size++;
				}
				row_counts[i] = total_size - row_offsets[i];
				continue;
			}
			auto re = CompileCqlRegex(pattern);
			if (!re) {
				row_counts[i] = 0;
				row_null[i] = true;
				continue;
			}
			size_t last = 0;
			for (std::sregex_iterator it(s.begin(), s.end(), *re), end; it != end; ++it) {
				const auto &match = *it;
				size_t pos = static_cast<size_t>(match.position());
				size_t len = static_cast<size_t>(match.length());
				ListVector::PushBack(result, Value(s.substr(last, pos - last)));
				total_size++;
				last = pos + len;
			}
			ListVector::PushBack(result, Value(s.substr(last)));
			total_size++;
			row_counts[i] = total_size - row_offsets[i];
		} catch (const std::exception &) {
			row_counts[i] = 0;
			row_null[i] = true;
		}
	}
	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
		if (row_null[i]) {
			result_mask.SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

// =====================================================================
// Helper: get current date for age calculations
// =====================================================================
static cql::DateTimeValue GetToday() {
	// The date of the evaluation request timestamp AT THE REQUEST OFFSET
	// (FHIR4-167): the fixed timestamp when one is set, else the live clock.
	// Never a local-time conversion.
	const auto c = fhir4ds::evaluation_now_components();
	cql::DateTimeValue today;
	today.year = c.year;
	today.month = static_cast<int32_t>(c.month);
	today.day = static_cast<int32_t>(c.day);
	return today;
}

// =====================================================================
// Macro for simple two-string-input → BIGINT functions
// =====================================================================
#define DEFINE_TWO_STR_BIGINT_UDF(FuncName, body)                                                                      \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat a_data, b_data;                                                                            \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                   \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                   \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                  \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<int64_t>(result);                                                       \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto a_idx = a_data.sel->get_index(i);                                                                     \
			auto b_idx = b_data.sel->get_index(i);                                                                     \
			if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {                            \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto a_str = a_vals[a_idx].GetString();                                                                    \
			auto b_str = b_vals[b_idx].GetString();                                                                    \
			auto a_dt = cql::DateTimeValue::parse(a_str);                                                              \
			auto b_dt = cql::DateTimeValue::parse(b_str);                                                              \
			if (!a_dt || !b_dt) {                                                                                      \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			body                                                                                                       \
		}                                                                                                              \
	}

// =====================================================================
// Macro for two-string-input → BOOLEAN functions
// =====================================================================
#define DEFINE_TWO_STR_BOOL_UDF(FuncName, body)                                                                        \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat a_data, b_data;                                                                            \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                   \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                   \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                  \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<bool>(result);                                                          \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto a_idx = a_data.sel->get_index(i);                                                                     \
			auto b_idx = b_data.sel->get_index(i);                                                                     \
			if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {                            \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto a_str = a_vals[a_idx].GetString();                                                                    \
			auto b_str = b_vals[b_idx].GetString();                                                                    \
			body                                                                                                       \
		}                                                                                                              \
	}

// =====================================================================
// Macro for one-string-input → VARCHAR functions
// =====================================================================
#define DEFINE_ONE_STR_STR_UDF(FuncName, body)                                                                         \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat a_data;                                                                                    \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                   \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<string_t>(result);                                                      \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto a_idx = a_data.sel->get_index(i);                                                                     \
			if (!a_data.validity.RowIsValid(a_idx)) {                                                                  \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto a_str = a_vals[a_idx].GetString();                                                                    \
			body                                                                                                       \
		}                                                                                                              \
	}

// =====================================================================
// Macro for two-string-input → VARCHAR functions
// =====================================================================
#define DEFINE_TWO_STR_STR_UDF(FuncName, body)                                                                         \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat a_data, b_data;                                                                            \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                   \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                   \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                  \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<string_t>(result);                                                      \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto a_idx = a_data.sel->get_index(i);                                                                     \
			auto b_idx = b_data.sel->get_index(i);                                                                     \
			if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {                            \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto a_str = a_vals[a_idx].GetString();                                                                    \
			auto b_str = b_vals[b_idx].GetString();                                                                    \
			body                                                                                                       \
		}                                                                                                              \
	}

// =====================================================================
// Age UDFs
// =====================================================================
// =====================================================================
// Datetime difference UDFs
// =====================================================================
DEFINE_TWO_STR_BIGINT_UDF(DifferenceInYearsFunc, {
	auto years = cql::AgeCalculator::diff_years(*a_dt, *b_dt);
	if (!years) {
		result_mask.SetInvalid(i);
	} else {
		result_data[i] = *years;
	}
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInMonthsFunc, {
	auto months = cql::AgeCalculator::diff_months(*a_dt, *b_dt);
	if (!months) {
		result_mask.SetInvalid(i);
	} else {
		result_data[i] = *months;
	}
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInDaysFunc, {
	auto days_diff = cql::AgeCalculator::diff_days(*a_dt, *b_dt);
	if (!days_diff) {
		result_mask.SetInvalid(i);
	} else {
		result_data[i] = *days_diff;
	}
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInHoursFunc, {
	// CQL §8.7: count hour boundaries crossed, not truncated elapsed hours.
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = FloorDivInt64(ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)), MS_PER_HOUR) -
	                 FloorDivInt64(ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt)), MS_PER_HOUR);
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInMinutesFunc, {
	// CQL §8.7: count minute boundaries crossed, not truncated elapsed minutes.
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = FloorDivInt64(ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)), MS_PER_MINUTE) -
	                 FloorDivInt64(ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt)), MS_PER_MINUTE);
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInSecondsFunc, {
	// CQL §8.7: count second boundaries crossed, not truncated elapsed seconds.
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = FloorDivInt64(ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)), MS_PER_SECOND) -
	                 FloorDivInt64(ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt)), MS_PER_SECOND);
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInWeeksFunc, {
	auto days = cql::AgeCalculator::diff_days(*a_dt, *b_dt);
	if (!days) {
		result_mask.SetInvalid(i);
	} else {
		result_data[i] = *days / 7;
	}
})

DEFINE_TWO_STR_BIGINT_UDF(DifferenceInMillisecondsFunc, {
	result_data[i] = ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                 ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt));
})

DEFINE_TWO_STR_BIGINT_UDF(WeeksBetweenFunc, {
	// CQL §16.14: WeeksBetween counts *complete* 7-day periods.
	int64_t ms_diff = ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                  ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt));
	result_data[i] = ms_diff / (MS_PER_DAY * 7);
})

DEFINE_TWO_STR_BIGINT_UDF(MillisecondsBetweenFunc, {
	result_data[i] = ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                 ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt));
})

// date_diff equivalents (match Python's DaysBetween/MonthsBetween/etc. macros)
DEFINE_TWO_STR_BIGINT_UDF(YearsBetweenFunc, {
	// CQL §16.14: YearsBetween counts *complete* calendar years, not raw year subtraction.
	result_data[i] = DurationInCalendarYears(*a_dt, *b_dt);
})

DEFINE_TWO_STR_BIGINT_UDF(MonthsBetweenFunc, {
	// CQL §16.14: MonthsBetween counts *complete* months, not calendar boundary crossings.
	result_data[i] = DurationInCalendarMonths(*a_dt, *b_dt);
})

DEFINE_TWO_STR_BIGINT_UDF(DaysBetweenFunc, {
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = (ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                  ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt))) / MS_PER_DAY;
})

DEFINE_TWO_STR_BIGINT_UDF(HoursBetweenFunc, {
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = (ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                  ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt))) / MS_PER_HOUR;
})

DEFINE_TWO_STR_BIGINT_UDF(MinutesBetweenFunc, {
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = (ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                  ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt))) / MS_PER_MINUTE;
})

DEFINE_TWO_STR_BIGINT_UDF(SecondsBetweenFunc, {
	// An offset-less operand takes the evaluation-request offset
	// (AssumeRequestOffset), never null.
	result_data[i] = (ToEpochMillisForElapsed(AssumeRequestOffset(*b_dt)) -
	                  ToEpochMillisForElapsed(AssumeRequestOffset(*a_dt))) / MS_PER_SECOND;
})

// =====================================================================
// Interval UDFs
// =====================================================================
static bool BoundLooksLikeDateTime(const cql::BoundValue &bound) {
	if (bound.dt_val && bound.dt_val->has_time) {
		return true;
	}
	return bound.raw_str.find('T') != std::string::npos || bound.raw_str.find(' ') != std::string::npos;
}

static const cql::BoundValue *PeerBoundForSentinel(const cql::Interval &iv) {
	// The peer of a null closed bound is the opposite non-null bound.
	if (iv.high) {
		return &*iv.high;
	}
	if (iv.low) {
		return &*iv.low;
	}
	return nullptr;
}

static std::string QuantitySentinelJson(double value, const std::string &unit) {
	std::ostringstream oss;
	oss << "{\"value\":" << value << ",\"unit\":\"" << unit << "\"}";
	return oss.str();
}

static std::string MinimumForIntervalPointType(const cql::Interval &iv) {
	switch (iv.bound_type) {
	case cql::BoundType::Integer: {
		// §9.14 Start: Long point type (peer beyond int32; authored L-ness is
		// erased at translation) sentinels at int64 min (reference MIN_LONG).
		const auto *peer = PeerBoundForSentinel(iv);
		if (peer && peer->int_val &&
		    (*peer->int_val > std::numeric_limits<int32_t>::max() ||
		     *peer->int_val < std::numeric_limits<int32_t>::min())) {
			return CQL_MIN_LONG;
		}
		return CQL_MIN_INTEGER;
	}
	case cql::BoundType::Decimal:
		return CQL_MIN_DECIMAL;
	case cql::BoundType::DateTime:
		if (iv.high && BoundLooksLikeDateTime(*iv.high)) {
			return CQL_MIN_DATETIME;
		}
		if (iv.low && BoundLooksLikeDateTime(*iv.low)) {
			return CQL_MIN_DATETIME;
		}
		return CQL_MIN_DATE;
	case cql::BoundType::Time:
		return CQL_MIN_TIME;
	case cql::BoundType::Quantity: {
		// Reference Interval.start getter: Quantity(MIN_DECIMAL, unit).
		const auto *peer = PeerBoundForSentinel(iv);
		if (peer && peer->qty_numeric) {
			return QuantitySentinelJson(-99999999999999999999.99999999, peer->qty_unit);
		}
		return "";
	}
	}
	return "";
}

static std::string MaximumForIntervalPointType(const cql::Interval &iv) {
	switch (iv.bound_type) {
	case cql::BoundType::Integer: {
		// §9.15 End: Long point type sentinels at int64 max (reference MAX_LONG).
		const auto *peer = PeerBoundForSentinel(iv);
		if (peer && peer->int_val &&
		    (*peer->int_val > std::numeric_limits<int32_t>::max() ||
		     *peer->int_val < std::numeric_limits<int32_t>::min())) {
			return CQL_MAX_LONG;
		}
		return CQL_MAX_INTEGER;
	}
	case cql::BoundType::Decimal:
		return CQL_MAX_DECIMAL;
	case cql::BoundType::DateTime:
		if (iv.low && BoundLooksLikeDateTime(*iv.low)) {
			return CQL_MAX_DATETIME;
		}
		if (iv.high && BoundLooksLikeDateTime(*iv.high)) {
			return CQL_MAX_DATETIME;
		}
		return CQL_MAX_DATE;
	case cql::BoundType::Time:
		return CQL_MAX_TIME;
	case cql::BoundType::Quantity: {
		// Reference Interval.end getter: Quantity(MAX_DECIMAL, unit).
		const auto *peer = PeerBoundForSentinel(iv);
		if (peer && peer->qty_numeric) {
			return QuantitySentinelJson(99999999999999999999.99999999, peer->qty_unit);
		}
		return "";
	}
	}
	return "";
}

// FHIR4-41: peer-aware interval bound (Start/End).
//
// CQL 1.5 §19.30 Starts / §19.13 Ends route boundary determination through
// §9.14 Start / §9.15 End, and `Interval<T>` is satisfied by BOTH operands — so
// an operand whose own bounds are ALL null (a closed `Interval[null, null]`)
// still resolves to the point-type extremum, with `T` supplied by the PEER
// interval. Registered twice per direction:
//   intervalStart(interval)                  — own bounds only (unchanged)
//   intervalStartWithPeer(interval, peer)    — peer infers the point type
// Mirrors fhir4ds/cql/duckdb/udf/interval.py::intervalStartWithPeer /
// intervalEndWithPeer, which remain the desktop conformance authority (both
// names are in `_PYTHON_PREFERRED_CPP_CONFLICTS`).
// Point-type inference from the PEER interval (FHIR4-41).
//
// An `Interval<T>` type argument is satisfied by BOTH operands of
// `starts`/`ends`, so an operand whose OWN bounds are all null
// (`Interval[null, null]`) still has a point type — the peer's. Returns
// empty when there is nothing to infer from (no peer, or an all-null peer,
// i.e. Interval<Any>).
static std::string SentinelFromPeer(const cql::Interval *peer, bool want_start) {
	if (peer == nullptr || (!peer->low && !peer->high)) {
		return std::string();
	}
	// Match the Python authority's sample preference (LOW before HIGH in
	// `_peer_point_type_sample`) so both engines derive the point type from the
	// same bound. `Minimum/MaximumForIntervalPointType` read the OPPOSITE bound
	// of the interval they are given (PeerBoundForSentinel prefers `high`), so
	// the sample is planted in `high` for both directions.
	cql::Interval sample;
	sample.bound_type = peer->bound_type;
	if (peer->low) {
		sample.high = peer->low;
	} else {
		sample.low = peer->high;
	}
	return want_start ? MinimumForIntervalPointType(sample) : MaximumForIntervalPointType(sample);
}

static std::string SentinelForNullBound(const cql::Interval &iv, const cql::Interval *peer,
                                        bool want_start) {
	// Both bounds null: this operand carries no point type of its own, so the
	// type comes from the peer (FHIR4-41). Before that card this returned
	// empty unconditionally, which made the no-Python surface answer NULL where
	// the Python authority answers the point-type extremum.
	if (want_start ? !iv.high : !iv.low) {
		return SentinelFromPeer(peer, want_start);
	}
	std::string sentinel = want_start ? MinimumForIntervalPointType(iv) : MaximumForIntervalPointType(iv);
	if (!sentinel.empty() || peer == nullptr) {
		return sentinel;
	}
	// The peer must carry a real bound: an all-null peer has no point type
	// either (Interval<Any>), so the result stays unknown.
	return SentinelFromPeer(peer, want_start);
}

static bool TryClosedTextBound(const string_t &text, bool want_start, Vector &result, string_t &value) {
	using namespace duckdb_yyjson;
	if (text.GetSize() == 0 || text.GetData()[0] != '{') {
		return false;
	}
	// Return the authored endpoint of an explicitly or implicitly closed interval.
	// This is also the common FHIR Period path, which requires no point parsing.
	std::unique_ptr<yyjson_doc, decltype(&yyjson_doc_free)> doc(
	    yyjson_read(text.GetData(), text.GetSize(), 0), yyjson_doc_free);
	if (!doc) {
		return false;
	}
	auto root = yyjson_doc_get_root(doc.get());
	auto closed = yyjson_obj_get(root, want_start ? "lowClosed" : "highClosed");
	auto bound = yyjson_obj_get(root, want_start ? "low" : "high");
	if (!bound || yyjson_is_null(bound)) {
		bound = yyjson_obj_get(root, want_start ? "start" : "end");
	}
	bool found = (!closed || yyjson_is_true(closed)) && yyjson_is_str(bound) &&
	             !yyjson_equals_str(bound, "__null__");
	if (found) {
		value = StringVector::AddString(result, yyjson_get_str(bound), yyjson_get_len(bound));
	}
	return found;
}

// Serialize the closed uncertainty Interval[low, high] that §Start/§End
// return for an OPEN null boundary.  Every bound is serialized the way
// `Interval::to_json` (what intervalFromBounds emits) serializes it: an
// Integer, Long or Decimal bound is the QUOTED point text; a Quantity bound
// is the canonical Quantity object (value/unit/code/system,
// `quantity_json_for_bound`), so the point-type extremum carries the same
// shape as the authored boundary beside it.
static std::string EscapeJsonString(const std::string &value);

static std::string UncertaintyIntervalJson(const std::string &low_text, const std::string &high_text) {
	auto bound_json = [](const std::string &text) -> std::string {
		if (!text.empty() && text.front() == '{') {
			auto bound = cql::BoundValue::from_string(text);
			return bound ? bound->raw_str : text;
		}
		return "\"" + EscapeJsonString(text) + "\"";
	};
	return "{\"low\": " + bound_json(low_text) + ", \"high\": " + bound_json(high_text) +
	       ", \"lowClosed\": true, \"highClosed\": true}";
}

static void IntervalBoundFunc(DataChunk &args, ExpressionState &state, Vector &result, bool want_start) {
	idx_t count = args.size();
	const bool has_peer = args.ColumnCount() > 1;
	UnifiedVectorFormat iv_data;
	args.data[0].ToUnifiedFormat(count, iv_data);
	auto intervals = UnifiedVectorFormat::GetData<string_t>(iv_data);
	UnifiedVectorFormat peer_data;
	const string_t *peers = nullptr;
	if (has_peer) {
		args.data[1].ToUnifiedFormat(count, peer_data);
		peers = UnifiedVectorFormat::GetData<string_t>(peer_data);
	}

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = iv_data.sel->get_index(i);
		if (!iv_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (TryClosedTextBound(intervals[idx], want_start, result, result_data[i])) {
			continue;
		}
		auto text = intervals[idx].GetString();
		if (text.empty() || text.front() != '{') {
			const auto first = text.find_first_not_of(" \t\r\n");
			if (first == std::string::npos) {
				result_mask.SetInvalid(i);
				continue;
			}
			text = text.substr(first, text.find_last_not_of(" \t\r\n") - first + 1);
			if (text.front() != '{') {
				// The desktop helpers accept numeric and date-like scalar
				// spellings as direct values; other scalars are not intervals.
				static const std::regex point(
				    R"(^(?:[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?)?)?(?:[+-][0-9]{2}:[0-9]{2}|Z)?|-?[0-9]+(?:\.[0-9]+)?)$)");
				if (std::regex_match(text, point)) {
					result_data[i] = StringVector::AddString(result, text);
				} else {
					result_mask.SetInvalid(i);
				}
				continue;
			}
		}
		auto iv = cql::Interval::parse(text);
		if (!iv) {
			result_mask.SetInvalid(i);
			continue;
		}
		const bool bound_missing = want_start ? !iv->low : !iv->high;
		if (!bound_missing) {
			auto bound = iv->accessor_string(want_start);
			if (bound.empty()) {
				result_mask.SetInvalid(i);
			} else {
				result_data[i] = StringVector::AddString(result, bound);
			}
			continue;
		}
		const bool closed = want_start ? iv->low_closed : iv->high_closed;
		if (!closed) {
			// CQL §Start / §End: an OPEN null boundary is an UNCERTAINTY from
			// the point-type extremum to the other boundary (determined with the
			// other accessor's semantics): `start of Interval(null, 5]` is
			// Interval[-2147483648, 5], `end of Interval(1, null)` is
			// Interval[2, 2147483647].  When the other boundary is itself an
			// open null (a nested uncertainty) or the point type is unknown,
			// the result stays unknown.  Mirrors Python `_open_null_start_uncertainty`
			// / `_open_null_end_uncertainty`.
			const bool other_closed = want_start ? iv->high_closed : iv->low_closed;
			const bool other_missing = want_start ? !iv->high : !iv->low;
			if (other_missing && !other_closed) {
				result_mask.SetInvalid(i);
				continue;
			}
			std::string extremum;
			std::string other;
			if (other_missing) {
				cql::Optional<cql::Interval> peer_only;
				const cql::Interval *peer_only_ptr = nullptr;
				if (has_peer) {
					auto peer_idx = peer_data.sel->get_index(i);
					if (peer_data.validity.RowIsValid(peer_idx)) {
						peer_only = cql::Interval::parse(peers[peer_idx].GetString());
					}
				}
				if (peer_only) {
					peer_only_ptr = &*peer_only;
				}
				extremum = SentinelForNullBound(*iv, peer_only_ptr, want_start);
				other = SentinelForNullBound(*iv, peer_only_ptr, !want_start);
			} else {
				extremum = SentinelForNullBound(*iv, nullptr, want_start);
				other = iv->accessor_string(!want_start);
			}
			if (extremum.empty() || other.empty()) {
				result_mask.SetInvalid(i);
				continue;
			}
			const std::string uncertainty =
			    want_start ? UncertaintyIntervalJson(extremum, other) : UncertaintyIntervalJson(other, extremum);
			result_data[i] = StringVector::AddString(result, uncertainty);
			continue;
		}
		cql::Optional<cql::Interval> peer_iv;
		if (has_peer) {
			auto peer_idx = peer_data.sel->get_index(i);
			if (peer_data.validity.RowIsValid(peer_idx)) {
				peer_iv = cql::Interval::parse(peers[peer_idx].GetString());
			}
		}
		const cql::Interval *peer_ptr = nullptr;
		if (peer_iv) {
			peer_ptr = &*peer_iv;
		}
		auto sentinel = SentinelForNullBound(*iv, peer_ptr, want_start);
		if (sentinel.empty()) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, sentinel);
		}
	}
}

static void IntervalStartFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	IntervalBoundFunc(args, state, result, true);
}

static void IntervalStartWithPeerFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	IntervalBoundFunc(args, state, result, true);
}

static void IntervalEndFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	IntervalBoundFunc(args, state, result, false);
}

static void IntervalEndWithPeerFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	IntervalBoundFunc(args, state, result, false);
}

static void IntervalWidthFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat iv_data;
	args.data[0].ToUnifiedFormat(count, iv_data);
	auto intervals = UnifiedVectorFormat::GetData<string_t>(iv_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = iv_data.sel->get_index(i);
		if (!iv_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto iv = cql::Interval::parse(intervals[idx].GetString());
		if (!iv) {
			result_mask.SetInvalid(i);
			continue;
		}
		// An interval with no bound at all (Interval[null, null]) has no
		// point type to reject: its width is null (CQL §Width; the parsed
		// type defaults to DateTime), as on the Python engine (QA-D22-012).
		if ((iv->low || iv->high) &&
		    (iv->bound_type == cql::BoundType::DateTime || iv->bound_type == cql::BoundType::Time)) {
			throw InvalidInputException("Width is not defined for DateTime or Time intervals");
		}
		auto width = iv->width_string();
		if (!width) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, *width);
		}
	}
}

static bool LooksDateTimeLikeBound(const std::string &value) {
	return value.find('-') != std::string::npos || value.find('T') != std::string::npos ||
	       value.find(':') != std::string::npos;
}

static bool LooksFourDigitYear(const std::string &value) {
	if (value.size() != 4) {
		return false;
	}
	return std::all_of(value.begin(), value.end(), [](unsigned char c) { return std::isdigit(c); });
}

static cql::Optional<cql::BoundValue> DateTimeBoundFromString(const std::string &value) {
	auto dt = cql::DateTimeValue::parse(value);
	if (!dt) {
		return cql::NullOpt<cql::BoundValue>();
	}
	cql::BoundValue bound;
	bound.type = dt->is_time ? cql::BoundType::Time : cql::BoundType::DateTime;
	bound.dt_val = dt;
	bound.raw_str = value;
	return cql::Optional<cql::BoundValue>(bound);
}

static cql::Optional<cql::BoundValue> ParseIntervalBoundWithPeer(const std::string &value, bool peer_is_datetime) {
	if (peer_is_datetime && LooksFourDigitYear(value)) {
		auto dt_bound = DateTimeBoundFromString(value);
		if (dt_bound) {
			return dt_bound;
		}
	}
	return cql::BoundValue::from_string(value);
}

// DuckDB renders CAST(<TIMESTAMP> AS VARCHAR) space-separated with trailing
// fractional zeros dropped ('2026-01-01 00:00:00'), so an interval bound built
// from a TIMESTAMP parameter silently reads as SECOND precision even though the
// value carries milliseconds. The space separator is a reliable marker of that
// rendering (CQL never writes it), and the Python authority restores the
// authored form at interval construction
// (fhir4ds/cql/duckdb/udf/interval.py::_normalize_timestamp_bound), so the
// two engines build the same interval from the same bound. Without this every
// TIMESTAMP-derived bound compares as a second against a millisecond peer and
// the overlap lands in the uncertainty branch (FHIR4-47).
static std::string NormalizeTimestampBoundText(const std::string &value) {
	if (value.size() < 19 || value[4] != '-' || value[7] != '-' || value[10] != ' ' ||
	    value[13] != ':' || value[16] != ':') {
		return value;
	}
	std::string out = value;
	out[10] = 'T';
	if (out.size() == 19 || out[19] != '.') {
		out.insert(19, ".000");
	}
	return out;
}

enum class CqlTriBool { KnownFalse, KnownTrue, Unknown, NotApplicable };

// CQL §19.22 Overlaps: neither interval ends before the other starts. Evaluated
// with the SAME precision- and offset-aware bound ordering the rest of the
// interval family uses (cql::compare_bounds_nullable), which is also what the
// Python authority does (udf/interval.py::intervalOverlaps ->
// _precision_aware_compare):
//
//   overlap = (high(left) cmp low(right) per closedness) AND
//             (high(right) cmp low(left) per closedness)
//
// This replaces a per-bound uncertainty-RANGE model that expanded each bound to
// [value, high-boundary-of-its-precision] and asked whether the ranges provably
// touched. That model reported NULL whenever two SAME-precision bounds landed on
// the same day/month/year — `Interval[@2026-01-01, @2026-01-01] overlaps
// Interval[@2026-01-01, @2026-12-31]` is plainly TRUE, but every point of the
// left interval could be anywhere in Jan 1, so the range test could never prove
// it (FHIR4-47). The pairwise test collapses to the authored values at their
// shared precision; mixed precision keeps its uncertainty except for a
// second-precision bound beside a millisecond one, which compare_bounds_nullable
// reads as one combined precision (CQL 1.4,
// DateTimeIncludedInNoMillisecondsTrue). TIME bounds never reach here
// (they are not DateTime bounds) and keep the §Time AMUX-171 semantics in
// Interval::overlaps.
static CqlTriBool DateTimeOverlapsTriState(const cql::Interval &left, const cql::Interval &right) {
	if (!left.low || !left.high || !right.low || !right.high) {
		return CqlTriBool::NotApplicable;
	}
	if (left.low->type != cql::BoundType::DateTime || left.high->type != cql::BoundType::DateTime ||
	    right.low->type != cql::BoundType::DateTime || right.high->type != cql::BoundType::DateTime) {
		return CqlTriBool::NotApplicable;
	}

	auto left_ends_at_or_after_right_start = cql::compare_bounds_nullable(*left.high, *right.low);
	auto right_ends_at_or_after_left_start = cql::compare_bounds_nullable(*right.high, *left.low);
	// Residual path (operands outside Interval::reference_applies, e.g. a
	// Date bound beside a DateTime one - a deliberate non-goal, AMUX-287):
	// ANY uncertain bound pair makes the whole relationship uncertain.  For
	// finite temporal bounds of one kind the caller has already taken the
	// CQL 1.5 path, where a known-false side DOES decide a three-valued and.
	if (!left_ends_at_or_after_right_start || !right_ends_at_or_after_left_start) {
		return CqlTriBool::Unknown;
	}
	const int left_end_cmp = *left_ends_at_or_after_right_start;
	const bool left_overlaps_forward =
	    left.high_closed && right.low_closed ? left_end_cmp >= 0 : left_end_cmp > 0;
	if (!left_overlaps_forward) {
		return CqlTriBool::KnownFalse;
	}
	const int right_end_cmp = *right_ends_at_or_after_left_start;
	const bool right_overlaps_backward =
	    right.high_closed && left.low_closed ? right_end_cmp >= 0 : right_end_cmp > 0;
	if (!right_overlaps_backward) {
		return CqlTriBool::KnownFalse;
	}
	return CqlTriBool::KnownTrue;
}

static bool IncomparableQuantityEndpoint(const cql::Optional<cql::BoundValue> &left,
                                         const cql::Optional<cql::BoundValue> &right) {
	if (!left || !right) {
		return false;
	}
	if (left->type != cql::BoundType::Quantity && right->type != cql::BoundType::Quantity) {
		return false;
	}
	return left->compare(*right) == -2;
}

static bool IntervalOverlapsQuantityUnknown(const cql::Interval &left, const cql::Interval &right) {
	return IncomparableQuantityEndpoint(right.high, left.low) ||
	       IncomparableQuantityEndpoint(left.high, right.low);
}

static bool IntervalContainsPointQuantityUnknown(const cql::Interval &interval, const cql::BoundValue &point) {
	cql::Optional<cql::BoundValue> point_value(point);
	return IncomparableQuantityEndpoint(interval.low, point_value) ||
	       IncomparableQuantityEndpoint(interval.high, point_value);
}

static bool IntervalIncludesQuantityUnknown(const cql::Interval &container, const cql::Interval &contained) {
	return IncomparableQuantityEndpoint(container.low, contained.low) ||
	       IncomparableQuantityEndpoint(container.high, contained.high);
}

static bool interval_open_null_uncertain(const cql::Interval &iv);

static void IntervalContainsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		// CQL §19.3 Contains: "If the first argument is null, the result
		// is false. If the second argument is null, the result is null."
		// Null first arg short-circuits to false BEFORE null second arg
		// short-circuits to null.
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_data[i] = false;
			continue;
		}
		if (!b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto a_str = a_vals[a_idx].GetString();
		auto b_str = b_vals[b_idx].GetString();
		auto iv = cql::Interval::parse(a_str);
		if (!iv || a_str.empty() || a_str.front() != '{') {
			result_mask.SetInvalid(i);
			continue;
		}
		cql::Optional<bool> contained;
		if (cql::is_json_interval(b_str)) {
			auto other = cql::Interval::parse(b_str);
			if (other) {
				contained = iv->includes_nullable(*other);
			}
		} else {
			auto point = cql::parse_point_value(b_str);
			if (point && point->type == cql::BoundType::Integer && iv->bound_type == cql::BoundType::DateTime &&
			    b_str.size() == 4) {
				point = cql::BoundValue::from_interval_bound_string(b_str);
			}
			if (point) {
				contained = iv->contains_point_nullable(*point);
			}
		}
		if (contained) {
			result_data[i] = *contained;
		} else {
			result_mask.SetInvalid(i);
		}
	}
}


// CQL §2/§9.14/§9.15: a null bound with an OPEN boundary flag is UNKNOWN
// (Start/End return null); a null CLOSED bound is unbounded. Relationship
// predicates evaluate through Start/End, so open null bounds make the
// result uncertain -> NULL (mirrors Python _open_null_bound_uncertain;
// CMS133 prevalenceInterval [recorded, null) vs surgery).
static bool interval_open_null_uncertain(const cql::Interval &iv) {
	if (!iv.low.has_value() && !iv.low_closed) {
		return true;
	}
	if (!iv.high.has_value() && !iv.high_closed) {
		return true;
	}
	return false;
}

DEFINE_TWO_STR_BOOL_UDF(IntervalProperlyContainsFunc, {
	auto iv = cql::Interval::parse(a_str);
	if (!iv) {
		result_data[i] = false;
		continue;
	}
	// An OPEN null bound is unbounded-but-unknown, so the relationship is
	// uncertain: SQL NULL, matching Python intervalProperlyContains. Without
	// this the two engines disagreed (review REV-002).
	if (interval_open_null_uncertain(*iv)) {
		result_mask.SetInvalid(i);
		continue;
	}
	if (cql::is_json_interval(b_str)) {
		auto other = cql::Interval::parse(b_str);
		if (other && interval_open_null_uncertain(*other)) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (other && IntervalIncludesQuantityUnknown(*iv, *other)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = other ? iv->properly_includes(*other) : false;
	} else {
		auto point = cql::parse_point_value(b_str);
		if (point && IntervalContainsPointQuantityUnknown(*iv, *point)) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (!point) {
			result_data[i] = false;
			continue;
		}
		auto res = iv->properly_contains_point_nullable(*point);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = *res;
	}
})

static void IntervalOverlapsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto iv1 = cql::Interval::parse(a_vals[a_idx].GetString());
		auto iv2 = cql::Interval::parse(b_vals[b_idx].GetString());
		if (!iv1 || !iv2) {
			result_data[i] = false;
			continue;
		}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
		// AMUX-287: finite temporal bounds use the CQL 1.5 definition - Start
		// and End (successor/predecessor of an open bound at its own precision,
		// §9.28/§9.5) compared down to the coarser precision (§8.3), combined
		// three-valued (§5).  The authored-bound closure rule below stays for
		// the shapes this does not cover.
		if (iv1->reference_applies(*iv2)) {
			auto overlaps = iv1->overlaps_nullable(*iv2);
			if (!overlaps) {
				result_mask.SetInvalid(i);
			} else {
				result_data[i] = *overlaps;
			}
			continue;
		}
		auto tri = DateTimeOverlapsTriState(*iv1, *iv2);
		if (tri == CqlTriBool::Unknown) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (tri == CqlTriBool::NotApplicable && IntervalOverlapsQuantityUnknown(*iv1, *iv2)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = tri == CqlTriBool::NotApplicable ? iv1->overlaps(*iv2) : tri == CqlTriBool::KnownTrue;
	}
}

DEFINE_TWO_STR_BOOL_UDF(IntervalBeforeFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
	result_data[i] = (iv1 && iv2) ? iv1->before(*iv2) : false;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalAfterFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
	result_data[i] = (iv1 && iv2) ? iv1->after(*iv2) : false;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalMeetsFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
	auto res = iv1->meets_nullable(*iv2);
	if (!res) {
		result_mask.SetInvalid(i);
		continue;
	}
	result_data[i] = *res;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalIncludesFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	auto included = iv1 && iv2 && a_str.front() == '{' && b_str.front() == '{'
	                    ? iv1->includes_nullable(*iv2) : cql::NullOpt<bool>();
	if (included) {
		result_data[i] = *included;
	} else {
		result_mask.SetInvalid(i);
	}
})

DEFINE_TWO_STR_BOOL_UDF(IntervalIncludedInFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
	// AMUX-287: included in is includes with the arguments swapped, through
	// the same nullable path.  For finite temporal bounds of one kind that is
	// the CQL 1.5 §9.13 definition via Start/End and §8.3 comparisons.
	if (iv1 && iv2 && !iv1->reference_applies(*iv2)) {
		// Operands outside that path keep the prior behaviour, including
		// Date-beside-DateTime operands, which are a deliberate non-goal
		// (Joel 2026-12-18): corresponding bounds that are equal in value but
		// written to different precisions stay NULL (the pre-1.4
		// DateTimeIncludedInNull rule), except seconds beside milliseconds.
		if (iv1->low && iv2->low && iv1->low->dt_val && iv2->low->dt_val &&
		    iv1->low->compare(*iv2->low) == 0 && iv1->low->dt_val->precision != iv2->low->dt_val->precision) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (iv1->high && iv2->high && iv1->high->dt_val && iv2->high->dt_val &&
		    iv1->high->compare(*iv2->high) == 0 && iv1->high->dt_val->precision != iv2->high->dt_val->precision) {
			result_mask.SetInvalid(i);
			continue;
		}
		// ... and so does the boolean tail those operands had.
		result_data[i] = iv2->includes(*iv1);
		continue;
	}
	auto included = iv2->includes_nullable(*iv1);
	if (included) {
		result_data[i] = *included;
	} else {
		result_mask.SetInvalid(i);
	}
})

DEFINE_TWO_STR_BOOL_UDF(IntervalProperlyIncludesFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
	result_data[i] = (iv1 && iv2) ? iv1->properly_includes(*iv2) : false;
})

static void IntervalProperlyIncludedInFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto iv1 = cql::Interval::parse(a_vals[a_idx].GetString());
		if (!iv1) {
			result_mask.SetInvalid(i);
			continue;
		}
		// Open null bounds make the relationship uncertain (SQL NULL), matching
		// Python intervalProperlyIncludedIn — the engines disagreed before
		// (review REV-002).
		if (interval_open_null_uncertain(*iv1)) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (!b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto iv2 = cql::Interval::parse(b_vals[b_idx].GetString());
		if (!iv2) {
			result_data[i] = false;
			continue;
		}
		if (interval_open_null_uncertain(*iv2)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = iv2->properly_includes(*iv1);
	}
}

DEFINE_TWO_STR_BOOL_UDF(IntervalOverlapsBeforeFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
		// AMUX-287: finite temporal bounds of one kind follow the CQL 1.5
		// definition through Start/End (§9.28/§9.5) and §8.3 comparisons.
		if (iv1->reference_applies(*iv2)) {
			auto related = iv1->overlaps_before_nullable(*iv2);
			if (!related) {
				result_mask.SetInvalid(i);
			} else {
				result_data[i] = *related;
			}
			continue;
		}
	if (iv1 && iv2) {
		auto tri = DateTimeOverlapsTriState(*iv1, *iv2);
		if (tri == CqlTriBool::Unknown) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (tri == CqlTriBool::KnownFalse) {
			result_data[i] = false;
			continue;
		}
		if (tri == CqlTriBool::NotApplicable && IntervalOverlapsQuantityUnknown(*iv1, *iv2)) {
			result_mask.SetInvalid(i);
			continue;
		}
	}
	result_data[i] = (iv1 && iv2) ? iv1->overlaps_before(*iv2) : false;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalOverlapsAfterFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
		// AMUX-287: finite temporal bounds of one kind follow the CQL 1.5
		// definition through Start/End (§9.28/§9.5) and §8.3 comparisons.
		if (iv1->reference_applies(*iv2)) {
			auto related = iv1->overlaps_after_nullable(*iv2);
			if (!related) {
				result_mask.SetInvalid(i);
			} else {
				result_data[i] = *related;
			}
			continue;
		}
	if (iv1 && iv2) {
		auto tri = DateTimeOverlapsTriState(*iv1, *iv2);
		if (tri == CqlTriBool::Unknown) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (tri == CqlTriBool::KnownFalse) {
			result_data[i] = false;
			continue;
		}
		if (tri == CqlTriBool::NotApplicable && IntervalOverlapsQuantityUnknown(*iv1, *iv2)) {
			result_mask.SetInvalid(i);
			continue;
		}
	}
	result_data[i] = (iv1 && iv2) ? iv1->overlaps_after(*iv2) : false;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalMeetsBeforeFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
	auto res = iv1->meets_before_nullable(*iv2);
	if (!res) {
		result_mask.SetInvalid(i);
		continue;
	}
	result_data[i] = *res;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalMeetsAfterFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_data[i] = false;
		continue;
	}
	auto res = iv1->meets_after_nullable(*iv2);
	if (!res) {
		result_mask.SetInvalid(i);
		continue;
	}
	result_data[i] = *res;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalStartsSameFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_mask.SetInvalid(i);
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
	// FHIR4-38: a CLOSED null bound is the §9.14 point-type extremum (peer
	// inferred), so it must not be rejected here — the nullable variant owns
	// the unknown/definite decision.
	auto starts_res = iv1->starts_same_nullable(*iv2);
	if (!starts_res) {
		result_mask.SetInvalid(i);
		continue;
	}
	result_data[i] = *starts_res;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalEndsSameFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_mask.SetInvalid(i);
		continue;
	}
		if (interval_open_null_uncertain(*iv1) || interval_open_null_uncertain(*iv2)) { result_mask.SetInvalid(i); continue; }
	// FHIR4-38: see IntervalStartsSameFunc — closed null bounds are definite.
	auto ends_res = iv1->ends_same_nullable(*iv2);
	if (!ends_res) {
		result_mask.SetInvalid(i);
		continue;
	}
	result_data[i] = *ends_res;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalEqualsFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) {
		result_mask.SetInvalid(i);
		continue;
	}
	auto eq = iv1->equals_nullable(*iv2);
	if (!eq.has_value()) {
		result_mask.SetInvalid(i);
		continue;
	}
	result_data[i] = eq.value();
})

static void IntervalEquivalentFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		bool a_null = !a_data.validity.RowIsValid(a_idx);
		bool b_null = !b_data.validity.RowIsValid(b_idx);
		if (a_null || b_null) {
			result_data[i] = a_null && b_null;
			continue;
		}
		auto iv1 = cql::Interval::parse(a_vals[a_idx].GetString());
		auto iv2 = cql::Interval::parse(b_vals[b_idx].GetString());
		if (!iv1 || !iv2) {
			result_data[i] = false;
			continue;
		}
		// Per CQL §Equivalent: always returns true or false (never null).
		// Uncertain precision → False.
		auto eq = iv1->equals_nullable(*iv2);
		result_data[i] = eq.has_value() ? eq.value() : false;
	}
}

// =====================================================================
// Precision-aware interval UDFs
// (interval, interval, precision) → BOOLEAN
// =====================================================================

static int IntervalPrecisionRank(cql::DateTimeValue::Precision precision) {
	switch (precision) {
	case cql::DateTimeValue::Precision::Year:
		return 0;
	case cql::DateTimeValue::Precision::Month:
		return 1;
	case cql::DateTimeValue::Precision::Day:
		return 2;
	case cql::DateTimeValue::Precision::Hour:
		return 3;
	case cql::DateTimeValue::Precision::Minute:
		return 4;
	case cql::DateTimeValue::Precision::Second:
		return 5;
	case cql::DateTimeValue::Precision::Millisecond:
		return 6;
	}
	return 6;
}

static cql::DateTimeValue::Precision IntervalPrecisionFromRank(int rank) {
	switch (rank) {
	case 0:
		return cql::DateTimeValue::Precision::Year;
	case 1:
		return cql::DateTimeValue::Precision::Month;
	case 2:
		return cql::DateTimeValue::Precision::Day;
	case 3:
		return cql::DateTimeValue::Precision::Hour;
	case 4:
		return cql::DateTimeValue::Precision::Minute;
	case 5:
		return cql::DateTimeValue::Precision::Second;
	default:
		return cql::DateTimeValue::Precision::Millisecond;
	}
}

static bool PrecisionPairUncertain(const cql::Optional<cql::BoundValue> &left,
                                   const cql::Optional<cql::BoundValue> &right,
                                   cql::DateTimeValue::Precision precision) {
	if (!left || !right || !left->dt_val || !right->dt_val) {
		return false;
	}
	if (left->type != cql::BoundType::DateTime && left->type != cql::BoundType::Time) {
		return false;
	}
	if (right->type != cql::BoundType::DateTime && right->type != cql::BoundType::Time) {
		return false;
	}
	int target_rank = IntervalPrecisionRank(precision);
	int left_rank = IntervalPrecisionRank(left->dt_val->precision);
	int right_rank = IntervalPrecisionRank(right->dt_val->precision);
	int min_rank = std::min(left_rank, right_rank);
	if (target_rank <= min_rank) {
		return false;
	}
	return left->dt_val->compare_at_precision(*right->dt_val, IntervalPrecisionFromRank(min_rank)) == 0;
}

static bool IntervalBeforeUncertain(const cql::Interval &left, const cql::Interval &right,
                                    cql::DateTimeValue::Precision precision) {
	return PrecisionPairUncertain(left.high, right.low, precision);
}

static bool IntervalAfterUncertain(const cql::Interval &left, const cql::Interval &right,
                                   cql::DateTimeValue::Precision precision) {
	return PrecisionPairUncertain(right.high, left.low, precision);
}

static bool IntervalOverlapsUncertain(const cql::Interval &left, const cql::Interval &right,
                                      cql::DateTimeValue::Precision precision) {
	return PrecisionPairUncertain(right.high, left.low, precision) ||
	       PrecisionPairUncertain(left.high, right.low, precision);
}

static bool IntervalOverlapsBeforeUncertain(const cql::Interval &left, const cql::Interval &right,
                                            cql::DateTimeValue::Precision precision) {
	return PrecisionPairUncertain(left.low, right.low, precision) ||
	       PrecisionPairUncertain(left.high, right.low, precision);
}

static bool IntervalOverlapsAfterUncertain(const cql::Interval &left, const cql::Interval &right,
                                           cql::DateTimeValue::Precision precision) {
	return IntervalOverlapsBeforeUncertain(right, left, precision);
}

static bool PrecisionIntervalUncertainFor(const char *func_name, const cql::Interval &left,
                                          const cql::Interval &right,
                                          cql::DateTimeValue::Precision precision) {
	std::string name(func_name);
	if (name == "IntervalBeforePreciseFunc") {
		return IntervalBeforeUncertain(left, right, precision);
	}
	if (name == "IntervalAfterPreciseFunc") {
		return IntervalAfterUncertain(left, right, precision);
	}
	if (name == "IntervalOverlapsPreciseFunc") {
		return IntervalOverlapsUncertain(left, right, precision);
	}
	if (name == "IntervalOverlapsBeforePreciseFunc") {
		return IntervalOverlapsBeforeUncertain(left, right, precision);
	}
	if (name == "IntervalOverlapsAfterPreciseFunc") {
		return IntervalOverlapsAfterUncertain(left, right, precision);
	}
	return false;
}

// FHIR4-42: `guard_open_null` instances answer the three-valued containment
// semantics of CQL §In (Interval): an OPEN null bound in the CONTAINER is an
// UNKNOWN boundary, so a determinate FALSE still decides while a would-be TRUE
// becomes SQL NULL. Only the includes pair needs it (their Python counterparts
// delegate their bound checks to `intervalContainsPrecise`).
#define DEFINE_PREC_INTERVAL_UDF(FuncName, method_call, guard_open_null)                                                 \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                      \
		idx_t count = args.size();                                                                                       \
		UnifiedVectorFormat a_data, b_data, p_data;                                                                      \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                     \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                     \
		args.data[2].ToUnifiedFormat(count, p_data);                                                                     \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                    \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                    \
		auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);                                                    \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                   \
		auto result_data = fhir4ds_compat::data<bool>(result);                                                            \
		auto &result_mask = fhir4ds_compat::validity(result);                                                                \
		for (idx_t i = 0; i < count; i++) {                                                                              \
			auto a_idx = a_data.sel->get_index(i);                                                                       \
			auto b_idx = b_data.sel->get_index(i);                                                                       \
			auto p_idx = p_data.sel->get_index(i);                                                                       \
			if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx) ||                              \
			    !p_data.validity.RowIsValid(p_idx)) {                                                                    \
				result_mask.SetInvalid(i);                                                                               \
				continue;                                                                                                \
			}                                                                                                            \
			auto prec = cql::precision_from_string(p_vals[p_idx].GetString());                                           \
			if (!prec) { result_mask.SetInvalid(i); continue; }                                                          \
			auto iv1 = cql::Interval::parse(a_vals[a_idx].GetString());                                                  \
			auto iv2 = cql::Interval::parse(b_vals[b_idx].GetString());                                                  \
			if (iv1 && iv2 && PrecisionIntervalUncertainFor(#FuncName, *iv1, *iv2, *prec)) {                            \
				result_mask.SetInvalid(i);                                                                               \
				continue;                                                                                                \
			}                                                                                                            \
			if (guard_open_null && iv1 && iv2) {                                                                          \
				/* FHIR4-149: three-valued containment. A definitely-violated boundary is FALSE even when the other */ \
				/* boundary is UNKNOWN; NULL only when nothing is violated and something is unknown. */                 \
				auto verdict = iv1->includes_precise_nullable(*iv2, *prec);                                           \
				if (!verdict.has_value() || (*verdict && interval_open_null_uncertain(*iv1))) {                      \
					result_mask.SetInvalid(i);                                                                           \
					continue;                                                                                            \
				}                                                                                                        \
				result_data[i] = *verdict;                                                                              \
				continue;                                                                                                \
			}                                                                                                            \
			result_data[i] = (iv1 && iv2) ? method_call : false;                                                         \
		}                                                                                                                \
	}

DEFINE_PREC_INTERVAL_UDF(IntervalOverlapsPreciseFunc, iv1->overlaps(*iv2, *prec), false)
DEFINE_PREC_INTERVAL_UDF(IntervalBeforePreciseFunc, iv1->before(*iv2, *prec), false)
DEFINE_PREC_INTERVAL_UDF(IntervalAfterPreciseFunc, iv1->after(*iv2, *prec), false)
DEFINE_PREC_INTERVAL_UDF(IntervalIncludesPreciseFunc, iv1->includes(*iv2, *prec), true)
DEFINE_PREC_INTERVAL_UDF(IntervalOverlapsBeforePreciseFunc, iv1->overlaps_before(*iv2, *prec), false)
DEFINE_PREC_INTERVAL_UDF(IntervalOverlapsAfterPreciseFunc, iv1->overlaps_after(*iv2, *prec), false)

static void IntervalIncludedInPreciseFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, p_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx) ||
		    !p_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto prec = cql::precision_from_string(p_vals[p_idx].GetString());
		auto iv1 = cql::Interval::parse(a_vals[a_idx].GetString());
		auto iv2 = cql::Interval::parse(b_vals[b_idx].GetString());
		if (!prec || !iv1 || !iv2) {
			result_mask.SetInvalid(i);
			continue;
		}
		// FHIR4-42 / FHIR4-149: `iv2` is the CONTAINER for `included in`. Its OPEN
		// null bound is UNKNOWN (so a would-be TRUE becomes SQL NULL) and the
		// containment is three-valued: FALSE when a boundary is definitely
		// violated, NULL only when nothing is violated and something is unknown.
		auto verdict = iv2->includes_precise_nullable(*iv1, *prec);
		if (!verdict.has_value() || (*verdict && interval_open_null_uncertain(*iv2))) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = *verdict;
	}
}

static cql::Optional<cql::BoundValue> ParsePointValueForPrecision(const std::string &str) {
	if (!str.empty() && (str[0] == 'T' || str.find('T') != std::string::npos ||
	                   str.find(':') != std::string::npos ||
	                   (str.size() == 4 && str[0] >= '0' && str[0] <= '9' &&
	                    str[1] >= '0' && str[1] <= '9' && str[2] >= '0' && str[2] <= '9' &&
	                    str[3] >= '0' && str[3] <= '9') ||
	                   (str.find('-') != std::string::npos && str[0] != '-'))) {
		return cql::BoundValue::from_interval_bound_string(str);
	}
	return cql::parse_point_value(str);
}

// Precision-aware contains: (interval, point, precision) → BOOLEAN
static void IntervalContainsPreciseFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat iv_data, pt_data, p_data;
	args.data[0].ToUnifiedFormat(count, iv_data);
	args.data[1].ToUnifiedFormat(count, pt_data);
	args.data[2].ToUnifiedFormat(count, p_data);
	auto iv_vals = UnifiedVectorFormat::GetData<string_t>(iv_data);
	auto pt_vals = UnifiedVectorFormat::GetData<string_t>(pt_data);
	auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto iv_idx = iv_data.sel->get_index(i);
		auto pt_idx = pt_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);
		if (!iv_data.validity.RowIsValid(iv_idx)) {
			result_data[i] = false;
			continue;
		}
		if (!pt_data.validity.RowIsValid(pt_idx) || !p_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto prec = cql::precision_from_string(p_vals[p_idx].GetString());
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto iv = cql::Interval::parse(iv_vals[iv_idx].GetString());
		if (!iv) { result_mask.SetInvalid(i); continue; }
		std::string pt_str = pt_vals[pt_idx].GetString();
		// FHIR4-42: an OPEN null bound is an UNKNOWN boundary at EVERY precision
		// (§9.14/§9.15 Start/End return null for it) while a CLOSED null bound is
		// the point-type extremum. Three-valued AND: the UNKNOWN operand lets a
		// determinate FALSE on the remaining side still decide (mirrors the
		// Python `_and3` composition).
		auto open_null_container = interval_open_null_uncertain(*iv);
		if (cql::is_json_interval(pt_str)) {
			auto pt_iv = cql::Interval::parse(pt_str);
			if (!pt_iv) {
				result_data[i] = false;
				continue;
			}
			// FHIR4-149: three-valued containment (see IntervalIncludesPreciseFunc).
			auto verdict = iv->includes_precise_nullable(*pt_iv, *prec);
			if (!verdict.has_value() || (*verdict && open_null_container)) {
				result_mask.SetInvalid(i);
				continue;
			}
			result_data[i] = *verdict;
		} else {
			auto pt = ParsePointValueForPrecision(pt_str);
			if (!pt) {
				result_data[i] = false;
				continue;
			}
			auto verdict = iv->contains_point_precise_nullable(*pt, *prec);
			if (!verdict.has_value() || (*verdict && open_null_container)) {
				result_mask.SetInvalid(i);
				continue;
			}
			result_data[i] = *verdict;
		}
	}
}

// truncateInterval(interval, precision) → VARCHAR
// Returns a new interval with bounds truncated to the given precision.
static void TruncateIntervalFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat iv_data, p_data;
	args.data[0].ToUnifiedFormat(count, iv_data);
	args.data[1].ToUnifiedFormat(count, p_data);
	auto iv_vals = UnifiedVectorFormat::GetData<string_t>(iv_data);
	auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto iv_idx = iv_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);
		if (!iv_data.validity.RowIsValid(iv_idx) || !p_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto prec = cql::precision_from_string(p_vals[p_idx].GetString());
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto iv = cql::Interval::parse(iv_vals[iv_idx].GetString());
		if (!iv) { result_mask.SetInvalid(i); continue; }
		result_data[i] = StringVector::AddString(result, iv->to_json());
	}
}

// intervalFromBounds(low, high, lowClosed, highClosed) → VARCHAR
static void IntervalFromBoundsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat low_data, high_data, lc_data, hc_data;
	args.data[0].ToUnifiedFormat(count, low_data);
	args.data[1].ToUnifiedFormat(count, high_data);
	args.data[2].ToUnifiedFormat(count, lc_data);
	args.data[3].ToUnifiedFormat(count, hc_data);

	auto lows = UnifiedVectorFormat::GetData<string_t>(low_data);
	auto highs = UnifiedVectorFormat::GetData<string_t>(high_data);
	auto lcs = UnifiedVectorFormat::GetData<bool>(lc_data);
	auto hcs = UnifiedVectorFormat::GetData<bool>(hc_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto l_idx = low_data.sel->get_index(i);
		auto h_idx = high_data.sel->get_index(i);
		auto lc_idx = lc_data.sel->get_index(i);
		auto hc_idx = hc_data.sel->get_index(i);

		cql::Interval iv;
		bool low_supplied = low_data.validity.RowIsValid(l_idx);
		bool high_supplied = high_data.validity.RowIsValid(h_idx);
		if (!low_supplied && !high_supplied) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string low_raw = low_supplied ? NormalizeTimestampBoundText(lows[l_idx].GetString()) : "";
		std::string high_raw = high_supplied ? NormalizeTimestampBoundText(highs[h_idx].GetString()) : "";
		bool low_datetime_like = low_supplied && LooksDateTimeLikeBound(low_raw);
		bool high_datetime_like = high_supplied && LooksDateTimeLikeBound(high_raw);
		if (low_supplied) {
			iv.low = ParseIntervalBoundWithPeer(low_raw, high_datetime_like);
		}
		if (high_supplied) {
			iv.high = ParseIntervalBoundWithPeer(high_raw, low_datetime_like);
		}
		iv.low_closed = lc_data.validity.RowIsValid(lc_idx) ? lcs[lc_idx] : true;
		iv.high_closed = hc_data.validity.RowIsValid(hc_idx) ? hcs[hc_idx] : true;
		if (iv.low) {
			iv.bound_type = iv.low->type;
		} else if (iv.high) {
			iv.bound_type = iv.high->type;
		}

		if (!iv.low && !iv.high) {
			result_data[i] = StringVector::AddString(result, iv.to_json());
			continue;
		}
		if (iv.low && iv.high) {
			int cmp = cql::compare_interval_points(*iv.low, *iv.high);
			if (cmp > 0 || (cmp == 0 && !(iv.low_closed && iv.high_closed))) {
				throw InvalidInputException("Invalid CQL interval: low bound is after high bound");
			}
		}
		result_data[i] = StringVector::AddString(result, iv.to_json());
	}
}

// intervalFromBounds with DATE/TIMESTAMP bounds (S32 WASM parity).
//
// The desktop surface registers a Python UDF of the same name that accepts
// ANY bound types, so typed bounds (e.g. COALESCE(ToDate(...), ...)) bind
// fine there; the browser/WASM build has ONLY the C++ VARCHAR signature
// and failed with "No function matches intervalFromBounds(DATE, VARCHAR,
// BOOLEAN, BOOLEAN)". Typed bounds serialize to ISO text — semantically
// identical to the VARCHAR path — then delegate to the shared core.
static void IntervalFromBoundsTypedFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	// Normalize DATE/TIMESTAMP bounds into a fresh VARCHAR DataChunk —
	// Vector::Reference cannot switch a vector's type in place.
	DataChunk text_args;
	{
		vector<LogicalType> types = {LogicalType::VARCHAR, LogicalType::VARCHAR,
		                             LogicalType::BOOLEAN, LogicalType::BOOLEAN};
		text_args.Initialize(Allocator::DefaultAllocator(), types, count);
	}
	text_args.SetCardinality(count);
	for (idx_t b = 0; b < 2; b++) {
		auto &v = args.data[b];
		if (v.GetVectorType() != VectorType::FLAT_VECTOR) {
			v.Flatten(count);
		}
		if (v.GetType().id() == LogicalTypeId::VARCHAR) {
			text_args.data[b].Reference(v);
		} else {
			VectorOperations::DefaultCast(v, text_args.data[b], count);
		}
	}
	text_args.data[2].Reference(args.data[2]);
	text_args.data[3].Reference(args.data[3]);
	IntervalFromBoundsFunc(text_args, state, result);
}

DEFINE_ONE_STR_STR_UDF(IntervalSizeFunc, {
	auto iv = cql::Interval::parse(a_str);
	if (!iv || !iv->low || !iv->high) { result_mask.SetInvalid(i); continue; }
	// CQL-17 HISTORIAN QA-001: Size is not defined for Date/Time/DateTime
	// intervals per CQL v1.5.3 §19.18 (cross-references §19.25 Width).
	// Raise to match Python-fallback behavior and preserve backend parity
	// (GLOBAL_RULES.md mandates identical semantic results across backends).
	if ((iv->low || iv->high) &&
	    (iv->bound_type == cql::BoundType::DateTime || iv->bound_type == cql::BoundType::Time)) {
		throw InvalidInputException("The Size operator is not defined for date/time intervals. "
		                            "Use 'duration in' instead (CQL §19.18).");
	}
	auto size = iv->size_string();
	if (!size) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *size);
})

struct ExpandStep {
	double value = 1.0;
	std::string unit;
	bool supplied = false;
	bool valid = true;
};

struct ExpandedInterval {
	std::string low;
	std::string high;
	bool quote_values = false;

	ExpandedInterval() {
	}
	ExpandedInterval(std::string low_value, std::string high_value, bool quote)
	    : low(std::move(low_value)), high(std::move(high_value)), quote_values(quote) {
	}
};

static const size_t MAX_EXPAND_POINTS = 10000;

// QA-D07-002: the cap is a REFUSAL, never a truncation (the row-bound rule of
// ADR 0009: a bounded result names the cap and the remedy). Python
// `ExpandLimitError` in `udf/interval.py` carries the same sentence.
static void ThrowExpandLimit(const std::string &what) {
	throw InvalidInputException(what + " would produce more than " + std::to_string(MAX_EXPAND_POINTS) +
	                            " points; the result is refused, not truncated (the expand cap is " +
	                            std::to_string(MAX_EXPAND_POINTS) + " points). Narrow the interval or use a larger per.");
}

static std::string DescribeExpand(const cql::Interval &iv, const ExpandStep &step) {
	std::ostringstream what;
	what << "expand Interval[" << (iv.low.has_value() ? iv.low->raw_str : std::string("null")) << ", "
	     << (iv.high.has_value() ? iv.high->raw_str : std::string("null")) << "]";
	if (step.supplied) {
		what << " per " << step.value;
		if (!step.unit.empty()) {
			what << " '" << step.unit << "'";
		}
	}
	return what.str();
}

static std::string LowerAscii(std::string value) {
	std::transform(value.begin(), value.end(), value.begin(),
	               [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
	return value;
}

static bool IsTemporalExpandUnit(const std::string &unit) {
	std::string u = LowerAscii(unit);
	return u == "year" || u == "years" || u == "a" || u == "month" || u == "months" || u == "mo" ||
	       u == "week" || u == "weeks" || u == "wk" || u == "day" || u == "days" || u == "d" ||
	       u == "hour" || u == "hours" || u == "h" || u == "minute" || u == "minutes" || u == "min" ||
	       u == "second" || u == "seconds" || u == "s" || u == "millisecond" || u == "milliseconds" ||
	       u == "ms";
}

static bool IsDefaultExpandUnit(const std::string &unit) {
	std::string u = LowerAscii(unit);
	return u.empty() || u == "1";
}

static ExpandStep ParseExpandStep(const std::string &per) {
	ExpandStep step;
	step.supplied = true;
	auto quantity = cql::parse_quantity_json(per);
	if (!quantity) {
		step.valid = false;
		return step;
	}
	step.value = quantity->value;
	step.unit = quantity->code;
	return step;
}

static void AppendJsonQuoted(std::ostringstream &oss, const std::string &value) {
	oss << "\"";
	for (char ch : value) {
		switch (ch) {
		case '\\':
			oss << "\\\\";
			break;
		case '"':
			oss << "\\\"";
			break;
		case '\n':
			oss << "\\n";
			break;
		case '\r':
			oss << "\\r";
			break;
		case '\t':
			oss << "\\t";
			break;
		default:
			oss << ch;
			break;
		}
	}
	oss << "\"";
}

static void AppendJsonScalar(std::ostringstream &oss, const std::string &value, bool quote) {
	if (quote) {
		AppendJsonQuoted(oss, value);
	} else {
		oss << value;
	}
}

static std::string FormatDecimalForJson(double value) {
	std::ostringstream oss;
	oss << std::fixed << std::setprecision(8) << value;
	std::string out = oss.str();
	while (out.size() > 2 && out.back() == '0' && out[out.size() - 2] != '.') {
		out.pop_back();
	}
	if (out.find('.') == std::string::npos) {
		out += ".0";
	}
	return out;
}

static std::string SerializeExpandedPoints(const std::vector<ExpandedInterval> &items) {
	std::ostringstream oss;
	oss << "[";
	for (size_t idx = 0; idx < items.size(); idx++) {
		if (idx > 0) {
			oss << ",";
		}
		AppendJsonScalar(oss, items[idx].low, items[idx].quote_values);
	}
	oss << "]";
	return oss.str();
}

static std::string SerializeExpandedIntervals(const std::vector<ExpandedInterval> &items) {
	std::ostringstream oss;
	oss << "[";
	for (size_t idx = 0; idx < items.size(); idx++) {
		if (idx > 0) {
			oss << ",";
		}
		oss << "{\"low\":";
		AppendJsonScalar(oss, items[idx].low, items[idx].quote_values);
		oss << ",\"high\":";
		AppendJsonScalar(oss, items[idx].high, items[idx].quote_values);
		oss << ",\"lowClosed\":true,\"highClosed\":true}";
	}
	oss << "]";
	return oss.str();
}

static cql::Optional<std::vector<ExpandedInterval>>
ExpandNumericInterval(double low, double high, bool low_closed, bool high_closed, double step_value, bool integer_mode,
                      const std::string &what) {
	if (step_value <= 0 || std::isnan(step_value) || std::isinf(step_value)) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}

	double start = low + (low_closed ? 0.0 : (integer_mode ? 1.0 : 1e-8));
	double end = high - (high_closed ? 0.0 : (integer_mode ? 1.0 : 1e-8));
	std::vector<ExpandedInterval> result;
	if (end + 1e-12 < start) {
		return result;
	}

	if (integer_mode) {
		int64_t current = static_cast<int64_t>(start);
		int64_t last = static_cast<int64_t>(end);
		int64_t step = static_cast<int64_t>(step_value);
		if (step <= 0 || static_cast<double>(step) != step_value) {
			return cql::NullOpt<std::vector<ExpandedInterval>>();
		}
		while (current <= last) {
			int64_t interval_end = current + step - 1;
			if (interval_end > last) {
				break;
			}
			if (result.size() >= MAX_EXPAND_POINTS) {
				ThrowExpandLimit(what);
			}
			result.push_back({std::to_string(current), std::to_string(interval_end), false});
			current += step;
		}
		return result;
	}

	double current = start;
	while (current <= end + 1e-10) {
		if (result.size() >= MAX_EXPAND_POINTS) {
			ThrowExpandLimit(what);
		}
		std::string point = FormatDecimalForJson(current);
		result.push_back({point, point, false});
		current += step_value;
	}
	return result;
}

// Integer/Long interval expansion on exact int64 bounds (CQL §Expand, the
// per-integer range for Integer and Long point types). The bounds never pass
// through binary64, so a bound at the Long maximum keeps its value. The
// accumulators are 128-bit, so no addition wraps: an interval end past the
// last point ends the expansion (a partial last interval is not contributed,
// ExpandPer5LastIntervalEndsAtIntegerMaximum).
static cql::Optional<std::vector<ExpandedInterval>>
ExpandIntegerInterval(int64_t low, int64_t high, bool low_closed, bool high_closed, double step_value,
                      const std::string &what) {
	// Range-check the double BEFORE the cast: a NaN, infinite or ≥ 2^63
	// step makes the double→int64 conversion undefined behaviour.
	if (!(step_value >= 1.0 && step_value < 9223372036854775808.0)) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}
	int64_t step = static_cast<int64_t>(step_value);
	if (static_cast<double>(step) != step_value) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}
	const int64_t int64_max = std::numeric_limits<int64_t>::max();
	const int64_t int64_min = std::numeric_limits<int64_t>::min();
	if (!low_closed && low == int64_max) {
		return std::vector<ExpandedInterval>();
	}
	if (!high_closed && high == int64_min) {
		return std::vector<ExpandedInterval>();
	}
	// 128-bit accumulators: `max - current` itself overflows int64 for a
	// negative current, so the bounds are widened before any addition.
	__int128 current = low_closed ? static_cast<__int128>(low) : static_cast<__int128>(low) + 1;
	__int128 last = high_closed ? static_cast<__int128>(high) : static_cast<__int128>(high) - 1;
	const __int128 width = static_cast<__int128>(step);
	std::vector<ExpandedInterval> result;
	while (current <= last) {
		__int128 interval_end = current + width - 1;
		if (interval_end > last) {
			break;
		}
		if (result.size() >= MAX_EXPAND_POINTS) {
			ThrowExpandLimit(what);
		}
		result.push_back({std::to_string(static_cast<int64_t>(current)),
		                  std::to_string(static_cast<int64_t>(interval_end)), false});
		current += width;
	}
	return result;
}

static cql::Optional<double> QuantityValueInUnit(const std::string &quantity_json, const std::string &target_unit) {
	auto converted = cql::quantity_convert(quantity_json, target_unit);
	if (!converted) {
		return cql::NullOpt<double>();
	}
	auto parsed = cql::parse_quantity_json(*converted);
	if (!parsed) {
		return cql::NullOpt<double>();
	}
	return cql::Optional<double>(parsed->value);
}

static cql::Optional<std::string> FormatExpandQuantity(double value, const std::string &unit) {
	// CQL §9 Decimal: "CQL supports positive and negative decimal values with
	// a precision of 28 and a scale of 8." Round to 8 decimal places to remove
	// IEEE 754 floating-point drift accumulated during quantity expand
	// (e.g., 1 + 3999*0.001 = 4.9990000000000006 should format as 4.999).
	// This mirrors the Python fallback's Decimal-based accumulation.
	double rounded = std::round(value * 1e8) / 1e8;
	if (rounded == 0.0) {
		rounded = 0.0;  // normalize -0.0 to 0.0
	}
	cql::ParsedQuantity quantity;
	quantity.value = rounded;
	quantity.code = unit;
	quantity.system = "http://unitsofmeasure.org";
	quantity.precision = 8;
	return cql::format_quantity_json(quantity);
}

static cql::Optional<std::vector<ExpandedInterval>>
ExpandQuantityInterval(const cql::Interval &iv, const ExpandStep &step) {
	if (!iv.low || !iv.high || !iv.low->qty_numeric || !iv.high->qty_numeric) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}
	std::string unit = iv.low->qty_unit.empty() ? "1" : iv.low->qty_unit;
	auto low_value = QuantityValueInUnit(iv.low->raw_str, unit);
	auto high_value = QuantityValueInUnit(iv.high->raw_str, unit);
	if (!low_value || !high_value) {
		return std::vector<ExpandedInterval>();
	}

	double step_value = step.supplied ? step.value : 1e-8;
	if (step.supplied && !step.unit.empty()) {
		auto step_json = FormatExpandQuantity(step.value, step.unit);
		auto step_converted = step_json ? QuantityValueInUnit(*step_json, unit) : cql::NullOpt<double>();
		if (!step_converted) {
			return std::vector<ExpandedInterval>();
		}
		step_value = *step_converted;
	}
	if (step_value <= 0 || std::isnan(step_value) || std::isinf(step_value)) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}

	double start = *low_value + (iv.low_closed ? 0.0 : 1e-8);
	double end = *high_value - (iv.high_closed ? 0.0 : 1e-8);
	std::vector<ExpandedInterval> result;
	if (end + 1e-12 < start) {
		return result;
	}
	// CQL §19.10 Expand: use index-based value computation (start + n*step)
	// instead of repeated accumulation (current += step_value) to avoid IEEE
	// 754 floating-point drift. e.g., for Interval[1 'g', 5 'g'] per 1 'mg',
	// step_value = 0.001 g; repeated accumulation produces 1.0019999999999998
	// instead of the clean 1.002 produced by 1 + 2*0.001.
	int64_t n = 0;
	while (true) {
		double current = start + static_cast<double>(n) * step_value;
		if (current > end + 1e-10) {
			break;
		}
		if (n >= static_cast<int64_t>(MAX_EXPAND_POINTS)) {
			ThrowExpandLimit(DescribeExpand(iv, step));
		}
		auto quantity = FormatExpandQuantity(current, unit);
		if (!quantity) {
			return cql::NullOpt<std::vector<ExpandedInterval>>();
		}
		result.push_back({*quantity, *quantity, false});
		n++;
	}
	return result;
}

static cql::DateTimeValue::Precision PrecisionForExpandUnit(const std::string &unit,
                                                            cql::DateTimeValue::Precision fallback) {
	std::string u = LowerAscii(unit);
	if (u == "year" || u == "years" || u == "a") {
		return cql::DateTimeValue::Precision::Year;
	}
	if (u == "month" || u == "months" || u == "mo") {
		return cql::DateTimeValue::Precision::Month;
	}
	if (u == "week" || u == "weeks" || u == "wk" || u == "day" || u == "days" || u == "d") {
		return cql::DateTimeValue::Precision::Day;
	}
	if (u == "hour" || u == "hours" || u == "h") {
		return cql::DateTimeValue::Precision::Hour;
	}
	if (u == "minute" || u == "minutes" || u == "min") {
		return cql::DateTimeValue::Precision::Minute;
	}
	if (u == "second" || u == "seconds" || u == "s") {
		return cql::DateTimeValue::Precision::Second;
	}
	if (u == "millisecond" || u == "milliseconds" || u == "ms") {
		return cql::DateTimeValue::Precision::Millisecond;
	}
	return fallback;
}

static int ExpandPrecisionRank(cql::DateTimeValue::Precision precision) {
	switch (precision) {
	case cql::DateTimeValue::Precision::Year:
		return 0;
	case cql::DateTimeValue::Precision::Month:
		return 1;
	case cql::DateTimeValue::Precision::Day:
		return 2;
	case cql::DateTimeValue::Precision::Hour:
		return 3;
	case cql::DateTimeValue::Precision::Minute:
		return 4;
	case cql::DateTimeValue::Precision::Second:
		return 5;
	case cql::DateTimeValue::Precision::Millisecond:
		return 6;
	}
	return 2;
}

static cql::DateTimeValue AddExpandStep(const cql::DateTimeValue &dt, double value, const std::string &unit) {
	std::string u = LowerAscii(unit);
	int64_t count = static_cast<int64_t>(value);
	cql::DateTimeValue result;
	if (u == "year" || u == "years" || u == "a") {
		result = AddYears(dt, static_cast<int32_t>(count));
	} else if (u == "month" || u == "months" || u == "mo") {
		result = AddMonths(dt, static_cast<int32_t>(count));
	} else if (u == "week" || u == "weeks" || u == "wk") {
		result = AddDays(dt, count * 7);
	} else if (u == "day" || u == "days" || u == "d") {
		result = AddDays(dt, count);
	} else {
		int64_t millis = 0;
		if (u == "hour" || u == "hours" || u == "h") {
			millis = static_cast<int64_t>(value * static_cast<double>(MS_PER_HOUR));
		} else if (u == "minute" || u == "minutes" || u == "min") {
			millis = static_cast<int64_t>(value * static_cast<double>(MS_PER_MINUTE));
		} else if (u == "second" || u == "seconds" || u == "s") {
			millis = static_cast<int64_t>(value * static_cast<double>(MS_PER_SECOND));
		} else {
			millis = static_cast<int64_t>(value);
		}
		result = AddMilliseconds(dt, millis);
		result.has_time = true;
	}
	result.is_time = dt.is_time;
	result.precision = PrecisionForExpandUnit(unit, dt.precision);
	if (ExpandPrecisionRank(result.precision) >= ExpandPrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		result.has_time = true;
	}
	return result;
}

static cql::DateTimeValue SubtractExpandStep(const cql::DateTimeValue &dt, double value, const std::string &unit) {
	return AddExpandStep(dt, -value, unit);
}

static cql::DateTimeValue ExpandIntervalEndPredecessor(const cql::DateTimeValue &next,
                                                       const cql::DateTimeValue &current,
                                                       const std::string &unit) {
	std::string u = LowerAscii(unit);
	if (current.is_time || current.has_time || u == "hour" || u == "hours" || u == "h" || u == "minute" ||
	    u == "minutes" || u == "min" || u == "second" || u == "seconds" || u == "s" ||
	    u == "millisecond" || u == "milliseconds" || u == "ms") {
		auto result = AddMilliseconds(next, -1);
		result.is_time = current.is_time;
		result.has_time = true;
		result.precision = PrecisionForExpandUnit(unit, current.precision);
		return result;
	}
	auto result = AddDays(next, -1);
	result.precision = PrecisionForExpandUnit(unit, current.precision);
	return result;
}

static cql::Optional<std::vector<ExpandedInterval>>
ExpandTemporalInterval(const cql::Interval &iv, const ExpandStep &step) {
	if (!iv.low || !iv.high || !iv.low->dt_val || !iv.high->dt_val) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}

	std::string unit;
	if (step.supplied && !step.unit.empty()) {
		unit = step.unit;
	} else if (iv.bound_type == cql::BoundType::Time) {
		unit = "hour";
	} else {
		// CQL 1.5 §9 Expand: null per → "a per value will be constructed
		// based on the coarsest precision of the boundaries of the
		// intervals in the input set." (CQL-15 EXPLORER QA-002)
		auto coarsest = iv.low->dt_val->precision;
		if (ExpandPrecisionRank(iv.high->dt_val->precision) < ExpandPrecisionRank(coarsest)) {
			coarsest = iv.high->dt_val->precision;
		}
		switch (coarsest) {
		case cql::DateTimeValue::Precision::Year:
			unit = "year";
			break;
		case cql::DateTimeValue::Precision::Month:
			unit = "month";
			break;
		case cql::DateTimeValue::Precision::Hour:
			unit = "hour";
			break;
		case cql::DateTimeValue::Precision::Minute:
			unit = "minute";
			break;
		case cql::DateTimeValue::Precision::Second:
			unit = "second";
			break;
		case cql::DateTimeValue::Precision::Millisecond:
			unit = "millisecond";
			break;
		case cql::DateTimeValue::Precision::Day:
		default:
			unit = "day";
			break;
		}
	}
	double step_value = step.supplied ? step.value : 1.0;
	if (step_value <= 0 || std::isnan(step_value) || std::isinf(step_value)) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}

	cql::DateTimeValue start = *iv.low->dt_val;
	cql::DateTimeValue end = *iv.high->dt_val;
	// CQL 1.5 §9 Expand: the partitions are contributed "on or after the
	// lower boundary and ... on or before the upper boundary" by the DateTime
	// comparison, and "If no timezone offset is supplied, the timezone offset
	// of the evaluation request timestamp is assumed" (§ToDateTime).  Bounds
	// written in different zones are therefore carried into the evaluation
	// zone before the loop compares written components, so the loop compares
	// INSTANTS (it used to order a naive bound against an offset-bearing one by
	// wall clock; the Python engine raised QA-D22-007).  An offset-less bound
	// does not move and keeps its spelling; Python `_expand_temporal` agrees.
	if (!start.is_time && !end.is_time &&
	    (start.has_tz != end.has_tz || (start.has_tz && start.tz_offset_minutes != end.tz_offset_minutes))) {
		const int32_t assumed_offset = cql::evaluation_request_offset_minutes();
		start = cql::to_evaluation_zone(start, assumed_offset);
		end = cql::to_evaluation_zone(end, assumed_offset);
		// REV2A-007: an evaluation-zone spelling outside the CQL DateTime
		// range (§1.7: @0001-01-01T00:00:00.0 .. @9999-12-31T23:59:59.999)
		// is not a value, so the expansion is null; it used to emit points
		// in year 0000. Python `_expand_temporal` answers None on the same
		// range check.
		if (start.year < 1 || start.year > 9999 || end.year < 1 || end.year > 9999) {
			return cql::NullOpt<std::vector<ExpandedInterval>>();
		}
	}
	// CQL 1.5 §9 Expand: "If the interval boundaries are more precise than
	// the per quantity, the more precise values will be truncated to the
	// precision specified by the per quantity." And for boundaries LESS
	// precise than the per (temporal uncertainty), "the interval will not
	// contribute any results to the output, because adding the per to the
	// lower boundary of the input interval results in null." (CQL-15
	// EXPLORER QA-002; mirrors the Time-overload handling above.)
	auto per_precision = PrecisionForExpandUnit(unit, start.precision);
	if (ExpandPrecisionRank(per_precision) > ExpandPrecisionRank(start.precision)) {
		return std::vector<ExpandedInterval>();
	}
	auto truncate = [](cql::DateTimeValue &dt, cql::DateTimeValue::Precision p) {
		switch (p) {
		case cql::DateTimeValue::Precision::Year:
			dt.month = 1;
			[[fallthrough]];
		case cql::DateTimeValue::Precision::Month:
			dt.day = 1;
			[[fallthrough]];
		case cql::DateTimeValue::Precision::Day:
			dt.hour = 0;
			// Iteration 9 QA-016: truncating a has_time DateTime to a
			// date-only per precision must also clear has_time — the
			// point renders through to_string()'s !has_time branch
			// ("2024-06-15"), matching the Python fallback's per-
			// precision _format_dt (native previously rendered
			// "2024-06-15T00" for a DateTime input expanded per day).
			dt.has_time = false;
			[[fallthrough]];
		case cql::DateTimeValue::Precision::Hour:
			dt.minute = 0;
			[[fallthrough]];
		case cql::DateTimeValue::Precision::Minute:
			dt.second = 0;
			[[fallthrough]];
		case cql::DateTimeValue::Precision::Second:
			dt.millisecond = 0;
			[[fallthrough]];
		case cql::DateTimeValue::Precision::Millisecond:
			break;
		}
		dt.precision = p;
	};
	if (ExpandPrecisionRank(per_precision) < ExpandPrecisionRank(start.precision)) {
		truncate(start, per_precision);
	}
	// Only the LOW boundary is truncated to the per grid; when the high
	// boundary is MORE precise than the per, keep the ORIGINAL bound for the
	// loop comparison (official fixture: expand Interval[@T10:00, @T12:30)
	// per hour -> {T10, T11, T12}). The predecessor rule applies only when
	// the high boundary is at or coarser than the per precision.
	bool high_more_precise =
	    ExpandPrecisionRank(per_precision) < ExpandPrecisionRank(iv.high->dt_val->precision);
	if (!iv.low_closed) {
		start = AddExpandStep(start, step_value, unit);
	}
	if (!iv.high_closed && !high_more_precise) {
		end = SubtractExpandStep(end, step_value, unit);
	}
	start.precision = PrecisionForExpandUnit(unit, start.precision);
	end.precision = PrecisionForExpandUnit(unit, end.precision);
	if (ExpandPrecisionRank(start.precision) >= ExpandPrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		start.has_time = true;
	}
	if (ExpandPrecisionRank(end.precision) >= ExpandPrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		end.has_time = true;
	}

	std::vector<ExpandedInterval> result;
	if (start > end) {
		return result;
	}

	cql::DateTimeValue current = start;
	while (current <= end) {
		if (result.size() >= MAX_EXPAND_POINTS) {
			ThrowExpandLimit(DescribeExpand(iv, step));
		}
		cql::DateTimeValue next = AddExpandStep(current, step_value, unit);
		cql::DateTimeValue interval_end = ExpandIntervalEndPredecessor(next, current, unit);
		if (interval_end > end) {
			interval_end = end;
		}
		result.push_back({current.to_string(), interval_end.to_string(), true});
		current = next;
	}
	return result;
}

static int64_t TimeMillisOfDay(const cql::DateTimeValue &value) {
	return static_cast<int64_t>(value.hour) * MS_PER_HOUR + static_cast<int64_t>(value.minute) * MS_PER_MINUTE +
	       static_cast<int64_t>(value.second) * MS_PER_SECOND + value.millisecond;
}

static int64_t TimeStepMillis(double value, const std::string &unit) {
	std::string u = LowerAscii(unit);
	if (u == "hour" || u == "hours" || u == "h") {
		return static_cast<int64_t>(value * static_cast<double>(MS_PER_HOUR));
	}
	if (u == "minute" || u == "minutes" || u == "min") {
		return static_cast<int64_t>(value * static_cast<double>(MS_PER_MINUTE));
	}
	if (u == "second" || u == "seconds" || u == "s") {
		return static_cast<int64_t>(value * static_cast<double>(MS_PER_SECOND));
	}
	return static_cast<int64_t>(value);
}

// CQL 1.5 §9.10 Expand: "If the per argument is null, a per value will be
// constructed based on the coarsest precision of the boundaries of the
// intervals in the input set." A Time interval with no `per` therefore
// steps by one unit of the COARSEST written precision of its two bounds
// (REV2B-002; it was the hour at every precision, so a two-second
// millisecond interval answered ONE element where the base answered NULL).
// Python `_expand_time` derives the same unit from the bound texts.
static std::string DefaultTimeExpandUnit(const cql::DateTimeValue &low, const cql::DateTimeValue &high) {
	int rank = std::min(ExpandPrecisionRank(low.precision), ExpandPrecisionRank(high.precision));
	if (rank <= ExpandPrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		return "hour";
	}
	if (rank == ExpandPrecisionRank(cql::DateTimeValue::Precision::Minute)) {
		return "minute";
	}
	if (rank == ExpandPrecisionRank(cql::DateTimeValue::Precision::Second)) {
		return "second";
	}
	return "millisecond";
}

static std::string FormatTimeMillisForRank(int64_t millis, int rank) {
	if (millis < 0) {
		millis = 0;
	}
	int64_t hour = millis / MS_PER_HOUR;
	int64_t rem = millis % MS_PER_HOUR;
	int64_t minute = rem / MS_PER_MINUTE;
	rem %= MS_PER_MINUTE;
	int64_t second = rem / MS_PER_SECOND;
	int64_t ms = rem % MS_PER_SECOND;
	std::ostringstream oss;
	oss << "T" << std::setw(2) << std::setfill('0') << hour;
	if (rank >= ExpandPrecisionRank(cql::DateTimeValue::Precision::Minute)) {
		oss << ":" << std::setw(2) << std::setfill('0') << minute;
	}
	if (rank >= ExpandPrecisionRank(cql::DateTimeValue::Precision::Second)) {
		oss << ":" << std::setw(2) << std::setfill('0') << second;
	}
	if (rank >= ExpandPrecisionRank(cql::DateTimeValue::Precision::Millisecond)) {
		oss << "." << std::setw(3) << std::setfill('0') << ms;
	}
	return oss.str();
}

static cql::Optional<std::vector<ExpandedInterval>>
ExpandTimeInterval(const cql::Interval &iv, const ExpandStep &step) {
	if (!iv.low || !iv.high || !iv.low->dt_val || !iv.high->dt_val) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}
	std::string unit = step.supplied && !step.unit.empty() ? step.unit : DefaultTimeExpandUnit(*iv.low->dt_val, *iv.high->dt_val);
	double step_value = step.supplied ? step.value : 1.0;
	if (step_value <= 0 || std::isnan(step_value) || std::isinf(step_value)) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}

	int input_rank = ExpandPrecisionRank(iv.low->dt_val->precision);
	int per_rank = ExpandPrecisionRank(PrecisionForExpandUnit(unit, cql::DateTimeValue::Precision::Hour));
	if (per_rank > input_rank) {
		return std::vector<ExpandedInterval>();
	}

	// CQL 1.5 §9 Expand: "If the interval boundaries are more precise than
	// the per quantity, the more precise values will be truncated to the
	// precision specified by the per quantity." (CQL-15 EXPLORER QA-002;
	// mirrors ExpandTemporalInterval's truncation above and the Python
	// fallback's _expand_time.) Only the LOW boundary is truncated to the
	// per grid; grid starts compare against the ORIGINAL high bound
	// (official fixture: expand Interval[@T10:00, @T12:30) per hour ->
	// {T10, T11, T12}).
	int64_t low_ms_trunc = TimeMillisOfDay(*iv.low->dt_val);
	// One unit of the per PRECISION (a `3 hours` step is three of these).
	int64_t unit_ms = TimeStepMillis(1.0, unit);
	if (unit_ms <= 0) {
		unit_ms = MS_PER_HOUR;
	}
	if (input_rank > per_rank) {
		low_ms_trunc = (low_ms_trunc / unit_ms) * unit_ms;
	}

	int64_t step_ms = TimeStepMillis(step_value, unit);
	if (step_ms <= 0) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}
	int64_t start = low_ms_trunc;
	int64_t end = TimeMillisOfDay(*iv.high->dt_val);
	if (!iv.low_closed) {
		start += 1;
		int64_t remainder = start % step_ms;
		if (remainder != 0) {
			start += step_ms - remainder;
		}
	}
	if (!iv.high_closed) {
		end -= 1;
	}

	std::vector<ExpandedInterval> result;
	if (end < start) {
		return result;
	}
	while (true) {
		if (result.size() >= MAX_EXPAND_POINTS) {
			ThrowExpandLimit(DescribeExpand(iv, step));
		}
		// CQL §Expand: "contribute all the intervals of size per that start on
		// or after the lower boundary and end on or before the upper boundary".
		// A Time plus a `per` that leaves the day is null, so a step that would
		// cross midnight contributes nothing (cql-tests #210/#211); the partition
		// is a whole number of per-units, so its last point is one per-unit
		// short of the next start (`Interval[@T20, @T22]` for `per 3 hours`,
		// `Interval[@T10, @T10]` for `per hour`). Mirrors Python `_expand_time`.
		const int64_t next_start = start + step_ms;
		if (next_start > MS_PER_DAY) {
			break;
		}
		int64_t iv_end = (next_start / unit_ms) * unit_ms - unit_ms;
		if (iv_end < start) {
			iv_end = start;
		}
		if (iv_end > end) {
			break;
		}
		result.push_back({FormatTimeMillisForRank(start, per_rank), FormatTimeMillisForRank(iv_end, per_rank), true});
		start = next_start;
	}
	return result;
}

static cql::Optional<std::vector<ExpandedInterval>>
ExpandIntervalUnits(const cql::Interval &iv, const ExpandStep &step) {
	if (!step.valid) {
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}
	if (!iv.low || !iv.high) {
		// CQL 1.5 §9 Expand: "if the boundary is open (e.g.,
		// Interval[0, null)), the interval will not contribute any
		// results to the output" — an OPEN null bound yields an empty
		// expansion. A CLOSED null bound ("implementations are allowed
		// to not return results") stays NULL, matching the Python UDF.
		bool low_open_null = !iv.low && !iv.low_closed;
		bool high_open_null = !iv.high && !iv.high_closed;
		if (low_open_null || high_open_null) {
			return std::vector<ExpandedInterval>();
		}
		return cql::NullOpt<std::vector<ExpandedInterval>>();
	}

	if (iv.bound_type == cql::BoundType::Integer && iv.low->int_val && iv.high->int_val) {
		if (step.supplied && !IsDefaultExpandUnit(step.unit)) {
			return std::vector<ExpandedInterval>();
		}
		double step_value = step.supplied ? step.value : 1.0;
		if (std::fabs(step_value - std::floor(step_value)) > 1e-12) {
			double low = static_cast<double>(*iv.low->int_val) + (iv.low_closed ? 0.0 : 1.0);
			double high = static_cast<double>(*iv.high->int_val) + (iv.high_closed ? 1.0 : 0.0) - 1e-8;
			return ExpandNumericInterval(low, high, true, true, step_value, false, DescribeExpand(iv, step));
		}
		return ExpandIntegerInterval(*iv.low->int_val, *iv.high->int_val, iv.low_closed, iv.high_closed, step_value,
		                              DescribeExpand(iv, step));
	}

	if (iv.bound_type == cql::BoundType::Decimal && iv.low->dec_val && iv.high->dec_val) {
		if (step.supplied && !IsDefaultExpandUnit(step.unit)) {
			return std::vector<ExpandedInterval>();
		}
		double step_value = step.supplied ? step.value : 1e-8;
		return ExpandNumericInterval(*iv.low->dec_val, *iv.high->dec_val, iv.low_closed, iv.high_closed, step_value,
		                             false, DescribeExpand(iv, step));
	}

	// REV2B-003: a mixed Decimal/Integer pair (`Interval[1.0, 3]`, the
	// Integer bound promotes, CQL 1.5 §Arithmetic Operators header) has the
	// Decimal point type, so it takes the Decimal rule above; neither
	// single-type branch matched it and the engines answered `[]` (Python
	// `_expand_single_interval` reads the Decimal low bound and refuses).
	// `Interval::parse` types the interval from its LOW bound only.
	const bool numeric_pair = (iv.low->dec_val || iv.low->int_val) && (iv.high->dec_val || iv.high->int_val);
	const bool both_integer = iv.low->int_val && iv.high->int_val;
	if (numeric_pair && !both_integer && !iv.low->dt_val && !iv.high->dt_val) {
		if (step.supplied && !IsDefaultExpandUnit(step.unit)) {
			return std::vector<ExpandedInterval>();
		}
		double step_value = step.supplied ? step.value : 1e-8;
		auto low_number = iv.low->dec_val ? *iv.low->dec_val : static_cast<double>(*iv.low->int_val);
		auto high_number = iv.high->dec_val ? *iv.high->dec_val : static_cast<double>(*iv.high->int_val);
		return ExpandNumericInterval(low_number, high_number, iv.low_closed, iv.high_closed, step_value, false,
		                             DescribeExpand(iv, step));
	}

	if (iv.bound_type == cql::BoundType::Quantity && iv.low->qty_numeric && iv.high->qty_numeric) {
		if (step.supplied && IsTemporalExpandUnit(step.unit)) {
			return std::vector<ExpandedInterval>();
		}
		return ExpandQuantityInterval(iv, step);
	}

	if (iv.bound_type == cql::BoundType::Time) {
		if (step.supplied && !IsTemporalExpandUnit(step.unit)) {
			return std::vector<ExpandedInterval>();
		}
		return ExpandTimeInterval(iv, step);
	}

	if (iv.bound_type == cql::BoundType::DateTime) {
		if (step.supplied && !IsTemporalExpandUnit(step.unit)) {
			return std::vector<ExpandedInterval>();
		}
		return ExpandTemporalInterval(iv, step);
	}

	return cql::NullOpt<std::vector<ExpandedInterval>>();
}

static cql::Optional<std::string> ExpandIntervalPointsJson(const cql::Interval &iv, const ExpandStep &step) {
	auto expanded = ExpandIntervalUnits(iv, step);
	if (!expanded) {
		return cql::NullOpt<std::string>();
	}
	return SerializeExpandedPoints(*expanded);
}

static cql::Optional<std::string> ExpandIntervalListJson(const std::vector<std::string> &intervals,
                                                         const ExpandStep &step) {
	if (!step.valid) {
		return cql::NullOpt<std::string>();
	}
	std::vector<ExpandedInterval> all;
	for (const auto &item : intervals) {
		// An element that is not an interval contributes nothing (Python
		// `_expand_impl` passes a JSONDecodeError / ValueError element).
		auto iv = cql::Interval::parse(item);
		if (!iv) {
			continue;
		}
		// CQL 1.5 §9 Expand: "If the list of intervals contains nulls, they
		// will be excluded" — a null-bound ELEMENT of a list is skipped
		// whatever its bracket, BEFORE any expansion, exactly as Python
		// `_expand_impl` skips it before `_expand_single_interval`. (The
		// single-interval point path keeps the bracket rule in
		// `ExpandIntervalUnits`.)
		if (!iv->low || !iv->high) {
			continue;
		}
		// Any other NullOpt is a NULL expansion of that element — the
		// evaluation-zone bound outside years 1..9999 (REV2A-007), a
		// non-positive or non-finite step, a bound that is not of the
		// interval's point type — and the whole scalar is NULL, the contract
		// of `ExpandIntervalPointsJson` / `ExpandPoints1Func` and of Python
		// (`if expanded is None: return None`). It used to `continue`, so
		// `expand1([Interval[@0001-01-01T00:30+05:00, @0001-01-01T01:00Z]])`
		// answered `[]` where the point form and Python answer NULL, and a
		// multi-element list silently dropped the element. A legitimately
		// EMPTY expansion is the `std::vector<ExpandedInterval>()` the
		// branches return (per of another point type, low past high, an
		// open null bound) and still contributes nothing.
		auto expanded = ExpandIntervalUnits(*iv, step);
		if (!expanded) {
			return cql::NullOpt<std::string>();
		}
		all.insert(all.end(), expanded->begin(), expanded->end());
		if (all.size() > MAX_EXPAND_POINTS) {
			ThrowExpandLimit("expand of " + std::to_string(intervals.size()) + " intervals");
		}
	}
	return SerializeExpandedIntervals(all);
}

DEFINE_ONE_STR_STR_UDF(ExpandPoints1Func, {
	auto iv = cql::Interval::parse(a_str);
	if (!iv) { result_mask.SetInvalid(i); continue; }
	ExpandStep step;
	auto expanded = ExpandIntervalPointsJson(*iv, step);
	if (!expanded) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *expanded);
})

static void ExpandPointsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat interval_data, per_data;
	args.data[0].ToUnifiedFormat(count, interval_data);
	args.data[1].ToUnifiedFormat(count, per_data);
	auto intervals = UnifiedVectorFormat::GetData<string_t>(interval_data);
	auto pers = UnifiedVectorFormat::GetData<string_t>(per_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto interval_idx = interval_data.sel->get_index(i);
		auto per_idx = per_data.sel->get_index(i);
		if (!interval_data.validity.RowIsValid(interval_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto iv = cql::Interval::parse(intervals[interval_idx].GetString());
		if (!iv) {
			result_mask.SetInvalid(i);
			continue;
		}
		ExpandStep step;
		if (per_data.validity.RowIsValid(per_idx)) {
			step = ParseExpandStep(pers[per_idx].GetString());
		}
		auto expanded = ExpandIntervalPointsJson(*iv, step);
		if (!expanded) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *expanded);
	}
}

static void ExpandListInternal(DataChunk &args, Vector &result, bool has_per) {
	idx_t count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<string_t>(child_data);

	UnifiedVectorFormat per_data;
	const string_t *pers = nullptr;
	if (has_per) {
		args.data[1].ToUnifiedFormat(count, per_data);
		pers = UnifiedVectorFormat::GetData<string_t>(per_data);
	}

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(list_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		ExpandStep step;
		if (has_per) {
			auto per_idx = per_data.sel->get_index(i);
			if (per_data.validity.RowIsValid(per_idx)) {
				step = ParseExpandStep(pers[per_idx].GetString());
			}
		}
		std::vector<std::string> intervals;
		auto &entry = list_entries[list_idx];
		for (idx_t offset = 0; offset < entry.length; offset++) {
			auto child_idx = child_data.sel->get_index(entry.offset + offset);
			if (child_data.validity.RowIsValid(child_idx)) {
				intervals.push_back(child_vals[child_idx].GetString());
			}
		}
		auto expanded = ExpandIntervalListJson(intervals, step);
		if (!expanded) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *expanded);
	}
}

static void Expand1Func(DataChunk &args, ExpressionState &state, Vector &result) {
	ExpandListInternal(args, result, false);
}

static void ExpandFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	ExpandListInternal(args, result, true);
}

// dateTimeNow() → VARCHAR: CQL Now(), `YYYY-MM-DDTHH:MM:SS.fff+HH:MM` in the
// evaluation request's offset (FHIR4-167; the same text as the Python engine).
static void DateTimeNowFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	std::string now_str = fhir4ds::evaluation_now_text();

	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<string_t>(result)[0] = StringVector::AddString(result, now_str);
}

// dateTimeToday() → VARCHAR
static void DateTimeTodayFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto today = GetToday();
	std::string today_str = today.to_string();

	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<string_t>(result)[0] = StringVector::AddString(result, today_str);
}

// dateTimeSameAs(a, b, precision) → BOOLEAN
static void DateTimeSameAsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, p_data);

	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);

		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto a_dt = cql::DateTimeValue::parse(a_vals[a_idx].GetString());
		auto b_dt = cql::DateTimeValue::parse(b_vals[b_idx].GetString());
		if (!a_dt || !b_dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto prec = cql::DateTimeValue::Precision::Millisecond;
		if (p_data.validity.RowIsValid(p_idx)) {
			std::string p_str = p_vals[p_idx].GetString();
			if (p_str == "year") {
				prec = cql::DateTimeValue::Precision::Year;
			} else if (p_str == "month") {
				prec = cql::DateTimeValue::Precision::Month;
			} else if (p_str == "day") {
				prec = cql::DateTimeValue::Precision::Day;
			} else if (p_str == "hour") {
				prec = cql::DateTimeValue::Precision::Hour;
			} else if (p_str == "minute") {
				prec = cql::DateTimeValue::Precision::Minute;
			} else if (p_str == "second") {
				prec = cql::DateTimeValue::Precision::Second;
			} else if (p_str == "millisecond") {
				prec = cql::DateTimeValue::Precision::Millisecond;
			}
		}
		result_data[i] = a_dt->compare_at_precision(*b_dt, prec) == 0;
	}
}

// dateTimeSameOrBefore/After follow same pattern — registering with SameAs structure
static void DateTimeSameOrBeforeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, p_data);

	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);

		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto a_dt = cql::DateTimeValue::parse(a_vals[a_idx].GetString());
		auto b_dt = cql::DateTimeValue::parse(b_vals[b_idx].GetString());
		if (!a_dt || !b_dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto prec = cql::DateTimeValue::Precision::Millisecond;
		if (p_data.validity.RowIsValid(p_idx)) {
			std::string p_str = p_vals[p_idx].GetString();
			if (p_str == "year") {
				prec = cql::DateTimeValue::Precision::Year;
			} else if (p_str == "month") {
				prec = cql::DateTimeValue::Precision::Month;
			} else if (p_str == "day") {
				prec = cql::DateTimeValue::Precision::Day;
			} else if (p_str == "hour") {
				prec = cql::DateTimeValue::Precision::Hour;
			} else if (p_str == "minute") {
				prec = cql::DateTimeValue::Precision::Minute;
			} else if (p_str == "second") {
				prec = cql::DateTimeValue::Precision::Second;
			} else if (p_str == "millisecond") {
				prec = cql::DateTimeValue::Precision::Millisecond;
			}
		}
		result_data[i] = a_dt->compare_at_precision(*b_dt, prec) <= 0;
	}
}

static void DateTimeSameOrAfterFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, p_data);

	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);

		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto a_dt = cql::DateTimeValue::parse(a_vals[a_idx].GetString());
		auto b_dt = cql::DateTimeValue::parse(b_vals[b_idx].GetString());
		if (!a_dt || !b_dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto prec = cql::DateTimeValue::Precision::Millisecond;
		if (p_data.validity.RowIsValid(p_idx)) {
			std::string p_str = p_vals[p_idx].GetString();
			if (p_str == "year") {
				prec = cql::DateTimeValue::Precision::Year;
			} else if (p_str == "month") {
				prec = cql::DateTimeValue::Precision::Month;
			} else if (p_str == "day") {
				prec = cql::DateTimeValue::Precision::Day;
			} else if (p_str == "hour") {
				prec = cql::DateTimeValue::Precision::Hour;
			} else if (p_str == "minute") {
				prec = cql::DateTimeValue::Precision::Minute;
			} else if (p_str == "second") {
				prec = cql::DateTimeValue::Precision::Second;
			} else if (p_str == "millisecond") {
				prec = cql::DateTimeValue::Precision::Millisecond;
			}
		}
		result_data[i] = a_dt->compare_at_precision(*b_dt, prec) >= 0;
	}
}

struct TemporalCompareResult {
	int cmp;
	bool certain;
};

static cql::Optional<cql::DateTimeValue::Precision> PrecisionFromName(const std::string &name) {
	if (name == "year") {
		return cql::DateTimeValue::Precision::Year;
	}
	if (name == "month") {
		return cql::DateTimeValue::Precision::Month;
	}
	if (name == "day") {
		return cql::DateTimeValue::Precision::Day;
	}
	if (name == "hour") {
		return cql::DateTimeValue::Precision::Hour;
	}
	if (name == "minute") {
		return cql::DateTimeValue::Precision::Minute;
	}
	if (name == "second") {
		return cql::DateTimeValue::Precision::Second;
	}
	if (name == "millisecond") {
		return cql::DateTimeValue::Precision::Millisecond;
	}
	return cql::NullOpt<cql::DateTimeValue::Precision>();
}

static int PrecisionRank(cql::DateTimeValue::Precision precision) {
	switch (precision) {
	case cql::DateTimeValue::Precision::Year:
		return 0;
	case cql::DateTimeValue::Precision::Month:
		return 1;
	case cql::DateTimeValue::Precision::Day:
		return 2;
	case cql::DateTimeValue::Precision::Hour:
		return 3;
	case cql::DateTimeValue::Precision::Minute:
		return 4;
	case cql::DateTimeValue::Precision::Second:
		return 5;
	case cql::DateTimeValue::Precision::Millisecond:
		return 6;
	}
	return 6;
}

static cql::DateTimeValue::Precision PrecisionByRank(int rank) {
	switch (rank) {
	case 0:
		return cql::DateTimeValue::Precision::Year;
	case 1:
		return cql::DateTimeValue::Precision::Month;
	case 2:
		return cql::DateTimeValue::Precision::Day;
	case 3:
		return cql::DateTimeValue::Precision::Hour;
	case 4:
		return cql::DateTimeValue::Precision::Minute;
	case 5:
		return cql::DateTimeValue::Precision::Second;
	default:
		return cql::DateTimeValue::Precision::Millisecond;
	}
}

// Precision ranks for the CQL §Time combined seconds+milliseconds rule: the two
// components are ONE decimal precision, with a null millisecond read as ".0"
// (see CompareTemporal and the list-element helpers below).
static constexpr int SECOND_RANK = 5;
static constexpr int MILLISECOND_RANK = 6;

// CQL #datetime-2 (cql-tests #88): an offset-less DateTime assumes the timezone
// offset of the evaluation request timestamp (the process-wide request state;
// FHIR4-167),
// so it normalizes with that offset rather than keeping its local components.
// Callers only reach here for hour-or-finer comparisons with at least one
// explicit offset operand; day-and-coarser comparisons stay on local
// components (CQL-14 doctrine). The normalizer lives in the cql library
// (cql/datetime.cpp) so the interval boundary comparison shares ONE
// implementation instead of growing a second copy.
static cql::DateTimeValue NormalizeForTemporalCompare(const cql::DateTimeValue &value) {
	return cql::normalize_for_temporal_compare(value, cql::evaluation_request_offset_minutes());
}

static int CompareTemporalComponents(const cql::DateTimeValue &left, const cql::DateTimeValue &right,
                                     cql::DateTimeValue::Precision precision) {
	if (left.year != right.year) {
		return left.year < right.year ? -1 : 1;
	}
	if (precision == cql::DateTimeValue::Precision::Year) {
		return 0;
	}
	if (left.month != right.month) {
		return left.month < right.month ? -1 : 1;
	}
	if (precision == cql::DateTimeValue::Precision::Month) {
		return 0;
	}
	if (left.day != right.day) {
		return left.day < right.day ? -1 : 1;
	}
	if (precision == cql::DateTimeValue::Precision::Day) {
		return 0;
	}
	if (left.hour != right.hour) {
		return left.hour < right.hour ? -1 : 1;
	}
	if (precision == cql::DateTimeValue::Precision::Hour) {
		return 0;
	}
	if (left.minute != right.minute) {
		return left.minute < right.minute ? -1 : 1;
	}
	if (precision == cql::DateTimeValue::Precision::Minute) {
		return 0;
	}
	if (left.second != right.second) {
		return left.second < right.second ? -1 : 1;
	}
	if (precision == cql::DateTimeValue::Precision::Second) {
		return 0;
	}
	if (left.millisecond != right.millisecond) {
		return left.millisecond < right.millisecond ? -1 : 1;
	}
	return 0;
}

static std::string ExtractTemporalOperand(const std::string &value) {
	if (!value.empty() && value[0] == '{') {
		auto iv = cql::Interval::parse(value);
		if (iv && iv->low) {
			return iv->low->to_string();
		}
	}
	return value;
}

static cql::Optional<TemporalCompareResult>
CompareTemporal(const std::string &left, const std::string &right,
                const cql::Optional<cql::DateTimeValue::Precision> &specified_precision,
                bool points_only = false) {
	// `points_only`: the CQL point predicates take POINTS. An interval-shaped operand
	// is not a point and must stay uncertain (SQL NULL), as the desktop authority does;
	// substituting its low bound answers a different question with a definite Boolean.
	// The precision-qualified helpers keep the substitution (native on desktop too).
	auto a_dt = cql::DateTimeValue::parse(points_only ? left : ExtractTemporalOperand(left));
	auto b_dt = cql::DateTimeValue::parse(points_only ? right : ExtractTemporalOperand(right));
	if (!a_dt || !b_dt) {
		return cql::NullOpt<TemporalCompareResult>();
	}

	// CQL 1.5 comparison signatures are same-type; there is no implicit
	// Time<->DateTime conversion. A mixed pair is undefined — report
	// uncertain rather than a definitive ordering from zero-filled date
	// components.
	if ((*a_dt).is_time != (*b_dt).is_time) {
		TemporalCompareResult res;
		res.cmp = 0;
		res.certain = false;
		return res;
	}

	cql::DateTimeValue::Precision target;
	bool specified = static_cast<bool>(specified_precision);
	// CQL 1.5: seconds and milliseconds are combined into a single decimal
	// precision for comparison; an unspecified milliseconds component is
	// treated as 0, so `T10:00:00.0 = T10:00:00` is certain (not uncertain).
	bool combined_sec_ms = false;
	if (specified) {
		target = *specified_precision;
	} else {
		auto a_rank = PrecisionRank((*a_dt).precision);
		auto b_rank = PrecisionRank((*b_dt).precision);
		combined_sec_ms = (a_rank == 5 && b_rank == 6) || (a_rank == 6 && b_rank == 5);
		target = PrecisionByRank(std::min(a_rank, b_rank));
		if (combined_sec_ms) {
			target = cql::DateTimeValue::Precision::Millisecond;
		}
	}

	cql::DateTimeValue left_dt = *a_dt;
	cql::DateTimeValue right_dt = *b_dt;
	bool normalize_timezone = ((*a_dt).has_tz || (*b_dt).has_tz) &&
	                          !(*a_dt).is_time && !(*b_dt).is_time &&
	                          PrecisionRank(target) >= PrecisionRank(cql::DateTimeValue::Precision::Hour);
	if (normalize_timezone) {
		left_dt = NormalizeForTemporalCompare(*a_dt);
		right_dt = NormalizeForTemporalCompare(*b_dt);
	}

	int target_rank = PrecisionRank(target);
	if (specified && (PrecisionRank(left_dt.precision) < target_rank || PrecisionRank(right_dt.precision) < target_rank)) {
		auto usable = PrecisionByRank(std::min(std::min(PrecisionRank(left_dt.precision), PrecisionRank(right_dt.precision)),
		                                       target_rank));
		int cmp = CompareTemporalComponents(left_dt, right_dt, usable);
		TemporalCompareResult res;
		res.cmp = cmp;
		res.certain = cmp != 0;
		return res;
	}

	int cmp = CompareTemporalComponents(left_dt, right_dt, target);
	bool certain = true;
	if (!specified && cmp == 0 && !combined_sec_ms &&
	    PrecisionRank(left_dt.precision) != PrecisionRank(right_dt.precision)) {
		certain = false;
	}

	TemporalCompareResult res;
	res.cmp = cmp;
	res.certain = certain;
	return res;
}

enum class TemporalPredicate { SameOrBefore, SameOrAfter, Before, After, SameAs };

static cql::Optional<bool> EvalTemporalPredicate(const TemporalCompareResult &cmp, TemporalPredicate predicate) {
	switch (predicate) {
	case TemporalPredicate::SameOrBefore:
		if (cmp.cmp < 0) {
			return true;
		}
		if (cmp.cmp > 0) {
			return false;
		}
		return cmp.certain ? cql::Optional<bool>(true) : cql::NullOpt<bool>();
	case TemporalPredicate::SameOrAfter:
		if (cmp.cmp > 0) {
			return true;
		}
		if (cmp.cmp < 0) {
			return false;
		}
		return cmp.certain ? cql::Optional<bool>(true) : cql::NullOpt<bool>();
	case TemporalPredicate::Before:
		if (cmp.cmp < 0) {
			return true;
		}
		if (cmp.cmp > 0) {
			return false;
		}
		return cmp.certain ? cql::Optional<bool>(false) : cql::NullOpt<bool>();
	case TemporalPredicate::After:
		if (cmp.cmp > 0) {
			return true;
		}
		if (cmp.cmp < 0) {
			return false;
		}
		return cmp.certain ? cql::Optional<bool>(false) : cql::NullOpt<bool>();
	case TemporalPredicate::SameAs:
		if (cmp.cmp != 0) {
			return false;
		}
		return cmp.certain ? cql::Optional<bool>(true) : cql::NullOpt<bool>();
	}
	return cql::NullOpt<bool>();
}

#define DEFINE_CQL_TEMPORAL_TWO_UDF(FuncName, predicate)                                                               \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat a_data, b_data;                                                                            \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                   \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                   \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                  \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<bool>(result);                                                          \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto a_idx = a_data.sel->get_index(i);                                                                     \
			auto b_idx = b_data.sel->get_index(i);                                                                     \
			if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {                            \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto cmp = CompareTemporal(a_vals[a_idx].GetString(), b_vals[b_idx].GetString(),                           \
			                           cql::NullOpt<cql::DateTimeValue::Precision>(), true);                                \
			if (!cmp) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto out = EvalTemporalPredicate(*cmp, predicate);                                                         \
			if (!out) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
			} else {                                                                                                   \
				result_data[i] = *out;                                                                                 \
			}                                                                                                          \
		}                                                                                                              \
	}

#define DEFINE_CQL_TEMPORAL_THREE_UDF(FuncName, predicate)                                                             \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat a_data, b_data, p_data;                                                                    \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                   \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                   \
		args.data[2].ToUnifiedFormat(count, p_data);                                                                   \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                  \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                  \
		auto p_vals = UnifiedVectorFormat::GetData<string_t>(p_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<bool>(result);                                                          \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto a_idx = a_data.sel->get_index(i);                                                                     \
			auto b_idx = b_data.sel->get_index(i);                                                                     \
			auto p_idx = p_data.sel->get_index(i);                                                                     \
			if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx) ||                            \
			    !p_data.validity.RowIsValid(p_idx)) {                                                                  \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto precision = PrecisionFromName(p_vals[p_idx].GetString());                                             \
			if (!precision) {                                                                                          \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto cmp = CompareTemporal(a_vals[a_idx].GetString(), b_vals[b_idx].GetString(), precision);               \
			if (!cmp) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto out = EvalTemporalPredicate(*cmp, predicate);                                                         \
			if (!out) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
			} else {                                                                                                   \
				result_data[i] = *out;                                                                                 \
			}                                                                                                          \
		}                                                                                                              \
	}

DEFINE_CQL_TEMPORAL_TWO_UDF(CqlSameOrBeforeFunc, TemporalPredicate::SameOrBefore)
DEFINE_CQL_TEMPORAL_TWO_UDF(CqlSameOrAfterFunc, TemporalPredicate::SameOrAfter)
DEFINE_CQL_TEMPORAL_TWO_UDF(CqlBeforeFunc, TemporalPredicate::Before)
DEFINE_CQL_TEMPORAL_TWO_UDF(CqlAfterFunc, TemporalPredicate::After)
DEFINE_CQL_TEMPORAL_TWO_UDF(CqlDateTimeEqualFunc, TemporalPredicate::SameAs)

// List-element temporal equality (§10.3/§10.4 Equal (List) elements):
// element comparisons follow the §Equal precision-uncertainty rule, so a
// second-vs-millisecond precision mismatch on a DateTime/DATE element is
// UNCERTAIN (null).
//
// TIME elements are the §Time exception (FHIR4-34): "Although the
// milliseconds are specified with a separate component, seconds and
// milliseconds are combined and represented as a Decimal for the purposes of
// comparison ... When milliseconds are null, they are combined as .0 ... This
// is true of all comparison operations for time values, whether explicit ...
// or implicit ... or when comparison is performed as part of other operations
// such as interval meets and overlaps."  So Time elements compare at
// millisecond precision with a null millisecond read as 0, which makes
//   { @T15:59:59.999, ... } properly includes @T15:59:59   -> false
// (official fixture CqlListOperatorsTest.xml::ProperContainsTimeNull; the
// point reads 15:59:59.000, so no element equals it) instead of null.
// This mirrors AMUX-171's interval-bound rule
// (extensions/cql/src/cql/interval.cpp) and the Python authority
// fhir4ds/cql/duckdb/udf/datetime.py::cqlDateTimeEqualListElement.
static void CqlDateTimeEqualListElementFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto a_dt = cql::DateTimeValue::parse(a_vals[a_idx].GetString());
		auto b_dt = cql::DateTimeValue::parse(b_vals[b_idx].GetString());
		if (!a_dt || !b_dt || (*a_dt).is_time != (*b_dt).is_time) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto a_rank = PrecisionRank((*a_dt).precision);
		auto b_rank = PrecisionRank((*b_dt).precision);
		// CQL 1.5 §Equal (DateTime and Time alike, every comparison): "for the
		// purposes of comparison, seconds and milliseconds are combined as a
		// single precision using a decimal, with decimal equality semantics"
		// (CQL 1.4; cql-tests cbba01a DateTimeIncludedInNoMillisecondsTrue).
		// List `contains` uses `=`, so the pair is decided here exactly as
		// point `=` and intervalEquals decide it (QA REV1B-003; Python
		// `_list_element_temporal_compare`).
		const bool time_combined_sec_ms =
		    (a_rank == SECOND_RANK && b_rank == MILLISECOND_RANK) ||
		    (a_rank == MILLISECOND_RANK && b_rank == SECOND_RANK);
		auto target = PrecisionByRank(std::min(a_rank, b_rank));
		if (time_combined_sec_ms) {
			target = cql::DateTimeValue::Precision::Millisecond;
		}
		auto a_use = (*a_dt), b_use = (*b_dt);
		if (((*a_dt).has_tz || (*b_dt).has_tz) && !(*a_dt).is_time && !(*b_dt).is_time &&
		    PrecisionRank(target) >= PrecisionRank(cql::DateTimeValue::Precision::Hour)) {
			a_use = NormalizeForTemporalCompare(*a_dt);
			b_use = NormalizeForTemporalCompare(*b_dt);
		}
		int cmp = CompareTemporalComponents(a_use, b_use, target);
		if (cmp != 0) {
			result_data[i] = false;
			continue;
		}
		// Equal at the compared precision: uncertain whenever precisions
		// differ, EXCEPT the TIME second/millisecond pair, which is one
		// combined decimal precision (§Time).
		if (a_rank != b_rank && !time_combined_sec_ms) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = true;
	}
}

// List-element temporal EQUIVALENCE (§6.1.2 Equivalent, CQL 2.0 `~in`/
// `~contains`): unlike equality, a precision mismatch is FALSE (never null),
// and equivalent-by-instant values are TRUE. TIME elements combine
// seconds+milliseconds exactly as equality does (see the §Time note above),
// while DateTime/DATE elements keep their authored precision, so
//   { @T15:59:59 }             ~contains @T15:59:59.000             -> true
//   { @2017-09-01T00:00:00.000 } ~contains @2017-09-01T00:00:00     -> false
// Mirrors fhir4ds/cql/duckdb/udf/datetime.py::cqlDateTimeEquivalentListElement
// (the desktop conformance authority); the public SQL-time-only/browser
// surface previously had no such function at all, so the macro
// CQLListContainsTemporalEquivalent raised a Catalog error there.
static void CqlDateTimeEquivalentListElementFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	// Equivalent is always true-or-false (§6.1.2), so this function never
	// invalidates a row and leaves the result validity mask all-valid.
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		const bool a_valid = a_data.validity.RowIsValid(a_idx);
		const bool b_valid = b_data.validity.RowIsValid(b_idx);
		// §6.1.2: null ~ null is true; a one-sided null is FALSE (never null).
		if (!a_valid && !b_valid) {
			result_data[i] = true;
			continue;
		}
		if (!a_valid || !b_valid) {
			result_data[i] = false;
			continue;
		}
		auto a_dt = cql::DateTimeValue::parse(a_vals[a_idx].GetString());
		auto b_dt = cql::DateTimeValue::parse(b_vals[b_idx].GetString());
		if (!a_dt || !b_dt || (*a_dt).is_time != (*b_dt).is_time) {
			// Unparseable or mixed Time/DateTime pair: no CQL equivalence.
			result_data[i] = false;
			continue;
		}
		auto a_rank = PrecisionRank((*a_dt).precision);
		auto b_rank = PrecisionRank((*b_dt).precision);
		// Seconds+milliseconds are ONE combined decimal precision for DateTime
		// elements too (§Equal, see CqlDateTimeEqualListElementFunc).
		const bool time_combined_sec_ms =
		    (a_rank == SECOND_RANK && b_rank == MILLISECOND_RANK) ||
		    (a_rank == MILLISECOND_RANK && b_rank == SECOND_RANK);
		auto target = PrecisionByRank(std::min(a_rank, b_rank));
		if (time_combined_sec_ms) {
			target = cql::DateTimeValue::Precision::Millisecond;
		}
		auto a_use = (*a_dt), b_use = (*b_dt);
		if (((*a_dt).has_tz || (*b_dt).has_tz) && !(*a_dt).is_time && !(*b_dt).is_time &&
		    PrecisionRank(target) >= PrecisionRank(cql::DateTimeValue::Precision::Hour)) {
			a_use = NormalizeForTemporalCompare(*a_dt);
			b_use = NormalizeForTemporalCompare(*b_dt);
		}
		int cmp = CompareTemporalComponents(a_use, b_use, target);
		result_data[i] = cmp == 0 && (a_rank == b_rank || time_combined_sec_ms);
	}
}
DEFINE_CQL_TEMPORAL_THREE_UDF(CqlSameOrBeforePFunc, TemporalPredicate::SameOrBefore)
DEFINE_CQL_TEMPORAL_THREE_UDF(CqlSameOrAfterPFunc, TemporalPredicate::SameOrAfter)
DEFINE_CQL_TEMPORAL_THREE_UDF(CqlBeforePFunc, TemporalPredicate::Before)
DEFINE_CQL_TEMPORAL_THREE_UDF(CqlAfterPFunc, TemporalPredicate::After)
DEFINE_CQL_TEMPORAL_THREE_UDF(CqlSameAsPFunc, TemporalPredicate::SameAs)

static std::string NormalizeUnitName(const std::string &unit) {
	std::string u = LowerAscii(unit);
	if (!u.empty() && u.back() == 's') {
		u.pop_back();
	}
	if (u == "a") {
		return "year";
	}
	if (u == "mo") {
		return "month";
	}
	if (u == "wk") {
		return "week";
	}
	if (u == "d") {
		return "day";
	}
	if (u == "h") {
		return "hour";
	}
	if (u == "min") {
		return "minute";
	}
	if (u == "s") {
		return "second";
	}
	if (u == "ms") {
		return "millisecond";
	}
	return u;
}

static cql::DateTimeValue::Precision InferPrecisionFromText(const std::string &value) {
	std::string s = value;
	for (char tz : {'+', 'Z'}) {
		auto idx = s.find(tz, 10);
		if (idx != std::string::npos) {
			s = s.substr(0, idx);
			break;
		}
	}
	if (s.size() > 10) {
		for (size_t pos = s.size(); pos-- > 10;) {
			if (s[pos] == '-') {
				s = s.substr(0, pos);
				break;
			}
		}
	}
	if (!s.empty() && (s[0] == 'T' || (s.find(':') != std::string::npos && s.find('-') == std::string::npos))) {
		if (s.find('.') != std::string::npos) return cql::DateTimeValue::Precision::Millisecond;
		size_t colons = std::count(s.begin(), s.end(), ':');
		if (colons >= 2) return cql::DateTimeValue::Precision::Second;
		if (colons >= 1) return cql::DateTimeValue::Precision::Minute;
		return cql::DateTimeValue::Precision::Hour;
	}
	auto t_pos = s.find('T');
	if (t_pos == std::string::npos) {
		t_pos = s.find(' ');
	}
	if (t_pos != std::string::npos) {
		std::string time_part = s.substr(t_pos + 1);
		if (time_part.empty()) {
			std::string date_part = s.substr(0, t_pos);
			size_t dashes = std::count(date_part.begin(), date_part.end(), '-');
			if (dashes >= 2) return cql::DateTimeValue::Precision::Day;
			if (dashes == 1) return cql::DateTimeValue::Precision::Month;
			return cql::DateTimeValue::Precision::Year;
		}
		if (time_part.find('.') != std::string::npos) return cql::DateTimeValue::Precision::Millisecond;
		size_t colons = std::count(time_part.begin(), time_part.end(), ':');
		if (colons >= 2) return cql::DateTimeValue::Precision::Second;
		if (colons >= 1) return cql::DateTimeValue::Precision::Minute;
		return cql::DateTimeValue::Precision::Hour;
	}
	size_t dashes = std::count(s.begin(), s.end(), '-');
	if (dashes >= 2) return cql::DateTimeValue::Precision::Day;
	if (dashes == 1) return cql::DateTimeValue::Precision::Month;
	return cql::DateTimeValue::Precision::Year;
}

static cql::DateTimeValue HighBoundaryValue(const std::string &value) {
	auto parsed = cql::DateTimeValue::parse(value);
	cql::DateTimeValue out = parsed ? *parsed : cql::DateTimeValue();
	out.precision = InferPrecisionFromText(value);
	int rank = PrecisionRank(out.precision);
	if (rank < PrecisionRank(cql::DateTimeValue::Precision::Millisecond)) out.millisecond = 999;
	if (rank < PrecisionRank(cql::DateTimeValue::Precision::Second)) out.second = 59;
	if (rank < PrecisionRank(cql::DateTimeValue::Precision::Minute)) out.minute = 59;
	if (rank < PrecisionRank(cql::DateTimeValue::Precision::Hour)) out.hour = 23;
	if (!out.is_time && rank < PrecisionRank(cql::DateTimeValue::Precision::Day)) {
		out.day = CqlDaysInMonth(out.year, out.month);
	}
	if (!out.is_time && rank < PrecisionRank(cql::DateTimeValue::Precision::Month)) {
		out.month = 12;
		out.day = 31;
	}
	return out;
}

static cql::DateTimeValue DurationHighBoundaryValue(const std::string &value,
                                                    cql::DateTimeValue::Precision unit_precision) {
	auto parsed = cql::DateTimeValue::parse(value);
	cql::DateTimeValue out = parsed ? *parsed : cql::DateTimeValue();
	out.precision = InferPrecisionFromText(value);
	int current_rank = PrecisionRank(out.precision);
	int target_rank = PrecisionRank(unit_precision);

	// When the operand lacks month precision (year-only), max the month
	// to December and zero finer components. This applies for ANY target
	// precision (year-or-finer) because the operand's missing month is
	// uncertain and must be maxed to give the highest possible duration.
	// Day is zeroed to 1 so that no partial-month period is counted as
	// whole for month-or-finer target precisions.
	//
	// For year-target duration with a year-precision operand, the uncertain
	// month/day must be maxed (month=December, day=1) so the year count
	// reflects the maximum possible whole years. For example,
	// years between @2012-06-01 and @2014 is Interval[1, 2], not 1.
	// The official conformance test
	// `years between DateTime(2005) and DateTime(2010) // Interval[4, 5]`
	// exercises this path.
	if (!out.is_time && current_rank < PrecisionRank(cql::DateTimeValue::Precision::Month)) {
		out.month = 12;
		out.day = 1;
		out.hour = 0;
		out.minute = 0;
		out.second = 0;
		out.millisecond = 0;
	}
	if (!out.is_time && current_rank < PrecisionRank(cql::DateTimeValue::Precision::Day) &&
	    target_rank >= PrecisionRank(cql::DateTimeValue::Precision::Day)) {
		out.day = CqlDaysInMonth(out.year, out.month);
		out.hour = 0;
		out.minute = 0;
		out.second = 0;
		out.millisecond = 0;
	}
	if (current_rank < PrecisionRank(cql::DateTimeValue::Precision::Hour) &&
	    target_rank >= PrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		out.hour = 23;
		out.minute = 0;
		out.second = 0;
		out.millisecond = 0;
	}
	if (current_rank < PrecisionRank(cql::DateTimeValue::Precision::Minute) &&
	    target_rank >= PrecisionRank(cql::DateTimeValue::Precision::Minute)) {
		out.minute = 59;
		out.second = 0;
		out.millisecond = 0;
	}
	if (current_rank < PrecisionRank(cql::DateTimeValue::Precision::Second) &&
	    target_rank >= PrecisionRank(cql::DateTimeValue::Precision::Second)) {
		out.second = 59;
		out.millisecond = 0;
	}
	if (current_rank < PrecisionRank(cql::DateTimeValue::Precision::Millisecond) &&
	    target_rank >= PrecisionRank(cql::DateTimeValue::Precision::Millisecond)) {
		out.millisecond = 999;
	}
	return out;
}

static cql::Optional<int64_t> ComputeDurationBetweenValue(const cql::DateTimeValue &start,
                                                          const cql::DateTimeValue &end,
                                                          const std::string &unit,
                                                          bool is_week) {
	std::string u = NormalizeUnitName(unit);
	if (u == "year") {
		return DurationInCalendarYears(start, end);
	}
	if (u == "month") {
		return DurationInCalendarMonths(start, end);
	}
	// CQL 1.5 §Duration: "When computing the duration between DateTime values
	// with different timezone offsets, the values are normalized to the
	// timezone offset of the evaluation request timestamp, but only when the
	// comparison precision is hours, minutes, seconds, or milliseconds" (day
	// and week read the written wall clock below).  An offset-less operand
	// already sits in that zone (§ToDateTime: "If no timezone offset is
	// supplied, the timezone offset of the evaluation request timestamp is
	// assumed"), so it takes the request offset instead of making the result
	// null (QA-D22-004 / QA-D22-005; Python `_assume_request_offset`).
	int64_t delta = ToEpochMillisForElapsed(AssumeRequestOffset(end)) -
	                ToEpochMillisForElapsed(AssumeRequestOffset(start));
	// CQL §Duration: different offsets are normalized to the evaluation-request
	// offset "only when the comparison precision is hours, minutes, seconds, or
	// milliseconds". Day and week read the WRITTEN components as wall-clock
	// periods truncated toward zero (cql-tests c93dd1e: `days between
	// @2017-03-12T00:00:00-07:00 and @2017-03-13T00:00:00-06:00` is 1). Mirrors
	// Python `_compute_duration`.
	int64_t wall_delta = end.to_epoch_millis() - start.to_epoch_millis();
	if (is_week || u == "week") {
		return static_cast<int64_t>(static_cast<double>(wall_delta) / static_cast<double>(MS_PER_DAY * 7));
	}
	if (u == "day") {
		return static_cast<int64_t>(static_cast<double>(wall_delta) / static_cast<double>(MS_PER_DAY));
	}
	if (u == "hour") {
		return static_cast<int64_t>(static_cast<double>(delta) / static_cast<double>(MS_PER_HOUR));
	}
	if (u == "minute") {
		return static_cast<int64_t>(static_cast<double>(delta) / static_cast<double>(MS_PER_MINUTE));
	}
	if (u == "second") {
		return static_cast<int64_t>(static_cast<double>(delta) / static_cast<double>(MS_PER_SECOND));
	}
	if (u == "millisecond") {
		return delta;
	}
	return cql::NullOpt<int64_t>();
}

static cql::Optional<int64_t> ComputeDifferenceBetweenValue(const cql::DateTimeValue &start,
                                                            const cql::DateTimeValue &end,
                                                            const std::string &unit,
                                                            bool is_week) {
	std::string u = NormalizeUnitName(unit);
	if (u == "year") {
		return cql::AgeCalculator::diff_years(start, end);
	}
	if (u == "month") {
		return cql::AgeCalculator::diff_months(start, end);
	}
	if (is_week || u == "week") {
		// CQL 1.5 §8.7 Difference: "For calculations involving weeks, Sunday
		// is considered to be the first day of the week for the purposes of
		// determining the number of boundaries crossed." Count Sunday
		// boundaries, not whole elapsed weeks. Julian Day Number 0 is a
		// Monday, so Sunday JDNs are ≡ 6 (mod 7) and (jdn + 1) / 7 is the
		// Sunday-based week index; the difference increments exactly once per
		// Sunday crossed. JDNs are positive for the CQL date range.
		int64_t start_week = (start.to_julian_day() + 1) / 7;
		int64_t end_week = (end.to_julian_day() + 1) / 7;
		return end_week - start_week;
	}
	if (u == "day") {
		return cql::AgeCalculator::diff_days(start, end);
	}
	// An offset-less operand takes the evaluation-request offset, as in
	// ComputeDurationBetweenValue.
	const cql::DateTimeValue start_utc = AssumeRequestOffset(start);
	const cql::DateTimeValue end_utc = AssumeRequestOffset(end);
	// CQL 1.5 §8.7 Difference: "returns the number of boundaries crossed
	// for the specified precision" — for sub-day precisions a boundary is a
	// unit mark on the (offset-normalized) timeline, so the count is the
	// difference of floor(epoch/unit) boundary indices, NOT truncation of
	// the elapsed duration (that is §8.8 Duration semantics). Epoch millis
	// can be negative for dates before 1970, so floor division is required.
	int64_t unit_ms = 0;
	if (u == "hour") {
		unit_ms = MS_PER_HOUR;
	} else if (u == "minute") {
		unit_ms = MS_PER_MINUTE;
	} else if (u == "second") {
		unit_ms = MS_PER_SECOND;
	} else if (u == "millisecond") {
		unit_ms = 1;
	} else {
		return cql::NullOpt<int64_t>();
	}
	return FloorDivInt64(ToEpochMillisForElapsed(end_utc), unit_ms) -
	       FloorDivInt64(ToEpochMillisForElapsed(start_utc), unit_ms);
}

// In the §22.21 uncertainty path a naive (offset-less) boundary takes the
// evaluation-request offset (UTC by default), exactly like the crisp elapsed
// path (AssumeRequestOffset); Python's `_low_boundary` / `_high_boundary`
// keep the authored offset and `_assume_request_offset` supplies the request
// one.
static cql::DateTimeValue AsUtcIfNaive(cql::DateTimeValue v) {
	return AssumeRequestOffset(v);
}

// FHIR4-71 / AMUX-171: CQL §Types/Time makes seconds and milliseconds ONE
// combined decimal precision — "when milliseconds are null, they are combined
// as .0" — so both collapse onto a single ladder rung for the AGE family.
// Keep in lockstep with
// fhir4ds/cql/duckdb/udf/datetime.py::_combined_second_ms_level.
static int CombinedSecondMsLevel(int rank) {
	const int second_rank = PrecisionRank(cql::DateTimeValue::Precision::Second);
	return rank >= second_rank ? second_rank : rank;
}

// Ladder rung an AGE operand must reach for a certain (crisp) result. Sub-day
// targets normally need one component FINER than the requested unit, but the
// seconds+milliseconds collapse saturates the ladder: a second-precision
// operand is exact at .000. Keep in lockstep with
// fhir4ds/cql/duckdb/udf/datetime.py::_age_exact_precision_requirement.
static int AgeExactPrecisionRequirement(int unit_rank) {
	const int second_rank = PrecisionRank(cql::DateTimeValue::Precision::Second);
	return unit_rank >= second_rank ? second_rank : unit_rank + 1;
}

// `treat_second_as_exact` is the FHIR4-71 AGE-family carve-out. The age
// operators are duration calculations, but their operands are clinically exact
// at the finest precision the author wrote: since seconds and milliseconds are
// ONE combined decimal precision (AMUX-171), a second-precision operand pins
// .000 and the age is CRISP, not a one-second uncertainty window. Generic
// `duration between` / `difference between` keep the strict finer-than-target
// rule (their official fixtures pin uncertainty intervals, e.g.
// `months between @2012-01-02 and @2012` -> Interval[0, 10]); only the age
// call sites pass true, so the carve-out is visible where it matters.
static cql::Optional<std::string> CqlDurationBetweenString(const std::string &start_text,
                                                           const std::string &end_text,
                                                           const std::string &unit_text,
                                                           bool treat_second_as_exact = false) {
	auto start = cql::DateTimeValue::parse(start_text);
	auto end = cql::DateTimeValue::parse(end_text);
	if (!start || !end) {
		return cql::NullOpt<std::string>();
	}
	std::string unit = NormalizeUnitName(unit_text);
	bool is_week = unit == "week";
	std::string duration_unit = is_week ? "day" : unit;
	auto unit_precision = PrecisionFromName(duration_unit);
	if (!unit_precision) {
		return cql::NullOpt<std::string>();
	}
	int unit_rank = PrecisionRank(*unit_precision);
	int start_rank = PrecisionRank(InferPrecisionFromText(start_text));
	int end_rank = PrecisionRank(InferPrecisionFromText(end_text));
	bool date_only = start_text.find('T') == std::string::npos && end_text.find('T') == std::string::npos &&
	                 !start->is_time && !end->is_time;
	bool date_unit = duration_unit == "year" || duration_unit == "month" || duration_unit == "day";
	bool date_fully_specified = date_only && date_unit &&
	                            start_rank == PrecisionRank(cql::DateTimeValue::Precision::Day) &&
	                            end_rank == PrecisionRank(cql::DateTimeValue::Precision::Day);
	bool both_sufficient_precision;
	if (date_unit && (duration_unit == "year" || duration_unit == "month")) {
		// Calendar year/month durations depend on the (possibly unknown)
		// day-of-month of both operands, so a certain result requires at
		// least day precision on BOTH sides. A month-precision operand
		// yields an uncertainty interval, mirroring the official test
		// `years between DateTime(2005) and DateTime(2010) // Interval[4,5]`.
		both_sufficient_precision = start_rank >= 2 && end_rank >= 2;
	} else if (date_unit && !date_fully_specified) {
		both_sufficient_precision = start_rank > unit_rank && end_rank > unit_rank;
	} else {
		// Sub-day targets need one component FINER than the requested unit on
		// both sides: an operand whose precision is exactly the requested unit
		// still has unknown finer components (an hour-precision 'T06' is any
		// instant in [06:00:00.000, 06:59:59.999]), so the duration ranges over
		// whole units (cql-tests #183: `hours between @T06 and @T07:00:00` is
		// [0, 1]; CQL 1.5 Language Semantics "Determining Difference and
		// Duration"). Keep in lockstep with
		// fhir4ds/cql/duckdb/udf/datetime.py::_duration_between_with_uncertainty.
		if (treat_second_as_exact) {
			// FHIR4-71 age carve-out: seconds and milliseconds are one combined
			// decimal precision (AMUX-171), so a second-precision operand is
			// EXACT at .000 and the age is crisp. Coarser operands (an
			// hour-precision @T06, a day-precision birthDate asked for seconds)
			// keep their uncertainty intervals.
			int required = AgeExactPrecisionRequirement(unit_rank);
			both_sufficient_precision = CombinedSecondMsLevel(start_rank) >= required &&
			                            CombinedSecondMsLevel(end_rank) >= required;
		} else {
			both_sufficient_precision = start_rank > unit_rank && end_rank > unit_rank;
		}
	}
	if (both_sufficient_precision || date_fully_specified) {
		auto duration = ComputeDurationBetweenValue(*start, *end, unit_text, is_week);
		if (!duration) return cql::NullOpt<std::string>();
		return std::to_string(*duration);
	}

	auto start_high = HighBoundaryValue(start_text);
	// Only a genuine DATE value (no 'T' marker, not a Time value) keeps the
	// midnight convention: CQL 1.5 §Types/Date makes a day-precision Date a
	// COMPLETE value, so for calendar (year/month) durations the uncertain
	// start must not inject a phantom 23:59:59.999 that would flip an exact
	// anniversary boundary, and for day/week targets its intra-day range must
	// not shave a partial day off the minimum (spec example
	// `days between Date(2014, 1, 15) and Date(2014, 2, 1) // 17 days`).
	//
	// A DateTime operand (`DateTime(2014, 1, 15)` lowers to the trailing-'T'
	// day-precision marker, '2014-01-15T') is NOT complete: §Types/DateTime
	// values with partial precision are "an undefined DateTime occurring
	// sometime during" that day — [@2014-01-15T00:00:00.000,
	// @2014-01-15T23:59:59.999] — so the AMUX-169 / cql-tests #183 minimum uses
	// the LATEST possible value of the first comparand:
	// `days between DateTime(2014, 1, 15) and DateTime(2014, 2)` is
	// Interval[16, 44]. Sub-day targets KEEP the full 23:59:59.999 boundary.
	// Keep in lockstep with
	// fhir4ds/cql/duckdb/udf/datetime.py::_duration_between_with_uncertainty.
	bool start_is_date_value = start_text.find('T') == std::string::npos && !start->is_time;
	if (start_is_date_value && date_unit) {
		start_high.hour = 0;
		start_high.minute = 0;
		start_high.second = 0;
		start_high.millisecond = 0;
	}
	auto end_high = DurationHighBoundaryValue(end_text, *unit_precision);
	bool tz_mismatch = start->has_tz != end->has_tz;
	cql::DateTimeValue start_hi = tz_mismatch ? AsUtcIfNaive(start_high) : start_high;
	cql::DateTimeValue end_lo = tz_mismatch ? AsUtcIfNaive(*end) : *end;
	cql::DateTimeValue start_lo = tz_mismatch ? AsUtcIfNaive(*start) : *start;
	cql::DateTimeValue end_hi = tz_mismatch ? AsUtcIfNaive(end_high) : end_high;
	auto min_val = ComputeDurationBetweenValue(start_hi, end_lo, unit_text, is_week);
	auto max_val = ComputeDurationBetweenValue(start_lo, end_hi, unit_text, is_week);
	if (!min_val || !max_val) return cql::NullOpt<std::string>();
	if (*min_val == *max_val) {
		return std::to_string(*min_val);
	}
	std::ostringstream oss;
	oss << "{\"start\":" << *min_val << ",\"end\":" << *max_val
	    << ",\"lowClosed\":true,\"highClosed\":true}";
	return oss.str();
}

// =====================================================================
// Age UDFs (CQL §Age/§AgeAt/§CalculateAge/§CalculateAgeAt)
//
// Every age operator is defined in terms of a duration calculation, so all
// of them delegate to the §22.21 duration engine: an integer string when
// the result is certain, a closed-interval JSON string when the birthDate
// (or asOf) precision is below the requested unit. A definitive negative
// age is clinically invalid and returns NULL.
// =====================================================================
static cql::Optional<std::string> AgeTextGuarded(cql::Optional<std::string> value) {
	if (!value) {
		return value;
	}
	const std::string &text = *value;
	if (text.empty()) {
		return value;
	}
	size_t pos = 0;
	try {
		int64_t scalar = std::stoll(text, &pos);
		if (pos == text.size() && scalar < 0) {
			return cql::NullOpt<std::string>();
		}
	} catch (const std::exception &) {
		// interval JSON — surfaced per spec
	}
	return value;
}

static std::string AgeTodayText() {
	auto t = GetToday();
	char buf[16];
	std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d", t.year, t.month, t.day);
	return std::string(buf);
}

static std::string AgeNowText() {
	// The evaluation request timestamp at the request offset, second precision
	// (the Python engine's `_age_current_reference`; FHIR4-167).
	const auto c = fhir4ds::evaluation_now_components();
	char buf[32];
	std::snprintf(buf, sizeof(buf), "%04d-%02u-%02uT%02u:%02u:%02u", c.year, c.month, c.day, c.hour, c.minute,
	              c.second);
	return std::string(buf);
}

// unit: "year"|"month"|"week"|"day" use Today(); hour-or-finer use Now()
static std::string AgeReferenceText(const std::string &unit) {
	return (unit == "hour" || unit == "minute" || unit == "second") ? AgeNowText() : AgeTodayText();
}

// FHIR4-71: the age family opts into the seconds+milliseconds combined-precision
// carve-out (AMUX-171) — a second-precision operand is exact, so the age is
// crisp. Generic duration/difference keeps the strict finer-than-target rule.
static cql::Optional<std::string> AgeFromStringTexts(const std::string &birth_text, const std::string &as_of_text,
                                                     const std::string &unit) {
	return AgeTextGuarded(CqlDurationBetweenString(birth_text, as_of_text, unit, /*treat_second_as_exact=*/true));
}

#define DEFINE_AGE_TEXT_UDF(FuncName, unit)                                                                            \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat res_data;                                                                                  \
		args.data[0].ToUnifiedFormat(count, res_data);                                                                 \
		auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);                                             \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		auto as_of = AgeReferenceText(unit);                                                                           \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto idx = res_data.sel->get_index(i);                                                                     \
			if (!res_data.validity.RowIsValid(idx)) {                                                                  \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto birth = cql::AgeCalculator::extract_birthdate_text(resources[idx].GetData(),                          \
			                                                        resources[idx].GetSize());                           \
			if (!birth) {                                                                                              \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto age = AgeFromStringTexts(*birth, as_of, unit);                                                        \
			if (!age) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
			} else {                                                                                                   \
				fhir4ds_compat::data<string_t>(result)[i] =                                                             \
				    StringVector::AddString(result, *age);                                                             \
			}                                                                                                          \
		}                                                                                                              \
	}

#define DEFINE_AGE_AT_TEXT_UDF(FuncName, unit)                                                                          \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat res_data, date_data;                                                                       \
		args.data[0].ToUnifiedFormat(count, res_data);                                                                 \
		args.data[1].ToUnifiedFormat(count, date_data);                                                                \
		auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);                                             \
		auto dates = UnifiedVectorFormat::GetData<string_t>(date_data);                                                \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto r_idx = res_data.sel->get_index(i);                                                                   \
			auto d_idx = date_data.sel->get_index(i);                                                                  \
			if (!res_data.validity.RowIsValid(r_idx) || !date_data.validity.RowIsValid(d_idx)) {                       \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto birth = cql::AgeCalculator::extract_birthdate_text(resources[r_idx].GetData(),                        \
			                                                        resources[r_idx].GetSize());                         \
			if (!birth) {                                                                                              \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto age = AgeFromStringTexts(*birth, dates[d_idx].GetString(), unit);                                     \
			if (!age) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
			} else {                                                                                                   \
				fhir4ds_compat::data<string_t>(result)[i] =                                                             \
				    StringVector::AddString(result, *age);                                                             \
			}                                                                                                          \
		}                                                                                                              \
	}

#define DEFINE_CALCULATE_AGE_TEXT_UDF(FuncName, unit)                                                                   \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat birth_data;                                                                                \
		args.data[0].ToUnifiedFormat(count, birth_data);                                                               \
		auto births = UnifiedVectorFormat::GetData<string_t>(birth_data);                                              \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		auto as_of = AgeReferenceText(unit);                                                                           \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto b_idx = birth_data.sel->get_index(i);                                                                 \
			if (!birth_data.validity.RowIsValid(b_idx)) {                                                              \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto age = AgeFromStringTexts(births[b_idx].GetString(), as_of, unit);                                     \
			if (!age) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
			} else {                                                                                                   \
				fhir4ds_compat::data<string_t>(result)[i] =                                                             \
				    StringVector::AddString(result, *age);                                                             \
			}                                                                                                          \
		}                                                                                                              \
	}

#define DEFINE_CALCULATE_AGE_AT_TEXT_UDF(FuncName, unit)                                                                \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat birth_data, date_data;                                                                     \
		args.data[0].ToUnifiedFormat(count, birth_data);                                                               \
		args.data[1].ToUnifiedFormat(count, date_data);                                                                \
		auto births = UnifiedVectorFormat::GetData<string_t>(birth_data);                                              \
		auto dates = UnifiedVectorFormat::GetData<string_t>(date_data);                                                \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto b_idx = birth_data.sel->get_index(i);                                                                 \
			auto d_idx = date_data.sel->get_index(i);                                                                  \
			if (!birth_data.validity.RowIsValid(b_idx) || !date_data.validity.RowIsValid(d_idx)) {                     \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto age = AgeFromStringTexts(births[b_idx].GetString(), dates[d_idx].GetString(), unit);                  \
			if (!age) {                                                                                                \
				result_mask.SetInvalid(i);                                                                             \
			} else {                                                                                                   \
				fhir4ds_compat::data<string_t>(result)[i] =                                                             \
				    StringVector::AddString(result, *age);                                                             \
			}                                                                                                          \
		}                                                                                                              \
	}

DEFINE_AGE_TEXT_UDF(AgeInYearsFunc, "year")
DEFINE_AGE_TEXT_UDF(AgeInMonthsFunc, "month")
DEFINE_AGE_TEXT_UDF(AgeInWeeksFunc, "week")
DEFINE_AGE_TEXT_UDF(AgeInDaysFunc, "day")
DEFINE_AGE_TEXT_UDF(AgeInHoursFunc, "hour")
DEFINE_AGE_TEXT_UDF(AgeInMinutesFunc, "minute")
DEFINE_AGE_TEXT_UDF(AgeInSecondsFunc, "second")
DEFINE_AGE_AT_TEXT_UDF(AgeInYearsAtFunc, "year")
DEFINE_AGE_AT_TEXT_UDF(AgeInMonthsAtFunc, "month")
DEFINE_AGE_AT_TEXT_UDF(AgeInWeeksAtFunc, "week")
DEFINE_AGE_AT_TEXT_UDF(AgeInDaysAtFunc, "day")
DEFINE_AGE_AT_TEXT_UDF(AgeInHoursAtFunc, "hour")
DEFINE_AGE_AT_TEXT_UDF(AgeInMinutesAtFunc, "minute")
DEFINE_AGE_AT_TEXT_UDF(AgeInSecondsAtFunc, "second")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInYearsFunc, "year")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInMonthsFunc, "month")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInWeeksFunc, "week")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInDaysFunc, "day")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInHoursFunc, "hour")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInMinutesFunc, "minute")
DEFINE_CALCULATE_AGE_TEXT_UDF(CalculateAgeInSecondsFunc, "second")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInYearsAtFunc, "year")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInMonthsAtFunc, "month")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInWeeksAtFunc, "week")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInDaysAtFunc, "day")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInHoursAtFunc, "hour")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInMinutesAtFunc, "minute")
DEFINE_CALCULATE_AGE_AT_TEXT_UDF(CalculateAgeInSecondsAtFunc, "second")

static cql::Optional<std::string> CqlDifferenceBetweenString(const std::string &start_text,
                                                             const std::string &end_text,
                                                             const std::string &unit_text) {
	auto start = cql::DateTimeValue::parse(start_text);
	auto end = cql::DateTimeValue::parse(end_text);
	if (!start || !end) {
		return cql::NullOpt<std::string>();
	}
	std::string unit = NormalizeUnitName(unit_text);
	bool is_week = unit == "week";
	std::string difference_unit = is_week ? "day" : unit;
	auto unit_precision = PrecisionFromName(difference_unit);
	if (!unit_precision) {
		return cql::NullOpt<std::string>();
	}
	int unit_rank = PrecisionRank(*unit_precision);
	int start_rank = PrecisionRank(InferPrecisionFromText(start_text));
	int end_rank = PrecisionRank(InferPrecisionFromText(end_text));
	bool date_only = start_text.find('T') == std::string::npos && end_text.find('T') == std::string::npos &&
	                 !start->is_time && !end->is_time;
	bool date_unit = difference_unit == "year" || difference_unit == "month" || difference_unit == "day";
	bool both_sufficient_precision = start_rank >= unit_rank && end_rank >= unit_rank;
	bool date_fully_specified = date_only && date_unit &&
	                            start_rank == PrecisionRank(cql::DateTimeValue::Precision::Day) &&
	                            end_rank == PrecisionRank(cql::DateTimeValue::Precision::Day);
	if (both_sufficient_precision || date_fully_specified) {
		auto difference = ComputeDifferenceBetweenValue(*start, *end, unit_text, is_week);
		if (!difference) return cql::NullOpt<std::string>();
		return std::to_string(*difference);
	}

	auto start_high = HighBoundaryValue(start_text);
	auto end_high = HighBoundaryValue(end_text);
	auto min_val = ComputeDifferenceBetweenValue(start_high, *end, unit_text, is_week);
	auto max_val = ComputeDifferenceBetweenValue(*start, end_high, unit_text, is_week);
	if (!min_val || !max_val) return cql::NullOpt<std::string>();
	int64_t low = *min_val;
	int64_t high = *max_val;
	if (low > high) {
		std::swap(low, high);
	}
	if (low == high) {
		return std::to_string(low);
	}
	std::ostringstream oss;
	oss << "{\"start\":" << low << ",\"end\":" << high
	    << ",\"lowClosed\":true,\"highClosed\":true}";
	return oss.str();
}

// The §22.21 uncertainty transport: integer text, decimal text (CQL 1.5 §6
// Integer ⊕ Decimal is Decimal) or `{"start":n,"end":n}` JSON, every endpoint
// a count of 1e-8 units (`cql::uncertain_number_parse`, Python
// `_uncertain_operand`). Mirrors `udf/datetime.py`.
static cql::Optional<cql::UncertainNumber> ParseUncertainRange(const std::string &value) {
	return cql::uncertain_number_parse(value);
}

static std::string FormatUncertainRange(__int128 low, __int128 high) {
	return cql::uncertain_number_text(low, high);
}

static void CqlDurationBetweenFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, u_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, u_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto u_vals = UnifiedVectorFormat::GetData<string_t>(u_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto bi = b_data.sel->get_index(i);
		auto ui = u_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai) || !b_data.validity.RowIsValid(bi) || !u_data.validity.RowIsValid(ui)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto out = CqlDurationBetweenString(a_vals[ai].GetString(), b_vals[bi].GetString(), u_vals[ui].GetString());
		if (!out) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, *out);
		}
	}
}

static void CqlDifferenceBetweenFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, u_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, u_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto u_vals = UnifiedVectorFormat::GetData<string_t>(u_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto bi = b_data.sel->get_index(i);
		auto ui = u_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai) || !b_data.validity.RowIsValid(bi) || !u_data.validity.RowIsValid(ui)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto out = CqlDifferenceBetweenString(a_vals[ai].GetString(), b_vals[bi].GetString(), u_vals[ui].GetString());
		if (!out) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, *out);
		}
	}
}

// Two §22.21 operands, endpoint-wise. `combine` is cql::uncertain_add or
// cql::uncertain_subtract (scale 8, NULL past the Decimal range) or nullptr
// for Min / Max (a plain selection, always representable).
// Two §22.21 operands, endpoint-wise: low = low_fn(low_a, low_b), high =
// high_fn(high_a, high_b). The endpoint functions are cql::uncertain_add /
// cql::uncertain_subtract (scale 8, false past the Decimal range → NULL) or
// the plain selections UncertainMin / UncertainMax (always representable).
static bool UncertainMin(__int128 a, __int128 b, __int128 &out) {
	out = a < b ? a : b;
	return true;
}

static bool UncertainMax(__int128 a, __int128 b, __int128 &out) {
	out = a > b ? a : b;
	return true;
}

#define DEFINE_UNCERTAIN_ARITH(FuncName, low_fn, high_fn, low_a, low_b, high_a, high_b)                             \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                   \
		idx_t count = args.size();                                                                                    \
		UnifiedVectorFormat a_data, b_data;                                                                           \
		args.data[0].ToUnifiedFormat(count, a_data);                                                                  \
		args.data[1].ToUnifiedFormat(count, b_data);                                                                  \
		auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);                                                 \
		auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);                                                 \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                \
		auto result_data = fhir4ds_compat::data<string_t>(result);                                                     \
		auto &result_mask = fhir4ds_compat::validity(result);                                                             \
		for (idx_t i = 0; i < count; i++) {                                                                           \
			auto ai = a_data.sel->get_index(i);                                                                       \
			auto bi = b_data.sel->get_index(i);                                                                       \
			if (!a_data.validity.RowIsValid(ai) || !b_data.validity.RowIsValid(bi)) {                                  \
				result_mask.SetInvalid(i);                                                                            \
				continue;                                                                                             \
			}                                                                                                         \
			auto a = ParseUncertainRange(a_vals[ai].GetString());                                                     \
			auto b = ParseUncertainRange(b_vals[bi].GetString());                                                     \
			if (!a || !b) { result_mask.SetInvalid(i); continue; }                                                     \
			__int128 low = 0, high = 0;                                                                               \
			if (!low_fn(low_a, low_b, low) || !high_fn(high_a, high_b, high)) {                                       \
				result_mask.SetInvalid(i);                                                                            \
				continue;                                                                                             \
			}                                                                                                         \
			result_data[i] = StringVector::AddString(result, FormatUncertainRange(low, high));                        \
		}                                                                                                             \
	}

/* Interval[a, b] + Interval[c, d] = [a + c, b + d] */
DEFINE_UNCERTAIN_ARITH(CqlUncertainAddFunc, cql::uncertain_add, cql::uncertain_add, a->low, b->low, a->high, b->high)
/* Interval[a, b] - Interval[c, d] = [a - d, b - c] */
DEFINE_UNCERTAIN_ARITH(CqlUncertainSubtractFunc, cql::uncertain_subtract, cql::uncertain_subtract, a->low, b->high, a->high, b->low)
DEFINE_UNCERTAIN_ARITH(CqlUncertainMinFunc, UncertainMin, UncertainMin, a->low, b->low, a->high, b->high)
DEFINE_UNCERTAIN_ARITH(CqlUncertainMaxFunc, UncertainMax, UncertainMax, a->low, b->low, a->high, b->high)

// CQL Min/Max list aggregates over uncertainty-capable (§22.21 VARCHAR)
// elements. Null elements are ignored per CQL aggregate null handling;
// empty / all-null lists yield SQL NULL. Interval-aware: Min ranges over
// [min of lows, min of highs], Max over [max of lows, max of highs].
#define DEFINE_UNCERTAIN_LIST_MINMAX(FuncName, combine)                                                              \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                   \
		idx_t count = args.size();                                                                                    \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                \
		auto result_data = fhir4ds_compat::data<string_t>(result);                                                     \
		auto &result_mask = fhir4ds_compat::validity(result);                                                             \
		for (idx_t i = 0; i < count; i++) {                                                                           \
			auto list_val = args.data[0].GetValue(i);                                                                 \
			if (list_val.IsNull()) {                                                                                  \
				result_mask.SetInvalid(i);                                                                            \
				continue;                                                                                             \
			}                                                                                                         \
			bool any = false;                                                                                         \
			__int128 low = 0;                                                                                          \
			__int128 high = 0;                                                                                         \
			bool valid = true;                                                                                        \
			for (const auto &child : ListValue::GetChildren(list_val)) {                                              \
				if (child.IsNull()) {                                                                                 \
					continue;                                                                                         \
				}                                                                                                     \
				auto range = ParseUncertainRange(child.GetValue<std::string>());                                       \
				if (!range) {                                                                                         \
					valid = false;                                                                                    \
					break;                                                                                            \
				}                                                                                                     \
				if (!any) {                                                                                           \
					low = range->low;                                                                                 \
					high = range->high;                                                                               \
					any = true;                                                                                       \
				} else {                                                                                              \
					low = combine(low, range->low);                                                                   \
					high = combine(high, range->high);                                                                \
				}                                                                                                     \
			}                                                                                                         \
			if (!valid || !any) {                                                                                     \
				result_mask.SetInvalid(i);                                                                            \
				continue;                                                                                             \
			}                                                                                                         \
			result_data[i] = StringVector::AddString(result, FormatUncertainRange(low, high));                         \
		}                                                                                                             \
	}

struct UncertainListMin {
	__int128 operator()(__int128 a, __int128 b) const { return a < b ? a : b; }
};
struct UncertainListMax {
	__int128 operator()(__int128 a, __int128 b) const { return a > b ? a : b; }
};

DEFINE_UNCERTAIN_LIST_MINMAX(CqlUncertainListMinFunc, UncertainListMin())
DEFINE_UNCERTAIN_LIST_MINMAX(CqlUncertainListMaxFunc, UncertainListMax())

// CQL-21 EXPLORER QA-002: Sum list aggregate over uncertainty-capable
// (§22.21 VARCHAR) elements. Null elements are ignored per CQL aggregate
// null handling; empty / all-null lists yield SQL NULL. Interval-aware:
// the sum ranges over [sum of lows, sum of highs] — uncertain elements
// are never silently dropped as null.
static void CqlUncertainListSumFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		if (list_val.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}
		bool any = false;
		__int128 low = 0;
		__int128 high = 0;
		bool valid = true;
		for (const auto &child : ListValue::GetChildren(list_val)) {
			if (child.IsNull()) {
				continue;
			}
			auto range = ParseUncertainRange(child.GetValue<std::string>());
			if (!range) {
				valid = false;
				break;
			}
			if (!any) {
				low = range->low;
				high = range->high;
				any = true;
			} else if (!cql::uncertain_add(low, range->low, low) || !cql::uncertain_add(high, range->high, high)) {
				// a sum past the Decimal range is NULL (§6 Arithmetic header)
				valid = false;
				break;
			}
		}
		if (!valid || !any) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, FormatUncertainRange(low, high));
	}
}

static void CqlUncertainMultiplyFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto bi = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai) || !b_data.validity.RowIsValid(bi)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto a = ParseUncertainRange(a_vals[ai].GetString());
		auto b = ParseUncertainRange(b_vals[bi].GetString());
		if (!a || !b) { result_mask.SetInvalid(i); continue; }
		// Interval[a, b] * Interval[c, d] = [min, max] of the four endpoint
		// products. The endpoints are counts of 1e-8 units (`__int128`); the
		// products stay in `__int128` through `cql::uncertain_multiply` (scale
		// 8, rounded half away from zero, false past the Decimal range), so a
		// product that cannot be represented is NULL (§6 Arithmetic header),
		// never a truncated int64. Python `_uncertain_arithmetic` agrees.
		__int128 products[4] = {0, 0, 0, 0};
		const __int128 a_ends[2] = {a->low, a->high};
		const __int128 b_ends[2] = {b->low, b->high};
		bool valid = true;
		for (int x = 0; x < 2 && valid; x++) {
			for (int y = 0; y < 2; y++) {
				if (!cql::uncertain_multiply(a_ends[x], b_ends[y], products[x * 2 + y])) {
					valid = false;
					break;
				}
			}
		}
		if (!valid) {
			result_mask.SetInvalid(i);
			continue;
		}
		__int128 low = products[0], high = products[0];
		for (int p = 1; p < 4; p++) {
			if (products[p] < low) low = products[p];
			if (products[p] > high) high = products[p];
		}
		result_data[i] = StringVector::AddString(result, FormatUncertainRange(low, high));
	}
}

static void CqlUncertainCompareFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data, op_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	args.data[2].ToUnifiedFormat(count, op_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	auto op_vals = UnifiedVectorFormat::GetData<string_t>(op_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto bi = b_data.sel->get_index(i);
		auto oi = op_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai) || !b_data.validity.RowIsValid(bi) || !op_data.validity.RowIsValid(oi)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto a = ParseUncertainRange(a_vals[ai].GetString());
		auto b = ParseUncertainRange(b_vals[bi].GetString());
		if (!a || !b) { result_mask.SetInvalid(i); continue; }
		std::string op = op_vals[oi].GetString();
		cql::Optional<bool> out = cql::NullOpt<bool>();
		if (op == ">") {
			if (a->low > b->high) out = true;
			else if (a->high <= b->low) out = false;
		} else if (op == ">=") {
			if (a->low >= b->high) out = true;
			else if (a->high < b->low) out = false;
		} else if (op == "<") {
			if (a->high < b->low) out = true;
			else if (a->low >= b->high) out = false;
		} else if (op == "<=") {
			if (a->high <= b->low) out = true;
			else if (a->low > b->high) out = false;
		} else if (op == "=" || op == "==") {
			if (a->low == a->high && a->low == b->low && b->low == b->high) out = true;
			else if (a->high < b->low || a->low > b->high) out = false;
		}
		if (!out) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = *out;
		}
	}
}

// =====================================================================
// Clinical UDFs — Latest, Earliest, claim_principal_diagnosis/procedure
// =====================================================================

// Latest(resources LIST(VARCHAR), date_path VARCHAR) → VARCHAR
static void LatestFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto path_val = args.data[1].GetValue(i);

		if (list_val.IsNull() || path_val.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto &list_children = ListValue::GetChildren(list_val);
		auto date_path = path_val.GetValue<std::string>();

		std::vector<std::string> resources;
		for (const auto &child : list_children) {
			if (!child.IsNull()) {
				resources.push_back(child.GetValue<std::string>());
			}
		}

		auto latest = cql::find_latest(resources, date_path);
		if (latest) {
			result_data[i] = StringVector::AddString(result, *latest);
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// Earliest(resources LIST(VARCHAR), date_path VARCHAR) → VARCHAR
static void EarliestFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto path_val = args.data[1].GetValue(i);

		if (list_val.IsNull() || path_val.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto &list_children = ListValue::GetChildren(list_val);
		auto date_path = path_val.GetValue<std::string>();

		std::vector<std::string> resources;
		for (const auto &child : list_children) {
			if (!child.IsNull()) {
				resources.push_back(child.GetValue<std::string>());
			}
		}

		auto earliest = cql::find_earliest(resources, date_path);
		if (earliest) {
			result_data[i] = StringVector::AddString(result, *earliest);
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// claim_principal_diagnosis(claim VARCHAR, encounter_id VARCHAR) → VARCHAR
static void ClaimPrincipalDiagnosisFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat claim_data, enc_data;
	args.data[0].ToUnifiedFormat(count, claim_data);
	args.data[1].ToUnifiedFormat(count, enc_data);

	auto claims = UnifiedVectorFormat::GetData<string_t>(claim_data);
	auto encounters = UnifiedVectorFormat::GetData<string_t>(enc_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto c_idx = claim_data.sel->get_index(i);
		auto e_idx = enc_data.sel->get_index(i);

		if (!claim_data.validity.RowIsValid(c_idx) || !enc_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto diag = cql::claim_principal_diagnosis(claims[c_idx].GetString(), encounters[e_idx].GetString());
		if (diag) {
			result_data[i] = StringVector::AddString(result, *diag);
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// claim_principal_procedure(claim VARCHAR, encounter_id VARCHAR) → VARCHAR
static void ClaimPrincipalProcedureFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat claim_data, enc_data;
	args.data[0].ToUnifiedFormat(count, claim_data);
	args.data[1].ToUnifiedFormat(count, enc_data);

	auto claims = UnifiedVectorFormat::GetData<string_t>(claim_data);
	auto encounters = UnifiedVectorFormat::GetData<string_t>(enc_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto c_idx = claim_data.sel->get_index(i);
		auto e_idx = enc_data.sel->get_index(i);

		if (!claim_data.validity.RowIsValid(c_idx) || !enc_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto proc = cql::claim_principal_procedure(claims[c_idx].GetString(), encounters[e_idx].GetString());
		if (proc) {
			result_data[i] = StringVector::AddString(result, *proc);
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// =====================================================================
// Aggregate UDFs — statisticalMedian, Mode, StdDev, Variance
// =====================================================================

// Helper: extract double values from a LIST(DOUBLE) or LIST(VARCHAR) argument
static std::vector<double> ExtractDoubleList(const Value &list_val) {
	std::vector<double> values;
	if (list_val.IsNull()) {
		return values;
	}
	auto &list_children = ListValue::GetChildren(list_val);
	for (const auto &child : list_children) {
		if (!child.IsNull()) {
			try {
				values.push_back(child.GetValue<double>());
			} catch (const std::exception &) {
				// Skip non-numeric values
			}
		}
	}
	return values;
}

// statisticalMedian(values LIST(DOUBLE)) → DOUBLE
static void StatisticalMedianFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto values = ExtractDoubleList(list_val);
		auto median = cql::statistical_median(values);
		if (median) {
			result_data[i] = *median;
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// statisticalMode(values LIST(DOUBLE)) → DOUBLE
static void StatisticalModeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto values = ExtractDoubleList(list_val);
		auto mode = cql::statistical_mode(values);
		if (mode) {
			result_data[i] = *mode;
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// statisticalStdDev(values LIST(DOUBLE)) → DOUBLE
static void StatisticalStdDevFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto values = ExtractDoubleList(list_val);
		auto sd = cql::statistical_stddev(values);
		if (sd) {
			result_data[i] = *sd;
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// statisticalVariance(values LIST(DOUBLE)) → DOUBLE
static void StatisticalVarianceFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto values = ExtractDoubleList(list_val);
		auto var = cql::statistical_variance(values);
		if (var) {
			result_data[i] = *var;
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// =====================================================================
// Valueset UDFs — extractCodes, extractFirst*, resolveProfileUrl, in_valueset
// =====================================================================

// extractCodes(resource VARCHAR, path VARCHAR) → VARCHAR[]
static void ExtractCodesFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat res_data, path_data;
	args.data[0].ToUnifiedFormat(count, res_data);
	args.data[1].ToUnifiedFormat(count, path_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);
	auto paths = UnifiedVectorFormat::GetData<string_t>(path_data);

	// Collect offsets first, push all values, then write list_entries
	// to avoid stale pointer after ListVector::PushBack reallocation
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = res_data.sel->get_index(i);
		auto p_idx = path_data.sel->get_index(i);

		if (!res_data.validity.RowIsValid(r_idx) || !path_data.validity.RowIsValid(p_idx)) {
			row_offsets[i] = total_size;
			row_counts[i] = 0;
			continue;
		}

		auto codes = cql::extract_codes(resources[r_idx].GetString(), paths[p_idx].GetString());
		row_offsets[i] = total_size;
		row_counts[i] = codes.size();
		for (const auto &code : codes) {
			auto code_str = code.system + "|" + code.code;
			ListVector::PushBack(result, Value(code_str));
		}
		total_size += codes.size();
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
	}
	ListVector::SetListSize(result, total_size);
}

// extractFirstCode(resource VARCHAR, path VARCHAR) → VARCHAR
static void ExtractFirstCodeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat res_data, path_data;
	args.data[0].ToUnifiedFormat(count, res_data);
	args.data[1].ToUnifiedFormat(count, path_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);
	auto paths = UnifiedVectorFormat::GetData<string_t>(path_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = res_data.sel->get_index(i);
		auto p_idx = path_data.sel->get_index(i);

		if (!res_data.validity.RowIsValid(r_idx) || !path_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto code = cql::extract_first_code(resources[r_idx].GetString(), paths[p_idx].GetString());
		if (code.empty()) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, code);
		}
	}
}

// extractFirstCodeSystem(resource VARCHAR, path VARCHAR) → VARCHAR
static void ExtractFirstCodeSystemFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat res_data, path_data;
	args.data[0].ToUnifiedFormat(count, res_data);
	args.data[1].ToUnifiedFormat(count, path_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);
	auto paths = UnifiedVectorFormat::GetData<string_t>(path_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = res_data.sel->get_index(i);
		auto p_idx = path_data.sel->get_index(i);

		if (!res_data.validity.RowIsValid(r_idx) || !path_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto system = cql::extract_first_code_system(resources[r_idx].GetString(), paths[p_idx].GetString());
		if (system.empty()) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, system);
		}
	}
}

// extractFirstCodeValue(resource VARCHAR, path VARCHAR) → VARCHAR
static void ExtractFirstCodeValueFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat res_data, path_data;
	args.data[0].ToUnifiedFormat(count, res_data);
	args.data[1].ToUnifiedFormat(count, path_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);
	auto paths = UnifiedVectorFormat::GetData<string_t>(path_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = res_data.sel->get_index(i);
		auto p_idx = path_data.sel->get_index(i);

		if (!res_data.validity.RowIsValid(r_idx) || !path_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto code_val = cql::extract_first_code_value(resources[r_idx].GetString(), paths[p_idx].GetString());
		if (code_val.empty()) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, code_val);
		}
	}
}

// resolveProfileUrl(profile_url VARCHAR) → VARCHAR
// Maps a FHIR profile URL to its resource type name (e.g., "Patient", "Condition")
static void ResolveProfileUrlFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat url_data;
	args.data[0].ToUnifiedFormat(count, url_data);
	auto urls = UnifiedVectorFormat::GetData<string_t>(url_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto u_idx = url_data.sel->get_index(i);
		if (!url_data.validity.RowIsValid(u_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto resolved = cql::resolve_profile_url(urls[u_idx].GetString());
		if (resolved.empty()) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = StringVector::AddString(result, resolved);
		}
	}
}

// Global valueset cache with thread-safe access.
// PERF phase2: reads (per-row in_valueset) vastly outnumber writes (load/clear),
// so the cache uses std::shared_mutex (include at top of file, OUTSIDE
// namespace duckdb) — readers take a shared lock held once per VECTOR CHUNK;
// load/clear take the unique lock. The previous std::mutex was acquired twice
// per row, serializing all threads (measured rung-1000, 501k rows:
// 573ms @1 thread vs 1079ms @32 threads).
static cql::ValuesetCache g_valueset_cache;
static std::shared_mutex g_valueset_cache_mutex;

struct ValuesetProfileEntry {
	int64_t calls = 0;
	int64_t null_inputs = 0;
	int64_t unloaded_valueset = 0;
	int64_t empty_codes = 0;
	int64_t not_done_matches = 0;
	int64_t code_matches = 0;
	int64_t misses = 0;
	int64_t extracted_codes = 0;
};

static std::unordered_map<std::string, ValuesetProfileEntry> g_valueset_profile;
static std::mutex g_valueset_profile_mutex;

static bool ValuesetProfilingEnabled() {
	const char *value = std::getenv("FHIR4DS_PROFILE_CPP_VALUESET");
	return value && (std::string(value) == "1" || std::string(value) == "true" || std::string(value) == "yes");
}

static std::string ValuesetProfileKey(const std::string &path, const std::string &url) {
	return path + "\t" + url;
}

static std::string EscapeJsonString(const std::string &value) {
	std::ostringstream out;
	for (char ch : value) {
		switch (ch) {
		case '\\':
			out << "\\\\";
			break;
		case '"':
			out << "\\\"";
			break;
		case '\n':
			out << "\\n";
			break;
		case '\r':
			out << "\\r";
			break;
		case '\t':
			out << "\\t";
			break;
		default:
			out << ch;
			break;
		}
	}
	return out.str();
}

static void UpdateValuesetProfile(bool enabled, const std::string &path, const std::string &url, int64_t calls = 0,
                                  int64_t null_inputs = 0, int64_t unloaded_valueset = 0, int64_t empty_codes = 0,
                                  int64_t not_done_matches = 0, int64_t code_matches = 0, int64_t misses = 0,
                                  int64_t extracted_codes = 0) {
	if (!enabled) {
		return;
	}
	std::lock_guard<std::mutex> lock(g_valueset_profile_mutex);
	auto &entry = g_valueset_profile[ValuesetProfileKey(path, url)];
	entry.calls += calls;
	entry.null_inputs += null_inputs;
	entry.unloaded_valueset += unloaded_valueset;
	entry.empty_codes += empty_codes;
	entry.not_done_matches += not_done_matches;
	entry.code_matches += code_matches;
	entry.misses += misses;
	entry.extracted_codes += extracted_codes;
}

// Cache constant strings per chunk and reuse the buffer for varying rows.
class ChunkString {
public:
	ChunkString(Vector &vector, idx_t count)
	    : constant(count != 0 && vector.GetVectorType() == VectorType::CONSTANT_VECTOR) {
		vector.ToUnifiedFormat(count, format);
		values = UnifiedVectorFormat::GetData<string_t>(format);
		if (constant && Valid(0)) {
			Assign(0);
		}
	}

	bool Valid(idx_t row) const {
		return format.validity.RowIsValid(format.sel->get_index(row));
	}

	bool IsConstant() const {
		return constant;
	}

	const std::string &Read(idx_t row) {
		if (!constant) {
			Assign(row);
		}
		return text;
	}

private:
	void Assign(idx_t row) {
		const auto &value = values[format.sel->get_index(row)];
		text.assign(value.GetData(), value.GetSize());
	}

	UnifiedVectorFormat format;
	const string_t *values;
	const bool constant;
	std::string text;
};

// The shared cache lock keeps the returned pointer valid for the chunk.
static const cql::ValuesetCache::mapped_type *FindValuesetCodes(const std::string &url) {
	const auto item = g_valueset_cache.find(url);
	return item == g_valueset_cache.end() ? nullptr : &item->second;
}

// in_valueset(resource VARCHAR, path VARCHAR, valueset_url VARCHAR) → BOOLEAN
static void InValuesetFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat res_data;
	args.data[0].ToUnifiedFormat(count, res_data);
	auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);
	ChunkString paths(args.data[1], count), urls(args.data[2], count);
	const auto prepared_path = paths.IsConstant() && paths.Valid(0) ? cql::prepare_valueset_path(paths.Read(0))
	                                                               : cql::ValuesetPath();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	bool profile_enabled = ValuesetProfilingEnabled();
	std::string membership_key;

	// PERF phase2: one shared (read) lock per chunk; mutations only happen
	// under the unique lock in load/clear paths, never during execution.
	std::shared_lock<std::shared_mutex> cache_read_lock(g_valueset_cache_mutex);
	const auto *constant_codes = urls.IsConstant() && urls.Valid(0) ? FindValuesetCodes(urls.Read(0)) : nullptr;
	cql::CodeExtractionResult extraction;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = res_data.sel->get_index(i);
		if (!res_data.validity.RowIsValid(r_idx) || !paths.Valid(i) || !urls.Valid(i)) {
			UpdateValuesetProfile(profile_enabled, "<null>", "<null>", 1, 1);
			result_mask.SetInvalid(i);
			continue;
		}

		const auto &resource = resources[r_idx];
		const auto &path_str = paths.Read(i);
		const auto &url_str = urls.Read(i);
		UpdateValuesetProfile(profile_enabled, path_str, url_str, 1);

		const auto *members = urls.IsConstant() ? constant_codes : FindValuesetCodes(url_str);
		if (!members) {
			UpdateValuesetProfile(profile_enabled, path_str, url_str, 0, 0, 1);
			result_mask.SetInvalid(i);
			continue;
		}

		cql::extract_codes_with_not_done_valueset(resource.GetData(), resource.GetSize(), path_str, url_str,
		                                         paths.IsConstant() ? &prepared_path : nullptr, extraction);
		const auto &codes = extraction.codes;
		UpdateValuesetProfile(profile_enabled, path_str, url_str, 0, 0, 0, 0, 0, 0, 0,
		                      static_cast<int64_t>(codes.size()));
		if (codes.empty()) {
			if (extraction.has_not_done_valueset) {
				result_data[i] = true;
				UpdateValuesetProfile(profile_enabled, path_str, url_str, 0, 0, 0, 1, 1);
			} else {
				result_data[i] = false;
				UpdateValuesetProfile(profile_enabled, path_str, url_str, 0, 0, 0, 1, 0, 0, 1);
			}
			continue;
		}
		bool found = false;
		bool ambiguous = false;
		{
			// PERF phase2: reads run under the chunk-level shared lock
			// acquired above; no per-row lock here.
			for (const auto &code : codes) {
				const auto &norm_system = cql::normalize_system(code.system);
				if (cql::in_valueset(code.code, norm_system, *members, membership_key)) {
					found = true;
					break;
				}
				if (norm_system != code.system && cql::in_valueset(code.code, code.system, *members, membership_key)) {
					found = true;
					break;
				}
				// CQL §In (Valueset) String overload: when the source code has
				// no system (bare CQL String code translated to a synthetic
				// resource), spec says "if the given valueset contains a code
				// with an equivalent code element, the result is true." Scan
				// cache for any entry matching this code value. If only one
				// distinct non-empty system (or only empty-system entries)
				// contain it, return true. If multiple distinct non-empty
				// systems contain it, the operation is ambiguous per spec →
				// surface as NULL (uncertain) rather than silent False.
				if (code.system.empty()) {
					const std::string suffix = "|" + code.code;
					std::unordered_set<std::string> distinct_systems;
					bool empty_system_match = false;
					for (const auto &entry : *members) {
						if (entry.size() > suffix.size() && entry.compare(entry.size() - suffix.size(), suffix.size(), suffix) == 0) {
							std::string sys = entry.substr(0, entry.size() - suffix.size());
							if (sys.empty()) {
								empty_system_match = true;
							} else {
								distinct_systems.insert(sys);
							}
						} else if (entry == code.code) {
							// Cache entry with no system separator at all
							empty_system_match = true;
						}
					}
					if (distinct_systems.size() <= 1) {
						if (!distinct_systems.empty() || empty_system_match) {
							found = true;
							break;
						}
					} else {
						ambiguous = true;
					}
				}
				// Also check code-only match (empty system)
				if (cql::in_valueset(code.code, "", *members, membership_key)) {
					found = true;
					break;
				}
			}
		}
		if (found) {
			result_data[i] = true;
		} else if (ambiguous) {
			// Multi-system String-overload ambiguity per CQL §In (Valueset):
			// surface as NULL (three-valued logic uncertainty).
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = false;
		}
		UpdateValuesetProfile(profile_enabled, path_str, url_str, 0, 0, 0, 0, 0, found ? 1 : 0, found ? 0 : 1);
	}
}

// ---------------------------------------------------------------------------
// CQL 2.0 EquivalentIn / EquivalentContains (ValueSet) — FHIR-31675/33247.
// Code `~` equivalence: code and system elements compare case-insensitively
// with whitespace normalization (ASCII-lower approximation of casefold;
// clinical codes and system URLs are ASCII). Cache entries are
// "system|code" strings (or bare "code"); matching scans and compares
// normalized forms, mirroring the Python
// createEquivalentValuesetMembershipUdf surface.
// ---------------------------------------------------------------------------

static std::string EquivalentKey(const std::string &value) {
	std::string out;
	out.reserve(value.size());
	bool pending_space = false;
	for (char ch : value) {
		if (std::isspace(static_cast<unsigned char>(ch))) {
			if (!out.empty()) {
				pending_space = true;
			}
			continue;
		}
		if (pending_space) {
			out.push_back(' ');
			pending_space = false;
		}
		out.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(ch))));
	}
	return out;
}

// Equivalent membership of (code, system) in the cache for valueset_url.
// Returns 1 on a definitive match, 0 on no match, -1 when the String
// overload is ambiguous (code present under multiple distinct systems).
static int EquivalentCacheMatch(const std::string &code, const std::string &system,
                                const cql::ValuesetCache::mapped_type &members) {
	const std::string code_key = EquivalentKey(code);
	const std::string system_key = EquivalentKey(system);
	std::unordered_set<std::string> matched_system_keys;
	for (const auto &entry : members) {
		size_t sep = entry.rfind('|');
		const std::string entry_system =
		    (sep == std::string::npos) ? std::string() : entry.substr(0, sep);
		const std::string entry_code =
		    (sep == std::string::npos) ? entry : entry.substr(sep + 1);
		if (EquivalentKey(entry_code) != code_key) {
			continue;
		}
		if (entry_system.empty()) {
			// Code-only cache entries match any source system (mirrors the
			// Python ("", code_key) fallback).
			return 1;
		}
		if (!system.empty()) {
			if (EquivalentKey(entry_system) == system_key) {
				return 1;
			}
		} else {
			matched_system_keys.insert(EquivalentKey(entry_system));
		}
	}
	if (system.empty()) {
		if (matched_system_keys.size() == 1) {
			return 1;
		}
		if (matched_system_keys.size() > 1) {
			return -1;
		}
	}
	return 0;
}

// cql_equivalent_in_valueset(resource VARCHAR, path VARCHAR, valueset_url
// VARCHAR) -> BOOLEAN. Same 3VL contract as in_valueset (NULL on null
// input / unloaded valueset / String-overload ambiguity); only the code
// and system matching semantics differ (Code `~` equivalence).
static void EquivalentInValuesetFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat res_data;
	args.data[0].ToUnifiedFormat(count, res_data);
	auto resources = UnifiedVectorFormat::GetData<string_t>(res_data);
	ChunkString paths(args.data[1], count), urls(args.data[2], count);
	const auto prepared_path = paths.IsConstant() && paths.Valid(0) ? cql::prepare_valueset_path(paths.Read(0))
	                                                               : cql::ValuesetPath();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	std::shared_lock<std::shared_mutex> cache_read_lock(g_valueset_cache_mutex);
	const auto *constant_codes = urls.IsConstant() && urls.Valid(0) ? FindValuesetCodes(urls.Read(0)) : nullptr;
	cql::CodeExtractionResult extraction;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = res_data.sel->get_index(i);
		if (!res_data.validity.RowIsValid(r_idx) || !paths.Valid(i) || !urls.Valid(i)) {
			result_mask.SetInvalid(i);
			continue;
		}

		const auto &resource = resources[r_idx];
		const auto &path_str = paths.Read(i);
		const auto &url_str = urls.Read(i);

		const auto *members = urls.IsConstant() ? constant_codes : FindValuesetCodes(url_str);
		if (!members) {
			result_mask.SetInvalid(i);
			continue;
		}

		cql::extract_codes_with_not_done_valueset(resource.GetData(), resource.GetSize(), path_str, url_str,
		                                         paths.IsConstant() ? &prepared_path : nullptr, extraction);
		const auto &codes = extraction.codes;
		if (codes.empty()) {
			if (extraction.has_not_done_valueset) {
				result_data[i] = true;
			} else {
				result_data[i] = false;
			}
			continue;
		}
		bool found = false;
		bool ambiguous = false;
		for (const auto &code : codes) {
			int match = EquivalentCacheMatch(code.code, code.system, *members);
			if (match == 1) {
				found = true;
				break;
			}
			if (match < 0) {
				ambiguous = true;
			}
			const auto &norm_system = cql::normalize_system(code.system);
			if (norm_system != code.system) {
				int norm_match = EquivalentCacheMatch(code.code, norm_system, *members);
				if (norm_match == 1) {
					found = true;
					break;
				}
				if (norm_match < 0) {
					ambiguous = true;
				}
			}
		}
		if (found) {
			result_data[i] = true;
		} else if (ambiguous) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = false;
		}
	}
}

static void ValuesetCacheClearFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	std::unique_lock<std::shared_mutex> lock(g_valueset_cache_mutex);
	g_valueset_cache.clear();
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<bool>(result)[0] = true;
}

// =====================================================================
// ConceptToListCode — C++ port of udf/quantity.py::conceptToListCode.
// Concept JSON -> List<Code JSON>. Normalized code objects keep Python
// orjson key order (code, system?, version?, display?) and compact
// separators; Quantity lookalikes ({"value": ...}) are rejected.
// =====================================================================
static cql::Optional<std::string> NormalizeCodeObjectJson(duckdb_yyjson::yyjson_val *data) {
	using namespace duckdb_yyjson;
	if (!data || !yyjson_is_obj(data)) {
		return cql::NullOpt<std::string>();
	}
	yyjson_val *code_val = yyjson_obj_get(data, "code");
	if (!code_val || yyjson_is_null(code_val)) {
		return cql::NullOpt<std::string>();
	}
	if (yyjson_obj_get(data, "value") != nullptr) {
		return cql::NullOpt<std::string>(); // Quantity lookalike
	}
	std::string out = "{\"code\":";
	size_t len = 0;
	char *code_buf = yyjson_val_write_opts(code_val, YYJSON_WRITE_NOFLAG, nullptr, &len, nullptr);
	if (!code_buf) {
		return cql::NullOpt<std::string>();
	}
	out.append(code_buf, len);
	free(code_buf);
	auto append_opt = [&](const char *key, const char *json_key) {
		yyjson_val *v = yyjson_obj_get(data, key);
		if (key == std::string("system")) {
			// system falls back to codesystem
			if (!v || yyjson_is_null(v)) {
				v = yyjson_obj_get(data, "codesystem");
			}
		}
		if (v && !yyjson_is_null(v)) {
			char *buf = yyjson_val_write_opts(v, YYJSON_WRITE_NOFLAG, nullptr, &len, nullptr);
			if (buf) {
				out += ",";
				out += "\"";
				out += json_key;
				out += "\":";
				out.append(buf, len);
				free(buf);
			}
		}
	};
	append_opt("system", "system");
	append_opt("version", "version");
	append_opt("display", "display");
	out += "}";
	return out;
}

static void ConceptToListCodeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	using namespace duckdb_yyjson;
	idx_t count = args.size();
	UnifiedVectorFormat in_data;
	args.data[0].ToUnifiedFormat(count, in_data);
	auto inputs = UnifiedVectorFormat::GetData<string_t>(in_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto &result_validity = fhir4ds_compat::validity(result);

	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto v_idx = in_data.sel->get_index(i);
		row_offsets[i] = total_size;
		row_counts[i] = 0;
		if (!in_data.validity.RowIsValid(v_idx)) {
			result_validity.SetInvalid(i);
			continue;
		}
		auto input_text = inputs[v_idx].GetString();
		yyjson_doc *doc = yyjson_read(input_text.c_str(), input_text.size(), 0);
		if (!doc) {
			result_validity.SetInvalid(i);
			continue;
		}
		yyjson_val *root = yyjson_doc_get_root(doc);
		if (!root || !yyjson_is_obj(root)) {
			yyjson_doc_free(doc);
			result_validity.SetInvalid(i);
			continue;
		}
		yyjson_val *raw_codes = yyjson_obj_get(root, "codes");
		if (!raw_codes || yyjson_is_null(raw_codes)) {
			raw_codes = yyjson_obj_get(root, "coding");
		}
		if (!raw_codes || !yyjson_is_arr(raw_codes)) {
			yyjson_doc_free(doc);
			result_validity.SetInvalid(i);
			continue;
		}
		bool ok = true;
		yyjson_val *elem;
		size_t idx, max;
		yyjson_arr_foreach(raw_codes, idx, max, elem) {
			auto code_json = NormalizeCodeObjectJson(elem);
			if (!code_json.has_value()) {
				ok = false;
				break;
			}
			ListVector::PushBack(result, Value(*code_json));
			row_counts[i]++;
		}
		if (!ok) {
			// Python returns None when any element is not a Code -> SQL NULL
			// row; the partially pushed entries are dropped by zeroing the
			// count (they remain in the child vector but are unreferenced).
			row_counts[i] = 0;
			result_validity.SetInvalid(i);
		}
		total_size += row_counts[i];
		yyjson_doc_free(doc);
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
	}
	ListVector::SetListSize(result, total_size);
}

// =====================================================================
// cqlChildren / cqlDescendants — C++ ports of the Python structural
// traversal UDFs (udf/list.py). Input is VARCHAR (resource JSON, JSON
// literal, or a __fhir4ds_cql_type transport-marker object); output is
// VARCHAR[] of encoded structural items (compact JSON for dict/list,
// __fhir4ds_cql_type markers for Boolean/Integer/Decimal/String
// primitives, SQL NULL for null items). Typed-marker inputs return an
// empty list (primitives have no children) per CQL-05 doctrine.
// =====================================================================
namespace cqlstructural {

// Serialize one JSON value compactly (Python json.dumps separators=(",",":")
// + ensure_ascii=True equivalent) using the writer's default allocator;
// caller frees with free(). yyjson emits \uXXXX escapes with UPPERCASE hex
// while Python json.dumps uses lowercase — normalized here for byte parity
// with the Python authority (conformance doctrine).
static std::string LowercaseUnicodeEscapes(const char *buf, size_t len) {
	std::string out;
	out.reserve(len);
	for (size_t i = 0; i < len; i++) {
		char c = buf[i];
		if (c == '\\' && i + 1 < len && buf[i + 1] == 'u') {
			out += "\\u";
			i++;
			for (int k = 0; k < 4 && i + 1 < len; k++) {
				i++;
				char h = buf[i];
				out += (h >= 'A' && h <= 'F') ? static_cast<char>(h - 'A' + 'a') : h;
			}
		} else {
			out += c;
		}
	}
	return out;
}

static std::string WriteValCompact(duckdb_yyjson::yyjson_val *val) {
	size_t len = 0;
	char *buf = duckdb_yyjson::yyjson_val_write_opts(val, duckdb_yyjson::YYJSON_WRITE_ESCAPE_UNICODE, nullptr, &len, nullptr);
	if (!buf) {
		return std::string();
	}
	std::string out = LowercaseUnicodeEscapes(buf, len);
	free(buf);
	return out;
}

// Encode a Python-side structural item:
//   dict/list   -> compact JSON text
//   bool        -> {"__fhir4ds_cql_type":"Boolean","value":true|false}
//   int64       -> Integer marker
//   double      -> Decimal marker
//   string      -> String marker
//   null        -> SQL NULL list element (handled by caller)
struct EncodedItem {
	bool is_null = false;
	std::string text;
};

// Serialize {"__fhir4ds_cql_type":<marker>,"value":<raw value JSON>} by
// composing compact serializations (key order matches Python json.dumps
// insertion order: __fhir4ds_cql_type first, then value).
EncodedItem EncodeMarker(const char *marker, duckdb_yyjson::yyjson_val *value) {
	EncodedItem out;
	std::string value_json = WriteValCompact(value);
	if (value_json.empty()) {
		out.is_null = true;
		return out;
	}
	out.text = std::string("{\"__fhir4ds_cql_type\":\"") + marker +
	           "\",\"value\":" + value_json + "}";
	return out;
}

EncodedItem EncodeItem(duckdb_yyjson::yyjson_val *val) {
	EncodedItem out;
	if (!val || duckdb_yyjson::yyjson_is_null(val)) {
		out.is_null = true;
		return out;
	}
	if (duckdb_yyjson::yyjson_is_obj(val) || duckdb_yyjson::yyjson_is_arr(val)) {
		out.text = WriteValCompact(val);
		if (out.text.empty() && !duckdb_yyjson::yyjson_is_str(val)) {
			// Empty serialization only happens on writer failure, except for
			// empty objects/arrays which serialize as {}/[] (non-empty text).
			out.is_null = true;
		}
		return out;
	}
	if (duckdb_yyjson::yyjson_is_bool(val)) {
		return EncodeMarker("Boolean", val);
	}
	if (duckdb_yyjson::yyjson_is_int(val)) {
		return EncodeMarker("Integer", val);
	}
	if (duckdb_yyjson::yyjson_is_real(val)) {
		return EncodeMarker("Decimal", val);
	}
	if (duckdb_yyjson::yyjson_is_str(val)) {
		return EncodeMarker("String", val);
	}
	out.is_null = true;
	return out;
}

// True when val is exactly {__fhir4ds_cql_type: T, value: V} with T in the
// known marker set (Python _is_cql_typed_structural_item).
bool IsTypedMarker(duckdb_yyjson::yyjson_val *val) {
	if (!val || !duckdb_yyjson::yyjson_is_obj(val) || duckdb_yyjson::yyjson_obj_size(val) != 2) {
		return false;
	}
	duckdb_yyjson::yyjson_val *t = duckdb_yyjson::yyjson_obj_get(val, "__fhir4ds_cql_type");
	duckdb_yyjson::yyjson_val *v = duckdb_yyjson::yyjson_obj_get(val, "value");
	if (!t || !v || !duckdb_yyjson::yyjson_is_str(t)) {
		return false;
	}
	static const char *kTypes[] = {"Boolean", "Integer", "Decimal", "String",
	                               "Long",    "Date",   "DateTime", "Time"};
	auto name = duckdb_yyjson::yyjson_get_str(t);
	for (auto *k : kTypes) {
		if (strcmp(name, k) == 0) {
			return true;
		}
	}
	return false;
}

// Owns docs parsed from string-embedded JSON inside one UDF call.
struct DocKeepalive {
	std::vector<duckdb_yyjson::yyjson_doc *> docs;
	~DocKeepalive() {
		for (auto *d : docs) {
			duckdb_yyjson::yyjson_doc_free(d);
		}
	}
};

// Python _decode_structural_value for a string: parse leading-{/[ JSON.
duckdb_yyjson::yyjson_val *DecodeStringValue(duckdb_yyjson::yyjson_val *str_val, DocKeepalive &keep) {
	const char *raw = duckdb_yyjson::yyjson_get_str(str_val);
	size_t len = duckdb_yyjson::yyjson_get_len(str_val);
	size_t first = 0;
	while (first < len &&
	       (raw[first] == ' ' || raw[first] == '\t' || raw[first] == '\r' || raw[first] == '\n')) {
		first++;
	}
	if (first < len && (raw[first] == '{' || raw[first] == '[')) {
		duckdb_yyjson::yyjson_doc *doc = duckdb_yyjson::yyjson_read(raw + first, len - first, 0);
		if (doc) {
			keep.docs.push_back(doc);
			return duckdb_yyjson::yyjson_doc_get_root(doc);
		}
	}
	return str_val; // not JSON-shaped: keep the string itself
}

// Python _children_values over an ALREADY-DECODED non-null value.
// Children are collected RAW (may be string-embedded JSON); the caller
// decodes each collected child via DecodeStringValue.
void ChildrenValues(duckdb_yyjson::yyjson_val *val, std::vector<duckdb_yyjson::yyjson_val *> &out) {
	if (IsTypedMarker(val)) {
		return;
	}
	if (duckdb_yyjson::yyjson_is_obj(val)) {
		duckdb_yyjson::yyjson_obj_iter it = duckdb_yyjson::yyjson_obj_iter_with(val);
		duckdb_yyjson::yyjson_val *key;
		while ((key = duckdb_yyjson::yyjson_obj_iter_next(&it)) != nullptr) {
			duckdb_yyjson::yyjson_val *child = duckdb_yyjson::yyjson_obj_iter_get_val(key);
			if (duckdb_yyjson::yyjson_is_arr(child)) {
				// Python: decoded list -> extend with each decoded item.
				// Items are pushed raw; caller decodes.
				duckdb_yyjson::yyjson_val *elem;
				size_t idx, max;
				yyjson_arr_foreach(child, idx, max, elem) {
					out.push_back(elem);
				}
			} else {
				out.push_back(child);
			}
		}
		return;
	}
	if (duckdb_yyjson::yyjson_is_arr(val)) {
		duckdb_yyjson::yyjson_val *elem;
		size_t idx, max;
		yyjson_arr_foreach(val, idx, max, elem) {
			// Python recurses per item (flattening nested lists).
			std::vector<duckdb_yyjson::yyjson_val *> sub;
			ChildrenValues(elem, sub);
			for (auto *s : sub) {
				out.push_back(s);
			}
		}
	}
	// Scalars (string/int/bool): no children.
}

} // namespace cqlstructural

// Shared driver for cqlChildren/cqlDescendants. descendants=false emits the
// decoded children; descendants=true emits depth-first child-then-subtree
// order (Python _descendant_values).
static void CqlStructuralTraversalFunc(DataChunk &args, ExpressionState &state, Vector &result,
                                       bool descendants) {
	idx_t count = args.size();
	UnifiedVectorFormat in_data;
	args.data[0].ToUnifiedFormat(count, in_data);
	auto inputs = UnifiedVectorFormat::GetData<string_t>(in_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto &result_validity = fhir4ds_compat::validity(result);

	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto v_idx = in_data.sel->get_index(i);
		row_offsets[i] = total_size;
		row_counts[i] = 0;
		if (!in_data.validity.RowIsValid(v_idx)) {
			result_validity.SetInvalid(i); // SQL NULL input -> SQL NULL row
			continue;
		}
		auto input_text = inputs[v_idx].GetString();
		duckdb_yyjson::yyjson_doc *doc = duckdb_yyjson::yyjson_read(input_text.c_str(), input_text.size(), 0);
		if (!doc) {
			continue; // non-JSON scalar string -> children [] (empty list)
		}
		duckdb_yyjson::yyjson_val *root = duckdb_yyjson::yyjson_doc_get_root(doc);
		if (!root || duckdb_yyjson::yyjson_is_null(root)) {
			// JSON null text: Python decodes to None -> [] (empty list)
			duckdb_yyjson::yyjson_doc_free(doc);
			continue;
		}
		cqlstructural::DocKeepalive keep;
		// Decode the input itself (string-embedded JSON input shape).
		duckdb_yyjson::yyjson_val *decoded_root = duckdb_yyjson::yyjson_is_str(root) ? cqlstructural::DecodeStringValue(root, keep)
		                                              : root;
		if (!decoded_root || duckdb_yyjson::yyjson_is_null(decoded_root)) {
			duckdb_yyjson::yyjson_doc_free(doc);
			continue;
		}
		row_counts[i] = 0;
		if (!descendants) {
			std::vector<duckdb_yyjson::yyjson_val *> children;
			cqlstructural::ChildrenValues(decoded_root, children);
			for (auto *c : children) {
				duckdb_yyjson::yyjson_val *decoded = (c && duckdb_yyjson::yyjson_is_str(c)) ? cqlstructural::DecodeStringValue(c, keep)
				                                             : c;
				if (!decoded || duckdb_yyjson::yyjson_is_null(decoded)) {
					ListVector::PushBack(result, Value());
				} else {
					auto enc = cqlstructural::EncodeItem(decoded);
					if (enc.is_null) {
						ListVector::PushBack(result, Value());
					} else {
						ListVector::PushBack(result, Value(enc.text));
					}
				}
				row_counts[i]++;
			}
		} else {
			// Depth-first: stack of decoded values. Push root's children in
			// reverse; popping yields document order; each popped value is
			// emitted then its (decoded, reversed) children pushed.
			struct Frame {
				duckdb_yyjson::yyjson_val *val;
			};
			std::vector<Frame> stack;
			std::vector<duckdb_yyjson::yyjson_val *> root_children;
			cqlstructural::ChildrenValues(decoded_root, root_children);
			for (auto it = root_children.rbegin(); it != root_children.rend(); ++it) {
				duckdb_yyjson::yyjson_val *c = *it;
				duckdb_yyjson::yyjson_val *decoded =
				    (c && duckdb_yyjson::yyjson_is_str(c)) ? cqlstructural::DecodeStringValue(c, keep) : c;
				stack.push_back({decoded});
			}
			while (!stack.empty()) {
				Frame f = stack.back();
				stack.pop_back();
				duckdb_yyjson::yyjson_val *v = f.val;
				if (!v || duckdb_yyjson::yyjson_is_null(v)) {
					ListVector::PushBack(result, Value());
					row_counts[i]++;
					continue;
				}
				auto enc = cqlstructural::EncodeItem(v);
				if (enc.is_null) {
					ListVector::PushBack(result, Value());
				} else {
					ListVector::PushBack(result, Value(enc.text));
				}
				row_counts[i]++;
				std::vector<duckdb_yyjson::yyjson_val *> kids;
				cqlstructural::ChildrenValues(v, kids);
				for (auto it = kids.rbegin(); it != kids.rend(); ++it) {
					duckdb_yyjson::yyjson_val *c = *it;
					duckdb_yyjson::yyjson_val *decoded =
					    (c && duckdb_yyjson::yyjson_is_str(c)) ? cqlstructural::DecodeStringValue(c, keep) : c;
					stack.push_back({decoded});
				}
			}
		}
		total_size += row_counts[i];
		duckdb_yyjson::yyjson_doc_free(doc);
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
	}
	ListVector::SetListSize(result, total_size);
}

static void CqlChildrenFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	CqlStructuralTraversalFunc(args, state, result, false);
}

static void CqlDescendantsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	CqlStructuralTraversalFunc(args, state, result, true);
}

// =====================================================================
// coding_matches / coding_matches_exact — NULL-able BOOLEAN wrappers.
// NULL display/version arguments mean "the literal does not constrain
// that element" (must be absent in the coding for an exact match).
// =====================================================================
static void CodingMatchesFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat r_data;
	args.data[0].ToUnifiedFormat(count, r_data);
	auto rs = UnifiedVectorFormat::GetData<string_t>(r_data);
	ChunkString paths(args.data[1], count), systems(args.data[2], count), codes(args.data[3], count);
	const auto path_parts = paths.IsConstant() && paths.Valid(0) ? cql::split_coding_path(paths.Read(0))
	                                                            : std::vector<std::string>();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = r_data.sel->get_index(i);
		if (!r_data.validity.RowIsValid(r_idx) || !paths.Valid(i) || !systems.Valid(i) || !codes.Valid(i)) {
			result_mask.SetInvalid(i);
			continue;
		}
		const auto &resource = rs[r_idx];
		auto res = cql::coding_matches(resource.GetData(), resource.GetSize(), paths.Read(i), systems.Read(i),
		                               codes.Read(i), paths.IsConstant() ? &path_parts : nullptr);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = *res;
	}
}

static void CodingMatchesExactFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat r_data;
	args.data[0].ToUnifiedFormat(count, r_data);
	auto rs = UnifiedVectorFormat::GetData<string_t>(r_data);
	ChunkString paths(args.data[1], count), systems(args.data[2], count), codes(args.data[3], count);
	ChunkString displays(args.data[4], count), versions(args.data[5], count);
	const auto path_parts = paths.IsConstant() && paths.Valid(0) ? cql::split_coding_path(paths.Read(0))
	                                                            : std::vector<std::string>();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = r_data.sel->get_index(i);
		if (!r_data.validity.RowIsValid(r_idx) || !paths.Valid(i) || !systems.Valid(i) || !codes.Valid(i)) {
			result_mask.SetInvalid(i);
			continue;
		}
		const auto &resource = rs[r_idx];
		const auto *display = displays.Valid(i) ? displays.Read(i).c_str() : nullptr;
		const auto *version = versions.Valid(i) ? versions.Read(i).c_str() : nullptr;
		auto res = cql::coding_matches_exact(resource.GetData(), resource.GetSize(), paths.Read(i), systems.Read(i),
		                                     codes.Read(i), display, version, paths.IsConstant() ? &path_parts : nullptr);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = *res;
	}
}

static void ValuesetCacheAddFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat url_data, system_data, code_data;
	args.data[0].ToUnifiedFormat(count, url_data);
	args.data[1].ToUnifiedFormat(count, system_data);
	args.data[2].ToUnifiedFormat(count, code_data);

	auto urls = UnifiedVectorFormat::GetData<string_t>(url_data);
	auto systems = UnifiedVectorFormat::GetData<string_t>(system_data);
	auto codes = UnifiedVectorFormat::GetData<string_t>(code_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	std::unique_lock<std::shared_mutex> lock(g_valueset_cache_mutex);
	for (idx_t i = 0; i < count; i++) {
		auto u_idx = url_data.sel->get_index(i);
		auto c_idx = code_data.sel->get_index(i);
		if (!url_data.validity.RowIsValid(u_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string url = urls[u_idx].GetString();
		// NULL code with a valid url is the loaded-but-empty marker: the
		// ValueSet is loaded with zero codes, so membership questions must
		// answer False (definitively not a member) instead of NULL
		// (unknown/unloaded). Mirrors the Python UDF's cache contract where
		// a key with an empty set means "loaded, empty".
		if (!code_data.validity.RowIsValid(c_idx)) {
			g_valueset_cache[url];
			result_data[i] = true;
			continue;
		}
		std::string code = codes[c_idx].GetString();
		std::string system;
		auto s_idx = system_data.sel->get_index(i);
		if (system_data.validity.RowIsValid(s_idx)) {
			system = systems[s_idx].GetString();
		}
		auto normalized_system = cql::normalize_system(system);
		g_valueset_cache[url].insert(normalized_system + "|" + code);
		if (normalized_system != system) {
			g_valueset_cache[url].insert(system + "|" + code);
		}
		result_data[i] = true;
	}
}

static void ValuesetCacheSizeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	int64_t total = 0;
	{
		// PERF phase2 (review note): pure read — shared lock, not unique.
		std::shared_lock<std::shared_mutex> lock(g_valueset_cache_mutex);
		for (const auto &entry : g_valueset_cache) {
			total += static_cast<int64_t>(entry.second.size());
		}
	}
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<int64_t>(result)[0] = total;
}

static void ValuesetProfileClearFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	std::lock_guard<std::mutex> lock(g_valueset_profile_mutex);
	g_valueset_profile.clear();
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<bool>(result)[0] = true;
}

static void ValuesetProfileJsonFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	std::vector<std::pair<std::string, ValuesetProfileEntry>> entries;
	{
		std::lock_guard<std::mutex> lock(g_valueset_profile_mutex);
		entries.reserve(g_valueset_profile.size());
		for (const auto &entry : g_valueset_profile) {
			entries.push_back(entry);
		}
	}
	typedef std::pair<std::string, ValuesetProfileEntry> ProfilePair;
	std::sort(entries.begin(), entries.end(), [](const ProfilePair &left, const ProfilePair &right) {
		return left.second.calls > right.second.calls;
	});

	std::ostringstream out;
	out << "[";
	bool first = true;
	for (const auto &entry : entries) {
		auto sep = entry.first.find('\t');
		auto path = sep == std::string::npos ? entry.first : entry.first.substr(0, sep);
		auto url = sep == std::string::npos ? "" : entry.first.substr(sep + 1);
		if (!first) {
			out << ",";
		}
		first = false;
		out << "{\"path\":\"" << EscapeJsonString(path) << "\",";
		out << "\"valueset_url\":\"" << EscapeJsonString(url) << "\",";
		out << "\"calls\":" << entry.second.calls << ",";
		out << "\"null_inputs\":" << entry.second.null_inputs << ",";
		out << "\"unloaded_valueset\":" << entry.second.unloaded_valueset << ",";
		out << "\"empty_codes\":" << entry.second.empty_codes << ",";
		out << "\"not_done_matches\":" << entry.second.not_done_matches << ",";
		out << "\"code_matches\":" << entry.second.code_matches << ",";
		out << "\"misses\":" << entry.second.misses << ",";
		out << "\"extracted_codes\":" << entry.second.extracted_codes << "}";
	}
	out << "]";

	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<string_t>(result)[0] = StringVector::AddString(result, out.str());
}

// =====================================================================
// Missing datetime UDFs — dateComponent, dateTimeTimeOfDay,
// quantityToInterval, dateAddQuantity, dateSubtractQuantity
// =====================================================================

// dateComponent(date VARCHAR, component VARCHAR) → BIGINT
static void DateComponentFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat date_data, comp_data;
	args.data[0].ToUnifiedFormat(count, date_data);
	args.data[1].ToUnifiedFormat(count, comp_data);

	auto dates = UnifiedVectorFormat::GetData<string_t>(date_data);
	auto comps = UnifiedVectorFormat::GetData<string_t>(comp_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto d_idx = date_data.sel->get_index(i);
		auto c_idx = comp_data.sel->get_index(i);

		if (!date_data.validity.RowIsValid(d_idx) || !comp_data.validity.RowIsValid(c_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string input = dates[d_idx].GetString();
		auto dt = cql::DateTimeValue::parse(input);
		if (!dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string component = comps[c_idx].GetString();
		int value_rank = PrecisionRank(dt->precision);
		if (component == "year" && !dt->is_time) {
			result_data[i] = dt->year;
		} else if (component == "month" && !dt->is_time && value_rank >= PrecisionRank(cql::DateTimeValue::Precision::Month)) {
			result_data[i] = dt->month;
		} else if (component == "day" && !dt->is_time && value_rank >= PrecisionRank(cql::DateTimeValue::Precision::Day)) {
			result_data[i] = dt->day;
		} else if (component == "hour" && dt->has_time && value_rank >= PrecisionRank(cql::DateTimeValue::Precision::Hour)) {
			result_data[i] = dt->hour;
		} else if (component == "minute" && dt->has_time && value_rank >= PrecisionRank(cql::DateTimeValue::Precision::Minute)) {
			result_data[i] = dt->minute;
		} else if (component == "second" && dt->has_time && value_rank >= PrecisionRank(cql::DateTimeValue::Precision::Second)) {
			result_data[i] = dt->second;
		} else if (component == "millisecond" && dt->has_time && value_rank >= PrecisionRank(cql::DateTimeValue::Precision::Millisecond)) {
			result_data[i] = dt->millisecond;
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// dateTimeTimeOfDay() → VARCHAR: the time of day of the evaluation request
// timestamp at the request offset, `THH:MM:SS` (FHIR4-167).
static void DateTimeTimeOfDayFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	const auto c = fhir4ds::evaluation_now_components();
	char buf[16];
	snprintf(buf, sizeof(buf), "T%02u:%02u:%02u", c.hour, c.minute, c.second);
	std::string time_str(buf);

	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	ConstantVector::GetData<string_t>(result)[0] = StringVector::AddString(result, time_str);
}

// UCUM time unit mapping for quantity operations
static int64_t QuantityToDays(double value, const std::string &unit) {
	if (unit == "a" || unit == "year" || unit == "years") {
		return static_cast<int64_t>(value * DAYS_PER_YEAR);
	} else if (unit == "mo" || unit == "month" || unit == "months") {
		return static_cast<int64_t>(value * DAYS_PER_MONTH);
	} else if (unit == "wk" || unit == "week" || unit == "weeks") {
		return static_cast<int64_t>(value * 7);
	} else if (unit == "d" || unit == "day" || unit == "days") {
		return static_cast<int64_t>(value);
	} else if (unit == "h" || unit == "hour" || unit == "hours") {
		return static_cast<int64_t>(value / 24.0);
	}
	return static_cast<int64_t>(value);
}

static bool IsSupportedDateQuantityUnit(const std::string &unit) {
	std::string normalized = NormalizeUnitName(unit);
	return normalized == "year" || normalized == "month" || normalized == "week" ||
	       normalized == "day" || normalized == "hour" || normalized == "minute" ||
	       normalized == "second" || normalized == "millisecond";
}

static bool IsSupportedDateQuantityValue(double value, const std::string &unit) {
	if (!std::isfinite(value)) return false;
	double abs_value = std::fabs(value);
	std::string normalized = NormalizeUnitName(unit);
	if (normalized == "year") return abs_value <= 10000.0;
	if (normalized == "month") return abs_value <= 120000.0;
	if (normalized == "week") return abs_value <= 600000.0;
	if (normalized == "day") return abs_value <= 4000000.0;
	if (normalized == "hour") return abs_value <= 100000000.0;
	if (normalized == "minute") return abs_value <= 6000000000.0;
	if (normalized == "second") return abs_value <= 4000000.0 * 86400.0;
	if (normalized == "millisecond") return abs_value <= 4000000.0 * static_cast<double>(MS_PER_DAY);
	return false;
}

// quantityToInterval(quantity VARCHAR) → VARCHAR
static void QuantityToIntervalFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q_data;
	args.data[0].ToUnifiedFormat(count, q_data);
	auto quantities = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto q_idx = q_data.sel->get_index(i);
		if (!q_data.validity.RowIsValid(q_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string q_str = quantities[q_idx].GetString();
		auto parsed = cql::parse_quantity_json(q_str);
			if (!parsed.has_value() || parsed->code.empty() ||
			    !IsSupportedDateQuantityUnit(parsed->code) ||
			    !IsSupportedDateQuantityValue(parsed->value, parsed->code)) {
				result_mask.SetInvalid(i);
				continue;
			}
			double value = parsed->value;
			std::string unit = parsed->code;

		int64_t days = QuantityToDays(value, unit);
		std::string interval_str = std::to_string(days) + " days";
		result_data[i] = StringVector::AddString(result, interval_str);
	}
}

// Calendar-aware helpers for year/month arithmetic
static bool IsLeapYear(int32_t year) {
	return (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0));
}

static int32_t CalendarDaysInMonth(int32_t year, int32_t month) {
	static const int32_t dim[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	if (month == 2 && IsLeapYear(year)) {
		return 29;
	}
	return dim[month];
}

static cql::DateTimeValue AddYears(const cql::DateTimeValue &dt, int32_t years) {
	cql::DateTimeValue result = dt;
	result.year = dt.year + years;
	int32_t max_day = CalendarDaysInMonth(result.year, result.month);
	if (result.day > max_day) {
		result.day = max_day;
	}
	return result;
}

static cql::DateTimeValue AddMonths(const cql::DateTimeValue &dt, int32_t months) {
	cql::DateTimeValue result = dt;
	int32_t m = dt.month - 1 + months;

	if (m >= 0) {
		result.year = dt.year + m / 12;
		result.month = (m % 12) + 1;
	} else {
		int32_t abs_m = -m;
		int32_t years_back = (abs_m + 11) / 12;
		result.year = dt.year - years_back;
		result.month = 12 - ((abs_m - 1) % 12);
	}

	int32_t max_day = CalendarDaysInMonth(result.year, result.month);
	if (result.day > max_day) {
		result.day = max_day;
	}
	return result;
}

// Helper: add days to a DateTimeValue
static cql::DateTimeValue AddDays(const cql::DateTimeValue &dt, int64_t days) {
	// Convert to Julian day, add, convert back
	int64_t jdn = dt.to_julian_day() + days;

	// Inverse Julian day calculation
	int64_t l = jdn + 68569;
	int64_t n = (4 * l) / 146097;
	l = l - (146097 * n + 3) / 4;
	int64_t i = (4000 * (l + 1)) / 1461001;
	l = l - (1461 * i) / 4 + 31;
	int64_t j = (80 * l) / 2447;
	int32_t day = static_cast<int32_t>(l - (2447 * j) / 80);
	l = j / 11;
	int32_t month = static_cast<int32_t>(j + 2 - 12 * l);
	int32_t year = static_cast<int32_t>(100 * (n - 49) + i + l);

	cql::DateTimeValue result = dt;
	result.year = year;
	result.month = month;
	result.day = day;
	return result;
}

// Helper: add milliseconds to a DateTimeValue (for sub-day units: hours, minutes, seconds, ms)
static cql::DateTimeValue AddMilliseconds(const cql::DateTimeValue &dt, int64_t millis) {
	if (dt.is_time) {
		int64_t current_ms = static_cast<int64_t>(dt.hour) * MS_PER_HOUR +
		                     static_cast<int64_t>(dt.minute) * MS_PER_MINUTE +
		                     static_cast<int64_t>(dt.second) * MS_PER_SECOND +
		                     static_cast<int64_t>(dt.millisecond);
		int64_t wrapped_ms = (current_ms + millis) % MS_PER_DAY;
		if (wrapped_ms < 0) {
			wrapped_ms += MS_PER_DAY;
		}

		cql::DateTimeValue result = dt;
		result.hour = static_cast<int32_t>(wrapped_ms / MS_PER_HOUR);
		wrapped_ms %= MS_PER_HOUR;
		result.minute = static_cast<int32_t>(wrapped_ms / MS_PER_MINUTE);
		wrapped_ms %= MS_PER_MINUTE;
		result.second = static_cast<int32_t>(wrapped_ms / MS_PER_SECOND);
		result.millisecond = static_cast<int32_t>(wrapped_ms % MS_PER_SECOND);
		return result;
	}

	int64_t epoch_ms = dt.to_epoch_millis() + millis;

	// Convert epoch_ms back to DateTimeValue
	int64_t unix_jdn = 2440588LL; // Jan 1, 1970
	int64_t day_ms = MS_PER_DAY;

	// Handle negative epoch_ms (dates before 1970)
	int64_t total_days = epoch_ms / day_ms;
	int64_t remainder_ms = epoch_ms % day_ms;
	if (remainder_ms < 0) {
		total_days -= 1;
		remainder_ms += day_ms;
	}

	int64_t jdn = total_days + unix_jdn;

	// Inverse Julian day calculation
	int64_t l = jdn + 68569;
	int64_t n = (4 * l) / 146097;
	l = l - (146097 * n + 3) / 4;
	int64_t i = (4000 * (l + 1)) / 1461001;
	l = l - (1461 * i) / 4 + 31;
	int64_t j = (80 * l) / 2447;
	int32_t day = static_cast<int32_t>(l - (2447 * j) / 80);
	l = j / 11;
	int32_t month = static_cast<int32_t>(j + 2 - 12 * l);
	int32_t year = static_cast<int32_t>(100 * (n - 49) + i + l);

	cql::DateTimeValue result = dt;
	result.year = year;
	result.month = month;
	result.day = day;
	result.hour = static_cast<int32_t>(remainder_ms / MS_PER_HOUR);
	remainder_ms %= MS_PER_HOUR;
	result.minute = static_cast<int32_t>(remainder_ms / MS_PER_MINUTE);
	remainder_ms %= MS_PER_MINUTE;
	result.second = static_cast<int32_t>(remainder_ms / MS_PER_SECOND);
	result.millisecond = static_cast<int32_t>(remainder_ms % MS_PER_SECOND);
	return result;
}

// Convert quantity value+unit to milliseconds for sub-day units; returns 0 for day+ units
static int64_t QuantityToMillis(double value, const std::string &unit) {
	if (unit == "h" || unit == "hour" || unit == "hours") {
		return static_cast<int64_t>(value * static_cast<double>(MS_PER_HOUR));
	} else if (unit == "min" || unit == "minute" || unit == "minutes") {
		return static_cast<int64_t>(value * static_cast<double>(MS_PER_MINUTE));
	} else if (unit == "s" || unit == "second" || unit == "seconds") {
		return static_cast<int64_t>(value * static_cast<double>(MS_PER_SECOND));
	} else if (unit == "ms" || unit == "millisecond" || unit == "milliseconds") {
		return static_cast<int64_t>(value);
	}
	return 0;
}

static bool IsSubDayUnit(const std::string &unit) {
	return unit == "h" || unit == "hour" || unit == "hours" ||
	       unit == "min" || unit == "minute" || unit == "minutes" ||
	       unit == "s" || unit == "second" || unit == "seconds" ||
	       unit == "ms" || unit == "millisecond" || unit == "milliseconds";
}

// CQL 1.5 §8.1 Add / §8.15 Subtract: "For Time values, the quantity unit
// must be one of: hours, minutes, seconds, or milliseconds." Day-level
// units (year/month/week/day, keyword or UCUM) on Time values are invalid
// and produce null rather than silently no-opping (the reference-date
// shift is invisible at time precision).
static bool IsDayLevelUnit(const std::string &unit) {
	return unit == "a" || unit == "year" || unit == "years" ||
	       unit == "mo" || unit == "month" || unit == "months" ||
	       unit == "wk" || unit == "week" || unit == "weeks" ||
	       unit == "d" || unit == "day" || unit == "days";
}

static int UnitPrecisionRank(const std::string &unit) {
	std::string u = NormalizeUnitName(unit);
	if (u == "year") return 0;
	if (u == "month") return 1;
	if (u == "week" || u == "day") return 2;
	if (u == "hour") return 3;
	if (u == "minute") return 4;
	if (u == "second") return 5;
	if (u == "millisecond") return 6;
	return 6;
}

static int64_t PrecisionConversionDivisor(int from_rank, int to_rank) {
	static const int64_t conversion[] = {12, 30, 24, 60, 60, 1000};
	int64_t divisor = 1;
	for (int rank = from_rank; rank < to_rank && rank < 6; rank++) {
		divisor *= conversion[rank];
	}
	return divisor;
}

static std::string UnitForPrecisionRank(int rank) {
	switch (rank) {
	case 0:
		return "years";
	case 1:
		return "months";
	case 2:
		return "days";
	case 3:
		return "hours";
	case 4:
		return "minutes";
	case 5:
		return "seconds";
	default:
		return "milliseconds";
	}
}

// CQL 1.5 reference §1.6 Date / §1.7 DateTime: a point outside @0001-01-01..
// @9999-12-31T23:59:59.999 is not representable. The arithmetic helpers
// answer with an out-of-range year; ApplyQuantityAtInputPrecision turns that
// into this typed signal, and the Date/DateTime Add/Subtract scalars convert
// it to NULL (§6 Arithmetic Operators: overflow "will result in null, rather
// than a run-time error"), like the Python dateAddQuantity.
// The one out-of-range signal. It is not a DuckDB exception on purpose: only
// the four callers of ApplyQuantityAtInputPrecision catch it, each with its own
// documented answer (NULL for the arithmetic scalars, the range maximum for the
// Collapse merge window), and an uncaught one must never read as a user error.
struct CqlDateTimeRangeError : std::exception {
	const char *what() const noexcept override {
		return "CQL Date/DateTime arithmetic result is out of range";
	}
};

static void ValidateCqlDateTimeRange(const cql::DateTimeValue &dt) {
	if (dt.year < 1 || dt.year > 9999) {
		throw CqlDateTimeRangeError();
	}
}

// The last point of the type `like` belongs to (CQL 1.5 §1.6 Date
// @9999-12-31, §1.7 DateTime @9999-12-31T23:59:59.999), at the precision and
// with the timezone offset of `like`.
static cql::DateTimeValue MaxCqlDateTimeLike(const cql::DateTimeValue &like) {
	cql::DateTimeValue out = like;
	out.year = 9999;
	out.month = 12;
	out.day = 31;
	if (PrecisionRank(like.precision) >= PrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		out.hour = 23;
		out.minute = 59;
		out.second = 59;
		out.millisecond = 999;
	}
	return out;
}

static bool IsDayPrecisionDateTimeMarker(const std::string &value) {
	return value.size() == 11 && value[4] == '-' && value[7] == '-' && value[10] == 'T';
}

static bool IsYearPrecisionDateTimeMarker(const std::string &value) {
	return value.size() == 5 && value[4] == 'T';
}

static bool IsMonthPrecisionDateTimeMarker(const std::string &value) {
	return value.size() == 8 && value[4] == '-' && value[7] == 'T';
}

static std::string FormatYearPrecisionDateTimeMarker(const cql::DateTimeValue &dt) {
	char buf[8];
	std::snprintf(buf, sizeof(buf), "%04dT", dt.year);
	return std::string(buf);
}

static std::string FormatMonthPrecisionDateTimeMarker(const cql::DateTimeValue &dt) {
	char buf[12];
	std::snprintf(buf, sizeof(buf), "%04d-%02dT", dt.year, dt.month);
	return std::string(buf);
}

static std::string FormatDayPrecisionDateTimeMarker(const cql::DateTimeValue &dt) {
	char buf[16];
	std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT", dt.year, dt.month, dt.day);
	return std::string(buf);
}

static std::string FormatQuantityDateTimeResult(const cql::DateTimeValue &dt, const std::string &input) {
	if (input.find('T') == std::string::npos && input.find(' ') == std::string::npos) {
		char buf[16];
		if (dt.precision == cql::DateTimeValue::Precision::Year) {
			std::snprintf(buf, sizeof(buf), "%04d", dt.year);
			return std::string(buf);
		}
		if (dt.precision == cql::DateTimeValue::Precision::Month) {
			std::snprintf(buf, sizeof(buf), "%04d-%02d", dt.year, dt.month);
			return std::string(buf);
		}
		if (dt.precision == cql::DateTimeValue::Precision::Day) {
			std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d", dt.year, dt.month, dt.day);
			return std::string(buf);
		}
	}
	if (IsYearPrecisionDateTimeMarker(input) && !dt.has_time &&
	    dt.precision == cql::DateTimeValue::Precision::Year) {
		return FormatYearPrecisionDateTimeMarker(dt);
	}
	if (IsMonthPrecisionDateTimeMarker(input) && !dt.has_time &&
	    dt.precision == cql::DateTimeValue::Precision::Month) {
		return FormatMonthPrecisionDateTimeMarker(dt);
	}
	if (IsDayPrecisionDateTimeMarker(input) && !dt.has_time &&
	    dt.precision == cql::DateTimeValue::Precision::Day) {
		return FormatDayPrecisionDateTimeMarker(dt);
	}
	return dt.to_string();
}

static cql::DateTimeValue ApplyQuantityAtInputPrecision(const cql::DateTimeValue &dt, double value,
                                                        std::string unit) {
	int input_rank = PrecisionRank(dt.precision);
	int unit_rank = UnitPrecisionRank(unit);
	// CQL §Add / §Subtract: "For precisions above seconds, any decimal
	// portion of the time-valued quantity is ignored." The triggering
	// condition is the quantity unit (year/month/week/day/hour/minute
	// are above seconds; second/millisecond are at-or-below seconds),
	// not the input precision. Truncate toward zero before any branching.
	int second_rank = PrecisionRank(cql::DateTimeValue::Precision::Second);
	if (unit_rank >= 0 && unit_rank < second_rank) {
		value = static_cast<double>(static_cast<int64_t>(value));
	}
	double effective_value = value;
	std::string effective_unit = LowerAscii(unit);
	if (unit_rank > input_rank) {
		int64_t divisor = PrecisionConversionDivisor(input_rank, unit_rank);
		effective_value = divisor > 0 ? static_cast<int64_t>(value) / divisor : static_cast<int64_t>(value);
		effective_unit = UnitForPrecisionRank(input_rank);
	}
	std::string normalized = NormalizeUnitName(effective_unit);
	cql::DateTimeValue out;
	int32_t int_value = static_cast<int32_t>(effective_value);
	if (normalized == "year") {
		out = AddYears(dt, int_value);
	} else if (normalized == "month") {
		out = AddMonths(dt, int_value);
	} else if (normalized == "week") {
		out = AddDays(dt, int_value * 7);
	} else if (normalized == "day") {
		out = AddMilliseconds(dt, static_cast<int64_t>(effective_value * static_cast<double>(MS_PER_DAY)));
	} else if (IsSubDayUnit(effective_unit)) {
		out = AddMilliseconds(dt, QuantityToMillis(effective_value, effective_unit));
	} else {
		out = AddDays(dt, QuantityToDays(effective_value, effective_unit));
	}
	out.precision = dt.precision;
	out.is_time = dt.is_time;
	if (PrecisionRank(out.precision) >= PrecisionRank(cql::DateTimeValue::Precision::Hour)) {
		out.has_time = true;
	} else {
		out.has_time = dt.has_time && dt.precision == cql::DateTimeValue::Precision::Day;
	}
	ValidateCqlDateTimeRange(out);
	return out;
}

// dateAddQuantity(date VARCHAR, quantity VARCHAR) → VARCHAR
static void DateAddQuantityFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat date_data, q_data;
	args.data[0].ToUnifiedFormat(count, date_data);
	args.data[1].ToUnifiedFormat(count, q_data);

	auto dates = UnifiedVectorFormat::GetData<string_t>(date_data);
	auto quantities = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto d_idx = date_data.sel->get_index(i);
		auto q_idx = q_data.sel->get_index(i);

		if (!date_data.validity.RowIsValid(d_idx) || !q_data.validity.RowIsValid(q_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string input = dates[d_idx].GetString();
		auto dt = cql::DateTimeValue::parse(input);
		if (!dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string q_str = quantities[q_idx].GetString();
		auto parsed = cql::parse_quantity_json(q_str);
		if (!parsed.has_value() || parsed->code.empty() ||
		    !IsSupportedDateQuantityUnit(parsed->code) ||
		    !IsSupportedDateQuantityValue(parsed->value, parsed->code)) {
			result_mask.SetInvalid(i);
			continue;
		}
		double value = parsed->value;
		std::string unit = parsed->code;

		// CQL 1.5 §8.1 Add: "For Date values, the quantity unit must be one
		// of: years, months, weeks, or days." Date values carry no 'T' marker;
		// sub-day units on them are invalid and produce null rather than
		// silently converting down to zero days.
		if (!dt->is_time && input.find('T') == std::string::npos &&
		    input.find(' ') == std::string::npos && IsSubDayUnit(LowerAscii(unit))) {
			result_mask.SetInvalid(i);
			continue;
		}

		// CQL 1.5 §8.1 Add: "For Time values, the quantity unit must be
		// one of: hours, minutes, seconds, or milliseconds."
		if (dt->is_time && IsDayLevelUnit(LowerAscii(unit))) {
			result_mask.SetInvalid(i);
			continue;
		}

		cql::DateTimeValue new_dt;
		try {
			new_dt = ApplyQuantityAtInputPrecision(*dt, value, unit);
		} catch (const CqlDateTimeRangeError &) {
			// Outside the CQL range -> null, not an error.
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, FormatQuantityDateTimeResult(new_dt, input));
	}
}

// dateSubtractQuantity(date VARCHAR, quantity VARCHAR) → VARCHAR
static void DateSubtractQuantityFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat date_data, q_data;
	args.data[0].ToUnifiedFormat(count, date_data);
	args.data[1].ToUnifiedFormat(count, q_data);

	auto dates = UnifiedVectorFormat::GetData<string_t>(date_data);
	auto quantities = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto d_idx = date_data.sel->get_index(i);
		auto q_idx = q_data.sel->get_index(i);

		if (!date_data.validity.RowIsValid(d_idx) || !q_data.validity.RowIsValid(q_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string input = dates[d_idx].GetString();
		auto dt = cql::DateTimeValue::parse(input);
		if (!dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string q_str = quantities[q_idx].GetString();
		auto parsed = cql::parse_quantity_json(q_str);
		if (!parsed.has_value() || parsed->code.empty() ||
		    !IsSupportedDateQuantityUnit(parsed->code) ||
		    !IsSupportedDateQuantityValue(parsed->value, parsed->code)) {
			result_mask.SetInvalid(i);
			continue;
		}
		double value = parsed->value;
		std::string unit = parsed->code;

		// CQL 1.5 §8.15 Subtract: same Date unit restriction as Add
		// (years/months/weeks/days only); sub-day units on Date values
		// produce null.
		if (!dt->is_time && input.find('T') == std::string::npos &&
		    input.find(' ') == std::string::npos && IsSubDayUnit(LowerAscii(unit))) {
			result_mask.SetInvalid(i);
			continue;
		}

		// CQL 1.5 §8.15 Subtract: same Time unit restriction as Add
		// (hours/minutes/seconds/milliseconds only).
		if (dt->is_time && IsDayLevelUnit(LowerAscii(unit))) {
			result_mask.SetInvalid(i);
			continue;
		}

		cql::DateTimeValue new_dt;
		try {
			new_dt = ApplyQuantityAtInputPrecision(*dt, -value, unit);
		} catch (const CqlDateTimeRangeError &) {
			// Outside the CQL range -> null, not an error.
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, FormatQuantityDateTimeResult(new_dt, input));
	}
}

// cqlDateTimeAdd — Python-authority precision-preserving wrapper. Same
// quantity guards as DateAddQuantityFunc; rendering differs ONLY for
// Time-value inputs, where the Python implementation
// (udf/datetime.py::cqlDateTimeAdd -> _format_at_precision) always emits
// the 0001-01-01T date prefix. Byte-parity with the Python UDF is the
// contract (direct-SQL surface; the translator itself emits
// dateAddQuantity for CQL +- Quantity).
static void CqlDateTimeAddFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat date_data, q_data;
	args.data[0].ToUnifiedFormat(count, date_data);
	args.data[1].ToUnifiedFormat(count, q_data);

	auto dates = UnifiedVectorFormat::GetData<string_t>(date_data);
	auto quantities = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto d_idx = date_data.sel->get_index(i);
		auto q_idx = q_data.sel->get_index(i);

		if (!date_data.validity.RowIsValid(d_idx) || !q_data.validity.RowIsValid(q_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string input = dates[d_idx].GetString();
		auto dt = cql::DateTimeValue::parse(input);
		if (!dt) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string q_str = quantities[q_idx].GetString();
		auto parsed = cql::parse_quantity_json(q_str);
		if (!parsed.has_value() || parsed->code.empty() ||
		    !IsSupportedDateQuantityUnit(parsed->code) ||
		    !IsSupportedDateQuantityValue(parsed->value, parsed->code)) {
			result_mask.SetInvalid(i);
			continue;
		}
		double value = parsed->value;
		std::string unit = parsed->code;

		// Same CQL §8.1 unit restrictions as dateAddQuantity.
		if (!dt->is_time && input.find('T') == std::string::npos &&
		    input.find(' ') == std::string::npos && IsSubDayUnit(LowerAscii(unit))) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (dt->is_time && IsDayLevelUnit(LowerAscii(unit))) {
			result_mask.SetInvalid(i);
			continue;
		}

		cql::DateTimeValue new_dt;
		try {
			new_dt = ApplyQuantityAtInputPrecision(*dt, value, unit);
		} catch (const CqlDateTimeRangeError &) {
			// Outside the CQL range -> null, not an error.
			result_mask.SetInvalid(i);
			continue;
		}
		if (dt->is_time) {
			// Python-authority rendering for Time inputs: date components
			// (0001-01-01) + T + time at the input's precision. The Python
			// core computes on a 0001-01-01 reference date, so the wrapped
			// day (midnight rollover) reflects in the date part only when
			// the arithmetic crossed midnight — new_dt.day/month/year carry
			// that. Render Python-style: full date + T + time components at
			// input precision.
			char buf[40];
			switch (new_dt.precision) {
			case cql::DateTimeValue::Precision::Hour:
				std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d", new_dt.year, new_dt.month,
				              new_dt.day, new_dt.hour);
				break;
			case cql::DateTimeValue::Precision::Minute:
				std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d", new_dt.year, new_dt.month,
				              new_dt.day, new_dt.hour, new_dt.minute);
				break;
			case cql::DateTimeValue::Precision::Second:
				std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02d", new_dt.year,
				              new_dt.month, new_dt.day, new_dt.hour, new_dt.minute, new_dt.second);
				break;
			default: // Millisecond
				std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02d.%03d", new_dt.year,
				              new_dt.month, new_dt.day, new_dt.hour, new_dt.minute, new_dt.second,
				              new_dt.millisecond);
				break;
			}
			result_data[i] = StringVector::AddString(result, std::string(buf));
		} else {
			result_data[i] = StringVector::AddString(result, FormatQuantityDateTimeResult(new_dt, input));
		}
	}
}

// =====================================================================
// collapse_intervals(intervals_json VARCHAR) → VARCHAR
// =====================================================================
// CQL 1.5 §9.3 Collapse: "the unique set of intervals that completely covers
// the ranges present in the given list ... adjacent intervals within a
// sorted list are merged if they either overlap or meet".  Both decisions
// compare bounds as the point type does: an offset-bearing DateTime pair as
// INSTANTS (§Collapse inherits the DateTime comparison; "If no timezone
// offset is supplied, the timezone offset of the evaluation request timestamp
// is assumed"), a mixed-precision pair down to the coarser precision.  An
// UNCERTAIN pair (equal only at the coarser precision) is read as "equal":
// it keeps its authored order in the sort and merges, exactly as the Python
// authority does (`_collapse_cmp`; QA-D22-008 - the raw `BoundValue::compare`
// used here ordered offset bounds by wall clock and left a year-precision
// interval and the one it covers unmerged with swapped bounds).
static int CollapseBoundCmp(const cql::BoundValue &a, const cql::BoundValue &b) {
	auto cmp = cql::compare_bounds_nullable(a, b);
	if (!cmp) {
		return 0;
	}
	return *cmp < 0 ? -1 : (*cmp > 0 ? 1 : 0);
}

// Is `from` at or after `to`?  An uncertain pair reads as equal (true).
static bool CollapseBoundReaches(const cql::BoundValue &from, const cql::BoundValue &to) {
	return CollapseBoundCmp(from, to) >= 0;
}

// The point just after `high` (CQL §6.18 Successor at the authored precision),
// or NullOpt when the point type has none (String) or it is the type maximum.
// An INTEGER bound steps by ONE through its own value: the VARCHAR successor
// is decimal-valued and stepped `6` to `6 + 1e-8`, so `[4, 6]` no longer met
// `[7, 8]` (cql-tests `IntegerIntervalCollapse2`/`3`, the browser-contract
// Tier A gap); `successor_bound` in cql/interval.cpp is the same step.
static cql::Optional<cql::BoundValue> CollapseSuccessor(const cql::BoundValue &high) {
	if (high.type == cql::BoundType::Integer) {
		if (!high.int_val || *high.int_val == std::numeric_limits<int64_t>::max()) {
			return cql::NullOpt<cql::BoundValue>();
		}
		cql::BoundValue next = high;
		next.int_val = cql::Optional<int64_t>(*high.int_val + 1);
		next.raw_str = std::to_string(*next.int_val);
		return cql::Optional<cql::BoundValue>(next);
	}
	auto text = cql::successor_of(high.raw_str);
	if (!text) {
		return cql::NullOpt<cql::BoundValue>();
	}
	return cql::BoundValue::from_interval_bound_string(*text);
}

static void CollapseIntervalsFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat iv_data;
	args.data[0].ToUnifiedFormat(count, iv_data);
	auto intervals = UnifiedVectorFormat::GetData<string_t>(iv_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = iv_data.sel->get_index(i);
		if (!iv_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string json_str = intervals[idx].GetString();
		// Single-interval transport: query-define value columns can carry one
		// interval object (not wrapped in an array) — wrap it so collapse of a
		// single interval yields the interval itself (mirrors the Python UDF).
		{
			size_t first = json_str.find_first_not_of(" \t\r\n");
			if (first != std::string::npos && json_str[first] == '{') {
				json_str = "[" + json_str + "]";
			}
		}
		auto parsed = cql::parse_interval_array(json_str);

		if (parsed.empty()) {
			result_data[i] = StringVector::AddString(result, "[]");
			continue;
		}

		// Sort by low bound
		std::stable_sort(parsed.begin(), parsed.end(), [](const cql::Interval &a, const cql::Interval &b) {
			if (!a.low && !b.low) {
				return false;
			}
			if (!a.low) {
				return true;
			}
			if (!b.low) {
				return false;
			}
			return CollapseBoundCmp(*a.low, *b.low) < 0;
		});

		// Merge overlapping/adjacent intervals
		std::vector<cql::Interval> merged;
		merged.push_back(parsed[0]);

		for (size_t j = 1; j < parsed.size(); j++) {
			auto &current = merged.back();
			auto &next = parsed[j];

			bool can_merge;
			if (!current.high) {
				// An absent high bound is unbounded (an ongoing period): it absorbs every
				// later interval, exactly as the desktop authority does.
				can_merge = true;
			} else if (!next.low) {
				// An unknown start reaches back: merge when `next` reaches at least as far.
				can_merge = !next.high || CollapseBoundReaches(*next.high, *current.high);
			} else {
				// Overlap or meet: the successor of the current high (at its authored
				// precision) is at or after the next low; without a successor (the
				// point-type maximum) the high bound itself decides.  Mirrors
				// Python `collapse_intervals` (`_collapse_cmp`).
				auto successor = CollapseSuccessor(*current.high);
				can_merge = successor ? CollapseBoundReaches(*successor, *next.low)
				                      : CollapseBoundReaches(*current.high, *next.low);
			}

			if (can_merge) {
				// Extend current interval
				if (!current.high) {
					// Already unbounded: nothing to extend.
				} else if (!next.high) {
					current.high = cql::NullOpt<cql::BoundValue>();
					current.high_closed = next.high_closed;
				} else if (CollapseBoundCmp(*next.high, *current.high) > 0) {
					current.high = next.high;
					current.high_closed = next.high_closed;
				} else if (CollapseBoundCmp(*next.high, *current.high) == 0) {
					current.high_closed = current.high_closed || next.high_closed;
				}
			} else {
				merged.push_back(next);
			}
		}

		// Serialize to JSON array
		std::string output = "[";
		for (size_t j = 0; j < merged.size(); j++) {
			if (j > 0) {
				output += ",";
			}
			output += merged[j].to_json();
		}
		output += "]";
		result_data[i] = StringVector::AddString(result, output);
	}
}

// =====================================================================
// collapse_intervals_per(intervals_json VARCHAR, per VARCHAR) → VARCHAR
// CQL 1.5 §9 Collapse(argument, per): the per argument widens the merge
// window — each interval's end is extended by `per` for the overlap/meets
// decision only; output intervals keep their ORIGINAL boundaries
// (mirrors reference CollapseEvaluator.getIntervalWithPerApplied).
// Temporal per with value 1 (or 0) performs precision-based meets/overlaps
// without extension, per the reference engine.
// =====================================================================
// Canonicalize a temporal unit string to a DateTimeValue precision.
static cql::Optional<cql::DateTimeValue::Precision> TemporalUnitPrecision(const std::string &unit) {
	std::string u = LowerAscii(unit);
	if (u == "year" || u == "years" || u == "a") return cql::DateTimeValue::Precision::Year;
	if (u == "month" || u == "months" || u == "mo") return cql::DateTimeValue::Precision::Month;
	if (u == "day" || u == "days" || u == "d") return cql::DateTimeValue::Precision::Day;
	if (u == "hour" || u == "hours" || u == "h") return cql::DateTimeValue::Precision::Hour;
	if (u == "minute" || u == "minutes" || u == "min") return cql::DateTimeValue::Precision::Minute;
	if (u == "second" || u == "seconds" || u == "s") return cql::DateTimeValue::Precision::Second;
	if (u == "millisecond" || u == "milliseconds" || u == "ms") return cql::DateTimeValue::Precision::Millisecond;
	return cql::NullOpt<cql::DateTimeValue::Precision>();
}

// Collapse per 0/1 merge decision at the per-unit precision (reference
// CollapseEvaluator keeps the interval unextended for temporal per of 0
// or 1 and passes precision = per.unit to Overlaps/Meets). Equivalent:
// truncate both bounds to the precision; merge iff truncated low <=
// successor-at-precision of truncated high (i.e. unit distance <= 1).
static bool TemporalPrecisionMeetsOrOverlaps(const cql::DateTimeValue &high,
                                             const cql::DateTimeValue &low,
                                             cql::DateTimeValue::Precision prec) {
	cql::DateTimeValue h = high;
	cql::DateTimeValue l = low;
	switch (prec) {
	case cql::DateTimeValue::Precision::Year:
		return l.year <= h.year + 1;
	case cql::DateTimeValue::Precision::Month: {
		int64_t lm = static_cast<int64_t>(l.year) * 12 + l.month;
		int64_t hm = static_cast<int64_t>(h.year) * 12 + h.month;
		return lm - hm <= 1;
	}
	case cql::DateTimeValue::Precision::Day:
		return l.to_julian_day() - h.to_julian_day() <= 1;
	case cql::DateTimeValue::Precision::Hour:
		h.minute = h.second = h.millisecond = 0;
		l.minute = l.second = l.millisecond = 0;
		return l.to_epoch_millis() - h.to_epoch_millis() <= 3600000;
	case cql::DateTimeValue::Precision::Minute:
		h.second = h.millisecond = 0;
		l.second = l.millisecond = 0;
		return l.to_epoch_millis() - h.to_epoch_millis() <= 60000;
	case cql::DateTimeValue::Precision::Second:
		h.millisecond = 0;
		l.millisecond = 0;
		return l.to_epoch_millis() - h.to_epoch_millis() <= 1000;
	case cql::DateTimeValue::Precision::Millisecond:
		return l.to_epoch_millis() - h.to_epoch_millis() <= 1;
	}
	return false;
}

static void CollapseIntervalsPerFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat iv_data, per_data;
	args.data[0].ToUnifiedFormat(count, iv_data);
	args.data[1].ToUnifiedFormat(count, per_data);
	auto intervals = UnifiedVectorFormat::GetData<string_t>(iv_data);
	auto per_vals = UnifiedVectorFormat::GetData<string_t>(per_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = iv_data.sel->get_index(i);
		auto p_idx = per_data.sel->get_index(i);
		if (!iv_data.validity.RowIsValid(idx) || !per_data.validity.RowIsValid(p_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto quantity = cql::parse_quantity_json(per_vals[p_idx].GetString());
		if (!quantity) {
			result_mask.SetInvalid(i);
			continue;
		}
		double per_value = quantity->value;
		std::string per_unit = quantity->code;
		if (std::isnan(per_value) || per_value < 0) {
			result_mask.SetInvalid(i);
			continue;
		}
		bool temporal_per = IsTemporalExpandUnit(per_unit);
		bool default_per_unit = per_unit.empty() || LowerAscii(per_unit) == "1";
		// Reference CollapseEvaluator: temporal per of exactly 0 or 1
		// performs the merge decision at the per-unit precision (no
		// bound extension). Weeks have no comparison precision, so a
		// per of 1 week extends numerically by 7 days instead.
		cql::Optional<cql::DateTimeValue::Precision> per_precision;
		if (temporal_per && (per_value == 0.0 || per_value == 1.0)) {
			std::string u = LowerAscii(per_unit);
			if (u == "week" || u == "weeks" || u == "wk") {
				per_value = 7.0 * (per_value == 0.0 ? 1.0 : per_value);
				per_unit = "days";
			} else {
				per_precision = TemporalUnitPrecision(per_unit);
			}
		}

		std::string json_str = intervals[idx].GetString();
		// Single-interval transport: query-define value columns can carry one
		// interval object (not wrapped in an array) — wrap it so collapse of a
		// single interval yields the interval itself (mirrors the Python UDF).
		{
			size_t first = json_str.find_first_not_of(" \t\r\n");
			if (first != std::string::npos && json_str[first] == '{') {
				json_str = "[" + json_str + "]";
			}
		}
		auto parsed = cql::parse_interval_array(json_str);

		if (parsed.empty()) {
			result_data[i] = StringVector::AddString(result, "[]");
			continue;
		}

		std::stable_sort(parsed.begin(), parsed.end(), [](const cql::Interval &a, const cql::Interval &b) {
			if (!a.low && !b.low) {
				return false;
			}
			if (!a.low) {
				return true;
			}
			if (!b.low) {
				return false;
			}
			return CollapseBoundCmp(*a.low, *b.low) < 0;
		});

		// Extend an interval's high bound by the per quantity for the merge
		// decision. Returns the original bound when no extension applies.
		auto extend_high = [&](const cql::BoundValue &high) -> cql::BoundValue {
			if (per_value == 0.0) {
				return high;
			}
			if (high.type == cql::BoundType::DateTime && high.dt_val) {
				// Temporal per of exactly 1 unit: precision-based meets.
				if (!temporal_per || per_value == 1.0) {
					return high;
				}
				if (!IsSupportedDateQuantityUnit(per_unit) ||
				    !IsSupportedDateQuantityValue(per_value, per_unit)) {
					return high;
				}
				// The merge window is [low, high + per]. An extension that leaves
				// the Date/DateTime range stops at the range maximum: every point
				// of the type is within `per` of such a high bound, and an
				// unextended bound would wrongly keep two intervals apart
				// (@9999-12-29 + 3 days reaches @9999-12-31). Python
				// `_extend_bound_by_per` answers the same maximum.
				cql::BoundValue ext = high;
				try {
					ext.dt_val = ApplyQuantityAtInputPrecision(*high.dt_val, per_value, per_unit);
				} catch (const CqlDateTimeRangeError &) {
					ext.dt_val = MaxCqlDateTimeLike(*high.dt_val);
				}
				return ext;
			}
			if (high.type == cql::BoundType::Integer && high.int_val) {
				if (temporal_per) {
					return high;
				}
				cql::BoundValue ext = high;
				ext.int_val = *high.int_val + static_cast<int64_t>(per_value);
				return ext;
			}
			if (high.type == cql::BoundType::Decimal && high.dec_val) {
				if (temporal_per) {
					return high;
				}
				cql::BoundValue ext = high;
				ext.dec_val = *high.dec_val + per_value;
				return ext;
			}
			if (high.type == cql::BoundType::Quantity && high.qty_numeric) {
				if (temporal_per || default_per_unit) {
					return high;
				}
				cql::BoundValue ext = high;
				ext.qty_numeric = *high.qty_numeric + per_value;
				return ext;
			}
			return high;
		};

		std::vector<cql::Interval> merged;
		merged.push_back(parsed[0]);

		for (size_t j = 1; j < parsed.size(); j++) {
			auto &current = merged.back();
			auto &next = parsed[j];

			cql::Interval decision = current;
			if (current.high) {
				decision.high = extend_high(*current.high);
			}

			bool can_merge;
			if (!current.high) {
				// An absent high bound is unbounded: it absorbs every later interval.
				can_merge = true;
			} else if (!next.low) {
				// An unknown start reaches back: merge when `next` reaches at least as far.
				can_merge = !next.high || CollapseBoundReaches(*next.high, *current.high);
			} else if (per_precision && current.high && current.high->dt_val && next.low && next.low->dt_val) {
				can_merge = TemporalPrecisionMeetsOrOverlaps(*current.high->dt_val, *next.low->dt_val,
				                                             *per_precision);
			} else {
				can_merge = decision.overlaps(next) || decision.meets(next) || next.meets(decision);
			}

			if (can_merge) {
				// Merged bounds come from the ORIGINAL intervals.
				if (!current.high) {
					// Already unbounded: nothing to extend.
				} else if (!next.high) {
					current.high = cql::NullOpt<cql::BoundValue>();
					current.high_closed = next.high_closed;
				} else if (CollapseBoundCmp(*next.high, *current.high) > 0) {
					current.high = next.high;
					current.high_closed = next.high_closed;
				} else if (CollapseBoundCmp(*next.high, *current.high) == 0) {
					current.high_closed = current.high_closed || next.high_closed;
				}
			} else {
				merged.push_back(next);
			}
		}

		std::string output = "[";
		for (size_t j = 0; j < merged.size(); j++) {
			if (j > 0) {
				output += ",";
			}
			output += merged[j].to_json();
		}
		output += "]";
		result_data[i] = StringVector::AddString(result, output);
	}
}

// =====================================================================
// Ratio UDFs (5)
// =====================================================================

// Helper macro for ratio functions returning DOUBLE
#define DEFINE_RATIO_DOUBLE_UDF(FuncName, cql_fn)                                                                      \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat r_data;                                                                                    \
		args.data[0].ToUnifiedFormat(count, r_data);                                                                   \
		auto r_vals = UnifiedVectorFormat::GetData<string_t>(r_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<double>(result);                                                        \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto idx = r_data.sel->get_index(i);                                                                       \
			if (!r_data.validity.RowIsValid(idx)) {                                                                    \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto val = cql_fn(r_vals[idx].GetString());                                                                \
			if (val.has_value()) {                                                                                     \
				result_data[i] = val.value();                                                                          \
			} else {                                                                                                   \
				result_mask.SetInvalid(i);                                                                             \
			}                                                                                                          \
		}                                                                                                              \
	}

// Helper macro for ratio functions returning VARCHAR
#define DEFINE_RATIO_STR_UDF(FuncName, cql_fn)                                                                         \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                    \
		idx_t count = args.size();                                                                                     \
		UnifiedVectorFormat r_data;                                                                                    \
		args.data[0].ToUnifiedFormat(count, r_data);                                                                   \
		auto r_vals = UnifiedVectorFormat::GetData<string_t>(r_data);                                                  \
		result.SetVectorType(VectorType::FLAT_VECTOR);                                                                 \
		auto result_data = fhir4ds_compat::data<string_t>(result);                                                      \
		auto &result_mask = fhir4ds_compat::validity(result);                                                              \
		for (idx_t i = 0; i < count; i++) {                                                                            \
			auto idx = r_data.sel->get_index(i);                                                                       \
			if (!r_data.validity.RowIsValid(idx)) {                                                                    \
				result_mask.SetInvalid(i);                                                                             \
				continue;                                                                                              \
			}                                                                                                          \
			auto val = cql_fn(r_vals[idx].GetString());                                                                \
			if (val.has_value()) {                                                                                     \
				result_data[i] = StringVector::AddString(result, val.value());                                         \
			} else {                                                                                                   \
				result_mask.SetInvalid(i);                                                                             \
			}                                                                                                          \
		}                                                                                                              \
	}

DEFINE_RATIO_DOUBLE_UDF(RatioNumeratorValueFunc, cql::ratio_numerator_value)
DEFINE_RATIO_DOUBLE_UDF(RatioDenominatorValueFunc, cql::ratio_denominator_value)
DEFINE_RATIO_DOUBLE_UDF(RatioValueFunc, cql::ratio_value)
DEFINE_RATIO_STR_UDF(RatioNumeratorUnitFunc, cql::ratio_numerator_unit)
DEFINE_RATIO_STR_UDF(RatioDenominatorUnitFunc, cql::ratio_denominator_unit)
DEFINE_RATIO_STR_UDF(RatioToStringFunc, cql::ratio_to_string)

// ratioCompare(left VARCHAR, right VARCHAR, op VARCHAR) → BOOLEAN (3VL)
static void RatioCompareFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat l_data, r_data, o_data;
	args.data[0].ToUnifiedFormat(count, l_data);
	args.data[1].ToUnifiedFormat(count, r_data);
	args.data[2].ToUnifiedFormat(count, o_data);
	auto l_vals = UnifiedVectorFormat::GetData<string_t>(l_data);
	auto r_vals = UnifiedVectorFormat::GetData<string_t>(r_data);
	auto o_vals = UnifiedVectorFormat::GetData<string_t>(o_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto l_idx = l_data.sel->get_index(i);
		auto r_idx = r_data.sel->get_index(i);
		auto o_idx = o_data.sel->get_index(i);
		if (!o_data.validity.RowIsValid(o_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		// Python null_handling="special": NULL ratio operands arrive as
		// None and hit the semantic null branches (None ~ None == true).
		// Map SQL NULL ratio text to the empty-string null sentinel.
		std::string l_text = l_data.validity.RowIsValid(l_idx) ? l_vals[l_idx].GetString() : std::string();
		std::string r_text = r_data.validity.RowIsValid(r_idx) ? r_vals[r_idx].GetString() : std::string();
		auto val = cql::ratio_compare(l_text, r_text, o_vals[o_idx].GetString());
		if (val.has_value()) {
			result_data[i] = val.value();
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// =====================================================================
// Quantity UDFs (7)
// =====================================================================

// parseQuantity(VARCHAR) → VARCHAR
static void ParseQuantityFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	using namespace duckdb_yyjson; // NOLINT
	idx_t count = args.size();
	UnifiedVectorFormat q_data;
	args.data[0].ToUnifiedFormat(count, q_data);
	auto q_vals = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = q_data.sel->get_index(i);
		if (!q_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string q_str = q_vals[idx].GetString();
		if (q_str.empty()) {
			result_mask.SetInvalid(i);
			continue;
		}
		// Lenient parse: accept even if "value" is missing (match Python behavior)
		yyjson_doc *doc = yyjson_read(q_str.c_str(), q_str.size(), 0);
		if (!doc) {
			result_mask.SetInvalid(i);
			continue;
		}
		yyjson_val *root = yyjson_doc_get_root(doc);
		if (!root || !yyjson_is_obj(root)) {
			yyjson_doc_free(doc);
			result_mask.SetInvalid(i);
			continue;
		}
		// Build normalized JSON output
		yyjson_mut_doc *out_doc = yyjson_mut_doc_new(NULL);
		if (!out_doc) {
			result_mask.SetInvalid(i);
			yyjson_doc_free(doc);
			continue;
		}
		yyjson_mut_val *out_root = yyjson_mut_obj(out_doc);
		if (!out_root) {
			yyjson_mut_doc_free(out_doc);
			result_mask.SetInvalid(i);
			yyjson_doc_free(doc);
			continue;
		}
		yyjson_mut_doc_set_root(out_doc, out_root);

		yyjson_val *val = yyjson_obj_get(root, "value");
		if (val && yyjson_is_num(val)) {
			yyjson_mut_obj_add_real(out_doc, out_root, "value", yyjson_get_num(val));
		} else {
			yyjson_mut_obj_add_null(out_doc, out_root, "value");
		}

		// code: try "code" then "unit"
		yyjson_val *code_val = yyjson_obj_get(root, "code");
		yyjson_val *unit_val = yyjson_obj_get(root, "unit");
		if (code_val && yyjson_is_str(code_val)) {
			yyjson_mut_obj_add_strcpy(out_doc, out_root, "code", yyjson_get_str(code_val));
		} else if (unit_val && yyjson_is_str(unit_val)) {
			yyjson_mut_obj_add_strcpy(out_doc, out_root, "code", yyjson_get_str(unit_val));
		}

		// system
		yyjson_val *sys_val = yyjson_obj_get(root, "system");
		if (sys_val && yyjson_is_str(sys_val)) {
			yyjson_mut_obj_add_strcpy(out_doc, out_root, "system", yyjson_get_str(sys_val));
		} else {
			yyjson_mut_obj_add_str(out_doc, out_root, "system", "http://unitsofmeasure.org");
		}

		// Preserve "unit" field in output (Python compat: CQL SQL checks fhirpath_text(parse_quantity(...), 'unit'))
		if (unit_val && yyjson_is_str(unit_val)) {
			yyjson_mut_obj_add_strcpy(out_doc, out_root, "unit", yyjson_get_str(unit_val));
		} else if (code_val && yyjson_is_str(code_val)) {
			yyjson_mut_obj_add_strcpy(out_doc, out_root, "unit", yyjson_get_str(code_val));
		}

		char *json_out = yyjson_mut_write(out_doc, 0, NULL);
		if (json_out) {
			result_data[i] = StringVector::AddString(result, json_out);
			free(json_out);
		} else {
			result_mask.SetInvalid(i);
		}
		yyjson_mut_doc_free(out_doc);
		yyjson_doc_free(doc);
	}
}

// quantityValue(VARCHAR) → DOUBLE
static void QuantityValueFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q_data;
	args.data[0].ToUnifiedFormat(count, q_data);
	auto q_vals = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = q_data.sel->get_index(i);
		if (!q_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto val = cql::quantity_value_fn(q_vals[idx].GetString());
		if (val.has_value()) {
			result_data[i] = val.value();
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// quantityUnit(VARCHAR) → VARCHAR
static void QuantityUnitFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q_data;
	args.data[0].ToUnifiedFormat(count, q_data);
	auto q_vals = UnifiedVectorFormat::GetData<string_t>(q_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = q_data.sel->get_index(i);
		if (!q_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto val = cql::quantity_unit_fn(q_vals[idx].GetString());
		if (val.has_value()) {
			result_data[i] = StringVector::AddString(result, val.value());
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// quantityCompare(VARCHAR, VARCHAR, VARCHAR) → BOOLEAN
static void QuantityCompareFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q1_data, q2_data, op_data;
	args.data[0].ToUnifiedFormat(count, q1_data);
	args.data[1].ToUnifiedFormat(count, q2_data);
	args.data[2].ToUnifiedFormat(count, op_data);
	auto q1_vals = UnifiedVectorFormat::GetData<string_t>(q1_data);
	auto q2_vals = UnifiedVectorFormat::GetData<string_t>(q2_data);
	auto op_vals = UnifiedVectorFormat::GetData<string_t>(op_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto i1 = q1_data.sel->get_index(i);
		auto i2 = q2_data.sel->get_index(i);
		auto i3 = op_data.sel->get_index(i);
		if (!q1_data.validity.RowIsValid(i1) || !q2_data.validity.RowIsValid(i2) ||
		    !op_data.validity.RowIsValid(i3)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto val = cql::quantity_compare(q1_vals[i1].GetString(), q2_vals[i2].GetString(), op_vals[i3].GetString());
		if (val.has_value()) {
			result_data[i] = val.value();
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// quantityAdd(VARCHAR, VARCHAR) → VARCHAR
static void QuantityAddFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q1_data, q2_data;
	args.data[0].ToUnifiedFormat(count, q1_data);
	args.data[1].ToUnifiedFormat(count, q2_data);
	auto q1_vals = UnifiedVectorFormat::GetData<string_t>(q1_data);
	auto q2_vals = UnifiedVectorFormat::GetData<string_t>(q2_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto i1 = q1_data.sel->get_index(i);
		auto i2 = q2_data.sel->get_index(i);
		if (!q1_data.validity.RowIsValid(i1) || !q2_data.validity.RowIsValid(i2)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto val = cql::quantity_add(q1_vals[i1].GetString(), q2_vals[i2].GetString());
		if (val.has_value()) {
			result_data[i] = StringVector::AddString(result, val.value());
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// quantitySubtract(VARCHAR, VARCHAR) → VARCHAR
static void QuantitySubtractFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q1_data, q2_data;
	args.data[0].ToUnifiedFormat(count, q1_data);
	args.data[1].ToUnifiedFormat(count, q2_data);
	auto q1_vals = UnifiedVectorFormat::GetData<string_t>(q1_data);
	auto q2_vals = UnifiedVectorFormat::GetData<string_t>(q2_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto i1 = q1_data.sel->get_index(i);
		auto i2 = q2_data.sel->get_index(i);
		if (!q1_data.validity.RowIsValid(i1) || !q2_data.validity.RowIsValid(i2)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto val = cql::quantity_subtract(q1_vals[i1].GetString(), q2_vals[i2].GetString());
		if (val.has_value()) {
			result_data[i] = StringVector::AddString(result, val.value());
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// quantityConvert(VARCHAR, VARCHAR) → VARCHAR
static void QuantityConvertFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat q_data, unit_data;
	args.data[0].ToUnifiedFormat(count, q_data);
	args.data[1].ToUnifiedFormat(count, unit_data);
	auto q_vals = UnifiedVectorFormat::GetData<string_t>(q_data);
	auto unit_vals = UnifiedVectorFormat::GetData<string_t>(unit_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto i1 = q_data.sel->get_index(i);
		auto i2 = unit_data.sel->get_index(i);
		if (!q_data.validity.RowIsValid(i1) || !unit_data.validity.RowIsValid(i2)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto val = cql::quantity_convert(q_vals[i1].GetString(), unit_vals[i2].GetString());
		if (val.has_value()) {
			result_data[i] = StringVector::AddString(result, val.value());
		} else {
			result_mask.SetInvalid(i);
		}
	}
}

// =====================================================================
// List UDFs (3)
// =====================================================================

static std::string ValueToPublicVarchar(const Value &value) {
	if (value.IsNull()) {
		return "";
	}
	switch (value.type().id()) {
	case LogicalTypeId::BOOLEAN:
		return value.GetValue<bool>() ? "true" : "false";
	case LogicalTypeId::VARCHAR:
		return value.GetValue<std::string>();
	default:
		return value.ToString();
	}
}

// SingletonFrom(VARCHAR[]) → VARCHAR
static void SingletonFromFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<string_t>(child_data);

	for (idx_t i = 0; i < count; i++) {
		auto idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto &entry = list_entries[idx];
		if (entry.length == 0) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (entry.length != 1) {
			throw InvalidInputException("SingletonFrom: Expected a list with at most one element");
		}

		auto child_idx = child_data.sel->get_index(entry.offset);
		if (!child_data.validity.RowIsValid(child_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, child_vals[child_idx]);
	}
}

// SingletonFrom(LIST<ANY>) → VARCHAR
static void SingletonFromAnyListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		if (list_val.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto &children = ListValue::GetChildren(list_val);
		if (children.empty()) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (children.size() != 1) {
			throw InvalidInputException("SingletonFrom: Expected a list with at most one element");
		}
		if (children[0].IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, ValueToPublicVarchar(children[0]));
	}
}

// ElementAt(VARCHAR[], BIGINT) → VARCHAR
static void ElementAtFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data, idx_data;
	list_vec.ToUnifiedFormat(count, list_data);
	args.data[1].ToUnifiedFormat(count, idx_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto idx_vals = UnifiedVectorFormat::GetData<int64_t>(idx_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<string_t>(child_data);

	for (idx_t i = 0; i < count; i++) {
		auto li = list_data.sel->get_index(i);
		auto ii = idx_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(li) || !idx_data.validity.RowIsValid(ii)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto &entry = list_entries[li];
		int64_t index = idx_vals[ii];

		// CQL uses 0-based indexing; handle negative indices
		if (index < 0) {
			index = static_cast<int64_t>(entry.length) + index;
		}

		if (index < 0 || static_cast<uint64_t>(index) >= entry.length) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto child_idx = child_data.sel->get_index(entry.offset + static_cast<idx_t>(index));
		if (!child_data.validity.RowIsValid(child_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, child_vals[child_idx]);
	}
}

// ElementAt(LIST<ANY>, BIGINT) → VARCHAR
static void ElementAtAnyListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto list_val = args.data[0].GetValue(i);
		auto index_val = args.data[1].GetValue(i);
		if (list_val.IsNull() || index_val.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto &children = ListValue::GetChildren(list_val);
		int64_t index = index_val.GetValue<int64_t>();
		if (index < 0) {
			index = static_cast<int64_t>(children.size()) + index;
		}
		if (index < 0 || static_cast<uint64_t>(index) >= children.size()) {
			result_mask.SetInvalid(i);
			continue;
		}

		const auto &child = children[static_cast<idx_t>(index)];
		if (child.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, ValueToPublicVarchar(child));
	}
}

// jsonConcat(VARCHAR, VARCHAR) → VARCHAR[]
static void JsonConcatFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);

	auto &result_mask = fhir4ds_compat::validity(result);

	// Collect offsets and push values first, then write list_entries
	// to avoid stale pointer after ListVector::PushBack reallocation
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_null(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto bi = b_data.sel->get_index(i);
		bool a_valid = a_data.validity.RowIsValid(ai);
		bool b_valid = b_data.validity.RowIsValid(bi);

		if (!a_valid && !b_valid) {
			row_offsets[i] = total_size;
			row_counts[i] = 0;
			row_null[i] = true;
			continue;
		}

		row_offsets[i] = total_size;
		idx_t entry_count = 0;
		if (a_valid) {
			ListVector::PushBack(result, Value(a_vals[ai].GetString()));
			entry_count++;
		}
		if (b_valid) {
			ListVector::PushBack(result, Value(b_vals[bi].GetString()));
			entry_count++;
		}

		row_counts[i] = entry_count;
		total_size += entry_count;
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
		if (row_null[i]) {
			result_mask.SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

static idx_t AppendAnyValueAsStringList(Vector &result, const Value &value) {
	if (value.IsNull()) {
		return 0;
	}
	if (value.type().id() == LogicalTypeId::LIST) {
		idx_t appended = 0;
		auto &children = ListValue::GetChildren(value);
		for (const auto &child : children) {
			if (child.IsNull()) {
				ListVector::PushBack(result, Value(LogicalType::VARCHAR));
			} else {
				ListVector::PushBack(result, Value(ValueToPublicVarchar(child)));
			}
			appended++;
		}
		return appended;
	}
	ListVector::PushBack(result, Value(ValueToPublicVarchar(value)));
	return 1;
}

// jsonConcat(ANY, ANY) → VARCHAR[]
static void JsonConcatAnyFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();

	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_null(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto left = args.data[0].GetValue(i);
		auto right = args.data[1].GetValue(i);

		row_offsets[i] = total_size;
		if (left.IsNull() && right.IsNull()) {
			row_counts[i] = 0;
			row_null[i] = true;
			continue;
		}
		idx_t entry_count = 0;
		entry_count += AppendAnyValueAsStringList(result, left);
		entry_count += AppendAnyValueAsStringList(result, right);
		row_counts[i] = entry_count;
		total_size += entry_count;
	}

	auto &result_mask = fhir4ds_compat::validity(result);
	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
		if (row_null[i]) {
			result_mask.SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

static idx_t AppendStringList(Vector &result, UnifiedVectorFormat &list_data, UnifiedVectorFormat &child_data,
                              const list_entry_t *list_entries, const string_t *child_vals, idx_t list_index) {
	auto &entry = list_entries[list_index];
	idx_t appended = 0;
	for (idx_t j = 0; j < entry.length; j++) {
		auto child_idx = child_data.sel->get_index(entry.offset + j);
		if (child_data.validity.RowIsValid(child_idx)) {
			ListVector::PushBack(result, Value(child_vals[child_idx].GetString()));
			appended++;
		}
	}
	return appended;
}

// jsonConcat(VARCHAR[], VARCHAR[]) → VARCHAR[]
static void JsonConcatListListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	auto &a_vec = args.data[0];
	auto &b_vec = args.data[1];
	UnifiedVectorFormat a_data, b_data;
	a_vec.ToUnifiedFormat(count, a_data);
	b_vec.ToUnifiedFormat(count, b_data);
	auto a_entries = UnifiedVectorFormat::GetData<list_entry_t>(a_data);
	auto b_entries = UnifiedVectorFormat::GetData<list_entry_t>(b_data);

	auto &a_child_vec = ListVector::GetEntry(a_vec);
	auto &b_child_vec = ListVector::GetEntry(b_vec);
	UnifiedVectorFormat a_child_data, b_child_data;
	a_child_vec.ToUnifiedFormat(ListVector::GetListSize(a_vec), a_child_data);
	b_child_vec.ToUnifiedFormat(ListVector::GetListSize(b_vec), b_child_data);
	auto a_child_vals = UnifiedVectorFormat::GetData<string_t>(a_child_data);
	auto b_child_vals = UnifiedVectorFormat::GetData<string_t>(b_child_data);

	auto &result_mask = fhir4ds_compat::validity(result);
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_null(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto bi = b_data.sel->get_index(i);
		bool a_valid = a_data.validity.RowIsValid(ai);
		bool b_valid = b_data.validity.RowIsValid(bi);
		row_offsets[i] = total_size;
		if (!a_valid && !b_valid) {
			row_counts[i] = 0;
			row_null[i] = true;
			continue;
		}
		idx_t entry_count = 0;
		if (a_valid) {
			entry_count += AppendStringList(result, a_data, a_child_data, a_entries, a_child_vals, ai);
		}
		if (b_valid) {
			entry_count += AppendStringList(result, b_data, b_child_data, b_entries, b_child_vals, bi);
		}
		row_counts[i] = entry_count;
		total_size += entry_count;
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
		if (row_null[i]) {
			result_mask.SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

// jsonConcat(VARCHAR[], VARCHAR) → VARCHAR[]
static void JsonConcatListScalarFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data, scalar_data;
	list_vec.ToUnifiedFormat(count, list_data);
	args.data[1].ToUnifiedFormat(count, scalar_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto scalar_vals = UnifiedVectorFormat::GetData<string_t>(scalar_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<string_t>(child_data);

	auto &result_mask = fhir4ds_compat::validity(result);
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_null(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto li = list_data.sel->get_index(i);
		auto si = scalar_data.sel->get_index(i);
		bool list_valid = list_data.validity.RowIsValid(li);
		bool scalar_valid = scalar_data.validity.RowIsValid(si);
		row_offsets[i] = total_size;
		if (!list_valid && !scalar_valid) {
			row_counts[i] = 0;
			row_null[i] = true;
			continue;
		}
		idx_t entry_count = 0;
		if (list_valid) {
			entry_count += AppendStringList(result, list_data, child_data, list_entries, child_vals, li);
		}
		if (scalar_valid) {
			ListVector::PushBack(result, Value(scalar_vals[si].GetString()));
			entry_count++;
		}
		row_counts[i] = entry_count;
		total_size += entry_count;
	}

	auto result_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		result_entries[i] = {row_offsets[i], row_counts[i]};
		if (row_null[i]) {
			result_mask.SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

// jsonConcat(VARCHAR, VARCHAR[]) → VARCHAR[]
static void JsonConcatScalarListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat scalar_data, list_data;
	args.data[0].ToUnifiedFormat(count, scalar_data);
	auto &list_vec = args.data[1];
	list_vec.ToUnifiedFormat(count, list_data);
	auto scalar_vals = UnifiedVectorFormat::GetData<string_t>(scalar_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<string_t>(child_data);

	auto &result_mask = fhir4ds_compat::validity(result);
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_null(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto si = scalar_data.sel->get_index(i);
		auto li = list_data.sel->get_index(i);
		bool scalar_valid = scalar_data.validity.RowIsValid(si);
		bool list_valid = list_data.validity.RowIsValid(li);
		row_offsets[i] = total_size;
		if (!scalar_valid && !list_valid) {
			row_counts[i] = 0;
			row_null[i] = true;
			continue;
		}
		idx_t entry_count = 0;
		if (scalar_valid) {
			ListVector::PushBack(result, Value(scalar_vals[si].GetString()));
			entry_count++;
		}
		if (list_valid) {
			entry_count += AppendStringList(result, list_data, child_data, list_entries, child_vals, li);
		}
		row_counts[i] = entry_count;
		total_size += entry_count;
	}

	auto result_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		result_entries[i] = {row_offsets[i], row_counts[i]};
		if (row_null[i]) {
			result_mask.SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

// =====================================================================
// Registration helper
// =====================================================================
static void RegisterSpecialScalar(ExtensionLoader &loader, const std::string &name,
                                  const vector<LogicalType> &args, const LogicalType &ret,
                                  scalar_function_t func) {
	auto sf = ScalarFunction(CQL_FN_IDENTIFIER(name), args, ret, func);
	sf.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);
	// DuckDB 2.0 rethrows any execution error from a scalar function that is
	// not marked fallible as an INTERNAL error and invalidates the database
	// (ThrowNonFallibleFunctionError). The sanctioned throwing paths
	// (SingletonFrom on a multi-element list, interval width/size, inverted
	// bounds, range validation, ...) are caller-facing InvalidInput errors, so
	// every CQL scalar is fallible. 1.5.x has the same setter and ignores it.
	sf.SetFallible();
	loader.RegisterFunction(sf);
}

// =====================================================================
// Boundary UDFs — HighBoundary, LowBoundary, CQLPrecision,
// cqlTimezoneOffset, predecessorOf, successorOf
// =====================================================================

// FHIR4-57: shortest round-trip decimal text for a binary64 argument.
//
// The boundary helpers derive the "authored" digits of their argument from its
// text, so rendering a DOUBLE at a fixed 17 significant digits injects binary64
// noise into the boundary: 1.58888 renders as "1.5888800000000001", whose high
// boundary at precision 8 is 1.58888000 instead of the authored 1.58888999
// (official fixture HighBoundaryNullPrecision). DuckDB's DOUBLE->VARCHAR cast —
// and Python's str(), which is what the desktop Python UDFs see for a Decimal
// argument — use the shortest representation that round-trips.
static std::string shortest_double_text(double value) {
	if (!std::isfinite(value)) {
		std::ostringstream oss;
		oss << value;
		return oss.str();
	}
	for (int precision = 1; precision <= 17; precision++) {
		std::ostringstream oss;
		oss << std::setprecision(precision) << value;
		std::string text = oss.str();
		char *end = NULL;
		double parsed = std::strtod(text.c_str(), &end);
		if (end != text.c_str() && *end == '\0' && parsed == value) {
			return text;
		}
	}
	std::ostringstream oss;
	oss << std::setprecision(17) << value;
	return oss.str();
}

// FHIR4-57: a NULL precision argument is the spec/signature DEFAULT precision
// (the same one the one-argument overload applies — CQL §22.10/§22.14 and the
// reference HighBoundaryEvaluator/LowBoundaryEvaluator signatures), never an
// unknown result. The Python authority implements this as
// ``precision is None -> _default_boundary_precision(value)``.
static cql::Optional<int64_t> boundary_precision_or_default(
    const UnifiedVectorFormat &p_data, idx_t p_idx, const std::string &value) {
	if (p_data.validity.RowIsValid(p_idx)) {
		return cql::Optional<int64_t>(UnifiedVectorFormat::GetData<int64_t>(p_data)[p_idx]);
	}
	return cql::default_boundary_precision(value);
}

DEFINE_ONE_STR_STR_UDF(HighBoundaryFunc1, {
	auto prec = cql::default_boundary_precision(a_str);
	if (!prec) { result_mask.SetInvalid(i); continue; }
	auto res = cql::high_boundary(a_str, static_cast<int>(*prec));
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

static void HighBoundaryFunc2(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, p_data);

	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);

		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string val = a_vals[a_idx].GetString();
		auto prec = boundary_precision_or_default(p_data, p_idx, val);
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto res = cql::high_boundary(val, static_cast<int>(*prec));
		if (!res) { result_mask.SetInvalid(i); continue; }
		result_data[i] = StringVector::AddString(result, *res);
	}
}

// QA-D22-009: an Integer or Long argument used to bind to the DOUBLE
// overload, which cannot carry the digits of 9223372036854775807
// (HighBoundary(9223372036854775807L) answered 9223372036854776000.00000000
// and LowBoundary(-9223372036854775808L, 0) a DOUBLE).  The boundary helpers
// derive the result from the AUTHORED digits, so an integer argument is read
// as exact text and answered as text, like the VARCHAR overload and the
// Python authority (9223372036854775807.99999999).
template <bool High, bool WithPrecision>
static void BoundaryBigIntFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	if (WithPrecision) {
		args.data[1].ToUnifiedFormat(count, p_data);
	}
	auto a_vals = UnifiedVectorFormat::GetData<int64_t>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string text = std::to_string(a_vals[ai]);
		auto prec = cql::default_boundary_precision(text);
		if (WithPrecision) {
			prec = boundary_precision_or_default(p_data, p_data.sel->get_index(i), text);
		}
		if (!prec) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto out = High ? cql::high_boundary(text, static_cast<int>(*prec))
		                : cql::low_boundary(text, static_cast<int>(*prec));
		if (!out) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *out);
	}
}

DEFINE_ONE_STR_STR_UDF(LowBoundaryFunc1, {
	auto prec = cql::default_boundary_precision(a_str);
	if (!prec) { result_mask.SetInvalid(i); continue; }
	auto res = cql::low_boundary(a_str, static_cast<int>(*prec));
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

static void LowBoundaryFunc2(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, p_data);

	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto p_idx = p_data.sel->get_index(i);

		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		std::string val = a_vals[a_idx].GetString();
		auto prec = boundary_precision_or_default(p_data, p_idx, val);
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto res = cql::low_boundary(val, static_cast<int>(*prec));
		if (!res) { result_mask.SetInvalid(i); continue; }
		result_data[i] = StringVector::AddString(result, *res);
	}
}

static void HighBoundaryDoubleFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, p_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto pi = p_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string text = shortest_double_text(a_vals[ai]);
		auto prec = boundary_precision_or_default(p_data, pi, text);
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto out = cql::high_boundary(text, static_cast<int>(*prec));
		if (!out) { result_mask.SetInvalid(i); continue; }
		result_data[i] = std::stod(*out);
	}
}

static void HighBoundaryDoubleFunc1(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string text = shortest_double_text(a_vals[ai]);
		auto out = cql::high_boundary(text, 8);
		if (!out) { result_mask.SetInvalid(i); continue; }
		result_data[i] = std::stod(*out);
	}
}

static void LowBoundaryDoubleFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, p_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		auto pi = p_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string text = shortest_double_text(a_vals[ai]);
		auto prec = boundary_precision_or_default(p_data, pi, text);
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto out = cql::low_boundary(text, static_cast<int>(*prec));
		if (!out) { result_mask.SetInvalid(i); continue; }
		result_data[i] = std::stod(*out);
	}
}

static void LowBoundaryDoubleFunc1(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string text = shortest_double_text(a_vals[ai]);
		auto out = cql::low_boundary(text, 8);
		if (!out) { result_mask.SetInvalid(i); continue; }
		result_data[i] = std::stod(*out);
	}
}

DEFINE_ONE_STR_STR_UDF(PredecessorOfFunc, {
	auto res = cql::predecessor_of(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(SuccessorOfFunc, {
	auto res = cql::successor_of(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

static void PredecessorOfBigIntFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<int64_t>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) { result_mask.SetInvalid(i); continue; }
		if (a_vals[ai] == std::numeric_limits<int64_t>::min()) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = a_vals[ai] - 1;
	}
}

static void SuccessorOfBigIntFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<int64_t>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) { result_mask.SetInvalid(i); continue; }
		if (a_vals[ai] == std::numeric_limits<int64_t>::max()) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = a_vals[ai] + 1;
	}
}

// Recover the authored decimal scale of a DOUBLE operand the same way the
// Python authority does (udf/math.py _step_value): Decimal(str(x)). Python's
// str() renders the shortest round-trip form and ALWAYS keeps one fractional
// digit for integral floats ("2.0"), so an integral double has scale 1
// (step 0.1) and a non-integral one uses its natural digit count. The flat
// 1e-8 step only applies when the authored scale is 0 (CQL 2.0
// PredecessorOf1DPrecision pins predecessor of 1.0 -> 0.9).
static int64_t python_double_decimal_scale(double v) {
	if (std::isnan(v) || std::isinf(v)) return -1;
	char buf[64];
	for (int prec = 1; prec <= 17; prec++) {
		std::snprintf(buf, sizeof(buf), "%.*g", prec, v);
		if (std::strtod(buf, nullptr) == v) break;
	}
	std::string text(buf);
	size_t e_pos = text.find_first_of("eE");
	int64_t mantissa_scale = 0;
	if (e_pos != std::string::npos) {
		// Scientific form (Python Decimal('1e-05') has exponent -5):
		// scale = mantissa fractional digits - exponent.
		int64_t exponent = std::strtoll(text.c_str() + e_pos + 1, nullptr, 10);
		size_t dot_pos = text.find('.');
		int64_t frac = (dot_pos == std::string::npos || dot_pos > e_pos)
		                   ? 0
		                   : static_cast<int64_t>(e_pos - dot_pos - 1);
		mantissa_scale = frac - exponent;
	} else {
		size_t dot_pos = text.find('.');
		mantissa_scale = (dot_pos == std::string::npos)
		                     ? 0
		                     : static_cast<int64_t>(text.size() - dot_pos - 1);
	}
	if (mantissa_scale <= 0) {
		// Python str() of an integral double is "2.0" — Decimal scale 1.
		return 1;
	}
	return mantissa_scale;
}

static void PredecessorOfDoubleFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) { result_mask.SetInvalid(i); continue; }
		double v = a_vals[ai];
		if (v <= -1e20) { result_mask.SetInvalid(i); continue; }
		int64_t scale = python_double_decimal_scale(v);
		if (scale < 0) { result_mask.SetInvalid(i); continue; }
		double step = scale > 0 ? std::pow(10.0, -static_cast<double>(scale)) : 1e-8;
		result_data[i] = v - step;
	}
}

static void SuccessorOfDoubleFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) { result_mask.SetInvalid(i); continue; }
		double v = a_vals[ai];
		if (v >= 1e20) { result_mask.SetInvalid(i); continue; }
		int64_t scale = python_double_decimal_scale(v);
		if (scale < 0) { result_mask.SetInvalid(i); continue; }
		double step = scale > 0 ? std::pow(10.0, -static_cast<double>(scale)) : 1e-8;
		result_data[i] = v + step;
	}
}

// --- DECIMAL operands of the ordinal helpers -----------------------------
//
// The translator emits `predecessorOf(1.00000000)`, a DECIMAL(9,8) literal
// (and `HighBoundary(1.00000000, 8)` likewise). The DOUBLE overloads above
// cannot carry the authored scale: 1.00000000 read as a double is "1", so
// the step fell back to 0.1 (predecessor 0.9) and the high boundary to
// 1.99999999. The overloads below take the DECIMAL as it is typed - the
// declared scale is the authored precision the Python authority reads from
// `Decimal.as_tuple().exponent` (udf/math.py `_decimal_step`) - and work on
// the unscaled integer, never on a binary64.

// DuckDB stores DECIMAL(width, scale) as int16 (width <= 4), int32 (<= 9),
// int64 (<= 18) or hugeint_t (two's complement, layout-compatible with
// __int128 - see CqlDivideFunc).
static __int128 decimal_units_at(const UnifiedVectorFormat &data, idx_t index, uint8_t width) {
	if (width <= 4) {
		return UnifiedVectorFormat::GetData<int16_t>(data)[index];
	}
	if (width <= 9) {
		return UnifiedVectorFormat::GetData<int32_t>(data)[index];
	}
	if (width <= 18) {
		return UnifiedVectorFormat::GetData<int64_t>(data)[index];
	}
	const hugeint_t &value = UnifiedVectorFormat::GetData<hugeint_t>(data)[index];
	return (static_cast<__int128>(value.upper) << 64) | static_cast<__int128>(value.lower);
}

static void write_decimal_units(Vector &result, idx_t index, uint8_t width, __int128 units) {
	if (width <= 4) {
		fhir4ds_compat::data<int16_t>(result)[index] = static_cast<int16_t>(units);
	} else if (width <= 9) {
		fhir4ds_compat::data<int32_t>(result)[index] = static_cast<int32_t>(units);
	} else if (width <= 18) {
		fhir4ds_compat::data<int64_t>(result)[index] = static_cast<int64_t>(units);
	} else {
		memcpy(&fhir4ds_compat::data<hugeint_t>(result)[index], &units, sizeof(__int128));
	}
}

// One integer digit more than the operand, so a step that carries fits
// (predecessor of DECIMAL(9,8) -9.99999999 is -10.00000000). A scale of 0
// steps by 10^-8, so the result then carries 8 fractional digits.
static LogicalType decimal_step_result_type(const LogicalType &operand) {
	const idx_t width = DecimalType::GetWidth(operand);
	const int scale = static_cast<int>(DecimalType::GetScale(operand));
	const int result_scale = scale > 0 ? scale : 8;
	const idx_t result_width =
	    MinValue<idx_t>(38, width + static_cast<idx_t>(result_scale - scale) + 1);
	return LogicalType::DECIMAL(result_width, result_scale);
}

template <int Direction>
static void DecimalStepFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	const auto &operand_type = args.data[0].GetType();
	const auto &result_type = result.GetType();
	const uint8_t operand_width = DecimalType::GetWidth(operand_type);
	const uint8_t result_width = DecimalType::GetWidth(result_type);
	const int scale = static_cast<int>(DecimalType::GetScale(operand_type));

	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(ai)) { result_mask.SetInvalid(i); continue; }
		cql::DecimalUnits operand = {decimal_units_at(a_data, ai, operand_width), scale};
		auto stepped = cql::decimal_units_step(operand, Direction);
		// A step that leaves the CQL Decimal range is null (§6 Arithmetic
		// Operators header); so is one that no DECIMAL(38, scale) can hold.
		if (!stepped || !cql::decimal_units_fit(stepped->units, result_width)) {
			result_mask.SetInvalid(i);
			continue;
		}
		write_decimal_units(result, i, result_width, stepped->units);
	}
}

// The overloads are declared with the type family alone (LogicalTypeId::DECIMAL
// has no width or scale), and the bind-time callback writes the operand's own
// DECIMAL(w,s) into the bound argument type. The two ABIs need different
// halves of that:
//   * 2.0.1 resolves the incomplete parameter itself before `resolve_types`
//     (function_binder.cpp ResolveIncompleteArgumentTypes); writing it again
//     is the explicit form of what DuckDB's own decimal functions do
//     (arithmetic.cpp ResolveDecimalArithmeticTypes).
//   * 1.5.6 has no such step: after `bind`, CastToFunctionArguments
//     (function_binder.cpp) casts DECIMAL(w,s) to whatever `arguments[0]`
//     says. Left incomplete, that cast has no physical type and no scale
//     info (types.cpp DecimalType::GetScale) and the call fails; so `bind`
//     must set `arguments[0]` exactly as NopDecimalBind does
//     (arithmetic.cpp: `bound_function.arguments[0] = arguments[0]->return_type`).
// No other type reaches these overloads on either bundled tree: a DECIMAL
// operand scores 0, and every other numeric type scores lower on the BIGINT or
// DOUBLE overload than on DECIMAL (cast_rules.cpp: HUGEINT 104 vs 105, INTEGER
// 101 vs 105, FLOAT/DOUBLE not implicit to DECIMAL). The step overload keeps a
// DOUBLE swap for that unreachable case so a future cast-cost change cannot
// turn a working call into a binder error; the boundary overloads have no
// DOUBLE callback to swap to and fail fast.
#ifdef FHIR4DS_DUCKDB_V2
template <int Direction>
static void ResolveDecimalStep(ResolveScalarFunctionTypesInput &input) {
	auto &bound_function = input.GetBoundFunction();
	const auto &operand_type = input.GetArgumentType(0);
	if (operand_type.id() != LogicalTypeId::DECIMAL) {
		bound_function.GetArguments()[0] = LogicalType::DOUBLE;
		bound_function.SetReturnType(LogicalType::DOUBLE);
		bound_function.SetFunctionCallback(Direction > 0 ? SuccessorOfDoubleFunc : PredecessorOfDoubleFunc);
		return;
	}
	bound_function.GetArguments()[0] = operand_type;
	bound_function.SetReturnType(decimal_step_result_type(operand_type));
}

static void ResolveDecimalBoundary(ResolveScalarFunctionTypesInput &input) {
	auto &bound_function = input.GetBoundFunction();
	const auto &operand_type = input.GetArgumentType(0);
	if (operand_type.id() != LogicalTypeId::DECIMAL) {
		throw InternalException("HighBoundary/LowBoundary DECIMAL overload received a %s operand",
		                        operand_type.ToString());
	}
	bound_function.GetArguments()[0] = operand_type;
}
#else
template <int Direction>
static unique_ptr<FunctionData> BindDecimalStep(ClientContext &context, ScalarFunction &bound_function,
                                                vector<unique_ptr<Expression>> &arguments) {
	const auto &operand_type = arguments[0]->return_type;
	if (operand_type.id() != LogicalTypeId::DECIMAL) {
		bound_function.arguments[0] = LogicalType::DOUBLE;
		bound_function.return_type = LogicalType::DOUBLE;
		bound_function.function = Direction > 0 ? SuccessorOfDoubleFunc : PredecessorOfDoubleFunc;
		return nullptr;
	}
	bound_function.arguments[0] = operand_type;
	bound_function.return_type = decimal_step_result_type(operand_type);
	return nullptr;
}

static unique_ptr<FunctionData> BindDecimalBoundary(ClientContext &context, ScalarFunction &bound_function,
                                                    vector<unique_ptr<Expression>> &arguments) {
	const auto &operand_type = arguments[0]->return_type;
	if (operand_type.id() != LogicalTypeId::DECIMAL) {
		throw InternalException("HighBoundary/LowBoundary DECIMAL overload received a %s operand",
		                        operand_type.ToString());
	}
	bound_function.arguments[0] = operand_type;
	return nullptr;
}
#endif


template <int Direction>
static void RegisterDecimalStepScalar(ExtensionLoader &loader, const char *name) {
	auto sf = ScalarFunction(CQL_FN_IDENTIFIER(name), {LogicalTypeId::DECIMAL}, LogicalTypeId::DECIMAL,
	                         DecimalStepFunc<Direction>);
	sf.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);
	sf.SetFallible(); // see RegisterSpecialScalar
#ifdef FHIR4DS_DUCKDB_V2
	sf.SetResolveTypesCallback(ResolveDecimalStep<Direction>);
#else
	sf.bind = BindDecimalStep<Direction>;
#endif
	loader.RegisterFunction(sf);
}

// HighBoundary / LowBoundary of a DECIMAL: the operand's exact text at its
// declared scale goes through the string helpers (the same text path Python's
// str(Decimal) takes), so DECIMAL(9,8) 1.00000000 has scale 8, not the 0 a
// double would show.
template <bool High, bool HasPrecision>
static void DecimalBoundaryFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	const auto &operand_type = args.data[0].GetType();
	const uint8_t operand_width = DecimalType::GetWidth(operand_type);
	const int scale = static_cast<int>(DecimalType::GetScale(operand_type));

	UnifiedVectorFormat a_data, p_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	if (HasPrecision) {
		args.data[1].ToUnifiedFormat(count, p_data);
	}

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto ai = a_data.sel->get_index(i);
		const idx_t pi = HasPrecision ? p_data.sel->get_index(i) : 0;
		if (!a_data.validity.RowIsValid(ai)) { result_mask.SetInvalid(i); continue; }
		std::string text = cql::decimal_units_text(decimal_units_at(a_data, ai, operand_width), scale);
		auto prec = HasPrecision ? boundary_precision_or_default(p_data, pi, text)
		                         : cql::default_boundary_precision(text);
		if (!prec) { result_mask.SetInvalid(i); continue; }
		auto out = High ? cql::high_boundary(text, static_cast<int>(*prec)) : cql::low_boundary(text, static_cast<int>(*prec));
		if (!out) { result_mask.SetInvalid(i); continue; }
		result_data[i] = StringVector::AddString(result, *out);
	}
}

// Registered with a bind callback: see the DECIMAL-family note above RegisterDecimalStepScalar.
static void RegisterDecimalBoundaryScalar(ExtensionLoader &loader, const char *name, bool high,
                                          bool has_precision) {
	vector<LogicalType> args = {LogicalTypeId::DECIMAL};
	if (has_precision) {
		args.push_back(LogicalType::BIGINT);
	}
	auto sf = ScalarFunction(CQL_FN_IDENTIFIER(name), args, LogicalType::VARCHAR,
	                         high ? (has_precision ? DecimalBoundaryFunc<true, true> : DecimalBoundaryFunc<true, false>)
	                              : (has_precision ? DecimalBoundaryFunc<false, true> : DecimalBoundaryFunc<false, false>));
	sf.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);
	sf.SetFallible(); // see RegisterSpecialScalar
#ifdef FHIR4DS_DUCKDB_V2
	sf.SetResolveTypesCallback(ResolveDecimalBoundary);
#else
	sf.bind = BindDecimalBoundary;
#endif
	loader.RegisterFunction(sf);
}

static void CQLPrecisionFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string val = a_vals[a_idx].GetString();
		auto res = cql::cql_precision(val);
		if (!res) { result_mask.SetInvalid(i); continue; }
		result_data[i] = *res;
	}
}

static void CQLTimezoneOffsetFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string val = a_vals[a_idx].GetString();
		auto res = cql::cql_timezone_offset(val);
		if (!res) { result_mask.SetInvalid(i); continue; }
		result_data[i] = *res;
	}
}

// =====================================================================
// Interval set operation UDFs
// =====================================================================
DEFINE_TWO_STR_STR_UDF(IntervalIntersectFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) { result_mask.SetInvalid(i); continue; }
	auto res = cql::Interval::intersect(*iv1, *iv2);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, res->to_json());
})

DEFINE_TWO_STR_STR_UDF(IntervalUnionFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) { result_mask.SetInvalid(i); continue; }
	auto res = cql::Interval::union_of(*iv1, *iv2);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, res->to_json());
})

DEFINE_TWO_STR_STR_UDF(IntervalExceptFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) { result_mask.SetInvalid(i); continue; }
	auto res = cql::Interval::except_of(*iv1, *iv2);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, res->to_json());
})

DEFINE_TWO_STR_BOOL_UDF(IntervalOnOrAfterFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) { result_mask.SetInvalid(i); continue; }
	auto res = cql::Interval::on_or_after(*iv1, *iv2);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = *res;
})

DEFINE_TWO_STR_BOOL_UDF(IntervalOnOrBeforeFunc, {
	auto iv1 = cql::Interval::parse(a_str);
	auto iv2 = cql::Interval::parse(b_str);
	if (!iv1 || !iv2) { result_mask.SetInvalid(i); continue; }
	auto res = cql::Interval::on_or_before(*iv1, *iv2);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = *res;
})

// =====================================================================
// pointFrom UDF — extract single point from unit interval
// =====================================================================
DEFINE_ONE_STR_STR_UDF(PointFromFunc, {
	auto iv = cql::Interval::parse(a_str);
	if (!iv) { result_mask.SetInvalid(i); continue; }
	auto start = iv->start_string();
	auto end = iv->end_string();
	if (start.empty() || end.empty()) { result_mask.SetInvalid(i); continue; }
	auto start_bound = cql::parse_point_value(start);
	auto end_bound = cql::parse_point_value(end);
	if (!start_bound || !end_bound) { result_mask.SetInvalid(i); continue; }
	int cmp = start_bound->compare(*end_bound);
	if (cmp != 0) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, start);
})

// =====================================================================
// Math UDFs
// =====================================================================
static void MathRoundFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto a_str = a_vals[a_idx].GetString();
		std::string b_str = b_data.validity.RowIsValid(b_idx) ? b_vals[b_idx].GetString() : "0";
		auto res = cql::math_round(a_str, b_str);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *res);
	}
}

DEFINE_TWO_STR_STR_UDF(MathLogFunc, {
	auto res = cql::math_log(a_str, b_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_TWO_STR_STR_UDF(MathPowerFunc, {
	auto res = cql::math_power(a_str, b_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathAbsFunc, {
	auto res = cql::math_abs(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathCeilingFunc, {
	auto res = cql::math_ceiling(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathFloorFunc, {
	auto res = cql::math_floor(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathExpFunc, {
	auto res = cql::math_exp(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathLnFunc, {
	auto res = cql::math_ln(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathSqrtFunc, {
	auto res = cql::math_sqrt(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(MathTruncateFunc, {
	auto res = cql::math_truncate(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

// =====================================================================
// cqlDivide — exact Decimal division at implementation scale 8.
// Returns DECIMAL(38,8); physical representation is hugeint_t (INT128),
// which is layout-compatible with __int128. The Python authority
// (_cql_divide in fhir4ds/cql/duckdb/macros/math.py) returns
// duckdb.decimal_type(38, 8); this C++ port must stay byte-identical on
// every non-NULL result (verified by the differential parity corpus).
// =====================================================================
static void CqlDivideFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<hugeint_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto res = cql::cql_divide_text(a_vals[a_idx].GetString(), b_vals[b_idx].GetString());
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		// magnitude < 10^28, so the scaled integer fits __int128.
		__int128 value = 0;
		for (char c : res->unscaled) {
			value = value * 10 + (c - '0');
		}
		if (res->negative) value = -value;
		memcpy(&result_data[i], &value, sizeof(__int128));
	}
}

// =====================================================================
// CQLMessage(source, condition, code, severity, message) — §22.15.
// Mirrors the desktop SQL macro / Python UDF: source passes through
// unmodified unless condition is TRUE and lower(severity) = 'error',
// then error(COALESCE(code, '') || ': ' || COALESCE(message, '')).
// NULL condition is false (COALESCE(condition, FALSE)); NULL severity
// is never 'error'. DuckDB casts the source argument to VARCHAR at the
// call boundary (the translator emits CQLMessage(5, TRUE, ...) and the
// desktop macro returns the same VARCHAR-transported value).
// =====================================================================
static void CqlMessageFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat src_data, cond_data, code_data, sev_data, msg_data;
	args.data[0].ToUnifiedFormat(count, src_data);
	args.data[1].ToUnifiedFormat(count, cond_data);
	args.data[2].ToUnifiedFormat(count, code_data);
	args.data[3].ToUnifiedFormat(count, sev_data);
	args.data[4].ToUnifiedFormat(count, msg_data);
	auto src_vals = UnifiedVectorFormat::GetData<string_t>(src_data);
	auto cond_vals = UnifiedVectorFormat::GetData<bool>(cond_data);
	auto code_vals = UnifiedVectorFormat::GetData<string_t>(code_data);
	auto sev_vals = UnifiedVectorFormat::GetData<string_t>(sev_data);
	auto msg_vals = UnifiedVectorFormat::GetData<string_t>(msg_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto src_idx = src_data.sel->get_index(i);
		auto cond_idx = cond_data.sel->get_index(i);
		auto code_idx = code_data.sel->get_index(i);
		auto sev_idx = sev_data.sel->get_index(i);
		auto msg_idx = msg_data.sel->get_index(i);

		bool condition = cond_data.validity.RowIsValid(cond_idx) && cond_vals[cond_idx];
		if (condition) {
			bool is_error = false;
			if (sev_data.validity.RowIsValid(sev_idx)) {
				std::string sev = sev_vals[sev_idx].GetString();
				std::transform(sev.begin(), sev.end(), sev.begin(), ::tolower);
				is_error = (sev == "error");
			}
			if (is_error) {
				std::string code = code_data.validity.RowIsValid(code_idx)
				                       ? code_vals[code_idx].GetString()
				                       : "";
				std::string msg = msg_data.validity.RowIsValid(msg_idx)
				                      ? msg_vals[msg_idx].GetString()
				                      : "";
				throw InvalidInputException(code + ": " + msg);
			}
		}
		if (!src_data.validity.RowIsValid(src_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, src_vals[src_idx]);
	}
}

// =====================================================================
// Phase 6: Quantity arithmetic UDFs
// =====================================================================
DEFINE_TWO_STR_STR_UDF(QuantityMultiplyFunc, {
	auto res = cql::quantity_multiply(a_str, b_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_TWO_STR_STR_UDF(QuantityDivideFunc, {
	auto res = cql::quantity_divide(a_str, b_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

// CQL 2.0 Round(Quantity) — value rounds, unit preserved.
DEFINE_ONE_STR_STR_UDF(RoundQuantityFunc, {
	auto res = cql::quantity_round(a_str, 0);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

// CQL 2.0 Round(Quantity, precision).
static void RoundQuantityToFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<int64_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		// CQL 2.0 §Round / CQL-11 doctrine: null precision is precision 0.
		// A null quantity argument still yields null; a null precision does
		// NOT (matches the Python authority roundQuantity(q, None)).
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		int64_t precision = 0;
		if (b_data.validity.RowIsValid(b_idx)) {
			precision = b_vals[b_idx];
		}
		auto res = cql::quantity_round(a_vals[a_idx].GetString(), precision);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *res);
	}
}

// CQL 2.0 Comparable(Quantity, Quantity) — unit commensurability.
static void QuantityComparableFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto res = cql::quantity_comparable(a_vals[a_idx].GetString(),
		                                    b_vals[b_idx].GetString());
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = *res;
	}
}

DEFINE_ONE_STR_STR_UDF(QuantityNegateFunc, {
	auto res = cql::quantity_negate(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(QuantityAbsFunc, {
	auto res = cql::quantity_abs(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_TWO_STR_STR_UDF(QuantityModuloFunc, {
	auto res = cql::quantity_modulo(a_str, b_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_TWO_STR_STR_UDF(QuantityTruncatedDivideFunc, {
	auto res = cql::quantity_truncated_divide(a_str, b_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

DEFINE_ONE_STR_STR_UDF(ToQuantityFunc, {
	auto res = cql::to_quantity(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

static void ToQuantityDoubleFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<double>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !std::isfinite(a_vals[a_idx])) {
			result_mask.SetInvalid(i);
			continue;
		}
		cql::ParsedQuantity q{a_vals[a_idx], "1", "http://unitsofmeasure.org", 0};
		auto res = cql::format_quantity_json(q);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *res);
	}
}

static void ToQuantityBoolFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		result_mask.SetInvalid(i);
	}
}

DEFINE_ONE_STR_STR_UDF(ToConceptFunc, {
	auto res = cql::to_concept(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

static void ToConceptListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<string_t>(child_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto &entry = list_entries[idx];
		std::string json_array = "[";
		bool valid = true;
		for (idx_t j = 0; j < entry.length; j++) {
			auto child_idx = child_data.sel->get_index(entry.offset + j);
			if (!child_data.validity.RowIsValid(child_idx)) {
				valid = false;
				break;
			}
			if (j > 0) json_array += ",";
			json_array += child_vals[child_idx].GetString();
		}
		json_array += "]";
		if (!valid) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto res = cql::to_concept(json_array);
		if (!res) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, *res);
	}
}

// =====================================================================
// ToDate (S32 WASM parity)
//
// The desktop surface registers a Python UDF (`__cql_to_date`) whose
// semantics are spec-aware: ISO date shapes are validated (calendar) and
// datetime-shaped strings are accepted with the time portion dropped, both
// returning VARCHAR. The browser/WASM surface has only the C++
// implementation, so it must mirror those semantics exactly — a plain
// `CAST(x AS DATE)` macro returns DATE and triggered
// "Cannot mix values of type DATE and VARCHAR in CASE expression".
// =====================================================================
static bool ToDateTryParseFixedInt(const char *s, idx_t n, int &out) {
	out = 0;
	for (idx_t i = 0; i < n; i++) {
		if (s[i] < '0' || s[i] > '9') {
			return false;
		}
		out = out * 10 + (s[i] - '0');
	}
	return true;
}

static bool ToDateIsLeapYear(int year) {
	return (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0);
}

static int ToDateDaysInMonth(int year, int month) {
	static const int DAYS[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	if (month == 2 && ToDateIsLeapYear(year)) {
		return 29;
	}
	return DAYS[month - 1];
}

// Validates YYYY[-MM[-DD]] and reports the length of the date portion.
static bool ToDateValidDatePrefix(const char *s, idx_t len, idx_t &date_len) {
	if (len < 4) {
		return false;
	}
	int year = 0, month = 0, day = 0;
	if (!ToDateTryParseFixedInt(s, 4, year) || year < 1 || year > 9999) {
		return false;
	}
	date_len = 4;
	if (len == 4) {
		return true;
	}
	if (s[4] != '-' || len < 7) {
		return false;
	}
	if (!ToDateTryParseFixedInt(s + 5, 2, month) || month < 1 || month > 12) {
		return false;
	}
	date_len = 7;
	if (len == 7) {
		return true;
	}
	if (s[7] != '-' || len < 10) {
		return false;
	}
	if (!ToDateTryParseFixedInt(s + 8, 2, day) || day < 1 || day > ToDateDaysInMonth(year, month)) {
		return false;
	}
	date_len = 10;
	return true;
}

// CQL DateTime/Time strings carry ANY number of fractional second digits; a
// value is "quantized to the millisecond by truncating any additional digits,
// not by rounding" (CQL 1.5 reference §1.7 DateTime, §1.14 Time; cql-tests
// 3b2e482 CqlTypeOperatorsTest, PR #224). Applied to a string that
// ToDateValidTimePrefix / ToDateValidTimeAndTz accepted: the only '.' is the
// fractional part. Mirrors the Python `_truncated_to_millisecond`.
static std::string ToDateTruncateFraction(const std::string &text) {
	auto dot = text.find('.');
	if (dot == std::string::npos) {
		return text;
	}
	idx_t digits = 0;
	while (dot + 1 + digits < text.size() && text[dot + 1 + digits] >= '0' && text[dot + 1 + digits] <= '9') {
		digits++;
	}
	// Keep the first three fractional digits and everything AFTER the fractional
	// run (a timezone offset such as +01:30 or Z): truncation drops digits, not
	// the suffix that follows them.
	return text.substr(0, dot + 1 + std::min<idx_t>(digits, 3)) + text.substr(dot + 1 + digits);
}

// Validates the CQL time-of-day HH[[:MM[:SS[.f+]]]] starting at `s`; on
// success `pos` receives the length consumed. A Time carries no timezone
// offset (CQL 1.5 reference §1.14 Time, §3.26 ToTime: "hh:mm:ss.fff").
static bool ToDateValidTimePrefix(const char *s, idx_t len, idx_t &pos) {
	if (len < 2) {
		return false;
	}
	int hour = 0;
	if (!ToDateTryParseFixedInt(s, 2, hour) || hour < 0 || hour > 23) {
		return false;
	}
	pos = 2;
	if (pos < len && s[pos] == ':') {
		int minute = 0;
		if (pos + 3 > len || !ToDateTryParseFixedInt(s + pos + 1, 2, minute) || minute < 0 ||
		    minute > 59) {
			return false;
		}
		pos += 3;
		if (pos < len && s[pos] == ':') {
			int second = 0;
			if (pos + 3 > len || !ToDateTryParseFixedInt(s + pos + 1, 2, second) || second < 0 ||
			    second > 59) {
				return false;
			}
			pos += 3;
			if (pos < len && s[pos] == '.') {
				pos++;
				idx_t digits = 0;
				while (pos < len && s[pos] >= '0' && s[pos] <= '9') {
					pos++;
					digits++;
				}
				if (digits < 1) {
					return false;
				}
			}
		}
	}
	return true;
}

// Validates the CQL datetime suffix after 'T': HH[[:MM[:SS[.f+]]]][tz].
static bool ToDateValidTimeAndTz(const char *s, idx_t len) {
	idx_t pos = 0;
	if (!ToDateValidTimePrefix(s, len, pos)) {
		return false;
	}
	if (pos == len) {
		return true;
	}
	if (s[pos] == 'Z' && pos + 1 == len) {
		return true;
	}
	if ((s[pos] == '+' || s[pos] == '-') && pos + 6 == len && s[pos + 3] == ':') {
		int tz_hour = 0, tz_minute = 0;
		if (!ToDateTryParseFixedInt(s + pos + 1, 2, tz_hour) ||
		    !ToDateTryParseFixedInt(s + pos + 4, 2, tz_minute)) {
			return false;
		}
		if (tz_hour > 14 || tz_minute > 59) {
			return false;
		}
		return tz_hour < 14 || tz_minute == 0;
	}
	return false;
}

static void ToDateFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto text = a_vals[a_idx].GetString();
		auto *chars = text.c_str();
		auto len = static_cast<idx_t>(text.size());
		auto t_pos = text.find('T');
		if (t_pos != std::string::npos) {
			idx_t date_len = 0;
			if (t_pos != 10 || !ToDateValidDatePrefix(chars, 10, date_len) || date_len != 10 ||
			    !ToDateValidTimeAndTz(chars + t_pos + 1, len - t_pos - 1)) {
				result_mask.SetInvalid(i);
				continue;
			}
			result_data[i] = StringVector::AddString(result, chars, t_pos);
			continue;
		}
		idx_t date_len = 0;
		if (!ToDateValidDatePrefix(chars, len, date_len) || date_len != len) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, text);
	}
}

// DATE / TIMESTAMP overloads: serialize to text, drop any time portion
// (Python receives datetime/date objects and returns `date.isoformat()`).
static void ToDateTypedFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	DataChunk text_args;
	text_args.Initialize(Allocator::DefaultAllocator(), {LogicalType::VARCHAR}, count);
	text_args.SetCardinality(count);
	auto &v = args.data[0];
	if (v.GetVectorType() != VectorType::FLAT_VECTOR) {
		v.Flatten(count);
	}
	VectorOperations::DefaultCast(v, text_args.data[0], count);
	auto &text_vec = text_args.data[0];
	if (text_vec.GetVectorType() != VectorType::FLAT_VECTOR) {
		text_vec.Flatten(count);
	}
	auto vals = fhir4ds_compat::data<string_t>(text_vec);
	auto &mask = fhir4ds_compat::validity(text_vec);
	for (idx_t i = 0; i < count; i++) {
		if (!mask.RowIsValid(i)) {
			continue;
		}
		auto text = vals[i].GetString();
		auto space = text.find(' ');
		if (space != std::string::npos) {
			vals[i] = StringVector::AddString(text_vec, text.substr(0, space));
		}
	}
	ToDateFunc(text_args, state, result);
}

// =====================================================================
// Conversion family (S32 WASM parity)
//
// Desktop serves these through Python UDFs/macros; the browser runtime has
// no Python, so the C++ extension must provide the same spec-aware behavior
// (CQL 1.5 Appendix B). All temporal/quantity values are transported as
// VARCHAR, matching the translator's representation.
// =====================================================================

static bool ConvertsAsciiInteger(const std::string &text, int64_t &out) {
	if (text.empty()) {
		return false;
	}
	size_t i = 0;
	bool negative = false;
	if (text[0] == '+' || text[0] == '-') {
		negative = text[0] == '-';
		i = 1;
		if (i == text.size()) {
			return false;
		}
	}
	unsigned long long acc = 0;
	const unsigned long long limit =
	    negative ? (static_cast<unsigned long long>(9223372036854775807ULL) + 1ULL)
	             : static_cast<unsigned long long>(9223372036854775807ULL);
	for (; i < text.size(); i++) {
		char c = text[i];
		if (c < '0' || c > '9') {
			return false;
		}
		unsigned digit = static_cast<unsigned>(c - '0');
		if (acc > (limit - digit) / 10ULL) {
			return false;
		}
		acc = acc * 10ULL + digit;
	}
	if (negative) {
		if (acc == 9223372036854775808ULL) {
			out = INT64_MIN;
			return true;
		}
		out = -static_cast<int64_t>(acc);
		return true;
	}
	out = static_cast<int64_t>(acc);
	return true;
}

static bool ConvertsDecimalString(const std::string &text) {
	if (text.empty()) {
		return false;
	}
	size_t i = 0;
	if (text[0] == '+' || text[0] == '-') {
		i = 1;
		if (i == text.size()) {
			return false;
		}
	}
	size_t integer_digits = 0;
	while (i < text.size() && text[i] >= '0' && text[i] <= '9') {
		integer_digits++;
		i++;
	}
	if (integer_digits == 0 || integer_digits > 30) {
		return false;
	}
	if (i == text.size()) {
		return true;
	}
	if (text[i] != '.') {
		return false;
	}
	i++;
	size_t fractional = 0;
	while (i < text.size() && text[i] >= '0' && text[i] <= '9') {
		fractional++;
		i++;
	}
	return fractional > 0 && i == text.size();
}

static bool ConvertsBooleanString(const std::string &text) {
	std::string lower;
	lower.reserve(text.size());
	for (char c : text) {
		lower.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(c))));
	}
	return lower == "true" || lower == "false" || lower == "t" || lower == "f" || lower == "yes" ||
	       lower == "no" || lower == "y" || lower == "n" || lower == "1" || lower == "0";
}

static bool ConvertsValidDateText(const std::string &text) {
	idx_t len = static_cast<idx_t>(text.size());
	idx_t date_len = 0;
	return ToDateValidDatePrefix(text.c_str(), len, date_len) && date_len == len;
}

static bool ConvertsValidDateTimeText(const std::string &text) {
	auto t_pos = text.find('T');
	if (t_pos == std::string::npos) {
		return ConvertsValidDateText(text);
	}
	idx_t date_len = 0;
	return t_pos == 10 && ToDateValidDatePrefix(text.c_str(), 10, date_len) && date_len == 10 &&
	       ToDateValidTimeAndTz(text.c_str() + 11, static_cast<idx_t>(text.size()) - 11);
}

static bool ConvertsValidTimeText(const std::string &text) {
	const char *chars = text.c_str();
	idx_t len = static_cast<idx_t>(text.size());
	if (len > 0 && chars[0] == 'T') {
		chars++;
		len--;
	}
	// A Time literal has no timezone offset (§3.26 ToTime: "hh:mm:ss.fff"):
	// 'T14:30:00.0+05:30' and 'T14:30:00.0Z' are not Time strings -> null
	// (cql-tests a29e1da ToTime2/3/4, PR #222). Mirrors the Python
	// `_is_valid_cql_time`.
	idx_t pos = 0;
	return ToDateValidTimePrefix(chars, len, pos) && pos == len;
}

static std::string CompactIntegralQuantityValue(const std::string &json) {
	// Desktop (Python) Quantity JSON preserves integer-authored values
	// ("value":10); the C++ formatter always emits a real ("value":10.0).
	// Ratio composition follows the desktop spelling.
	return std::regex_replace(json, std::regex(R"("value":(-?[0-9]+)\.0([,}]))"), R"("value":$1$2)");
}

static bool QuantityJsonWithinExtent(const std::string &json) {
	auto q = cql::parse_quantity_json(json);
	return q.has_value() && (q->value == 0.0 || std::fabs(q->value) < 1e30);
}

// Ratio text: <quantity>:<quantity> (colon outside single quotes).
static bool ConvertsRatioText(const std::string &text, std::string &out) {
	bool in_quote = false;
	size_t split = std::string::npos;
	for (size_t i = 0; i < text.size(); i++) {
		if (text[i] == '\'') {
			in_quote = !in_quote;
		} else if (text[i] == ':' && !in_quote) {
			split = i;
			break;
		}
	}
	if (split == std::string::npos) {
		return false;
	}
	std::string left = text.substr(0, split);
	std::string right = text.substr(split + 1);
	left.erase(0, left.find_first_not_of(" \t\n\r"));
	left.erase(left.find_last_not_of(" \t\n\r") + 1);
	right.erase(0, right.find_first_not_of(" \t\n\r"));
	right.erase(right.find_last_not_of(" \t\n\r") + 1);
	auto numerator = cql::to_quantity(left);
	auto denominator = cql::to_quantity(right);
	if (!numerator || !denominator) {
		return false;
	}
	out = "{\"numerator\":" + CompactIntegralQuantityValue(*numerator) +
	      ",\"denominator\":" + CompactIntegralQuantityValue(*denominator) + "}";
	return true;
}

static bool ConvertsRatioJson(const std::string &text, std::string &out) {
	using namespace duckdb_yyjson; // NOLINT
	yyjson_doc *doc = yyjson_read(text.c_str(), text.size(), 0);
	if (!doc) {
		return false;
	}
	yyjson_val *root = yyjson_doc_get_root(doc);
	bool ok = false;
	if (root && yyjson_is_obj(root)) {
		yyjson_val *num = yyjson_obj_get(root, "numerator");
		yyjson_val *den = yyjson_obj_get(root, "denominator");
		if (num && den && yyjson_is_obj(num) && yyjson_is_obj(den)) {
			size_t num_len = 0, den_len = 0;
			char *num_text = yyjson_val_write(num, 0, &num_len);
			char *den_text = yyjson_val_write(den, 0, &den_len);
			if (num_text && den_text) {
				auto q1 = cql::parse_quantity_json(std::string(num_text, num_len));
				auto q2 = cql::parse_quantity_json(std::string(den_text, den_len));
				if (q1 && q2 && QuantityJsonWithinExtent(std::string(num_text, num_len)) &&
				    QuantityJsonWithinExtent(std::string(den_text, den_len))) {
					auto j1 = cql::format_quantity_json(*q1);
					auto j2 = cql::format_quantity_json(*q2);
					if (j1 && j2) {
						out = "{\"numerator\":" + CompactIntegralQuantityValue(*j1) +
						      ",\"denominator\":" + CompactIntegralQuantityValue(*j2) + "}";
						ok = true;
					}
				}
			}
			free(num_text);
			free(den_text);
		}
	}
	yyjson_doc_free(doc);
	return ok;
}

static bool ConvertsRatioAny(const std::string &text, std::string &out) {
	if (ConvertsRatioText(text, out)) {
		return true;
	}
	if (text.size() > 0 && text[0] == '{') {
		return ConvertsRatioJson(text, out);
	}
	return false;
}

enum class ConversionTarget {
	BOOLEAN,
	DATE,
	DATETIME,
	DECIMAL,
	INTEGER,
	LONG,
	QUANTITY,
	RATIO,
	STRING,
	TIME,
};

// Checks a non-string scalar value against the conversion target (Python
// parity for ConvertsTo* on DuckDB scalar inputs).
static bool ConvertsScalarValue(const Value &value, ConversionTarget target) {
	auto type_id = value.type().id();
	if (type_id == LogicalTypeId::SQLNULL) {
		return false;
	}
	if (type_id == LogicalTypeId::BOOLEAN) {
		switch (target) {
		case ConversionTarget::BOOLEAN:
		case ConversionTarget::DECIMAL:
		case ConversionTarget::INTEGER:
		case ConversionTarget::LONG:
		case ConversionTarget::STRING:
			return true;
		default:
			return false;
		}
	}
	if (type_id == LogicalTypeId::TINYINT || type_id == LogicalTypeId::SMALLINT ||
	    type_id == LogicalTypeId::INTEGER) {
		int64_t v = value.GetValue<int64_t>();
		switch (target) {
		case ConversionTarget::BOOLEAN:
			return v == 0 || v == 1;
		case ConversionTarget::INTEGER:
		case ConversionTarget::LONG:
		case ConversionTarget::DECIMAL:
		case ConversionTarget::STRING:
			return true;
		default:
			return false;
		}
	}
	if (type_id == LogicalTypeId::BIGINT) {
		int64_t v = value.GetValue<int64_t>();
		switch (target) {
		case ConversionTarget::BOOLEAN:
			return v == 0 || v == 1;
		case ConversionTarget::INTEGER:
			return v >= INT32_MIN && v <= INT32_MAX;
		case ConversionTarget::LONG:
		case ConversionTarget::DECIMAL:
		case ConversionTarget::STRING:
			return true;
		default:
			return false;
		}
	}
	if (type_id == LogicalTypeId::DECIMAL || type_id == LogicalTypeId::FLOAT ||
	    type_id == LogicalTypeId::DOUBLE) {
		double v = value.GetValue<double>();
		switch (target) {
		case ConversionTarget::BOOLEAN:
			return v == 0.0 || v == 1.0;
		case ConversionTarget::DECIMAL:
		case ConversionTarget::STRING:
			return true;
		default:
			return false;
		}
	}
	if (type_id == LogicalTypeId::DATE) {
		return target == ConversionTarget::DATE || target == ConversionTarget::DATETIME ||
		       target == ConversionTarget::STRING;
	}
	if (type_id == LogicalTypeId::TIME) {
		return target == ConversionTarget::TIME || target == ConversionTarget::STRING;
	}
	if (type_id == LogicalTypeId::TIMESTAMP || type_id == LogicalTypeId::TIMESTAMP_TZ) {
		return target == ConversionTarget::DATE || target == ConversionTarget::DATETIME ||
		       target == ConversionTarget::STRING;
	}
	return false;
}

static bool ConvertsStringValue(const std::string &text, ConversionTarget target, std::string &ratio_out) {
	switch (target) {
	case ConversionTarget::BOOLEAN:
		return ConvertsBooleanString(text);
	case ConversionTarget::DATE:
		// §3.16: ConvertsToDate(String) is "ToDate(String) is not null", and
		// §3.25 ToDate accepts a datetime formatted string (the time is
		// ignored), so the date predicate is the DateTime one.
		return ConvertsValidDateTimeText(text);
	case ConversionTarget::DATETIME:
		return ConvertsValidDateTimeText(text);
	case ConversionTarget::DECIMAL:
		return ConvertsDecimalString(text);
	case ConversionTarget::INTEGER: {
		int64_t v = 0;
		return ConvertsAsciiInteger(text, v) && v >= INT32_MIN && v <= INT32_MAX;
	}
	case ConversionTarget::LONG: {
		int64_t v = 0;
		return ConvertsAsciiInteger(text, v);
	}
	case ConversionTarget::QUANTITY: {
		if (!text.empty() && text[0] == '{') {
			if (cql::to_quantity(text).has_value()) {
				return QuantityJsonWithinExtent(text);
			}
			std::string ratio;
			return ConvertsRatioJson(text, ratio);
		}
		return cql::to_quantity(text).has_value();
	}
	case ConversionTarget::RATIO:
		return ConvertsRatioAny(text, ratio_out);
	case ConversionTarget::STRING:
		return true;
	case ConversionTarget::TIME:
		return ConvertsValidTimeText(text);
	}
	return false;
}

static void ConvertsToFunc(DataChunk &args, ExpressionState &state, Vector &result, ConversionTarget target) {
	idx_t count = args.size();
	auto &input = args.data[0];
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	auto type_id = input.GetType().id();

	if (type_id == LogicalTypeId::VARCHAR) {
		UnifiedVectorFormat data;
		input.ToUnifiedFormat(count, data);
		auto values = UnifiedVectorFormat::GetData<string_t>(data);
		for (idx_t i = 0; i < count; i++) {
			auto idx = data.sel->get_index(i);
			if (!data.validity.RowIsValid(idx)) {
				result_mask.SetInvalid(i);
				continue;
			}
			std::string ratio;
			result_data[i] = ConvertsStringValue(values[idx].GetString(), target, ratio);
		}
		return;
	}
	for (idx_t i = 0; i < count; i++) {
		Value value = input.GetValue(i);
		if (value.IsNull()) {
			result_mask.SetInvalid(i);
			continue;
		}
		if (value.type().id() == LogicalTypeId::VARCHAR) {
			std::string ratio;
			result_data[i] = ConvertsStringValue(value.GetValue<std::string>(), target, ratio);
			continue;
		}
		auto type_id_now = value.type().id();
		if (type_id_now == LogicalTypeId::TINYINT || type_id_now == LogicalTypeId::SMALLINT ||
		    type_id_now == LogicalTypeId::INTEGER || type_id_now == LogicalTypeId::BIGINT ||
		    type_id_now == LogicalTypeId::DECIMAL || type_id_now == LogicalTypeId::FLOAT ||
		    type_id_now == LogicalTypeId::DOUBLE) {
			if (target == ConversionTarget::QUANTITY) {
				result_data[i] = cql::to_quantity(value.ToString()).has_value();
				continue;
			}
			if (target == ConversionTarget::RATIO) {
				std::string ratio;
				result_data[i] = ConvertsRatioAny(value.ToString(), ratio);
				continue;
			}
		}
		result_data[i] = ConvertsScalarValue(value, target);
	}
}

#define DEFINE_CONVERTS_TO_UDF(FuncName, Target)                                                                       \
	static void FuncName(DataChunk &args, ExpressionState &state, Vector &result) {                                   \
		ConvertsToFunc(args, state, result, Target);                                                                   \
	}

DEFINE_CONVERTS_TO_UDF(ConvertsToBooleanFunc, ConversionTarget::BOOLEAN)
DEFINE_CONVERTS_TO_UDF(ConvertsToDateFunc, ConversionTarget::DATE)
DEFINE_CONVERTS_TO_UDF(ConvertsToDateTimeFunc, ConversionTarget::DATETIME)
DEFINE_CONVERTS_TO_UDF(ConvertsToDecimalFunc, ConversionTarget::DECIMAL)
DEFINE_CONVERTS_TO_UDF(ConvertsToIntegerFunc, ConversionTarget::INTEGER)
DEFINE_CONVERTS_TO_UDF(ConvertsToLongFunc, ConversionTarget::LONG)
DEFINE_CONVERTS_TO_UDF(ConvertsToQuantityFunc, ConversionTarget::QUANTITY)
DEFINE_CONVERTS_TO_UDF(ConvertsToRatioFunc, ConversionTarget::RATIO)
DEFINE_CONVERTS_TO_UDF(ConvertsToStringFunc, ConversionTarget::STRING)
DEFINE_CONVERTS_TO_UDF(ConvertsToTimeFunc, ConversionTarget::TIME)

static void ToDateTimeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto text = a_vals[a_idx].GetString();
		if (!ConvertsValidDateTimeText(text)) {
			result_mask.SetInvalid(i);
			continue;
		}
		text = ToDateTruncateFraction(text);
		if (!text.empty() && text.back() == 'Z') {
			text = text.substr(0, text.size() - 1) + "+00:00";
		}
		result_data[i] = StringVector::AddString(result, text);
	}
}

static void ToDateTimeTypedFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	DataChunk text_args;
	text_args.Initialize(Allocator::DefaultAllocator(), {LogicalType::VARCHAR}, count);
	text_args.SetCardinality(count);
	auto &v = args.data[0];
	if (v.GetVectorType() != VectorType::FLAT_VECTOR) {
		v.Flatten(count);
	}
	VectorOperations::DefaultCast(v, text_args.data[0], count);
	auto &text_vec = text_args.data[0];
	if (text_vec.GetVectorType() != VectorType::FLAT_VECTOR) {
		text_vec.Flatten(count);
	}
	auto vals = fhir4ds_compat::data<string_t>(text_vec);
	auto &mask = fhir4ds_compat::validity(text_vec);
	for (idx_t i = 0; i < count; i++) {
		if (!mask.RowIsValid(i)) {
			continue;
		}
		auto text = vals[i].GetString();
		auto space = text.find(' ');
		if (space != std::string::npos) {
			text[space] = 'T';
			vals[i] = StringVector::AddString(text_vec, text);
		}
	}
	ToDateTimeFunc(text_args, state, result);
}

static void ToTimeFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto text = a_vals[a_idx].GetString();
		if (!ConvertsValidTimeText(text)) {
			result_mask.SetInvalid(i);
			continue;
		}
		// Normalize to the CQL T-prefixed form (no offset survives the check),
		// at millisecond precision.
		std::string normalized = "T";
		normalized.append(ToDateTruncateFraction(text).substr(text.front() == 'T' ? 1 : 0));
		result_data[i] = StringVector::AddString(result, normalized);
	}
}

static void ToTimeTypedFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	DataChunk text_args;
	text_args.Initialize(Allocator::DefaultAllocator(), {LogicalType::VARCHAR}, count);
	text_args.SetCardinality(count);
	VectorOperations::DefaultCast(args.data[0], text_args.data[0], count);
	// Python `time.isoformat()` has no T marker; mirror that for typed TIME.
	ToTimeFunc(text_args, state, result);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		if (!mask.RowIsValid(i)) {
			continue;
		}
		auto text = result_data[i].GetString();
		if (!text.empty() && text[0] == 'T') {
			result_data[i] = StringVector::AddString(result, text.substr(1));
		}
	}
}

static void ToLongFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		int64_t value = 0;
		if (!ConvertsAsciiInteger(a_vals[a_idx].GetString(), value)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = value;
	}
}

static void ToLongBoolFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<bool>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = a_vals[a_idx] ? 1 : 0;
	}
}

static void ToLongIntFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<int32_t>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = static_cast<int64_t>(a_vals[a_idx]);
	}
}

static void ToLongBigIntFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<int64_t>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<int64_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = a_vals[a_idx];
	}
}

static void ToLongAnyFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		result_mask.SetInvalid(i);
	}
}

static void ToRatioFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		std::string ratio;
		if (!ConvertsRatioAny(a_vals[a_idx].GetString(), ratio)) {
			result_mask.SetInvalid(i);
			continue;
		}
		result_data[i] = StringVector::AddString(result, ratio);
	}
}

static void CanConvertQuantityFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<string_t>(b_data);
	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);
	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		if (!a_data.validity.RowIsValid(a_idx) || !b_data.validity.RowIsValid(b_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}
		auto text = a_vals[a_idx].GetString();
		std::string quantity;
		if (!text.empty() && text[0] == '{') {
			auto parsed = cql::parse_quantity_json(text);
			if (!parsed) {
				result_data[i] = false;
				continue;
			}
			auto formatted = cql::format_quantity_json(*parsed);
			if (!formatted) {
				result_data[i] = false;
				continue;
			}
			quantity = *formatted;
		} else {
			auto parsed = cql::to_quantity(text);
			if (!parsed) {
				result_data[i] = false;
				continue;
			}
			quantity = *parsed;
		}
		result_data[i] = cql::quantity_convert(quantity, b_vals[b_idx].GetString()).has_value();
	}
}

// =====================================================================
// Phase 7: Logical aggregate UDFs
// =====================================================================

// AllTrue/AnyTrue/AllFalse/AnyFalse: VARCHAR (JSON array) → BOOLEAN
// Must handle NULL inputs manually (NULL → default per CQL spec)
static void LogicalAllTrueFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &input = args.data[0];
	UnifiedVectorFormat input_data;
	input.ToUnifiedFormat(count, input_data);
	auto input_strings = UnifiedVectorFormat::GetData<string_t>(input_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = input_data.sel->get_index(i);
		if (!input_data.validity.RowIsValid(idx)) {
			result_data[i] = true; // NULL → empty list → true
			continue;
		}
		auto res = cql::logical_all_true(input_strings[idx].GetString());
		if (!res) { result_mask.SetInvalid(i); } else { result_data[i] = res.value(); }
	}
}

static void LogicalAnyTrueFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &input = args.data[0];
	UnifiedVectorFormat input_data;
	input.ToUnifiedFormat(count, input_data);
	auto input_strings = UnifiedVectorFormat::GetData<string_t>(input_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = input_data.sel->get_index(i);
		if (!input_data.validity.RowIsValid(idx)) {
			result_data[i] = false; // NULL → empty list → false
			continue;
		}
		auto res = cql::logical_any_true(input_strings[idx].GetString());
		if (!res) { result_mask.SetInvalid(i); } else { result_data[i] = res.value(); }
	}
}

static void LogicalAllFalseFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &input = args.data[0];
	UnifiedVectorFormat input_data;
	input.ToUnifiedFormat(count, input_data);
	auto input_strings = UnifiedVectorFormat::GetData<string_t>(input_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = input_data.sel->get_index(i);
		if (!input_data.validity.RowIsValid(idx)) {
			result_data[i] = true; // NULL → empty list → true
			continue;
		}
		auto res = cql::logical_all_false(input_strings[idx].GetString());
		if (!res) { result_mask.SetInvalid(i); } else { result_data[i] = res.value(); }
	}
}

static void LogicalAnyFalseFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &input = args.data[0];
	UnifiedVectorFormat input_data;
	input.ToUnifiedFormat(count, input_data);
	auto input_strings = UnifiedVectorFormat::GetData<string_t>(input_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = input_data.sel->get_index(i);
		if (!input_data.validity.RowIsValid(idx)) {
			result_data[i] = false; // NULL → empty list → false
			continue;
		}
		auto res = cql::logical_any_false(input_strings[idx].GetString());
		if (!res) { result_mask.SetInvalid(i); } else { result_data[i] = res.value(); }
	}
}

static void LogicalAllTrueBoolListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<bool>(child_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(idx)) {
			result_data[i] = true;
			continue;
		}
		auto &entry = list_entries[idx];
		bool all_true = true;
		for (idx_t j = 0; j < entry.length; j++) {
			auto child_idx = child_data.sel->get_index(entry.offset + j);
			if (child_data.validity.RowIsValid(child_idx) && !child_vals[child_idx]) {
				all_true = false;
				break;
			}
		}
		result_data[i] = all_true;
	}
}

static void LogicalAnyTrueBoolListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<bool>(child_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(idx)) {
			result_data[i] = false;
			continue;
		}
		auto &entry = list_entries[idx];
		bool any_true = false;
		for (idx_t j = 0; j < entry.length; j++) {
			auto child_idx = child_data.sel->get_index(entry.offset + j);
			if (child_data.validity.RowIsValid(child_idx) && child_vals[child_idx]) {
				any_true = true;
				break;
			}
		}
		result_data[i] = any_true;
	}
}

static void LogicalAllFalseBoolListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<bool>(child_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(idx)) {
			result_data[i] = true;
			continue;
		}
		auto &entry = list_entries[idx];
		bool all_false = true;
		for (idx_t j = 0; j < entry.length; j++) {
			auto child_idx = child_data.sel->get_index(entry.offset + j);
			if (child_data.validity.RowIsValid(child_idx) && child_vals[child_idx]) {
				all_false = false;
				break;
			}
		}
		result_data[i] = all_false;
	}
}

static void LogicalAnyFalseBoolListFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &list_vec = args.data[0];
	UnifiedVectorFormat list_data;
	list_vec.ToUnifiedFormat(count, list_data);
	auto list_entries = UnifiedVectorFormat::GetData<list_entry_t>(list_data);
	auto &child_vec = ListVector::GetEntry(list_vec);
	UnifiedVectorFormat child_data;
	child_vec.ToUnifiedFormat(ListVector::GetListSize(list_vec), child_data);
	auto child_vals = UnifiedVectorFormat::GetData<bool>(child_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);

	for (idx_t i = 0; i < count; i++) {
		auto idx = list_data.sel->get_index(i);
		if (!list_data.validity.RowIsValid(idx)) {
			result_data[i] = false;
			continue;
		}
		auto &entry = list_entries[idx];
		bool any_false = false;
		for (idx_t j = 0; j < entry.length; j++) {
			auto child_idx = child_data.sel->get_index(entry.offset + j);
			if (child_data.validity.RowIsValid(child_idx) && !child_vals[child_idx]) {
				any_false = true;
				break;
			}
		}
		result_data[i] = any_false;
	}
}

static cql::Optional<bool> ParseLogicalBoolText(const std::string &text) {
	std::string normalized = text;
	std::transform(normalized.begin(), normalized.end(), normalized.begin(),
	               [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
	if (normalized == "true") {
		return cql::Optional<bool>(true);
	}
	if (normalized == "false") {
		return cql::Optional<bool>(false);
	}
	return cql::NullOpt<bool>();
}

// LogicalImplies: two nullable VARCHAR → BOOLEAN (3-valued logic)
static void LogicalImpliesFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	auto &a_vec = args.data[0];
	auto &b_vec = args.data[1];

	UnifiedVectorFormat a_data, b_data;
	a_vec.ToUnifiedFormat(count, a_data);
	b_vec.ToUnifiedFormat(count, b_data);

	auto a_strings = UnifiedVectorFormat::GetData<string_t>(a_data);
	auto b_strings = UnifiedVectorFormat::GetData<string_t>(b_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);

		bool a_null = !a_data.validity.RowIsValid(a_idx);
		bool b_null = !b_data.validity.RowIsValid(b_idx);

		bool a_val = false;
		bool b_val = false;
		if (!a_null) {
			auto parsed = ParseLogicalBoolText(a_strings[a_idx].GetString());
			if (!parsed) {
				result_mask.SetInvalid(i);
				continue;
			}
			a_val = parsed.value();
		}
		if (!b_null) {
			auto parsed = ParseLogicalBoolText(b_strings[b_idx].GetString());
			if (!parsed) {
				result_mask.SetInvalid(i);
				continue;
			}
			b_val = parsed.value();
		}

		auto res = cql::logical_implies(a_null, a_val, b_null, b_val);
		if (!res) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = res.value();
		}
	}
}

// LogicalImplies: two nullable BOOLEAN → BOOLEAN (3-valued logic)
static void LogicalImpliesBoolFunc(DataChunk &args, ExpressionState &state, Vector &result) {
	auto count = args.size();
	UnifiedVectorFormat a_data, b_data;
	args.data[0].ToUnifiedFormat(count, a_data);
	args.data[1].ToUnifiedFormat(count, b_data);
	auto a_vals = UnifiedVectorFormat::GetData<bool>(a_data);
	auto b_vals = UnifiedVectorFormat::GetData<bool>(b_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	for (idx_t i = 0; i < count; i++) {
		auto a_idx = a_data.sel->get_index(i);
		auto b_idx = b_data.sel->get_index(i);
		bool a_null = !a_data.validity.RowIsValid(a_idx);
		bool b_null = !b_data.validity.RowIsValid(b_idx);
		bool a_val = a_null ? false : a_vals[a_idx];
		bool b_val = b_null ? false : b_vals[b_idx];

		auto res = cql::logical_implies(a_null, a_val, b_null, b_val);
		if (!res) {
			result_mask.SetInvalid(i);
		} else {
			result_data[i] = res.value();
		}
	}
}

// LogicalCoalesce: VARCHAR (JSON array) → VARCHAR
DEFINE_ONE_STR_STR_UDF(LogicalCoalesceFunc, {
	auto res = cql::logical_coalesce(a_str);
	if (!res) { result_mask.SetInvalid(i); continue; }
	result_data[i] = StringVector::AddString(result, *res);
})

// =====================================================================
// Main registration
// =====================================================================
static void LoadInternal(ExtensionLoader &loader) {
	// Age UDFs
	RegisterSpecialScalar(loader, "AgeInYears", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInYearsFunc);
	RegisterSpecialScalar(loader, "AgeInMonths", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInMonthsFunc);
	RegisterSpecialScalar(loader, "AgeInWeeks", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInWeeksFunc);
	RegisterSpecialScalar(loader, "AgeInDays", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInDaysFunc);
	RegisterSpecialScalar(loader, "AgeInHours", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInHoursFunc);
	RegisterSpecialScalar(loader, "AgeInMinutes", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInMinutesFunc);
	RegisterSpecialScalar(loader, "AgeInSeconds", {LogicalType::VARCHAR}, LogicalType::VARCHAR, AgeInSecondsFunc);
	RegisterSpecialScalar(loader, "AgeInYearsAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInYearsAtFunc);
	RegisterSpecialScalar(loader, "AgeInMonthsAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInMonthsAtFunc);
	RegisterSpecialScalar(loader, "AgeInWeeksAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInWeeksAtFunc);
	RegisterSpecialScalar(loader, "AgeInDaysAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInDaysAtFunc);
	RegisterSpecialScalar(loader, "AgeInHoursAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInHoursAtFunc);
	RegisterSpecialScalar(loader, "AgeInMinutesAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInMinutesAtFunc);
	RegisterSpecialScalar(loader, "AgeInSecondsAt", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      AgeInSecondsAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInYears", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInYearsFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInMonths", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInMonthsFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInWeeks", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInWeeksFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInDays", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInDaysFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInHours", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInHoursFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInMinutes", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInMinutesFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInSeconds", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CalculateAgeInSecondsFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInYearsAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInYearsAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInMonthsAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInMonthsAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInWeeksAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInWeeksAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInDaysAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInDaysAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInHoursAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInHoursAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInMinutesAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInMinutesAtFunc);
	RegisterSpecialScalar(loader, "CalculateAgeInSecondsAt", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CalculateAgeInSecondsAtFunc);

	// CQL string regex helpers used by Python-side SQL macros and WASM/no-Python execution.
	RegisterSpecialScalar(loader, "cqlRegexMatches", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlRegexMatchesFunc);
	RegisterSpecialScalar(loader, "cqlRegexReplaceMatches",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CqlRegexReplaceMatchesFunc);
	RegisterSpecialScalar(loader, "cqlRegexSplitOnMatches", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::LIST(LogicalType::VARCHAR), CqlRegexSplitOnMatchesFunc);

	// Interval UDFs (22 — includes collapse_intervals). These are registered
	// for native and WASM builds so browser-required functions are exercised by
	// the native C++ test path instead of being hidden by Python fallback UDFs.
	RegisterSpecialScalar(loader, "intervalStart", {LogicalType::VARCHAR}, LogicalType::VARCHAR, IntervalStartFunc);
	RegisterSpecialScalar(loader, "intervalEnd", {LogicalType::VARCHAR}, LogicalType::VARCHAR, IntervalEndFunc);
	// FHIR4-41: peer-aware Start/End for the precision-qualified starts/ends
	// lowering (the peer operand supplies the shared Interval<T> point type).
	RegisterSpecialScalar(loader, "intervalStartWithPeer", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, IntervalStartWithPeerFunc);
	RegisterSpecialScalar(loader, "intervalEndWithPeer", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, IntervalEndWithPeerFunc);
	RegisterSpecialScalar(loader, "intervalWidth", {LogicalType::VARCHAR}, LogicalType::VARCHAR, IntervalWidthFunc);
	RegisterSpecialScalar(loader, "intervalContains", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalContainsFunc);
	RegisterSpecialScalar(loader, "intervalProperlyContains", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalProperlyContainsFunc);
	RegisterSpecialScalar(loader, "intervalOverlaps", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOverlapsFunc);
	RegisterSpecialScalar(loader, "intervalBefore", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      IntervalBeforeFunc);
	RegisterSpecialScalar(loader, "intervalAfter", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      IntervalAfterFunc);
	RegisterSpecialScalar(loader, "intervalMeets", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      IntervalMeetsFunc);
	RegisterSpecialScalar(loader, "intervalIncludes", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalIncludesFunc);
	RegisterSpecialScalar(loader, "intervalIncludedIn", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalIncludedInFunc);
	RegisterSpecialScalar(loader, "intervalProperlyIncludes", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalProperlyIncludesFunc);
	RegisterSpecialScalar(loader, "intervalProperlyIncludedIn", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalProperlyIncludedInFunc);
	RegisterSpecialScalar(loader, "intervalOverlapsBefore", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOverlapsBeforeFunc);
	RegisterSpecialScalar(loader, "intervalOverlapsAfter", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOverlapsAfterFunc);
	RegisterSpecialScalar(loader, "intervalMeetsBefore", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalMeetsBeforeFunc);
	RegisterSpecialScalar(loader, "intervalMeetsAfter", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalMeetsAfterFunc);
	RegisterSpecialScalar(loader, "intervalStartsSame", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalStartsSameFunc);
	RegisterSpecialScalar(loader, "intervalEndsSame", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalEndsSameFunc);
	RegisterSpecialScalar(loader, "intervalEquals", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalEqualsFunc);
	RegisterSpecialScalar(loader, "intervalEquivalent", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalEquivalentFunc);
	RegisterSpecialScalar(loader, "intervalFromBounds",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::BOOLEAN, LogicalType::BOOLEAN},
	                      LogicalType::VARCHAR, IntervalFromBoundsFunc);
	// S32: typed-bound overloads (DATE/TIMESTAMP on either side) — see
	// IntervalFromBoundsTypedFunc above.
	{
		const LogicalType typed_sides[] = {
		    LogicalType(LogicalTypeId::DATE), LogicalType(LogicalTypeId::TIMESTAMP),
		};
		for (const auto &side : typed_sides) {
			RegisterSpecialScalar(loader, "intervalFromBounds",
			                      {side, side, LogicalType::BOOLEAN, LogicalType::BOOLEAN},
			                      LogicalType::VARCHAR, IntervalFromBoundsTypedFunc);
			RegisterSpecialScalar(loader, "intervalFromBounds",
			                      {side, LogicalType::VARCHAR, LogicalType::BOOLEAN, LogicalType::BOOLEAN},
			                      LogicalType::VARCHAR, IntervalFromBoundsTypedFunc);
			RegisterSpecialScalar(loader, "intervalFromBounds",
			                      {LogicalType::VARCHAR, side, LogicalType::BOOLEAN, LogicalType::BOOLEAN},
			                      LogicalType::VARCHAR, IntervalFromBoundsTypedFunc);
		}
	}
	RegisterSpecialScalar(loader, "interval_size", {LogicalType::VARCHAR}, LogicalType::VARCHAR, IntervalSizeFunc);
	RegisterSpecialScalar(loader, "expand_points1", {LogicalType::VARCHAR}, LogicalType::VARCHAR, ExpandPoints1Func);
	RegisterSpecialScalar(loader, "expand_points", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      ExpandPointsFunc);
	RegisterSpecialScalar(loader, "expand1", {LogicalType::LIST(LogicalType::VARCHAR)}, LogicalType::VARCHAR,
	                      Expand1Func);
	RegisterSpecialScalar(loader, "expand", {LogicalType::LIST(LogicalType::VARCHAR), LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ExpandFunc);
	RegisterSpecialScalar(loader, "collapse_intervals", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CollapseIntervalsFunc);
	RegisterSpecialScalar(loader, "collapse_intervals_per", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CollapseIntervalsPerFunc);

	// Precision-aware interval UDFs (3-arg: interval, interval/point, precision → BOOLEAN)
	RegisterSpecialScalar(loader, "intervalOverlapsPrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOverlapsPreciseFunc);
	RegisterSpecialScalar(loader, "intervalContainsPrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalContainsPreciseFunc);
	RegisterSpecialScalar(loader, "intervalIncludesPrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalIncludesPreciseFunc);
	RegisterSpecialScalar(loader, "intervalIncludedInPrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalIncludedInPreciseFunc);
	RegisterSpecialScalar(loader, "intervalBeforePrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalBeforePreciseFunc);
	RegisterSpecialScalar(loader, "intervalAfterPrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalAfterPreciseFunc);
	RegisterSpecialScalar(loader, "intervalOverlapsBeforePrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOverlapsBeforePreciseFunc);
	RegisterSpecialScalar(loader, "intervalOverlapsAfterPrecise",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOverlapsAfterPreciseFunc);
	RegisterSpecialScalar(loader, "truncateInterval",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, TruncateIntervalFunc);

	// Datetime difference and duration UDFs.
	RegisterSpecialScalar(loader, "differenceInYears", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInYearsFunc);
	RegisterSpecialScalar(loader, "differenceInMonths", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInMonthsFunc);
	RegisterSpecialScalar(loader, "differenceInWeeks", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInWeeksFunc);
	RegisterSpecialScalar(loader, "differenceInDays", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInDaysFunc);
	RegisterSpecialScalar(loader, "differenceInHours", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInHoursFunc);
	RegisterSpecialScalar(loader, "differenceInMinutes", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInMinutesFunc);
	RegisterSpecialScalar(loader, "differenceInSeconds", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInSecondsFunc);
	RegisterSpecialScalar(loader, "differenceInMilliseconds", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, DifferenceInMillisecondsFunc);
	RegisterSpecialScalar(loader, "weeksBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      WeeksBetweenFunc);
	RegisterSpecialScalar(loader, "millisecondsBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BIGINT, MillisecondsBetweenFunc);
	RegisterSpecialScalar(loader, "YearsBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      YearsBetweenFunc);
	RegisterSpecialScalar(loader, "MonthsBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      MonthsBetweenFunc);
	RegisterSpecialScalar(loader, "DaysBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      DaysBetweenFunc);
	RegisterSpecialScalar(loader, "HoursBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      HoursBetweenFunc);
	RegisterSpecialScalar(loader, "MinutesBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      MinutesBetweenFunc);
	RegisterSpecialScalar(loader, "SecondsBetween", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      SecondsBetweenFunc);
	loader.RegisterFunction(ScalarFunction("dateTimeNow", {}, LogicalType::VARCHAR, DateTimeNowFunc));
	loader.RegisterFunction(ScalarFunction("dateTimeToday", {}, LogicalType::VARCHAR, DateTimeTodayFunc));
	loader.RegisterFunction(ScalarFunction("dateTimeTimeOfDay", {}, LogicalType::VARCHAR, DateTimeTimeOfDayFunc));
	// The evaluation request setters (FHIR4-167).  Registered by BOTH bundled
	// extensions over ONE shared state, so `fhir4ds.set_evaluation_request`
	// reaches whichever is loaded and two loaded extensions agree.
	fhir4ds::RegisterEvaluationRequestSetters(loader);
	RegisterSpecialScalar(loader, "dateTimeSameAs",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlSameAsPFunc);
	RegisterSpecialScalar(loader, "dateTimeSameOrBefore",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlSameOrBeforePFunc);
	RegisterSpecialScalar(loader, "dateTimeSameOrAfter",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlSameOrAfterPFunc);
	RegisterSpecialScalar(loader, "cqlSameOrBefore", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlSameOrBeforeFunc);
	RegisterSpecialScalar(loader, "cqlSameOrAfter", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlSameOrAfterFunc);
	RegisterSpecialScalar(loader, "cqlBefore", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlBeforeFunc);
	RegisterSpecialScalar(loader, "cqlAfter", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlAfterFunc);
	RegisterSpecialScalar(loader, "cqlDateTimeEqual", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlDateTimeEqualFunc);
	RegisterSpecialScalar(loader, "cqlDateTimeEqualListElement", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlDateTimeEqualListElementFunc);
	RegisterSpecialScalar(loader, "cqlDateTimeEquivalentListElement", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CqlDateTimeEquivalentListElementFunc);
	RegisterSpecialScalar(loader, "cqlSameOrBeforeP",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlSameOrBeforePFunc);
	RegisterSpecialScalar(loader, "cqlSameOrAfterP",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlSameOrAfterPFunc);
	RegisterSpecialScalar(loader, "cqlBeforeP",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlBeforePFunc);
	RegisterSpecialScalar(loader, "cqlAfterP",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlAfterPFunc);
	RegisterSpecialScalar(loader, "cqlSameAsP",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlSameAsPFunc);
	RegisterSpecialScalar(loader, "cqlDurationBetween",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlDurationBetweenFunc);
	RegisterSpecialScalar(loader, "cqlDifferenceBetween",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlDifferenceBetweenFunc);
	RegisterSpecialScalar(loader, "cqlUncertainAdd",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlUncertainAddFunc);
	RegisterSpecialScalar(loader, "cqlUncertainSubtract",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlUncertainSubtractFunc);
	RegisterSpecialScalar(loader, "cqlUncertainMultiply",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlUncertainMultiplyFunc);
	RegisterSpecialScalar(loader, "cqlUncertainCompare",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      CqlUncertainCompareFunc);
	RegisterSpecialScalar(loader, "cqlUncertainMin",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlUncertainMinFunc);
	RegisterSpecialScalar(loader, "cqlUncertainMax",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      CqlUncertainMaxFunc);
	RegisterSpecialScalar(loader, "cqlUncertainListMin",
	                      {LogicalType::LIST(LogicalType::VARCHAR)}, LogicalType::VARCHAR,
	                      CqlUncertainListMinFunc);
	RegisterSpecialScalar(loader, "cqlUncertainListMax",
	                      {LogicalType::LIST(LogicalType::VARCHAR)}, LogicalType::VARCHAR,
	                      CqlUncertainListMaxFunc);
	RegisterSpecialScalar(loader, "cqlUncertainListSum",
	                      {LogicalType::LIST(LogicalType::VARCHAR)}, LogicalType::VARCHAR,
	                      CqlUncertainListSumFunc);
	RegisterSpecialScalar(loader, "dateComponent", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BIGINT,
	                      DateComponentFunc);
	RegisterSpecialScalar(loader, "quantityToInterval", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      QuantityToIntervalFunc);
	RegisterSpecialScalar(loader, "dateAddQuantity", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, DateAddQuantityFunc);
	RegisterSpecialScalar(loader, "dateSubtractQuantity", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, DateSubtractQuantityFunc);

	// cqlDateTimeAdd — precision-preserving DateTime + Quantity wrapper
	// (Python udf/datetime.py cqlDateTimeAdd port). Delegates to the same
	// quantity-arithmetic core as dateAddQuantity; for Time-value inputs the
	// PYTHON AUTHORITY renders a 0001-01-01T date prefix (its
	// _format_at_precision always emits date components), so the C++ port
	// replicates that byte-for-byte for direct-SQL parity.
	RegisterSpecialScalar(loader, "cqlDateTimeAdd", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CqlDateTimeAddFunc);

	// Clinical UDFs (4)
	RegisterSpecialScalar(loader, "Latest",
	                      {LogicalType::LIST(LogicalType::VARCHAR), LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      LatestFunc);
	RegisterSpecialScalar(loader, "Earliest",
	                      {LogicalType::LIST(LogicalType::VARCHAR), LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      EarliestFunc);
	RegisterSpecialScalar(loader, "claim_principal_diagnosis", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ClaimPrincipalDiagnosisFunc);
	RegisterSpecialScalar(loader, "claim_principal_procedure", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ClaimPrincipalProcedureFunc);

	// Aggregate UDFs (4)
	RegisterSpecialScalar(loader, "statisticalMedian", {LogicalType::LIST(LogicalType::DOUBLE)}, LogicalType::DOUBLE,
	                      StatisticalMedianFunc);
	RegisterSpecialScalar(loader, "statisticalMode", {LogicalType::LIST(LogicalType::DOUBLE)}, LogicalType::DOUBLE,
	                      StatisticalModeFunc);
	RegisterSpecialScalar(loader, "statisticalStdDev", {LogicalType::LIST(LogicalType::DOUBLE)}, LogicalType::DOUBLE,
	                      StatisticalStdDevFunc);
	RegisterSpecialScalar(loader, "statisticalVariance", {LogicalType::LIST(LogicalType::DOUBLE)}, LogicalType::DOUBLE,
	                      StatisticalVarianceFunc);

	// Valueset UDFs (6)
	RegisterSpecialScalar(loader, "extractCodes", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::LIST(LogicalType::VARCHAR), ExtractCodesFunc);
	RegisterSpecialScalar(loader, "extractFirstCode", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ExtractFirstCodeFunc);
	RegisterSpecialScalar(loader, "extractFirstCodeSystem", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ExtractFirstCodeSystemFunc);
	RegisterSpecialScalar(loader, "extractFirstCodeValue", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ExtractFirstCodeValueFunc);
	RegisterSpecialScalar(loader, "resolveProfileUrl", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      ResolveProfileUrlFunc);

	// in_valueset (stub — cache not yet populated)
	RegisterSpecialScalar(loader, "in_valueset", {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, InValuesetFunc);
	// fhirpath_in_valueset — the name the CQL translator emits for dynamic
	// terminology filters (translator/queries.py). Same 3VL semantics as
	// in_valueset: NULL on null input / unloaded valueset / String-overload
	// ambiguity, false only on definitive membership miss.
	RegisterSpecialScalar(loader, "fhirpath_in_valueset",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, InValuesetFunc);
	// CQL 2.0 EquivalentIn/EquivalentContains (ValueSet) membership
	// (FHIR-31675/33247): Code `~` equivalence matching over the same
	// valueset cache; the 1.5 `in` keeps the exact-match surface.
	RegisterSpecialScalar(loader, "cql_equivalent_in_valueset",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, EquivalentInValuesetFunc);
	RegisterSpecialScalar(loader, "fhirpath_equivalent_in_valueset",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, EquivalentInValuesetFunc);
	RegisterSpecialScalar(loader, "cql_valueset_cache_clear", {}, LogicalType::BOOLEAN, ValuesetCacheClearFunc);
	RegisterSpecialScalar(loader, "cql_valueset_cache_add",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, ValuesetCacheAddFunc);
	RegisterSpecialScalar(loader, "cql_valueset_cache_size", {}, LogicalType::BIGINT, ValuesetCacheSizeFunc);
	RegisterSpecialScalar(loader, "cql_valueset_profile_clear", {}, LogicalType::BOOLEAN, ValuesetProfileClearFunc);
	RegisterSpecialScalar(loader, "cql_valueset_profile_json", {}, LogicalType::VARCHAR, ValuesetProfileJsonFunc);

	// coding_matches / coding_matches_exact (C++ ports of the Python
	// supplements; translator emits only simple dotted paths)
	RegisterSpecialScalar(loader, "coding_matches",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CodingMatchesFunc);
	RegisterSpecialScalar(loader, "coding_matches_exact",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR,
	                       LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CodingMatchesExactFunc);

	// cqlChildren / cqlDescendants — structural traversal (C++ ports of the
	// Python udf/list.py implementations; CQL-05 transport-marker doctrine).
	{
		auto child_type = LogicalType::LIST(LogicalType::VARCHAR);
		RegisterSpecialScalar(loader, "cqlChildren", {LogicalType::VARCHAR},
		                      LogicalType::LIST(LogicalType::VARCHAR), CqlChildrenFunc);
		RegisterSpecialScalar(loader, "cqlDescendants", {LogicalType::VARCHAR},
		                      LogicalType::LIST(LogicalType::VARCHAR), CqlDescendantsFunc);
		(void)child_type;
	}

	// Ratio UDFs (6)
	RegisterSpecialScalar(loader, "ratioNumeratorValue", {LogicalType::VARCHAR}, LogicalType::DOUBLE,
	                      RatioNumeratorValueFunc);
	RegisterSpecialScalar(loader, "ratioDenominatorValue", {LogicalType::VARCHAR}, LogicalType::DOUBLE,
	                      RatioDenominatorValueFunc);
	RegisterSpecialScalar(loader, "ratioValue", {LogicalType::VARCHAR}, LogicalType::DOUBLE, RatioValueFunc);
	RegisterSpecialScalar(loader, "ratioNumeratorUnit", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      RatioNumeratorUnitFunc);
	RegisterSpecialScalar(loader, "ratioDenominatorUnit", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      RatioDenominatorUnitFunc);
	RegisterSpecialScalar(loader, "RatioToString", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      RatioToStringFunc);
	// ratioCompare — C++ port of udf/ratio.py::ratioCompare (3VL; equality
	// component-wise, equivalence via to_quantity division).
	RegisterSpecialScalar(loader, "ratioCompare",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, RatioCompareFunc);
	// ConceptToListCode — C++ port of udf/quantity.py::conceptToListCode.
	RegisterSpecialScalar(loader, "ConceptToListCode", {LogicalType::VARCHAR},
	                      LogicalType::LIST(LogicalType::VARCHAR), ConceptToListCodeFunc);

	// Quantity UDFs (7 + 7 snake_case aliases = 14)
	RegisterSpecialScalar(loader, "parseQuantity", {LogicalType::VARCHAR}, LogicalType::VARCHAR, ParseQuantityFunc);
	RegisterSpecialScalar(loader, "parse_quantity", {LogicalType::VARCHAR}, LogicalType::VARCHAR, ParseQuantityFunc);
	RegisterSpecialScalar(loader, "quantityValue", {LogicalType::VARCHAR}, LogicalType::DOUBLE, QuantityValueFunc);
	RegisterSpecialScalar(loader, "quantity_value", {LogicalType::VARCHAR}, LogicalType::DOUBLE, QuantityValueFunc);
	RegisterSpecialScalar(loader, "quantityUnit", {LogicalType::VARCHAR}, LogicalType::VARCHAR, QuantityUnitFunc);
	RegisterSpecialScalar(loader, "quantity_unit", {LogicalType::VARCHAR}, LogicalType::VARCHAR, QuantityUnitFunc);
	RegisterSpecialScalar(loader, "quantityCompare",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      QuantityCompareFunc);
	RegisterSpecialScalar(loader, "quantity_compare",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                      QuantityCompareFunc);
	RegisterSpecialScalar(loader, "quantityAdd", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      QuantityAddFunc);
	RegisterSpecialScalar(loader, "quantity_add", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                      QuantityAddFunc);
	RegisterSpecialScalar(loader, "quantitySubtract", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantitySubtractFunc);
	RegisterSpecialScalar(loader, "quantity_subtract", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantitySubtractFunc);
	RegisterSpecialScalar(loader, "quantityConvert", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityConvertFunc);
	RegisterSpecialScalar(loader, "quantity_convert", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityConvertFunc);

	// List UDFs (3)
	RegisterSpecialScalar(loader, "SingletonFrom", {LogicalType::LIST(LogicalType::VARCHAR)}, LogicalType::VARCHAR,
	                      SingletonFromFunc);
	RegisterSpecialScalar(loader, "SingletonFrom", {LogicalType::LIST(LogicalType::ANY)}, LogicalType::VARCHAR,
	                      SingletonFromAnyListFunc);
	RegisterSpecialScalar(loader, "ElementAt", {LogicalType::LIST(LogicalType::VARCHAR), LogicalType::BIGINT},
	                      LogicalType::VARCHAR, ElementAtFunc);
	RegisterSpecialScalar(loader, "ElementAt", {LogicalType::LIST(LogicalType::ANY), LogicalType::BIGINT},
	                      LogicalType::VARCHAR, ElementAtAnyListFunc);
	RegisterSpecialScalar(loader, "jsonConcat", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::LIST(LogicalType::VARCHAR), JsonConcatFunc);
	RegisterSpecialScalar(loader, "jsonConcat",
	                      {LogicalType::LIST(LogicalType::VARCHAR), LogicalType::LIST(LogicalType::VARCHAR)},
	                      LogicalType::LIST(LogicalType::VARCHAR), JsonConcatListListFunc);
	RegisterSpecialScalar(loader, "jsonConcat", {LogicalType::LIST(LogicalType::VARCHAR), LogicalType::VARCHAR},
	                      LogicalType::LIST(LogicalType::VARCHAR), JsonConcatListScalarFunc);
	RegisterSpecialScalar(loader, "jsonConcat", {LogicalType::VARCHAR, LogicalType::LIST(LogicalType::VARCHAR)},
	                      LogicalType::LIST(LogicalType::VARCHAR), JsonConcatScalarListFunc);
	RegisterSpecialScalar(loader, "jsonConcat", {LogicalType::ANY, LogicalType::ANY},
	                      LogicalType::LIST(LogicalType::VARCHAR), JsonConcatAnyFunc);

	// Boundary UDFs. Browser-required functions are registered in native builds
	// too so parity regressions are visible outside browser-only tests.
	RegisterSpecialScalar(loader, "HighBoundary", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, HighBoundaryFunc1);
	RegisterSpecialScalar(loader, "HighBoundary", {LogicalType::VARCHAR, LogicalType::BIGINT},
	                      LogicalType::VARCHAR, HighBoundaryFunc2);
	RegisterSpecialScalar(loader, "HighBoundary", {LogicalType::BIGINT},
	                      LogicalType::VARCHAR, BoundaryBigIntFunc<true, false>);
	RegisterSpecialScalar(loader, "HighBoundary", {LogicalType::BIGINT, LogicalType::BIGINT},
	                      LogicalType::VARCHAR, BoundaryBigIntFunc<true, true>);
	RegisterSpecialScalar(loader, "HighBoundary", {LogicalType::DOUBLE},
	                      LogicalType::DOUBLE, HighBoundaryDoubleFunc1);
	RegisterSpecialScalar(loader, "HighBoundary", {LogicalType::DOUBLE, LogicalType::BIGINT},
	                      LogicalType::DOUBLE, HighBoundaryDoubleFunc);
	RegisterSpecialScalar(loader, "LowBoundary", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, LowBoundaryFunc1);
	RegisterSpecialScalar(loader, "LowBoundary", {LogicalType::VARCHAR, LogicalType::BIGINT},
	                      LogicalType::VARCHAR, LowBoundaryFunc2);
	RegisterSpecialScalar(loader, "LowBoundary", {LogicalType::BIGINT},
	                      LogicalType::VARCHAR, BoundaryBigIntFunc<false, false>);
	RegisterSpecialScalar(loader, "LowBoundary", {LogicalType::BIGINT, LogicalType::BIGINT},
	                      LogicalType::VARCHAR, BoundaryBigIntFunc<false, true>);
	RegisterSpecialScalar(loader, "LowBoundary", {LogicalType::DOUBLE},
	                      LogicalType::DOUBLE, LowBoundaryDoubleFunc1);
	RegisterSpecialScalar(loader, "LowBoundary", {LogicalType::DOUBLE, LogicalType::BIGINT},
	                      LogicalType::DOUBLE, LowBoundaryDoubleFunc);
	RegisterSpecialScalar(loader, "predecessorOf", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, PredecessorOfFunc);
	RegisterSpecialScalar(loader, "predecessorOf", {LogicalType::BIGINT},
	                      LogicalType::BIGINT, PredecessorOfBigIntFunc);
	RegisterSpecialScalar(loader, "predecessorOf", {LogicalType::DOUBLE},
	                      LogicalType::DOUBLE, PredecessorOfDoubleFunc);
	RegisterSpecialScalar(loader, "successorOf", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, SuccessorOfFunc);
	RegisterSpecialScalar(loader, "successorOf", {LogicalType::BIGINT},
	                      LogicalType::BIGINT, SuccessorOfBigIntFunc);
	RegisterSpecialScalar(loader, "successorOf", {LogicalType::DOUBLE},
	                      LogicalType::DOUBLE, SuccessorOfDoubleFunc);
	// DECIMAL operands: step at the declared scale (see RegisterDecimalStepScalar).
	RegisterDecimalStepScalar<-1>(loader, "predecessorOf");
	RegisterDecimalStepScalar<+1>(loader, "successorOf");
	RegisterDecimalBoundaryScalar(loader, "HighBoundary", true, false);
	RegisterDecimalBoundaryScalar(loader, "HighBoundary", true, true);
	RegisterDecimalBoundaryScalar(loader, "LowBoundary", false, false);
	RegisterDecimalBoundaryScalar(loader, "LowBoundary", false, true);
	RegisterSpecialScalar(loader, "CQLPrecision", {LogicalType::VARCHAR},
	                      LogicalType::BIGINT, CQLPrecisionFunc);
	RegisterSpecialScalar(loader, "cqlTimezoneOffset", {LogicalType::VARCHAR},
	                      LogicalType::DOUBLE, CQLTimezoneOffsetFunc);

	// Interval set operations.
	RegisterSpecialScalar(loader, "intervalIntersect", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, IntervalIntersectFunc);
	RegisterSpecialScalar(loader, "intervalUnion", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, IntervalUnionFunc);
	RegisterSpecialScalar(loader, "intervalExcept", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, IntervalExceptFunc);
	RegisterSpecialScalar(loader, "intervalOnOrAfter", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOnOrAfterFunc);
	RegisterSpecialScalar(loader, "intervalOnOrBefore", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, IntervalOnOrBeforeFunc);

	// Phase 4: pointFrom
	RegisterSpecialScalar(loader, "pointFrom", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, PointFromFunc);

	// Phase 5: Math functions (10)
	RegisterSpecialScalar(loader, "mathAbs", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathAbsFunc);
	RegisterSpecialScalar(loader, "mathCeiling", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathCeilingFunc);
	RegisterSpecialScalar(loader, "mathFloor", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathFloorFunc);
	RegisterSpecialScalar(loader, "mathExp", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathExpFunc);
	RegisterSpecialScalar(loader, "mathLn", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathLnFunc);
	RegisterSpecialScalar(loader, "mathLog", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathLogFunc);
	RegisterSpecialScalar(loader, "mathPower", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathPowerFunc);
	RegisterSpecialScalar(loader, "mathRound", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathRoundFunc);
	RegisterSpecialScalar(loader, "mathSqrt", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathSqrtFunc);
	RegisterSpecialScalar(loader, "mathTruncate", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, MathTruncateFunc);
	RegisterSpecialScalar(loader, "cqlDivide", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::DECIMAL(38, 8), CqlDivideFunc);

	// CQL §22.15 Message: return source unchanged unless condition is true
	// and severity (case-insensitive) is 'error', in which case raise with
	// the coalesced "code: message" text — byte-identical to the desktop
	// SQL macro (fhir4ds/cql/duckdb/macros/math.py CQLMessage), which still
	// shadows this registration on macro-bearing connections. The C++
	// registration serves LOAD-only/browser-style runtimes (the TS macro
	// list intentionally does not cover CQLMessage).
	RegisterSpecialScalar(loader, "CQLMessage",
	                      {LogicalType::VARCHAR, LogicalType::BOOLEAN, LogicalType::VARCHAR,
	                       LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, CqlMessageFunc);

	// Phase 6: Quantity arithmetic UDFs
	RegisterSpecialScalar(loader, "quantityMultiply", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityMultiplyFunc);
	RegisterSpecialScalar(loader, "quantityDivide", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityDivideFunc);
	// CQL 2.0 (CQL20-A): Round(Quantity) overloads + Comparable.
	RegisterSpecialScalar(loader, "RoundQuantity", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, RoundQuantityFunc);
	RegisterSpecialScalar(loader, "RoundQuantityTo", {LogicalType::VARCHAR, LogicalType::BIGINT},
	                      LogicalType::VARCHAR, RoundQuantityToFunc);
	RegisterSpecialScalar(loader, "Comparable", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, QuantityComparableFunc);
	RegisterSpecialScalar(loader, "quantityNegate", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityNegateFunc);
	RegisterSpecialScalar(loader, "quantityAbs", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityAbsFunc);
	RegisterSpecialScalar(loader, "quantityModulo", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityModuloFunc);
	RegisterSpecialScalar(loader, "quantityTruncatedDivide", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, QuantityTruncatedDivideFunc);
	RegisterSpecialScalar(loader, "ToQuantity", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ToQuantityFunc);
	RegisterSpecialScalar(loader, "ToQuantity", {LogicalType::DOUBLE},
	                      LogicalType::VARCHAR, ToQuantityDoubleFunc);
	RegisterSpecialScalar(loader, "ToQuantity", {LogicalType::BOOLEAN},
	                      LogicalType::VARCHAR, ToQuantityBoolFunc);
	RegisterSpecialScalar(loader, "ToConcept", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ToConceptFunc);
	RegisterSpecialScalar(loader, "ToConcept", {LogicalType::LIST(LogicalType::VARCHAR)},
	                      LogicalType::VARCHAR, ToConceptListFunc);
	RegisterSpecialScalar(loader, "ToConceptFromList", {LogicalType::LIST(LogicalType::VARCHAR)},
	                      LogicalType::VARCHAR, ToConceptListFunc);
	// Spec-aware ToDate (VARCHAR date/datetime validation, DATE/TIMESTAMP
	// serialization) — wasm has no Python UDF surface (S32 WASM parity).
	RegisterSpecialScalar(loader, "ToDate", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ToDateFunc);
	RegisterSpecialScalar(loader, "ToDate", {LogicalType::DATE},
	                      LogicalType::VARCHAR, ToDateTypedFunc);
	RegisterSpecialScalar(loader, "ToDate", {LogicalType::TIMESTAMP},
	                      LogicalType::VARCHAR, ToDateTypedFunc);
	RegisterSpecialScalar(loader, "ToDate", {LogicalType::TIMESTAMP_TZ},
	                      LogicalType::VARCHAR, ToDateTypedFunc);
	// Conversion family (S32 WASM parity): desktop Python UDFs/macros have
	// C++ mirrors for the no-Python browser runtime.
	RegisterSpecialScalar(loader, "ToDateTime", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ToDateTimeFunc);
	RegisterSpecialScalar(loader, "ToDateTime", {LogicalType::DATE},
	                      LogicalType::VARCHAR, ToDateTimeTypedFunc);
	RegisterSpecialScalar(loader, "ToDateTime", {LogicalType::TIMESTAMP},
	                      LogicalType::VARCHAR, ToDateTimeTypedFunc);
	RegisterSpecialScalar(loader, "ToTime", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ToTimeFunc);
	RegisterSpecialScalar(loader, "ToTime", {LogicalType::TIME},
	                      LogicalType::VARCHAR, ToTimeTypedFunc);
	RegisterSpecialScalar(loader, "ToLong", {LogicalType::VARCHAR},
	                      LogicalType::BIGINT, ToLongFunc);
	RegisterSpecialScalar(loader, "ToLong", {LogicalType::BOOLEAN},
	                      LogicalType::BIGINT, ToLongBoolFunc);
	RegisterSpecialScalar(loader, "ToLong", {LogicalType::INTEGER},
	                      LogicalType::BIGINT, ToLongIntFunc);
	RegisterSpecialScalar(loader, "ToLong", {LogicalType::BIGINT},
	                      LogicalType::BIGINT, ToLongBigIntFunc);
	RegisterSpecialScalar(loader, "ToLong", {LogicalType::ANY},
	                      LogicalType::BIGINT, ToLongAnyFunc);
	RegisterSpecialScalar(loader, "ToRatio", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, ToRatioFunc);
	RegisterSpecialScalar(loader, "CanConvertQuantity",
	                      {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, CanConvertQuantityFunc);
	RegisterSpecialScalar(loader, "ConvertsToBoolean", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToBooleanFunc);
	RegisterSpecialScalar(loader, "ConvertsToDate", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToDateFunc);
	RegisterSpecialScalar(loader, "ConvertsToDateTime", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToDateTimeFunc);
	RegisterSpecialScalar(loader, "ConvertsToDecimal", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToDecimalFunc);
	RegisterSpecialScalar(loader, "ConvertsToInteger", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToIntegerFunc);
	RegisterSpecialScalar(loader, "ConvertsToLong", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToLongFunc);
	RegisterSpecialScalar(loader, "ConvertsToQuantity", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToQuantityFunc);
	RegisterSpecialScalar(loader, "ConvertsToRatio", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToRatioFunc);
	RegisterSpecialScalar(loader, "ConvertsToString", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToStringFunc);
	RegisterSpecialScalar(loader, "ConvertsToTime", {LogicalType::ANY},
	                      LogicalType::BOOLEAN, ConvertsToTimeFunc);

	// Phase 7: Logical aggregate UDFs (6)
	RegisterSpecialScalar(loader, "logicalAllTrue", {LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, LogicalAllTrueFunc);
	RegisterSpecialScalar(loader, "logicalAllTrue", {LogicalType::LIST(LogicalType::BOOLEAN)},
	                      LogicalType::BOOLEAN, LogicalAllTrueBoolListFunc);
	RegisterSpecialScalar(loader, "logicalAnyTrue", {LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, LogicalAnyTrueFunc);
	RegisterSpecialScalar(loader, "logicalAnyTrue", {LogicalType::LIST(LogicalType::BOOLEAN)},
	                      LogicalType::BOOLEAN, LogicalAnyTrueBoolListFunc);
	RegisterSpecialScalar(loader, "logicalAllFalse", {LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, LogicalAllFalseFunc);
	RegisterSpecialScalar(loader, "logicalAllFalse", {LogicalType::LIST(LogicalType::BOOLEAN)},
	                      LogicalType::BOOLEAN, LogicalAllFalseBoolListFunc);
	RegisterSpecialScalar(loader, "logicalAnyFalse", {LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, LogicalAnyFalseFunc);
	RegisterSpecialScalar(loader, "logicalAnyFalse", {LogicalType::LIST(LogicalType::BOOLEAN)},
	                      LogicalType::BOOLEAN, LogicalAnyFalseBoolListFunc);
	RegisterSpecialScalar(loader, "logicalImplies", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                      LogicalType::BOOLEAN, LogicalImpliesFunc);
	RegisterSpecialScalar(loader, "logicalImplies", {LogicalType::BOOLEAN, LogicalType::BOOLEAN},
	                      LogicalType::BOOLEAN, LogicalImpliesBoolFunc);
	RegisterSpecialScalar(loader, "logicalCoalesce", {LogicalType::VARCHAR},
	                      LogicalType::VARCHAR, LogicalCoalesceFunc);
}

void CqlExtension::Load(ExtensionLoader &loader) {
	LoadInternal(loader);
}

std::string CqlExtension::Name() {
	return "cql";
}

std::string CqlExtension::Version() const {
#ifdef EXT_VERSION_CQL
	return EXT_VERSION_CQL;
#else
	return "0.1.0";
#endif
}

} // namespace duckdb

extern "C" {

DUCKDB_CPP_EXTENSION_ENTRY(cql, loader) {
	duckdb::LoadInternal(loader);
}
}
