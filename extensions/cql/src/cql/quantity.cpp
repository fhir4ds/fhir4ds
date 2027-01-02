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

static bool shortest_text(double value, char *buffer, size_t size);
static bool expand_exponent(const char *text, char *out, size_t size);
static bool is_plain_decimal_token(const std::string &token, bool &neg, std::string &int_part, std::string &frac_part);
static bool round_digits_increment(std::string &digits);

// =====================================================================
// UCUM resolution (QA-D22-001/002/003/010/011, QA-D03-003)
// =====================================================================
//
// A unit code resolves to its DIMENSION (the exponents of the UCUM base
// dimensions meter, gram, second, mole, kelvin) and an exact conversion
// FACTOR to that dimension's canonical unit. Two units are commensurable iff
// their dimensions are equal (CQL 1.5 §Add / §Equal: "the dimensions of each
// quantity must be the same, but not necessarily the unit"), and the factor
// between them is a ratio of integers times a power of ten, so a conversion is
// `value * num / den * 10^exp10` in that order in binary64 - the identical
// expression of the Python authority (`_ucum_scale` in
// fhir4ds/cql/duckdb/udf/quantity.py), with the same atom table, prefixes and
// composition grammar. Both engines therefore answer the same double for every
// pair the table covers (`1 'g' / 1 'ng'` is 1000000000 '1', `1 'g' + 1 'ng'`
// is 1000000001 'ng'), where the previous flat table answered null for every
// unit it did not list by name (`ng`, `t`, `cL`, `ks`, `g/L`, ...) and kept a
// compound unit `g/ng` for a division it could not convert.

// Exponents of the UCUM base dimensions.
enum UcumBase { kUcumM = 0, kUcumG, kUcumS, kUcumMol, kUcumK, kUcumBaseCount };

struct UcumDimension {
	int exponent[kUcumBaseCount];
	bool operator==(const UcumDimension &other) const {
		for (int i = 0; i < kUcumBaseCount; i++) {
			if (exponent[i] != other.exponent[i]) {
				return false;
			}
		}
		return true;
	}
};

// `num / den * 10^exp10`: the factor of a unit to its canonical unit, or
// between two units of one dimension. `num` and `den` are lowest terms with no
// trailing tens and are exact in binary64.
struct UcumFactor {
	long long num;
	long long den;
	int exp10;
};

struct UcumUnit {
	UcumDimension dim;
	UcumFactor factor;
	bool affine; // an offset temperature: convertible only through the affine path
};

static UcumDimension ucum_dim(std::initializer_list<std::pair<UcumBase, int>> terms) {
	UcumDimension dim;
	for (int i = 0; i < kUcumBaseCount; i++) {
		dim.exponent[i] = 0;
	}
	for (const auto &term : terms) {
		dim.exponent[term.first] = term.second;
	}
	return dim;
}

// The largest numerator or denominator a factor carries: both engines scale in
// binary64, and an integer count is exact in it only below 2^53.
static const long long kUcumExactInt = 9007199254740991LL;
static const int kUcumMaxExponent = 308;

// UCUM case-sensitive symbols (the c/s form CQL §Quantity requires) and the
// calendar duration keywords: dimension, numerator, power of ten. The values
// are the UCUM definitions: `a` = 365.25 d and `mo` = a/12, `[in_i]` = 2.54 cm,
// `[lb_av]` = 453.59237 g, `[oz_av]` = 28.349523125 g, `mm[Hg]` = 133.322 Pa,
// `cm[H2O]` = 98066.5 Pa, `cal` = 4.184 J, `L` = 1e-3 m3. Mirrors `_UCUM_ATOMS`.
struct UcumAtom {
	UcumDimension dim;
	long long num;
	int exp10;
};

