#pragma once

#include "datetime.hpp"
#include <string>
#include <vector>
#include <cstdint>
#include "cql/optional.hpp"

namespace cql {

// Polymorphic bound types for CQL intervals
enum class BoundType { DateTime, Integer, Decimal, Quantity, Time };

struct BoundValue {
	BoundType type;
	Optional<DateTimeValue> dt_val;
	Optional<int64_t> int_val;
	Optional<double> dec_val;
	// For Quantity: store numeric value + unit string for comparison
	Optional<double> qty_numeric;
	std::string qty_unit;
	// Original string representation for serialization
	std::string raw_str;

	BoundValue() : type(BoundType::Integer) {}

	// Compare two BoundValues. Returns -1, 0, 1 for <, ==, >.
	// Returns -2 for type mismatch or incomparable.
	int compare(const BoundValue &other) const;

	// Compare at a specific precision (DateTime only).
	int compare_at_prec(const BoundValue &other, DateTimeValue::Precision prec) const;

	// Serialize to string for JSON output
	std::string to_string() const;

	// Parse from a yyjson value (used during interval JSON parsing)
	// Requires forward-declared yyjson types — implemented in .cpp
	static Optional<BoundValue> from_string(const std::string &str);
	static Optional<BoundValue> from_interval_bound_string(const std::string &str);
	static Optional<BoundValue> from_number(double val, bool is_integer);
};

struct Interval {
	Optional<BoundValue> low;
	Optional<BoundValue> high;
	bool low_closed = true;
	bool high_closed = true;
	BoundType bound_type;

	Interval() : bound_type(BoundType::DateTime) {}

	static Optional<Interval> parse(const std::string &json);
	static Interval from_point(const BoundValue &point);
	static Interval from_datetime_point(const DateTimeValue &point);

	bool contains_point(const BoundValue &point) const;
	Optional<bool> contains_point_nullable(const BoundValue &point) const;
	bool contains_interval(const Interval &other) const;
	bool properly_contains_point(const BoundValue &point) const;
	bool properly_contains_interval(const Interval &other) const;
	bool overlaps(const Interval &other) const;
	bool before(const Interval &other) const;
	bool after(const Interval &other) const;
	bool meets(const Interval &other) const;
	bool meets_before(const Interval &other) const;
	bool meets_after(const Interval &other) const;
	Optional<bool> properly_contains_point_nullable(const BoundValue &point) const;
	Optional<bool> meets_nullable(const Interval &other) const;
	Optional<bool> meets_before_nullable(const Interval &other) const;
	Optional<bool> meets_after_nullable(const Interval &other) const;
	bool includes(const Interval &other) const;
	Optional<bool> includes_nullable(const Interval &other) const;
	// AMUX-287: reference-structured relationships for finite temporal bounds.
	// Callers check reference_applies() first; the *_nullable entry points
	// below route to these on their own.
	bool reference_applies(const Interval &other) const;
	Optional<bool> overlaps_nullable(const Interval &other) const;
	Optional<bool> overlaps_before_nullable(const Interval &other) const;
	Optional<bool> overlaps_after_nullable(const Interval &other) const;
	Optional<bool> includes_nullable_reference(const Interval &other) const;
	Optional<bool> meets_nullable_reference(const Interval &other) const;
	Optional<bool> meets_before_nullable_reference(const Interval &other) const;
	Optional<bool> meets_after_nullable_reference(const Interval &other) const;
	bool properly_includes(const Interval &other) const;
	bool overlaps_before(const Interval &other) const;
	bool overlaps_after(const Interval &other) const;
	bool starts_same(const Interval &other) const;
	bool ends_same(const Interval &other) const;
	// FHIR4-38: nullable variants — a closed null bound resolves to the point-type
	// extremum (peer-inferred); only an unresolvable point type is unknown.
	Optional<bool> starts_same_nullable(const Interval &other) const;
	Optional<bool> ends_same_nullable(const Interval &other) const;

	// Precision-aware interval equality — returns NullOpt when mixed-precision
	// temporal bounds make the equality uncertain (per CQL §Equal).
	Optional<bool> equals_nullable(const Interval &other) const;

