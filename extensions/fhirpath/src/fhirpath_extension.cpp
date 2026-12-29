#define DUCKDB_EXTENSION_MAIN

#include "fhirpath_extension.hpp"
#include "duckdb_compat.hpp"
#include "evaluation_request.hpp"
#include "evaluation_request_setters.hpp"
#include "fhirpath/ast.hpp"
#include "fhirpath/arena_allocator.hpp"
#include "fhirpath/evaluator.hpp"
#include "fhirpath/expression_cache.hpp"
#include "fhirpath/parser.hpp"

#include <cmath>
#include <sstream>
#include <iomanip>

#include "duckdb.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/types/value.hpp"
#include "duckdb/common/types/vector.hpp"
#include "duckdb/common/vector_operations/unary_executor.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/execution/expression_executor.hpp"
#include "duckdb/execution/expression_executor_state.hpp"
#include "yyjson.hpp"

using namespace duckdb_yyjson; // NOLINT

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <stdexcept>
#include <utility>
#include <vector>

namespace duckdb {

static std::string FormatJsonRealSourceText(yyjson_val *val);

// Check if an AST is a simple dotted path (e.g., "birthDate", "name.given")
static bool IsSimplePath(const fhirpath::ASTNode &ast) {
	if (ast.type == fhirpath::NodeType::MemberAccess) {
		if (!ast.source) {
			return true; // Single field from root
		}
		return IsSimplePath(*ast.source);
	}
	return false;
}

static bool IsKnownFunctionName(const std::string &name) {
	static const std::set<std::string> known_functions = {
		"abs", "aggregate", "all", "allFalse", "allTrue", "anyFalse", "anyTrue", "as",
		"ceiling", "checkModifiers", "children", "coalesce", "combine", "comparable",
		"conformsTo", "contains", "convertsToBoolean", "convertsToDate", "convertsToDateTime",
		"convertsToDecimal", "convertsToInteger", "convertsToQuantity", "convertsToString",
		"convertsToTime", "count", "dayOf", "decode", "defineVariable", "descendants",
		"distinct", "elementDefinition", "empty", "empty_collection", "encode", "endsWith", "escape", "exclude",
		"exists", "exp", "first", "floor", "getReferenceKey", "getResourceKey", "getValue", "hasTemplateIdOf", "hasValue",
		"highBoundary", "hourOf", "htmlChecks", "htmlChecks2", "iif", "indexOf", "intersect",
		"is", "isDistinct", "join", "last", "length", "ln", "log", "lowBoundary", "lower",
		"matches", "matchesFull", "memberOf", "millisecondOf", "minuteOf", "monthOf", "not", "now",
		"ofType", "power", "precision", "repeat", "repeatAll", "replace", "replaceMatches", "resolve",
		"round", "secondOf", "select", "single", "skip", "sort", "split", "sqrt", "startsWith",
		"slice", "subsetOf", "substring", "supersetOf", "tail", "take", "timeOfDay", "timezoneOffsetOf",
		"toBoolean", "toChars", "toDate", "toDateTime", "toDecimal", "toInteger", "toQuantity",
		"toString", "toTime", "today", "trace", "trim", "truncate", "type", "unescape", "union",
		"upper", "where", "yearOf",
		"Address", "CodeableConcept", "Coding", "ContactPoint", "Extension", "HumanName",
		"Identifier", "Quantity", "create", "withExtension", "withProperty",
	};
	return known_functions.find(name) != known_functions.end();
}

static bool AstHasOnlyKnownFunctions(const fhirpath::ASTNode &ast) {
	if (ast.type == fhirpath::NodeType::FunctionCall && !IsKnownFunctionName(ast.name)) {
		return false;
	}
	if (ast.source && !AstHasOnlyKnownFunctions(*ast.source)) {
		return false;
	}
	for (const auto &child : ast.children) {
		if (child && !AstHasOnlyKnownFunctions(*child)) {
			return false;
		}
	}
	return true;
}

// Collect path segments from a simple path AST in order
static void CollectPathSegments(const fhirpath::ASTNode &ast, std::vector<std::string> &segments) {
	if (ast.source) {
		CollectPathSegments(*ast.source, segments);
	}
	if (ast.type == fhirpath::NodeType::MemberAccess) {
		segments.push_back(ast.name);
	}
}

struct FastPredicateTerm {
	std::vector<std::string> path_segments;
	std::string value;
};

struct FastPredicateClause {
	std::vector<FastPredicateTerm> terms;
};

struct FastSourceStep {
	std::vector<std::string> path_segments;
	std::vector<FastPredicateClause> clauses;
};

struct FastWhereExistsPattern {
	std::vector<FastSourceStep> source_steps;
	std::vector<FastPredicateClause> clauses;
};

struct FastTextPattern {
	std::vector<FastSourceStep> source_steps;
};

struct FastListPattern {
	std::vector<FastSourceStep> source_steps;
};

static bool ExtractStringEqualityTerm(const fhirpath::ASTNode &node, FastPredicateTerm &term) {
	if (node.type != fhirpath::NodeType::BinaryOp || node.op != "=" || node.children.size() != 2) {
		return false;
	}

	const fhirpath::ASTNode *path_node = nullptr;
	const fhirpath::ASTNode *literal_node = nullptr;
	for (int pass = 0; pass < 2; pass++) {
		const auto &left = *node.children[pass == 0 ? 0 : 1];
		const auto &right = *node.children[pass == 0 ? 1 : 0];
		if (IsSimplePath(left) && right.type == fhirpath::NodeType::StringLiteral) {
			path_node = &left;
			literal_node = &right;
			break;
		}
	}
	if (!path_node || !literal_node) {
		return false;
	}

	CollectPathSegments(*path_node, term.path_segments);
	term.value = fhirpath::node_value_get<std::string>(literal_node->value);
	return !term.path_segments.empty();
}

static bool ExtractPredicateDNF(const fhirpath::ASTNode &node, std::vector<FastPredicateClause> &clauses) {
	if (node.type == fhirpath::NodeType::BinaryOp && (node.op == "and" || node.op == "or") &&
	    node.children.size() == 2) {
		std::vector<FastPredicateClause> left;
		std::vector<FastPredicateClause> right;
		if (!ExtractPredicateDNF(*node.children[0], left) || !ExtractPredicateDNF(*node.children[1], right)) {
			return false;
		}
		if (node.op == "or") {
			clauses.insert(clauses.end(), left.begin(), left.end());
			clauses.insert(clauses.end(), right.begin(), right.end());
			return clauses.size() <= 64;
		}

		for (const auto &l_clause : left) {
			for (const auto &r_clause : right) {
				FastPredicateClause combined = l_clause;
				combined.terms.insert(combined.terms.end(), r_clause.terms.begin(), r_clause.terms.end());
				clauses.push_back(combined);
				if (clauses.size() > 64) {
					return false;
				}
			}
		}
		return true;
	}

	FastPredicateTerm term;
	if (!ExtractStringEqualityTerm(node, term)) {
		return false;
	}
	FastPredicateClause clause;
	clause.terms.push_back(term);
	clauses.push_back(clause);
	return true;
}

static bool ExtractSourceSteps(const fhirpath::ASTNode &node, std::vector<FastSourceStep> &steps) {
	if (IsSimplePath(node)) {
		FastSourceStep step;
		CollectPathSegments(node, step.path_segments);
		if (step.path_segments.empty()) {
			return false;
		}
		steps.push_back(step);
		return true;
	}

	if (node.type == fhirpath::NodeType::MemberAccess && node.source) {
		if (!ExtractSourceSteps(*node.source, steps)) {
			return false;
		}
		if (steps.empty() || !steps.back().clauses.empty()) {
			FastSourceStep step;
			step.path_segments.push_back(node.name);
			steps.push_back(step);
		} else {
			steps.back().path_segments.push_back(node.name);
		}
		return true;
	}

	if (node.type == fhirpath::NodeType::WhereCall && node.source && node.children.size() == 1) {
		if (!ExtractSourceSteps(*node.source, steps)) {
			return false;
		}
		FastSourceStep step;
		if (!ExtractPredicateDNF(*node.children[0], step.clauses) || step.clauses.empty()) {
			return false;
		}
		steps.push_back(step);
		return true;
	}

	return false;
}

static bool SourceStepsHaveFilter(const std::vector<FastSourceStep> &steps) {
	for (const auto &step : steps) {
		if (!step.clauses.empty()) {
			return true;
		}
	}
	return false;
}

static bool ExtractTextPattern(const fhirpath::ASTNode &ast, FastTextPattern &pattern) {
	if (!ExtractSourceSteps(ast, pattern.source_steps) || pattern.source_steps.empty()) {
		return false;
	}
	return SourceStepsHaveFilter(pattern.source_steps);
}

static bool ExtractListPattern(const fhirpath::ASTNode &ast, FastListPattern &pattern) {
	return ExtractSourceSteps(ast, pattern.source_steps) && !pattern.source_steps.empty();
}

static bool ExtractWhereExistsPattern(const fhirpath::ASTNode &ast, FastWhereExistsPattern &pattern) {
	if (ast.type != fhirpath::NodeType::ExistsCall || ast.children.size() != 0 || !ast.source ||
	    ast.source->type != fhirpath::NodeType::WhereCall || ast.source->children.size() != 1 ||
	    !ast.source->source) {
		return false;
	}

	if (!ExtractSourceSteps(*ast.source->source, pattern.source_steps) || pattern.source_steps.empty()) {
		return false;
	}
	return ExtractPredicateDNF(*ast.source->children[0], pattern.clauses) && !pattern.clauses.empty();
}

// Bind data: shared across all threads via FunctionData
struct FhirpathBindData : public FunctionData {
	std::shared_ptr<fhirpath::ExpressionCache> cache;
	std::shared_ptr<fhirpath::Parser> parser;

	// Phase 7: Constant expression optimization
	bool expression_is_constant = false;
	std::shared_ptr<fhirpath::ASTNode> precompiled_ast;
	bool is_simple_path = false;
	std::vector<std::string> path_segments;
	bool has_fast_where_exists_pattern = false;
	FastWhereExistsPattern fast_where_exists_pattern;
	bool has_fast_text_pattern = false;
	FastTextPattern fast_text_pattern;
	bool has_fast_list_pattern = false;
	FastListPattern fast_list_pattern;

	FhirpathBindData()
	    : cache(std::make_shared<fhirpath::ExpressionCache>(1024)),
	      parser(std::make_shared<fhirpath::Parser>()) {
	}

