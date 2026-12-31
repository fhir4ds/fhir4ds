#include "cql/quantity.hpp"
#include "yyjson.hpp"

// Shared UCUM conversion table (canonical source in duckdb-fhirpath-cpp)
#include "shared/ucum_units.hpp"

using namespace duckdb_yyjson; // NOLINT

#include <cmath>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <unordered_map>

namespace cql {

static const int CQL_DECIMAL_INTEGER_DIGITS = 30;
static const int CQL_DECIMAL_SCALE = 8;

// Alias the shared table for local use
static const std::unordered_map<std::string, fhir::UnitConversion> &GetUnitTable() {
	return fhir::GetUcumUnitTable();
}

static bool is_cql_calendar_duration_unit(const std::string &unit) {
	return unit == "year" || unit == "years" ||
	       unit == "month" || unit == "months" ||
	       unit == "week" || unit == "weeks" ||
	       unit == "day" || unit == "days" ||
	       unit == "hour" || unit == "hours" ||
	       unit == "minute" || unit == "minutes" ||
	       unit == "second" || unit == "seconds" ||
	       unit == "millisecond" || unit == "milliseconds";
}

bool is_valid_quantity_unit(const std::string &unit) {
	if (unit == "1" || is_cql_calendar_duration_unit(unit)) {
		return true;
	}
	const auto &table = GetUnitTable();
	return table.find(unit) != table.end();
}

// Whether a unit code is structurally a UCUM unit suitable for same-code
// quantity comparison: a UCUM annotation ('{dose}'), or a compound unit
// ('mg/m2', 'cm2.m') whose components are themselves valid. Used so that
// identical valid UCUM units (even ones without a local conversion factor)
// remain comparable, while genuinely unknown codes ('xyz') yield null per
// CQL 1.5 §Equal.
// UCUM case-sensitive metric prefixes (UCUM §metric prefix table). Used for
// structural validity of same-code units whose exact form is not in the
// local conversion table (e.g. 'Mg' megagram, 'ML' megaliter, 'MG' megagauss).
static bool is_ucum_metric_prefix(char c) {
	static const std::string prefixes = "YZEPTGMkhdcunpfazy";
	return prefixes.find(c) != std::string::npos;
}

// UCUM base/known symbols beyond the conversion table that are valid units
// without a local conversion factor ('l' liter, 'G' gauss).
static bool is_known_ucum_symbol(const std::string &atom) {
	static const char *extra[] = {"l", "G", nullptr};
	const auto &table = GetUnitTable();
	if (table.find(atom) != table.end()) {
		return true;
	}
	for (int i = 0; extra[i] != nullptr; ++i) {
		if (atom == extra[i]) {
			return true;
		}
	}
	return false;
}

// Whether an atomic (separator-free, annotation-free) UCUM term is
// structurally valid: a bare power-of-ten term ('10*3', '10^-6'), a known
// symbol ('mg', 'l', 'G'), or a metric prefix applied to a known symbol
// ('Mg', 'ML', 'dag'). A bare prefix without a unit ('M') is invalid.
static bool is_valid_ucum_atom(const std::string &atom) {
	// Power-of-ten terms: 10*<n> or 10^<n> with optional sign.
	if (atom.size() > 3 && atom.compare(0, 2, "10") == 0 &&
	    (atom[2] == '*' || atom[2] == '^')) {
		bool digit_seen = false;
		for (size_t i = 3; i < atom.size(); ++i) {
			char c = atom[i];
			if ((c == '-' || c == '+') && i == 3) {
				continue;
			}
			if (c < '0' || c > '9') {
				digit_seen = false;
				break;
			}
			digit_seen = true;
		}
		if (digit_seen) {
			return true;
		}
	}
	if (is_known_ucum_symbol(atom)) {
		return true;
	}
	// Exponent-suffixed symbols ('m2', 'cm3'): a known symbol followed by
	// positive integer exponent digits is a valid UCUM atom.
	if (atom.size() > 1) {
		size_t last_digit = atom.size();
		while (last_digit > 0 && atom[last_digit - 1] >= '0' && atom[last_digit - 1] <= '9') {
			--last_digit;
		}
		if (last_digit > 0 && last_digit < atom.size() && atom[last_digit] != '0' &&
		    last_digit == atom.size() - 1) {
			// single trailing exponent digit (UCUM grammar: one digit 1-9)
			return is_known_ucum_symbol(atom.substr(0, last_digit));
		}
	}
	// 'da' (deka) is the only two-character metric prefix.
	if (atom.size() > 2 && atom.compare(0, 2, "da") == 0 &&
	    is_known_ucum_symbol(atom.substr(2))) {
		return true;
	}
	if (atom.size() > 1 && is_ucum_metric_prefix(atom[0]) &&
	    is_known_ucum_symbol(atom.substr(1))) {
		return true;
	}
	return false;
}

static bool same_code_unit_valid_for_compare(const std::string &unit) {
	if (is_valid_quantity_unit(unit)) {
		return true;
	}
	// UCUM annotations: '{text}' (e.g. '{dose}') annotate the whole unit;
	// square-bracket segments '[text]' annotate the preceding symbol
	// ('mm[Hg]') or stand alone ('[pH]'). Strip all annotated segments and
	// validate the bare UCUM core; an empty core is a valid dimensionless
	// annotated unit.
	std::string core;
	for (size_t i = 0; i < unit.size(); ++i) {
		char c = unit[i];
		if (c == '{' || c == '[') {
			char closer = (c == '{') ? '}' : ']';
			size_t close = unit.find(closer, i + 1);
			if (close == std::string::npos) {
				return false; // unterminated annotation
			}
			i = close;
			continue;
		}
		core += c;
	}
	if (core.empty()) {
		return true; // pure annotation ('{dose}', '[pH]')
	}
	if (is_valid_quantity_unit(core)) {
		return true; // annotated known unit ('mm[Hg]' -> 'mm')
	}
	// Compound units: validate each separator-delimited component. Only
	// recurse when the unit actually contains a separator, otherwise a
	// bare unknown code would recurse into itself infinitely.
	static const std::string seps = "/.";
	if (core.find_first_of(seps) == std::string::npos) {
		// Structural UCUM atom check: metric-prefixed symbols ('Mg', 'ML')
		// and power-of-ten terms ('10*3') are valid even without a local
		// conversion factor; bare prefixes ('M') and unknown codes ('xyz')
		// remain invalid per CQL 1.5 §Equal.
		return is_valid_ucum_atom(core);
	}
	std::string component;
	// A separator directly after a stripped annotation ('{copies}/mL' ->
	// core "/mL") leaves an EMPTY first component — annotations are valid
	// UCUM components, so empty components are accepted when the original
	// unit carried an annotation (CMS314 viral-load '{copies}/mL'
	// comparisons nulled out entirely). Mirrors the Python
	// _same_code_unit_valid_for_compare had_annotation fix.
	const bool had_annotation = unit.find('{') != std::string::npos ||
	                            unit.find('[') != std::string::npos;
	for (size_t i = 0; i <= core.size(); ++i) {
		if (i == core.size() || seps.find(core[i]) != std::string::npos) {
			if (component.empty()) {
				if (!had_annotation) {
					return false; // leading/doubled separator
				}
			} else if (!same_code_unit_valid_for_compare(component)) {
				return false;
			}
			component.clear();
		} else {
			component += core[i];
		}
	}
	return true;
}

// Convert value from source unit to base unit
static Optional<double> to_base(double value, const std::string &unit) {
	const auto &table = GetUnitTable();
	auto it = table.find(unit);
	if (it == table.end()) {
		return NullOpt<double>();
	}

	// Special handling for temperature
	if (unit == "[degF]" || unit == "degF") {
		return (value - 32.0) * 5.0 / 9.0; // Fahrenheit to Celsius
	}
	if (unit == "K") {
		return value - 273.15; // Kelvin to Celsius
	}

	return value * it->second.factor;
}

// Convert value from base unit to target unit
static Optional<double> from_base(double base_value, const std::string &target_unit) {
	const auto &table = GetUnitTable();
	auto it = table.find(target_unit);
	if (it == table.end()) {
		return NullOpt<double>();
	}

	// Special handling for temperature
	if (target_unit == "[degF]" || target_unit == "degF") {
		return base_value * 9.0 / 5.0 + 32.0; // Celsius to Fahrenheit
	}
	if (target_unit == "K") {
		return base_value + 273.15; // Celsius to Kelvin
	}

	if (it->second.factor == 0.0) {
		return NullOpt<double>();
	}
	return base_value / it->second.factor;
}

// Get the base unit for a given unit code
static Optional<std::string> get_base_unit(const std::string &unit) {
	const auto &table = GetUnitTable();
	auto it = table.find(unit);
	if (it == table.end()) {
		return NullOpt<std::string>();
	}
	return it->second.base_unit;
}

// Check if two units are compatible (same base unit)
static bool units_compatible(const std::string &u1, const std::string &u2) {
	auto b1 = get_base_unit(u1);
	auto b2 = get_base_unit(u2);
	if (!b1.has_value() || !b2.has_value()) {
		return false;
	}
	return b1.value() == b2.value();
}

static bool is_representable_cql_decimal_text(const std::string &text) {
	size_t pos = 0;
	if (pos < text.size() && (text[pos] == '+' || text[pos] == '-')) {
		pos++;
	}

	std::string digits;
	int digits_before_decimal = 0;
	bool saw_digit = false;
	while (pos < text.size() && std::isdigit(static_cast<unsigned char>(text[pos]))) {
		digits.push_back(text[pos++]);
		digits_before_decimal++;
		saw_digit = true;
	}
	int fractional_digits = 0;
	if (pos < text.size() && text[pos] == '.') {
		pos++;
		while (pos < text.size() && std::isdigit(static_cast<unsigned char>(text[pos]))) {
			digits.push_back(text[pos++]);
			fractional_digits++;
			saw_digit = true;
		}
	}
	if (!saw_digit) {
		return false;
	}

	int exponent = 0;
	if (pos < text.size() && (text[pos] == 'e' || text[pos] == 'E')) {
		pos++;
		int sign = 1;
		if (pos < text.size() && (text[pos] == '+' || text[pos] == '-')) {
			if (text[pos] == '-') {
				sign = -1;
			}
			pos++;
		}
		if (pos >= text.size() || !std::isdigit(static_cast<unsigned char>(text[pos]))) {
			return false;
		}
		while (pos < text.size() && std::isdigit(static_cast<unsigned char>(text[pos]))) {
			if (exponent < 1000000) {
				exponent = exponent * 10 + (text[pos] - '0');
			}
			pos++;
		}
		exponent *= sign;
	}
	if (pos != text.size()) {
		return false;
	}

	int scale = fractional_digits - exponent;
	if (scale < 0) {
		scale = 0;
	}
	if (scale > CQL_DECIMAL_SCALE) {
		return false;
	}

	size_t first_nonzero = digits.find_first_not_of('0');
	if (first_nonzero == std::string::npos) {
		return true;
	}
	int decimal_index = digits_before_decimal + exponent;
	int integer_digits = decimal_index - static_cast<int>(first_nonzero);
	if (integer_digits < 0) {
		integer_digits = 0;
	}
	return integer_digits <= CQL_DECIMAL_INTEGER_DIGITS;
}

static Optional<std::string> most_granular_compatible_unit(const std::string &u1, const std::string &u2) {
	if (u1 == u2) {
		return Optional<std::string>(u1);
	}
	const auto &table = GetUnitTable();
	auto it1 = table.find(u1);
	auto it2 = table.find(u2);
	if (it1 == table.end() || it2 == table.end()) {
		return NullOpt<std::string>();
	}
	if (it1->second.base_unit != it2->second.base_unit) {
		return NullOpt<std::string>();
	}
	return Optional<std::string>((std::fabs(it1->second.factor) <= std::fabs(it2->second.factor)) ? u1 : u2);
}

static bool calendar_month_factor(const std::string &unit, double &factor) {
	if (unit == "year" || unit == "years") {
		factor = 12.0;
		return true;
	}
	if (unit == "month" || unit == "months") {
		factor = 1.0;
		return true;
	}
	return false;
}

// Duration magnitudes are INTEGRAL milliseconds-per-unit (not fractional
// days): value*factor products for common cases (1 h vs 60 min, 1 d vs
// 24 h) are then exact in binary64. The old 1.0/24.0-style fractional-day
// factors made 1*(1/24) != 60*(1/1440) by 1 ULP, flipping exact
// conversions to false (cql-tests TestHourEqualMinutes family).
#define DUR_MS_PER_DAY 86400000.0
#define DUR_MS_PER_HOUR 3600000.0
#define DUR_MS_PER_MINUTE 60000.0
#define DUR_MS_PER_SECOND 1000.0
#define DUR_MS_PER_WEEK 604800000.0
#define DUR_MS_PER_YEAR_EQ 31536000000.0
#define DUR_MS_PER_MONTH_EQ 2592000000.0
static bool equivalent_duration_day_factor(const std::string &unit, double &factor) {
	if (unit == "year" || unit == "years" || unit == "a") {
		factor = DUR_MS_PER_YEAR_EQ;
		return true;
	}
	if (unit == "month" || unit == "months" || unit == "mo") {
		factor = DUR_MS_PER_MONTH_EQ;
		return true;
	}
	if (unit == "week" || unit == "weeks" || unit == "wk") {
		factor = DUR_MS_PER_WEEK;
		return true;
	}
	if (unit == "day" || unit == "days" || unit == "d") {
		factor = DUR_MS_PER_DAY;
		return true;
	}
	if (unit == "hour" || unit == "hours" || unit == "h") {
		factor = DUR_MS_PER_HOUR;
		return true;
	}
	if (unit == "minute" || unit == "minutes" || unit == "min") {
		factor = DUR_MS_PER_MINUTE;
		return true;
	}
	if (unit == "second" || unit == "seconds" || unit == "s") {
		factor = DUR_MS_PER_SECOND;
		return true;
	}
	if (unit == "millisecond" || unit == "milliseconds" || unit == "ms") {
		factor = 1.0;
		return true;
	}
	return false;
}

static bool definite_duration_day_factor(const std::string &unit, double &factor) {
	if (unit == "year" || unit == "years" || unit == "a" || unit == "month" || unit == "months" || unit == "mo") {
		return false;
	}
	return equivalent_duration_day_factor(unit, factor);
}

static Optional<bool> apply_quantity_compare(double v1, double v2, const std::string &op) {
	if (op == ">") return v1 > v2;
	if (op == "<") return v1 < v2;
	if (op == ">=") return v1 >= v2;
	if (op == "<=") return v1 <= v2;
	if (op == "==" || op == "~") return v1 == v2;
	if (op == "!=" || op == "!~") return v1 != v2;
	return NullOpt<bool>();
}

static double round_for_equivalence(double value, int precision) {
	double scale = std::pow(10.0, static_cast<double>(precision));
	if (value >= 0.0) {
		return std::floor(value * scale + 0.5) / scale;
	}
	return std::ceil(value * scale - 0.5) / scale;
}

static Optional<bool> apply_quantity_compare(const ParsedQuantity &q1, double v1,
                                             const ParsedQuantity &q2, double v2,
                                             const std::string &op) {
	if (op == "~" || op == "!~") {
		int precision = q1.precision < q2.precision ? q1.precision : q2.precision;
		bool equivalent = round_for_equivalence(v1, precision) == round_for_equivalence(v2, precision);
		return op == "~" ? equivalent : !equivalent;
	}
	return apply_quantity_compare(v1, v2, op);
}

static Optional<bool> compare_cql_duration_quantities(const ParsedQuantity &q1, const ParsedQuantity &q2,
                                                      const std::string &code1, const std::string &code2,
                                                      const std::string &op, bool &applicable) {
	double f1 = 0.0;
	double f2 = 0.0;
	bool d1 = equivalent_duration_day_factor(code1, f1);
	bool d2 = equivalent_duration_day_factor(code2, f2);
	applicable = d1 || d2;
	if (!applicable) {
		return NullOpt<bool>();
	}
	if (!d1 || !d2) {
		return NullOpt<bool>();
	}

	// Calendar year/month pairs (both sides in the year-month family)
	// compare in MONTHS for EVERY operator — including equivalence:
	// `1 year ~ 12 months` is 12 vs 12 (true), not 365d vs 360d (the
	// day-based equivalence reading returns false and is wrong for the
	// calendar pair per the CQL-09 month-space doctrine). The day-based
	// path remains for month-vs-day-and-below mixed pairs.
	double m1 = 0.0;
	double m2 = 0.0;
	bool c1 = calendar_month_factor(code1, m1);
	bool c2 = calendar_month_factor(code2, m2);
	if (c1 && c2) {
		return apply_quantity_compare(q1, q1.value * m1, q2, q2.value * m2, op);
	}

	if (op == "~" || op == "!~") {
		return apply_quantity_compare(q1, q1.value * f1, q2, q2.value * f2, op);
	}

	if (c1 || c2) {
		return NullOpt<bool>();
	}

	bool def1 = definite_duration_day_factor(code1, f1);
	bool def2 = definite_duration_day_factor(code2, f2);
	if (def1 && def2) {
		return apply_quantity_compare(q1, q1.value * f1, q2, q2.value * f2, op);
	}
	return NullOpt<bool>();
}

static std::string pint_display_unit(const std::string &unit) {
	if (unit == "m") return "meter";
	if (unit == "s") return "second";
	return unit;
}

// =====================================================================
// JSON parsing
// =====================================================================

static int extract_value_precision(const std::string &json) {
	size_t key = json.find("\"value\"");
	if (key == std::string::npos) {
		return 0;
	}
	size_t colon = json.find(':', key);
	if (colon == std::string::npos) {
		return 0;
	}
	size_t pos = colon + 1;
	while (pos < json.size() && std::isspace(static_cast<unsigned char>(json[pos]))) {
		pos++;
	}
	if (pos < json.size() && (json[pos] == '-' || json[pos] == '+')) {
		pos++;
	}
	while (pos < json.size() && std::isdigit(static_cast<unsigned char>(json[pos]))) {
		pos++;
	}
	if (pos >= json.size() || json[pos] != '.') {
		return 0;
	}
	pos++;
	int precision = 0;
	while (pos < json.size() && std::isdigit(static_cast<unsigned char>(json[pos]))) {
		precision++;
		pos++;
	}
	size_t end = pos;
	while (precision > 0 && end > 0 && json[end - 1] == '0') {
		precision--;
		end--;
	}
	return precision;
}

Optional<ParsedQuantity> parse_quantity_json(const std::string &json) {
	yyjson_doc *doc = yyjson_read(json.c_str(), json.size(), 0);
	if (!doc) {
		return NullOpt<ParsedQuantity>();
	}

	yyjson_val *root = yyjson_doc_get_root(doc);
	if (!root || !yyjson_is_obj(root)) {
		yyjson_doc_free(doc);
		return NullOpt<ParsedQuantity>();
	}

	// Extract value
	yyjson_val *val = yyjson_obj_get(root, "value");
	if (!val) {
		yyjson_doc_free(doc);
		return NullOpt<ParsedQuantity>();
	}

	double value;
	if (yyjson_is_real(val)) {
		value = yyjson_get_real(val);
	} else if (yyjson_is_int(val)) {
		value = static_cast<double>(yyjson_get_int(val));
		} else {
			yyjson_doc_free(doc);
			return NullOpt<ParsedQuantity>();
		}
		if (!std::isfinite(value)) {
			yyjson_doc_free(doc);
			return NullOpt<ParsedQuantity>();
		}

	// Extract code (try "code" then "unit")
	std::string code;
	yyjson_val *code_val = yyjson_obj_get(root, "code");
	if (code_val && yyjson_is_str(code_val)) {
		code = yyjson_get_str(code_val);
	} else {
		yyjson_val *unit_val = yyjson_obj_get(root, "unit");
		if (unit_val && yyjson_is_str(unit_val)) {
			code = yyjson_get_str(unit_val);
		}
	}

	// Extract system
	std::string system = "http://unitsofmeasure.org";
	yyjson_val *sys_val = yyjson_obj_get(root, "system");
	if (sys_val && yyjson_is_str(sys_val)) {
		system = yyjson_get_str(sys_val);
	}

	int precision = extract_value_precision(json);

	yyjson_doc_free(doc);
	return ParsedQuantity{value, code, system, precision};
}

Optional<std::string> format_quantity_json(const ParsedQuantity &q) {
	yyjson_mut_doc *doc = yyjson_mut_doc_new(nullptr);
	if (!doc) {
		return NullOpt<std::string>();
	}
	yyjson_mut_val *root = yyjson_mut_obj(doc);
	if (!root) {
		yyjson_mut_doc_free(doc);
		return NullOpt<std::string>();
	}
	yyjson_mut_doc_set_root(doc, root);

	yyjson_mut_obj_add_real(doc, root, "value", q.value);
	yyjson_mut_obj_add_strcpy(doc, root, "unit", q.code.c_str());
	yyjson_mut_obj_add_strcpy(doc, root, "code", q.code.c_str());
	yyjson_mut_obj_add_strcpy(doc, root, "system", q.system.c_str());

	char *json_str = yyjson_mut_write(doc, 0, nullptr);
	if (!json_str) {
		yyjson_mut_doc_free(doc);
		return NullOpt<std::string>();
	}
	std::string result(json_str);
	free(json_str);
	yyjson_mut_doc_free(doc);
	return result;
}

// =====================================================================
// Public API
// =====================================================================

Optional<double> quantity_value_fn(const std::string &json) {
	auto q = parse_quantity_json(json);
	if (!q.has_value()) {
		return NullOpt<double>();
	}
	return q->value;
}

Optional<std::string> quantity_unit_fn(const std::string &json) {
	auto q = parse_quantity_json(json);
	if (!q.has_value()) {
		return NullOpt<std::string>();
	}
	if (q->code.empty()) {
		return NullOpt<std::string>();
	}
	return q->code;
}

Optional<bool> quantity_compare(const std::string &q1_json, const std::string &q2_json, const std::string &op) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1.has_value() || !q2.has_value()) {
		return NullOpt<bool>();
	}

	// Same unit: direct comparison
	double v1, v2;
	// Normalize empty code to "1" (dimensionless) for comparison
	std::string code1 = q1->code.empty() ? "1" : q1->code;
	std::string code2 = q2->code.empty() ? "1" : q2->code;
	bool duration_applicable = false;
	auto duration_result = compare_cql_duration_quantities(*q1, *q2, code1, code2, op, duration_applicable);
	if (duration_applicable) {
		return duration_result;
	}
	if (code1 == code2) {
		// CQL 1.5 §Equal (Quantity): operating on quantities with invalid
		// (non-UCUM, non-calendar) units results in null. The same-code fast
		// path must not bypass unit validation, otherwise unknown units like
		// 'xyz' compare by value instead of returning null. UCUM annotations
		// ('{dose}') and compound units ('mg/m2') are valid UCUM and remain
		// comparable.
		if (!same_code_unit_valid_for_compare(code1)) {
			return NullOpt<bool>();
		}
		v1 = q1->value;
		v2 = q2->value;
	} else {
		// Convert both to base units
		if (!units_compatible(code1, code2)) {
			return NullOpt<bool>();
		}
		auto b1 = to_base(q1->value, code1);
		auto b2 = to_base(q2->value, code2);
		if (!b1.has_value() || !b2.has_value()) {
			return NullOpt<bool>();
		}
		v1 = b1.value();
		v2 = b2.value();
	}

	return apply_quantity_compare(*q1, v1, *q2, v2, op);
}