	// Precision-aware variants (truncate bounds to precision before comparing)
	bool overlaps(const Interval &other, DateTimeValue::Precision prec) const;
	bool contains_point(const BoundValue &point, DateTimeValue::Precision prec) const;
	bool contains_interval(const Interval &other, DateTimeValue::Precision prec) const;
	// FHIR4-147: one-sided precision containment against an effective bound.
	bool contains_bound_at_prec(const BoundValue &bound, bool lower, const BoundValue &point,
	                             DateTimeValue::Precision prec) const;
	bool includes(const Interval &other, DateTimeValue::Precision prec) const;
	// Precision-qualified containment as a three-valued answer (FHIR4-149):
	// `false` when a boundary comparison is definitely violated, NullOpt
	// (UNKNOWN) when no comparison is violated and at least one is uncertain,
	// `true` otherwise. FALSE AND UNKNOWN is FALSE.
	Optional<bool> contains_point_precise_nullable(const BoundValue &point, DateTimeValue::Precision prec) const;
	Optional<bool> includes_precise_nullable(const Interval &other, DateTimeValue::Precision prec) const;
	bool before(const Interval &other, DateTimeValue::Precision prec) const;
	bool after(const Interval &other, DateTimeValue::Precision prec) const;
	bool overlaps_before(const Interval &other, DateTimeValue::Precision prec) const;
	bool overlaps_after(const Interval &other, DateTimeValue::Precision prec) const;

	Optional<int64_t> width_days() const;
	// Generic width: for numeric intervals returns high-low as string
	Optional<std::string> width_string() const;
	Optional<std::string> size_string() const;
	std::string start_string() const;
	std::string end_string() const;
	std::string accessor_string(bool want_start) const;
	std::string to_json() const;

	// Interval set operations
	// Returns the intersection of two intervals, or NullOpt if they don't overlap
	static Optional<Interval> intersect(const Interval &a, const Interval &b);
	// Returns the union of two intervals, or NullOpt if they don't overlap/meet
	static Optional<Interval> union_of(const Interval &a, const Interval &b);
	// Returns the portion of a not in b, or NullOpt
	static Optional<Interval> except_of(const Interval &a, const Interval &b);
	// CQL on or after: start(a) >= end(b)
	static Optional<bool> on_or_after(const Interval &a, const Interval &b);
	// CQL on or before: end(a) <= start(b)
	static Optional<bool> on_or_before(const Interval &a, const Interval &b);
};

bool operator==(const Interval &a, const Interval &b);

// CQL ordering of two interval bounds at the precision of the less precise
// operand. Returns NullOpt when the relationship cannot be determined (mixed
// DATE/DATETIME precision, incomparable Quantity units, type mismatch) and
// -1/0/1 when it can. Mixed-precision DATE/DATETIME pairs compare as instants
// when either side carries an explicit offset (CQL #datetime-2 assumed
// evaluation-request offset, FHIR4-47).
// `allow_date_promotion` is the interval-boundary reading of a full Date
// beside a DateTime with time components (the Date is the start of its day).
// The point path (contains_point_nullable) passes false: a Date POINT keeps
// its day precision there (QA-D04-001).
Optional<int> compare_bounds_nullable(const BoundValue &left, const BoundValue &right,
                                      bool allow_date_promotion = true);

// CQL precision-qualified ordering of two bounds (FHIR4-149). Mirrors the
// Python authority `udf/datetime.py::_compare_at_specified_precision`: compare
// the components both operands share; when those differ the result is
// definite, when they agree and either operand is coarser than `prec` the
// relationship is UNKNOWN (NullOpt). DateTime pairs compare as instants at
// hour-or-finer precision when either side carries an explicit offset (an
// offset-less operand assumes the evaluation-request offset); a mixed
// Time/DateTime pair is undefined (NullOpt). Non-temporal pairs compare with
// `BoundValue::compare`.
Optional<int> compare_bounds_at_precision_nullable(const BoundValue &left, const BoundValue &right,
                                                    DateTimeValue::Precision prec);

// Compare parsed points, as used for unqualified containment and construction.
int compare_interval_points(const BoundValue &left, const BoundValue &right);

// Detect whether a string is a JSON interval or a point value
bool is_json_interval(const std::string &str);

// Parse a point value string into a BoundValue
Optional<BoundValue> parse_point_value(const std::string &str);

// Parse a JSON array of intervals
std::vector<Interval> parse_interval_array(const std::string &json_array);

// Parse precision string ("year","month","day","hour","minute","second","millisecond")
Optional<DateTimeValue::Precision> precision_from_string(const std::string &s);

} // namespace cql