	unique_ptr<FunctionData> Copy() const override {
		auto copy = make_uniq<FhirpathBindData>();
		copy->cache = cache;
		copy->parser = parser;
		copy->expression_is_constant = expression_is_constant;
		copy->precompiled_ast = precompiled_ast;
		copy->is_simple_path = is_simple_path;
		copy->path_segments = path_segments;
		copy->has_fast_where_exists_pattern = has_fast_where_exists_pattern;
		copy->fast_where_exists_pattern = fast_where_exists_pattern;
		copy->has_fast_text_pattern = has_fast_text_pattern;
		copy->fast_text_pattern = fast_text_pattern;
		copy->has_fast_list_pattern = has_fast_list_pattern;
		copy->fast_list_pattern = fast_list_pattern;
		return std::move(copy);
	}
	bool Equals(const FunctionData &other) const override {
		return true;
	}
};

// Global shared state for FHIRPath (thread-safe: shared_ptr, cache is mutex-protected)
static std::shared_ptr<fhirpath::ExpressionCache> g_fhirpath_cache;
static std::shared_ptr<fhirpath::Parser> g_fhirpath_parser;

static void EnsureGlobalState() {
	static std::once_flag g_init_flag;
	std::call_once(g_init_flag, []() {
		g_fhirpath_cache = std::make_shared<fhirpath::ExpressionCache>(1024);
		g_fhirpath_parser = std::make_shared<fhirpath::Parser>();
	});
}

// Wrapper to access state — prefers bind data if available, falls back to global
struct FhirpathState {
	FhirpathBindData *bind_data;

	FhirpathState() : bind_data(nullptr) {}
	explicit FhirpathState(FhirpathBindData *bd) : bind_data(bd) {}