// FHIR4-135 / QA-D03-006 (REV-008): a Quantity value is a CQL Decimal
// (§Quantity: "value Decimal") whose implementation scale is 8 (DECIMAL(38,8);
// cql/AGENTS.md CQL-01). Adding the binary64 pair leaves 0.1 + 0.2 at
// 0.30000000000000004, so the result is quantized to scale 8.
//
// The quantize is done on DECIMAL TEXT, never by scaling a double: the
// operands are rendered with the shortest round-trip text (the decimal the
// author wrote), extended to 8 fractional digits, and added as integers.
// `value * 1e8` cannot do this - it is exact only below 9e7, corrupts values
// above it (1e15 + 0.0 -> ...999.9), and formatting an ALREADY-CORRUPTED sum
// merely rounds the corruption (2e8 + 0.1 + 0.2 -> ...29999998).
// Ties round AWAY FROM ZERO, matching the Python authority
// (quantity.py::_exact_decimal_sum quantizes with ROUND_HALF_UP); HALF_EVEN
// moved 2.5e-8 from 3e-8 to 2e-8.
//
// Returns false when a value is not finite or its text does not fit the
// fixed buffers; the caller then falls back to the plain binary64 sum.
static bool shortest_text(double value, char *buffer, size_t size) {
	for (int precision = 1; precision <= 17; precision++) {
		int written = std::snprintf(buffer, size, "%.*g", precision, value);
		if (written <= 0 || written >= static_cast<int>(size)) {
			return false;
		}
		char *end = nullptr;
		double parsed = std::strtod(buffer, &end);
		if (end != buffer && *end == '\0' && parsed == value) {
			return true;
		}
	}
	return std::snprintf(buffer, size, "%.17g", value) > 0;
}