static const std::unordered_map<std::string, UcumAtom> &ucum_atoms() {
	static const std::unordered_map<std::string, UcumAtom> table = {
	    // dimensionless
	    {"1", {ucum_dim({}), 1, 0}},
	    {"%", {ucum_dim({}), 1, -2}},
	    // time -> second
	    {"s", {ucum_dim({{kUcumS, 1}}), 1, 0}},
	    {"second", {ucum_dim({{kUcumS, 1}}), 1, 0}},
	    {"seconds", {ucum_dim({{kUcumS, 1}}), 1, 0}},
	    {"ms", {ucum_dim({{kUcumS, 1}}), 1, -3}},
	    {"millisecond", {ucum_dim({{kUcumS, 1}}), 1, -3}},
	    {"milliseconds", {ucum_dim({{kUcumS, 1}}), 1, -3}},
	    {"min", {ucum_dim({{kUcumS, 1}}), 60, 0}},
	    {"minute", {ucum_dim({{kUcumS, 1}}), 60, 0}},
	    {"minutes", {ucum_dim({{kUcumS, 1}}), 60, 0}},
	    {"h", {ucum_dim({{kUcumS, 1}}), 3600, 0}},
	    {"hour", {ucum_dim({{kUcumS, 1}}), 3600, 0}},
	    {"hours", {ucum_dim({{kUcumS, 1}}), 3600, 0}},
	    {"d", {ucum_dim({{kUcumS, 1}}), 86400, 0}},
	    {"day", {ucum_dim({{kUcumS, 1}}), 86400, 0}},
	    {"days", {ucum_dim({{kUcumS, 1}}), 86400, 0}},
	    {"wk", {ucum_dim({{kUcumS, 1}}), 604800, 0}},
	    {"week", {ucum_dim({{kUcumS, 1}}), 604800, 0}},
	    {"weeks", {ucum_dim({{kUcumS, 1}}), 604800, 0}},
	    {"mo", {ucum_dim({{kUcumS, 1}}), 2629800, 0}},
	    {"a", {ucum_dim({{kUcumS, 1}}), 31557600, 0}},
	    {"yr", {ucum_dim({{kUcumS, 1}}), 31557600, 0}},
	    {"year", {ucum_dim({{kUcumS, 1}}), 31557600, 0}},
	    {"years", {ucum_dim({{kUcumS, 1}}), 31557600, 0}},
	    {"month", {ucum_dim({{kUcumS, 1}}), 2629800, 0}},
	    {"months", {ucum_dim({{kUcumS, 1}}), 2629800, 0}},
	    // length -> meter
	    {"m", {ucum_dim({{kUcumM, 1}}), 1, 0}},
	    {"[in_i]", {ucum_dim({{kUcumM, 1}}), 254, -4}},
	    {"in", {ucum_dim({{kUcumM, 1}}), 254, -4}},
	    {"[ft_i]", {ucum_dim({{kUcumM, 1}}), 3048, -4}},
	    {"ft", {ucum_dim({{kUcumM, 1}}), 3048, -4}},
	    {"[yd_i]", {ucum_dim({{kUcumM, 1}}), 9144, -4}},
	    {"[mi_i]", {ucum_dim({{kUcumM, 1}}), 1609344, -3}},
	    // mass -> gram
	    {"g", {ucum_dim({{kUcumG, 1}}), 1, 0}},
	    {"mcg", {ucum_dim({{kUcumG, 1}}), 1, -6}},
	    {"t", {ucum_dim({{kUcumG, 1}}), 1, 6}},
	    {"[lb_av]", {ucum_dim({{kUcumG, 1}}), 45359237, -8}},
	    {"lb", {ucum_dim({{kUcumG, 1}}), 45359237, -8}},
	    {"[oz_av]", {ucum_dim({{kUcumG, 1}}), 28349523125LL, -12}},
	    {"oz", {ucum_dim({{kUcumG, 1}}), 28349523125LL, -12}},
	    // volume -> cubic meter (1 L = 1e-3 m3; `cm3` and `m3` come from the exponent grammar)
	    {"L", {ucum_dim({{kUcumM, 3}}), 1, -3}},
	    {"l", {ucum_dim({{kUcumM, 3}}), 1, -3}},
	    // amount -> mole
	    {"mol", {ucum_dim({{kUcumMol, 1}}), 1, 0}},
	    // pressure -> gram / meter / second2
	    {"Pa", {ucum_dim({{kUcumG, 1}, {kUcumM, -1}, {kUcumS, -2}}), 1000, 0}},
	    {"mm[Hg]", {ucum_dim({{kUcumG, 1}, {kUcumM, -1}, {kUcumS, -2}}), 133322, 0}},
	    {"mmHg", {ucum_dim({{kUcumG, 1}, {kUcumM, -1}, {kUcumS, -2}}), 133322, 0}},
	    {"cm[H2O]", {ucum_dim({{kUcumG, 1}, {kUcumM, -1}, {kUcumS, -2}}), 980665, -1}},
	    {"cmH2O", {ucum_dim({{kUcumG, 1}, {kUcumM, -1}, {kUcumS, -2}}), 980665, -1}},
	    // energy -> gram . meter2 / second2
	    {"J", {ucum_dim({{kUcumG, 1}, {kUcumM, 2}, {kUcumS, -2}}), 1000, 0}},
	    {"cal", {ucum_dim({{kUcumG, 1}, {kUcumM, 2}, {kUcumS, -2}}), 4184, 0}},
	    // offset temperatures: converted affinely (to_base / from_base), never by a factor
	    {"Cel", {ucum_dim({{kUcumK, 1}}), 1, 0}},
	    {"degC", {ucum_dim({{kUcumK, 1}}), 1, 0}},
	    {"K", {ucum_dim({{kUcumK, 1}}), 1, 0}},
	    {"[degF]", {ucum_dim({{kUcumK, 1}}), 1, 0}},
	    {"degF", {ucum_dim({{kUcumK, 1}}), 1, 0}},
	};
	return table;
}

// The offset-temperature atoms.
static bool ucum_is_affine_atom(const std::string &term) {
	// No sentinel entry: a range-for walks the whole array, and comparing a
	// std::string with the nullptr sentinel is a segfault (POST-REBUILD-001,
	// REV2A-010: the two index loops beside it were the same trap).
	static const char *const atoms[] = {"Cel", "degC", "K", "[degF]", "degF"};
	for (const char *atom : atoms) {
		if (term == atom) {
			return true;
		}
	}
	return false;
}

// UCUM metric prefixes (c/s) as a power of ten; the two-character `da` first.
struct UcumPrefix {
	const char *symbol;
	int exponent;
};
static const UcumPrefix kUcumPrefixes[] = {{"da", 1},   {"Y", 24}, {"Z", 21}, {"E", 18}, {"P", 15},
                                           {"T", 12},  {"G", 9},  {"M", 6},  {"k", 3},  {"h", 2},
                                           {"d", -1},  {"c", -2}, {"m", -3}, {"u", -6}, {"n", -9},
                                           {"p", -12}, {"f", -15}, {"a", -18}, {"z", -21}, {"y", -24}};

static __int128 ucum_gcd(__int128 a, __int128 b) {
	while (b != 0) {
		__int128 t = a % b;
		a = b;
		b = t;
	}
	return a < 0 ? -a : a;
}

static bool ucum_mul_checked(__int128 a, __int128 b, __int128 &out) {
	return !__builtin_mul_overflow(a, b, &out);
}