	std::shared_ptr<fhirpath::ExpressionCache> &cache() {
		return bind_data ? bind_data->cache : g_fhirpath_cache;
	}
	std::shared_ptr<fhirpath::Parser> &parser() {
		return bind_data ? bind_data->parser : g_fhirpath_parser;
	}
	bool expression_is_constant() const {
		return bind_data ? bind_data->expression_is_constant : false;
	}
	std::shared_ptr<fhirpath::ASTNode> &precompiled_ast() {
		static thread_local std::shared_ptr<fhirpath::ASTNode> null_ast;
		return bind_data ? bind_data->precompiled_ast : null_ast;
	}
	bool is_simple_path() const {
		return bind_data ? bind_data->is_simple_path : false;
	}
	const std::vector<std::string> &path_segments() const {
		static thread_local std::vector<std::string> empty;
		return bind_data ? bind_data->path_segments : empty;
	}
	bool has_fast_where_exists_pattern() const {
		return bind_data ? bind_data->has_fast_where_exists_pattern : false;
	}
	const FastWhereExistsPattern &fast_where_exists_pattern() const {
		static thread_local FastWhereExistsPattern empty;
		return bind_data ? bind_data->fast_where_exists_pattern : empty;
	}
	bool has_fast_text_pattern() const {
		return bind_data ? bind_data->has_fast_text_pattern : false;
	}
	const FastTextPattern &fast_text_pattern() const {
		static thread_local FastTextPattern empty;
		return bind_data ? bind_data->fast_text_pattern : empty;
	}
	bool has_fast_list_pattern() const {
		return bind_data ? bind_data->has_fast_list_pattern : false;
	}
	const FastListPattern &fast_list_pattern() const {
		static thread_local FastListPattern empty;
		return bind_data ? bind_data->fast_list_pattern : empty;
	}
};

// Helper to get FhirpathState from ExpressionState
static FhirpathState GetFhirpathState(ExpressionState &state) {
	EnsureGlobalState();
	auto &func_expr = state.expr.Cast<BoundFunctionExpression>();
	if (fhir4ds_compat::bind_info(func_expr)) {
		return FhirpathState(static_cast<FhirpathBindData *>(fhir4ds_compat::bind_info(func_expr)));
	}
	return FhirpathState();
}

#ifdef FHIR4DS_DUCKDB_V2
static unique_ptr<FunctionData> FhirpathBind(ClientContext &context,
                                             vector<unique_ptr<Expression>> &arguments) {
#else
static unique_ptr<FunctionData> FhirpathBind(ClientContext &context, ScalarFunction &bound_function,
                                             vector<unique_ptr<Expression>> &arguments) {
#endif
	auto data = make_uniq<FhirpathBindData>();

	// Phase 7: Detect constant expressions at bind time
	// Note: In loadable extension context, we check for constant string values
	// directly instead of using ExpressionExecutor::EvaluateScalar which can
	// crash due to missing internal state in the loadable extension context.
	if (arguments.size() >= 2 && arguments[1]->IsFoldable()) {
		try {
			// Try to get the constant value directly from the expression
			if (arguments[1]->GetExpressionType() == ExpressionType::VALUE_CONSTANT) {
				auto &const_expr = arguments[1]->Cast<BoundConstantExpression>();
				if (!fhir4ds_compat::const_value(const_expr).IsNull()) {
					auto expr_str = fhir4ds_compat::const_value(const_expr).GetValue<string>();
					auto ast = data->parser->parse(expr_str);
					if (ast) {
						data->precompiled_ast = ast;
						data->expression_is_constant = true;
						data->cache->put(expr_str, ast);

						if (IsSimplePath(*ast)) {
							data->is_simple_path = true;
							CollectPathSegments(*ast, data->path_segments);
						}
						if (ExtractWhereExistsPattern(*ast, data->fast_where_exists_pattern)) {
							data->has_fast_where_exists_pattern = true;
						}
						if (ExtractTextPattern(*ast, data->fast_text_pattern)) {
							data->has_fast_text_pattern = true;
						}
						if (ExtractListPattern(*ast, data->fast_list_pattern)) {
							data->has_fast_list_pattern = true;
						}
					}
				}
			}
		} catch (const std::bad_alloc&) {
			throw;
		} catch (const std::exception&) {
			// Parse or evaluation failure: leave as non-constant
		}
	}

	return std::move(data);
}

// Helper: get or compile an expression
static std::shared_ptr<fhirpath::ASTNode> GetOrCompile(FhirpathState &state, const std::string &expr_str) {
	// Phase 7: Use precompiled AST for constant expressions (lock-free)
	if (state.expression_is_constant() && state.precompiled_ast()) {
		return state.precompiled_ast();
	}
	auto cached = state.cache()->get(expr_str);
	if (cached) {
		return cached;
	}
	try {
		// Create a local Parser per call — Parser has mutable state (tokens_, pos_)
		// and is NOT thread-safe. Using a shared g_fhirpath_parser across threads
		// causes data races. A fresh Parser per parse() call is cheap.
		fhirpath::Parser local_parser;
		auto ast = local_parser.parse(expr_str);
		if (ast) {
			state.cache()->put(expr_str, ast);
		}
		return ast;
	} catch (const std::bad_alloc&) {
		throw;
	} catch (const std::exception&) {
		return nullptr;
	}
}

// Phase 7: Fast path for simple dotted path expressions (e.g., "birthDate", "id")
// Bypasses full evaluator — direct yyjson field lookup
// Returns <found, value> pair (C++11 compatible, no std::optional)
// Compute how many leading path segments to skip in the fast path.
// FHIRPath treats the first segment as a type qualifier when it matches the
// root resource's resourceType (e.g., "Observation.valueQuantity.value" against
// an Observation resource — "Observation" is not a field key, it's the type).
// Returns 0 when no prefix should be skipped (no allocation, pure pointer ops).
static size_t ComputeSegStart(yyjson_val *root, const std::vector<std::string> &segments) {
	if (segments.empty() || !root || !yyjson_is_obj(root)) {
		return 0;
	}
	yyjson_val *rt = yyjson_obj_get(root, "resourceType");
	if (rt && yyjson_is_str(rt)) {
		const char *resource_type = yyjson_get_str(rt);
		if (resource_type && segments[0] == resource_type) {
			return 1;
		}
	}
	return 0;
}

// W1 fix: seg_start computed from the already-parsed root pointer — zero allocation,
//         single JSON parse per call.
// W3 fix: return {false,""} when all segments are consumed by the prefix (single-
//         segment type-only paths like 'Patient') so callers fall through to the full
//         evaluator rather than serialising the whole root object.
static std::pair<bool, std::string> FastPathLookup(const char *json_data, idx_t json_len,
                                                   const std::vector<std::string> &segments) {
	yyjson_doc *doc = yyjson_read(json_data, json_len, 0);
	if (!doc) {
		return std::make_pair(false, std::string());
	}

	yyjson_val *current = yyjson_doc_get_root(doc);

	// Compute seg_start from the already-parsed root — no allocation needed.
	size_t seg_start = ComputeSegStart(current, segments);

	// Guard (W3): if the prefix skip consumed all segments, yield a miss so the
	// caller falls through to the full evaluator.
	if (seg_start >= segments.size()) {
		yyjson_doc_free(doc);
		return std::make_pair(false, std::string());
	}

	for (size_t seg_idx = seg_start; seg_idx < segments.size(); seg_idx++) {
		const auto &seg = segments[seg_idx];
		// FHIRPath auto-flattens arrays: descend into first element if current is an array.
		// QA-D01-001: null elements are dropped by the evaluator, so the fast path skips
		// them here as well (an array of `[null, {...}]` still descends into `{...}`).
		if (current && yyjson_is_arr(current)) {
			yyjson_val *first = nullptr;
			size_t arr_idx, arr_max;
			yyjson_val *elem;
			yyjson_arr_foreach(current, arr_idx, arr_max, elem) {
				if (!yyjson_is_null(elem)) {
					first = elem;
					break;
				}
			}
			current = first;
		}
		if (!current || !yyjson_is_obj(current)) {
			yyjson_doc_free(doc);
			return std::make_pair(false, std::string());
		}
		current = yyjson_obj_get(current, seg.c_str());
	}

	std::pair<bool, std::string> result(false, std::string());
	if (current) {
		if (yyjson_is_str(current)) {
			result = std::make_pair(true, std::string(yyjson_get_str(current)));
		} else if (yyjson_is_int(current)) {
			result = std::make_pair(true, std::to_string(yyjson_get_sint(current)));
		} else if (yyjson_is_real(current)) {
			// FP-12 EXPLORER / QA-D01-002 (v0.0.30): match the full evaluator's
			// shortest-round-trip fixed-point decimal formatting (expanding
			// non-subnormal scientific notation like 1e-10 -> 0.0000000001).
			std::string formatted = FormatJsonRealSourceText(current);
			if (!formatted.empty()) {
				result = std::make_pair(true, formatted);
			}
		} else if (yyjson_is_bool(current)) {
			result = std::make_pair(true, std::string(yyjson_get_bool(current) ? "true" : "false"));
		} else if (yyjson_is_arr(current)) {
			// QA-D01-001 (v0.0.29): JSON-null array elements are DROPPED by the
			// full evaluator (`AddFlattenedJsonValue`), so the fast path must
			// skip them too. Serializing `yyjson_arr_get_first()` unconditionally
			// made `fhirpath_text` answer the string "null" for
			// `{name:[{given:[null,"b"]}]}` while `fhirpath()`/`fhirpath_json()`
			// on the same expression answered ["b"], and fabricated a non-null
			// "null" where the collection is EMPTY (all-null array). Mirrors the
			// `yyjson_is_null(current)` guard on the scalar branch below.
			yyjson_val *first = nullptr;
			size_t idx, max;
			yyjson_val *elem;
			yyjson_arr_foreach(current, idx, max, elem) {
				if (!yyjson_is_null(elem)) {
					first = elem;
					break;
				}
			}
			if (first && yyjson_is_str(first)) {
				result = std::make_pair(true, std::string(yyjson_get_str(first)));
			} else if (first) {
				char *json = yyjson_val_write(first, 0, nullptr);
				if (json) {
					result = std::make_pair(true, std::string(json));
					free(json);
				}
			}
		} else if (yyjson_is_null(current)) {
			// JSON null: return miss (empty collection) so callers emit NULL
			// instead of serializing the literal string "null".
		} else {
			char *json = yyjson_val_write(current, 0, nullptr);
			if (json) {
				result = std::make_pair(true, std::string(json));
				free(json);
			}
		}
	}

	yyjson_doc_free(doc);
	return result;
}

static void AddFlattenedJsonValue(yyjson_val *value, std::vector<yyjson_val *> &out) {
	if (!value || yyjson_is_null(value)) {
		return;
	}
	if (yyjson_is_arr(value)) {
		size_t idx, max;
		yyjson_val *elem;
		yyjson_arr_foreach(value, idx, max, elem) {
			AddFlattenedJsonValue(elem, out);
		}
		return;
	}
	out.push_back(value);
}

static yyjson_val *FindChoiceChild(yyjson_val *obj, const std::string &field_name) {
	if (!obj || !yyjson_is_obj(obj) || field_name.empty()) {
		return nullptr;
	}
	// FHIR4-120: only the arms the MODEL declares may resolve through a base
	// name. `birthDate` is an ordinary Patient element (not the arm `Date` of a
	// choice `birth`) and `referenceRange` is an ordinary BackboneElement (not
	// the arm `Range` of `reference`); "base followed by an uppercase letter"
	// reads both of them as choice arms and can only ever be right by accident.
	const std::set<std::string> *arms = fhirpath::FhirChoiceArmsFor(field_name);
	if (!arms) {
		return nullptr;
	}
	for (const auto &arm : *arms) {
		std::string key = field_name + arm;
		yyjson_val *value = yyjson_obj_get(obj, key.c_str());
		if (value) {
			return value;
		}
	}
	return nullptr;
}

static void ResolveSegment(const std::vector<yyjson_val *> &input, const std::string &segment,
                           std::vector<yyjson_val *> &output, bool *shadow_possible = nullptr) {
	for (auto *node : input) {
		if (!node || yyjson_is_null(node)) {
			continue;
		}
		if (yyjson_is_arr(node)) {
			size_t idx, max;
			yyjson_val *elem;
			std::vector<yyjson_val *> elems;
			yyjson_arr_foreach(node, idx, max, elem) {
				elems.push_back(elem);
			}
			ResolveSegment(elems, segment, output, shadow_possible);
			continue;
		}
		if (!yyjson_is_obj(node)) {
			// FHIR object-model idiom over raw JSON: in the object model a
			// FHIR primitive (FHIR.code, FHIR.string, ...) is a wrapper whose
			// `.value` is the scalar; raw FHIR JSON flattens the primitive
			// to the scalar itself. `.value` on a scalar node resolves to
			// the node (identity) — inlined FHIRHelpers conversions navigate
			// `coding.code.value` on raw Coding JSON (CMS156 medication
			// strength matching produced empty results without this).
			// Mirrors the Python engine branch in
			// create_reduce_member_invocation and the evaluator branch in
			// Evaluator::evalMemberAccess.
			if (segment == "value") {
				output.push_back(node);
			} else if (shadow_possible != nullptr) {
				// Member access on a primitive other than the `.value`
				// idiom can only be resolved by the full evaluator via the
				// primitive `_field` shadow (v0.0.25 Domain 1 EXPLORER).
				*shadow_possible = true;
			}
			continue;
		}

		yyjson_val *child = yyjson_obj_get(node, segment.c_str());
		if (!child) {
			child = FindChoiceChild(node, segment);
		}
		if (shadow_possible != nullptr && (!child || yyjson_is_null(child))) {
			// FHIR4-117: the member's own value slot is absent (or JSON null)
			// but its split-representation `_field` companion carries the
			// element's id/extension. FHIR4-120: the element may be a declared
			// choice arm whose value slot is empty and whose `_arm` shadow is
			// the only thing present. Both are resolved by the full evaluator,
			// so they must not be reported here as "this member does not exist"
			// — that is how the fast path used to answer for them.
			bool carried_by_shadow = false;
			std::string shadow_name = "_" + segment;
			if (yyjson_obj_get(node, shadow_name.c_str())) {
				carried_by_shadow = true;
			} else {
				const std::set<std::string> *arms = fhirpath::FhirChoiceArmsFor(segment);
				if (arms) {
					for (const auto &arm : *arms) {
						std::string choice_key = segment + arm;
						if (yyjson_obj_get(node, choice_key.c_str()) ||
						    yyjson_obj_get(node, ("_" + choice_key).c_str())) {
							carried_by_shadow = true;
							break;
						}
					}
				}
			}
			if (carried_by_shadow) {
				*shadow_possible = true;
			}
		}
		AddFlattenedJsonValue(child, output);
	}
}

static std::vector<yyjson_val *> ResolveJsonPath(yyjson_val *root, const std::vector<yyjson_val *> &input,
                                                 const std::vector<std::string> &segments,
                                                 bool allow_resource_type_prefix,
                                                 bool *shadow_possible = nullptr) {
	std::vector<yyjson_val *> current = input;
	size_t seg_start = 0;
	if (allow_resource_type_prefix && root && !input.empty() && input.size() == 1 && input[0] == root) {
		seg_start = ComputeSegStart(root, segments);
	}
	for (size_t seg_idx = seg_start; seg_idx < segments.size(); seg_idx++) {
		std::vector<yyjson_val *> next;
		ResolveSegment(current, segments[seg_idx], next, shadow_possible);
		current.swap(next);
		if (current.empty()) {
			break;
		}
	}
	return current;
}

static bool JsonScalarEquals(yyjson_val *node, const std::string &expected) {
	if (!node || yyjson_is_null(node)) {
		return false;
	}
	if (yyjson_is_str(node)) {
		const char *s = yyjson_get_str(node);
		return s && expected == s;
	}
	return false;
}

static std::string PathCacheKey(const std::vector<std::string> &segments) {
	std::string key;
	for (const auto &segment : segments) {
		key += segment;
		key += '\x1f';
	}
	return key;
}

static bool FastTermMatches(yyjson_val *candidate, const FastPredicateTerm &term,
                            std::map<std::string, std::vector<yyjson_val *>> &path_cache) {
	auto key = PathCacheKey(term.path_segments);
	auto cached = path_cache.find(key);
	if (cached == path_cache.end()) {
		std::vector<yyjson_val *> start;
		start.push_back(candidate);
		cached = path_cache.insert(std::make_pair(
		    key, ResolveJsonPath(candidate, start, term.path_segments, false))).first;
	}
	const auto &values = cached->second;
	if (values.size() != 1) {
		return false;
	}
	return JsonScalarEquals(values[0], term.value);
}

static bool FastClauseMatches(yyjson_val *candidate, const FastPredicateClause &clause,
                              std::map<std::string, std::vector<yyjson_val *>> &path_cache) {
	for (const auto &term : clause.terms) {
		if (!FastTermMatches(candidate, term, path_cache)) {
			return false;
		}
	}
	return true;
}

static bool FastCandidateMatches(yyjson_val *candidate, const std::vector<FastPredicateClause> &clauses) {
	std::map<std::string, std::vector<yyjson_val *>> path_cache;
	for (const auto &clause : clauses) {
		if (FastClauseMatches(candidate, clause, path_cache)) {
			return true;
		}
	}
	return false;
}

static void ApplySourceStep(yyjson_val *root, const std::vector<yyjson_val *> &input,
                            const FastSourceStep &step, bool allow_resource_type_prefix,
                            std::vector<yyjson_val *> &output, bool *decline = nullptr) {
	// `decline` propagates ResolveJsonPath's primitive-shadow detection:
	// member access on a JSON scalar (or a member whose `_field` shadow
	// exists) can only be resolved by the full evaluator, which zips
	// primitive shadows and honors the `.value` object-model idiom.
	// Without this the raw-JSON fast paths definitively report
	// `birthDate.extension.url` / `name.given.extension` ABSENT for split
	// representations, diverging from the full evaluator and the Python
	// fallback (v0.0.25 Domain 1 EXPLORER).
	std::vector<yyjson_val *> navigated;
	if (step.path_segments.empty()) {
		navigated = input;
	} else {
		navigated = ResolveJsonPath(root, input, step.path_segments, allow_resource_type_prefix, decline);
	}

	if (step.clauses.empty()) {
		output.swap(navigated);
		return;
	}

	for (auto *candidate : navigated) {
		if (FastCandidateMatches(candidate, step.clauses)) {
			output.push_back(candidate);
		}
	}
}

static bool TryEvaluateWhereExistsFast(const char *json_data, idx_t json_len,
                                       const FastWhereExistsPattern &pattern, bool &result) {
	yyjson_doc *doc = yyjson_read(json_data, json_len, 0);
	if (!doc) {
		return false;
	}

	yyjson_val *root = yyjson_doc_get_root(doc);
	std::vector<yyjson_val *> start;
	start.push_back(root);
	std::vector<yyjson_val *> candidates = start;
	bool allow_resource_type_prefix = true;
	bool fast_declined = false;
	for (const auto &step : pattern.source_steps) {
		std::vector<yyjson_val *> next;
		ApplySourceStep(root, candidates, step, allow_resource_type_prefix, next, &fast_declined);
		if (fast_declined) {
			break;
		}
		candidates.swap(next);
		allow_resource_type_prefix = false;
		if (candidates.empty()) {
			break;
		}
	}

	if (fast_declined) {
		yyjson_doc_free(doc);
		return false;
	}

	result = false;
	for (auto *candidate : candidates) {
		if (FastCandidateMatches(candidate, pattern.clauses)) {
			result = true;
			yyjson_doc_free(doc);
			return true;
		}
	}

	yyjson_doc_free(doc);
	return true;
}

static bool JsonValueToOwnedString(yyjson_val *value, std::string &result) {
	if (!value || yyjson_is_null(value)) {
		return false;
	}
	if (yyjson_is_str(value)) {
		const char *s = yyjson_get_str(value);
		if (!s) {
			return false;
		}
		result = s;
		return true;
	}
	if (yyjson_is_int(value)) {
		result = std::to_string(yyjson_get_sint(value));
		return true;
	}
	if (yyjson_is_real(value)) {
		// FP-12 EXPLORER / QA-D01-002 (v0.0.30): match the full evaluator's
		// shortest-round-trip fixed-point decimal formatting.
		std::string formatted = FormatJsonRealSourceText(value);
		if (formatted.empty()) {
			return false;
		}
		result = formatted;
		return true;
	}
	if (yyjson_is_bool(value)) {
		result = yyjson_get_bool(value) ? "true" : "false";
		return true;
	}

	char *json = yyjson_val_write(value, 0, nullptr);
	if (!json) {
		return false;
	}
	result = json;
	free(json);
	return true;
}

static bool TryEvaluateTextFast(const char *json_data, idx_t json_len,
                                const FastTextPattern &pattern, std::string &result, bool &found) {
	found = false;
	yyjson_doc *doc = yyjson_read(json_data, json_len, 0);
	if (!doc) {
		return true;
	}

	yyjson_val *root = yyjson_doc_get_root(doc);
	std::vector<yyjson_val *> start;
	start.push_back(root);
	std::vector<yyjson_val *> candidates = start;
	bool allow_resource_type_prefix = true;
	bool fast_declined = false;
	for (const auto &step : pattern.source_steps) {
		std::vector<yyjson_val *> next;
		ApplySourceStep(root, candidates, step, allow_resource_type_prefix, next, &fast_declined);
		if (fast_declined) {
			break;
		}
		candidates.swap(next);
		allow_resource_type_prefix = false;
		if (candidates.empty()) {
			break;
		}
	}

	if (fast_declined) {
		yyjson_doc_free(doc);
		return false;
	}

	if (candidates.empty()) {
		yyjson_doc_free(doc);
		return true;
	}

	found = JsonValueToOwnedString(candidates[0], result);
	yyjson_doc_free(doc);
	return true;
}

static bool TryEvaluateListFast(const char *json_data, idx_t json_len,
                                const FastListPattern &pattern, std::vector<std::string> &results) {
	yyjson_doc *doc = yyjson_read(json_data, json_len, 0);
	if (!doc) {
		return true;
	}

	yyjson_val *root = yyjson_doc_get_root(doc);
	std::vector<yyjson_val *> start;
	start.push_back(root);
	std::vector<yyjson_val *> candidates = start;
	bool allow_resource_type_prefix = true;
	bool fast_declined = false;
	for (const auto &step : pattern.source_steps) {
		std::vector<yyjson_val *> next;
		ApplySourceStep(root, candidates, step, allow_resource_type_prefix, next, &fast_declined);
		if (fast_declined) {
			break;
		}
		candidates.swap(next);
		allow_resource_type_prefix = false;
		if (candidates.empty()) {
			break;
		}
	}

	if (fast_declined) {
		yyjson_doc_free(doc);
		return false;
	}

	for (auto *candidate : candidates) {
		std::string value;
		if (JsonValueToOwnedString(candidate, value)) {
			results.push_back(value);
		}
	}
	yyjson_doc_free(doc);
	return true;
}

// QA-D01-002 (v0.0.30): expand shortest-round-trip scientific notation from
// yyjson_val_write (e.g. "1e-10" -> "0.0000000001", "1e20" ->
// "100000000000000000000.0") so non-subnormal JSON reals render as plain
// fixed-point decimals matching Python `format(Decimal(str(v)), "f")`.
static std::string ExpandRealScientificToFixed(const std::string &sci) {
	size_t epos = sci.find_first_of("eE");
	if (epos == std::string::npos) {
		return sci;
	}
	std::string mantissa = sci.substr(0, epos);
	std::string expstr = sci.substr(epos + 1);
	bool neg_value = false;
	if (!mantissa.empty() && (mantissa[0] == '-' || mantissa[0] == '+')) {
		neg_value = (mantissa[0] == '-');
		mantissa.erase(0, 1);
	}
	bool neg_exp = false;
	if (!expstr.empty() && (expstr[0] == '-' || expstr[0] == '+')) {
		neg_exp = (expstr[0] == '-');
		expstr.erase(0, 1);
	}
	if (expstr.empty()) {
		return sci;
	}
	long long exp10 = 0;
	for (size_t idx = 0; idx < expstr.size(); idx++) {
		unsigned char ch = static_cast<unsigned char>(expstr[idx]);
		if (!std::isdigit(ch)) {
			return sci;
		}
		exp10 = exp10 * 10 + (ch - '0');
		if (exp10 > 350LL) {
			return sci;
		}
	}
	if (neg_exp) {
		exp10 = -exp10;
	}
	std::string digits;
	size_t int_len = 0;
	bool seen_dot = false;
	for (size_t idx = 0; idx < mantissa.size(); idx++) {
		char ch = mantissa[idx];
		if (ch == '.') {
			if (seen_dot) {
				return sci;
			}
			seen_dot = true;
		} else if (std::isdigit(static_cast<unsigned char>(ch))) {
			digits.push_back(ch);
			if (!seen_dot) {
				int_len++;
			}
		} else {
			return sci;
		}
	}
	if (digits.empty()) {
		return sci;
	}
	long long point = static_cast<long long>(int_len) + exp10;
	std::string out;
	if (point <= 0) {
		out = "0." + std::string(static_cast<size_t>(-point), '0') + digits;
	} else if (point >= static_cast<long long>(digits.size())) {
		out = digits + std::string(static_cast<size_t>(point - static_cast<long long>(digits.size())), '0') + ".0";
	} else {
		out = digits.substr(0, static_cast<size_t>(point)) + "." + digits.substr(static_cast<size_t>(point));
	}
	return neg_value ? ("-" + out) : out;
}

static std::string FormatJsonRealSourceText(yyjson_val *val) {
	if (!val || !yyjson_is_real(val)) {
		return "";
	}
	double d = yyjson_get_real(val);
	if (std::isnan(d) || std::isinf(d)) {
		return "";
	}
	char *json = yyjson_val_write(val, 0, nullptr);
	if (!json) {
		return "";
	}
	std::string text(json);
	free(json);
	// Subnormals (< 1e-300, non-zero) stay in shortest-round-trip scientific
	// form per FP-11 EXPLORER; all normal JSON reals expand to plain fixed
	// decimal text matching Python fallback.
	if (d != 0.0 && std::fabs(d) >= 1e-300 &&
	    (text.find('e') != std::string::npos || text.find('E') != std::string::npos)) {
		text = ExpandRealScientificToFixed(text);
	}
	if (text.find('.') == std::string::npos &&
	    text.find('e') == std::string::npos &&
	    text.find('E') == std::string::npos) {
		text += ".0";
	}
	return text;
}

// Helper: evaluate FHIRPath and return the collection
// Phase 7: Accepts optional arena allocator for per-batch allocation reuse
static fhirpath::FPCollection EvaluateFhirpath(FhirpathState &state, const char *json_data, idx_t json_len,
                                                const std::string &expr_str,
                                                fhirpath::ArenaAllocator *arena = nullptr) {
	if (expr_str.empty()) {
		// Row resilience: empty expression yields an empty collection, matching the
		// Python fallback wrapper contract (warn-and-empty), not a query-killing throw.
		return {};
	}
	auto ast = GetOrCompile(state, expr_str);
	if (!ast) {
		return {};
	}

	yyjson_doc *doc = yyjson_read(json_data, json_len, 0);
	if (!doc) {
		return {};
	}

	fhirpath::Evaluator evaluator;
	if (arena) {
		evaluator.setArena(arena);
	}
	// FHIR4-58: hand the evaluator the JSON text it is about to evaluate so the
	// boundary helpers can recover a number's AUTHORED spelling (yyjson keeps
	// only the parsed double, and `9.5e2` / `950.0` differ in precision).
	evaluator.setAuthoredSource(json_data, json_len);
	fhirpath::FPCollection results;
	try {
		results = evaluator.evaluate(*ast, doc, yyjson_doc_get_root(doc));
	} catch (const fhirpath::FHIRPathSpecError&) {
		// Resilience: per user mandate, row-level spec violations return empty, not crash.
		yyjson_doc_free(doc);
		return {};
	} catch (const std::bad_alloc&) {
		yyjson_doc_free(doc);
		throw;
	} catch (const std::exception&) {
		yyjson_doc_free(doc);
		return {};
	}

	// We need to convert JSON-backed values to owned strings before freeing doc
	fhirpath::FPCollection owned_results;
	for (auto &val : results) {
		if (val.type == fhirpath::FPValue::Type::JsonVal && val.json_val) {
			// Convert to owned representation
			if (yyjson_is_str(val.json_val)) {
				owned_results.push_back(fhirpath::FPValue::FromString(yyjson_get_str(val.json_val)));
			} else if (yyjson_is_int(val.json_val)) {
				owned_results.push_back(fhirpath::FPValue::FromInteger(yyjson_get_sint(val.json_val)));
			} else if (yyjson_is_real(val.json_val)) {
				// QA-D01-002 (v0.0.30): preserve shortest-round-trip fixed-point
				// decimal text on owned Decimal values so fhirpath_json,
				// fhirpath, and fhirpath_text emit clean decimals (e.g. 0.1,
				// 0.3, 0.000001) instead of %.17g binary64 noise.
				auto dec = fhirpath::FPValue::FromDecimal(yyjson_get_real(val.json_val));
				dec.source_text = FormatJsonRealSourceText(val.json_val);
				owned_results.push_back(std::move(dec));
			} else if (yyjson_is_bool(val.json_val)) {
				owned_results.push_back(fhirpath::FPValue::FromBoolean(yyjson_get_bool(val.json_val)));
			} else if (yyjson_is_null(val.json_val)) {
				owned_results.push_back(fhirpath::FPValue::FromNull());
			} else {
				// Objects/arrays: serialize to JSON string
				char *json = yyjson_val_write(val.json_val, 0, nullptr);
				if (json) {
					auto owned_json = fhirpath::FPValue::FromString(json);
					owned_json.fhir_type = "__json__";
					owned_results.push_back(owned_json);
					free(json);
				}
			}
		} else {
			owned_results.push_back(val);
		}
	}

	yyjson_doc_free(doc);
	return owned_results;
}

// --- UDF Implementations ---

// fhirpath(resource JSON, expression VARCHAR) → VARCHAR[]
static void FhirpathFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	fhirpath::Evaluator str_helper;

	// Collect offsets first, push all values, then write list_entries
	// to avoid stale pointer after ListVector::PushBack reallocation
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_valid(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			row_offsets[i] = 0;
			row_counts[i] = 0;
			continue;
		}

		row_valid[i] = true;
		std::vector<std::string> fast_list;
		bool fast_list_evaluated = false;
		if (func_state.has_fast_list_pattern()) {
			fast_list_evaluated = TryEvaluateListFast(resources[r_idx].GetData(), resources[r_idx].GetSize(),
			                                          func_state.fast_list_pattern(), fast_list);
		} else if (!func_state.expression_is_constant()) {
			auto ast = GetOrCompile(func_state, expressions[e_idx].GetString());
			FastListPattern pattern;
			if (ast && ExtractListPattern(*ast, pattern)) {
				fast_list_evaluated = TryEvaluateListFast(resources[r_idx].GetData(), resources[r_idx].GetSize(),
				                                          pattern, fast_list);
			}
		}
		if (fast_list_evaluated) {
			row_offsets[i] = total_size;
			row_counts[i] = static_cast<idx_t>(fast_list.size());
			for (const auto &value : fast_list) {
				ListVector::PushBack(result, Value(value));
			}
			total_size += fast_list.size();
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		row_offsets[i] = total_size;
		row_counts[i] = static_cast<idx_t>(fp_results.size());
		for (const auto &val : fp_results) {
			auto str = str_helper.toString(val);
			ListVector::PushBack(result, Value(str));
		}
		total_size += fp_results.size();
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
		if (!row_valid[i]) {
			fhir4ds_compat::validity(result).SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

// fhirpath_text(resource JSON, expression VARCHAR) → VARCHAR
static void FhirpathTextFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	// Phase 7: Per-batch arena allocator for temporary strings
	fhirpath::ArenaAllocator arena;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		// Phase 7: Simple path fast path — bypass full evaluator.
		// FastPathLookup handles resourceType prefix-skip and W3 guard internally.
		if (func_state.is_simple_path() && !func_state.path_segments().empty()) {
			auto fast_result = FastPathLookup(resources[r_idx].GetData(), resources[r_idx].GetSize(),
			                                  func_state.path_segments());
			if (fast_result.first) {
				result_data[i] = StringVector::AddString(result, fast_result.second);
				continue;
			}
			// Fall through to full evaluator (handles choice types, arrays, etc.)
		}

		std::string fast_text;
		bool fast_text_evaluated = false;
		bool fast_text_found = false;
		if (func_state.has_fast_text_pattern()) {
			fast_text_evaluated = TryEvaluateTextFast(resources[r_idx].GetData(), resources[r_idx].GetSize(),
			                                          func_state.fast_text_pattern(), fast_text, fast_text_found);
		} else if (!func_state.expression_is_constant()) {
			auto ast = GetOrCompile(func_state, expressions[e_idx].GetString());
			FastTextPattern pattern;
			if (ast && ExtractTextPattern(*ast, pattern)) {
				fast_text_evaluated = TryEvaluateTextFast(resources[r_idx].GetData(), resources[r_idx].GetSize(),
				                                          pattern, fast_text, fast_text_found);
			}
		}
		if (fast_text_evaluated) {
			if (fast_text_found) {
				result_data[i] = StringVector::AddString(result, fast_text);
			} else {
				result_mask.SetInvalid(i);
			}
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString(), &arena);

		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
		} else {
			auto str = str_helper.toString(fp_results[0]);
			result_data[i] = StringVector::AddString(result, str);
		}
	}
}

// fhirpath_number(resource JSON, expression VARCHAR) → DOUBLE
static void FhirpathNumberFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<double>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		// Phase 7: Simple path fast path for numeric extraction.
		// Use the flattened resolver so repeating intermediate arrays still
		// participate in singleton enforcement before a scalar is emitted.
		if (func_state.is_simple_path() && !func_state.path_segments().empty()) {
			yyjson_doc *doc = yyjson_read(resources[r_idx].GetData(), resources[r_idx].GetSize(), 0);
			if (doc) {
				yyjson_val *root = yyjson_doc_get_root(doc);
				const auto &segments = func_state.path_segments();
				size_t seg_start = ComputeSegStart(root, segments);

				// W3: all segments consumed by prefix — fall through
				if (seg_start >= segments.size()) {
					yyjson_doc_free(doc);
					// fall through to full evaluator below
				} else {
					std::vector<yyjson_val *> start;
					start.push_back(root);
					bool shadow_possible = false;
					auto values = ResolveJsonPath(root, start, segments, true, &shadow_possible);
					if (shadow_possible) {
						// Split-representation (`_field`) shadows can only be
						// resolved by the full evaluator — decline the fast
						// path (v0.0.25 Domain 1 EXPLORER).
						yyjson_doc_free(doc);
						// fall through to full evaluator below
					} else {
					// Extract value BEFORE freeing the document to avoid use-after-free.
					// Copy the numeric value into a local while the yyjson doc is still alive.
					yyjson_val *value = values.size() == 1 ? values[0] : nullptr;
					bool is_int = value && yyjson_is_int(value);
					bool is_real = value && yyjson_is_real(value);
					double extracted = 0.0;
					if (is_int) {
						extracted = static_cast<double>(yyjson_get_sint(value));
					} else if (is_real) {
						extracted = yyjson_get_real(value);
					}
					yyjson_doc_free(doc);
					if (is_int || is_real) {
						result_data[i] = extracted;
						continue;
					}
					if (values.size() == 1 && value) {
						// Non-numeric type (e.g. string "42"): fall through to full
						// evaluator which applies a type gate — returns NULL for non-numeric.
					} else if (values.empty()) {
						// Path not found in this resource: NULL
						result_mask.SetInvalid(i);
						continue;
					}
					// Multiple values: let the full evaluator apply scalar singleton
					// enforcement consistently with the Python fallback.
					}
				}
			}
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
		} else if (fp_results.size() > 1) {
			// FHIRPath Singleton Enforcement: when a singleton is expected
			// (numeric context), multi-item collections must return NULL,
			// not silently take the first element.
			result_mask.SetInvalid(i);
		} else {
			// Type gate: only convert genuinely numeric types (Integer, Decimal,
			// Quantity, or JSON int/real). Return NULL for strings, booleans,
			// nulls, and other non-numeric types to match the Python fallback
			// behavior and prevent silent data corruption.
			auto &val = fp_results[0];
			bool is_numeric = false;
			if (val.type == fhirpath::FPValue::Type::Integer ||
			    val.type == fhirpath::FPValue::Type::Decimal ||
			    val.type == fhirpath::FPValue::Type::Quantity) {
				is_numeric = true;
			} else if (val.type == fhirpath::FPValue::Type::JsonVal && val.json_val) {
				is_numeric = yyjson_is_int(val.json_val) || yyjson_is_real(val.json_val) ||
				             yyjson_is_num(val.json_val);
			}
			if (is_numeric) {
				result_data[i] = str_helper.toNumber(val);
			} else {
				result_mask.SetInvalid(i);
			}
		}
	}
}