// Rewrite "<mantissa>e<exp>" as plain decimal text. Returns false when the
// expansion would not fit the buffer.
static bool expand_exponent(const char *text, char *out, size_t size) {
	const char *e = std::strchr(text, 'e');
	if (e == nullptr) {
		e = std::strchr(text, 'E');
	}
	if (e == nullptr) {
		if (std::strlen(text) >= size) {
			return false;
		}
		std::strcpy(out, text);
		return true;
	}
	bool neg = (*text == '-');
	std::string digits;
	int point = 0;
	for (const char *p = text; p < e; p++) {
		if (*p == '-' || *p == '+') {
			continue;
		}
		if (*p == '.') {
			point = static_cast<int>(digits.size());
		} else {
			digits.push_back(*p);
		}
	}
	if (point == 0) {
		point = static_cast<int>(digits.size());
	}
	point += std::atoi(e + 1);
	std::string expanded;
	if (point <= 0) {
		expanded = "0.";
		expanded.append(static_cast<size_t>(-point), '0');
		expanded += digits;
	} else if (point >= static_cast<int>(digits.size())) {
		expanded = digits;
		expanded.append(static_cast<size_t>(point - digits.size()), '0');
		expanded += ".0";
	} else {
		expanded = digits.substr(0, static_cast<size_t>(point)) + "." + digits.substr(static_cast<size_t>(point));
	}
	std::string result = neg ? "-" + expanded : expanded;
	if (result.size() >= size) {
		return false;
	}
	std::strcpy(out, result.c_str());
	return true;
}