// The canonical factor `num / den * 10^exp10` (lowest terms, no trailing tens).
// False when the integers exceed the exact binary64 range: such a pair is not
// converted rather than converted inexactly (Python `_ucum_reduce`).
static Optional<UcumFactor> ucum_reduce(__int128 num, __int128 den, int exp10) {
	if (num <= 0 || den <= 0) {
		return NullOpt<UcumFactor>();
	}
	__int128 common = ucum_gcd(num, den);
	num /= common;
	den /= common;
	while (num % 10 == 0) {
		num /= 10;
		exp10++;
	}
	while (den % 10 == 0) {
		den /= 10;
		exp10--;
	}
	if (num > kUcumExactInt || den > kUcumExactInt || exp10 > kUcumMaxExponent || exp10 < -kUcumMaxExponent) {
		return NullOpt<UcumFactor>();
	}
	UcumFactor factor;
	factor.num = static_cast<long long>(num);
	factor.den = static_cast<long long>(den);
	factor.exp10 = exp10;
	return Optional<UcumFactor>(factor);
}

// A separator-free, `{annotation}`-free UCUM term: an atom, a metric prefix
// and an atom (`ng`, `ks`, `cL`, `kPa`), a power of ten (`10*3`), each with an
// optional one-digit exponent (`cm2`, `cm3`). An atom is read whole before a
// prefix is tried, so `min` is the minute and `d` the day.
static Optional<UcumUnit> resolve_ucum_term(const std::string &term) {
	std::string stem = term;
	int exponent = 1;
	const bool power_of_ten = stem.size() > 3 && stem.compare(0, 2, "10") == 0 && (stem[2] == '*' || stem[2] == '^');
	if (!power_of_ten && stem.size() > 1) {
		char last = stem[stem.size() - 1];
		if (last >= '1' && last <= '9') {
			exponent = last - '0';
			stem = stem.substr(0, stem.size() - 1);
		}
	}
	if (power_of_ten) {
		// a power-of-ten term `10*<n>` / `10^<n>`
		bool negative = false;
		size_t i = 3;
		if (stem[i] == '-' || stem[i] == '+') {
			negative = stem[i] == '-';
			i++;
		}
		if (i >= stem.size()) {
			return NullOpt<UcumUnit>();
		}
		int power = 0;
		for (; i < stem.size(); i++) {
			if (stem[i] < '0' || stem[i] > '9') {
				return NullOpt<UcumUnit>();
			}
			if (power <= kUcumMaxExponent) {
				power = power * 10 + (stem[i] - '0');
			}
		}
		if (power > kUcumMaxExponent) {
			return NullOpt<UcumUnit>();
		}
		UcumUnit unit;
		unit.dim = ucum_dim({});
		unit.factor.num = 1;
		unit.factor.den = 1;
		unit.factor.exp10 = negative ? -power : power;
		unit.affine = false;
		return Optional<UcumUnit>(unit);
	}
	const auto &atoms = ucum_atoms();
	auto atom = atoms.find(stem);
	int prefix_exponent = 0;
	if (atom == atoms.end()) {
		for (const auto &prefix : kUcumPrefixes) {
			size_t width = std::strlen(prefix.symbol);
			if (stem.size() > width && stem.compare(0, width, prefix.symbol) == 0) {
				auto rest = atoms.find(stem.substr(width));
				if (rest != atoms.end()) {
					atom = rest;
					prefix_exponent = prefix.exponent;
					break;
				}
			}
		}
	}
	if (atom == atoms.end()) {
		return NullOpt<UcumUnit>();
	}
	const bool affine = prefix_exponent == 0 && ucum_is_affine_atom(stem);
	if (affine && exponent != 1) {
		return NullOpt<UcumUnit>(); // an offset temperature has no prefix and no exponent
	}
	__int128 num = 1;
	for (int i = 0; i < exponent; i++) {
		if (!ucum_mul_checked(num, atom->second.num, num)) {
			return NullOpt<UcumUnit>();
		}
	}
	auto factor = ucum_reduce(num, 1, (atom->second.exp10 + prefix_exponent) * exponent);
	if (!factor.has_value()) {
		return NullOpt<UcumUnit>();
	}
	UcumUnit unit;
	unit.dim = atom->second.dim;
	for (int i = 0; i < kUcumBaseCount; i++) {
		unit.dim.exponent[i] *= exponent;
	}
	unit.factor = factor.value();
	unit.affine = affine;
	return Optional<UcumUnit>(unit);
}

// The resolution of one unit code, for the per-thread cache.
struct UcumResolved {
	bool resolved;
	UcumUnit unit;
	UcumResolved() : resolved(false), unit() {
		for (int i = 0; i < kUcumBaseCount; i++) {
			unit.dim.exponent[i] = 0;
		}
		unit.factor.num = 1;
		unit.factor.den = 1;
		unit.factor.exp10 = 0;
		unit.affine = false;
	}
};