// Forward declaration for FhirpathDateFunction (QA-D01-004).
static bool IsDateTimeText(const std::string &value);

// fhirpath_date(resource JSON, expression VARCHAR) → VARCHAR
static void FhirpathDateFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
		} else {
			std::string date_str = str_helper.toString(fp_results[0]);
			// QA-D01-004 (v0.0.30): accept YYYY (4), YYYY-MM (7), YYYY-MM-DD (10),
			// or a valid DateTime with 'T' at index 10 (>10, take YYYY-MM-DD).
			// Reject year 0000, non-'T' trailing garbage, and invalid 'T' tails
			// to match the Python fallback (_normalize_fhir_date_string).
			bool valid_date = false;
			if (date_str.size() == 4) {
				valid_date = std::all_of(date_str.begin(), date_str.end(),
				                         [](unsigned char c) { return std::isdigit(c); }) &&
				             std::atoi(date_str.c_str()) >= 1;
			} else if (date_str.size() == 7) {
				valid_date = std::isdigit((unsigned char)date_str[0]) &&
				             std::isdigit((unsigned char)date_str[1]) &&
				             std::isdigit((unsigned char)date_str[2]) &&
				             std::isdigit((unsigned char)date_str[3]) &&
				             date_str[4] == '-' &&
				             std::isdigit((unsigned char)date_str[5]) &&
				             std::isdigit((unsigned char)date_str[6]);
				if (valid_date) {
					int year = std::atoi(date_str.substr(0, 4).c_str());
					int month = std::atoi(date_str.substr(5, 2).c_str());
					valid_date = (year >= 1 && month >= 1 && month <= 12);
				}
			} else if (date_str.size() == 10) {
				valid_date = std::isdigit((unsigned char)date_str[0]) &&
				             std::isdigit((unsigned char)date_str[1]) &&
				             std::isdigit((unsigned char)date_str[2]) &&
				             std::isdigit((unsigned char)date_str[3]) &&
				             date_str[4] == '-' &&
				             std::isdigit((unsigned char)date_str[5]) &&
				             std::isdigit((unsigned char)date_str[6]) &&
				             date_str[7] == '-' &&
				             std::isdigit((unsigned char)date_str[8]) &&
				             std::isdigit((unsigned char)date_str[9]);
				if (valid_date) {
					int year = std::atoi(date_str.substr(0, 4).c_str());
					int month = std::atoi(date_str.substr(5, 2).c_str());
					int day = std::atoi(date_str.substr(8, 2).c_str());
					static const int dim[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
					int max_day = (month >= 1 && month <= 12) ? dim[month] : 0;
					if (month == 2 && (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0))) {
						max_day = 29;
					}
					valid_date = (year >= 1 && month >= 1 && month <= 12 && day >= 1 && day <= max_day);
				}
			} else if (date_str.size() > 10 && date_str[10] == 'T') {
				valid_date = IsDateTimeText(date_str);
				if (valid_date) {
					date_str = date_str.substr(0, 10);
				}
			}
			if (valid_date) {
				result_data[i] = StringVector::AddString(result, date_str);
			} else {
				result_mask.SetInvalid(i);
			}
		}
	}
}