static bool add_at_cql_decimal_scale(double a, double b, double sign, double &out) {
	if (!std::isfinite(a) || !std::isfinite(b)) {
		return false;
	}
	// Shortest round-trip text (the same search cql_extension.cpp's
	// shortest_double_text uses): the decimal the author wrote, "0.1", not its
	// 17-digit binary expansion "0.10000000000000001".
	char ta[64], tb[64];
	if (!shortest_text(a, ta, sizeof(ta)) || !shortest_text(b, tb, sizeof(tb))) {
		return false;
	}
	// A 64-bit signed unit count holds up to 9,223,372,036,854,775,807, i.e.
	// a magnitude of about 9.2e10. A digit step may multiply by 10, so it is
	// refused once the count passes INT64_MAX / 10 (checked BEFORE the
	// multiply, never after - a post-multiply check is too late).
	// Shortest text can use exponent notation ("2.5e-08", "1e+17"). Expand
	// it to plain decimal first: a small value with an exponent is well
	// inside the scale-8 domain and MUST still be quantized, so an exponent
	// is not a reason to skip.
	char pa[64], pb[64];
	if (!expand_exponent(ta, pa, sizeof(pa)) || !expand_exponent(tb, pb, sizeof(pb))) {
		return false;
	}
	std::strcpy(ta, pa);
	std::strcpy(tb, pb);
	if (std::strlen(ta) >= 20 || std::strlen(tb) >= 20) {
		// More digits than a 64-bit unit count can hold (about 9.2e10).
		out = a + sign * b;
		return true;
	}

	// Extend each text to exactly 8 fractional digits, as a signed integer
	// count of 1e-8 units. A 64-bit value holds ~9.2e18 units = 9.2e10, so
	// magnitudes above that are passed through unquantized.
	long long ia = 0, ib = 0;
	for (int k = 0; k < 2; k++) {
		const char *t = k == 0 ? ta : tb;
		bool neg = (*t == '-');
		if (*t == '-' || *t == '+') {
			t++;
		}
		long long units = 0;
		int digits = 0;
		bool overflow = false;
		for (; *t && *t != '.'; t++) {
			if (units > 922337203685477579LL) { overflow = true; }
			units = units * 10 + (*t - '0');
		}
		bool round_up = false;
		if (*t == '.') {
			for (t++; *t; t++) {
				if (digits < 8) {
					units = units * 10 + (*t - '0');
					digits++;
				} else if (digits == 8) {
					// First digit beyond scale 8 decides the rounding: >= 5
					// rounds the magnitude up (half away from zero, the
					// Python ROUND_HALF_UP rule). A tie is exactly 5.
					round_up = (*t >= '5');
					digits++;
				}
			}
		}
		for (; digits < 8; digits++) {
			if (units > 922337203685477579LL) { overflow = true; }
			units *= 10;
		}
		if (overflow) {
			out = a + sign * b;
			return true;
		}
		if (round_up) {
			units += 1;
		}
		if (k == 0) {
			ia = neg ? -units : units;
		} else {
			ib = neg ? -units : units;
		}
	}
	// The term actually added is -ib for a subtraction, so the overflow
	// check must use THAT sign, not ib's. (Testing ib's sign made every
	// subtraction look like an overflow and fall back to the binary64 sum.)
	long long term = (sign < 0 ? -ib : ib);
	long long sum = ia + term;
	if ((term > 0 && sum < ia) || (term < 0 && sum > ia)) {
		out = a + sign * b;
		return true;
	}
	bool neg = sum < 0;
	unsigned long long mag = neg ? -(unsigned long long)sum : (unsigned long long)sum;
	unsigned long long whole = mag / 100000000ULL, frac = mag % 100000000ULL;
	char buffer[64];
	int written = std::snprintf(buffer, sizeof(buffer), "%s%llu.%08llu", neg ? "-" : "",
	                            (unsigned long long)whole, (unsigned long long)frac);
	if (written <= 0 || written >= static_cast<int>(sizeof(buffer))) {
		return false;
	}
	out = std::strtod(buffer, nullptr);
	return true;
}

static double at_cql_decimal_scale(double a, double b, double sign) {
	double out = 0.0;
	if (add_at_cql_decimal_scale(a, b, sign, out)) {
		return out;
	}
	return a + sign * b;
}

Optional<std::string> quantity_add(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1.has_value() || !q2.has_value()) {
		return NullOpt<std::string>();
	}

	std::string code1 = q1->code.empty() ? "1" : q1->code;
	std::string code2 = q2->code.empty() ? "1" : q2->code;
	auto result_code = most_granular_compatible_unit(code1, code2);
	if (!result_code.has_value()) {
		return NullOpt<std::string>();
	}
	if (code1 == code2) {
		return format_quantity_json(
		    {at_cql_decimal_scale(q1->value, q2->value, 1.0), result_code.value(), q1->system});
	}

	auto b1 = to_base(q1->value, code1);
	auto b2 = to_base(q2->value, code2);
	auto v1 = b1.has_value() ? from_base(b1.value(), result_code.value()) : NullOpt<double>();
	auto v2 = b2.has_value() ? from_base(b2.value(), result_code.value()) : NullOpt<double>();
	if (!v1.has_value() || !v2.has_value()) {
		return NullOpt<std::string>();
	}

	return format_quantity_json(
	    {at_cql_decimal_scale(v1.value(), v2.value(), 1.0), result_code.value(), q1->system});
}

Optional<std::string> quantity_subtract(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1.has_value() || !q2.has_value()) {
		return NullOpt<std::string>();
	}

	// Same unit: simple subtract (normalize empty code to "1")
	std::string code1 = q1->code.empty() ? "1" : q1->code;
	std::string code2 = q2->code.empty() ? "1" : q2->code;
	if (code1 == code2) {
		return format_quantity_json(
		    {at_cql_decimal_scale(q1->value, q2->value, -1.0), code1, q1->system});
	}

	// Convert q2 to q1's units
	if (!units_compatible(code1, code2)) {
		return NullOpt<std::string>();
	}
	auto b2 = to_base(q2->value, code2);
	auto converted = b2.has_value() ? from_base(b2.value(), code1) : NullOpt<double>();
	if (!converted.has_value()) {
		return NullOpt<std::string>();
	}

	return format_quantity_json(
	    {at_cql_decimal_scale(q1->value, converted.value(), -1.0), q1->code, q1->system});
}

