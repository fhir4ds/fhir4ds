// The setter UDFs of the evaluation request (FHIR4-167), registered by BOTH
// bundled extensions so `fhir4ds.set_evaluation_request` can call whichever is
// loaded, and so two extensions in one process agree (the storage is the one
// in extensions/common/evaluation_request.hpp):
//
//   cql_set_evaluation_offset(minutes INTEGER)   -> INTEGER  (|minutes| <= 840)
//   cql_set_evaluation_timestamp(epoch_ms BIGINT) -> BIGINT  (0 = live clock)
//
// Include AFTER duckdb/function/scalar_function.hpp.
#pragma once

#include "evaluation_request.hpp"
#include "duckdb_compat.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/types/data_chunk.hpp"
#include "duckdb/common/types/vector.hpp"
#include "duckdb/function/scalar_function.hpp"

namespace fhir4ds {

inline void SetEvaluationOffsetFunc(duckdb::DataChunk &args, duckdb::ExpressionState &, duckdb::Vector &result) {
	duckdb::UnifiedVectorFormat input;
	args.data[0].ToUnifiedFormat(args.size(), input);
	auto in = duckdb::UnifiedVectorFormat::GetData<int32_t>(input);
	auto out = fhir4ds_compat::data<int32_t>(result);
	auto &validity = fhir4ds_compat::validity(result);
	for (duckdb::idx_t i = 0; i < args.size(); i++) {
		const auto src = input.sel->get_index(i);
		if (!input.validity.RowIsValid(src)) {
			validity.SetInvalid(i);
			continue;
		}
		const int32_t minutes = in[src];
		if (minutes < -kMaxEvaluationOffsetMinutes || minutes > kMaxEvaluationOffsetMinutes) {
			throw duckdb::InvalidInputException(
			    "cql_set_evaluation_offset: %d minutes is outside the CQL timezone-offset range "
			    "(-14:00..+14:00, minutes -840..840)",
			    minutes);
		}
		evaluation_request_state().offset_minutes.store(minutes, std::memory_order_relaxed);
		out[i] = minutes;
	}
}

inline void SetEvaluationTimestampFunc(duckdb::DataChunk &args, duckdb::ExpressionState &, duckdb::Vector &result) {
	duckdb::UnifiedVectorFormat input;
	args.data[0].ToUnifiedFormat(args.size(), input);
	auto in = duckdb::UnifiedVectorFormat::GetData<int64_t>(input);
	auto out = fhir4ds_compat::data<int64_t>(result);
	auto &validity = fhir4ds_compat::validity(result);
	for (duckdb::idx_t i = 0; i < args.size(); i++) {
		const auto src = input.sel->get_index(i);
		if (!input.validity.RowIsValid(src)) {
			validity.SetInvalid(i);
			continue;
		}
		const int64_t epoch_ms = in[src];
		evaluation_request_state().fixed_epoch_ms.store(epoch_ms, std::memory_order_relaxed);
		out[i] = epoch_ms;
	}
}

// DuckDB 1.5.6+ takes an Identifier where 1.5.x took a plain name string.
#if __has_include("duckdb/common/identifier.hpp")
#define FHIR4DS_EVAL_FN_NAME(name) duckdb::Identifier(name)
#else
#define FHIR4DS_EVAL_FN_NAME(name) (name)
#endif

template <class Loader>
inline void RegisterEvaluationRequestSetters(Loader &loader) {
	using duckdb::LogicalType;
	using duckdb::ScalarFunction;
	// The setters change process-wide state: they must run per executed row, so
	// DuckDB may not fold them at plan time or skip them in a branch it proves
	// empty (a folded `SELECT cql_set_evaluation_offset(60) WHERE false` used to
	// move the offset although no row was produced).
	ScalarFunction set_offset(FHIR4DS_EVAL_FN_NAME("cql_set_evaluation_offset"), {LogicalType::INTEGER},
	                          LogicalType::INTEGER, SetEvaluationOffsetFunc);
	set_offset.SetVolatile();
	// An out-of-range offset is an InvalidInput error (see the callback); DuckDB
	// 2.0 turns that into an INTERNAL error unless the function is fallible.
	set_offset.SetFallible();
	loader.RegisterFunction(set_offset);
	ScalarFunction set_timestamp(FHIR4DS_EVAL_FN_NAME("cql_set_evaluation_timestamp"),
	                             {LogicalType::BIGINT}, LogicalType::BIGINT, SetEvaluationTimestampFunc);
	set_timestamp.SetVolatile();
	set_timestamp.SetFallible();
	loader.RegisterFunction(set_timestamp);
}

} // namespace fhir4ds