// fhirpath_bool(resource JSON, expression VARCHAR) → BOOLEAN
static void FhirpathBoolFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		bool fast_bool = false;
		bool fast_evaluated = false;
		if (func_state.has_fast_where_exists_pattern()) {
			fast_evaluated = TryEvaluateWhereExistsFast(resources[r_idx].GetData(), resources[r_idx].GetSize(),
			                                            func_state.fast_where_exists_pattern(), fast_bool);
		} else if (!func_state.expression_is_constant()) {
			auto ast = GetOrCompile(func_state, expressions[e_idx].GetString());
			FastWhereExistsPattern pattern;
			if (ast && ExtractWhereExistsPattern(*ast, pattern)) {
				fast_evaluated = TryEvaluateWhereExistsFast(resources[r_idx].GetData(), resources[r_idx].GetSize(),
				                                            pattern, fast_bool);
			}
		}
		if (fast_evaluated) {
			result_data[i] = fast_bool;
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
		} else {
			auto &val = fp_results[0];
			// Python-parity convenience coercion (fhirpath_bool_udf): numeric
			// 0/1 map to false/true on this DuckDB BOOLEAN surface; any other
			// numeric stays NULL. Applies to both typed and JSON-backed
			// numbers.
			if (val.type == fhirpath::FPValue::Type::Integer) {
				if (val.int_val == 0) { result_data[i] = false; continue; }
				if (val.int_val == 1) { result_data[i] = true; continue; }
				result_mask.SetInvalid(i);
				continue;
			}
			if (val.type == fhirpath::FPValue::Type::Decimal) {
				if (val.decimal_val == 0.0) { result_data[i] = false; continue; }
				if (val.decimal_val == 1.0) { result_data[i] = true; continue; }
				result_mask.SetInvalid(i);
				continue;
			}
			if (val.type == fhirpath::FPValue::Type::JsonVal && val.json_val &&
			    !yyjson_is_str(val.json_val) && !yyjson_is_bool(val.json_val)) {
				if (yyjson_is_num(val.json_val)) {
					double num = yyjson_get_num(val.json_val);
					if (num == 0.0) { result_data[i] = false; continue; }
					if (num == 1.0) { result_data[i] = true; continue; }
				}
				result_mask.SetInvalid(i);
				continue;
			}
			// Validate string values: only "true"/"false" are valid boolean strings.
			// Other strings (e.g., "yes", "1") are not booleans per FHIRPath spec.
			bool valid_bool = true;
			if (val.type == fhirpath::FPValue::Type::String) {
				std::string lower;
				for (auto c : val.string_val) lower += std::tolower(static_cast<unsigned char>(c));
				if (lower != "true" && lower != "false") {
					valid_bool = false;
				}
			} else if (val.type == fhirpath::FPValue::Type::JsonVal && val.json_val) {
				if (yyjson_is_str(val.json_val)) {
					size_t str_len;
					const char *s = yyjson_get_str(val.json_val);
					std::string lower;
					for (size_t k = 0; s[k]; k++) lower += std::tolower(static_cast<unsigned char>(s[k]));
					if (lower != "true" && lower != "false") {
						valid_bool = false;
					}
				}
			}
			if (valid_bool) {
				try {
					result_data[i] = str_helper.toBoolean(fp_results[0]);
				} catch (const std::exception&) {
					result_mask.SetInvalid(i);
				}
			} else {
				result_mask.SetInvalid(i);
			}
		}
	}
}

