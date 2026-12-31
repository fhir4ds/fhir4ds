#pragma once

#include <string>
#include "optional.hpp"

namespace cql {

// CQL §22.10: HighBoundary — highest value within precision
Optional<std::string> high_boundary(const std::string &value, int precision);

// CQL §22.14: LowBoundary — lowest value within precision
Optional<std::string> low_boundary(const std::string &value, int precision);

// CQL default boundary precision when the precision argument is omitted.
Optional<int64_t> default_boundary_precision(const std::string &value);

// CQL §18.15 / §22.24: Precision — number of digit characters of precision.
// Date/DateTime/Time values count temporal digits; decimal values count fractional digits.
Optional<int64_t> cql_precision(const std::string &value);

// CQL §18.12: TimezoneOffset — extract timezone offset in decimal hours
Optional<double> cql_timezone_offset(const std::string &value);

// CQL #datetime-2: the assumed timezone offset (in minutes) of the
// evaluation request timestamp.  The process-wide state of
// extensions/common/evaluation_request.hpp (FHIR4-167): default UTC, set by
// `cql_set_evaluation_offset`, never the host's local offset.
int evaluation_request_offset_minutes();

// A Decimal as its unscaled integer and scale (value = units * 10^-scale).
struct DecimalUnits {
	__int128 units;
	int scale;
};

// CQL §22.25/§22.26 Predecessor / Successor of a Decimal: one step of the
// operand's own scale (10^-scale; 10^-8, the minimum Decimal precision, when
// the scale is 0). NullOpt outside the CQL Decimal range
// +/-99999999999999999999.99999999, where the §6 Arithmetic Operators header
// makes the result null. Mirrors udf/math.py `_decimal_step` / `_step_value`.
Optional<DecimalUnits> decimal_units_step(DecimalUnits value, int direction);

// Whether the unscaled integer fits a DECIMAL of the given width at its scale.
bool decimal_units_fit(__int128 units, int width);

// The plain decimal text of an unscaled integer at a scale (the text the
// string boundary helpers read; what Python's str(Decimal) hands them).
std::string decimal_units_text(__int128 units, int scale);

// CQL §22.25: Predecessor — value one step less than input
Optional<std::string> predecessor_of(const std::string &value);

// CQL §22.26: Successor — value one step greater than input
Optional<std::string> successor_of(const std::string &value);

} // namespace cql