Optional<std::string> quantity_convert(const std::string &q_json, const std::string &target_unit) {
	auto q = parse_quantity_json(q_json);
	if (!q.has_value()) {
		return NullOpt<std::string>();
	}

	// Same unit: no conversion needed
	if (q->code == target_unit) {
		return format_quantity_json(q.value());
	}

	if (!units_compatible(q->code, target_unit)) {
		return NullOpt<std::string>();
	}

	auto base_val = to_base(q->value, q->code);
	if (!base_val.has_value()) {
		return NullOpt<std::string>();
	}

	auto converted = from_base(base_val.value(), target_unit);
	if (!converted.has_value()) {
		return NullOpt<std::string>();
	}

	return format_quantity_json({converted.value(), target_unit, q->system});
}

// =====================================================================
// Phase 6: New quantity operations
// =====================================================================

// Reduce a compound unit produced by multiply/divide of dimensional UCUM
// units to its canonical UCUM form. Handles the common single-base
// exponent-arithmetic pattern (e.g., `cm * cm` -> `cm2`, `m3 / m2` -> `m`,
// `cm2 / cm` -> `cm`). Returns the reduced code, or the pint-display-name
// compound form if no known reduction applies (preserving parity with the
// Python fallback for cases like `m * s` -> `meter * second`).
//
// CQL §Divide: "12 'cm2' / 3 'cm' ... the result will have a unit of 'cm'".
// CQL §Multiply: "12 'cm' * 3 'cm' -> cm2".
// Without this reducer the native C++ UDFs emit raw `code1 * code2` or
// `code1/code2` strings, diverging from the spec and from the Python
// fallback which uses a UCUM library (pint).
static std::string reduce_dimensional_unit(
    const std::string &code1, const std::string &code2, bool is_divide
) {
	// Parse "<base><exp>" into base and exponent. exp defaults to 1.
	auto parse_exp = [](const std::string &code, std::string &base_out, int &exp_out) -> bool {
		base_out.clear();
		exp_out = 1;
		if (code.empty()) {
			return false;
		}
		// Walk digits off the end of the code.
		size_t digit_start = code.size();
		while (digit_start > 0 && std::isdigit(static_cast<unsigned char>(code[digit_start - 1]))) {
			digit_start--;
		}
		base_out = code.substr(0, digit_start);
		if (digit_start < code.size()) {
			try {
				exp_out = std::stoi(code.substr(digit_start));
			} catch (...) {
				return false;
			}
		}
		// Require base to be non-empty and a known UCUM unit (avoid matching
		// arbitrary alpha strings like "abc123").
		const auto &table = GetUnitTable();
		if (base_out.empty() || table.find(base_out) == table.end()) {
			return false;
		}
		return true;
	};

	std::string base1, base2;
	int exp1 = 1, exp2 = 1;
	if (!parse_exp(code1, base1, exp1) || !parse_exp(code2, base2, exp2)) {
		// Could not parse one side as <base><exp>; fall back to the
		// backend-specific compound form (multiply uses pint display names,
		// divide uses raw UCUM codes) to preserve parity with the Python
		// fallback (pint) behavior for mixed-base operations.
		return is_divide ? (code1 + "/" + code2)
		                 : (pint_display_unit(code1) + " * " + pint_display_unit(code2));
	}
	if (base1 != base2) {
		// Different bases; cannot reduce. Fall back to backend-specific
		// compound form to preserve parity with Python fallback (pint).
		return is_divide ? (code1 + "/" + code2)
		                 : (pint_display_unit(code1) + " * " + pint_display_unit(code2));
	}
	int new_exp = is_divide ? (exp1 - exp2) : (exp1 + exp2);
	if (new_exp == 0) {
		// Bases cancel.
		return "1";
	}
	if (new_exp == 1) {
		return base1;
	}
	return base1 + std::to_string(new_exp);
}

Optional<std::string> quantity_multiply(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1 || !q2) return NullOpt<std::string>();

	// Normalize empty code to "1" (dimensionless)
	std::string code1 = q1->code.empty() ? "1" : q1->code;
	std::string code2 = q2->code.empty() ? "1" : q2->code;

	ParsedQuantity result;
	result.value = q1->value * q2->value;
	if (code1 == "1") {
		result.code = code2;
	} else if (code2 == "1") {
		result.code = code1;
	} else if (code1 == code2) {
		// Same-base multiply: reduce via exponent arithmetic.
		// e.g. cm * cm -> cm2; m * m -> m2; m2 * m -> m3.
		result.code = reduce_dimensional_unit(code1, code2, /*is_divide=*/false);
	} else {
		result.code = reduce_dimensional_unit(code1, code2, /*is_divide=*/false);
	}
	result.system = q1->system;
	return format_quantity_json(result);
}

Optional<std::string> quantity_divide(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1 || !q2) return NullOpt<std::string>();
	if (q2->value == 0) return NullOpt<std::string>();

	// Normalize empty code to "1" (dimensionless)
	std::string code1 = q1->code.empty() ? "1" : q1->code;
	std::string code2 = q2->code.empty() ? "1" : q2->code;

	ParsedQuantity result;
	result.value = q1->value / q2->value;
	if (code2 == "1") {
		result.code = code1;
	} else if (code1 == code2) {
		result.code = "1";
	} else if (units_compatible(code1, code2)) {
		// CQL 1.5 §9.4 Divide: the resulting quantity "will have the
		// appropriate unit". Reference engine (DivideEvaluator.kt) uses
		// ucumService.divideBy, which applies the unit conversion factor
		// and cancels commensurable units: 1000 'mg' / 1 'g' -> 1.0 '1',
		// not 1000 'mg/g'. Divide the base-unit magnitudes so both the
		// value and the cancelled unit match the reference semantics.
		auto base1 = to_base(q1->value, code1);
		auto base2 = to_base(q2->value, code2);
		if (base1.has_value() && base2.has_value() && base2.value() != 0) {
			result.value = base1.value() / base2.value();
			result.code = "1";
		} else {
			return NullOpt<std::string>();
		}
	} else {
		// Compound-unit division: reduce via exponent arithmetic.
		// CQL §Divide example: 12 'cm2' / 3 'cm' -> 'cm'.
		// e.g. cm2 / cm -> cm; m3 / m2 -> m; m3 / m -> m2.
		result.code = reduce_dimensional_unit(code1, code2, /*is_divide=*/true);
	}
	result.system = q1->system;
	return format_quantity_json(result);
}

static bool all_digits(const std::string &s) {
	for (char ch : s) {
		if (ch < '0' || ch > '9') {
			return false;
		}
	}
	return true;
}

// Extract the raw authored decimal token following "value" in a Quantity
// JSON string (plain digits only; returns "" for exponent or unparsable
// text). Shared by quantity_round and quantity_negate so both operate on
// the authored decimal digits, not the binary64 double (REV-26-001:
// str/strtod round-trips lose precision beyond 15 significant digits and
// switch to scientific notation).
static std::string extract_raw_value_token(const std::string &q_json) {
	std::string token;
	size_t pos = q_json.find("\"value\"");
	if (pos == std::string::npos) {
		return token;
	}
	size_t p = pos + 7;
	while (p < q_json.size() && (q_json[p] == ' ' || q_json[p] == ':')) p++;
	size_t start = p;
	while (p < q_json.size() && (q_json[p] == '-' || q_json[p] == '+' || q_json[p] == '.' ||
	                             (q_json[p] >= '0' && q_json[p] <= '9') ||
	                             q_json[p] == 'e' || q_json[p] == 'E')) {
		p++;
	}
	token = q_json.substr(start, p - start);
	return token;
}

// True when the token is plain fixed-point decimal text (no exponent) with
// at least one integer digit — the shapes safe to re-serialize verbatim.
static bool is_plain_decimal_token(const std::string &token, bool &neg, std::string &int_part, std::string &frac_part) {
	if (token.empty() || token.find('e') != std::string::npos || token.find('E') != std::string::npos) {
		return false;
	}
	std::string t = token;
	neg = false;
	if (!t.empty() && (t[0] == '-' || t[0] == '+')) {
		neg = (t[0] == '-');
		t = t.substr(1);
	}
	size_t dot = t.find('.');
	if (dot == std::string::npos) {
		int_part = t;
		frac_part = "";
	} else {
		int_part = t.substr(0, dot);
		frac_part = t.substr(dot + 1);
	}
	if (!all_digits(int_part) || !all_digits(frac_part) || int_part.empty()) {
		return false;
	}
	size_t nz = int_part.find_first_not_of('0');
	int_part = (nz == std::string::npos) ? "0" : int_part.substr(nz);
	return true;
}