// fhirpath_json(resource JSON, expression VARCHAR) → VARCHAR (JSON string)
static void FhirpathJsonFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		// Return NULL for empty results, consistent with other UDFs and Python fallback
		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
			continue;
		}

		// Return as JSON array with native types preserved (numbers, booleans, objects)
		std::string json_str = "[";
		for (size_t j = 0; j < fp_results.size(); j++) {
			if (j > 0) {
				json_str += ",";
			}
			auto &val = fp_results[j];
			if (val.type == fhirpath::FPValue::Type::Integer) {
				char buf[32];
				snprintf(buf, sizeof(buf), "%lld", (long long)val.int_val);
				json_str += buf;
			} else if (val.type == fhirpath::FPValue::Type::Decimal) {
				char buf[64];
				// Use source_text if available to preserve precision
				if (!val.source_text.empty()) {
					json_str += val.source_text;
				} else {
					snprintf(buf, sizeof(buf), "%.17g", val.decimal_val);
					std::string num(buf);
					if (num.find('.') == std::string::npos &&
					    num.find('e') == std::string::npos &&
					    num.find('E') == std::string::npos) {
						num += ".0";
					}
					json_str += num;
				}
			} else if (val.type == fhirpath::FPValue::Type::Boolean) {
				json_str += val.bool_val ? "true" : "false";
			} else if (val.type == fhirpath::FPValue::Type::Quantity) {
					// Serialize as JSON object {"value": X, "unit": "Y"}
					json_str += "{\"value\":";
					char buf[64];
					// FP-18 SKEPTIC (2026-06-30): Python's fhirpath_json
					// _to_native for FP_Quantity converts integer-valued
					// floats to int via `int(value)` before serialization.
					// For integer-valued quantity_value within int64 range,
					// render as integer text to match. For non-integer
					// values, use %.15g then post-process to match Python's
					// orjson.dumps() thresholds (decimal for
					// 1e-5 <= |v| < 1e16, scientific otherwise; e-N format).
					double int_part_check;
					bool q_is_integer = (std::modf(val.quantity_value, &int_part_check) == 0.0) &&
					                    !std::isnan(val.quantity_value) &&
					                    std::isinf(val.quantity_value) == false &&
					                    std::fabs(val.quantity_value) < 9.2e18;
					std::string num_str;
					if (q_is_integer) {
						snprintf(buf, sizeof(buf), "%.0f", val.quantity_value);
						num_str = buf;
					} else {
						snprintf(buf, sizeof(buf), "%.15g", val.quantity_value);
						num_str = buf;
						// orjson renders scientific notation as "e-N"
						// (single-digit exponent, no leading zero) while
						// %.15g renders as "e-0N". Normalize.
						if (num_str.find('e') != std::string::npos ||
						    num_str.find('E') != std::string::npos) {
							size_t e_pos = num_str.find_first_of("eE");
							if (e_pos != std::string::npos && e_pos + 2 < num_str.size() &&
							    (num_str[e_pos + 1] == '+' || num_str[e_pos + 1] == '-') &&
							    num_str[e_pos + 2] == '0') {
								if (e_pos + 3 < num_str.size()) {
									num_str.erase(e_pos + 2, 1);
								}
							}
							if (num_str[e_pos] == 'E') num_str[e_pos] = 'e';
						}
						// orjson uses decimal notation for
						// 1e-5 <= |value| < 1e16, scientific otherwise.
						if ((num_str.find('e') != std::string::npos) &&
						    val.quantity_value != 0.0 &&
						    std::fabs(val.quantity_value) >= 1e-5 &&
						    std::fabs(val.quantity_value) < 1e16) {
							std::ostringstream fixed;
							fixed << std::fixed << std::setprecision(15) << val.quantity_value;
							std::string fixed_str = fixed.str();
							auto dot = fixed_str.find('.');
							if (dot != std::string::npos) {
								while (fixed_str.size() > dot + 2 &&
								       fixed_str.back() == '0') {
									fixed_str.pop_back();
								}
								if (fixed_str.back() == '.') {
									fixed_str.pop_back();
								}
							}
							num_str = fixed_str;
						}
					}
					json_str += num_str;
					json_str += ",\"unit\":\"";
					for (unsigned char c : val.quantity_unit) {
						switch (c) {
						case '"':  json_str += "\\\""; break;
						case '\\': json_str += "\\\\"; break;
						case '\b': json_str += "\\b"; break;
						case '\f': json_str += "\\f"; break;
						case '\n': json_str += "\\n"; break;
						case '\r': json_str += "\\r"; break;
						case '\t': json_str += "\\t"; break;
						default:
							if (c < 0x20) {
								char esc[8];
								snprintf(esc, sizeof(esc), "\\u%04x", c);
								json_str += esc;
							} else {
								json_str += static_cast<char>(c);
							}
						}
					}
					json_str += "\"}";
			} else if (val.type == fhirpath::FPValue::Type::Null) {
				json_str += "null";
			} else if (val.type == fhirpath::FPValue::Type::JsonVal && val.json_val) {
				// Serialize yyjson value directly (preserves native JSON types)
				auto *written = yyjson_val_write(val.json_val, 0, nullptr);
				if (written) {
					json_str += written;
					free(written);
				} else {
					json_str += "null";
				}
			} else {
				// String, Date, DateTime, Time
				auto s = str_helper.toString(val);
				if (val.type == fhirpath::FPValue::Type::String && val.fhir_type == "__json__") {
					json_str += s;
				} else {
					// String-typed values remain JSON strings even when their text
					// begins with a JSON structural character such as '[' or '{'.
					json_str += "\"";
					for (unsigned char c : s) {
						switch (c) {
						case '"':  json_str += "\\\""; break;
						case '\\': json_str += "\\\\"; break;
						case '\b': json_str += "\\b"; break;
						case '\f': json_str += "\\f"; break;
						case '\n': json_str += "\\n"; break;
						case '\r': json_str += "\\r"; break;
						case '\t': json_str += "\\t"; break;
						default:
							if (c < 0x20) {
								char buf[8];
								snprintf(buf, sizeof(buf), "\\u%04x", c);
								json_str += buf;
							} else {
								json_str += static_cast<char>(c);
							}
							break;
						}
					}
					json_str += "\"";
				}
			}
		}
		json_str += "]";
		result_data[i] = StringVector::AddString(result, json_str);
	}
}

// fhirpath_timestamp(resource JSON, expression VARCHAR) → VARCHAR
static bool IsValidTimezoneOffset(const std::string &value, size_t pos) {
	if (pos >= value.size()) {
		return false;
	}
	if (value[pos] == 'Z') {
		return pos + 1 == value.size();
	}
	if (value[pos] == '+' || value[pos] == '-') {
		if (pos + 6 != value.size() || value[pos + 3] != ':' ||
		    !std::isdigit((unsigned char)value[pos + 1]) ||
		    !std::isdigit((unsigned char)value[pos + 2]) ||
		    !std::isdigit((unsigned char)value[pos + 4]) ||
		    !std::isdigit((unsigned char)value[pos + 5])) {
			return false;
		}
		int tz_hour = (value[pos + 1] - '0') * 10 + (value[pos + 2] - '0');
		int tz_min = (value[pos + 4] - '0') * 10 + (value[pos + 5] - '0');
		if (tz_hour > 14 || tz_min > 59 || (tz_hour == 14 && tz_min != 0)) {
			return false;
		}
		return true;
	}
	return false;
}

