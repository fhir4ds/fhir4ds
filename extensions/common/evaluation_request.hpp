// The evaluation request (FHIR4-167): ONE process-wide state shared by every
// C++ reader of the "current" time, in both bundled extensions.
//
// CQL 1.5.3 (2019May STU4) Appendix B defines every "current" date and time
// through the *evaluation request timestamp*, and a DateTime written without
// an offset assumes that timestamp's offset.  Before this state existed the
// native engines took the offset from the host clock's LOCAL time and the
// current time straight from the system clock, so DQM answers depended on the
// host's TZ (qi-core 47/47 in UTC, 44/47 in America/Chicago).
//
// By the fhir4ds EVALUATION POLICY the default request is UTC on the live
// clock.  NOTHING here reads the host clock for the OFFSET; the only clock
// read is the live instant when no fixed timestamp was supplied.
//
// The storage is a function-local static in an inline function with default
// visibility, so every extension loaded into one process binds to the SAME
// object (ELF vague linkage): the first extension to load defines it, later
// ones preempt to it.  `fhir4ds/cql/duckdb/tests/integration/
// test_fhir4_167_native_evaluation_request.py` pins that agreement.
#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <string>

namespace fhir4ds {

// CQL 1.5.3 §DateTime: timezone offsets lie in [-14:00, +14:00].
constexpr int32_t kMaxEvaluationOffsetMinutes = 14 * 60;

struct EvaluationRequestState {
	std::atomic<int32_t> offset_minutes;
	std::atomic<int64_t> fixed_epoch_ms; // 0 = live clock

	EvaluationRequestState() : offset_minutes(0), fixed_epoch_ms(0) {
	}
};

#if defined(__GNUC__)
__attribute__((visibility("default")))
#endif
inline EvaluationRequestState &evaluation_request_state() {
	static EvaluationRequestState state;
	return state;
}

inline int32_t evaluation_request_offset_minutes() {
	return evaluation_request_state().offset_minutes.load(std::memory_order_relaxed);
}

// Whether a fixed evaluation timestamp is in force (and non-zero).
inline bool evaluation_request_has_fixed_timestamp() {
	return evaluation_request_state().fixed_epoch_ms.load(std::memory_order_relaxed) != 0;
}

// The instant Now() denotes: the fixed timestamp when one is set, else the
// live clock.  Epoch milliseconds.
inline int64_t evaluation_now_epoch_ms() {
	const int64_t fixed = evaluation_request_state().fixed_epoch_ms.load(std::memory_order_relaxed);
	if (fixed != 0) {
		return fixed;
	}
	// The ONLY clock read in the extensions: the live instant, in UTC.
	const auto now = std::chrono::system_clock::now().time_since_epoch();
	return std::chrono::duration_cast<std::chrono::milliseconds>(now).count();
}

// Howard Hinnant's civil_from_days (days since 1970-01-01 -> calendar date).
inline void civil_from_days(int64_t z, int32_t &y, uint32_t &m, uint32_t &d) {
	z += 719468;
	const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
	const unsigned day_of_era = static_cast<unsigned>(z - era * 146097);
	const unsigned yoe = (day_of_era - day_of_era / 1460 + day_of_era / 36524 - day_of_era / 146096) / 365;
	const int64_t yy = static_cast<int64_t>(yoe) + era * 400;
	const unsigned doy = day_of_era - (365 * yoe + yoe / 4 - yoe / 100);
	const unsigned mp = (5 * doy + 2) / 153;
	d = doy - (153 * mp + 2) / 5 + 1;
	m = mp < 10 ? mp + 3 : mp - 9;
	y = static_cast<int32_t>(yy + (m <= 2 ? 1 : 0));
}

// The evaluation instant rendered at the request offset: wall-clock
// components IN THE REQUEST OFFSET.  Milliseconds are CQL's finest precision.
struct EvaluationNowComponents {
	int32_t year;
	uint32_t month;
	uint32_t day;
	uint32_t hour;
	uint32_t minute;
	uint32_t second;
	uint32_t millisecond;
};

inline EvaluationNowComponents evaluation_now_components(int64_t epoch_ms = evaluation_now_epoch_ms()) {
	EvaluationNowComponents c;
	const int64_t shifted = epoch_ms + static_cast<int64_t>(evaluation_request_offset_minutes()) * 60000;
	int64_t days = shifted / 86400000;
	int64_t rem = shifted % 86400000;
	if (rem < 0) {
		rem += 86400000;
		days -= 1;
	}
	civil_from_days(days, c.year, c.month, c.day);
	c.hour = static_cast<uint32_t>(rem / 3600000);
	c.minute = static_cast<uint32_t>((rem % 3600000) / 60000);
	c.second = static_cast<uint32_t>((rem % 60000) / 1000);
	c.millisecond = static_cast<uint32_t>(rem % 1000);
	return c;
}

// The CQL written form of the request offset: "+05:30", "-06:00".
inline std::string evaluation_offset_suffix() {
	const int32_t minutes = evaluation_request_offset_minutes();
	const char sign = minutes >= 0 ? '+' : '-';
	const int32_t abs = minutes >= 0 ? minutes : -minutes;
	char buf[8];
	std::snprintf(buf, sizeof(buf), "%c%02d:%02d", sign, abs / 60, abs % 60);
	return std::string(buf);
}

// CQL Now(): YYYY-MM-DDTHH:MM:SS.fff+HH:MM (the Python engine's now_text()).
inline std::string evaluation_now_text() {
	const EvaluationNowComponents c = evaluation_now_components();
	char buf[40];
	std::snprintf(buf, sizeof(buf), "%04d-%02u-%02uT%02u:%02u:%02u.%03u", c.year, c.month, c.day, c.hour, c.minute,
	              c.second, c.millisecond);
	return std::string(buf) + evaluation_offset_suffix();
}

// CQL Today(): the calendar date of Now() AT THE REQUEST OFFSET.
inline std::string evaluation_today_text() {
	const EvaluationNowComponents c = evaluation_now_components();
	char buf[16];
	std::snprintf(buf, sizeof(buf), "%04d-%02u-%02u", c.year, c.month, c.day);
	return std::string(buf);
}

} // namespace fhir4ds