// Resolve a UCUM unit code to its dimension and exact factor.
//
// Grammar: `{annotations}` are removed; `/` separates the numerator from the
// denominator terms, `.` joins product terms; an empty component is allowed
// only where an annotation stood or as the numerator of a leading `/`
// (`{copies}/mL`, `/min`). Parentheses and unknown terms do not resolve (the
// Python authority then falls through to pint). An offset temperature resolves
// only as a whole unit; it has no compound form.
//
// The resolution is returned BY VALUE (REV2A-003): the per-thread cache is
// cleared at 8192 entries, and a reference into it (`ucum_pair` holds `r1`
// across the second lookup, `render_ucum_unit` holds `symbol` while it
// scales) dangled once that second lookup was the clear. Unit codes come
// from data, so the path is reachable in a vectorised loop. A copy is a
// plain small struct, so no caller can observe the cache being cleared.
static UcumResolved resolve_ucum_unit(const std::string &code) {
	typedef std::unordered_map<std::string, UcumResolved> UcumCache;
	static thread_local UcumCache cache;
	auto cached = cache.find(code);
	if (cached != cache.end()) {
		return cached->second;
	}
	UcumResolved result;
	std::string text;
	bool had_annotation = false;
	bool bracketed = false;
	for (size_t i = 0; i < code.size(); i++) {
		if (code[i] == '{') {
			size_t close = code.find('}', i + 1);
			if (close == std::string::npos || code.find('{', i + 1) < close) {
				// unterminated or nested annotation
				bracketed = true;
				break;
			}
			had_annotation = true;
			i = close;
			continue;
		}
		if (code[i] == '}' || code[i] == '(' || code[i] == ')') {
			bracketed = true;
			break;
		}
		text += code[i];
	}
	bool ok = !bracketed;
	UcumUnit unit;
	unit.dim = ucum_dim({});
	unit.factor.num = 1;
	unit.factor.den = 1;
	unit.factor.exp10 = 0;
	unit.affine = false;
	int components = 0;
	if (ok) {
		size_t group_start = 0;
		int index = 0;
		while (ok) {
			size_t slash = text.find('/', group_start);
			std::string group = text.substr(group_start, slash == std::string::npos ? std::string::npos : slash - group_start);
			const int sign = index == 0 ? 1 : -1;
			size_t term_start = 0;
			while (ok) {
				size_t dot = group.find('.', term_start);
				std::string term = group.substr(term_start, dot == std::string::npos ? std::string::npos : dot - term_start);
				if (term.empty()) {
					if (!(had_annotation || (term_start == 0 && group.empty() && index == 0 && slash != std::string::npos))) {
						ok = false; // a doubled or leading separator
					}
				} else {
					auto resolved = resolve_ucum_term(term);
					if (!resolved.has_value()) {
						ok = false;
					} else {
						__int128 num, den;
						if (sign > 0) {
							ok = ucum_mul_checked(unit.factor.num, resolved->factor.num, num) &&
							     ucum_mul_checked(unit.factor.den, resolved->factor.den, den);
						} else {
							ok = ucum_mul_checked(unit.factor.num, resolved->factor.den, num) &&
							     ucum_mul_checked(unit.factor.den, resolved->factor.num, den);
						}
						if (ok) {
							auto reduced = ucum_reduce(num, den, unit.factor.exp10 + sign * resolved->factor.exp10);
							ok = reduced.has_value();
							if (ok) {
								unit.factor = reduced.value();
							}
						}
						for (int b = 0; b < kUcumBaseCount; b++) {
							unit.dim.exponent[b] += sign * resolved->dim.exponent[b];
						}
						components++;
						unit.affine = unit.affine || resolved->affine;
					}
				}
				if (dot == std::string::npos) {
					break;
				}
				term_start = dot + 1;
			}
			if (slash == std::string::npos) {
				break;
			}
			group_start = slash + 1;
			index++;
		}
	}
	if (ok && unit.affine && components != 1) {
		ok = false;
	}
	result.resolved = ok;
	result.unit = unit;
	if (cache.size() >= 8192) {
		cache.clear();
	}
	return cache.emplace(code, result).first->second;
}

// Two unit codes both resolved by the UCUM table and not offset temperatures.
// A resolved pair of different dimensions is NOT filtered out: the caller
// answers the specified null for it.
static bool ucum_pair(const std::string &code1, const std::string &code2, UcumUnit &unit1, UcumUnit &unit2) {
	const UcumResolved r1 = resolve_ucum_unit(code1);
	const UcumResolved r2 = resolve_ucum_unit(code2);
	if (!r1.resolved || !r2.resolved || r1.unit.affine || r2.unit.affine) {
		return false;
	}
	unit1 = r1.unit;
	unit2 = r2.unit;
	return true;
}

// The factor that converts a value from one unit to another of the same dimension.
static Optional<UcumFactor> ucum_ratio(const UcumUnit &from, const UcumUnit &to) {
	return ucum_reduce(static_cast<__int128>(from.factor.num) * to.factor.den,
	                   static_cast<__int128>(from.factor.den) * to.factor.num, from.factor.exp10 - to.factor.exp10);
}

// The factor to the canonical unit, as the binary64 both engines compute.
static double ucum_factor_value(const UcumFactor &factor) {
	return static_cast<double>(factor.num) / static_cast<double>(factor.den) * std::pow(10.0, static_cast<double>(factor.exp10));
}