static bool IsDateTimeText(const std::string &value) {
	size_t tpos = value.find('T');
	if (tpos == std::string::npos) {
		return false;
	}
	if (!(tpos == 4 || tpos == 7 || tpos == 10)) {
		return false;
	}
	if (!std::isdigit((unsigned char)value[0]) ||
	    !std::isdigit((unsigned char)value[1]) ||
	    !std::isdigit((unsigned char)value[2]) ||
	    !std::isdigit((unsigned char)value[3])) {
		return false;
	}
	// QA-D01-003 (v0.0.30): validate real calendar ranges (year != 0000,
	// month 1..12, leap-aware day), clock ranges (hour 0..23, minute/second
	// 0..59), and FHIR/ISO timezone offset bounds (<= ±14:00).
	int year = (value[0] - '0') * 1000 + (value[1] - '0') * 100 +
	           (value[2] - '0') * 10 + (value[3] - '0');
	if (year < 1) {
		return false;
	}
	int month = 0;
	if (tpos >= 7) {
		if (value[4] != '-' || !std::isdigit((unsigned char)value[5]) ||
		    !std::isdigit((unsigned char)value[6])) {
			return false;
		}
		month = (value[5] - '0') * 10 + (value[6] - '0');
		if (month < 1 || month > 12) {
			return false;
		}
	}
	if (tpos == 10) {
		if (value[7] != '-' || !std::isdigit((unsigned char)value[8]) ||
		    !std::isdigit((unsigned char)value[9])) {
			return false;
		}
		int day = (value[8] - '0') * 10 + (value[9] - '0');
		static const int dim[] = {0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
		int max_day = dim[month];
		if (month == 2 && (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0))) {
			max_day = 29;
		}
		if (day < 1 || day > max_day) {
			return false;
		}
	}
	if (tpos + 1 == value.size()) {
		return true;
	}
	size_t pos = tpos + 1;
	if (pos + 2 > value.size() || !std::isdigit((unsigned char)value[pos]) ||
	    !std::isdigit((unsigned char)value[pos + 1])) {
		return false;
	}
	int hour = (value[pos] - '0') * 10 + (value[pos + 1] - '0');
	if (hour > 23) {
		return false;
	}
	pos += 2;
	if (pos == value.size()) {
		return true;
	}
	if (value[pos] == 'Z' || value[pos] == '+' || value[pos] == '-') {
		return IsValidTimezoneOffset(value, pos);
	}
	if (value[pos] != ':') {
		return false;
	}
	pos++;
	if (pos + 2 > value.size() || !std::isdigit((unsigned char)value[pos]) ||
	    !std::isdigit((unsigned char)value[pos + 1])) {
		return false;
	}
	int minute = (value[pos] - '0') * 10 + (value[pos + 1] - '0');
	if (minute > 59) {
		return false;
	}
	pos += 2;
	if (pos == value.size()) {
		return true;
	}
	if (value[pos] == 'Z' || value[pos] == '+' || value[pos] == '-') {
		return IsValidTimezoneOffset(value, pos);
	}
	if (value[pos] != ':') {
		return false;
	}
	pos++;
	if (pos + 2 > value.size() || !std::isdigit((unsigned char)value[pos]) ||
	    !std::isdigit((unsigned char)value[pos + 1])) {
		return false;
	}
	int second = (value[pos] - '0') * 10 + (value[pos + 1] - '0');
	if (second > 59) {
		return false;
	}
	pos += 2;
	if (pos < value.size() && value[pos] == '.') {
		pos++;
		size_t frac_start = pos;
		while (pos < value.size() && std::isdigit((unsigned char)value[pos])) {
			pos++;
		}
		if (pos == frac_start) {
			return false;
		}
	}
	if (pos == value.size()) {
		return true;
	}
	if (value[pos] == 'Z' || value[pos] == '+' || value[pos] == '-') {
		return IsValidTimezoneOffset(value, pos);
	}
	return false;
}

static bool IsTimestampValue(const fhirpath::FPValue &value) {
	if (value.type == fhirpath::FPValue::Type::DateTime) {
		return true;
	}
	if (value.type == fhirpath::FPValue::Type::String) {
		return IsDateTimeText(value.string_val);
	}
	if (value.type == fhirpath::FPValue::Type::JsonVal && value.json_val && yyjson_is_str(value.json_val)) {
		const char *str = yyjson_get_str(value.json_val);
		return str && IsDateTimeText(str);
	}
	return false;
}

static bool IsQuantityValue(const fhirpath::FPValue &value) {
	if (value.type == fhirpath::FPValue::Type::Quantity) {
		return true;
	}
	if (value.type == fhirpath::FPValue::Type::JsonVal && value.json_val && yyjson_is_obj(value.json_val)) {
		return yyjson_obj_get(value.json_val, "value") &&
		       (yyjson_obj_get(value.json_val, "code") || yyjson_obj_get(value.json_val, "unit"));
	}
	if (value.type == fhirpath::FPValue::Type::String && value.fhir_type == "__json__") {
		yyjson_doc *doc = yyjson_read(value.string_val.data(), value.string_val.size(), 0);
		if (!doc) {
			return false;
		}
		yyjson_val *root = yyjson_doc_get_root(doc);
		bool is_quantity = root && yyjson_is_obj(root) && yyjson_obj_get(root, "value") &&
		                   (yyjson_obj_get(root, "code") || yyjson_obj_get(root, "unit"));
		yyjson_doc_free(doc);
		return is_quantity;
	}
	return false;
}

static void FhirpathTimestampFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
		} else if (!IsTimestampValue(fp_results[0])) {
			result_mask.SetInvalid(i);
		} else {
			auto str = str_helper.toString(fp_results[0]);
			result_data[i] = StringVector::AddString(result, str);
		}
	}
}

// fhirpath_quantity(resource JSON, expression VARCHAR) → VARCHAR
static void FhirpathQuantityFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<string_t>(result);
	auto &result_mask = fhir4ds_compat::validity(result);

	fhirpath::Evaluator str_helper;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			result_mask.SetInvalid(i);
			continue;
		}

		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		if (fp_results.empty()) {
			result_mask.SetInvalid(i);
		} else if (!IsQuantityValue(fp_results[0])) {
			result_mask.SetInvalid(i);
		} else {
			auto str = str_helper.toString(fp_results[0]);
			result_data[i] = StringVector::AddString(result, str);
		}
	}
}

// fhirpath_is_valid(expression VARCHAR) → BOOLEAN
static void FhirpathIsValidFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	idx_t count = args.size();

	UnifiedVectorFormat expr_data;
	args.data[0].ToUnifiedFormat(count, expr_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	result.SetVectorType(VectorType::FLAT_VECTOR);
	auto result_data = fhir4ds_compat::data<bool>(result);

	// Use thread_local parser — Parser has mutable state and is NOT thread-safe
	static thread_local fhirpath::Parser tls_parser;

	for (idx_t i = 0; i < count; i++) {
		auto e_idx = expr_data.sel->get_index(i);
		if (!expr_data.validity.RowIsValid(e_idx)) {
			result_data[i] = false;
			continue;
		}

		try {
			auto ast = tls_parser.parse(expressions[e_idx].GetString());
			if (!ast) {
				result_data[i] = false;
				continue;
			}
			if (!AstHasOnlyKnownFunctions(*ast)) {
				result_data[i] = false;
				continue;
			}
			static const char *validation_json = "{\"resourceType\":\"Patient\",\"id\":\"_validation\"}";
			yyjson_doc *doc = yyjson_read(validation_json, strlen(validation_json), 0);
			if (!doc) {
				result_data[i] = false;
				continue;
			}
			fhirpath::Evaluator evaluator;
			try {
				(void)evaluator.evaluate(*ast, doc, yyjson_doc_get_root(doc));
				result_data[i] = true;
			} catch (const std::bad_alloc&) {
				yyjson_doc_free(doc);
				throw;
			} catch (const std::exception& e) {
				// Per FHIRPath §9, accessing an undefined environment
				// variable is a runtime semantic error (not a syntax
				// error). The is_valid UDF validates expression syntax,
				// so syntactically-valid env var references
				// (%name, %`name`, %'name' per §9 backward-compat note)
				// that reference an env var not provided to the
				// validation context must still report as valid.
				std::string what = e.what();
				// FP-02 SKEPTIC QA-002 (2026-08-16): unary +/- on a
				// non-numeric operand is an execution type error (§6.8
				// unary operators are valid syntax; §6.6 type errors
				// signal at evaluation) — the same class the Python
				// fallback's `_is_valid_empty_result_error` accepts for
				// binary arithmetic. Singleton violations ("requires a
				// single item input collection") stay invalid.
				result_data[i] = (what.rfind("Undefined variable:", 0) == 0) ||
				                 (what.rfind("Unary - applied to non-numeric type", 0) == 0) ||
				                 (what.rfind("Unary + applied to non-numeric type", 0) == 0) ||
				                 // FP-02 EXPLORER QA-003 (2026-08-16):
				                 // §6.2 omits Boolean from the orderable
				                 // types, so boolean-vs-boolean ordering is
				                 // an execution type error of the same class
				                 // as mixed-type ordering (`1 > true`), which
				                 // evaluates to empty without throwing and
				                 // therefore reports valid.
				                 (what.rfind("Comparison operators are not defined for Boolean operands", 0) == 0) ||
				                 // FP-03 SKEPTIC QA-001 (2026-08-16): §6.2
				                 // mixed-type ordering signals the evaluation
				                 // error ("Type of ... did not match type of
				                 // ... InequalityExpression", mirroring the
				                 // Python core) instead of degrading to an
				                 // empty result; same accepted execution
				                 // type-error class as the Python fallback's
				                 // `_is_valid_empty_result_error`.
				                 (what.rfind("Type of ", 0) == 0 &&
				                  what.find("InequalityExpression") != std::string::npos) ||
				                 // FP-05 SKEPTIC QA-001 (2026-08-17): §5.3
				                 // subsetting argument type errors (indexer
				                 // `[i]`, skip(num), take(num) require
				                 // Integer) are execution type errors of the
				                 // same class as binary `'a' - 'b'`. The
				                 // singleton/multi-item variants ("requires
				                 // a single integer ...") stay invalid,
				                 // matching the Python fallback's
				                 // singleton-violation doctrine.
				                 (what.rfind("Indexer requires an integer index", 0) == 0) ||
				                 (what.rfind("skip() requires an integer argument", 0) == 0) ||
				                 (what.rfind("take() requires an integer argument", 0) == 0) ||
		                 // FP-19 EXPLORER QA-001 (2026-08-18): 6.6 incompatible-
		                 // type arithmetic operands signal an execution type
		                 // error - the same accepted class as the Python
		                 // fallback's "Cannot [1] + ['x']" (accepted by
		                 // _is_valid_empty_result_error via the "Cannot ["
		                 // prefix). Singleton/multi-item violations ("requires
		                 // a single item input collection") stay invalid.
		                 (what.rfind("Incompatible operands for arithmetic operator", 0) == 0);
			}
			yyjson_doc_free(doc);
		} catch (const std::bad_alloc&) {
			throw;
		} catch (const std::exception&) {
			result_data[i] = false;
		}
	}
}