// Minimal JSON string escaping (matches yyjson compact output for the
// ASCII unit/code/system strings Quantities carry).
static void json_escape_into(std::string &out, const std::string &s) {
	out += '"';
	for (size_t i = 0; i < s.size(); ++i) {
		char ch = s[i];
		switch (ch) {
		case '"': out += "\\\""; break;
		case '\\': out += "\\\\"; break;
		case '\b': out += "\\b"; break;
		case '\f': out += "\\f"; break;
		case '\n': out += "\\n"; break;
		case '\r': out += "\\r"; break;
		case '\t': out += "\\t"; break;
		default:
			if (static_cast<unsigned char>(ch) < 0x20) {
				char buf[8];
				std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned char>(ch));
				out += buf;
			} else {
				out += ch;
			}
		}
	}
	out += '"';
}

// Serialize a Quantity with an exact authored decimal value text (no double
// round-trip). The value text must already be plain decimal digits; it is
// JSON-safe by construction, so the object is assembled directly instead of
// going through a yyjson real (which would re-enter binary64).
static Optional<std::string> format_quantity_json_value_text(const ParsedQuantity &q, const std::string &value_text) {
	if (value_text.empty()) {
		return NullOpt<std::string>();
	}
	std::string safe = value_text;
	if (safe.find('.') == std::string::npos) {
		safe += ".0";
	}
	std::string out = "{\"value\":";
	out += safe;
	out += ",\"unit\":";
	json_escape_into(out, q.code);
	out += ",\"code\":";
	json_escape_into(out, q.code);
	out += ",\"system\":";
	json_escape_into(out, q.system);
	out += "}";
	return out;
}

Optional<std::string> quantity_negate(const std::string &q_json) {
	auto q = parse_quantity_json(q_json);
	if (!q) return NullOpt<std::string>();
	// Exact-text path: negate operates on the authored decimal digits, so
	// extreme magnitudes (>15 significant digits) keep their exact value
	// instead of collapsing to the nearest binary64 double.
	std::string token = extract_raw_value_token(q_json);
	bool neg = false, text_ok = false;
	std::string int_part, frac_part;
	if (!token.empty()) {
		text_ok = is_plain_decimal_token(token, neg, int_part, frac_part);
	}
	if (text_ok) {
		std::string value_text = neg ? token.substr(1) : ("-" + token);
		return format_quantity_json_value_text(*q, value_text);
	}
	q->value = -q->value;
	return format_quantity_json(*q);
}

// Exact decimal rounding helpers for quantity_round. The Quantity value's
// raw JSON digits are the exact decimal evidence (mirrors the Python
// authority, which rounds the raw JSON text with Decimal ROUND_HALF_UP);
// binary64 midpoint ties such as Round(2.675 'mg', 2) must round to 2.68,
// which the old scaled-double path got wrong (2.675 * 100 = 267.49999...).
static bool round_digits_increment(std::string &digits) {
	// Add 1 to a digit string in place; returns false on success.
	int i = static_cast<int>(digits.size()) - 1;
	for (; i >= 0; --i) {
		if (digits[i] == '9') {
			digits[i] = '0';
		} else {
			digits[i] = static_cast<char>(digits[i] + 1);
			return false;
		}
	}
	digits.insert(digits.begin(), '1');
	return false;
}

Optional<std::string> quantity_round(const std::string &q_json, int64_t precision) {
	auto q = parse_quantity_json(q_json);
	if (!q) return NullOpt<std::string>();
	// Traditional round (ties away from zero), matching the number Round
	// doctrine: Round(-0.5) = -1, Round(2.54) = 3. Null precision (handled
	// by the UDF wrapper) and omitted precision are precision 0.
	// Clamp to a sane decimal bound: text rounding is naturally exact, and
	// any |precision| beyond the 30-integer-digit/8-scale Decimal extent
	// behaves as identity (positive) or zero (negative) anyway. This also
	// removes the old int-loop UB (INT_MIN negation, unbounded spins).
	if (precision > 38) precision = 38;
	if (precision < -38) precision = -38;

	// Extract the raw value token from the JSON so rounding operates on the
	// authored decimal digits, not on the binary64 double.
	std::string token = extract_raw_value_token(q_json);

	double result_value;
	bool neg = false;
	std::string int_part;
	std::string frac_part;
	bool text_ok = is_plain_decimal_token(token, neg, int_part, frac_part);

	if (text_ok) {
		std::string kept_digits; // integer + kept-fraction digits
		size_t kept_frac;
		if (precision >= 0) {
			// Python-authority parity: the Decimal context has 28 digits of
			// precision, so quantize raises InvalidOperation (-> null) when
			// the result coefficient would exceed 28 digits.
			if (static_cast<int64_t>(int_part.size()) + precision > 28) {
				return NullOpt<std::string>();
			}
			kept_frac = static_cast<size_t>(precision);
			if (kept_frac > frac_part.size()) {
				kept_frac = frac_part.size();
			}
			if (static_cast<size_t>(precision) >= frac_part.size()) {
				// Identity: no digits are dropped.
				kept_digits = int_part + frac_part;
			} else {
				bool round_up = frac_part[static_cast<size_t>(precision)] >= '5';
				kept_digits = int_part + frac_part.substr(0, kept_frac);
				if (round_up) {
					round_digits_increment(kept_digits);
				}
			}
		} else {
			int64_t drop = -precision;
			kept_frac = 0;
			if (static_cast<int64_t>(int_part.size()) <= drop) {
				kept_digits = "0"; // everything rounds (or truncates) to zero
			} else {
				size_t keep = static_cast<size_t>(static_cast<int64_t>(int_part.size()) - drop);
				bool round_up = int_part[keep] >= '5';
				kept_digits = int_part.substr(0, keep);
				if (round_up) {
					round_digits_increment(kept_digits);
				}
			}
		}
		// Same 28-digit coefficient guard after rounding (a carry can add a
		// digit; Python's quantize raises InvalidOperation there too).
		if (kept_digits.size() > 28) {
			return NullOpt<std::string>();
		}
		if (precision < 0 && static_cast<int64_t>(int_part.size()) > -precision) {
			// Negative precision scales back up: the dropped integer places
			// are zeros (1250 at precision -2 keeps mantissa '13' -> '1300').
			kept_digits.append(static_cast<size_t>(-precision), '0');
		}
		std::string text = neg ? "-" : "";
		if (kept_digits.size() > kept_frac) {
			text += kept_digits.substr(0, kept_digits.size() - kept_frac);
		} else {
			text += "0";
		}
		if (kept_frac > 0) {
			std::string f = kept_digits.substr(kept_digits.size() - kept_frac);
			text += "." + f;
		}
		result_value = std::strtod(text.c_str(), nullptr);
	} else {
		// Exponent-notation or unparsable-text fallback: double math with a
		// bounded multiplier (no loop, so no INT_MIN / unbounded-spin UB).
		double m = std::pow(10.0, static_cast<double>(precision));
		double scaled = (precision < 0) ? q->value / m : q->value * m;
		double rounded = (scaled >= 0) ? std::floor(scaled + 0.5) : std::ceil(scaled - 0.5);
		result_value = (precision < 0) ? rounded * m : rounded / m;
	}
	if (!std::isfinite(result_value)) {
		return NullOpt<std::string>();
	}
	q->value = result_value;
	return format_quantity_json(*q);
}

Optional<bool> quantity_comparable(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1 || !q2) return NullOpt<bool>();
	// Commensurable iff a unit-aware equality comparison is determined
	// (quantity_compare returns NullOpt for incompatible unit pairs such
	// as 'cm' vs 'cm2', calendar 'year' vs UCUM 'a', or unknown codes).
	return quantity_compare(q1_json, q2_json, "==").has_value();
}

Optional<std::string> quantity_abs(const std::string &q_json) {
	auto q = parse_quantity_json(q_json);
	if (!q) return NullOpt<std::string>();
	if (q->value < 0) q->value = -q->value;
	return format_quantity_json(*q);
}

// A signed count of 1e-8 units at the CQL Decimal scale. The whole Decimal
// range (±99999999999999999999.99999999 = 10^28 - 1 units) fits, so every
// representable Quantity is divided exactly and no magnitude falls back to
// binary64 arithmetic. Mirrors the Python int counts of `_cql_scale_units`.
typedef __int128 CqlScale8Units;
static const CqlScale8Units kCqlScale8Max = static_cast<CqlScale8Units>(
    (static_cast<unsigned __int128>(9999999999999999999ULL) * 10ULL + 9ULL) * 100000000ULL + 99999999ULL);

