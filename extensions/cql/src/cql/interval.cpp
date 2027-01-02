#include "cql/interval.hpp"
#include "cql/boundary.hpp"
#include "cql/quantity.hpp"
#include "yyjson.hpp"

using namespace duckdb_yyjson; // NOLINT
#include <cstdlib>
#include <algorithm>
#include <cerrno>
#include <cmath>
#include <iomanip>
#include <limits>
#include <sstream>

namespace cql {

// Escape a string for safe JSON interpolation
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

static bool is_day_precision_datetime_marker(const std::string &s) {
	return s.size() == 11 && s[4] == '-' && s[7] == '-' && s[10] == 'T';
}

static std::string format_day_precision_datetime(const DateTimeValue &dt) {
	char buf[16];
	std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT", dt.year, dt.month, dt.day);
	return std::string(buf);
}

static std::string format_decimal_value(double value) {
	if (std::fabs(value) < 5e-13) {
		value = 0.0;
	}
	std::ostringstream oss;
	oss << std::fixed << std::setprecision(8) << value;
	std::string out = oss.str();
	auto dot = out.find('.');
	if (dot != std::string::npos) {
		while (out.size() > dot + 2 && out[out.size() - 1] == '0') {
			out.erase(out.size() - 1);
		}
		if (out[out.size() - 1] == '.') {
			out += '0';
		}
	}
	return out;
}

static bool is_four_digit_year(const std::string &s) {
	return s.size() == 4 && s[0] >= '0' && s[0] <= '9' && s[1] >= '0' && s[1] <= '9' &&
	       s[2] >= '0' && s[2] <= '9' && s[3] >= '0' && s[3] <= '9';
}

static bool looks_temporal_interval_bound(const std::string &s) {
	if (s.empty()) {
		return false;
	}
	if (is_four_digit_year(s)) {
		return true;
	}
	if (s[0] == 'T') {
		return true;
	}
	if (s.find('T') != std::string::npos || s.find(':') != std::string::npos) {
		return true;
	}
	return s.find('-') != std::string::npos && s[0] != '-';
}

static std::string quantity_json_for_bound(yyjson_val *value_node, const std::string &unit) {
	std::ostringstream oss;
	oss << "{\"value\":";
	char *value_json = yyjson_val_write(value_node, 0, NULL);
	if (value_json) {
		oss << value_json;
		free(value_json);
	} else {
		oss << "null";
	}
	oss << ",\"unit\":\"" << escapeJsonString(unit) << "\"}";
	// CQL-17 HISTORIAN QA-004: canonicalize to the full Quantity JSON shape
	// (value/unit/code/system) so `start of`/`end of`/`point from` on
	// Quantity intervals match the Width/Size output (format_quantity_json).
	const std::string minimal = oss.str();
	auto parsed = parse_quantity_json(minimal);
	if (parsed) {
		auto formatted = format_quantity_json(*parsed);
		if (formatted) {
			return *formatted;
		}
	}
	return minimal;
}

// =====================================================================
// BoundValue implementation
// =====================================================================

int BoundValue::compare(const BoundValue &other) const {
	// CQL 1.5 §2 (implicit numeric conversions): Integer and Decimal point
	// types are comparable across types (Integer converts to Decimal).
	// Compare numerically instead of treating the mix as incomparable,
	// mirroring the Python authority. long double keeps int64 magnitudes
	// exact against doubles within the 2^53 double mantissa.
	bool this_numeric = (type == BoundType::Integer || type == BoundType::Decimal);
	bool other_numeric = (other.type == BoundType::Integer || other.type == BoundType::Decimal);
	if (this_numeric && other_numeric) {
		bool valid = (type == BoundType::Integer ? int_val.has_value() : dec_val.has_value()) &&
		             (other.type == BoundType::Integer ? other.int_val.has_value()
		                                               : other.dec_val.has_value());
		if (!valid) {
			return -2;
		}
		long double l = type == BoundType::Integer ? static_cast<long double>(*int_val)
		                                           : static_cast<long double>(*dec_val);
		long double r = other.type == BoundType::Integer ? static_cast<long double>(*other.int_val)
		                                                 : static_cast<long double>(*other.dec_val);
		return (l < r) ? -1 : (l > r) ? 1 : 0;
	}
if (type != other.type) {
return -2; // type mismatch = incomparable
}
switch (type) {
case BoundType::DateTime:
case BoundType::Time:
if (!dt_val || !other.dt_val) {
return -2;
}
return dt_val->compare_at_precision(*other.dt_val, DateTimeValue::Precision::Millisecond);
case BoundType::Integer:
if (!int_val || !other.int_val) {
return -2;
}
return (*int_val < *other.int_val) ? -1 : (*int_val > *other.int_val) ? 1 : 0;
case BoundType::Decimal:
if (!dec_val || !other.dec_val) {
return -2;
}
return (*dec_val < *other.dec_val) ? -1 : (*dec_val > *other.dec_val) ? 1 : 0;
case BoundType::Quantity:
if (!qty_numeric || !other.qty_numeric) {
return -2;
}
{
	auto less = quantity_compare(raw_str, other.raw_str, "<");
	if (less && *less) {
		return -1;
	}
	auto greater = quantity_compare(raw_str, other.raw_str, ">");
	if (greater && *greater) {
		return 1;
	}
	auto equal = quantity_compare(raw_str, other.raw_str, "==");
	if (equal && *equal) {
		return 0;
	}
	return -2;
}
}
return -2;
}

int BoundValue::compare_at_prec(const BoundValue &other, DateTimeValue::Precision prec) const {
	// CQL 1.5 §2 (implicit numeric conversions): Integer and Decimal point
	// types are comparable across types, so the mix must reach the numeric
	// comparison in `compare` instead of being reported incomparable (FHIR4-149).
	bool this_temporal = (type == BoundType::DateTime || type == BoundType::Time);
	bool other_temporal = (other.type == BoundType::DateTime || other.type == BoundType::Time);
	if (this_temporal || other_temporal) {
		// Offset-aware, uncertainty-aware; -2 when the pair is UNKNOWN.
		auto cmp = compare_bounds_at_precision_nullable(*this, other, prec);
		return cmp.has_value() ? *cmp : -2;
	}
	return compare(other);
}

std::string BoundValue::to_string() const {
	// For DateTime/Time, always use canonical DateTimeValue format
	// (normalizes space-separated timestamps to ISO 8601 T-separated)
	if (type == BoundType::DateTime || type == BoundType::Time) {
		if (!dt_val) {
			return "";
		}
		if (is_day_precision_datetime_marker(raw_str) && !dt_val->has_time &&
		    dt_val->precision == DateTimeValue::Precision::Day) {
			return format_day_precision_datetime(*dt_val);
		}
		return dt_val->to_string();
	}
	// For other types, prefer raw_str for round-trip fidelity
	if (!raw_str.empty()) {
		return raw_str;
	}
	switch (type) {
	case BoundType::Integer:
		if (int_val) {
			std::ostringstream oss;
			oss << *int_val;
			return oss.str();
		}
		return "";
	case BoundType::Decimal:
		if (dec_val) {
			return format_decimal_value(*dec_val);
		}
		return "";
	case BoundType::Quantity:
		return "";
	default:
		return "";
	}
}

Optional<BoundValue> BoundValue::from_string(const std::string &str) {
if (str.empty()) {
return NullOpt<BoundValue>();
}

// Quantity JSON: {"value": ..., "unit": ...}
if (str[0] == '{') {
yyjson_doc *doc = yyjson_read(str.c_str(), str.size(), 0);
if (doc) {
yyjson_val *root = yyjson_doc_get_root(doc);
yyjson_val *val_node = yyjson_obj_get(root, "value");
if (val_node && (yyjson_is_real(val_node) || yyjson_is_int(val_node) || yyjson_is_sint(val_node))) {
BoundValue bv;
bv.type = BoundType::Quantity;
bv.qty_numeric = Optional<double>(yyjson_get_num(val_node));
yyjson_val *unit_node = yyjson_obj_get(root, "unit");
if (!unit_node) {
unit_node = yyjson_obj_get(root, "code");
}
if (unit_node && yyjson_is_str(unit_node)) {
bv.qty_unit = yyjson_get_str(unit_node);
}
bv.raw_str = quantity_json_for_bound(val_node, bv.qty_unit);
yyjson_doc_free(doc);
return Optional<BoundValue>(bv);
}
yyjson_doc_free(doc);
}
return NullOpt<BoundValue>();
}

// Time string: starts with 'T' or looks like HH:MM:SS (no dashes)
if ((str[0] == 'T' && str.size() >= 3 && str[1] >= '0' && str[1] <= '9') ||
    (str.size() >= 5 && str[2] == ':' && str[0] >= '0' && str[0] <= '9' &&
     str.find('-') == std::string::npos)) {
// Try to parse time as millis-since-midnight
// Not a full time parser — keep as raw string for now
// DateTime parser won't handle these, so fall through
}

// Try numeric FIRST for pure-numeric strings (matches Python _parse_point order).
// This ensures "5" is Integer, not DateTime(year=5). Only strings with
// date-like characters (dash, T, colon) fall through to the datetime parser.
bool has_dash = (str.find('-') != std::string::npos && str[0] != '-')
                || (str[0] == '-' && str.find('-', 1) != std::string::npos);
bool has_colon = str.find(':') != std::string::npos;
bool has_T = str.find('T') != std::string::npos;
bool looks_datelike = has_dash || has_colon || has_T;

if (!looks_datelike) {
// CQL-17 EXPLORER QA-003: Long MIN..MAX interval bounds
// (-9223372036854775808, 9223372036854775807) exceed the 9.22e18 cutoff
// used in the double-based detection below, causing them to be
// misclassified as Decimal and lose precision in width/size arithmetic.
// Try integer parsing first (strtoll) for non-decimal strings; only fall
// back to double parsing for genuine decimals or out-of-int64 magnitudes.
const char *s = str.c_str();
char *end = NULL;
errno = 0;
long long ll = std::strtoll(s, &end, 10);
if (end != s && *end == '\0' && errno != ERANGE && str.find('.') == std::string::npos) {
BoundValue bv;
bv.raw_str = str;
bv.type = BoundType::Integer;
bv.int_val = Optional<int64_t>(static_cast<int64_t>(ll));
return Optional<BoundValue>(bv);
}
end = NULL;
double d = std::strtod(s, &end);
if (end != s && *end == '\0' && !std::isinf(d) && !std::isnan(d)) {
BoundValue bv;
bv.raw_str = str;
if (str.find('.') == std::string::npos &&
    d >= -9.22e18 && d <= 9.22e18 &&
    d == static_cast<double>(static_cast<int64_t>(d))) {
bv.type = BoundType::Integer;
bv.int_val = Optional<int64_t>(static_cast<int64_t>(d));
} else {
bv.type = BoundType::Decimal;
bv.dec_val = Optional<double>(d);
}
return Optional<BoundValue>(bv);
}
}

// Try datetime (for strings with date separators like "2024-01-15")
auto dt = DateTimeValue::parse(str);
if (dt) {
BoundValue bv;
bv.type = dt->is_time ? BoundType::Time : BoundType::DateTime;
bv.dt_val = dt;
bv.raw_str = str;
return Optional<BoundValue>(bv);
}

// Final fallback: try numeric for any remaining string (e.g. "1.5e10")
if (looks_datelike) {
// CQL-17 EXPLORER QA-003: try integer parsing first to preserve Long range.
const char *s = str.c_str();
char *end = NULL;
errno = 0;
long long ll = std::strtoll(s, &end, 10);
if (end != s && *end == '\0' && errno != ERANGE && str.find('.') == std::string::npos) {
BoundValue bv;
bv.raw_str = str;
bv.type = BoundType::Integer;
bv.int_val = Optional<int64_t>(static_cast<int64_t>(ll));
return Optional<BoundValue>(bv);
}
end = NULL;
double d = std::strtod(s, &end);
if (end != s && *end == '\0' && !std::isinf(d) && !std::isnan(d)) {
BoundValue bv;
bv.raw_str = str;
if (str.find('.') == std::string::npos &&
    d >= -9.22e18 && d <= 9.22e18 &&
    d == static_cast<double>(static_cast<int64_t>(d))) {
bv.type = BoundType::Integer;
bv.int_val = Optional<int64_t>(static_cast<int64_t>(d));
} else {
bv.type = BoundType::Decimal;
bv.dec_val = Optional<double>(d);
}
return Optional<BoundValue>(bv);
}
}

return NullOpt<BoundValue>();
}

Optional<BoundValue> BoundValue::from_interval_bound_string(const std::string &str) {
if (str.empty()) {
return NullOpt<BoundValue>();
}
if (str[0] != '{' && looks_temporal_interval_bound(str)) {
auto dt = DateTimeValue::parse(str);
if (dt) {
BoundValue bv;
bv.type = dt->is_time ? BoundType::Time : BoundType::DateTime;
bv.dt_val = dt;
bv.raw_str = str;
return Optional<BoundValue>(bv);
}
}
return BoundValue::from_string(str);
}

Optional<BoundValue> BoundValue::from_number(double val, bool is_integer) {
BoundValue bv;
if (is_integer) {
bv.type = BoundType::Integer;
bv.int_val = Optional<int64_t>(static_cast<int64_t>(val));
std::ostringstream oss;
oss << static_cast<int64_t>(val);
bv.raw_str = oss.str();
} else {
bv.type = BoundType::Decimal;
bv.dec_val = Optional<double>(val);
bv.raw_str = format_decimal_value(val);
}
return Optional<BoundValue>(bv);
}

// =====================================================================
// Helper: parse a bound value from a yyjson_val
// =====================================================================
static Optional<BoundValue> parse_bound_from_yyjson(yyjson_val *val) {
if (!val || yyjson_is_null(val)) {
return NullOpt<BoundValue>();
}
if (yyjson_is_str(val)) {
return BoundValue::from_interval_bound_string(yyjson_get_str(val));
}
if (yyjson_is_int(val)) {
	// Preserve the integral JSON value. Going through binary64 loses the
	// low bits of a Long and can round its upper limit out of int64 range.
	if (yyjson_is_uint(val) && yyjson_get_uint(val) > static_cast<uint64_t>(std::numeric_limits<int64_t>::max())) {
		return NullOpt<BoundValue>();
	}
	BoundValue bound;
	bound.type = BoundType::Integer;
	const int64_t value = yyjson_get_sint(val);
	bound.int_val = Optional<int64_t>(value);
	bound.raw_str = std::to_string(value);
	return Optional<BoundValue>(bound);
}
if (yyjson_is_real(val)) {
return BoundValue::from_number(yyjson_get_real(val), false);
}
if (yyjson_is_obj(val)) {
// Quantity object: {"value": N, "unit": "..."}
yyjson_val *v = yyjson_obj_get(val, "value");
if (v && (yyjson_is_real(v) || yyjson_is_int(v) || yyjson_is_sint(v))) {
BoundValue bv;
bv.type = BoundType::Quantity;
bv.qty_numeric = Optional<double>(yyjson_get_num(v));
yyjson_val *u = yyjson_obj_get(val, "unit");
if (!u) {
u = yyjson_obj_get(val, "code");
}
if (u && yyjson_is_str(u)) {
bv.qty_unit = yyjson_get_str(u);
}
bv.raw_str = quantity_json_for_bound(v, bv.qty_unit);
return Optional<BoundValue>(bv);
}
}
return NullOpt<BoundValue>();
}

static int interval_precision_rank(DateTimeValue::Precision precision) {
	switch (precision) {
	case DateTimeValue::Precision::Year:
		return 0;
	case DateTimeValue::Precision::Month:
		return 1;
	case DateTimeValue::Precision::Day:
		return 2;
	case DateTimeValue::Precision::Hour:
		return 3;
	case DateTimeValue::Precision::Minute:
		return 4;
	case DateTimeValue::Precision::Second:
		return 5;
	case DateTimeValue::Precision::Millisecond:
		return 6;
	}
	return 6;
}

static DateTimeValue::Precision interval_precision_from_rank(int rank) {
	switch (rank) {
	case 0:
		return DateTimeValue::Precision::Year;
	case 1:
		return DateTimeValue::Precision::Month;
	case 2:
		return DateTimeValue::Precision::Day;
	case 3:
		return DateTimeValue::Precision::Hour;
	case 4:
		return DateTimeValue::Precision::Minute;
	case 5:
		return DateTimeValue::Precision::Second;
	default:
		return DateTimeValue::Precision::Millisecond;
	}
}

// A Date value carries no time component, so its precision is Day and
// has_time is false. A DateTime at day precision (`DateTime(2012, 1, 5)`,
// "2012-01-05T") parses to the same components, so the Date-vs-DateTime
// promotion below is told apart by the authored text, not by the components.
static bool bound_is_date_value(const BoundValue &bound) {
	if (!bound.dt_val || bound.dt_val->has_time || bound.dt_val->precision != DateTimeValue::Precision::Day) {
		return false;
	}
	// A DateTime authored at day precision ("2012-01-05T") parses to the same
	// components as the Date "2012-01-05" (the parser reads a trailing 'T' as
	// the end of the date: `DateTimeValue::parse`).  Its authored text keeps the
	// 'T' (`to_string`, `format_day_precision_datetime`), a Date's does not, and
	// only a Date is promoted to midnight.  A day-precision DateTime on a bound
	// that has an hour is "one input has a value for the precision and the other
	// does not": null (cql-tests cbba01a; BUGFIX-305).  A bound built without
	// text is read as a Date, as before.
	return bound.raw_str.empty() || !is_day_precision_datetime_marker(bound.raw_str);
}

// CQL 1.5 gives the DateTime format as hh:mm:ss.fff(Z | +/- hh:mm): 'Z' is an
// offset (UTC), not a spelling of "no offset".  It used to be stripped here so
// that a Z-suffixed bound behaved like an offset-less one; then a Z bound
// beside a naive one compared wall clocks (AMUX-297).
int compare_interval_points(const BoundValue &left, const BoundValue &right) {
	if (left.type == BoundType::DateTime && right.type == BoundType::DateTime && left.dt_val && right.dt_val) {
		const auto &a = *left.dt_val;
		const auto &b = *right.dt_val;
		if (a.has_time != b.has_time) {
			return a.compare_at_precision(b, DateTimeValue::Precision::Day);
		}
		if (a.has_tz && b.has_tz) {
			const auto a_ms = a.to_epoch_millis() - static_cast<int64_t>(a.tz_offset_minutes) * 60000;
			const auto b_ms = b.to_epoch_millis() - static_cast<int64_t>(b.tz_offset_minutes) * 60000;
			return a_ms < b_ms ? -1 : a_ms > b_ms ? 1 : 0;
		}
	}
	return left.compare(right);
}

Optional<int> compare_bounds_nullable(const BoundValue &left, const BoundValue &right, bool allow_date_promotion) {
	if ((left.type == BoundType::DateTime || left.type == BoundType::Time) &&
	    left.type == right.type && left.dt_val && right.dt_val) {
		DateTimeValue left_value = *left.dt_val;
		DateTimeValue right_value = *right.dt_val;
		const int left_rank = interval_precision_rank(left_value.precision);
		const int right_rank = interval_precision_rank(right_value.precision);
		const int hour_rank = interval_precision_rank(DateTimeValue::Precision::Hour);

		if (left_rank == right_rank) {
			// Same precision.  When either DateTime bound carries an offset the
			// pair compares as INSTANTS: "comparisons are performed respecting
			// the timezone offset" and an offset-less value takes the
			// evaluation-request offset (CQL 1.5 Appendix B; AMUX-297).  It used
			// to compare the written components, which ignored the offset
			// whenever the two precisions happened to match.
			if (left.type == BoundType::DateTime && left_rank >= hour_rank && (left_value.has_tz || right_value.has_tz)) {
				const int32_t assumed_offset = evaluation_request_offset_minutes();
				left_value = normalize_for_temporal_compare(left_value, assumed_offset);
				right_value = normalize_for_temporal_compare(right_value, assumed_offset);
			}
			return Optional<int>(
			    left_value.compare_at_precision(right_value, left_value.precision));
		}

		// Mixed precision. CQL #datetime-2 (cql-tests #88) makes an offset-less
		// DateTime assume the timezone offset of the evaluation request for
		// hour-or-finer comparisons, so a pair where at least one bound carries
		// an explicit offset compares as INSTANTS rather than wall clocks
		// ('2025-12-31T19Z' and '2026-01-01T00:00+05:00' are the same instant).
		// The Python authority applies exactly that gate in
		// udf/datetime.py::_compare_at_min_precision, reached from
		// udf/interval.py::_precision_aware_compare. FHIR4-47.
		const int millisecond_rank = interval_precision_rank(DateTimeValue::Precision::Millisecond);
		// The reference normalizes with atZoneSameInstant(evaluationZone): the
		// comparison then reads components in THAT zone.  normalize_for_temporal_compare
		// lands in UTC, which is the same comparison at hour-or-finer precision
		// (both operands shift alike) but not for a DAY-precision one, so the
		// assumed offset is put back.
		auto to_evaluation_zone = [&](const DateTimeValue &value, int32_t assumed_offset) {
			// normalize_for_temporal_compare subtracts tz_offset_minutes, so the
			// wall clock of the evaluation zone is the value less (its offset -
			// the evaluation offset).  A value without an offset takes the
			// evaluation offset and so does not move.
			DateTimeValue shifted = value;
			if (!shifted.has_tz) {
				shifted.has_tz = true;
				shifted.tz_offset_minutes = assumed_offset;
			}
			shifted.tz_offset_minutes -= assumed_offset;
			return normalize_for_temporal_compare(shifted, 0);
		};
		auto normalize_pair = [&](int precision_rank) {
			if (left.type != BoundType::DateTime || precision_rank < hour_rank) {
				return;
			}
			if (!left_value.has_tz && !right_value.has_tz) {
				return;
			}
			const int32_t assumed_offset = evaluation_request_offset_minutes();
			left_value = to_evaluation_zone(left_value, assumed_offset);
			right_value = to_evaluation_zone(right_value, assumed_offset);
		};

		// The reference decides normalization by the FINER precision
		// (DateTime.compareToPrecision normalizes for the requested one and
		// only then compares at the coarser one).  A value without an offset
		// does not move: it already means the evaluation-request offset.
		const int coarse_rank = std::min(left_rank, right_rank);
		normalize_pair(std::max(left_rank, right_rank));
		int cmp = left_value.compare_at_precision(right_value, interval_precision_from_rank(coarse_rank));
		if (cmp != 0) {
			return Optional<int>(cmp);
		}

		// CQL §Time (AMUX-171): "seconds and milliseconds are combined ...
		// When milliseconds are null, they are combined as .0 ... This is true
		// of all comparison operations for time values ... or when comparison is
		// performed as part of other operations such as interval meets and
		// overlaps."  A TIME bound therefore compares at millisecond precision
		// with a null millisecond read as 0, so the result is DETERMINED rather
		// than uncertain (cql-tests #184).
		//
		// Every interval operator repeats the rule for DateTime too ("for the
		// purposes of comparison of DateTime or Time values, seconds and
		// milliseconds are combined as a single precision using a decimal ...
		// performed before any comparisons used in the operation", CQL 1.4):
		// DateTimeIncludedInNoMillisecondsTrue supersedes the pre-1.4
		// DateTimeIncludedInNull (cql-tests a3cb48b).  Every OTHER
		// mixed-precision DATE/DATETIME pair stays uncertain.
		//
		// The combination is of seconds WITH milliseconds only.  A Time at
		// hour or minute precision beside a bound that has more is not
		// combined with anything: the comparison stops where the point runs
		// out of precisions and is null, for Time exactly as for DateTime
		// (`_compare_at_min_precision` combines only that one pair; cql-tests
		// cbba01a, BUGFIX-305).  It used to promote EVERY mixed-precision TIME
		// pair to milliseconds, which decided `@T12 in Interval[@T12:30, ...]`.
		const int second_rank = interval_precision_rank(DateTimeValue::Precision::Second);
		const bool second_vs_millisecond =
		    std::min(left_rank, right_rank) == second_rank && std::max(left_rank, right_rank) == millisecond_rank;
		if (second_vs_millisecond) {
			return Optional<int>(
			    left_value.compare_at_precision(right_value, DateTimeValue::Precision::Millisecond));
		}

		// A full Date against a DateTime that has time components promotes the
		// Date to midnight at millisecond precision on the INTERVAL-BOUNDARY
		// path (CQL 1.5 §Equal: a Date is comparable to a DateTime as the start
		// of that day; the Python authority does this under
		// promote_date_to_datetime). Without it an interval whose bound is a
		// FHIR `date` can never be compared to one built from a TIMESTAMP
		// parameter, and `overlaps` answers NULL where the value is
		// determinate. Every OTHER mixed-precision DATE/DATETIME pair stays
		// uncertain.
		//
		// The POINT path (contains_point_nullable) passes
		// allow_date_promotion = false: there a Date keeps its own day
		// precision (CQL 1.5 §ToDateTime, Date overload: "a DateTime with the
		// time components unspecified"), so a Date on the boundary day is
		// uncertain exactly like the day-precision @2024-01-01T of cql-tests
		// DateTimeInDayPrecisionAtMillisecondStart (QA-D04-001; Python
		// _point_bound_compare).
		const bool left_is_date = allow_date_promotion && bound_is_date_value(left);
		const bool right_is_date = allow_date_promotion && bound_is_date_value(right);
		if (left_is_date != right_is_date && (left_is_date ? right_value.has_time : left_value.has_time)) {
			DateTimeValue &promoted = left_is_date ? left_value : right_value;
			promoted.has_time = true;
			promoted.precision = DateTimeValue::Precision::Millisecond;
			promoted.hour = 0;
			promoted.minute = 0;
			promoted.second = 0;
			promoted.millisecond = 0;
			const int fine_rank = std::min(millisecond_rank, left_is_date ? right_rank : left_rank);
			normalize_pair(fine_rank);
			return Optional<int>(
			    left_value.compare_at_precision(right_value, interval_precision_from_rank(fine_rank)));
		}
		return NullOpt<int>();
	}

	int cmp = left.compare(right);
	if (cmp == -2) {
		return NullOpt<int>();
	}
	return Optional<int>(cmp);
}

Optional<int> compare_bounds_at_precision_nullable(const BoundValue &left, const BoundValue &right,
                                                    DateTimeValue::Precision prec) {
	const bool left_temporal = (left.type == BoundType::DateTime || left.type == BoundType::Time);
	const bool right_temporal = (right.type == BoundType::DateTime || right.type == BoundType::Time);
	if (!left_temporal || !right_temporal) {
		int cmp = left.compare(right);
		return cmp == -2 ? NullOpt<int>() : Optional<int>(cmp);
	}
	if (!left.dt_val || !right.dt_val || left.type != right.type) {
		// CQL comparison signatures are same-type: a mixed Time/DateTime pair
		// is undefined, never an ordering derived from zero-filled components.
		return NullOpt<int>();
	}
	DateTimeValue a = *left.dt_val;
	DateTimeValue b = *right.dt_val;
	const int target_rank = interval_precision_rank(prec);
	const int a_rank = interval_precision_rank(a.precision);
	const int b_rank = interval_precision_rank(b.precision);
	// CQL Reference v1.5.3: timezone offsets are normalized for DateTime
	// comparisons only at hour/minute/second/millisecond precision. A trailing
	// 'Z' is an explicit offset here (the parser sets has_tz), as in the Python
	// precise path.
	const int hour_rank = interval_precision_rank(DateTimeValue::Precision::Hour);
	if (left.type == BoundType::DateTime && target_rank >= hour_rank && (a.has_tz || b.has_tz)) {
		// CQL #datetime-2: an offset-less operand assumes the evaluation-request
		// offset, so the pair compares as instants rather than wall clocks.
		const int32_t assumed_offset = evaluation_request_offset_minutes();
		a = normalize_for_temporal_compare(a, assumed_offset);
		b = normalize_for_temporal_compare(b, assumed_offset);
	}
	const int usable_rank = std::min(std::min(a_rank, b_rank), target_rank);
	int cmp = a.compare_at_precision(b, interval_precision_from_rank(usable_rank));
	if (cmp != 0) {
		return Optional<int>(cmp);
	}
	// Equal at the shared precision, but an operand is coarser than the target.
	if (a_rank < target_rank || b_rank < target_rank) {
		return NullOpt<int>();
	}
	return Optional<int>(0);
}

static Optional<BoundValue> effective_start_bound(const Interval &iv);
static Optional<BoundValue> effective_end_bound(const Interval &iv);

Optional<bool> Interval::contains_point_precise_nullable(const BoundValue &point,
                                                          DateTimeValue::Precision prec) const {
	// FHIR4-42: an OPEN null bound is an UNKNOWN boundary at EVERY precision
	// (§9.14/§9.15 Start/End return null for it), so it contributes an UNKNOWN
	// operand; a CLOSED null bound is the point-type extremum and keeps
	// satisfying its side. Three-valued AND over the two sides.
	//
	// FHIR4-149: an OPEN finite bound is compared through its EFFECTIVE bound
	// (successor of the low, predecessor of the high), as the Python authority
	// does: its parser rewrites an open bound to the closed effective bound
	// before any comparison. Comparing the authored bound and rejecting
	// equality would turn an exclusion that is finer than the requested
	// precision into a definite FALSE (`Interval[@2024, @2024-12-31)` does
	// contain `@2024-01-01` at year precision).
	bool unknown = false;
	if (low) {
		auto bound = low_closed ? Optional<BoundValue>(*low) : effective_start_bound(*this);
		auto cmp = bound ? compare_bounds_at_precision_nullable(*bound, point, prec) : NullOpt<int>();
		if (!cmp.has_value()) {
			unknown = true;
		} else if (*cmp > 0) {
			return Optional<bool>(false);
		}
	} else if (!low_closed) {
		unknown = true;
	}
	if (high) {
		auto bound = high_closed ? Optional<BoundValue>(*high) : effective_end_bound(*this);
		auto cmp = bound ? compare_bounds_at_precision_nullable(*bound, point, prec) : NullOpt<int>();
		if (!cmp.has_value()) {
			unknown = true;
		} else if (*cmp < 0) {
			return Optional<bool>(false);
		}
	} else if (!high_closed) {
		unknown = true;
	}
	if (unknown) {
		return NullOpt<bool>();
	}
	return Optional<bool>(true);
}

Optional<bool> Interval::includes_precise_nullable(const Interval &other, DateTimeValue::Precision prec) const {
	if (!other.low && low) {
		return Optional<bool>(false);
	}
	if (!other.high && high) {
		return Optional<bool>(false);
	}
	bool unknown = false;
	// The inner interval's OPEN bounds are compared through their EFFECTIVE
	// bounds too (FHIR4-147, as `contains_interval` does): the Python authority's
	// parser rewrites both sides before comparing, so `(1, 5]` includes itself.
	if (other.low) {
		auto other_start = other.low_closed ? Optional<BoundValue>(*other.low) : effective_start_bound(other);
		auto low_ok = other_start ? contains_point_precise_nullable(*other_start, prec) : NullOpt<bool>();
		if (low_ok.has_value()) {
			if (!*low_ok) {
				return Optional<bool>(false);
			}
		} else {
			unknown = true;
		}
	}
	if (other.high) {
		auto other_end = other.high_closed ? Optional<BoundValue>(*other.high) : effective_end_bound(other);
		auto high_ok = other_end ? contains_point_precise_nullable(*other_end, prec) : NullOpt<bool>();
		if (high_ok.has_value()) {
			if (!*high_ok) {
				return Optional<bool>(false);
			}
		} else {
			unknown = true;
		}
	}
	if (unknown) {
		return NullOpt<bool>();
	}
	return Optional<bool>(true);
}

// Precision-aware interval bound equality.
//
// Per CQL 1.5.3 §Equal (Date/DateTime/Time): if one input has a value
// for a precision and the other does not, comparison stops and the
// result is null. For interval equality (which uses Start/End
// semantics), this means mixed-precision temporal bounds make the
// equality uncertain (null) - EXCEPT seconds vs milliseconds, which every
// interval operator combines as one decimal precision first (CQL 1.4).
// Returns NullOpt for uncertain.
static Optional<bool> bound_equals_nullable(const BoundValue &left, const BoundValue &right) {
	if ((left.type == BoundType::DateTime || left.type == BoundType::Time) &&
	    left.type == right.type && left.dt_val && right.dt_val) {
		int left_rank = interval_precision_rank(left.dt_val->precision);
		int right_rank = interval_precision_rank(right.dt_val->precision);
		DateTimeValue::Precision coarsest = interval_precision_from_rank(std::min(left_rank, right_rank));
		int cmp = left.dt_val->compare_at_precision(*right.dt_val, coarsest);
		if (cmp != 0) {
			return Optional<bool>(false);
		}
		if (left_rank != right_rank) {
			// Seconds and milliseconds are ONE combined decimal precision for
			// Time AND DateTime ("seconds and milliseconds are combined as a
			// single precision using a decimal ... performed before any
			// comparisons used in the operation", CQL 1.4; every interval
			// operator repeats it), so a mixed second/ms pair is a DETERMINED
			// equality: cql-tests DateTimeIncludedInNoMillisecondsTrue (1.4)
			// supersedes the pre-1.4 DateTimeIncludedInNull.  Every OTHER
			// mixed-precision pair stays uncertain, as in `compare_bounds_nullable`.
			const int second_rank = interval_precision_rank(DateTimeValue::Precision::Second);
			const int millisecond_rank = interval_precision_rank(DateTimeValue::Precision::Millisecond);
			const bool second_vs_millisecond = std::min(left_rank, right_rank) == second_rank &&
			                                   std::max(left_rank, right_rank) == millisecond_rank;
			if (left.type == BoundType::Time || second_vs_millisecond) {
				int fine = left.dt_val->compare_at_precision(
				    *right.dt_val, DateTimeValue::Precision::Millisecond);
				return Optional<bool>(fine == 0);
			}
			return NullOpt<bool>();
		}
		return Optional<bool>(true);
	}
	int cmp = left.compare(right);
	if (cmp == -2) {
		return NullOpt<bool>();
	}
	return Optional<bool>(cmp == 0);
}

static cql::DateTimeValue AddDaysForInterval(const cql::DateTimeValue &dt, int64_t days) {
	int64_t jdn = dt.to_julian_day() + days;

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

static bool IsLeapYearForInterval(int32_t year) {
	return (year % 4 == 0) && (year % 100 != 0 || year % 400 == 0);
}

static int32_t DaysInMonthForInterval(int32_t year, int32_t month) {
	static const int32_t dim[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
	if (month < 1 || month > 12) {
		return 0;
	}
	if (month == 2 && IsLeapYearForInterval(year)) {
		return 29;
	}
	return dim[month];
}

static cql::DateTimeValue AddMonthsForInterval(const cql::DateTimeValue &dt, int32_t months) {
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
	int32_t max_day = DaysInMonthForInterval(result.year, result.month);
	if (max_day > 0 && result.day > max_day) {
		result.day = max_day;
	}
	return result;
}

static cql::DateTimeValue AddMillisecondsForInterval(const cql::DateTimeValue &dt, int64_t millis) {
	static const int64_t MS_PER_SECOND = 1000;
	static const int64_t MS_PER_MINUTE = 60 * MS_PER_SECOND;
	static const int64_t MS_PER_HOUR = 60 * MS_PER_MINUTE;
	static const int64_t MS_PER_DAY = 24 * MS_PER_HOUR;

	int64_t epoch_ms = dt.to_epoch_millis() + millis;
	int64_t unix_jdn = 2440588LL;

	int64_t total_days = epoch_ms / MS_PER_DAY;
	int64_t remainder_ms = epoch_ms % MS_PER_DAY;
	if (remainder_ms < 0) {
		total_days -= 1;
		remainder_ms += MS_PER_DAY;
	}

	cql::DateTimeValue result = AddDaysForInterval(dt, total_days + unix_jdn - dt.to_julian_day());
	result.hour = static_cast<int32_t>(remainder_ms / MS_PER_HOUR);
	remainder_ms %= MS_PER_HOUR;
	result.minute = static_cast<int32_t>(remainder_ms / MS_PER_MINUTE);
	remainder_ms %= MS_PER_MINUTE;
	result.second = static_cast<int32_t>(remainder_ms / MS_PER_SECOND);
	result.millisecond = static_cast<int32_t>(remainder_ms % MS_PER_SECOND);
	return result;
}

static cql::DateTimeValue StepDateTimeForIntervalPrecision(const cql::DateTimeValue &dt, int direction) {
	switch (dt.precision) {
	case cql::DateTimeValue::Precision::Year:
		return AddMonthsForInterval(dt, 12 * direction);
	case cql::DateTimeValue::Precision::Month:
		return AddMonthsForInterval(dt, direction);
	case cql::DateTimeValue::Precision::Day:
		return AddDaysForInterval(dt, direction);
	case cql::DateTimeValue::Precision::Hour:
		return AddMillisecondsForInterval(dt, static_cast<int64_t>(direction) * 60 * 60 * 1000);
	case cql::DateTimeValue::Precision::Minute:
		return AddMillisecondsForInterval(dt, static_cast<int64_t>(direction) * 60 * 1000);
	case cql::DateTimeValue::Precision::Second:
		return AddMillisecondsForInterval(dt, static_cast<int64_t>(direction) * 1000);
	case cql::DateTimeValue::Precision::Millisecond:
		return AddMillisecondsForInterval(dt, direction);
	}
	return AddMillisecondsForInterval(dt, direction);
}

static Optional<BoundValue> successor_bound(const BoundValue &value) {
	BoundValue result = value;
	switch (value.type) {
	case BoundType::Integer:
		if (!value.int_val || *value.int_val == std::numeric_limits<int64_t>::max()) {
			return NullOpt<BoundValue>();
		}
		result.int_val = Optional<int64_t>(*value.int_val + 1);
		result.raw_str = std::to_string(*result.int_val);
		return Optional<BoundValue>(result);
	case BoundType::Decimal:
		if (!value.dec_val) {
			return NullOpt<BoundValue>();
		}
		{
			double stepped = *value.dec_val + 1e-8;
			result.raw_str = format_decimal_value(stepped);
			// QA-D03-002 (v0.0.30): re-anchor to exact scale-8 double so
			// `1.0 + 1e-8` and `1.00000002 - 1e-8` compare equal as a unit interval.
			result.dec_val = Optional<double>(std::fabs(*value.dec_val) <= 9.0e7
			                                      ? std::strtod(result.raw_str.c_str(), nullptr)
			                                      : stepped);
		}
		return Optional<BoundValue>(result);
	case BoundType::Quantity:
		if (!value.qty_numeric) {
			return NullOpt<BoundValue>();
		}
		{
			double stepped = *value.qty_numeric + 1e-8;
			std::string formatted = format_decimal_value(stepped);
			result.qty_numeric = Optional<double>(std::fabs(*value.qty_numeric) <= 9.0e7
			                                          ? std::strtod(formatted.c_str(), nullptr)
			                                          : stepped);
			std::ostringstream oss;
			oss << "{\"value\":" << formatted << ",\"unit\":\""
			    << escapeJsonString(value.qty_unit) << "\"}";
			result.raw_str = oss.str();
		}
		return Optional<BoundValue>(result);
	case BoundType::DateTime:
	case BoundType::Time:
		if (!value.dt_val) {
			return NullOpt<BoundValue>();
		}
		bool day_precision_datetime = is_day_precision_datetime_marker(value.raw_str);
		result.dt_val = Optional<DateTimeValue>(StepDateTimeForIntervalPrecision(*value.dt_val, 1));
		if (result.dt_val->year > 9999) {
			return NullOpt<BoundValue>();
		}
		result.raw_str = day_precision_datetime ? format_day_precision_datetime(*result.dt_val)
		                                        : result.dt_val->to_string();
		return Optional<BoundValue>(result);
	}
	return NullOpt<BoundValue>();
}

static Optional<BoundValue> predecessor_bound(const BoundValue &value) {
	BoundValue result = value;
	switch (value.type) {
	case BoundType::Integer:
		if (!value.int_val || *value.int_val == std::numeric_limits<int64_t>::min()) {
			return NullOpt<BoundValue>();
		}
		result.int_val = Optional<int64_t>(*value.int_val - 1);
		result.raw_str = std::to_string(*result.int_val);
		return Optional<BoundValue>(result);
	case BoundType::Decimal:
		if (!value.dec_val) {
			return NullOpt<BoundValue>();
		}
		{
			double stepped = *value.dec_val - 1e-8;
			result.raw_str = format_decimal_value(stepped);
			result.dec_val = Optional<double>(std::fabs(*value.dec_val) <= 9.0e7
			                                      ? std::strtod(result.raw_str.c_str(), nullptr)
			                                      : stepped);
		}
		return Optional<BoundValue>(result);
	case BoundType::Quantity:
		if (!value.qty_numeric) {
			return NullOpt<BoundValue>();
		}
		{
			double stepped = *value.qty_numeric - 1e-8;
			std::string formatted = format_decimal_value(stepped);
			result.qty_numeric = Optional<double>(std::fabs(*value.qty_numeric) <= 9.0e7
			                                          ? std::strtod(formatted.c_str(), nullptr)
			                                          : stepped);
			std::ostringstream oss;
			oss << "{\"value\":" << formatted << ",\"unit\":\""
			    << escapeJsonString(value.qty_unit) << "\"}";
			result.raw_str = oss.str();
		}
		return Optional<BoundValue>(result);
	case BoundType::DateTime:
	case BoundType::Time:
		if (!value.dt_val) {
			return NullOpt<BoundValue>();
		}
		bool day_precision_datetime = is_day_precision_datetime_marker(value.raw_str);
		result.dt_val = Optional<DateTimeValue>(StepDateTimeForIntervalPrecision(*value.dt_val, -1));
		if (result.dt_val->year < 1 || result.dt_val->year > 9999) {
			return NullOpt<BoundValue>();
		}
		result.raw_str = day_precision_datetime ? format_day_precision_datetime(*result.dt_val)
		                                        : result.dt_val->to_string();
		return Optional<BoundValue>(result);
	}
	return NullOpt<BoundValue>();
}

static Optional<BoundValue> effective_start_bound(const Interval &iv) {
	if (!iv.low) {
		return NullOpt<BoundValue>();
	}
	return iv.low_closed ? iv.low : successor_bound(*iv.low);
}

static Optional<BoundValue> effective_end_bound(const Interval &iv) {
	if (!iv.high) {
		return NullOpt<BoundValue>();
	}
	return iv.high_closed ? iv.high : predecessor_bound(*iv.high);
}

static Optional<BoundValue> desktop_effective_bound(const Optional<BoundValue> &bound, bool closed, bool lower) {
	if (!bound || closed) {
		return bound;
	}
	// AMUX-287 (owner ruling 2026-12-18: align where the spec is clear): an
	// OPEN bound steps at its AUTHORED precision on the containment surfaces
	// too.  CQL 1.5 §9.28 Start / §9.5 End return the successor/predecessor of
	// the bound, and §6.18 Successor steps "for the lowest specified precision of
	// the value", so the start of Interval(@2024-01, ...) is @2024-02.  The
	// former padding of a partial Date to its first day is what made the
	// native engine disagree with the Python engine here.
	return lower ? successor_bound(*bound) : predecessor_bound(*bound);
}

// Point-type extremum text tables shared by the own-bound and peer-aware
// sentinel resolvers (CQL 1.5 §9.14 Start / §9.15 End; reference engine
// Interval.start / Interval.end getters).
static Optional<std::string> minimum_sentinel_text(const BoundValue &peer) {
	if (peer.type == BoundType::Time) {
		return std::string("T00:00:00.000");
	}
	if (peer.type == BoundType::Integer) {
		// §9.14 Start: Long point type (peer beyond int32 — authored L-ness is
		// erased at translation) sentinels at int64 min (reference MIN_LONG).
		return std::string((peer.int_val && (*peer.int_val > std::numeric_limits<int32_t>::max() ||
		                                     *peer.int_val < std::numeric_limits<int32_t>::min()))
		                       ? "-9223372036854775808"
		                       : "-2147483648");
	}
	if (peer.type == BoundType::Decimal) {
		return std::string("-99999999999999999999.99999999");
	}
	if (peer.type == BoundType::Quantity) {
		// Reference Interval.start getter: Quantity(MIN_DECIMAL, unit).
		return std::string("{\"value\":-99999999999999999999.99999999,\"unit\":\"") +
		       escapeJsonString(peer.qty_unit) + "\"}";
	}
	return std::string(peer.raw_str.find('T') != std::string::npos ? "0001-01-01T00:00:00.000"
	                                                              : "0001-01-01");
}

static Optional<std::string> maximum_sentinel_text(const BoundValue &peer) {
	if (peer.type == BoundType::Time) {
		return std::string("T23:59:59.999");
	}
	if (peer.type == BoundType::Integer) {
		// §9.15 End: Long point type sentinels at int64 max (reference MAX_LONG).
		return std::string((peer.int_val && (*peer.int_val > std::numeric_limits<int32_t>::max() ||
		                                     *peer.int_val < std::numeric_limits<int32_t>::min()))
		                       ? "9223372036854775807"
		                       : "2147483647");
	}
	if (peer.type == BoundType::Decimal) {
		return std::string("99999999999999999999.99999999");
	}
	if (peer.type == BoundType::Quantity) {
		// Reference Interval.end getter: Quantity(MAX_DECIMAL, unit).
		return std::string("{\"value\":99999999999999999999.99999999,\"unit\":\"") +
		       escapeJsonString(peer.qty_unit) + "\"}";
	}
	return std::string(peer.raw_str.find('T') != std::string::npos ? "9999-12-31T23:59:59.999"
	                                                              : "9999-12-31");
}

static Optional<BoundValue> sentinel_start_bound(const Interval &iv) {
	// CQL 1.5 §9.14 Start: a closed null low boundary resolves to the
	// minimum value of the point type (inferred from the high peer bound),
	// mirroring the reference engine Interval.start getter, so Meets /
	// On Or After / On Or Before produce determined results instead of null.
	if (iv.low) {
		return effective_start_bound(iv);
	}
	if (!iv.low_closed || !iv.high) {
		return NullOpt<BoundValue>();
	}
	auto text = minimum_sentinel_text(*iv.high);
	if (!text) {
		return NullOpt<BoundValue>();
	}
	return BoundValue::from_interval_bound_string(*text);
}

// FHIR4-38: Start/End signatures are Interval<T> — BOTH operands of a
// relationship predicate share one point type — so an operand whose own
// opposite bound is ALSO null can still infer T from the peer interval
// (official fixtures TestMaxIntervalStartsFalse / TestMaxIntervalEndsFalse
// pin those cells at a DEFINITE false, while the OPEN form
// Interval(null, null) stays unknown).
static const BoundValue *point_type_sample(const Interval &iv) {
	if (iv.low) {
		return &*iv.low;
	}
	if (iv.high) {
		return &*iv.high;
	}
	return nullptr;
}

static Optional<BoundValue> sentinel_start_bound(const Interval &iv, const Interval &peer_iv) {
	auto own = sentinel_start_bound(iv);
	if (own) {
		return own;
	}
	if (iv.low || !iv.low_closed) {
		return NullOpt<BoundValue>();
	}
	const BoundValue *sample = point_type_sample(peer_iv);
	if (!sample) {
		return NullOpt<BoundValue>();
	}
	auto text = minimum_sentinel_text(*sample);
	if (!text) {
		return NullOpt<BoundValue>();
	}
	return BoundValue::from_interval_bound_string(*text);
}

static Optional<BoundValue> sentinel_end_bound(const Interval &iv) {
	// CQL 1.5 §9.15 End: a closed null high boundary resolves to the
	// maximum value of the point type (inferred from the low peer bound).
	if (iv.high) {
		return effective_end_bound(iv);
	}
	if (!iv.high_closed || !iv.low) {
		return NullOpt<BoundValue>();
	}
	auto text = maximum_sentinel_text(*iv.low);
	if (!text) {
		return NullOpt<BoundValue>();
	}
	return BoundValue::from_interval_bound_string(*text);
}

// FHIR4-38: peer-aware End sentinel — see sentinel_start_bound(iv, peer_iv).
static Optional<BoundValue> sentinel_end_bound(const Interval &iv, const Interval &peer_iv) {
	auto own = sentinel_end_bound(iv);
	if (own) {
		return own;
	}
	if (iv.high || !iv.high_closed) {
		return NullOpt<BoundValue>();
	}
	const BoundValue *sample = point_type_sample(peer_iv);
	if (!sample) {
		return NullOpt<BoundValue>();
	}
	auto text = maximum_sentinel_text(*sample);
	if (!text) {
		return NullOpt<BoundValue>();
	}
	return BoundValue::from_interval_bound_string(*text);
}

static bool effective_interval_empty(const Interval &iv) {
	auto start = effective_start_bound(iv);
	auto end = effective_end_bound(iv);
	if (start && end) {
		int cmp = start->compare(*end);
		return cmp == -2 || cmp > 0;
	}
	return false;
}

static bool interval_definitely_after(const Interval &left, const Interval &right) {
	auto left_start = effective_start_bound(left);
	auto right_end = effective_end_bound(right);
	if (!left_start || !right_end) {
		return false;
	}
	auto cmp = compare_bounds_nullable(*left_start, *right_end);
	return cmp && *cmp > 0;
}

// =====================================================================
// Interval implementation
// =====================================================================

bool is_json_interval(const std::string &str) {
if (str.empty() || str[0] != '{') {
return false;
}
// Distinguish interval JSON (has low/high/start/end) from quantity JSON (has value/unit)
return str.find("\"low\"") != std::string::npos
    || str.find("\"high\"") != std::string::npos
    || str.find("\"start\"") != std::string::npos
    || str.find("\"end\"") != std::string::npos;
}

Optional<BoundValue> parse_point_value(const std::string &str) {
return BoundValue::from_string(str);
}

Optional<Interval> Interval::parse(const std::string &json) {
if (json.empty()) {
return NullOpt<Interval>();
}

// Point value (non-JSON string)
if (json[0] != '{') {
auto point = BoundValue::from_string(json);
if (!point) {
return NullOpt<Interval>();
}
return Interval::from_point(*point);
}

yyjson_doc *doc = yyjson_read(json.c_str(), json.size(), 0);
if (!doc) {
return NullOpt<Interval>();
}

yyjson_val *root = yyjson_doc_get_root(doc);
if (!yyjson_is_obj(root)) {
yyjson_doc_free(doc);
return NullOpt<Interval>();
}

Interval iv;

// Try CQL format: low/high
yyjson_val *low_val = yyjson_obj_get(root, "low");
yyjson_val *high_val = yyjson_obj_get(root, "high");
yyjson_val *start_val = yyjson_obj_get(root, "start");
yyjson_val *end_val = yyjson_obj_get(root, "end");

// CQL format
if (low_val && !yyjson_is_null(low_val)) {
iv.low = parse_bound_from_yyjson(low_val);
}
if (high_val && !yyjson_is_null(high_val)) {
iv.high = parse_bound_from_yyjson(high_val);
}

// FHIR Period format (start/end) — fallback if low/high didn't parse
if (!iv.low && start_val && !yyjson_is_null(start_val)) {
iv.low = parse_bound_from_yyjson(start_val);
}
if (!iv.high && end_val && !yyjson_is_null(end_val)) {
iv.high = parse_bound_from_yyjson(end_val);
}

// Closedness
yyjson_val *low_closed = yyjson_obj_get(root, "lowClosed");
yyjson_val *high_closed = yyjson_obj_get(root, "highClosed");
iv.low_closed = low_closed ? yyjson_get_bool(low_closed) : true;
iv.high_closed = high_closed ? yyjson_get_bool(high_closed) : true;

yyjson_doc_free(doc);

// Set bound_type from whichever bound is present
if (iv.low) {
iv.bound_type = iv.low->type;
} else if (iv.high) {
iv.bound_type = iv.high->type;
}

return Optional<Interval>(iv);
}

Interval Interval::from_point(const BoundValue &point) {
Interval iv;
iv.low = point;
iv.high = point;
iv.low_closed = true;
iv.high_closed = true;
iv.bound_type = point.type;
return iv;
}

Interval Interval::from_datetime_point(const DateTimeValue &point) {
BoundValue bv;
bv.type = BoundType::DateTime;
bv.dt_val = point;
bv.raw_str = point.to_string();
return from_point(bv);
}

// =====================================================================
// Algebra methods — all dispatch through BoundValue::compare()
// =====================================================================

bool Interval::contains_point(const BoundValue &point) const {
if (low) {
int cmp = low->compare(point);
if (cmp == -2) {
return false;
}
if (low_closed) {
if (cmp > 0) {
return false; // low > point
}
} else {
if (cmp >= 0) {
return false; // low >= point
}
}
}
if (high) {
int cmp = point.compare(*high);
if (cmp == -2) {
return false;
}
if (high_closed) {
if (cmp > 0) {
return false; // point > high
}
} else {
if (cmp >= 0) {
return false; // point >= high
}
}
}
return true;
}

// ---------------------------------------------------------------------------
// AMUX-287: no-precision interval relationships over finite temporal bounds,
// written the way CQL 1.5 defines them (mirrors the HL7 reference engine's
// Interval, InEvaluator, IncludedInEvaluator, MeetsEvaluator and
// OverlapsEvaluator, and udf/interval.py::_temporal_ref in the Python engine):
//   §9.28 Start / §9.5 End - a closed bound is the bound; an open bound is its
//                         successor/predecessor at the bound's OWN precision.
//   §8.3 Before et al.  - compared in order down to the COARSER operand's
//                         precision (compare_bounds_nullable).
//   §5 logical operators - three-valued and/or: null AND false is false,
//                         null OR true is true.
// ---------------------------------------------------------------------------
namespace {

bool reference_true(const Optional<bool> &value) {
	return value && *value;
}

Optional<bool> reference_and(const Optional<bool> &left, const Optional<bool> &right) {
	if ((left && !*left) || (right && !*right)) {
		return Optional<bool>(false);
	}
	if (!left || !right) {
		return NullOpt<bool>();
	}
	return Optional<bool>(true);
}

Optional<bool> reference_or(const Optional<bool> &left, const Optional<bool> &right) {
	if ((left && *left) || (right && *right)) {
		return Optional<bool>(true);
	}
	if (!left || !right) {
		return NullOpt<bool>();
	}
	return Optional<bool>(false);
}

// One comparison, one relational reading of it (compare_bounds_nullable gives
// -1 / 0 / 1, or nothing when the pair is uncertain).
enum class ReferenceRelation {
	Before,        // <
	SameOrBefore,  // <=
	Same,          // ==
	SameOrAfter,   // >=
	After,         // >
};

// One comparison, one relational reading of it (compare_bounds_nullable gives
// -1 / 0 / 1, or nothing when the pair is uncertain).
Optional<bool> reference_relation(const BoundValue &left, const BoundValue &right, ReferenceRelation wanted) {
	const auto cmp = compare_bounds_nullable(left, right);
	if (!cmp) {
		return NullOpt<bool>();
	}
	switch (wanted) {
	case ReferenceRelation::Before:
		return Optional<bool>(*cmp < 0);
	case ReferenceRelation::SameOrBefore:
		return Optional<bool>(*cmp <= 0);
	case ReferenceRelation::Same:
		return Optional<bool>(*cmp == 0);
	case ReferenceRelation::SameOrAfter:
		return Optional<bool>(*cmp >= 0);
	case ReferenceRelation::After:
		return Optional<bool>(*cmp > 0);
	}
	return NullOpt<bool>();
}

Optional<bool> ref_same_as(const BoundValue &a, const BoundValue &b) { return reference_relation(a, b, ReferenceRelation::Same); }
Optional<bool> ref_before(const BoundValue &a, const BoundValue &b) { return reference_relation(a, b, ReferenceRelation::Before); }
Optional<bool> ref_after(const BoundValue &a, const BoundValue &b) { return reference_relation(a, b, ReferenceRelation::After); }
Optional<bool> ref_same_or_before(const BoundValue &a, const BoundValue &b) { return reference_relation(a, b, ReferenceRelation::SameOrBefore); }
Optional<bool> ref_same_or_after(const BoundValue &a, const BoundValue &b) { return reference_relation(a, b, ReferenceRelation::SameOrAfter); }

// InEvaluator: a boundary-equal point is in; a point definitely outside is
// not; otherwise start <= point AND point <= end, three-valued.
Optional<bool> ref_in(const BoundValue &point, const BoundValue &start, const BoundValue &end) {
	if (reference_true(ref_same_as(point, start)) || reference_true(ref_same_as(point, end))) {
		return Optional<bool>(true);
	}
	if (reference_true(ref_before(point, start)) || reference_true(ref_after(point, end))) {
		return Optional<bool>(false);
	}
	return reference_and(ref_same_or_after(point, start), ref_same_or_before(point, end));
}

struct ReferenceBounds {
	BoundValue start;
	BoundValue end;
};

bool reference_temporal_type(const BoundValue &bound) {
	return bound.type == BoundType::DateTime || bound.type == BoundType::Time;
}

}  // namespace

bool Interval::reference_applies(const Interval &other) const {
	// Finite temporal bounds of one point type only.  Null bounds keep the
	// sentinel paths (CQL-16 SKEPTIC), numeric and Quantity bounds keep the
	// exact-arithmetic paths.
	if (!low || !high || !other.low || !other.high) {
		return false;
	}
	const BoundType type = low->type;
	if (!reference_temporal_type(*low) || high->type != type || other.low->type != type ||
	    other.high->type != type) {
		return false;
	}
	if (type == BoundType::DateTime) {
		// A Date bound beside a DateTime one is a deliberate non-goal
		// (AMUX-287, Joel 2026-12-18): the spec does not say whether
		// ToDateTime raises a Date's precision and no official fixture
		// states the case, so those operands keep their prior behaviour.
		const bool has_time = low->dt_val && low->dt_val->has_time;
		if ((high->dt_val && high->dt_val->has_time) != has_time ||
		    (other.low->dt_val && other.low->dt_val->has_time) != has_time ||
		    (other.high->dt_val && other.high->dt_val->has_time) != has_time) {
			return false;
		}
	}
	// An open bound needs a representable successor/predecessor.
	if (!low_closed && !successor_bound(*low)) {
		return false;
	}
	if (!high_closed && !predecessor_bound(*high)) {
		return false;
	}
	if (!other.low_closed && !successor_bound(*other.low)) {
		return false;
	}
	if (!other.high_closed && !predecessor_bound(*other.high)) {
		return false;
	}
	return true;
}

ReferenceBounds reference_bounds(const Interval &iv) {
	ReferenceBounds bounds{iv.low_closed ? *iv.low : *successor_bound(*iv.low),
	                        iv.high_closed ? *iv.high : *predecessor_bound(*iv.high)};
	return bounds;
}

Optional<bool> Interval::overlaps_nullable(const Interval &other) const {
	const auto a = reference_bounds(*this);
	const auto b = reference_bounds(other);
	return reference_and(ref_same_or_before(a.start, b.end), ref_same_or_before(b.start, a.end));
}

Optional<bool> Interval::overlaps_before_nullable(const Interval &other) const {
	// OverlapsBefore: the first starts strictly before the second, and they
	// overlap - three-valued.
	const auto a = reference_bounds(*this);
	const auto b = reference_bounds(other);
	return reference_and(ref_before(a.start, b.start), overlaps_nullable(other));
}

Optional<bool> Interval::overlaps_after_nullable(const Interval &other) const {
	// `overlaps after` compares ENDS here, not starts as the reference engine
	// does: the measure fixtures settle it (CMS646).  Only the Start/End
	// comparison and the three-valued `and` follow the reference.
	const auto a = reference_bounds(*this);
	const auto b = reference_bounds(other);
	return reference_and(ref_after(a.end, b.end), overlaps_nullable(other));
}

Optional<bool> Interval::includes_nullable_reference(const Interval &other) const {
	// IncludedInEvaluator for the OTHER interval in THIS one: both of its
	// boundary points inside is true; one of them definitely outside is
	// false; otherwise the two inequalities, three-valued.
	const auto a = reference_bounds(other);
	const auto b = reference_bounds(*this);
	if (reference_true(reference_and(ref_in(a.start, b.start, b.end), ref_in(a.end, b.start, b.end)))) {
		return Optional<bool>(true);
	}
	if (reference_true(ref_before(a.start, b.start)) || reference_true(ref_after(a.end, b.end))) {
		return Optional<bool>(false);
	}
	return reference_and(ref_same_or_after(a.start, b.start), ref_same_or_before(a.end, b.end));
}

Optional<bool> ref_meets_operation(const BoundValue &left_end, const BoundValue &right_start) {
	const auto successor = successor_bound(left_end);
	if (!successor) {
		return NullOpt<bool>();
	}
	return ref_same_as(*successor, right_start);
}

Optional<bool> Interval::meets_before_nullable_reference(const Interval &other) const {
	const auto a = reference_bounds(*this);
	const auto b = reference_bounds(other);
	if (reference_true(ref_after(a.start, b.end))) {
		return Optional<bool>(false);
	}
	if (reference_true(ref_in(a.end, b.start, b.end)) || reference_true(ref_in(a.start, b.start, b.end))) {
		return Optional<bool>(false);
	}
	return ref_meets_operation(a.end, b.start);
}

Optional<bool> Interval::meets_after_nullable_reference(const Interval &other) const {
	const auto a = reference_bounds(*this);
	const auto b = reference_bounds(other);
	if (reference_true(ref_after(b.start, a.end))) {
		return Optional<bool>(false);
	}
	if (reference_true(ref_in(a.end, b.start, b.end)) || reference_true(ref_in(a.start, b.start, b.end)) ||
	    reference_true(ref_in(b.end, a.start, a.end))) {
		return Optional<bool>(false);
	}
	return ref_meets_operation(b.end, a.start);
}

Optional<bool> Interval::meets_nullable_reference(const Interval &other) const {
	const auto a = reference_bounds(*this);
	const auto b = reference_bounds(other);
	if (reference_true(ref_in(a.start, b.start, b.end)) || reference_true(ref_in(a.end, b.start, b.end))) {
		return Optional<bool>(false);
	}
	return reference_or(meets_before_nullable_reference(other), meets_after_nullable_reference(other));
}

Optional<bool> Interval::contains_point_nullable(const BoundValue &point) const {
	const auto start = desktop_effective_bound(low, low_closed, true);
	const auto end = desktop_effective_bound(high, high_closed, false);
	// CQL §In: "comparisons of values are performed with the same semantics as
	// specified for comparison of the point type" - a precision one input has
	// and the other does not makes the comparison null, and seconds and
	// milliseconds are one decimal precision (cql-tests cbba01a: a day-precision
	// point on a millisecond boundary is null, a second-precision one is in).
	// `compare_interval_points` decided both, having read each operand as a full
	// instant.  A temporal bound therefore compares through
	// `compare_bounds_nullable`; a bound stepped from an open bracket is the
	// effective Start/End at the authored precision and is compared the same
	// way.  Mirrors `intervalContains` in udf/interval.py.
	const bool point_temporal = point.type == BoundType::DateTime || point.type == BoundType::Time;
	// One boundary comparison in the orientation "positive means the point is
	// outside": the start against the point, the point against the end.
	auto bound_compare = [&](const Optional<BoundValue> &bound, const BoundValue &a, const BoundValue &b) -> Optional<int> {
		if (!bound) {
			return Optional<int>(0);
		}
		if (point_temporal && bound->type == point.type) {
			// allow_date_promotion = false: a Date POINT keeps its day
			// precision (QA-D04-001), see compare_bounds_nullable.
			return compare_bounds_nullable(a, b, false);
		}
		const int cmp = compare_interval_points(a, b);
		return cmp == -2 ? NullOpt<int>() : Optional<int>(cmp);
	};
	const auto from_start = start ? bound_compare(start, *start, point) : Optional<int>(0);
	const auto to_end = end ? bound_compare(end, point, *end) : Optional<int>(0);
	// Three-valued, like `ref_in` (the reference InEvaluator): a point
	// definitely outside one boundary is not in, whatever the other knows.
	if ((low && !start) || (high && !end)) {
		return Optional<bool>(false);
	}
	if ((from_start && *from_start > 0) || (to_end && *to_end > 0)) {
		return Optional<bool>(false);
	}
	if (!from_start || !to_end || (!low && !low_closed) || (!high && !high_closed)) {
		return NullOpt<bool>();
	}
	return Optional<bool>(true);
}

Optional<bool> Interval::includes_nullable(const Interval &other) const {
	if (reference_applies(other)) {
		return includes_nullable_reference(other);
	}
	if ((!low && !low_closed) || (!high && !high_closed) ||
	    (!other.low && !other.low_closed) || (!other.high && !other.high_closed)) {
		return NullOpt<bool>();
	}
	const auto start = desktop_effective_bound(low, low_closed, true);
	const auto end = desktop_effective_bound(high, high_closed, false);
	const auto other_start = desktop_effective_bound(other.low, other.low_closed, true);
	const auto other_end = desktop_effective_bound(other.high, other.high_closed, false);
	auto compare = [](const Optional<BoundValue> &a, const Optional<BoundValue> &b, bool authored_closed,
	                  bool lower) {
		if (!a || !b) {
			return Optional<int>(a ? 1 : b ? -1 : 0);
		}
		if (authored_closed) {
			return lower ? compare_bounds_nullable(*a, *b) : compare_bounds_nullable(*b, *a);
		}
		const int cmp = lower ? compare_interval_points(*a, *b) : compare_interval_points(*b, *a);
		return cmp == -2 ? NullOpt<int>() : Optional<int>(cmp);
	};
	const auto starts = compare(start, other_start, low_closed && other.low_closed, true);
	const auto ends = compare(end, other_end, high_closed && other.high_closed, false);
	return starts && ends ? Optional<bool>(*starts <= 0 && *ends <= 0) : NullOpt<bool>();
}

bool Interval::contains_interval(const Interval &other) const {
auto this_start = effective_start_bound(*this);
auto this_end = effective_end_bound(*this);
auto other_start = effective_start_bound(other);
auto other_end = effective_end_bound(other);
if (!other_start && this_start) {
return false;
}
if (other_start && this_start) {
int cmp = this_start->compare(*other_start);
if (cmp == -2 || cmp > 0) return false;
}
if (!other_end && this_end) {
return false;
}
if (other_end && this_end) {
int cmp = this_end->compare(*other_end);
if (cmp == -2 || cmp < 0) return false;
}
return !effective_interval_empty(other);
}

bool Interval::properly_contains_point(const BoundValue &point) const {
	// FHIR4-135: CQL 1.5.3 Appendix B §Properly Includes (Interval<T>, T) is
	// "the interval contains the point, and the interval is not a unit interval
	// [point, point]" - containment alone decides the boundary brackets (closed
	// inclusive, open exclusive), which `contains_point` already implements.
	// The previous form additionally REJECTED a point equal to either bound,
	// which was pinned to the pre-#159 fixtures TimeProperContainsFalse /
	// TimeProperInFalse; upstream merged #159 and flipped them to true.
	// Mirrors fhir4ds/cql/duckdb/udf/interval.py::intervalProperlyContains.
	if (!contains_point(point)) {
		return false;
	}
	// QA-D03-002 (v0.0.30): compare effective Start/End (after open-bound
	// successor/predecessor normalization), not raw low/high, so open-bound
	// unit intervals like `(4, 6)` or `(4, 5]` reject proper inclusion of 5.
	auto eff_start = effective_start_bound(*this);
	auto eff_end = effective_end_bound(*this);
	if (eff_start && eff_end && eff_start->compare(*eff_end) == 0) {
		return false; // the unit interval [point, point]
	}
	return true;
}

bool Interval::properly_contains_interval(const Interval &other) const {
return contains_interval(other) && !(*this == other);
}

bool operator==(const Interval &a, const Interval &b) {
auto a_start = effective_start_bound(a);
auto a_end = effective_end_bound(a);
auto b_start = effective_start_bound(b);
auto b_end = effective_end_bound(b);
bool low_eq = false;
if (!a_start && !b_start) {
low_eq = true;
} else if (a_start && b_start) {
low_eq = (a_start->compare(*b_start) == 0);
}
bool high_eq = false;
if (!a_end && !b_end) {
high_eq = true;
} else if (a_end && b_end) {
high_eq = (a_end->compare(*b_end) == 0);
}
return low_eq && high_eq;
}

// Precision-aware interval equality.
//
// Per CQL 1.5.3 §Equal (interval) + §Equal (Date/DateTime/Time):
// mixed-precision temporal bounds make the equality uncertain (null).
// Returns NullOpt for uncertain, otherwise Optional<bool>(true/false).
Optional<bool> Interval::equals_nullable(const Interval &other) const {
auto a_start = effective_start_bound(*this);
auto a_end = effective_end_bound(*this);
auto b_start = effective_start_bound(other);
auto b_end = effective_end_bound(other);
Optional<bool> low_eq;
if (!a_start && !b_start) {
low_eq = Optional<bool>(true);
} else if (a_start && b_start) {
low_eq = bound_equals_nullable(*a_start, *b_start);
} else {
// One side null, the other not. Per CQL 1.5 §Equal (interval, via
// Start/End): a CLOSED null bound is unknown, so the equality is
// uncertain (NullOpt). An OPEN null bound is unbounded, which is
// definitely unequal to a finite bound (false). Callers with
// never-null semantics (Equivalent) coerce uncertainty to false.
const Interval &null_side = a_start ? other : *this;
low_eq = null_side.low_closed ? NullOpt<bool>() : Optional<bool>(false);
}
Optional<bool> high_eq;
if (!a_end && !b_end) {
high_eq = Optional<bool>(true);
} else if (a_end && b_end) {
high_eq = bound_equals_nullable(*a_end, *b_end);
} else {
const Interval &null_side = a_end ? other : *this;
high_eq = null_side.high_closed ? NullOpt<bool>() : Optional<bool>(false);
}
if (!low_eq.has_value() || !high_eq.has_value()) {
return NullOpt<bool>();
}
return Optional<bool>(low_eq.value() && high_eq.value());
}

bool Interval::overlaps(const Interval &other) const {
if (effective_interval_empty(*this) || effective_interval_empty(other)) {
return false;
}
auto this_start = effective_start_bound(*this);
auto this_end = effective_end_bound(*this);
auto other_start = effective_start_bound(other);
auto other_end = effective_end_bound(other);
if (this_start && other_end) {
int cmp = other_end->compare(*this_start);
if (cmp == -2 || cmp < 0) return false;
}
if (this_end && other_start) {
int cmp = this_end->compare(*other_start);
if (cmp == -2 || cmp < 0) return false;
}
return true;
}

bool Interval::before(const Interval &other) const {
if (!high || !other.low) {
return false;
}
int cmp = high->compare(*other.low);
if (cmp == -2) {
return false;
}
if (high_closed && other.low_closed) {
return cmp < 0;
}
return cmp <= 0;
}

bool Interval::after(const Interval &other) const {
return other.before(*this);
}

bool Interval::meets(const Interval &other) const {
return meets_before(other) || meets_after(other);
}

bool Interval::meets_before(const Interval &other) const {
	auto this_end = effective_end_bound(*this);
	auto other_start = effective_start_bound(other);
	if (!this_end || !other_start) {
	return false;
	}
	auto successor = successor_bound(*this_end);
	return successor && successor->compare(*other_start) == 0;
}

bool Interval::meets_after(const Interval &other) const {
return other.meets_before(*this);
}

Optional<bool> Interval::properly_contains_point_nullable(const BoundValue &point) const {
	// FHIR4-135: contains (with the authored bracket) && not the unit interval.
	// Same rule as properly_contains_point above; see the Python authority.
	// A Date POINT keeps its day precision, as in contains_point_nullable
	// (QA-D04-001).
	if (low) {
		auto cmp = compare_bounds_nullable(*low, point, false);
		if (!cmp) {
			return NullOpt<bool>();
		}
		if (low_closed ? (*cmp > 0) : (*cmp >= 0)) {
			return Optional<bool>(false);
		}
	}
	if (high) {
		auto cmp = compare_bounds_nullable(point, *high, false);
		if (!cmp) {
			return NullOpt<bool>();
		}
		if (high_closed ? (*cmp > 0) : (*cmp >= 0)) {
			return Optional<bool>(false);
		}
	}
	// QA-D03-002 (v0.0.30): compare effective Start/End (after open-bound
	// successor/predecessor normalization), not raw low/high, so open-bound
	// unit intervals like `(4, 6)`, `(4, 5]`, `[5, 6)`, `(@2024-01-01,
	// @2024-01-03)`, `(1.0, 1.00000002)` return false matching desktop.
	auto eff_start = effective_start_bound(*this);
	auto eff_end = effective_end_bound(*this);
	if (eff_start && eff_end) {
		auto span = compare_bounds_nullable(*eff_start, *eff_end);
		if (span && *span == 0) {
			return Optional<bool>(false); // the unit interval [point, point]
		}
	}
	return Optional<bool>(true);
}

static bool interval_open_null_uncertain(const Interval &iv) {
	if (!iv.low && !iv.low_closed) {
		return true;
	}
	if (!iv.high && !iv.high_closed) {
		return true;
	}
	return false;
}

// CQL §Start / §End over an OPEN null boundary: the boundary is an
// UNCERTAINTY, not a point.  Each range is (lowest, highest) possible value;
// nothing when the point type or the other end of the uncertainty is unknown.
// Mirrors Python `_end_range` / `_start_range`.
static Optional<std::pair<BoundValue, BoundValue>> end_range(const Interval &iv) {
	if (auto v = effective_end_bound(iv)) {
		return Optional<std::pair<BoundValue, BoundValue>>(std::make_pair(*v, *v));
	}
	if (!iv.low) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	auto text = maximum_sentinel_text(*iv.low);
	auto maximum = text ? BoundValue::from_interval_bound_string(*text) : NullOpt<BoundValue>();
	if (!maximum) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	if (iv.high_closed) {
		return Optional<std::pair<BoundValue, BoundValue>>(std::make_pair(*maximum, *maximum));
	}
	if (!iv.low_closed) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	auto low = sentinel_start_bound(iv);
	if (!low) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	return Optional<std::pair<BoundValue, BoundValue>>(std::make_pair(*low, *maximum));
}

static Optional<std::pair<BoundValue, BoundValue>> start_range(const Interval &iv) {
	if (auto v = effective_start_bound(iv)) {
		return Optional<std::pair<BoundValue, BoundValue>>(std::make_pair(*v, *v));
	}
	if (!iv.high) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	auto text = minimum_sentinel_text(*iv.high);
	auto minimum = text ? BoundValue::from_interval_bound_string(*text) : NullOpt<BoundValue>();
	if (!minimum) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	if (iv.low_closed) {
		return Optional<std::pair<BoundValue, BoundValue>>(std::make_pair(*minimum, *minimum));
	}
	if (!iv.high_closed) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	auto high = sentinel_end_bound(iv);
	if (!high) {
		return NullOpt<std::pair<BoundValue, BoundValue>>();
	}
	return Optional<std::pair<BoundValue, BoundValue>>(std::make_pair(*minimum, *high));
}

// §Meets: "the ending point of the first interval is equal to the predecessor of
// the starting point of the second", evaluated over the uncertainties an OPEN
// null boundary makes of Start/End.  TRUE when every possible pair matches,
// FALSE when no possible pair can (cql-tests b6c8df1: `Interval(null, 5] meets
// after Interval[11, null)` is false, the first start is at most 5 and the
// second end at least 11), otherwise unknown.  Mirrors Python
// `_meets_before_with_uncertain_bounds`.
static Optional<bool> meets_before_over_uncertainties(const Interval &left, const Interval &right) {
	const auto ends = end_range(left);
	const auto starts = start_range(right);
	if (!ends || !starts) {
		if (interval_definitely_after(left, right)) {
			return Optional<bool>(false);
		}
		return NullOpt<bool>();
	}
	// Predecessor of the possible starts; absent when the step left the point
	// type, i.e. that side of the range is unbounded.
	const auto pred_low = predecessor_bound(starts->first);
	const auto pred_high = predecessor_bound(starts->second);
	if (!pred_low && !pred_high) {
		// The start is exactly the point-type minimum: nothing meets it from
		// before (the existing unrepresentable-predecessor behaviour).
		return Optional<bool>(false);
	}
	const auto cmp_low = pred_high ? compare_bounds_nullable(ends->first, *pred_high) : NullOpt<int>();
	const auto cmp_high = pred_low ? compare_bounds_nullable(ends->second, *pred_low) : NullOpt<int>();
	if ((cmp_low && *cmp_low > 0) || (cmp_high && *cmp_high < 0)) {
		return Optional<bool>(false);
	}
	if (!cmp_low || !cmp_high) {
		return NullOpt<bool>();
	}
	const auto ends_fixed = compare_bounds_nullable(ends->first, ends->second);
	const auto starts_fixed = compare_bounds_nullable(starts->first, starts->second);
	if (ends_fixed && *ends_fixed == 0 && starts_fixed && *starts_fixed == 0 && *cmp_low == 0 && *cmp_high == 0) {
		return Optional<bool>(true);
	}
	return NullOpt<bool>();
}

Optional<bool> Interval::meets_before_nullable(const Interval &other) const {
	if (reference_applies(other)) {
		return meets_before_nullable_reference(other);
	}
	if (interval_open_null_uncertain(*this) || interval_open_null_uncertain(other)) {
		return meets_before_over_uncertainties(*this, other);
	}
	auto this_end = sentinel_end_bound(*this);
	auto other_start = sentinel_start_bound(other);
	if (!this_end || !other_start) {
		if (interval_definitely_after(*this, other)) {
			return Optional<bool>(false);
		}
		return NullOpt<bool>();
	}
	auto successor = successor_bound(*this_end);
	if (!successor) {
		// Successor overflow (this_end is the maximum point-type sentinel,
		// e.g. a closed null high bound): no value can follow it, so the
		// intervals cannot meet (reference isMax guard returns false).
		return Optional<bool>(false);
	}
	auto cmp = compare_bounds_nullable(*successor, *other_start);
	if (!cmp) {
		return NullOpt<bool>();
	}
	return Optional<bool>(*cmp == 0);
}

Optional<bool> Interval::meets_after_nullable(const Interval &other) const {
	if (reference_applies(other)) {
		// Not a mirror of meets-before: the reference guards differ.
		return meets_after_nullable_reference(other);
	}
	return other.meets_before_nullable(*this);
}

Optional<bool> Interval::meets_nullable(const Interval &other) const {
	if (reference_applies(other)) {
		return meets_nullable_reference(other);
	}
	auto before = meets_before_nullable(other);
	if (before && *before) {
		return Optional<bool>(true);
	}
	auto after = meets_after_nullable(other);
	if (after && *after) {
		return Optional<bool>(true);
	}
	if (!before || !after) {
		return NullOpt<bool>();
	}
	return Optional<bool>(false);
}

bool Interval::includes(const Interval &other) const {
return contains_interval(other);
}

bool Interval::properly_includes(const Interval &other) const {
return properly_contains_interval(other);
}

bool Interval::overlaps_before(const Interval &other) const {
if (!overlaps(other)) {
return false;
}
auto this_start = effective_start_bound(*this);
auto other_start = effective_start_bound(other);
if (!this_start && other_start) return true;
if (this_start && !other_start) return false;
if (!this_start && !other_start) return false;
int cmp = this_start->compare(*other_start);
return cmp != -2 && cmp < 0;
}

bool Interval::overlaps_after(const Interval &other) const {
if (!overlaps(other)) {
return false;
}
auto this_end = effective_end_bound(*this);
auto other_end = effective_end_bound(other);
if (!this_end && other_end) return true;
if (this_end && !other_end) return false;
if (!this_end && !other_end) return false;
int cmp = this_end->compare(*other_end);
return cmp != -2 && cmp > 0;
}

Optional<bool> Interval::starts_same_nullable(const Interval &other) const {
	// CQL 1.5 §19.30 Starts via §9.14/§9.15 Start/End: a CLOSED null bound is
	// the point-type extremum (a definite value), only an OPEN null bound is
	// unknown. FHIR4-38: the point type is inferred from the peer interval when
	// this operand's own opposite bound is null too.
	auto this_start = sentinel_start_bound(*this, other);
	auto other_start = sentinel_start_bound(other, *this);
	if (!this_start || !other_start) {
		return NullOpt<bool>();
	}
	if (this_start->compare(*other_start) != 0) {
		return false;
	}
	auto this_end = sentinel_end_bound(*this, other);
	auto other_end = sentinel_end_bound(other, *this);
	if (!this_end || !other_end) {
		return NullOpt<bool>();
	}
	int cmp = this_end->compare(*other_end);
	return cmp != -2 && cmp <= 0;
}

bool Interval::starts_same(const Interval &other) const {
	auto res = starts_same_nullable(other);
	return res ? *res : false;
}

Optional<bool> Interval::ends_same_nullable(const Interval &other) const {
	// CQL 1.5 §19.13 Ends via §9.14/§9.15 — see starts_same_nullable.
	auto this_end = sentinel_end_bound(*this, other);
	auto other_end = sentinel_end_bound(other, *this);
	if (!this_end || !other_end) {
		return NullOpt<bool>();
	}
	if (this_end->compare(*other_end) != 0) {
		return false;
	}
	auto this_start = sentinel_start_bound(*this, other);
	auto other_start = sentinel_start_bound(other, *this);
	if (!this_start || !other_start) {
		return NullOpt<bool>();
	}
	int cmp = this_start->compare(*other_start);
	return cmp != -2 && cmp >= 0;
}

bool Interval::ends_same(const Interval &other) const {
	auto res = ends_same_nullable(other);
	return res ? *res : false;
}

Optional<int64_t> Interval::width_days() const {
if (!low || !high) {
return NullOpt<int64_t>();
}
if (bound_type == BoundType::DateTime) {
if (!low->dt_val || !high->dt_val) {
return NullOpt<int64_t>();
}
return high->dt_val->to_julian_day() - low->dt_val->to_julian_day();
}
if (bound_type == BoundType::Integer && low->int_val && high->int_val) {
return *high->int_val - *low->int_val;
}
return NullOpt<int64_t>();
}


// CQL-17 HISTORIAN QA-003: mixed Integer/Decimal interval bounds must be
// computed numerically after CQL §2 implicit Integer->Decimal conversion.
// Interval::parse sets bound_type from the LOW bound only, so a
// mixed interval (e.g. Interval[1, 5.5]) needs a cross-type fallback here,
// mirroring the BoundValue::compare numeric cross-type fix (CQL-16 QA-002).
static cql::Optional<double> NumericBoundValue(const cql::BoundValue &bound) {
	if (bound.dec_val) {
		return cql::Optional<double>(*bound.dec_val);
	}
	if (bound.int_val) {
		return cql::Optional<double>(static_cast<double>(*bound.int_val));
	}
	return cql::NullOpt<double>();
}

Optional<std::string> Interval::width_string() const {
auto start = effective_start_bound(*this);
auto end = effective_end_bound(*this);
if (!start || !end) {
return NullOpt<std::string>();
}
switch (bound_type) {
case BoundType::Integer:
if (start->int_val && end->int_val) {
	// CQL §Width: the result has the point type (Integer or Long), and the
	// §Arithmetic Operators header makes an unrepresentable result null,
	// exactly as for Size: Long MIN..MAX is 2^64 - 1 and is null (Python
	// `interval_width`). Authored Long-ness is erased at translation, so a
	// bound outside int32 is the only recoverable Long signal.
	const int64_t int_min = -2147483647LL - 1;
	const int64_t int_max = 2147483647LL;
	const bool long_point_type = *start->int_val < int_min || *start->int_val > int_max ||
	                             *end->int_val < int_min || *end->int_val > int_max;
	__int128 start_w = static_cast<__int128>(*start->int_val);
	__int128 end_w = static_cast<__int128>(*end->int_val);
	__int128 width = (end_w < start_w) ? 0 : end_w - start_w;
	const __int128 width_limit = long_point_type ? static_cast<__int128>(9223372036854775807LL) : int_max;
	if (width > width_limit) {
		return NullOpt<std::string>();
	}
	return Optional<std::string>(std::to_string(static_cast<long long>(width)));
}
// CQL-17 HISTORIAN QA-003: mixed Integer/Decimal bounds.
if (auto s_num = NumericBoundValue(*start)) {
if (auto e_num = NumericBoundValue(*end)) {
return Optional<std::string>(format_decimal_value(*e_num - *s_num));
}
}
break;
case BoundType::Decimal:
if (start->dec_val && end->dec_val) {
return Optional<std::string>(format_decimal_value(*end->dec_val - *start->dec_val));
}
// CQL-17 HISTORIAN QA-003: mixed Integer/Decimal bounds.
if (auto s_num = NumericBoundValue(*start)) {
if (auto e_num = NumericBoundValue(*end)) {
return Optional<std::string>(format_decimal_value(*e_num - *s_num));
}
}
break;
case BoundType::Quantity:
{
auto start_q = parse_quantity_json(start->raw_str);
auto end_converted = quantity_convert(end->raw_str, start->qty_unit);
auto end_q = end_converted ? parse_quantity_json(*end_converted) : NullOpt<ParsedQuantity>();
if (start_q && end_q) {
	return format_quantity_json({end_q->value - start_q->value, start->qty_unit, start_q->system});
}
}
break;
case BoundType::DateTime:
if (start->dt_val && end->dt_val) {
std::ostringstream oss;
oss << (end->dt_val->to_julian_day() - start->dt_val->to_julian_day());
return Optional<std::string>(oss.str());
}
break;
case BoundType::Time:
break;
}
return NullOpt<std::string>();
}

Optional<std::string> Interval::size_string() const {
auto start = effective_start_bound(*this);
auto end = effective_end_bound(*this);
if (!start || !end) {
return NullOpt<std::string>();
}
switch (bound_type) {
case BoundType::Integer:
if (start->int_val && end->int_val) {
	// CQL-17 EXPLORER QA-003: Long MIN..MAX size = 2^64 which overflows
	// both int64_t and uint64_t. Use unsigned __int128 to compute exactly.
	__int128 start_w = static_cast<__int128>(*start->int_val);
	__int128 end_w = static_cast<__int128>(*end->int_val);
	unsigned __int128 size = (end_w < start_w) ? 0
	    : static_cast<unsigned __int128>(end_w - start_w) + 1;
	// CQL §Size: the result has the point type (Integer or Long), and the
	// §Arithmetic Operators header makes an unrepresentable result null
	// (cql-tests SizeOfIntegerRangeOverflow: Size(Interval[-2147483648,
	// 2147483647]) is null; SizeToLongMaximum is representable). Authored
	// Long-ness is erased at translation, so a bound outside int32 is the
	// only recoverable Long signal (Python `_is_long_peer`).
	const int64_t int_min = -2147483647LL - 1;
	const int64_t int_max = 2147483647LL;
	const bool long_point_type = *start->int_val < int_min || *start->int_val > int_max ||
	                             *end->int_val < int_min || *end->int_val > int_max;
	const unsigned __int128 size_limit = static_cast<unsigned __int128>(
	    long_point_type ? 9223372036854775807LL : int_max);
	if (size > size_limit) {
		return NullOpt<std::string>();
	}
	char buf[42];
	int pos = sizeof(buf) - 1;
	buf[pos--] = '\0';
	if (size == 0) {
	    buf[pos--] = '0';
	} else {
	    while (size > 0) {
	        buf[pos--] = '0' + static_cast<int>(size % 10);
	        size /= 10;
	    }
	}
	return Optional<std::string>(std::string(buf + pos + 1));
}
// CQL-17 HISTORIAN QA-003: mixed Integer/Decimal bounds.
if (auto s_num = NumericBoundValue(*start)) {
	if (auto e_num = NumericBoundValue(*end)) {
		return Optional<std::string>(format_decimal_value(*e_num - *s_num + 1e-8));
	}
}
break;
case BoundType::Decimal:
if (start->dec_val && end->dec_val) {
	return Optional<std::string>(format_decimal_value(*end->dec_val - *start->dec_val + 1e-8));
}
// CQL-17 HISTORIAN QA-003: mixed Integer/Decimal bounds.
if (auto s_num = NumericBoundValue(*start)) {
	if (auto e_num = NumericBoundValue(*end)) {
		return Optional<std::string>(format_decimal_value(*e_num - *s_num + 1e-8));
	}
}
break;
case BoundType::Quantity:
{
auto start_q = parse_quantity_json(start->raw_str);
auto end_converted = quantity_convert(end->raw_str, start->qty_unit);
auto end_q = end_converted ? parse_quantity_json(*end_converted) : NullOpt<ParsedQuantity>();
if (start_q && end_q) {
	return format_quantity_json({end_q->value - start_q->value + 1e-8, start->qty_unit, start_q->system});
}
}
break;
case BoundType::DateTime:
case BoundType::Time:
break;
}
return NullOpt<std::string>();
}

static std::string accessor_bound_text(const Optional<BoundValue> &bound, bool closed) {
	if (!bound) {
		return "";
	}
	if (!closed && bound->type == BoundType::DateTime && bound->dt_val && bound->dt_val->has_time &&
	    bound->dt_val->precision >= DateTimeValue::Precision::Second) {
		// An open second- or millisecond-precision DateTime boundary is a
		// computed value. The desktop accessor emits a full ISO timestamp,
		// with six fractional digits if the computed millisecond is nonzero.
		// A boundary written to hour or minute precision keeps that precision
		// (AMUX-287: the successor of an hour-precision bound stays
		// hour-precision, as in the Python engine).
		auto dt = *bound->dt_val;
		dt.precision = dt.millisecond ? DateTimeValue::Precision::Millisecond : DateTimeValue::Precision::Second;
		auto text = dt.to_string();
		if (dt.millisecond && text.size() >= 23 && text[19] == '.') {
			text.insert(23, "000");
		}
		if (dt.has_tz && dt.tz_offset_minutes == 0) {
			text.replace(text.size() - 1, 1, "+00:00");
		}
		return text;
	}
	return bound->to_string();
}

std::string Interval::start_string() const {
	auto start = effective_start_bound(*this);
	return start ? start->to_string() : "";
}

std::string Interval::end_string() const {
	auto end = effective_end_bound(*this);
	return end ? end->to_string() : "";
}

std::string Interval::accessor_string(bool want_start) const {
	// AMUX-287: Start/End step an OPEN bound at its AUTHORED precision (CQL
	// 1.5 §9.28/§9.5 with §6.18 Successor/Predecessor: "adding/subtracting
	// a time-unit quantity for the lowest specified precision of the value"),
	// so start of Interval(@2020-01, ...) is @2020-02.  The desktop padding
	// of a partial Date to its first day is not applied here.
	auto effective = [](const Optional<BoundValue> &bound, bool closed, bool lower) {
		if (!bound || closed) {
			return bound;
		}
		return lower ? successor_bound(*bound) : predecessor_bound(*bound);
	};
	return want_start ? accessor_bound_text(effective(low, low_closed, true), low_closed)
	                  : accessor_bound_text(effective(high, high_closed, false), high_closed);
}

static void append_bound_json(std::ostringstream &oss, const char *key, const Optional<BoundValue> &bound) {
oss << "\"" << key << "\": ";
if (!bound) {
oss << "null";
return;
}
std::string s = bound->to_string();
if (bound->type == BoundType::Quantity && !s.empty() && s[0] == '{') {
oss << s;
} else {
oss << "\"" << escapeJsonString(s) << "\"";
}
}

std::string Interval::to_json() const {
std::ostringstream oss;
oss << "{";
append_bound_json(oss, "low", low);
oss << ", ";
append_bound_json(oss, "high", high);
oss << ", \"lowClosed\": " << (low_closed ? "true" : "false");
oss << ", \"highClosed\": " << (high_closed ? "true" : "false");
oss << "}";
return oss.str();
}

// A FHIR Period list element with no `start` has an UNKNOWN start, not an unbounded one.
// Mirrors the desktop authority (`_period_dict_to_interval` in udf/interval.py): the low
// bound is emitted open, so it never reaches back to the point-type minimum and never merges
// with an earlier interval. A missing `end` stays a closed null high bound (ongoing period).
static bool is_period_with_unknown_start(const std::string &element_json) {
	if (element_json.empty() || element_json[0] != '{') {
		return false;
	}
	yyjson_doc *doc = yyjson_read(element_json.c_str(), element_json.size(), 0);
	if (!doc) {
		return false;
	}
	yyjson_val *root = yyjson_doc_get_root(doc);
	const bool rule = yyjson_is_obj(root) && !yyjson_obj_get(root, "low") &&
	                  !yyjson_obj_get(root, "high") && !yyjson_obj_get(root, "lowClosed") &&
	                  (yyjson_obj_get(root, "start") || yyjson_obj_get(root, "end"));
	yyjson_doc_free(doc);
	return rule;
}

std::vector<Interval> parse_interval_array(const std::string &json_array) {
std::vector<Interval> result;
if (json_array.empty()) {
return result;
}

yyjson_doc *doc = yyjson_read(json_array.c_str(), json_array.size(), 0);
if (!doc) {
return result;
}

yyjson_val *root = yyjson_doc_get_root(doc);
if (!yyjson_is_arr(root)) {
yyjson_doc_free(doc);
return result;
}

size_t arr_idx, arr_max;
yyjson_val *elem;
yyjson_arr_foreach(root, arr_idx, arr_max, elem) {
if (yyjson_is_obj(elem)) {
char *elem_json = yyjson_val_write(elem, 0, NULL);
if (elem_json) {
auto iv = Interval::parse(elem_json);
if (iv) {
if (!iv->low && is_period_with_unknown_start(std::string(elem_json))) {
	iv->low_closed = false;
}
result.push_back(*iv);
}
free(elem_json);
}
} else if (yyjson_is_str(elem)) {
const char *str_val = yyjson_get_str(elem);
if (str_val) {
auto iv = Interval::parse(str_val);
if (iv) {
if (!iv->low && is_period_with_unknown_start(std::string(str_val))) {
	iv->low_closed = false;
}
result.push_back(*iv);
}
}
}
}
yyjson_doc_free(doc);
return result;
}

// =====================================================================
// Interval set operations
// =====================================================================

Optional<bool> Interval::on_or_after(const Interval &a, const Interval &b) {
	auto a_start = sentinel_start_bound(a);
	auto b_end = sentinel_end_bound(b);
	if (!a_start || !b_end) return NullOpt<bool>();
	auto cmp = compare_bounds_nullable(*a_start, *b_end);
	if (!cmp) return NullOpt<bool>();
	return Optional<bool>(*cmp >= 0);
}

Optional<bool> Interval::on_or_before(const Interval &a, const Interval &b) {
	auto a_end = sentinel_end_bound(a);
	auto b_start = sentinel_start_bound(b);
	if (!a_end || !b_start) return NullOpt<bool>();
	auto cmp = compare_bounds_nullable(*a_end, *b_start);
	if (!cmp) return NullOpt<bool>();
	return Optional<bool>(*cmp <= 0);
}

Optional<Interval> Interval::intersect(const Interval &a_raw, const Interval &b_raw) {
// CQL 1.5 §9.9 Intersect is defined in terms of the Start and End operators
// (§9.14/§9.15): open discrete bounds participate through their effective
// successor/predecessor values, and the result bounds are closed (reference
// IntersectEvaluator: new Interval(max, true, min, true)). Normalize open
// finite bounds before the raw-bound min/max so Interval[1,5) intersect
// Interval[4,8] is [4,4], matching the Python authority (which normalizes
// open bounds at parse time). Null-bound semantics (closed null = unbounded
// sentinel per the campaign doctrine, open null = unknown) are untouched.
Interval a = a_raw;
if (a.low && !a.low_closed) {
auto eff = successor_bound(*a.low);
if (eff) {
a.low = eff;
a.low_closed = true;
}
}
if (a.high && !a.high_closed) {
auto eff = predecessor_bound(*a.high);
if (eff) {
a.high = eff;
a.high_closed = true;
}
}
Interval b = b_raw;
if (b.low && !b.low_closed) {
auto eff = successor_bound(*b.low);
if (eff) {
b.low = eff;
b.low_closed = true;
}
}
if (b.high && !b.high_closed) {
auto eff = predecessor_bound(*b.high);
if (eff) {
b.high = eff;
b.high_closed = true;
}
}

// New low = max(a.low, b.low)
// New high = min(a.high, b.high)
Interval result;
result.bound_type = a.bound_type;

if (!a.low && !b.low) {
// Both unbounded below
result.low_closed = a.low_closed && b.low_closed;
} else if (!a.low) {
if (a.low_closed) {
result.low = b.low;
result.low_closed = b.low_closed;
} else {
result.low = NullOpt<BoundValue>();
result.low_closed = a.low_closed;
}
} else if (!b.low) {
if (b.low_closed) {
result.low = a.low;
result.low_closed = a.low_closed;
} else {
result.low = NullOpt<BoundValue>();
result.low_closed = b.low_closed;
}
} else {
int cmp = a.low->compare(*b.low);
if (cmp == -2) return NullOpt<Interval>();
if (cmp > 0) {
result.low = a.low;
result.low_closed = a.low_closed;
} else if (cmp < 0) {
result.low = b.low;
result.low_closed = b.low_closed;
} else {
result.low = a.low;
result.low_closed = a.low_closed && b.low_closed;
}
}

	if (!a.high && !b.high) {
	result.high = NullOpt<BoundValue>();
	result.high_closed = a.high_closed && b.high_closed;
	} else if (!a.high) {
	if (a.high_closed) {
	result.high = b.high;
	result.high_closed = b.high_closed;
	} else {
	result.high = NullOpt<BoundValue>();
	result.high_closed = a.high_closed;
	}
	} else if (!b.high) {
	if (b.high_closed) {
	result.high = a.high;
	result.high_closed = a.high_closed;
	} else {
	result.high = NullOpt<BoundValue>();
	result.high_closed = b.high_closed;
	}
	} else {
	int cmp = a.high->compare(*b.high);
if (cmp == -2) return NullOpt<Interval>();
if (cmp < 0) {
result.high = a.high;
result.high_closed = a.high_closed;
} else if (cmp > 0) {
result.high = b.high;
result.high_closed = b.high_closed;
} else {
result.high = a.high;
result.high_closed = a.high_closed && b.high_closed;
}
}

// Check if result is valid (non-empty)
if (result.low && result.high) {
int cmp = result.low->compare(*result.high);
if (cmp > 0) return NullOpt<Interval>();
if (cmp == 0 && !(result.low_closed && result.high_closed)) return NullOpt<Interval>();
}

return Optional<Interval>(result);
}

Optional<Interval> Interval::union_of(const Interval &a, const Interval &b) {
// Intervals must overlap or meet for union to be valid
if (!a.overlaps(b) && !a.meets(b) && !b.meets(a)) {
return NullOpt<Interval>();
}

Interval result;
result.bound_type = a.bound_type;
auto a_start = effective_start_bound(a);
auto b_start = effective_start_bound(b);
auto a_end = effective_end_bound(a);
auto b_end = effective_end_bound(b);

// Min of effective starts
if (!a_start) {
result.low_closed = a.low_closed;
} else if (!b_start) {
result.low_closed = b.low_closed;
} else {
int cmp = a_start->compare(*b_start);
if (cmp == -2) return NullOpt<Interval>();
if (cmp < 0) {
result.low = a_start;
result.low_closed = true;
} else if (cmp > 0) {
result.low = b_start;
result.low_closed = true;
} else {
result.low = a_start;
result.low_closed = true;
}
}

// Max of effective ends
if (!a_end) {
result.high_closed = a.high_closed;
} else if (!b_end) {
result.high_closed = b.high_closed;
} else {
int cmp = a_end->compare(*b_end);
if (cmp == -2) return NullOpt<Interval>();
if (cmp > 0) {
result.high = a_end;
result.high_closed = true;
} else if (cmp < 0) {
result.high = b_end;
result.high_closed = true;
} else {
result.high = a_end;
result.high_closed = true;
}
}

return Optional<Interval>(result);
}

Optional<Interval> Interval::except_of(const Interval &a, const Interval &b) {
// CQL §9.3 / §19.12: incompatible quantity dimensions must yield NULL.
// Interval::overlaps returns false when BoundValue::compare returns -2
// (incomparable, e.g. Quantity dimensions g vs cm). Treat that uncertainty
// as NULL rather than "no overlap → return a", otherwise except_of silently
// returns interval1 unchanged for incompatible bounds.
auto a_start = effective_start_bound(a);
auto a_end = effective_end_bound(a);
auto b_start = effective_start_bound(b);
auto b_end = effective_end_bound(b);
if (a_start && b_end) {
int cmp = b_end->compare(*a_start);
if (cmp == -2) return NullOpt<Interval>();
}
if (a_end && b_start) {
int cmp = a_end->compare(*b_start);
if (cmp == -2) return NullOpt<Interval>();
}

// If no overlap, return a
if (!a.overlaps(b)) {
return Optional<Interval>(a);
}

// Check if b completely contains a → return null
if (b.contains_interval(a)) {
return NullOpt<Interval>();
}

// Determine which portion of a remains
bool has_left = false;
bool has_right = false;

if (a.low && b.low) {
int cmp = b.low->compare(*a.low);
if (cmp > 0) has_left = true;
} else if (b.low && !a.low) {
has_left = true;
}

if (a.high && b.high) {
int cmp = b.high->compare(*a.high);
if (cmp < 0) has_right = true;
} else if (b.high && !a.high) {
has_right = true;
}

// CQL except returns only one contiguous interval
if (has_left && has_right) {
return NullOpt<Interval>();
}

Interval result;
result.bound_type = a.bound_type;

if (has_left) {
result.low = a.low;
result.low_closed = a.low_closed;
if (b.low_closed && b.low) {
auto pred = predecessor_bound(*b.low);
if (!pred) return NullOpt<Interval>();
result.high = pred;
} else {
result.high = b.low;
}
result.high_closed = true;
return Optional<Interval>(result);
}

if (has_right) {
if (b.high_closed && b.high) {
auto succ = successor_bound(*b.high);
if (!succ) return NullOpt<Interval>();
result.low = succ;
} else {
result.low = b.high;
}
result.low_closed = true;
result.high = a.high;
result.high_closed = a.high_closed;
return Optional<Interval>(result);
}

return NullOpt<Interval>();
}

// =====================================================================
// Precision-aware interval comparisons
// =====================================================================

Optional<DateTimeValue::Precision> precision_from_string(const std::string &s) {
if (s == "year") return DateTimeValue::Precision::Year;
if (s == "month") return DateTimeValue::Precision::Month;
if (s == "day") return DateTimeValue::Precision::Day;
if (s == "hour") return DateTimeValue::Precision::Hour;
if (s == "minute") return DateTimeValue::Precision::Minute;
if (s == "second") return DateTimeValue::Precision::Second;
if (s == "millisecond") return DateTimeValue::Precision::Millisecond;
return NullOpt<DateTimeValue::Precision>();
}

bool Interval::overlaps(const Interval &other, DateTimeValue::Precision prec) const {
if (low && other.high) {
int cmp = other.high->compare_at_prec(*low, prec);
if (cmp == -2) return false;
if (cmp < 0) return false;
if (cmp == 0 && (!other.high_closed || !low_closed)) return false;
}
if (high && other.low) {
int cmp = high->compare_at_prec(*other.low, prec);
if (cmp == -2) return false;
if (cmp < 0) return false;
if (cmp == 0 && (!high_closed || !other.low_closed)) return false;
}
return true;
}

bool Interval::contains_point(const BoundValue &point, DateTimeValue::Precision prec) const {
if (low) {
int cmp = low->compare_at_prec(point, prec);
if (cmp == -2) return false;
if (cmp > 0) return false;
if (cmp == 0 && !low_closed) return false;
}
if (high) {
int cmp = high->compare_at_prec(point, prec);
if (cmp == -2) return false;
if (cmp < 0) return false;
if (cmp == 0 && !high_closed) return false;
}
return true;
}

bool Interval::contains_interval(const Interval &other, DateTimeValue::Precision prec) const {
	// FHIR4-147: compare the OTHER interval's EFFECTIVE bounds (§9.14 Start /
	// §9.15 End: an open bound is its successor / predecessor), exactly as the
	// non-precision overload above and the Python authority do. The Python
	// parser normalises an open bound at parse time ((1, 5] is stored as
	// low "2", closed), so its raw-bound comparison already sees the effective
	// bound. Comparing the raw bound here asked "is 1 inside (1, 5]" for the
	// interval (1, 5] against ITSELF, which contains_point rejects on the open
	// low bound, so every precision-qualified includes/contains/included-in
	// answered False for an interval with an open bound (101 definite-wrong
	// cases per function in the FHIR4-145 audit).
	auto other_start = effective_start_bound(other);
	auto other_end = effective_end_bound(other);
	// The CONTAINER must be normalised the same way: contains_point() reads the
	// raw bound and the raw open flag, so at a precision coarser than the
	// successor step an open bound compares EQUAL to the successor it excludes
	// ((08:00:00.000, 08:00:02.000] at `second`: bound 08:00:00.000 vs
	// effective start 08:00:00.001 both truncate to 08:00:00) and is then
	// rejected for being open. Compare effective bound against effective
	// bound; the effective form is always closed, so the open test disappears.
	auto this_start = effective_start_bound(*this);
	auto this_end = effective_end_bound(*this);
	if (!other_start && this_start) return false;
	if (other_start && this_start && !contains_bound_at_prec(*this_start, true, *other_start, prec)) {
		return false;
	}
	if (!other_end && this_end) return false;
	if (other_end && this_end && !contains_bound_at_prec(*this_end, false, *other_end, prec)) {
		return false;
	}
	return true;
}

// One-sided precision-aware containment test against a single effective
// container bound. `lower` selects the low side (bound <= point) from the high
// side (bound >= point).
bool Interval::contains_bound_at_prec(const BoundValue &bound, bool lower, const BoundValue &point,
                                      DateTimeValue::Precision prec) const {
	int cmp = bound.compare_at_prec(point, prec);
	if (cmp == -2) return false;
	return lower ? cmp <= 0 : cmp >= 0;
}

bool Interval::includes(const Interval &other, DateTimeValue::Precision prec) const {
return contains_interval(other, prec);
}

bool Interval::before(const Interval &other, DateTimeValue::Precision prec) const {
if (!high || !other.low) return false;
int cmp = high->compare_at_prec(*other.low, prec);
if (cmp == -2) return false;
if (high_closed && other.low_closed) return cmp < 0;
return cmp <= 0;
}

bool Interval::after(const Interval &other, DateTimeValue::Precision prec) const {
return other.before(*this, prec);
}

bool Interval::overlaps_before(const Interval &other, DateTimeValue::Precision prec) const {
if (!low || !other.low) return false;
int low_cmp = low->compare_at_prec(*other.low, prec);
if (low_cmp == -2) return false;
if (!high) return low_cmp < 0;
int high_cmp = high->compare_at_prec(*other.low, prec);
if (high_cmp == -2) return false;
if (high_cmp == 0) return low_cmp < 0 && high_closed && other.low_closed;
return low_cmp < 0 && high_cmp > 0;
}

bool Interval::overlaps_after(const Interval &other, DateTimeValue::Precision prec) const {
return other.overlaps_before(*this, prec);
}

} // namespace cql
