#include "cql/math.hpp"
#include "yyjson.hpp"
#include <limits>
#include <cmath>
#include <cstdlib>
#include <sstream>
#include <cstring>
#include <cfloat>
#include <cerrno>
#include <stdexcept>

namespace cql {
using namespace duckdb_yyjson; // NOLINT

// =====================================================================
// Helper: parse string to double
// =====================================================================
static bool parse_double(const std::string &s, double &out) {
	if (s.empty()) return false;
	char *end = NULL;
	out = std::strtod(s.c_str(), &end);
	return (end != s.c_str() && *end == '\0' && !std::isinf(out) && !std::isnan(out));
}

static std::string format_result(double val) {
	// Integer result
	if (val == std::floor(val) && std::fabs(val) < 1e15 && !std::isinf(val)) {
		std::ostringstream oss;
		oss << static_cast<long long>(val);
		return oss.str();
	}
	std::ostringstream oss;
	oss.precision(15);
	oss << val;
	return oss.str();
}

// =====================================================================
// Abs
// =====================================================================
Optional<std::string> math_abs(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	return Optional<std::string>(format_result(std::fabs(val)));
}

// =====================================================================
// Ceiling
// =====================================================================
Optional<std::string> math_ceiling(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	// CQL 1.5 Appendix B: Ceiling(Decimal) returns Integer; results that
	// cannot be represented as an Integer are null.
	double result = std::ceil(val);
	if (std::isnan(result) || std::isinf(result) ||
	    result < -2147483648.0 || result > 2147483647.0) {
		return NullOpt<std::string>();
	}
	return Optional<std::string>(format_result(result));
}

// =====================================================================
// Floor
// =====================================================================
Optional<std::string> math_floor(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	// CQL 1.5 Appendix B: Floor(Decimal) returns Integer; results that
	// cannot be represented as an Integer are null.
	double result = std::floor(val);
	if (std::isnan(result) || std::isinf(result) ||
	    result < -2147483648.0 || result > 2147483647.0) {
		return NullOpt<std::string>();
	}
	return Optional<std::string>(format_result(result));
}

// =====================================================================
// Exp
// =====================================================================
Optional<std::string> math_exp(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	double result = std::exp(val);
	// CQL v1.5.3 §16.6 Exp: "If the result of the operation cannot be
	// represented, the result is null." Reinforced by section header:
	// "operations that cause arithmetic overflow or underflow ... will
	// result in null, rather than a run-time error." So we return NULL
	// (NullOpt) when the result overflows to infinity (e.g. Exp(710),
	// Exp(1000), Exp(1e5)), instead of raising a runtime error.
	if (std::isinf(result)) {
		return NullOpt<std::string>();
	}
	return Optional<std::string>(format_result(result));
}

// =====================================================================
// Ln — natural logarithm
// =====================================================================
Optional<std::string> math_ln(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	// CQL v1.5.3 §16.12 Ln: "If the result of the operation cannot be
	// represented, the result is null." Ln(0) is -infinity and cannot be
	// represented, so return NULL rather than raising a runtime error.
	if (val == 0) {
		return NullOpt<std::string>();
	}
	if (val < 0) return NullOpt<std::string>();
	return Optional<std::string>(format_result(std::log(val)));
}

// =====================================================================
// Log(x, base)
// =====================================================================
Optional<std::string> math_log(const std::string &x, const std::string &base) {
	double xval, bval;
	if (!parse_double(x, xval) || !parse_double(base, bval)) return NullOpt<std::string>();
	if (xval <= 0 || bval <= 0 || bval == 1.0) return NullOpt<std::string>();
	return Optional<std::string>(format_result(std::log(xval) / std::log(bval)));
}

// =====================================================================
// Power
// =====================================================================

// An integer text (the VARCHAR the translator casts an Integer or Long
// operand to), parsed as a 64-bit integer. False for any other shape.
static bool parse_integer_text(const std::string &s, long long &out) {
	if (s.empty()) return false;
	size_t p = 0;
	if (s[0] == '+' || s[0] == '-') p++;
	if (p >= s.size()) return false;
	for (size_t i = p; i < s.size(); i++) {
		if (s[i] < '0' || s[i] > '9') return false;
	}
	errno = 0;
	char *end = NULL;
	long long parsed = std::strtoll(s.c_str(), &end, 10);
	if (end != s.c_str() + s.size() || errno == ERANGE) return false;
	out = parsed;
	return true;
}

// The largest integer a CQL Decimal can hold (99999999999999999999.99999999):
// a Power result is an Integer, Long or Decimal (§Power), so nothing above
// it is representable in any result type.
static const unsigned __int128 kCqlDecimalMaxInteger =
    static_cast<unsigned __int128>(9999999999999999999ULL) * 10ULL + 9ULL;

static std::string int128_to_decimal(unsigned __int128 value) {
	char buf[48];
	int pos = static_cast<int>(sizeof(buf)) - 1;
	buf[pos--] = '\0';
	if (value == 0) {
		buf[pos--] = '0';
	}
	while (value > 0) {
		buf[pos--] = static_cast<char>('0' + static_cast<int>(value % 10));
		value /= 10;
	}
	return std::string(buf + pos + 1);
}

// base ** exponent for two integer operands and a non-negative exponent,
// computed exactly in 128 bits; NullOpt when the result leaves the CQL
// Decimal range (and so Integer and Long too), decided from the operand
// sizes before anything is multiplied. `applicable` is false when the
// operand texts are not integers; the caller then uses binary64.
static Optional<std::string> exact_integer_power(const std::string &x, const std::string &exp, bool &applicable) {
	applicable = false;
	long long base = 0, exponent = 0;
	if (!parse_integer_text(x, base) || !parse_integer_text(exp, exponent) || exponent < 0) {
		return NullOpt<std::string>();
	}
	applicable = true;
	unsigned long long magnitude = base < 0 ? static_cast<unsigned long long>(-(base + 1)) + 1ULL : static_cast<unsigned long long>(base);
	int bits = 0;
	for (unsigned long long m = magnitude; m != 0; m >>= 1) {
		bits++;
	}
	if (magnitude == 0) {
		// 0^0 is 1 (cql-tests Power0To0); every other power of 0 is 0.
		return Optional<std::string>(exponent == 0 ? "1" : "0");
	}
	// magnitude >= 2**(bits - 1), so the result is at least 2**((bits - 1) *
	// exponent); from 2**67 it is above the Decimal maximum.
	if (static_cast<unsigned __int128>(bits - 1) * static_cast<unsigned __int128>(exponent) >= 67) {
		return NullOpt<std::string>();
	}
	unsigned __int128 result = 1;
	unsigned __int128 factor = magnitude;
	unsigned long long e = static_cast<unsigned long long>(exponent);
	while (e > 0) {
		if (e & 1ULL) {
			if (result != 0 && factor > kCqlDecimalMaxInteger / result) {
				return NullOpt<std::string>();
			}
			result *= factor;
		}
		e >>= 1;
		if (e > 0) {
			if (factor > kCqlDecimalMaxInteger / factor) {
				// The square alone is out of range; with e > 0 the final
				// result is at least factor * factor.
				return NullOpt<std::string>();
			}
			factor *= factor;
		}
	}
	if ((base < 0) && (exponent % 2 == 1)) {
		return Optional<std::string>("-" + int128_to_decimal(result));
	}
	return Optional<std::string>(int128_to_decimal(result));
}

Optional<std::string> math_power(const std::string &x, const std::string &exp) {
	double xval, eval;
	if (!parse_double(x, xval) || !parse_double(exp, eval)) return NullOpt<std::string>();
	bool applicable = false;
	auto exact = exact_integer_power(x, exp, applicable);
	if (applicable) {
		return exact;
	}
	double result = std::pow(xval, eval);
	if (std::isinf(result) || std::isnan(result)) return NullOpt<std::string>();
	if (result != 0.0 && std::fabs(result) < 1e-4) {
		// Sub-scale magnitudes must be emitted in fixed notation at the
		// implementation scale (8): '%.15g'-style scientific text is
		// rounded UP to 1E-8 by DuckDB's VARCHAR->DECIMAL(38,8) cast,
		// so Power(2, -30) returned 0.00000001 instead of the
		// correctly quantized 0.00000000.
		char buf[64];
		std::snprintf(buf, sizeof(buf), "%.8f", result);
		return Optional<std::string>(std::string(buf));
	}
	// Beyond the CQL Decimal range the result is not representable in the
	// Decimal result type of Power (§Power ^(Decimal, Decimal) Decimal):
	// null, not a DOUBLE that the DECIMAL(38,8) narrowing would let through
	// (Python `mathPower` agrees). Every translator branch through this UDF
	// has that bound or a tighter one; the Double overload is lowered to
	// DuckDB's own `pow` and never comes here.
	if (std::fabs(result) >= 1.0e20) {
		return NullOpt<std::string>();
	}
	return Optional<std::string>(format_result(result));
}

// =====================================================================
// Round — CQL half-up rounding (not banker's rounding)
// =====================================================================
Optional<std::string> math_round(const std::string &x, const std::string &precision) {
	double val;
	int prec;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	char *end = NULL;
	prec = static_cast<int>(std::strtol(precision.c_str(), &end, 10));
	if (end == precision.c_str()) prec = 0;

	// CQL traditional rounding moves negative half ties away from zero:
	// the reference explicitly gives Round(-0.5) = -1.
	double multiplier = std::pow(10.0, prec);
	double shifted = val * multiplier;
	if (shifted >= 0.0) {
		shifted = std::floor(shifted + 0.5);
	} else {
		shifted = std::ceil(shifted - 0.5);
	}
	double result = shifted / multiplier;

	if (prec <= 0) {
		return Optional<std::string>(format_result(result));
	}
	// Format with exact decimal places
	std::ostringstream oss;
	oss.precision(prec);
	oss << std::fixed << result;
	return Optional<std::string>(oss.str());
}

// =====================================================================
// Sqrt
// =====================================================================
Optional<std::string> math_sqrt(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	if (val < 0) return NullOpt<std::string>();
	return Optional<std::string>(format_result(std::sqrt(val)));
}

// =====================================================================
// Truncate — integer part toward zero
// =====================================================================
Optional<std::string> math_truncate(const std::string &x) {
	double val;
	if (!parse_double(x, val)) return NullOpt<std::string>();
	double result = (val >= 0) ? std::floor(val) : std::ceil(val);
	return Optional<std::string>(format_result(result));
}

// =====================================================================
// cqlDivide — exact Decimal division at the implementation scale (8).
//
// CQL §16.4 divide: the result is a Decimal quantized half-up (ties away
// from zero) to 8 fractional digits. DuckDB's native `/` promotes DECIMAL
// operands to DOUBLE (9.9 / 3.0 -> 3.3000000000000003), so the exact
// quotient must be computed with base-10 long division over digit
// strings. Mirrors the Python authority `_cql_divide`
// (fhir4ds/cql/duckdb/macros/math.py): NULL for NULL operands (handled
// by the UDF wrapper), non-numeric operands, a zero divisor, or a result
// whose magnitude reaches 10^28 (28 integer digits after rounding).
//
// Rounding-equivalence note: the Python authority divides at prec=60 and
// then quantizes ROUND_HALF_UP to scale 8. For every result Python
// returns (integer part <= 28 digits, so quantize never overflows the
// 60-digit context), the scale-8 guard digit at fractional position 9
// lies inside the preserved 60-significant-digit window, and half-even
// carries beyond position 60 can only reach position 9 through a run of
// 9s that HALF_UP rounds up anyway. Direct HALF_UP rounding of the true
// quotient at scale 8 is therefore byte-identical to the two-step
// Python result.
// =====================================================================
namespace {

const size_t CQL_DIVIDE_MAX_DIGITS = 5000;
const long long CQL_DIVIDE_MAX_EXP = 5000;

int compare_digit_strings(const std::string &a, const std::string &b) {
	if (a.size() != b.size()) return a.size() < b.size() ? -1 : 1;
	int c = a.compare(b);
	return c < 0 ? -1 : (c > 0 ? 1 : 0);
}

std::string subtract_digit_strings(const std::string &a, const std::string &b) {
	// a >= b, both without leading zeros ("0" allowed)
	std::string res(a.size(), '0');
	int borrow = 0;
	for (int i = static_cast<int>(a.size()) - 1, j = static_cast<int>(b.size()) - 1; i >= 0; --i, --j) {
		int da = a[i] - '0';
		int db = (j >= 0 ? b[j] - '0' : 0) + borrow;
		if (da < db) {
			da += 10;
			borrow = 1;
		} else {
			borrow = 0;
		}
		res[i] = static_cast<char>('0' + da - db);
	}
	size_t nz = res.find_first_not_of('0');
	return nz == std::string::npos ? "0" : res.substr(nz);
}

struct DecimalParts {
	int sign;
	std::string digits; // no leading zeros; "0" for the value 0
	long long exp10;    // value = sign * digits * 10^exp10
};

bool parse_cql_decimal_text(const std::string &raw, DecimalParts &out) {
	size_t b = 0, e = raw.size();
	auto is_ws = [](char c) {
		return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f';
	};
	while (b < e && is_ws(raw[b])) b++;
	while (e > b && is_ws(raw[e - 1])) e--;
	if (b >= e) return false;
	size_t p = b;
	out.sign = 1;
	if (raw[p] == '+' || raw[p] == '-') {
		if (raw[p] == '-') out.sign = -1;
		p++;
	}
	std::string int_digits, frac_digits;
	bool seen_dot = false, seen_digit = false;
	for (; p < e; ++p) {
		char c = raw[p];
		if (c >= '0' && c <= '9') {
			(seen_dot ? frac_digits : int_digits).push_back(c);
			seen_digit = true;
		} else if (c == '.' && !seen_dot) {
			seen_dot = true;
		} else {
			break;
		}
	}
	if (!seen_digit) return false;
	long long exp = 0;
	if (p < e && (raw[p] == 'e' || raw[p] == 'E')) {
		p++;
		bool eneg = false;
		if (p < e && (raw[p] == '+' || raw[p] == '-')) {
			eneg = raw[p] == '-';
			p++;
		}
		if (p >= e) return false;
		long long ev = 0;
		for (; p < e; ++p) {
			char c = raw[p];
			if (c < '0' || c > '9') return false;
			ev = ev * 10 + (c - '0');
			if (ev > CQL_DIVIDE_MAX_EXP) return false;
		}
		exp = eneg ? -ev : ev;
	} else if (p != e) {
		return false;
	}
	out.digits = int_digits + frac_digits;
	out.exp10 = exp - static_cast<long long>(frac_digits.size());
	if (out.digits.size() > CQL_DIVIDE_MAX_DIGITS) return false;
	size_t nz = out.digits.find_first_not_of('0');
	if (nz == std::string::npos) {
		out.digits = "0";
		out.sign = 1;
		return true;
	}
	// Stripping LEADING zeros does not change the value's exponent
	// ("05"e-1 == "5"e-1); only trailing-zero stripping would.
	out.digits = out.digits.substr(nz);
	if (out.exp10 > CQL_DIVIDE_MAX_EXP || out.exp10 < -CQL_DIVIDE_MAX_EXP) return false;
	return true;
}

std::string increment_digit_string(const std::string &s) {
	std::string res = s;
	int carry = 1;
	for (int i = static_cast<int>(res.size()) - 1; i >= 0 && carry; --i) {
		int d = res[i] - '0' + carry;
		carry = d / 10;
		res[i] = static_cast<char>('0' + d % 10);
	}
	if (carry) res.insert(res.begin(), '1');
	return res;
}

} // namespace

Optional<CqlDivideResult> cql_divide_text(const std::string &a, const std::string &b) {
	DecimalParts pa, pb;
	if (!parse_cql_decimal_text(a, pa)) return NullOpt<CqlDivideResult>();
	if (!parse_cql_decimal_text(b, pb)) return NullOpt<CqlDivideResult>();
	if (pb.digits == "0") return NullOpt<CqlDivideResult>();
	if (pa.digits == "0") {
		CqlDivideResult r;
		r.negative = false;
		r.unscaled = std::string(8, '0');
		return Optional<CqlDivideResult>(r);
	}

	// quotient magnitude = (Da / Db) * 10^(ea - eb) as N / D
	long long shift = pa.exp10 - pb.exp10;
	std::string num = pa.digits;
	std::string den = pb.digits;
	if (shift > 0) {
		num.append(static_cast<size_t>(shift), '0');
	} else if (shift < 0) {
		den.append(static_cast<size_t>(-shift), '0');
	}

	// Integer part: schoolbook long division. When num < den the integer
	// part is 0 and the remainder is num itself.
	std::string int_part = "0";
	std::string rem = "0";
	if (compare_digit_strings(num, den) >= 0) {
		int_part.clear();
		for (char cd : num) {
			if (rem == "0") {
				rem = std::string(1, cd);
			} else {
				rem.push_back(cd);
			}
			int qd = 0;
			while (qd < 9 && compare_digit_strings(rem, den) >= 0) {
				rem = subtract_digit_strings(rem, den);
				qd++;
			}
			int_part.push_back(static_cast<char>('0' + qd));
		}
		size_t nz = int_part.find_first_not_of('0');
		int_part = (nz == std::string::npos) ? "0" : int_part.substr(nz);
	} else {
		rem = num;
	}

	// Nine fractional digits: 8 scale digits + the HALF_UP guard digit.
	std::string frac(9, '0');
	for (int k = 0; k < 9; ++k) {
		if (rem == "0") break;
		rem.push_back('0');
		int qd = 0;
		while (qd < 9 && compare_digit_strings(rem, den) >= 0) {
			rem = subtract_digit_strings(rem, den);
			qd++;
		}
		frac[k] = static_cast<char>('0' + qd);
	}

	std::string magnitude = int_part + frac.substr(0, 8);
	if (frac[8] >= '5') {
		magnitude = increment_digit_string(magnitude);
	}

	// Implementation Decimal range: magnitude < 10^28 means at most 28
	// integer digits after rounding (the scale-8 suffix is 8 digits).
	if (magnitude.size() > 8 && magnitude.size() - 8 > 28) {
		return NullOpt<CqlDivideResult>();
	}

	CqlDivideResult r;
	r.negative = (pa.sign != pb.sign);
	r.unscaled = magnitude;
	return Optional<CqlDivideResult>(r);
}


// ---------------------------------------------------------------------
// §6 arithmetic on the §22.21 uncertainty transport (scale-8 units)
// ---------------------------------------------------------------------

typedef __int128 CqlUncertainUnits;

static const CqlUncertainUnits kUncertainScale = static_cast<CqlUncertainUnits>(100000000);
// 99999999999999999999.99999999 in 1e-8 units: the CQL Decimal maximum.
static const CqlUncertainUnits kUncertainDecimalMax = static_cast<CqlUncertainUnits>(
    (static_cast<unsigned __int128>(9999999999999999999ULL) * 10ULL + 9ULL) * 100000000ULL + 99999999ULL);

static bool uncertain_in_range(CqlUncertainUnits value) {
	return value <= kUncertainDecimalMax && value >= -kUncertainDecimalMax;
}

// `[+-]?digits[.digits]` → 1e-8 units, the 9th fractional digit rounding half
// away from zero. False for any other shape or a value outside the range.
static bool uncertain_decimal_to_units(const std::string &text, CqlUncertainUnits &out) {
	size_t pos = 0;
	bool negative = false;
	if (pos < text.size() && (text[pos] == '+' || text[pos] == '-')) {
		negative = text[pos] == '-';
		pos++;
	}
	unsigned __int128 whole = 0;
	unsigned __int128 fraction = 0; // the first 8 fractional digits, as a count
	size_t fraction_digits = 0;
	bool seen_point = false;
	bool any = false;
	bool round_up = false;
	for (; pos < text.size(); pos++) {
		char c = text[pos];
		if (c == '.') {
			if (seen_point) return false;
			seen_point = true;
			continue;
		}
		if (c < '0' || c > '9') return false;
		any = true;
		if (!seen_point) {
			whole = whole * 10 + static_cast<unsigned __int128>(c - '0');
			if (whole > static_cast<unsigned __int128>(kUncertainDecimalMax / 100000000)) return false;
		} else if (fraction_digits < 8) {
			fraction = fraction * 10 + static_cast<unsigned __int128>(c - '0');
			fraction_digits++;
		} else if (fraction_digits == 8) {
			// The first digit past the scale: 5 or more rounds away from zero.
			round_up = c >= '5';
			fraction_digits++;
		}
	}
	if (!any) return false;
	while (fraction_digits < 8) {
		fraction *= 10;
		fraction_digits++;
	}
	unsigned __int128 magnitude = whole * 100000000ULL + fraction + (round_up ? 1 : 0);
	if (magnitude > static_cast<unsigned __int128>(kUncertainDecimalMax)) return false;
	out = negative ? -static_cast<CqlUncertainUnits>(magnitude) : static_cast<CqlUncertainUnits>(magnitude);
	return true;
}

Optional<UncertainNumber> uncertain_number_parse(const std::string &text) {
	CqlUncertainUnits units = 0;
	if (uncertain_decimal_to_units(text, units)) {
		return UncertainNumber{units, units};
	}
	// A JSON interval: the endpoints are read from their AUTHORED text, never
	// through a double.
	if (text.empty() || text[0] != '{') return NullOpt<UncertainNumber>();
	// YYJSON_READ_NUMBER_AS_RAW keeps each number's authored text.
	yyjson_doc *doc = yyjson_read(text.c_str(), text.size(), YYJSON_READ_NUMBER_AS_RAW);
	if (!doc) return NullOpt<UncertainNumber>();
	yyjson_val *root = yyjson_doc_get_root(doc);
	CqlUncertainUnits low = 0, high = 0;
	bool ok = false;
	if (root && yyjson_is_obj(root)) {
		yyjson_val *low_val = yyjson_obj_get(root, "start");
		yyjson_val *high_val = yyjson_obj_get(root, "end");
		const char *low_raw = low_val ? yyjson_get_raw(low_val) : nullptr;
		const char *high_raw = high_val ? yyjson_get_raw(high_val) : nullptr;
		if (low_raw && high_raw) {
			ok = uncertain_decimal_to_units(std::string(low_raw), low) &&
			     uncertain_decimal_to_units(std::string(high_raw), high);
		}
	}
	yyjson_doc_free(doc);
	if (!ok) return NullOpt<UncertainNumber>();
	return UncertainNumber{low, high};
}

static std::string int128_to_string(__int128 value) {
	if (value < 0) {
		unsigned __int128 magnitude = -(value + 1); // avoid overflowing the minimum
		return "-" + int128_to_decimal(magnitude + 1);
	}
	return int128_to_decimal(static_cast<unsigned __int128>(value));
}

std::string uncertain_endpoint_text(__int128 units) {
	if (units % kUncertainScale == 0) return int128_to_string(units / kUncertainScale);
	bool negative = units < 0;
	unsigned __int128 magnitude = negative ? static_cast<unsigned __int128>(-(units + 1)) + 1
	                                        : static_cast<unsigned __int128>(units);
	std::string fraction = int128_to_decimal(magnitude % 100000000ULL);
	while (fraction.size() < 8) fraction.insert(fraction.begin(), '0');
	while (!fraction.empty() && fraction.back() == '0') fraction.pop_back();
	return (negative ? "-" : "") + int128_to_decimal(magnitude / 100000000ULL) + "." + fraction;
}

std::string uncertain_number_text(__int128 low, __int128 high) {
	if (low == high) return uncertain_endpoint_text(low);
	return "{\"start\":" + uncertain_endpoint_text(low) + ",\"end\":" + uncertain_endpoint_text(high) +
	       ",\"lowClosed\":true,\"highClosed\":true}";
}

bool uncertain_add(__int128 a, __int128 b, __int128 &out) {
	CqlUncertainUnits sum = static_cast<CqlUncertainUnits>(a) + static_cast<CqlUncertainUnits>(b);
	if (!uncertain_in_range(sum)) return false;
	out = sum;
	return true;
}

bool uncertain_subtract(__int128 a, __int128 b, __int128 &out) {
	CqlUncertainUnits difference = static_cast<CqlUncertainUnits>(a) - static_cast<CqlUncertainUnits>(b);
	if (!uncertain_in_range(difference)) return false;
	out = difference;
	return true;
}

bool uncertain_multiply(__int128 a, __int128 b, __int128 &out) {
	// The exact product is in 1e-16 units. An operand pair whose product does
	// not fit 128 bits is at least 1.7e38 / 1e16 = 1.7e22 in value, far past
	// the Decimal maximum, so it is NULL like any out-of-range result.
	CqlUncertainUnits x = a, y = b;
	if (x != 0 && y != 0) {
		CqlUncertainUnits ax = x < 0 ? -x : x;
		CqlUncertainUnits ay = y < 0 ? -y : y;
		if (ax > std::numeric_limits<CqlUncertainUnits>::max() / ay) return false;
	}
	CqlUncertainUnits product = x * y;
	CqlUncertainUnits quotient = product / kUncertainScale;
	CqlUncertainUnits remainder = product % kUncertainScale;
	if (remainder < 0) remainder = -remainder;
	if (remainder * 2 >= kUncertainScale) {
		quotient += product < 0 ? -1 : 1; // half away from zero
	}
	if (!uncertain_in_range(quotient)) return false;
	out = quotient;
	return true;
}

} // namespace cql