// Plain decimal text (integer part, fractional part, sign) as 1e-8 units,
// rounded half away from zero at the 8th fractional digit. False when the
// magnitude leaves the CQL Decimal range.
static bool decimal_text_to_scale8_units(bool neg, const std::string &int_part, const std::string &frac_part,
                                         CqlScale8Units &units) {
	static const char kZeros[9] = "00000000";
	std::string digits = int_part;
	digits.reserve(int_part.size() + 9);
	size_t frac_count = frac_part.size();
	size_t keep = frac_count < 8 ? frac_count : 8;
	digits.append(frac_part, 0, keep);
	digits.append(kZeros, 8 - keep);
	CqlScale8Units count = 0;
	for (char ch : digits) {
		int digit = ch - '0';
		if (count > (kCqlScale8Max - digit) / 10) {
			return false;
		}
		count = count * 10 + digit;
	}
	if (frac_count > 8 && frac_part[8] >= '5') {
		if (count >= kCqlScale8Max) {
			return false;
		}
		count += 1;
	}
	units = neg ? -count : count;
	return true;
}

// The shortest round-trip text of a binary64 value, as 1e-8 units. Used for a
// Quantity whose JSON value is in exponent notation (the authored digits are
// then the double's anyway).
static bool double_to_scale8_units(double value, CqlScale8Units &units) {
	if (!std::isfinite(value)) return false;
	char text[64], plain[512];
	if (!shortest_text(value, text, sizeof(text)) || !expand_exponent(text, plain, sizeof(plain))) {
		return false;
	}
	bool int_neg = false;
	std::string int_part, frac_part;
	if (!is_plain_decimal_token(std::string(plain), int_neg, int_part, frac_part)) {
		return false;
	}
	return decimal_text_to_scale8_units(int_neg, int_part, frac_part, units);
}

// The AUTHORED Quantity value (the JSON decimal token, never the binary64
// `value`) as 1e-8 units: `123456789012.12345678` is 12345678901212345678
// units, where a double round trip stops at 123456789012.12346.
static bool authored_scale8_units(const std::string &q_json, double fallback, CqlScale8Units &units) {
	std::string token = extract_raw_value_token(q_json);
	bool neg = false;
	std::string int_part, frac_part;
	if (!token.empty() && is_plain_decimal_token(token, neg, int_part, frac_part)) {
		return decimal_text_to_scale8_units(neg, int_part, frac_part, units);
	}
	return double_to_scale8_units(fallback, units);
}

// A count of 1e-8 units as plain fixed-point text with 8 fractional digits
// (the text route keeps `10.00000000` at 10, not 9.999999999999998).
static std::string scale8_units_text(CqlScale8Units units) {
	bool neg = units < 0;
	unsigned __int128 whole = neg ? -(unsigned __int128)units : (unsigned __int128)units;
	unsigned long long fraction = (unsigned long long)(whole % 100000000ULL);
	whole /= 100000000ULL;
	std::string text;
	if (whole >= 1000000000000000000ULL) {
		char pad[32];
		std::snprintf(pad, sizeof(pad), "%018llu", (unsigned long long)(whole % 1000000000000000000ULL));
		text = std::to_string((unsigned long long)(whole / 1000000000000000000ULL)) + pad;
	} else {
		text = std::to_string((unsigned long long)whole);
	}
	// The scale-8 trailing zeros are dropped (`10.00000000` renders `10.0`),
	// like the Python `_exact_quantity_value`.
	char frac[32];
	std::snprintf(frac, sizeof(frac), "%08llu", fraction);
	std::string fraction_text(frac);
	while (fraction_text.size() > 1 && fraction_text.back() == '0') {
		fraction_text.pop_back();
	}
	return (neg ? "-" : "") + text + "." + fraction_text;
}

// `units * factor`, the factor read from its shortest decimal text, rounded
// half away from zero at scale 8: an exact decimal product, never a binary64
// one. The Python twin multiplies the authored Decimal by the same text
// (`_conversion_factor_text`). False for a non-finite or unparsable factor.
static bool scale_units_times_factor(CqlScale8Units units, double factor, CqlScale8Units &out) {
	if (!std::isfinite(factor)) return false;
	char text[64], plain[512];
	if (!shortest_text(factor, text, sizeof(text)) || !expand_exponent(text, plain, sizeof(plain))) {
		return false;
	}
	bool neg = false;
	std::string int_part, frac_part;
	if (!is_plain_decimal_token(std::string(plain), neg, int_part, frac_part)) {
		return false;
	}
	std::string digits = int_part + frac_part;
	if (digits.size() > 30) {
		return false;
	}
	CqlScale8Units mantissa = 0;
	for (char ch : digits) {
		mantissa = mantissa * 10 + (ch - '0');
	}
	// units * mantissa / 10^frac, in two halves so the 128-bit product cannot
	// overflow for any representable units.
	const CqlScale8Units base = 1000000000;
	CqlScale8Units divisor = 1;
	size_t frac_count = frac_part.size();
	bool tiny = frac_count > 30; // the factor is below 1e-30: every product rounds to zero
	if (!tiny) {
		for (size_t i = 0; i < frac_count; i++) {
			divisor *= 10;
		}
	}
	CqlScale8Units high = mantissa / base, low = mantissa % base;
	CqlScale8Units quotient = 0, remainder = 0;
	if (!tiny && high > 0) {
		quotient = units * high / divisor;
		remainder = units * high % divisor;
		if (quotient > kCqlScale8Max / base || quotient < -kCqlScale8Max / base) {
			return false;
		}
		quotient *= base;
	}
	if (!tiny) {
		CqlScale8Units tail = remainder * base + units * low;
		CqlScale8Units extra = tail / divisor;
		if ((quotient > 0 && extra > kCqlScale8Max - quotient) ||
		    (quotient < 0 && extra < -kCqlScale8Max - quotient)) {
			return false;
		}
		quotient += extra;
		remainder = tail % divisor;
	} else {
		remainder = 0;
	}
	if (2 * remainder >= divisor || 2 * remainder <= -divisor) {
		quotient += (units < 0) ? -1 : 1; // half away from zero
	}
	out = quotient;
	return true;
}

// The operands of `mod` / `div` in the DIVISOR's unit as 1e-8 unit counts
// (`left` in that unit, `right` as authored), or NullOpt for the specified
// nulls (CQL §Modulo / §TruncatedDivide; Python `_divided_pair`): a number is
// implicitly the Quantity `n '1'`; the operands are brought to a common unit
// as for division (FHIR-59659). A unitless divisor divides the left value in
// its own unit; a unitless LEFT operand cannot convert to a unit divisor
// (null, like an incommensurable pair); a zero divisor is null.
struct DividedPair {
	CqlScale8Units left;
	CqlScale8Units right;
	std::string result_code;
};

static Optional<DividedPair> divided_pair(const std::string &q1_json, const ParsedQuantity &q1,
                                          const std::string &q2_json, const ParsedQuantity &q2) {
	std::string code1 = q1.code.empty() ? "1" : q1.code;
	std::string code2 = q2.code.empty() ? "1" : q2.code;
	if (code1 == "1" && code2 != "1") {
		return NullOpt<DividedPair>();
	}
	CqlScale8Units left = 0, right = 0;
	if (!authored_scale8_units(q2_json, q2.value, right)) return NullOpt<DividedPair>();
	if (code1 == code2 || code2 == "1") {
		if (!authored_scale8_units(q1_json, q1.value, left)) return NullOpt<DividedPair>();
	} else {
		if (!units_compatible(code1, code2)) return NullOpt<DividedPair>();
		// Offset temperatures convert affinely (to_base shifts by 32 / 273.15),
		// which a factor cannot carry; the Python twin (pint) refuses them.
		if (code1 == "[degF]" || code1 == "degF" || code1 == "K" || code2 == "[degF]" || code2 == "degF" ||
		    code2 == "K") {
			return NullOpt<DividedPair>();
		}
		auto base1 = to_base(1.0, code1);
		auto factor = base1.has_value() ? from_base(base1.value(), code2) : NullOpt<double>();
		if (!factor.has_value()) return NullOpt<DividedPair>();
		CqlScale8Units authored = 0;
		if (!authored_scale8_units(q1_json, q1.value, authored)) return NullOpt<DividedPair>();
		if (!scale_units_times_factor(authored, factor.value(), left)) return NullOpt<DividedPair>();
	}
	if (right == 0) return NullOpt<DividedPair>();
	DividedPair pair;
	pair.left = left;
	pair.right = right;
	pair.result_code = code2 == "1" ? code1 : code2;
	return Optional<DividedPair>(pair);
}