// `value * num / den * 10^exp10`, left to right in binary64: the one
// expression both engines use for a unit conversion (Python `_ucum_scale`).
static double ucum_scale(double value, const UcumFactor &factor) {
	return value * static_cast<double>(factor.num) / static_cast<double>(factor.den) *
	       std::pow(10.0, static_cast<double>(factor.exp10));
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
	if (resolve_ucum_unit(unit).resolved) {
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
	// Sentinel-free like `ucum_is_affine_atom` (REV2A-010).
	static const char *const extra[] = {"l", "G"};
	const auto &table = GetUnitTable();
	if (table.find(atom) != table.end()) {
		return true;
	}
	for (const char *symbol : extra) {
		if (atom == symbol) {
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

// `degC` is the pint spelling of UCUM `Cel` (Python `_OFFSET_TEMPERATURE_ALIASES`).
static std::string canonical_temperature(const std::string &unit) {
	return unit == "degC" ? "Cel" : unit;
}

// An offset-temperature unit (Cel, degC, K, [degF], degF).
static bool unit_is_affine(const std::string &unit) {
	const std::string canonical = canonical_temperature(unit);
	return canonical == "Cel" || canonical == "K" || canonical == "[degF]" || canonical == "degF";
}

// Convert value from source unit to base unit
static Optional<double> to_base(double value, const std::string &unit) {
	const std::string canonical = canonical_temperature(unit);
	const auto &table = GetUnitTable();
	auto it = table.find(canonical);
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
	const std::string canonical = canonical_temperature(target_unit);
	const auto &table = GetUnitTable();
	auto it = table.find(canonical);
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

// The single UCUM symbol for a dimension (`g`, `m`, `s`, `L`, `Pa`, ...),
// scaling `value` - a magnitude in the CANONICAL unit of `unit`'s dimension,
// whatever `unit.factor` says - to that symbol. False when the dimension has
// no single symbol here (a mass over a volume, say).
static bool render_ucum_unit(const UcumUnit &unit, double &value, std::string &code, const UcumUnit &divisor,
                            const std::string &divisor_code) {
	struct Rendered {
		UcumDimension dim;
		const char *code;
	};
	static const Rendered rendered[] = {
	    {ucum_dim({{kUcumM, 1}}), "m"},
	    {ucum_dim({{kUcumG, 1}}), "g"},
	    {ucum_dim({{kUcumS, 1}}), "s"},
	    {ucum_dim({{kUcumMol, 1}}), "mol"},
	    {ucum_dim({{kUcumM, 3}}), "L"},
	    {ucum_dim({{kUcumM, 2}}), "m2"},
	    {ucum_dim({{kUcumG, 1}, {kUcumM, -1}, {kUcumS, -2}}), "Pa"},
	    {ucum_dim({{kUcumG, 1}, {kUcumM, 2}, {kUcumS, -2}}), "J"},
	    {ucum_dim({{kUcumS, -1}}), "/s"},
	};
	UcumDimension zero = ucum_dim({});
	if (unit.dim == zero) {
		code = "1";
		return true;
	}
	if (unit.dim == divisor.dim) {
		// `12 'cm2' / 3 'cm'` is `4 'cm`' (CQL §Divide): the divisor's own unit
		// when the quotient has its dimension (Python `_ucum_quotient_unit`).
		auto ratio = ucum_ratio(unit, divisor);
		if (!ratio.has_value()) {
			return false;
		}
		value = ucum_scale(value, ratio.value());
		code = divisor_code;
		return true;
	}
	for (const auto &candidate : rendered) {
		if (unit.dim == candidate.dim) {
			const UcumResolved symbol = resolve_ucum_unit(candidate.code);
			if (!symbol.resolved) {
				return false;
			}
			auto ratio = ucum_ratio(unit, symbol.unit);
			if (!ratio.has_value()) {
				return false;
			}
			value = ucum_scale(value, ratio.value());
			code = candidate.code;
			return true;
		}
	}
	return false;
}

// Get the base unit for a given unit code
static Optional<std::string> get_base_unit(const std::string &unit) {
	const auto &table = GetUnitTable();
	auto it = table.find(canonical_temperature(unit));
	if (it == table.end()) {
		return NullOpt<std::string>();
	}
	return it->second.base_unit;
}

// Check if two units are commensurable: the same UCUM dimension when the table
// resolves both, else the same legacy base unit (the offset temperatures).
static bool units_compatible(const std::string &u1, const std::string &u2) {
	UcumUnit unit1, unit2;
	if (ucum_pair(u1, u2, unit1, unit2)) {
		return unit1.dim == unit2.dim;
	}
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

// The smaller of two legacy-table units of one base unit (CQL 1.5 §Add: the
// most granular input unit), for the pairs the UCUM table does not resolve
// (the offset temperatures). Resolved pairs pick their unit in quantity_add.
static Optional<std::string> most_granular_compatible_unit(const std::string &u1, const std::string &u2) {
	const auto &table = GetUnitTable();
	auto it1 = table.find(canonical_temperature(u1));
	auto it2 = table.find(canonical_temperature(u2));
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

// Half away from zero rounding of the SHORTEST ROUND-TRIP TEXT of `value` at
// `precision` fractional digits - the decimal the author wrote, not the
// binary64 expansion (`1.005` rounds to `1.01`, not to `1.00` the way
// floor(1.005 * 100 + 0.5) did). This is the Python authority's
// `Decimal(str(value)).quantize(10^-precision, ROUND_HALF_UP)`.
static bool round_shortest_text(double value, int precision, double &out) {
	char text[64], plain[512];
	if (!std::isfinite(value) || precision < 0) {
		return false;
	}
	if (!shortest_text(value, text, sizeof(text)) || !expand_exponent(text, plain, sizeof(plain))) {
		return false;
	}
	bool neg = false;
	std::string int_part, frac_part;
	if (!is_plain_decimal_token(std::string(plain), neg, int_part, frac_part)) {
		return false;
	}
	const size_t keep = frac_part.size() < static_cast<size_t>(precision) ? frac_part.size() : static_cast<size_t>(precision);
	std::string kept = int_part + frac_part.substr(0, keep);
	const size_t kept_frac = keep;
	if (frac_part.size() > static_cast<size_t>(precision) && frac_part[static_cast<size_t>(precision)] >= '5') {
		round_digits_increment(kept);
	}
	std::string rounded;
	if (kept.size() > static_cast<size_t>(precision)) {
		rounded = kept.substr(0, kept.size() - static_cast<size_t>(precision));
	} else {
		rounded = "0";
	}
	if (precision > 0) {
		std::string fraction = std::string(static_cast<size_t>(precision) - kept_frac, '0') + kept.substr(kept.size() - kept_frac);
		rounded += "." + fraction;
	}
	if (neg) {
		rounded = "-" + rounded;
	}
	out = std::strtod(rounded.c_str(), nullptr);
	return std::isfinite(out);
}

static Optional<bool> apply_quantity_compare(const ParsedQuantity &q1, double v1,
                                             const ParsedQuantity &q2, double v2,
                                             const std::string &op) {
	if (op == "~" || op == "!~") {
		int precision = q1.precision < q2.precision ? q1.precision : q2.precision;
		double r1 = 0.0, r2 = 0.0;
		if (!round_shortest_text(v1, precision, r1) || !round_shortest_text(v2, precision, r2)) {
			return NullOpt<bool>();
		}
		bool equivalent = r1 == r2;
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
		// Exactly one side is a duration keyword. A calendar year/month
		// against a UCUM unit is not comparable (cql-tests
		// TestQuantityMonthEqualMo); a DEFINITE duration against a UCUM time
		// unit the table resolves (`ks`, `yr`) compares in the table like any
		// other pair (Python `_compare_cql_duration_quantities`).
		const std::string &known = d1 ? code1 : code2;
		const std::string &other = d1 ? code2 : code1;
		double definite_factor = 0.0;
		const UcumResolved resolved = resolve_ucum_unit(other);
		if (definite_duration_day_factor(known, definite_factor) && resolved.resolved && !resolved.unit.affine &&
		    resolved.unit.dim == ucum_dim({{kUcumS, 1}})) {
			applicable = false;
		}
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

	// UCUM 'a'/'mo' and the calendar year/month keep their day-based
	// equivalence (cql-tests TestQuantityYearEquivalentA pins 1 year ~ 1 'a').
	// No sentinel entry: a range-for walks the whole array, and comparing a
	// std::string with the nullptr sentinel is a segfault (POST-REBUILD-001).
	static const char *variable[] = {"a", "mo", "year", "years", "month", "months"};
	bool variable_unit = false;
	for (const char *v : variable) {
		variable_unit = variable_unit || code1 == v || code2 == v;
	}
	if ((op == "~" || op == "!~") && !variable_unit) {
		// CQL 1.5 §Equivalent: "When comparing quantities with different
		// units, convert to the least granular unit", then decimal
		// equivalence. In the most granular unit every pair is a tiny
		// fraction that rounds alike (`60 's' ~ 2 'min'` was 60000 ms ~
		// 120000 ms, both 0 at precision 0 on the Python side); in `min` it
		// is 1 ~ 2. The product is the binary64 expression the Python
		// authority computes too (value * f_other / f_granular).
		if (f1 >= f2) {
			return apply_quantity_compare(q1, q1.value, q2, q2.value * (f2 / f1), op);
		}
		return apply_quantity_compare(q1, q1.value * (f1 / f2), q2, q2.value, op);
	}

	if (op == "~" || op == "!~") {
		// REV2A-001: the day-based table of the Python authority
		// (`_CQL_EQUIVALENT_DURATION_DAYS`, `_to_decimal(_exact_days(..))`),
		// not integral milliseconds: the decimal equivalence rounds at the
		// less precise operand, and the UNIT decides what that rounding
		// keeps. `1 'mo' ~ 30.4375 'd'` is 30 ~ 30.4375 days (precision 0:
		// true), where 2592000000 ~ 2629800000 ms answered false. CQL 1.5
		// §Equivalent: "convert to the least granular unit and then compare
		// the resulting decimal values using decimal semantics".
		return apply_quantity_compare(q1, q1.value * f1 / DUR_MS_PER_DAY, q2, q2.value * f2 / DUR_MS_PER_DAY, op);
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
		// CQL 1.5 §Equal / §Equivalent / §Greater: "the dimensions of each
		// quantity must be the same, but not necessarily the unit"; for
		// equivalence "convert to the least granular unit". Both engines
		// bring the right operand to the left unit through the UCUM table's
		// exact ratio (Python `quantityCompare`), never a base-unit double.
		UcumUnit unit1, unit2;
		if (ucum_pair(code1, code2, unit1, unit2)) {
			if (!(unit1.dim == unit2.dim)) {
				return NullOpt<bool>();
			}
			Optional<UcumFactor> ratio;
			if ((op == "~" || op == "!~") && ucum_factor_value(unit2.factor) > ucum_factor_value(unit1.factor)) {
				// the right unit is the larger (least granular) one: bring the left to it
				ratio = ucum_ratio(unit1, unit2);
				if (!ratio.has_value()) {
					return NullOpt<bool>();
				}
				v1 = ucum_scale(q1->value, ratio.value());
				v2 = q2->value;
			} else {
				ratio = ucum_ratio(unit2, unit1);
				if (!ratio.has_value()) {
					return NullOpt<bool>();
				}
				v1 = q1->value;
				v2 = ucum_scale(q2->value, ratio.value());
			}
		} else {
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

// A count of 1e-8 units at the CQL Decimal scale. The whole Decimal range
// (+/-99999999999999999999.99999999 = 10^28 - 1 units) fits, so every
// representable Quantity is added exactly. Mirrors the Python int counts of
// `_cql_scale_units`. (Defined here because the exact-text sum below uses it.)
typedef __int128 CqlScale8Units;
static const CqlScale8Units kCqlScale8Max = static_cast<CqlScale8Units>(
    (static_cast<unsigned __int128>(9999999999999999999ULL) * 10ULL + 9ULL) * 100000000ULL + 99999999ULL);
static bool decimal_text_to_scale8_units(bool neg, const std::string &int_part, const std::string &frac_part,
                                         CqlScale8Units &units);
static std::string scale8_units_text(CqlScale8Units units);

// The sum of two magnitudes already in one unit, on DECIMAL TEXT: each
// operand is rendered with the shortest round-trip text (the decimal the
// author wrote), taken as a count of 1e-8 units rounded half away from zero,
// and the counts are added in 128 bits - the whole CQL Decimal range, with no
// 64-bit fallback to the binary64 sum (`101 'kg' - 0.3 'oz'` is 100.9999915,
// not 100.99999149514306). This is the Python authority's `_exact_decimal_sum`
// (`Decimal(str(a)) + Decimal(str(b))`, quantized at scale 8 ROUND_HALF_UP).
// Returns false when a value is not finite or its text does not fit the
// buffers; the caller then falls back to the plain binary64 sum.
static bool add_at_cql_decimal_scale(double a, double b, double sign, double &out) {
	if (!std::isfinite(a) || !std::isfinite(b)) {
		return false;
	}
	char ta[64], tb[64];
	if (!shortest_text(a, ta, sizeof(ta)) || !shortest_text(b, tb, sizeof(tb))) {
		return false;
	}
	// Shortest text can use exponent notation ("2.5e-08", "1e+17"). Expand it
	// to plain decimal first: a small value with an exponent is well inside
	// the scale-8 domain and MUST still be quantized, so an exponent is not a
	// reason to skip.
	char pa[512], pb[512];
	if (!expand_exponent(ta, pa, sizeof(pa)) || !expand_exponent(tb, pb, sizeof(pb))) {
		return false;
	}
	bool neg_a = false, neg_b = false;
	std::string int_a, frac_a, int_b, frac_b;
	if (!is_plain_decimal_token(std::string(pa), neg_a, int_a, frac_a) ||
	    !is_plain_decimal_token(std::string(pb), neg_b, int_b, frac_b)) {
		return false;
	}
	CqlScale8Units units_a = 0, units_b = 0;
	if (!decimal_text_to_scale8_units(neg_a, int_a, frac_a, units_a) ||
	    !decimal_text_to_scale8_units(neg_b, int_b, frac_b, units_b)) {
		return false; // an operand outside the Decimal range
	}
	// The term actually added is -units_b for a subtraction; the range check
	// covers exactly the value that results.
	CqlScale8Units sum = sign < 0 ? units_a - units_b : units_a + units_b;
	if (sum > kCqlScale8Max || sum < -kCqlScale8Max) {
		out = a + sign * b; // the exact sum is still the best answer (Python `_exact_decimal_sum`)
		return true;
	}
	out = std::strtod(scale8_units_text(sum).c_str(), nullptr);
	return std::isfinite(out);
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
	if (code1 == code2) {
		return format_quantity_json({at_cql_decimal_scale(q1->value, q2->value, 1.0), code1, q1->system});
	}
	// CQL 1.5 §Add: "The unit of the result will be the most granular unit of
	// either input"; both magnitudes come to it through the UCUM table's
	// exact ratio (Python `quantityAdd`): `1.0 'g' + 1.0 'ng'` is
	// `1000000001.0 'ng'`.
	UcumUnit unit1, unit2;
	if (ucum_pair(code1, code2, unit1, unit2)) {
		if (!(unit1.dim == unit2.dim)) {
			return NullOpt<std::string>();
		}
		const bool left_granular = ucum_factor_value(unit1.factor) <= ucum_factor_value(unit2.factor);
		const UcumUnit &target = left_granular ? unit1 : unit2;
		auto ratio1 = ucum_ratio(unit1, target);
		auto ratio2 = ucum_ratio(unit2, target);
		if (!ratio1.has_value() || !ratio2.has_value()) {
			return NullOpt<std::string>();
		}
		return format_quantity_json({at_cql_decimal_scale(ucum_scale(q1->value, ratio1.value()),
		                                                  ucum_scale(q2->value, ratio2.value()), 1.0),
		                             left_granular ? code1 : code2, q1->system});
	}
	auto result_code = most_granular_compatible_unit(code1, code2);
	if (!result_code.has_value()) {
		return NullOpt<std::string>();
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

// quantity_subtract keeps the left unit: the right magnitude comes to it
// through the UCUM table's exact ratio (Python `quantitySubtract`).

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
	UcumUnit unit1, unit2;
	Optional<double> converted = NullOpt<double>();
	if (ucum_pair(code1, code2, unit1, unit2)) {
		if (!(unit1.dim == unit2.dim)) {
			return NullOpt<std::string>();
		}
		auto ratio = ucum_ratio(unit2, unit1);
		if (!ratio.has_value()) {
			return NullOpt<std::string>();
		}
		converted = Optional<double>(ucum_scale(q2->value, ratio.value()));
	} else {
		if (!units_compatible(code1, code2)) {
			return NullOpt<std::string>();
		}
		auto b2 = to_base(q2->value, code2);
		converted = b2.has_value() ? from_base(b2.value(), code1) : NullOpt<double>();
	}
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

	// CQL 1.5 §ConvertQuantity: "implementations that do support unit
	// conversion shall do so according to the conversion specified by UCUM".
	// A pair the UCUM table knows converts through its exact ratio (Python
	// `quantityConvert`); the offset temperatures keep the affine path.
	UcumUnit unit, target;
	if (ucum_pair(q->code, target_unit, unit, target)) {
		if (!(unit.dim == target.dim)) {
			return NullOpt<std::string>();
		}
		auto ratio = ucum_ratio(unit, target);
		if (!ratio.has_value()) {
			return NullOpt<std::string>();
		}
		double converted = ucum_scale(q->value, ratio.value());
		if (!std::isfinite(converted)) {
			return NullOpt<std::string>();
		}
		return format_quantity_json({converted, target_unit, q->system});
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
	} else {
		UcumUnit unit1, unit2;
		const bool resolved = ucum_pair(code1, code2, unit1, unit2);
		if (resolved && unit1.dim == unit2.dim) {
			// CQL 1.5 §9.4 Divide: commensurable units cancel and the result
			// is the dimensionless '1' (1000 'mg' / 1 'g' -> 1.0 '1'), through
			// the UCUM table's exact ratio (Python `quantityDivide`):
			// 1.0 'g' / 1.0 'ng' -> 1000000000.0 '1', not 1.0 'g/ng'.
			auto ratio = ucum_ratio(unit1, unit2);
			if (!ratio.has_value()) {
				return NullOpt<std::string>();
			}
			result.value = ucum_scale(q1->value / q2->value, ratio.value());
			if (!std::isfinite(result.value)) {
				return NullOpt<std::string>();
			}
			result.code = "1";
		} else if (resolved) {
			// Different dimensions: a product unit. The result dimension is
			// left / right with the factor ratio of the two (Python
			// `quantityDivide`, whose pint result cancels what cancels:
			// `ng / (mg/L)` is a volume, `1e6 ng / (1 mg/L)` is `1 L`).
			auto ratio = ucum_ratio(unit1, unit2);
			if (!ratio.has_value()) {
				return NullOpt<std::string>();
			}
			UcumUnit quotient;
			quotient.dim = unit1.dim;
			for (int i = 0; i < kUcumBaseCount; i++) {
				quotient.dim.exponent[i] -= unit2.dim.exponent[i];
			}
			quotient.factor = ratio.value();
			quotient.affine = false;
			result.value = ucum_scale(q1->value / q2->value, quotient.factor);
			if (!std::isfinite(result.value)) {
				return NullOpt<std::string>();
			}
			// `result.value` is in the canonical unit of the quotient's
			// dimension; `render_ucum_unit` scales a canonical magnitude.
			UcumUnit canonical;
			canonical.dim = quotient.dim;
			canonical.factor.num = 1;
			canonical.factor.den = 1;
			canonical.factor.exp10 = 0;
			canonical.affine = false;
			std::string code;
			if (!render_ucum_unit(canonical, result.value, code, unit2, code2)) {
				// no single symbol for the dimension: the quotient as written
				code = code2.find('/') == std::string::npos ? code1 + "/" + code2 : code1 + "/(" + code2 + ")";
				result.value = q1->value / q2->value;
			}
			result.code = code;
		} else if (unit_is_affine(code1) || unit_is_affine(code2)) {
			// An offset temperature has no product form (pint refuses it).
			return NullOpt<std::string>();
		} else if (units_compatible(code1, code2)) {
			// legacy base-unit cancellation
			auto base1 = to_base(q1->value, code1);
			auto base2 = to_base(q2->value, code2);
			if (base1.has_value() && base2.has_value() && base2.value() != 0) {
				result.value = base1.value() / base2.value();
				result.code = "1";
			} else {
				return NullOpt<std::string>();
			}
		} else if (is_valid_quantity_unit(code1) && is_valid_quantity_unit(code2)) {
			// Compound-unit division of valid units the tables do not
			// resolve: reduce via exponent arithmetic.
			// CQL §Divide example: 12 'cm2' / 3 'cm' -> 'cm'.
			result.code = reduce_dimensional_unit(code1, code2, /*is_divide=*/true);
		} else {
			// A unit outside the tables is invalid: CQL §6 "operating on
			// quantities with invalid ... units will result in a null" (the
			// Python authority's pint refuses it too).
			return NullOpt<std::string>();
		}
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
	// A factor of 1e21 or more applied to the whole Decimal range would wrap
	// the 128-bit product; such a product is outside the Decimal range anyway.
	if (!tiny && units != 0 && (high > kCqlScale8Max / (units < 0 ? -units : units))) {
		return false;
	}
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
		// The converted operand must lie inside the Decimal range whatever
		// the size of the factor: a factor below 1e9 leaves `quotient` at 0
		// and the whole product in `extra` (REV1A-002: `9E+18 'min' mod 7 's'`
		// returned 1.0 's' where the Python authority nulls the operand).
		if ((quotient > 0 && extra > kCqlScale8Max - quotient) ||
		    (quotient < 0 && extra < -kCqlScale8Max - quotient) ||
		    (quotient == 0 && (extra > kCqlScale8Max || extra < -kCqlScale8Max))) {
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
		UcumUnit unit1, unit2;
		Optional<double> factor = NullOpt<double>();
		if (ucum_pair(code1, code2, unit1, unit2)) {
			// CQL §Modulo / §TruncatedDivide: "If the operands are in different
			// UCUM units, they are converted to the divisor's unit"; different
			// dimensions are the specified null. The factor is the UCUM
			// table's exact ratio as a binary64 (Python `_ucum_factor_text`
			// reads the same double's shortest text).
			if (!(unit1.dim == unit2.dim)) return NullOpt<DividedPair>();
			auto ratio = ucum_ratio(unit1, unit2);
			if (!ratio.has_value()) return NullOpt<DividedPair>();
			factor = Optional<double>(ucum_scale(1.0, ratio.value()));
		} else {
			if (!units_compatible(code1, code2)) return NullOpt<DividedPair>();
		}
		// Offset temperatures convert affinely (to_base shifts by 32 / 273.15),
		// which a factor cannot carry; the Python twin (pint) refuses them.
		if (unit_is_affine(code1) || unit_is_affine(code2)) {
			return NullOpt<DividedPair>();
		}
		if (!factor.has_value()) {
			auto base1 = to_base(1.0, code1);
			factor = base1.has_value() ? from_base(base1.value(), code2) : NullOpt<double>();
		}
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
