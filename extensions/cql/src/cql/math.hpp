#pragma once

#include "optional.hpp"
#include <string>

namespace cql {

// CQL §16.1: Abs
Optional<std::string> math_abs(const std::string &x);

// CQL §16.2: Ceiling
Optional<std::string> math_ceiling(const std::string &x);

// CQL §16.5: Exp
Optional<std::string> math_exp(const std::string &x);

// CQL §16.7: Floor
Optional<std::string> math_floor(const std::string &x);

// CQL §16.11: Log(x, base)
Optional<std::string> math_log(const std::string &x, const std::string &base);

// CQL §16.12: Ln(x) — natural log
Optional<std::string> math_ln(const std::string &x);

// CQL §16.15: Power(x, exp)
Optional<std::string> math_power(const std::string &x, const std::string &exp);

// CQL §16.17: Round(x, precision)
Optional<std::string> math_round(const std::string &x, const std::string &precision);

// CQL §16.19: Sqrt
Optional<std::string> math_sqrt(const std::string &x);

// CQL §16.20: Truncate
Optional<std::string> math_truncate(const std::string &x);

// Result of cql_divide_text: sign plus the rounded-to-scale-8 unscaled
// magnitude digit string (8 trailing fractional digits included).
struct CqlDivideResult {
	bool negative;
	std::string unscaled; // decimal digits, no sign, no dot
};

// CQL §16.4 divide: exact Decimal division at the implementation scale
// (8), quantized half-up. NULL-equivalent (NullOpt) for non-numeric
// operands, zero divisor, or out-of-range results.
Optional<CqlDivideResult> cql_divide_text(const std::string &a, const std::string &b);

// CQL 1.5 §6 arithmetic on the §22.21 uncertainty transport. One operand is
// integer text, decimal text, or `{"start":n,"end":n,...}`; every endpoint is
// held as a count of 1e-8 units (the CQL Decimal scale) in 128 bits, so an
// Integer beside a Decimal is the §6 promotion and a result outside the
// Decimal range (28 digits) is NullOpt, never a wrapped value.
struct UncertainNumber {
	__int128 low;
	__int128 high;
};

// NullOpt for a text that is none of the three shapes.
Optional<UncertainNumber> uncertain_number_parse(const std::string &text);

// `low == high` and a whole number → integer text; a whole number → integer
// text; else the shortest (scale <= 8) decimal text. `uncertain_number_text`
// writes the interval JSON for a range and the value text for a crisp number.
std::string uncertain_endpoint_text(__int128 units);
std::string uncertain_number_text(__int128 low, __int128 high);

// Endpoint sum / difference at scale 8; false when the result leaves the
// Decimal range.
bool uncertain_add(__int128 a, __int128 b, __int128 &out);
bool uncertain_subtract(__int128 a, __int128 b, __int128 &out);

// Endpoint product at scale 8, rounded half away from zero; false when the
// exact product cannot be held (it is then far outside the Decimal range) or
// the rounded result leaves the range.
bool uncertain_multiply(__int128 a, __int128 b, __int128 &out);

} // namespace cql