// trunc(left / right): the quotient truncates toward zero.
static CqlScale8Units truncated_quotient(CqlScale8Units left, CqlScale8Units right) {
	return left / right;
}

Optional<std::string> quantity_modulo(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1 || !q2) return NullOpt<std::string>();
	auto pair = divided_pair(q1_json, *q1, q2_json, *q2);
	if (!pair.has_value()) return NullOpt<std::string>();
	// x - y * trunc(x / y) on exact 1e-8 unit counts of the authored values.
	CqlScale8Units remainder = pair->left - pair->right * truncated_quotient(pair->left, pair->right);
	ParsedQuantity result;
	result.system = q1->system;
	result.code = pair->result_code;
	return format_quantity_json_value_text(result, scale8_units_text(remainder));
}

Optional<std::string> quantity_truncated_divide(const std::string &q1_json, const std::string &q2_json) {
	auto q1 = parse_quantity_json(q1_json);
	auto q2 = parse_quantity_json(q2_json);
	if (!q1 || !q2) return NullOpt<std::string>();
	auto pair = divided_pair(q1_json, *q1, q2_json, *q2);
	if (!pair.has_value()) return NullOpt<std::string>();
	// Quantity / Quantity cancels units: the truncated quotient is the
	// dimensionless '1' quantity (cql-tests TruncatedDivide10By5DQuantity).
	ParsedQuantity result;
	result.system = q1->system;
	result.code = "1";
	// The quotient is a whole number: 1e-8 units of the count.
	CqlScale8Units quotient = truncated_quotient(pair->left, pair->right);
	if (quotient > kCqlScale8Max / 100000000 || quotient < -kCqlScale8Max / 100000000) {
		return NullOpt<std::string>(); // more digits than a Decimal holds
	}
	return format_quantity_json_value_text(result, scale8_units_text(quotient * 100000000));
}

Optional<std::string> to_quantity(const std::string &s) {
	if (s.empty()) return NullOpt<std::string>();
	// CQL 1.5 Appendix B §ToQuantity (Table 9-E): a Quantity input is the
	// identity conversion ("the quantity itself"). Quantity values arrive on
	// this surface as canonical Quantity JSON, so re-emit them after parsing.
	// (Ratio JSON is handled by the Python-side authority; the native path is
	// not reachable for ratios because ToRatio is Python-registered only.)
	if (s.front() == '{') {
		auto q = parse_quantity_json(s);
		if (!q) return NullOpt<std::string>();
		if (q->code.empty()) q->code = "1";
		if (q->system.empty()) q->system = "http://unitsofmeasure.org";
		if (!is_valid_quantity_unit(q->code)) return NullOpt<std::string>();
		return format_quantity_json(*q);
	}
	// Match the CQL ToQuantity string grammar: (+|-)?#0(.0#)?('<unit>')?
	const char *p = s.c_str();
	if (*p == '+' || *p == '-') p++;

	const char *integer_start = p;
	while (std::isdigit(static_cast<unsigned char>(*p))) p++;
	if (p == integer_start) return NullOpt<std::string>();

	if (*p == '.') {
		p++;
		const char *fraction_start = p;
		while (std::isdigit(static_cast<unsigned char>(*p))) p++;
		if (p == fraction_start) return NullOpt<std::string>();
	}

	std::string decimal_text(s.c_str(), p - s.c_str());
	if (!is_representable_cql_decimal_text(decimal_text)) return NullOpt<std::string>();

	char *end = NULL;
	double val = std::strtod(s.c_str(), &end);
	if (end != p || !std::isfinite(val)) return NullOpt<std::string>();

	bool had_unit_separator_space = false;
	while (*end == ' ') {
		had_unit_separator_space = true;
		end++;
	}
	std::string unit = "1";
	if (*end == '\'') {
		end++;
		const char *unit_start = end;
		while (*end && *end != '\'') end++;
		if (*end == '\'') {
			unit = std::string(unit_start, end - unit_start);
			end++;
		} else {
			return NullOpt<std::string>();
		}
	} else if (had_unit_separator_space) {
		// CQL 1.5 Appendix B §ToQuantity: the unit designator may be a
		// calendar duration keyword (singular or plural) without quotes;
		// bare UCUM codes are NOT valid (they must be quoted).
		static const char *kCalendarUnits[] = {"year",     "years",     "month",
		                                       "months",   "week",      "weeks",
		                                       "day",      "days",      "hour",
		                                       "hours",    "minute",    "minutes",
		                                       "second",   "seconds",   "millisecond",
		                                       "milliseconds"};
		bool is_calendar = false;
		std::string bare(end);
		for (const char *kw : kCalendarUnits) {
			if (bare == kw) {
				is_calendar = true;
				break;
			}
		}
		if (!is_calendar || bare.empty()) {
			return NullOpt<std::string>();
		}
		unit = bare;
		end += bare.size();
	}
	if (*end != '\0') return NullOpt<std::string>();

	ParsedQuantity q;
	q.value = val;
	q.code = unit;
	if (!is_valid_quantity_unit(q.code)) return NullOpt<std::string>();
	q.system = "http://unitsofmeasure.org";
	return format_quantity_json(q);
}

static bool is_valid_code_object(yyjson_val *value) {
	if (!yyjson_is_obj(value)) return false;
	yyjson_val *code = yyjson_obj_get(value, "code");
	if (!code || !yyjson_is_str(code)) return false;
	if (yyjson_obj_get(value, "value")) return false;
	return true;
}

Optional<std::string> to_concept(const std::string &code_json) {
	if (code_json.empty()) return NullOpt<std::string>();
	// Wrap code in a concept: {"codes": [code]}
	yyjson_doc *doc = yyjson_read(code_json.c_str(), code_json.size(), 0);
	if (!doc) return NullOpt<std::string>();

	yyjson_mut_doc *mut_doc = yyjson_mut_doc_new(NULL);
	yyjson_mut_val *root = yyjson_mut_obj(mut_doc);
	yyjson_mut_doc_set_root(mut_doc, root);

	yyjson_mut_val *codes_arr = yyjson_mut_arr(mut_doc);
	yyjson_val *src_root = yyjson_doc_get_root(doc);

	if (yyjson_is_obj(src_root)) {
		if (!is_valid_code_object(src_root)) {
			yyjson_mut_doc_free(mut_doc);
			yyjson_doc_free(doc);
			return NullOpt<std::string>();
		}
		yyjson_mut_val *copied = yyjson_val_mut_copy(mut_doc, src_root);
		if (!copied) {
			yyjson_mut_doc_free(mut_doc);
			yyjson_doc_free(doc);
			return NullOpt<std::string>();
		}
		yyjson_mut_arr_append(codes_arr, copied);
	} else if (yyjson_is_arr(src_root)) {
		size_t idx, max;
		yyjson_val *elem;
		yyjson_arr_foreach(src_root, idx, max, elem) {
			if (!is_valid_code_object(elem)) {
				yyjson_mut_doc_free(mut_doc);
				yyjson_doc_free(doc);
				return NullOpt<std::string>();
			}
			yyjson_mut_val *copied = yyjson_val_mut_copy(mut_doc, elem);
			if (!copied) {
				yyjson_mut_doc_free(mut_doc);
				yyjson_doc_free(doc);
				return NullOpt<std::string>();
			}
			yyjson_mut_arr_append(codes_arr, copied);
		}
	} else {
		yyjson_mut_doc_free(mut_doc);
		yyjson_doc_free(doc);
		return NullOpt<std::string>();
	}
	yyjson_mut_obj_add_val(mut_doc, root, "codes", codes_arr);
	if (yyjson_is_obj(src_root)) {
		yyjson_val *display = yyjson_obj_get(src_root, "display");
		if (display && yyjson_is_str(display)) {
			yyjson_mut_obj_add_strcpy(mut_doc, root, "display", yyjson_get_str(display));
		}
	}

	char *json_str = yyjson_mut_write(mut_doc, 0, NULL);
	std::string result;
	if (json_str) {
		result = json_str;
		free(json_str);
	}

	yyjson_mut_doc_free(mut_doc);
	yyjson_doc_free(doc);
	return result.empty() ? NullOpt<std::string>() : Optional<std::string>(result);
}

} // namespace cql