// fhirpath_predicate(resource JSON, expression VARCHAR) → VARCHAR[]
// Returns ["true"] if expression evaluates to non-empty, ["false"] otherwise
static void FhirpathPredicateFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, expr_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, expr_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto expressions = UnifiedVectorFormat::GetData<string_t>(expr_data);

	// Collect offsets first, push all values, then write list_entries
	// to avoid stale pointer after ListVector::PushBack reallocation
	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	std::vector<bool> row_valid(count, false);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto e_idx = expr_data.sel->get_index(i);

		if (!resource_data.validity.RowIsValid(r_idx) || !expr_data.validity.RowIsValid(e_idx)) {
			row_offsets[i] = 0;
			row_counts[i] = 0;
			continue;
		}

		row_valid[i] = true;
		auto fp_results =
		    EvaluateFhirpath(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                     expressions[e_idx].GetString());

		std::string pred_result = fp_results.empty() ? "false" : "true";
		row_offsets[i] = total_size;
		row_counts[i] = 1;
		ListVector::PushBack(result, Value(pred_result));
		total_size += 1;
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
		if (!row_valid[i]) {
			fhir4ds_compat::validity(result).SetInvalid(i);
		}
	}
	ListVector::SetListSize(result, total_size);
}

// fhirpath_repeat(resource JSON, paths_json VARCHAR) -> VARCHAR[]
// SQL-on-FHIR v2 repeat support. Repeat entries are FHIRPath expressions,
// recursively applied to every matched object node.
static bool ParseRepeatPathExpressions(const char *paths_data, idx_t paths_len, std::vector<std::string> &paths) {
	paths.clear();
	yyjson_doc *doc = yyjson_read(paths_data, paths_len, 0);
	if (!doc) {
		return false;
	}

	yyjson_val *root = yyjson_doc_get_root(doc);
	if (!yyjson_is_arr(root)) {
		yyjson_doc_free(doc);
		return false;
	}

	size_t idx, max;
	yyjson_val *elem;
	yyjson_arr_foreach(root, idx, max, elem) {
		if (yyjson_is_str(elem)) {
			std::string path = yyjson_get_str(elem);
			if (!path.empty()) {
				paths.push_back(std::move(path));
			}
		}
	}

	yyjson_doc_free(doc);
	return !paths.empty();
}

static bool RepeatValueToObjectJson(const fhirpath::FPValue &val, std::string &json) {
	json.clear();
	if (val.type == fhirpath::FPValue::Type::JsonVal && val.json_val && yyjson_is_obj(val.json_val)) {
		char *raw = yyjson_val_write(val.json_val, 0, nullptr);
		if (!raw) {
			return false;
		}
		json = raw;
		free(raw);
		return true;
	}
	if (val.type == fhirpath::FPValue::Type::String && val.fhir_type == "__json__") {
		yyjson_doc *doc = yyjson_read(val.string_val.data(), val.string_val.size(), 0);
		if (!doc) {
			return false;
		}
		yyjson_val *root = yyjson_doc_get_root(doc);
		bool is_object = root && yyjson_is_obj(root);
		yyjson_doc_free(doc);
		if (is_object) {
			json = val.string_val;
			return true;
		}
	}
	return false;
}

static void RepeatDfs(FhirpathState &state, const std::string &current_json, const std::vector<std::string> &paths,
                      std::vector<std::string> &results, std::set<std::string> &seen) {
	for (const auto &path : paths) {
		fhirpath::FPCollection children;
		try {
			children = EvaluateFhirpath(state, current_json.data(), current_json.size(), path);
		} catch (const std::bad_alloc&) {
			throw;
		} catch (const std::exception&) {
			continue;
		}
		for (const auto &child : children) {
			std::string child_json;
			if (!RepeatValueToObjectJson(child, child_json)) {
				continue;
			}
			if (!seen.insert(child_json).second) {
				continue;
			}
			results.push_back(child_json);
			RepeatDfs(state, child_json, paths, results, seen);
		}
	}
}

static std::vector<std::string> EvaluateFhirpathRepeat(FhirpathState &state, const char *resource_data, idx_t resource_len,
                                                       const char *paths_data, idx_t paths_len) {
	std::vector<std::string> results;
	std::vector<std::string> paths;
	if (!ParseRepeatPathExpressions(paths_data, paths_len, paths)) {
		return results;
	}

	yyjson_doc *doc = yyjson_read(resource_data, resource_len, 0);
	if (!doc) {
		return results;
	}

	yyjson_val *root = yyjson_doc_get_root(doc);
	if (root && yyjson_is_obj(root)) {
		std::set<std::string> seen;
		std::string root_json(resource_data, resource_len);
		RepeatDfs(state, root_json, paths, results, seen);
	}

	yyjson_doc_free(doc);
	return results;
}

static void FhirpathRepeatFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto func_state = GetFhirpathState(state);
	idx_t count = args.size();

	UnifiedVectorFormat resource_data, paths_data;
	args.data[0].ToUnifiedFormat(count, resource_data);
	args.data[1].ToUnifiedFormat(count, paths_data);

	auto resources = UnifiedVectorFormat::GetData<string_t>(resource_data);
	auto paths = UnifiedVectorFormat::GetData<string_t>(paths_data);

	std::vector<idx_t> row_offsets(count);
	std::vector<idx_t> row_counts(count);
	idx_t total_size = 0;

	for (idx_t i = 0; i < count; i++) {
		auto r_idx = resource_data.sel->get_index(i);
		auto p_idx = paths_data.sel->get_index(i);
		row_offsets[i] = total_size;
		row_counts[i] = 0;

		if (!resource_data.validity.RowIsValid(r_idx) || !paths_data.validity.RowIsValid(p_idx)) {
			continue;
		}

		auto repeat_results =
		    EvaluateFhirpathRepeat(func_state, resources[r_idx].GetData(), resources[r_idx].GetSize(),
		                          paths[p_idx].GetData(), paths[p_idx].GetSize());
		row_counts[i] = repeat_results.size();
		for (const auto &item : repeat_results) {
			ListVector::PushBack(result, Value(item));
			total_size += 1;
		}
	}

	auto list_entries = fhir4ds_compat::data<list_entry_t>(result);
	for (idx_t i = 0; i < count; i++) {
		list_entries[i] = {row_offsets[i], row_counts[i]};
	}
	ListVector::SetListSize(result, total_size);
}

// --- Registration ---

static void LoadInternal(ExtensionLoader &loader) {
	// fhirpath(JSON, VARCHAR) → VARCHAR[]
	auto fhirpath_func = ScalarFunction("fhirpath", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                    LogicalType::LIST(LogicalType::VARCHAR), FhirpathFunction, FHIR4DS_BIND_FN(FhirpathBind));

	fhirpath_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(fhirpath_func);

	// fhirpath_text(JSON, VARCHAR) → VARCHAR
	auto text_func = ScalarFunction("fhirpath_text", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                LogicalType::VARCHAR, FhirpathTextFunction, FHIR4DS_BIND_FN(FhirpathBind));
	text_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	text_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(text_func);

	// fhirpath_number(JSON, VARCHAR) → DOUBLE
	auto number_func = ScalarFunction("fhirpath_number", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                  LogicalType::DOUBLE, FhirpathNumberFunction, FHIR4DS_BIND_FN(FhirpathBind));
	number_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	number_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(number_func);

	// fhirpath_date(JSON, VARCHAR) → VARCHAR
	auto date_func = ScalarFunction("fhirpath_date", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                LogicalType::VARCHAR, FhirpathDateFunction, FHIR4DS_BIND_FN(FhirpathBind));
	date_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	date_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(date_func);

	// fhirpath_bool(JSON, VARCHAR) → BOOLEAN
	auto bool_func = ScalarFunction("fhirpath_bool", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                LogicalType::BOOLEAN, FhirpathBoolFunction, FHIR4DS_BIND_FN(FhirpathBind));
	bool_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	bool_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(bool_func);

	// fhirpath_json(JSON, VARCHAR) → VARCHAR
	auto json_func = ScalarFunction("fhirpath_json", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                LogicalType::VARCHAR, FhirpathJsonFunction, FHIR4DS_BIND_FN(FhirpathBind));
	json_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	json_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(json_func);

	// fhirpath_timestamp(JSON, VARCHAR) → VARCHAR
	auto timestamp_func = ScalarFunction("fhirpath_timestamp", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                     LogicalType::VARCHAR, FhirpathTimestampFunction, FHIR4DS_BIND_FN(FhirpathBind));
	timestamp_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	timestamp_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(timestamp_func);

	// fhirpath_quantity(JSON, VARCHAR) → VARCHAR
	auto quantity_func = ScalarFunction("fhirpath_quantity", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                    LogicalType::VARCHAR, FhirpathQuantityFunction, FHIR4DS_BIND_FN(FhirpathBind));
	quantity_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);

	quantity_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(quantity_func);

	// fhirpath_is_valid(VARCHAR) → BOOLEAN
	auto is_valid_func = ScalarFunction("fhirpath_is_valid", {LogicalType::VARCHAR}, LogicalType::BOOLEAN,
	                                    FhirpathIsValidFunction, FHIR4DS_BIND_FN(FhirpathBind));

	is_valid_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(is_valid_func);

	// fhirpath_predicate(JSON, VARCHAR) → VARCHAR[]
	auto predicate_func = ScalarFunction("fhirpath_predicate", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                     LogicalType::LIST(LogicalType::VARCHAR), FhirpathPredicateFunction, FHIR4DS_BIND_FN(FhirpathBind));
	predicate_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(predicate_func);

	// fhirpath_repeat(JSON, VARCHAR) → VARCHAR[]
	auto repeat_func = ScalarFunction("fhirpath_repeat", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                                  LogicalType::LIST(LogicalType::VARCHAR), FhirpathRepeatFunction, FHIR4DS_BIND_FN(FhirpathBind));
	repeat_func.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);
	repeat_func.SetFallible(); // evaluator errors are caller-facing; DuckDB 2.0 needs the mark (see cql RegisterSpecialScalar)
	loader.RegisterFunction(repeat_func);

	// The evaluation request setters (FHIR4-167): the SAME two names the CQL
	// extension registers, over ONE shared state
	// (extensions/common/evaluation_request.hpp), so the instant read by
	// `now()`/`today()`/`timeOfDay()` and by the CQL UDFs agrees.
	fhir4ds::RegisterEvaluationRequestSetters(loader);
}

void FhirpathExtension::Load(ExtensionLoader &loader) {
	LoadInternal(loader);
}

std::string FhirpathExtension::Name() {
	return "fhirpath";
}

std::string FhirpathExtension::Version() const {
#ifdef EXT_VERSION_FHIRPATH
	return EXT_VERSION_FHIRPATH;
#else
	return "0.1.0";
#endif
}

} // namespace duckdb

extern "C" {

DUCKDB_CPP_EXTENSION_ENTRY(fhirpath, loader) {
	duckdb::LoadInternal(loader);
}
}
