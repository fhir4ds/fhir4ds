# Rules — CQL translator and runner (Python)

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/cql/AGENTS.md`. Each entry keeps its id
(`CL###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| CL013 | Known Fragile Areas | fhir4ds/cql/AGENTS.md |
| CL016 | Known Fragile Areas (CQL-12 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL021 | Known Fragile Areas | fhir4ds/cql/AGENTS.md |
| CL023 | Known Fragile Areas (CQL-13 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL026 | Known Fragile Areas (CQL-03 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL030 | Known Fragile Areas (CQL-04 additions) | fhir4ds/cql/AGENTS.md |
| CL031 | Known Fragile Areas (CQL-05 SKEPTIC additions) | fhir4ds/cql/AGENTS.md |
| CL035 | Known Fragile Areas (CQL-05 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL054 | Known Fragile Areas (CQL-14 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL057 | Known Fragile Areas (CQL-15 SKEPTIC additions) | fhir4ds/cql/AGENTS.md |
| CL060 | Known Fragile Areas (CQL-15 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL064 | Known Fragile Areas (CQL-16 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL067 | Known Fragile Areas (CQL-17 SKEPTIC additions, iteration 1) | fhir4ds/cql/AGENTS.md |
| CL069 | Known Fragile Areas (CQL-17 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL072 | Known Fragile Areas (CQL-17 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL075 | Known Fragile Areas (CQL-18 SKEPTIC additions) | fhir4ds/cql/AGENTS.md |
| CL079 | Known Fragile Areas (CQL-19 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL082 | Known Fragile Areas (CQL-19 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL088 | Known Fragile Areas (CQL-21 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL097 | Known Fragile Areas (Iteration 4 / Domain 6 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL101 | Known Fragile Areas (BENCH-001 Option D — disambiguation macros) | fhir4ds/cql/AGENTS.md |
| CL111 | Known Fragile Areas (CQL-10 EXPLORER additions, 2026-08-21) | fhir4ds/cql/AGENTS.md |

<a id="CL013"></a>

## Known Fragile Areas

- **Repeated ordered lookups over an intersection preserve resource rows.**
  Keep the patient and complete resource as the lookup key, the caller's
  original rank ordering, and a left join for an empty scalar lookup.
  Only move lookup predicates whose SQL expression and alias scopes are known.

- **Count correlation caches candidate presence.** A shared SQL subtree can
  occur in more than one scope. Keep alias visibility and correlation
  decisions in the scoped walk.

- **Retrieve properties are grouped across profile variants.** Keep authored
  key order for emission and fallback terminology paths. A profile-specific
  code path takes precedence over its group's fallback.

- **Shared ValueSet filters are local to one SQL statement.** Only matching
  top-level conjuncts on the same resource base can move to one materialized
  relation. The comparator, terminology path, and URL form the match key.
  Preserve each retrieve's other filters and keep OR branches in place.

- **Included-library parse trees are read-only during translation.** Qualifying
  a local code in a function copies the affected nodes. The translated include
  cache must distinguish aliases whenever qualification changes the tree.

- **`distinct` over a list PARAMETER reads the parameter's value (WP-32, 2026-11-29)**:
  `_translate_distinct_expression` (`expressions/_lists.py`) takes its CTE path (`FROM
  "<name>" AS _dq`) only for a DEFINE (`name in context.definition_meta`). A parameter is
  also an `Identifier`, and took that path too: `distinct "P List"` became `FROM "P List"` —
  `CatalogException: Table with name P List does not exist!` for the whole query. A list
  parameter is a VALUE: its declaration says `List<T>`, so its SCALAR translation is the
  list (`"Distinct"([1, 2])`, `"Distinct"([3])`, and for the empty list
  `"Distinct"(CAST([] AS INTEGER[]))` — the node an authored `{} as List<Integer>` default
  lowers to, see WP-33 below), whatever was supplied.
  Do not send it through the generic LIST-usage path: a SUPPLIED value arrives as raw SQL
  text that `_is_list_returning_sql` cannot classify (it answers False for `[3]` and `[]`,
  True for a default), so that path wraps it in a `LIST()` aggregate — `BinderException:
  column "patient_id" must appear in the GROUP BY clause` for EVERY supplied value, empty
  or not. `distinct <non-list parameter>` is a typed `TranslationError`. Every other
  consumer of a supplied list parameter is the next bullet (WP-33); `exists(<function
  result>)`, which lowered to `<result> IS NOT NULL` and was TRUE for an empty list
  (`exists(distinct ({} as List<Integer>))`, no parameter involved), is WP-37, two bullets
  down.

- **A list PARAMETER reference is its list, in every binding (WP-33, 2026-11-29)**: a list
  parameter worked with its DEFAULT and broke when a value was SUPPLIED, and its aggregates
  were wrong in every binding — three consumers did not know that a reference to a bound list
  parameter IS the list. (1) `_parameter_binding_expression` (`expressions/_core.py`) lowered a
  default — the parameter's own CQL — to a typed list node, but a supplied Python list to RAW
  SQL TEXT (`[3]`, `[]`, `[Decimal('1.5')]`): `Count("Q List")` was `COUNT([3])` (a GROUP BY
  binder error), `intersect`/`except` answered from the text. (2)
  `_translate_aggregate_pre` (`expressions/_functions.py`) had no case for a parameter
  reference: `Sum`/`Avg` were binder errors and `Min`/`Max` answered the list itself even with
  the default. (3) The `includes`/`included in`/`properly …` overload choice asked the SQL
  shape, which cannot tell an EMPTY list parameter (`CAST([] AS INTEGER[])`) from a scalar
  cast: `(<empty list parameter>) included in {1, 2, 3}` took the ELEMENT overload and answered
  False. ONE resolver, `_parameter_list_reference_ast(node)` (`expressions/_core.py`): for a
  reference to a bound list-typed parameter it returns the list the reference stands for — the
  default's own AST, or `_authored_list_ast`'s rebuild of a supplied Python list as the authored
  spelling (`{3, 4, 5}` is a `ListExpression` of `Literal`s, `[]` is `{} as List<T>`; Integer,
  Long, Decimal, String, Boolean, Quantity (a mapping, or a `(value, unit)` pair — the UCUM
  `code` wins over a display `unit`), Date, DateTime and Time elements; anything else is a typed
  `TranslationError` naming the parameter and its declared type) — and None for everything else,
  so no consumer needs a second "is this a list" test: the binding lowering
  (`_parameter_binding_expression`) and the aggregate dispatch translate that node, and
  `_operators.py::_operand_is_a_list` asks it for the overload. Both list bindings therefore
  lower through the SAME node, which is also the referee: per consumer, on both engines, the
  supplied spelling gives the same SQL and the same answers as the default spelling, the empty
  list included (`duckdb/tests/integration/test_wp33_list_parameter_operand.py`; 98 of its 121
  tests are red on dev). RESOLVED since this note: a two-element supplied list was coerced to an
  interval pair by `translate_library_to_population_sql` BEFORE the translator saw it
  (`[3, 4]` → `('3', '4')` → `intervalFromBounds`) regardless of the declared type — FHIR4-127
  (`fdfe71e11fa`) type-gates that coercion, so `List<Integer>` supplied `[3, 4]` now binds the
  list. Still open: a DEFINE alias of a list parameter (`define "Alias": "Q List"`) is the WP-31
  family — `distinct "Alias"` is nested and `"Alias" contains 3` is a binder error in every
  binding, and an EMPTY list through the alias answers Count 1 where an alias of an empty list
  LITERAL answers 0. Only a Python `list` is rebuilt: a `tuple` supplied for a list parameter
  keeps the raw-text lowering.

- **A list-typed PARAMETER as a query source binds its alias to each ELEMENT (FHIR4-128,
  2026-11-29)**: `from "P" X where X > 3 return X` and `("P") X return X` — the gap the WP-33
  bullet above left open — failed with `Referenced table "X" not found!` and `More than one
  row returned by a subquery` respectively. ONE mechanism, three layers that each assumed "a
  query source is a row table": (1) the alias CLASSIFIERS (`_core._translate_identifier`'s
  bare-alias branch and `_query._alias_is_element_value`) recognised an element source only by
  AST shape — a `ListExpression` or a nested `Query` — so the parameter reference was qualified
  `X.resource`, a column an element row does not have (the loud Binder Error); (2) the SHAPE
  INFERENCE (`inference._query_source_contributes_elements`) knew a list only as a literal or as
  a define whose `DefinitionMeta.stores_list_value` is set, so the define stayed `UNKNOWN` and
  `cte_manager` wrapped it as a per-patient SCALAR — one row, hence "More than one row returned
  by a subquery" for any list of two or more elements; (3) the typed-EMPTY list
  (`{} as List<T>`, the node an authored empty default lowers to) put a bare
  `FROM (CAST([] AS INTEGER[]))` in the select (`Parser Error`). A parameter has NO
  `DefinitionMeta`, so nothing can be asked of it: the answer is its DECLARED type, behind ONE
  predicate — `context.is_list_typed_parameter(name)` over `list_parameter_element_type`
  (`translator/context.py`, which `_core._list_parameter_element_type` now delegates to) —
  consumed by all three, plus `_query._is_list_value_source_sql` for the typed-empty cast. What
  this buys and what it does NOT: the source still lowers through `unnest(<the parameter's
  list>)` — the same node a list LITERAL source gets, and the same node a SUPPLIED list gets
  (WP-33's resolver) — NOT `_element_source_item`, whose contract is "a plain
  `SELECT * FROM <CTE>` whose metadata says the value column is a list", which a parameter
  cannot satisfy. REFEREE:
  `duckdb/tests/integration/test_fhir4_128_list_parameter_query_source.py` (6 of its 7 tests red
  on 977632c679e), per patient, both engines: the parameter spelling == the equivalent DEFINE
  spelling for 5 cases; a PER-PATIENT source paired with a parameter source stays on its own
  patient (p1's 2 Conditions x 3 elements, p2 answers NOTHING because it has no Conditions, p3's
  1 x 3, every foreign id asserted ABSENT); the parameter answers for the patient with no chart
  data and no per-patient value appears in a parameter-only answer; a supplied list (same SQL as
  the default for the default's elements, the supplied elements otherwise — the referee supplies
  THREE because WP-33 pinned that boundary; a two-element supplied list is legal since FHIR4-127
  type-gated the interval coercion, pinned by `test_wp33c_parameter_binding_by_declared_type.py`);
  an empty default AND a supplied `[]`
  answer `[]` for every patient, not NULL; a one-element list answers a ONE-ELEMENT list; and the
  emitted SQL contains `unnest(` and no `X.resource` / `X.patient_id`. Blast radius measured:
  121-measure population-SQL digest (qi-core-2025 47 + us-core-2025 74, `PYTHONHASHSEED=0`,
  CTE-order-normalised) **0 changed, 0 size changes**; DQM qi-core-2025 47/47 and us-core-2025
  74/74. That corpus evidence is a NO-REGRESSION gate only — no measure in either corpus
  declares a list parameter. STILL BROKEN around a parameter source, each reproducing
  identically on 977632c679e and so NOT this card: `First(from "P" X return X)` →
  `Referenced table "_list" not found!` (the FHIR4-125 window path adds `<source>.patient_id` /
  `<source>.resource` correlations to a parameter source, which has neither);
  `from "P" X return { n: X }` → `Referenced column "patient_id" not found in FROM clause!` (the
  tuple branch needs a patient key; the equivalent define source answers `[None, None, None]` —
  pre-existing either way); `sort by` over ANY list source does not actually order (the literal
  and define spellings included); a query with NO `return` clause answers NULL where the define
  spelling is a Binder Error. `_lists.py` / `_functions.py` own the first three.

- **`exists` reads a list VALUE by its content, whatever produces the list (WP-37,
  2026-11-29)**: CQL 1.5 Appendix B Exists — true when the list has any non-null element, so an
  empty list, a list of only nulls and a null list are FALSE; `empty` is the mirror (a null list
  is null, FHIR4-75). `_translate_exists_expression` (`expressions/_lists.py`) knew a list by its
  AST shape — a literal, an `as List<T>` cast, a stored-list define — and by four function
  names; every other list fell to the scalar default `<source> IS NOT NULL`, TRUE for `[]`. So
  every list that arrived through a function was wrong in ALL THREE spellings (`exists(X)`,
  `exists X`, `X.exists()`), and so were `not exists(X)` and `X.empty()`: `exists(distinct ({}
  as List<Integer>))`, `exists(Take({null}, 1))`, `exists(Tail({1}))`, `exists(({1, 2})
  intersect {3})`, `exists(collapse ({} as List<Interval<Integer>>))` and `exists("E List")` (an
  empty list parameter) answered True, a non-empty list was True only by accident, and
  `exists(expand Interval[1, 2] per day)` was True for an expansion that is `[]`. ONE
  classifier, `_list_value_of_existence_source(sql)` (`_lists.py`): the shape of the translated
  source decides — a list-producing SQL node (`_is_list_returning_sql`: an array literal, a
  typed array cast, a list call) is a list VALUE and is counted (`COALESCE(list_count(x), 0) >
  0`; a JSON-array TEXT from the expand/collapse family is parsed with
  `_coerce_json_list_source` first); a row-shaped source (a subquery, a select, a set operation,
  a retrieve placeholder, a CTE name) keeps `EXISTS`; a scalar keeps `IS NOT NULL`; a source that
  is already NULL when translated (`distinct (null as List<Integer>)`, `(null as Integer)`) is
  the literal FALSE — the false the old `NULL IS NOT NULL` already answered. A
  list PARAMETER is claimed at the AST level through the WP-33 resolver, and
  `_translate_empty_source` (`_functions.py`) gives a list parameter and a list-valued FUNCTION
  RESULT the `list_count(x) = 0` value path (`_functional_list_value`) instead of `NOT
  exists(X)`, which answers TRUE for a null list. Do not add function names to the `exists`
  lowering: a new list producer is recognised by its SQL shape, or it is not a list value. NOT
  this card: `X.exists()` over a set operation or a row-shaped source is typed by its SOURCE's
  row shape (`inference.py` — a `MethodInvocation` inherits it; `empty` has `_is_empty_test`),
  so the Boolean arrives as the one-element list `[false]` at the population surface (fhir4ds
  lane; a strict xfail in the test); `expand ({} as List<Interval<Integer>>)` is a
  BinderException (`expand1(VARCHAR[][])`) and `expand (null as Interval<Integer>)` evaluates to
  `[]`, not null (the expand lowering, not `exists`). Neither gated corpus writes `exists` over
  a list function (2,171 `exists` sites: retrieves, define references, navigations, queries), so
  the measure gates are a no-regression proof only. Tests:
  `duckdb/tests/integration/test_wp37_exists_list_value.py` (values on both engines for every
  spelling, the row-shaped and scalar controls, the list lifted into `{ … }` so FALSE is told
  from NULL, and one translated SQL executed 60 times at the default thread count).

- **`X is not T` is `not (X is T)` for every type specifier (WP-21, 2026-11-29)**: the CQL 1.5
  grammar is `expression 'is' 'not'? typeSpecifier`, and a type specifier is a named type,
  `List<T>`, `Interval<T>`, `Choice<...>`, a tuple type or `Any`. `parse_type_expression`
  (`parser.py`) accepted only `null` / `true` / `false` / `empty` after `is not`, so `1 is not
  String`, `Patient.active is not Boolean`, `O.value is not FHIR.Quantity` and
  `Patient.name.given is not List<String>` were ParseErrors and only the hand-written
  `not (X is T)` parsed. The parser now takes a type specifier there and builds
  `UnaryExpression('not', BinaryExpression('is', X, T))` — the node the hand-written spelling
  produces — so nothing changed in the translator: the `is` lowering answers and `not` negates
  it (the static logical-operand check already types a binary `is` as Boolean). `is not null /
  true / false / empty` are untouched, and anything else after `is not` is still a typed
  ParseError. The `not` binds to the `is` check ALONE: `A and X is not T` lowers `A AND NOT (…)`
  and `X is not T and A` lowers `NOT (…) AND A`. The `is` LOWERING used to raise for
  `Patient.name.given is Interval<Integer>` and `Patient.gender is List<String>`
  (`Invalid Input Error: Malformed JSON` — the first element was read as JSON): FIXED by WP-22,
  the next bullet, and this card's test now asserts those two answers. Neither gated corpus nor
  the official CQL corpus writes `is not <Type>` (0 occurrences), so every gate is a
  no-regression proof. Tests: `duckdb/tests/integration/test_wp21_is_not_type_specifier.py`
  (AST shape per specifier kind, the two spellings answer alike on both engines for 33 cases,
  precedence, the spellings that already parsed, the typed ParseError for anything else after
  `is not`).

- **A list type over a navigation the schema cannot type is decided by the ELEMENTS
  (WP-22, 2026-11-29)**: `X as List<T>` / `X is List<T>` where `X` is a navigation whose element
  type the FHIR schema does not give — a choice reached through a repeated segment
  (`Patient.extension.value`), or a chain it cannot type — used to fall to the generic type
  check, which read the FIRST element as JSON: `Invalid Input Error: Malformed JSON … Input:
  "hello"` for every target, and a silent NULL / FALSE through a define reference
  (`define "ExtV": Patient.extension.value; "ExtV" as List<String>`). Two neighbours had the same
  cause and are fixed here too: a list type over a source that is NOT a list (the single-valued
  `Patient.gender is List<String>` raised) and a NON-list type over a list
  (`Patient.name.given is String` answered TRUE; `is Interval<Integer>` raised). The reference
  (`AsEvaluator` / `IsEvaluator`): `as` is the value when `is` holds and null otherwise;
  `is List<T>` needs a List whose EVERY element `is T` (a false element makes it false, an
  undecidable one null); `is <NamedType>` of a List value is false; a strict `cast` throws when
  the check does not hold. THREE RULES, in `_operators.py::_runtime_list_type_answer`,
  consulted by the `is` site and by the `as` site BEFORE the Period→Interval branch (which
  reads the operand as JSON), after the static FHIR4-90 / WP-20 answers: (1) the source holds
  ONE element → `is` FALSE, `as` NULL; (2) the source is a list and the target is not
  `List<…>` → FALSE / NULL; (3) a runtime-typed list against `List<T>` → decided per element
  (`List<Any>` is just `X IS NOT NULL`). The per-element typing is the FHIRPath engine's own: a
  PARALLEL list of element type names, `from_json(fhirpath(R, '<path>.type().name'),
  '["VARCHAR"]')` (`['string', 'Quantity']` for a string and a Quantity extension, `[]` when
  empty — identical on the Python and the C++ engine); an element conforms when its name is in
  the CQL type's FHIR family (`fhir_type_names_for_cql_type`: String is string, code, id, uri,
  markdown, …; `FHIR.x` is `x` and its R4 subtypes). NEVER type an element from the shape of
  its transported text: `valueString '5'` and `valueInteger 5` both travel as `'5'`. THE EMPTY
  LIST: a list whose element type only the data could tell is, per the reference, `List<Any>`
  and nothing else ("an empty list has type List<System.Any>"), so `is List<String>` is FALSE
  and `as List<String>` is NULL for a patient with no extensions. That is a DOCUMENTED choice
  with no official fixture behind it (the vendored corpus has no `is List<` / `as List<` test);
  the STATIC rule is unchanged — a schema-typed navigation, or a reference whose declared type
  is `List<T>`, answers `is List<T>` TRUE for an empty list (WP-20, CQL-05). A define reference
  whose declared element type is unknown (`List<Any>`) is answered through its navigation
  body, so the reference spelling lowers exactly like the inline one. NOT covered: a chain whose
  root is not an Identifier (`First([Patient]).name.family`), `List<Choice<...>>` and tuple
  element types, a schema-typed list DEFINE declared `List<Any>` (keeps the old lowering). The
  check evaluates the `fhirpath()` call up to six times per row (pure and deterministic; pinned
  by 25 repeated executions over 244 patients at the default thread count on both engines).
  Neither gated corpus reaches the new branch: the 18 `as List<` sites are the typed-null fold
  start `(null as List<Interval<Date>>)` (a literal source) and the 418 `as Interval<` /
  `is Interval<` sites convert single-valued Period navigations; the one corpus path that is
  multi-valued for some resource type (`D.diagnosis`, a bound element of `Claim.diagnosis`)
  translates identically. Tests: `duckdb/tests/integration/test_wp22_runtime_typed_list_cast.py`
  (values per patient and SQL shape on both engines, over four patients: a string extension, a
  string plus a Quantity, none, a Quantity only).

- **`distinct` over an inline query reads the patient's own rows (WP-31, 2026-11-29)**:
  `_translate_distinct_expression` (`expressions/_lists.py`) ended in a PRIVATE rows-to-list
  wrap (`_coerce_query_rows_to_list`), which copies the inner select verbatim — FROM and WHERE,
  no patient predicate — so `distinct ([Observation] O return O.id)` had no correlation at all
  and EVERY patient was answered from every patient's rows, on both engines, with no error
  (the fourth instance of the WP-30 rule: a rows-to-list wrap must never copy a query's rows
  without the patient predicate — use the shared materializer). Only `distinct` was affected:
  `First`/`Last`/`Count`/`exists`/the indexer/`Tail`/`Length` over the same query were already
  per patient. A retrieve-shaped source now goes through `_list_operator_full_list_source_raw`,
  the same per-patient materializer the other list operators use (`WHERE <src>.patient_id =
  _pt.patient_id` inside the element subquery). The RAW form is enough: its wrapper only adds a
  query's own de-duplication, and `distinct` de-duplicates anyway. Row-scoped sources (a
  `return distinct <property>` inside a query) are not retrieve-shaped and keep their lowering.
  Referee: `duckdb/tests/integration/test_wp31_distinct_over_an_inline_query_is_correlated_to_the_patient.py`
  (patients with disjoint values and one with NO rows; the whole answer per patient AND that
  another patient's values are absent; both engines).

- **A `distinct` define is filed as the list it stores (WP-31, 2026-11-29)**: `define "D":
  distinct "Ids"` over an element-rows define lowers to ONE row per patient whose value column
  IS the element list, but the definition-shape inference (`translator.py`) had a branch per
  list-valued operator — element-list union, `intersect` / `except` (FHIR4-67), expand / collapse
  — and none for `distinct`, so the define was filed as element rows and the population projection
  wrapped the stored list a second time: column `[['o1','o2','o3']]`, `"D" contains 'o2'` FALSE,
  `Count(distinct "D")` 1, `First("D")` the whole list — all silent. The three sites now share
  ONE predicate, `_result_is_a_list_value()` (the lowered body is list-returning and is not a row
  query: `SQLSelect`, `SQLSubquery`, or a row-level `SQLUnion` / `SQLExcept` / `SQLIntersect`);
  the element-list union site was widened from the first two types to all five, which its own
  Retrieve guards already rejected. A `distinct` define (function or method form) keeps the
  element type the inference gave (`List<String>`), or takes the element type of its own source
  when the schema knows it (`define "D": distinct Patient.name.given` was filed `Any` / UNKNOWN /
  `has_resource`), and is stored-list + `PATIENT_SCALAR`. Tests:
  `duckdb/tests/integration/test_wp31_distinct_define_stores_its_list.py`.

- **`X.distinct()` is `distinct X` (FHIR4-129, 2026-11-30)**: the method spelling never
  reached the `distinct` lowering at all — `_translate_method_invocation`
  (`expressions/_lists.py`) answered it itself with DuckDB's `ARRAY_DISTINCT(<receiver>)`, so
  an element-rows define (`"Ids".distinct()`, a `LIMIT 1` VARCHAR) and every inline query
  (`([Observation] O return O.id).distinct()`) binder-failed with `array_distinct(VARCHAR)`,
  while a receiver that IS a list was de-duplicated by RAW value comparison instead of CQL
  equality (`{100 'cm', 1 'm'}` stayed two elements, FHIR4-118) with no patient correlation.
  The method spelling now builds the prefix-operator node
  (`DistinctExpression(source=expr.source)`) and hands it to `_translate_distinct_expression` —
  the ONE lowering that owns the define / parameter / null cases, the mechanism choice by
  element type, and the patient correlation — and rejects an argument (the method form takes
  none). Doctrine, same family as `X.first()` / `X.last()` (FHIR4-70) and
  `Patient.ageInYearsAt(asOf)` (WP-29): **a method invocation is an INVOCATION, and dispatch
  must not depend on which spelling the author chose**; when a lowering exists for the
  function form, delegate to it instead of writing a second one. The claim in the older
  Domain-3 entry below ("Fluent-form `X.distinct()` previously lowered to `ARRAY_DISTINCT` …
  fix location `_lists.py:544-545`") was NEVER true of this tree: `git log -S ARRAY_DISTINCT
  -- fhir4ds/cql/translator/expressions/_lists.py` returns only the initial import, i.e. no
  commit ever changed that site, and no commit adds a `"Distinct"` call there. This card is the
  replacement for it. The method-spelled
  define keeps WP-31's shape rule for free (`translator.py`'s distinct-list inference already
  matched `MethodInvocation(method='distinct')`). Referee:
  `duckdb/tests/integration/test_fhir4_129_distinct_method_spelling.py` — per source shape
  (element-rows define, stored-list define, navigation define, literal list, list parameter,
  inline query, inline navigation) the WHOLE answer per patient for both spellings, the two
  spellings' lowered SQL expressions identical, `array_distinct(` absent, and another
  patient's values ABSENT (patients p1/p2/p4 disjoint, p3 with no rows).

- **A single-valued navigation define reference is its navigation in EVERY position (WP-23,
  2026-11-30)**: `define Gen: Patient.gender` is a `String` in CQL (`gender` is 0..1), stored like
  every navigation define as a one-row list. FHIR4-105 decoded a reference to it at three operand
  positions (binary, unary, function arguments); every other position received the stored list —
  `year from "B"` was null for `define "B": Patient.birthDate`, a tuple element answered
  `{"g": ["female"]}`, a query's `let` / `return` carried the list, `First({"Gen"})` answered a
  list, and `sort by "Gen"` was DROPPED without a word. The reference is now decoded ONCE, where
  it is translated: `_translate_identifier` (`expressions/_core.py`) inlines the define's
  navigation body for any non-alias reference whose navigation holds one element
  (`_as_scalar_navigation`, the FHIR4-105 helper), so every position gets what the inline
  `Patient.gender` gets, including positions nobody enumerated. Three COLLECTION consumers resolve
  such a define by metadata before they reach that point (`exists`, `distinct`, the indexer — which
  character-sliced the stored text), so each substitutes the navigation at its own entry
  (`expressions/_lists.py`); and a `sort by` key that names such a define is the navigation
  (`_resolve_sort_expr`, `expressions/_query.py`). Do NOT try to choose by the caller's `usage`:
  value positions and the indexer ask for LIST usage while `exists` / `distinct` / `let` ask for
  SCALAR, so usage cannot tell a value position from a collection consumer. The referee is PARITY,
  not an expectation table: for 88 templates (the card's cases, other positions, list consumers,
  list operators, the FHIR4-105 sites, multi-valued controls) the define spelling answers what the
  inline navigation answers per patient AND lowers to the same SQL, on both engines. One difference
  is pinned, not hidden: `if … then "Gen" else …` projects `AS resource` through the define because
  the define is TYPED `List<Any>` — that is the definition-typing layer, not the reference. NOT
  this card: `Message(Patient.gender, …)` passes a navigation through as a list in the inline
  spelling too (WP-40); an aggregate body over a context navigation raises `Referenced table "P"
  not found` in both spellings; a sort key that is some other unknown identifier is still dropped
  silently. NOT A BUG (a probe of mine carded it as one): a list selector element in SINGLE quotes
  is a String literal — `Combine({'Givens'}, ',')` is `'Givens'` because that selector is the
  one-string list `['Givens']`; a define name in a selector is spelled with DOUBLE quotes
  (`{"Givens"}`), which is the case this card covers. Tests:
  `duckdb/tests/integration/test_wp23_scalar_navigation_define_reference.py`.
- **A query alias that names an ELEMENT has no `patient_id` (WP-25, 2026-11-30)**: a
  query whose single source is a nested query projecting a VALUE is flattened onto the
  nested query's own rows (`(from [Observation] O … return O.valueInteger) N` becomes
  `FROM "Observation" AS O` with `N` bound to the projected element), and the
  context-resource navigation (`Patient.gender`, or a define reference to one) in the
  OUTER `where` / `let` was correlated through `N.patient_id` — no table `N` exists
  there, so DuckDB refused the whole query (`Referenced table "N" not found`) while the
  inner-where and flat forms worked. `_bind_value_projection_alias` now records the
  flattened source's row alias (`SymbolInfo.patient_row_alias`: the inner FROM alias, or
  `"_pt"` when the source cannot supply a patient key) and the `Patient` branch of
  `_core.py::_translate_identifier` correlates through it. The alias-RENAME path (a
  nested source without a retrieve placeholder) makes the alias name the row itself and
  records nothing, so its SQL is unchanged. STILL OPEN with the same root, other sites
  (carded — do not re-file): a RETRIEVE inside the same outer clause still correlates
  through the element alias (WP-43); a query over an ELEMENT source — a list literal, a
  `{ <query> }` selector, a multi-valued navigation — fails the same way (WP-41); a query
  over a set-operation source drops its `where` silently (WP-42). A nested source joined
  with a second source, and a tuple `return` carrying a navigation over a nested source,
  fail through their own lowerings (measured, uncarded at filing). Tests:
  `duckdb/tests/integration/test_wp25_nested_source_context_navigation.py`.
- **The order-vs-hash invariant (FHIR4-123, 2026-11-29)**: any consumer whose
  ANSWER depends on element order — `First`, `Last`, `Tail`, `Take`, `Skip`, the
  indexer, and interval-boundary extraction over a built list — must not depend
  on the output order of a `SELECT DISTINCT` / `GROUP BY` / hash-joined source.
  De-duplication is the likeliest trigger, because `SELECT DISTINCT` has no
  defined order and DuckDB's parallel hash aggregate emits groups in whatever
  order its threads finish. Cite the measured case: the first version of the
  FHIR4-112 fix made `list()` over a DISTINCT source hash-ordered, and `Tail`
  answered py `[1,3]` vs native `[3,2]` on identical data; it was caught by
  `test_list_part2_parity` and fixed by ordering the aggregate's elements —
  measured to touch 0 of 121 corpus aggregates. **This still bites the
  query-`return` form**: `define "Codes": [Observation] O return O.code.coding.code`
  lowers to `(SELECT COALESCE(LIST(value), []) FROM "<distinct source>" WHERE
  ...)` with no `ORDER BY`, so `First("Codes")` measured 6 DIFFERENT answers over
  6 repeats of one query (`threads=1` is deterministic; the default thread pool
  is not, and different patients get different orders inside one result).
  DETECTION HEURISTIC: a `list()` aggregate over a DISTINCT/GROUP BY source with
  no ORDER BY that feeds an order-sensitive operator. **Corpus greenness is not
  evidence here** — a permutation changes a measure's answer only when the
  consumer bound is order-sensitive and its values differ, so the referee is
  cross-engine plus repeated-run comparison (FHIR4-110's content digests exist
  for exactly this purpose). Pin:
  `fhir4ds/cql/duckdb/tests/integration/test_order_hash_invariant_fhir4_123.py`
  (a `threads=1` control that passes, plus a strict `xfail` invariant that
  announces the gap and will fail as XPASS when determinism lands).
- **A list cast as a query source is the source it casts (WP-34 / WP-36,
  2026-11-29)**: where a query takes its source, `X as List<T>` is unwrapped to
  `X` itself, so the cast spelling iterates exactly what the bare reference
  iterates. TWO halves, and neither works alone: (1) the LOWERING — the three
  query-source hooks in `_translate_query` (`expressions/_query.py`; the lines
  reading `self._list_cast_source(X, inline=True)`: single-source, multi-source
  primary, secondary) return the reference for a conforming non-strict cast and a
  typed-null `as` for a non-conforming one; (2) the CLASSIFICATION — a define
  whose single source is a conforming list cast of a define reference gets the
  same `RowShape`/`cql_type` as over the bare reference (`inference.py`, fhir4ds
  lane). Lowering alone turned the plain rows form into "More than one row
  returned by a subquery" and the where-form into a new wrong answer; without it,
  `Count(from ("G" as List<String>) Y return Y)` answered 1 for every patient.
  The same hook closes WP-36 for an INLINE cast source
  (`from (Patient.name.given as List<String>) Y where Y = 'Jane' return Y`
  silently dropped its `where`: the return path recognised list sources BY
  FUNCTION NAME, and the FHIR4-90 lowering is `from_json(fhirpath(…))`, not in
  the list). With `inline=True` the hook unwraps a cast whose left is a
  navigation, decided by `_inline_navigation_conforms_to_list`, so it takes the
  bare navigation's per-element path. `inline=True` is passed ONLY at the
  query-source hooks; an inline cast in an OPERAND position keeps its FHIR4-90
  lowering. OUT OF SCOPE: a multi-source query over two list-valued defines is
  not correlated to the patient (WP-35, fhir4ds lane) — the referee's one strict
  xfail. Tests: `duckdb/tests/integration/test_wp34_query_source_list_cast.py`
  (every pair asserted per patient, empty case included, the rows EXCLUDED
  asserted as well as the rows kept).

- **A list-typed define reference is its list (WP-20, 2026-11-29)**: `X as List<T>`,
  `X is List<T>` and `cast X as List<T>`, where `X` names a define or a list
  parameter, are answered from the reference's DECLARED type. `_list_typed_reference`
  (`expressions/_operators.py`) reads `definition_meta[name].cql_type`, compares it
  with the target, and takes the VALUE by define shape: the one-row lookup for a
  stored list (`define "G": Patient.name.given`), `_multi_row_define_list` for
  element rows (`[Observation] O return O.id`), `_list_operator_full_list_source`
  for a resource define. Conforming: `as` is the list and `is` is
  `<value> IS NOT NULL` — an EMPTY list is not null and IS a `List<T>`, a null list
  is not. Non-conforming: `as` is NULL, `is` is FALSE, `cast` raises. The runtime
  check this replaces re-translated the define's BODY as a scalar (its first
  element), so an empty navigation define answered `is` FALSE and `as` NULL, an
  element-rows define raised "More than one row returned by a subquery", and
  `cast` raised on an empty list. A list consumer (binary operands, unary
  operands, function arguments, `exists`, the indexer) sees `X as List<T>` as `X`
  itself through `_list_cast_source`, so the cast spelling lowers exactly like the
  bare reference (a consumer handed the cast's SQL keyed on its shape and wrapped
  the one-row list lookup into a list of one list); the value node carries
  `result_type`, the marker `_is_list_returning_sql` already reads. DO NOT widen
  `_coerce_query_rows_to_list`'s idempotence guard (`expressions/_utils.py`) to "any
  array projection": a tuple selector lowers to one ARRAY per row, and those rows
  must still be gathered into one list element per row. The first draft of this card
  did, and turned the US-Core NHSNGLYCEMICCONTROL define "SDE Location" into a
  first-row-only scalar subquery (caught by the measure SQL diff; pinned by
  `test_rows_that_each_carry_a_tuple_are_gathered_into_one_list`). `List<Any>`
  keeps the runtime check. NOTE: an untyped `{}` is `List<Any>`, so
  `{} is List<Integer>` is FALSE; the typed forms are what the CQL-05 pins say
  (`({} as List<Integer>) is List<Integer>` is TRUE, `(null as List<Integer>) is
  List<Integer>` is FALSE). A list cast as a QUERY source or a fold source
  (`from ("G" as List<String>) Y …`) is handled where the query takes its source
  — see "A list cast as a query source is the source it casts" above. NOT
  covered: a strict `cast` nested inside a consumer, a library-qualified
  reference. Tests:
  `duckdb/tests/integration/test_wp20_define_reference_list_cast.py`.

- **`Combine` over a navigation reads the navigation's list (WP-26, 2026-11-28)**:
  `Combine(Patient.name.given, ' ')` lowers to the list-returning projection
  `CombineSep(from_json(fhirpath(_pt.patient_resource, 'name.given'), '["VARCHAR"]'), ' ')`,
  and `Combine("Given", ' ')` over `define "Given": Patient.name.given` passes the
  define's one-row lookup AS IT IS — that lookup already is the element list. Before: the
  inline spelling was a typed TranslationError whose premise ("lowered to scalar element
  extraction") had been stale since FHIR4-89, and the reference spelling wrapped the lookup
  into a list of ONE list (`CQL Combine requires List<String> source` at run time). A
  navigation that holds at most ONE element (`Patient.gender`) is a String, not a
  List<String>: it stays a typed translate-time error, decided by the FHIR4-89 typing
  (`_navigation_holds_one_element`) — the FHIR4-91 scalar marker is NOT set for that shape,
  so promoting on the marker alone would turn the type error into the single value. Source
  order in the Combine block of `_translate_function_ref`: the FHIR4-106 multi-row define,
  an inline query (WP-30), a stored-list define (no wrap), a promotable navigation, then the
  rows fallbacks. Tests: `duckdb/tests/integration/test_wp26_combine_navigation_source.py`
  (the spellings sit in SEPARATE libraries: one inline `Combine` used to stop the whole
  library from translating, which would have made the controls fail too). The CQL-12
  HISTORIAN pin `test_cql_string_combine_scalar_fhirpath_source_fails_typed` MOVED and got
  stronger: `Combine(First([Patient]).name.given, '+')` is asserted by VALUE on both
  engines (`'Jane+Ann'`, NULL for a patient without names), and the typed error is still
  pinned for the single-valued navigations (`Patient.gender`, `First([Patient]).gender`) by
  `test_cql_string_combine_single_valued_navigation_fails_typed` — a root that is a
  single-element function result resolves through the same typing.
- **A list operator's inline query source is correlated to the patient (WP-30,
  2026-11-28)**: `Combine([Patient] P return P.id, '|')` wrapped its query source with
  a private rows-to-list helper that copied the UNcorrelated select verbatim, so every
  patient was answered from EVERY patient's rows (`'p2|p1|p3'` for all three patients; a
  male patient answered with the female patient's id) — no error, a wrong answer.
  Combine's query-source argument now goes through `_list_operator_full_list_source`
  (`expressions/_lists.py`), the same correlated per-patient list that
  `Count`/`First`/`Length` build; a later pass rewrites the correlation to the enclosing
  row inside a query (`X.patient_id = O.patient_id`), and a patient-independent source
  (a list-literal query) gets none. Rule: a rows-to-list wrap must never copy a query's
  WHERE without the patient predicate — use the shared materializer, not a private one.
  Still open: the un-parenthesized `Combine(from [Patient] P return P.id, '|')`
  mis-parses (ParserException); the parenthesized spelling is the one that lowers.
  Tests: `duckdb/tests/integration/test_wp30_combine_query_source_correlation.py`.
- **The method spelling of the age operators takes the typed lowering (WP-29,
  2026-11-28)**: `Patient.ageInYearsAt(asOf)` is `AgeInYearsAt(asOf)` (CQL 1.5 §22.21:
  the age of the patient in context), and `_translate_method_invocation`
  (`expressions/_lists.py`) answers it AFTER the function inliner, never before: a library
  may declare its own function of the same name, and the library's definition wins — CMS125,
  the one gated measure that uses the spelling, only works because `USCoreElements`
  declares a fluent `ageInYearsAt(patient, asOf)`. Before this the method spelling fell
  through to a raw UDF call named as written (`ageInYearsAt(<patient>, asOf)`): the right
  number as a VALUE, but a VARCHAR no comparison or arithmetic recognised
  (`Cannot compare values of type VARCHAR and type INTEGER_LITERAL`,
  `+(VARCHAR, INTEGER_LITERAL)`), and `= 40` crashed on a patient whose age is a §22.21
  interval. Now the context-patient receiver lowers exactly like the function form
  (`CalculateAgeInYearsAt(CAST(_pt.birth_date AS VARCHAR), CAST(asOf AS VARCHAR))`), another
  Patient receiver is aged by its own `birthDate`, and `_is_uncertain_between_expr`
  (`_operators.py`) recognises the METHOD spelling too, so arithmetic routes through
  `cqlUncertainAdd`. The `CalculateAgeIn*` family has fixed arities and no registration:
  `CalculateAgeInYearsAt(asOf)` (one argument), `CalculateAgeInDays()` (none) and the
  one-argument FUNCTION form `AgeInYears(birthDate)` are typed `TranslationError`s
  (`_CALCULATE_AGE_OPERATORS`, `_translate_age_function`), raised after the inliner as
  well. `_translate_age_function` / `_translate_age_at_function` take a receiver's birth
  date through `birth_date=`, never through `args`.
- **The age operators take their CQL signatures (WP-27, 2026-11-28)**: CQL 1.5 §22.21
  `AgeInYearsAt(asOf)` has ONE argument — the age of the patient in context at that
  date — and `AgeInYears()` none. The DuckDB UDFs behind them are called
  `AgeInYearsAt(patient_resource, as_of_date)`, and `_translate_age_at_function`
  (`expressions/_functions.py`) took that calling convention for a CQL signature: an
  author's `AgeInYearsAt(Patient.birthDate, @2020)` — the spelling copied from languages
  where the birth date is an argument — handed a DATE where the patient resource was
  expected and answered null for every patient (a crash inside the UDF on the
  Python-supplement engine), and `AgeInYearsAt()` answered null. Both are now typed
  `TranslationError`s naming `CalculateAgeInYearsAt(birthDate, asOf)`. The mirror defect
  was in the method spelling of today's age: `Patient.ageInYears()`
  (`_translate_method_invocation`) passed the receiver — the patient RESOURCE — as the
  birth date; it now lowers exactly like `AgeInYears()`, and a query-alias receiver
  (`P.ageInYears()`) reads `P`'s own `birthDate`. The one-argument method spelling
  `Patient.ageInYearsAt(asOf)` is the WP-29 bullet above. The gated corpora use only
  the valid one-argument function form (161 calls in 98 files) plus that one method call.
  A UDF's parameter list is never evidence of a CQL signature: check Appendix B before
  accepting an argument count. The three neighbours carded as WP-29 — the method spelling
  in a comparison, `CalculateAgeInYearsAt(@d)` with one argument, and
  `AgeInYears(<birthDate>)` — are closed by the WP-29 bullet above.
- **A navigation define reference is the navigation it names (FHIR4-105, 2026-11-28)**: a define
  whose body is a navigation on the context resource is stored like every navigation define, as a
  one-row list — but in CQL it is a LIST only when the FHIR schema makes the path multi-valued.
  `_operators.py::_as_scalar_navigation` asks the schema (`argument_type`, the FHIR4-89 typing) and,
  when the navigation holds at most ONE element (`define Gen: Patient.gender` is a `String`),
  substitutes the define's body at the operand: binary operands, unary operands and function
  arguments lower exactly as the inline spelling (`"Gen" = 'female'` is
  `fhirpath_text(_pt.patient_resource, 'gender') = 'female'`, `Upper("Gen")` is `'FEMALE'`,
  `Coalesce("Gen", 'none')` is a String). Only a navigation of a RESOURCE is substituted: a
  define that merely names an INCLUDED library's define (`define "Initial Population":
  AHA."Is Adults ..."`, the `"SDE Race": SDE."SDE Race"` re-exports — 225 of them in the two DQM
  corpora) is also a `Property`, with the library alias as its source, and is left exactly as it
  was (`_navigation_define_body`); inlining those rewrote the SQL of two measures (CMS135, CMS144)
  and is pinned by `test_a_define_that_only_aliases_an_included_define_is_left_as_it_is`.
  Undecoded, the reference reached every consumer as
  `VARCHAR[]`: `CQLListEqualEq(<list>, 'female')` (`array_length(STRING_LITERAL)`),
  `upper(VARCHAR[])`, and — silently wrong — `CAST(<list> AS VARCHAR)` on the temporal path
  (`"BYear" = @1980-02-29` was FALSE for a patient born that day) and a `Coalesce` that answered a
  list. A list-typed navigation define compared with a single value (`"Given" = 'Jane'`, also
  `!=`, `~`, `!~`, in either order) has no CQL overload and is a typed `TranslationError` at
  translate time that names both operand types (`_reject_list_against_single_value`); nothing is
  rejected when a type is unknown. A list compared with a list is unchanged and IN ORDER for `=` AND
  for `~` (CQL 1.5 and 2.0 Appendix B §10.4: "for each element in the lists, in order, the elements
  are equivalent") — the same elements in another order are NOT equivalent, so never write a test
  that asserts which order a navigation produces. List consumers (`Count`, `exists`, `First`, the
  indexer) keep reading the stored list. NOT covered: other positions (`year from "B"` is a
  `DateComponent`; a tuple element, a `let` or a `sort by` key still carries the list), a navigation
  the schema cannot type from a non-resource root (`First([Patient]).name.family`, `List<Any>`) or
  through a choice element, and the define-reference `as`/`is List<T>` spelling (WP-20).

- **An inline navigation cast to `List<T>` is the list it already is (FHIR4-90,
  2026-11-28)**: `Patient.name.given as List<String>` (and `is List<String>`) is answered
  by the SCHEMA, not at runtime. `_operators.py::_inline_navigation_conforms_to_list` asks
  the library translator's `_navigation_list_element_type` (FHIR4-89) for the navigation's
  element type and compares `List<element>` with the target: a conforming cast is the
  promoted list itself (`_promote_fhirpath_text_list`, the same value the define stores), a
  non-conforming one is NULL, and `is` is a literal Boolean. The previous lowering probed
  the runtime value with `json_extract_string(fhirpath_text(…), '$.resourceType') =
  'List<T>'`: it read the FIRST element as JSON, so the cast crashed the whole population
  query on plain strings (`Invalid Input Error: Malformed JSON … Input: "Jane"`) and, had it
  not crashed, would have answered that first element instead of the list. A single-valued
  or choice-typed navigation has no element type to compare and keeps the previous lowering.
  NOT covered here: the same cast on a DEFINE REFERENCE (`"G" as List<String>` still tests
  the first element — card WP-20), a choice-typed navigation inline
  (`Patient.extension.value as List<String>` — card WP-22), and a resource define
  (`"Obs" as List<FHIR.Observation>` is still a binder error).


- **A Quantity list is aggregated unit-aware, whatever spelling carries its type
  (FHIR4-108, 2026-11-28)**: `_functions.py::_list_element_is_quantity` recognises both
  `List<Quantity>` and `List<FHIR.Quantity>` (definition metadata keeps the authored
  spelling), and the stored-list and element-rows branches of `_translate_aggregate_pre`
  dispatch such defines through `_translate_list_aggregate_dispatch(…, {"Quantity"})` —
  `list_reduce` with `quantityAdd` / `quantityCompare`, converted across units. Excluding
  them (the old `cql_type != "List<Quantity>"` gate) dropped the aggregate onto a SQL ROW
  aggregate over the define's demoted scalar: `SUM(TRY_CAST((SELECT sub.value …) AS DOUBLE))`
  beside the patient column is `Binder Error: column "patient_id" must appear in the GROUP BY
  clause`, and the `FHIR.Quantity` spelling reached `list_min`/`list_max`/`list_sum` over
  Quantity JSON TEXT. A Quantity list must never reach those list aggregates or a row
  aggregate. The dispatch sits AFTER the expand/collapse `from_json` conversion (a
  JSON-array-text value column must be parsed first) and leaves `Count` as it was.
  **A Quantity-typed precomputed column must hold the OBJECT, not a number.** The retrieve
  precompute mapped `Quantity -> fhirpath_number`, which is NULL for a Quantity object on both
  engines, so `[Observation] O return O.valueQuantity as Quantity` answered Count 0 and null
  aggregates SILENTLY (`parse_quantity(CAST(NULL AS VARCHAR))`). `valueQuantity` is now
  overridden to `fhirpath_text` in `precomputed_path_udf_overrides` of BOTH
  `fhir_type_mappings.json` copies (the versioned schema and the legacy `resources/fhir/r4`),
  the file's existing mechanism; the general `Quantity -> fhirpath_number` mapping is
  unchanged, and `get_udf_for_element` still uses it outside the precompute — measure before
  changing it. TRAP: a multi-path precomputed column is registered under the JOINED string of
  its paths (`cte_builder.py`), which `ColumnRegistry.lookup` never matches, so such a column
  is dead and navigation falls back to `fhirpath_text` — a coincident `.value` consumer made
  the cast above look correct in an earlier probe. Tests:
  `duckdb/tests/integration/test_fhir4_108_quantity_list_aggregates.py`.

- **A filtered navigation is ONE navigation (FHIR4-107, 2026-11-28)**: a query
  whose only clause is a `where` over a navigation — the every-day
  `Patient.extension.where(url = '…').value` — lowers to ONE FHIRPath call on the
  resource the navigation starts from,
  `fhirpath_text(_pt.patient_resource, 'extension.where(url = ''…'').value')`
  (`PropertyMixin._filtered_navigation`, `expressions/_property.py`). It must never
  be lowered to a per-element list whose alias-less criterion becomes a bare SQL
  column (`Binder Error: Referenced column "url" not found`, in a define body just
  as much as inline), nor to a filter applied AFTER taking the first element (the
  alias spelling `Patient.extension E where E.url = '…'` answered with the FIRST
  extension whenever ANY matched). Recognised predicates: `=`/`!=`/`<>` with the
  literal on either side, `and`/`or`, `not` (rewritten — the engine answers EMPTY
  for `not` inside `where`) and `~`/`!~` (FHIR4-111, see the bullet below).
  Everything after the query is folded into the same call (`.value`, `.url`,
  `.exists()`, `.select(<field>)`); `First`/`Last`/`first()`/`last()` become
  `.first()`/`.last()`; `Count`/`count()` become `ARRAY_LENGTH(fhirpath(…))`; and
  the method spelling `X.exists()` (previously an SQL function literally named
  `exists`) is `fhirpath_bool(…, '….exists()')` for ANY navigation. Conventions
  unchanged: a by-URL `.value` is the SCALAR first match (NULL when absent) because
  `translator.py` keeps `extension.where(…).value` scalar, and so are the CHOICE
  tails `.valueCode`/`.valueString`/… (FHIR4-111 item 5); other tails are stored
  lists. Every spelling of the same filter must agree — the bare query as a define
  body and a query with a `return` clause followed by more navigation are covered by
  FHIR4-111.

- **A filtered navigation is ONE navigation, in EVERY spelling (FHIR4-111, 2026-11-28)**:
  the six shapes FHIR4-107 left on the step-by-step lowering are closed, and each one had the
  same failure — a criterion or projection resolved as a bare SQL column, or a scalar-looking
  answer produced by a list-typed lowering. Referees for all six:
  `duckdb/tests/integration/test_fhir4_111_filtered_navigation_holes.py` (values through the
  define body, the inline expression and the `extension E where E.url = …` alias spelling, on
  both engines, for a patient whose FIRST extension carries a different url, plus the SQL SHAPE
  of the define-body CTEs).
  1. A BARE filtered navigation as a define body (`define X: Patient.extension.where(url = '…')`)
     fuses in `_translate_query` (`_filtered_navigation_list`), and the define is filed as a
     STORED LIST (`filtered_navigation_list` marker → `_definition_is_navigation_list`), the
     same shape as `Patient.name.given`. It used to be a row query whose criterion was a bare
     column, and whose alias spelling answered the WHOLE collection whenever the first element
     matched.
  2. `.first()`/`.last()`/`.singletonFrom()` count as ELEMENT SELECTORS
     (`_utils._navigation_source_is_single_element`, `inference._source_collection`), and **the
     TAIL's cardinality then decides the shape** (`_utils._navigation_tail_is_multi_valued`):
     `…where(url = '…').first().url` is the SCALAR url (Extension.url is 0..1),
     `First(Patient.name).family` is the SCALAR `'Montavon'` (HumanName.family 0..1), and
     `First(Patient.name).given` / `Patient.name[0].given` stay the LIST `['Joel','Jim']`
     (HumanName.given 0..*). Both consumers of the marker consult it —
     `_property.py::_scalar_navigation_projection` (shape) and
     `inference.py::_single_element_cql_type` (typing), so the metadata cannot contradict the
     value. THE SELECTOR DOES NOT DECIDE THE SHAPE: collapsing a 0..* tail loses elements
     silently, which is why an UNKNOWN tail PRESERVES the list. Two metadata sources answer:
     `FHIRSchemaRegistry.is_multi_valued_element` (complete for RESOURCES, prefix-walked, so it
     owns multi-segment tails such as `First([Patient]).name.family`, and `"Rows"[1].id` via the
     define's `Retrieve` type) and `translator/datatype_cardinality.py` +
     `resources/fhir/r4/datatype_cardinality.json` for COMPLEX-DATATYPE elements, which the
     registry cannot answer because its element tables are built from resource
     StructureDefinitions only (`HumanName.given` has no entry there). That table is generated
     from the FHIR R4 4.0.1 datatype StructureDefinitions vendored at
     `fhir4ds/operations/resources/schemas/datatypes/` — it is a STOPGAP, and teaching the schema
     registry to load datatype StructureDefinitions (so the table is derived, not committed) is
     its own card. A define reference is resolved to its BODY for this question only
     (`First("Names").given` must ask HumanName, not the define's honest `List<Any>`), which is
     what keeps `First("Bare").url` scalar. RECORDED BOUNDARY: a DEEPER datatype tail cannot be
     stepped (`First(Patient.address).period.start` answers the LIST `['2020-01-01']`, since the
     table stops at the first level and the conservative default applies) — the same follow-up
     card should walk `path2Type.json` to close it.
  3. `.select(<field>)` folds into the same navigation (`_filtered_navigation`'s wrapper loop
     handles `select` alongside `first`/`last`), so it reaches every consumer — property tail,
     `exists`, `count`, the list form. Lowered separately it was `LIST_SELECT(<list>, value)`
     with `value` as a bare column. Only a plain field path is rendered; anything else keeps
     the previous lowering.
  4. A navigation over a LIST VALUE is re-serialised, not handed to `fhirpath` raw:
     `(… return E.value).value` was `fhirpath(VARCHAR[], 'value')`, which does not even bind
     (`No function matches … fhirpath(VARCHAR[], VARCHAR)`). `_flatten_fhirpath_source` wraps a
     BARE DuckDB-list source via `_json_array_text_from_list_values`, which embeds each element
     verbatim when it already parses as JSON and JSON-encodes it otherwise — a list of nodes
     carries JSON TEXTS, a `list_transform` over primitive accessors carries RAW text, and the
     previous plain concatenation silently produced invalid JSON for the latter. NARROWING
     THAT MATTERS: the source must be a bare list EXPRESSION. A list-valued SUBQUERY is
     excluded on purpose — `encounterDiagnosis().code in <valueset>` (CMS190) unnests the
     returned Conditions element by element, and re-serialising it replaced that lowering and
     dropped CMS190 100% → 95.2% (so did CMS0334/CMS1218/CMS506). A query define whose value
     is a list still keeps its pre-existing `PATIENT_MULTI_VALUE` metadata, which nests the
     list once at the population surface; that is a separate card's shape question.
  5. `.valueCode`/`.valueString`/… are the SAME element as `.value` on the same matched
     extension, so `translator.py`'s scalar exemption covers the choice tails, not just
     `extension.where(…).value`. Filed as lists they made every predicate silently FALSE:
     `extension.where(url = '…').valueCode = 'c1'` compared a `List<Any>` with a String for a
     patient whose stored value WAS `c1`. The scalar path types them `Any` + `has_resource`
     exactly like `.value`, so no Boolean-typed define appears (the FHIR4-104 encoding
     hazard); the corpus digest is unchanged because no measure uses `extension.where(`.
  6. `~`/`!~` predicates are rendered. FHIRPath `~` is case-insensitive but does NOT normalize
     whitespace, while CQL string equivalence does (`trim(regexp_replace(lower(x), '\s+', ' '))`),
     so the field is rendered through the two normalizations FHIRPath can express
     (`replaceMatches('\s+', ' ').trim()`) and the operator supplies the case folding. Only
     STRING literals are rendered (CQL's Quantity/Code `~` signatures have no FHIRPath
     equivalent); a non-string field compared with a string literal follows FHIRPath (empty →
     no match) where CQL would compare the transported text.
  Note the function-form `Count(<filtered>.select(…))` still needs `_functions.py`'s
  `_translate_aggregate_pre` gate to accept the wrapper (it only fuses a bare `Query`); the
  method form `….select(…).count()` works. `_functions.py` is another lane's file.
  Referees measured on the final tree: `-k "fhir4_ or list or query or property"` **665
  passed / 5 skipped / 1 xfail** (one more test than before this card — its own — and zero
  churn from the tail-cardinality rule); `cql/tests/unit` + `cql/tests/translator` 2286; the
  FHIR4-107/111 + 70/81/91/101 + `test_list_part2_parity` referee set **127 passed**; DQM
  qi-core-2025 47/47 and us-core-2025 74/74 at 100%; 121-measure population-SQL content
  digest (CTE-order-normalised, `PYTHONHASHSEED=0`) **0 measures changed**, re-taken after
  the tail-cardinality rule landed. MEASUREMENT
  NOTE: that corpus evidence is VACUOUS for these six shapes — grep finds ZERO
  `extension.where(` and ZERO `.select(` in either corpus (the only `extension E where`
  spellings are two commented-out lines in `Harm.cql`), so the gates prove no regression,
  never coverage. Two of them DID catch a real regression during development (the
  un-narrowed item-4 wrap), which is what a no-regression gate is for.

- **A retrieve is a table, not a list (FHIR4-78, 2026-11-27)**: a retrieve, or a define of
  retrieves, used as a source of a multi-source aggregate becomes the patient's own resources
  as JSON text (`unnest((SELECT COALESCE(list_transform(list(<row>.resource), e -> CAST(e AS
  VARCHAR)), []) FROM <retrieve CTE> AS <row> WHERE <row>.patient_id = _pt.patient_id))`),
  exactly as in the single-source fold. The multi-source lowering wrapped every non-list source
  in a single-element array, so the table reference landed inside a list and the fold was a
  binder error. Property access on such an element routes through `fhirpath_text`.
  A LIST-valued define is the OTHER shape and contributes per ELEMENT — see FHIR4-86/87 below.
- **A fold source is classified by its DEFINE's metadata, never by its SQL text (FHIR4-86/87,
  2026-11-27)**: `expressions/_query.py::_fold_source_element_sql` is the ONE decision both
  fold lowerings use (the single-source working table and the multi-source cross join). It is
  keyed on `DefinitionMeta`, the single discriminator (CQL-18 doctrine): `has_resource` -> the
  patient's resources as JSON text, one element per resource (FHIR4-78); `stores_list_value`
  -> the define's value column IS the element list (static lists, `{} as List<T>`, navigation
  defines such as `Patient.name.given`); otherwise a list-valued define (a query define,
  `PATIENT_MULTI_VALUE`) -> one element per value ROW. Reading every definition CTE as
  `(patient_id, resource)` rows made `define "L": {1, 2, 3, 4, 5, 6}` +
  `define "R": "L" N aggregate A starting 0.5: A + 1` a Binder Error
  (`Referenced table "N" not found` — DuckDB's message for a missing COLUMN, not a missing
  table), and in a multi-source fold it wrapped a list-valued define as ONE element, so the
  cross join ran once per patient instead of once per element: a plausible number over the
  wrong multiplicity, which is worse than an error. The helper resolves the definition through
  ONE derived-table wrapper because the query layer unnest-expands a stored-list source when the
  query has a `where`/`return` clause; the fold then applies the query's own `where` to the
  ELEMENTS (`_plan_where`), and `where_is_reapplied` refuses to claim a source select whose
  `where` is not that predicate (dropping it would change an answer instead of failing).
  `distinct`, `sort by`, `let`, quantities, strings, empty lists and resource defines all keep
  working. Tests: `duckdb/tests/integration/test_fhir4_86_define_fold_source.py`,
  `test_fhir4_87_multi_source_list_define.py`.
- **A list source gets no patient-id correlation, and an aggregate gets no EXISTS wrapper
  (FHIR4-98, 2026-11-27)**: the multi-source query handler builds `<secondary>.patient_id =
  <primary alias>.patient_id` predicates for its sources and, when there is no `return` clause,
  an `EXISTS (SELECT 1 FROM <secondaries> …)` filter over the PRIMARY. Both were gated on
  `isinstance(ast, ListExpression)` — a list LITERAL — so a list-valued DEFINE got the predicate
  even though its alias names the unnested ELEMENT, and an AGGREGATE query got the wrapper even
  though the fold cross-joins the sources itself. Over an INCLUDED list define
  (`from Base."Nums" N, [Condition] C aggregate A starting 0: A + N`) that read
  `Binder Error: Referenced table "N" not found`; and because the single-source rows-source
  preparation block also ran for multi-source queries, it pushed the wrapper's WHERE into the
  primary's derived subquery IN PLACE — the same object held in `_multi_source_info` — so the
  fold could no longer recognise a definition table (the sibling symptom there is
  `Subquery returns 2 columns`). `_source_contributes_a_list` (`_query.py`, DefinitionMeta
  keyed: `stores_list_value`) now decides, and it is consulted for AGGREGATE queries only, so
  non-aggregate multi-source queries keep their previous SQL byte for byte (their
  tuple-existence EXISTS filter binds for a local define and stays as it was). Two retrieves
  keep their correlation — dropping it would cross patients. Tests:
  `duckdb/tests/integration/test_fhir4_98_included_list_define_fold.py`.
  RESOLVED since this note was written — the first two items below are FHIR4-96 and FHIR4-97
  (2026-11-28). Both were a source being shaped as a ROW when it was a LIST, and both are now
  fixed; the third is genuinely separate and remains open.

  * A multi-source QUERY over list sources (`define "M": from ({1,2,3}) A, ({4,5,6}) B
    return A + B`) did not translate. THREE layers each assumed a query source is a row
    table: the multi-source branch put the unnested list straight into the FROM
    (`FROM unnest([1,2,3]) AS A`), which in DuckDB makes `A` a `STRUCT(unnest INTEGER)` — a
    column called `unnest`, not a table alias — so every `A.<something>` failed, including
    `A.patient_id`; a SECONDARY alias was registered without its source AST while the primary
    got one, so `return A + B` spelled `A` as the element and `B` as `B.resource` in one
    query; and `cte_manager._add_patient_id` took the patient key from the FIRST from-alias,
    which a list source does not have. `_element_source_item` now binds each element source as
    `(SELECT unnest AS <alias> FROM unnest(<arr>)) AS <alias>` (and the stored-list define
    form keeps the patient key so correlation still binds), a `stores_list_value` define is
    read as its ELEMENTS rather than as one row (it used to answer the concatenated list — a
    silent wrong multiplicity), and `_derived_from_is_patient_independent` extends the
    existing patient-independent doctrine to an unnest element source. Note the tuple branch
    had ALWAYS wrapped the source correctly: two paths of one branch disagreed, which is why
    the bug looked like a correlation problem.
  * A nested INLINE query as the single fold source (`([Condition] C return C.id) X
    aggregate A starting 0: A + 1`) correlated to the aggregate's alias `X` instead of the
    projection's own FROM alias (`Referenced table "X" not found`). The fold's rows→list
    coercion passed the QUERY alias while the projection's rows come from `C`; `X` names the
    query's RESULT and is not in scope inside the element list. `_row_source_alias` now reads
    the alias the select's rows actually answer to (`from_clause.alias`), matching what the
    multi-column-rows branch always did.
  * An INCLUDED ROWS define as a fold source
  (`from Base."Obs" O, [Condition] C aggregate A starting 0: A + 1`) fails with
  `Referenced column "Observation" not found in FROM clause` while its local spelling works
  (`from "O2" O, …` → 2) — the include path's retrieve-define source, not the list discriminator.
- **Every PER-PATIENT source of a multi-source query is tied to one patient (WP-35,
  2026-11-28)**: `from "G" Y, "Ids" Z return Y` with `define "G": Patient.name.given` (a
  stored-list navigation define) and `define "Ids": ([Condition] C return C.id)` (an
  element-rows define) must emit `Z.patient_id = Y.patient_id`. It did not: FHIR4-96's
  `_element_source_item` made the primary's alias look like a pure ELEMENT, and the
  correlation loop's "the primary supplies patient_id, so skip it" rule then skipped the tie
  for EVERY source it considered a list — including that one, whose element item keeps
  `__src.patient_id` precisely so the correlation binds. Measured consequence: the parent
  `be0dedff2c0` emitted both predicates; FHIR4-96 emitted only `Z.patient_id = _pt.patient_id`
  (loud: "More than one row returned by a subquery"); FHIR4-92's `PATIENT_MULTI_VALUE` +
  `SELECT DISTINCT` projection turned it into a SILENT cross-patient answer (`p1` and `p3`
  both answered `['Ann','Jane','Zoe']`). The gate is now "does the source expose a
  `patient_id` column": a ROWS source does, an ELEMENT source does only when
  `_element_source_item` kept the key (its second return value), and a list LITERAL never
  does. EVERY key-carrying source is tied to the FIRST one (the primary when it has a key),
  so the rows x rows shape is byte-identical: 125 of the 129 non-lateral CROSS JOINs in the
  two DQM corpora tie their sources at the top of the owning WHERE and 4 tie each source to
  the outer query's alias inside its EXISTS — no measure writes a multi-source query over
  LIST sources, so this is a LATENT leak in the corpus and the 121-measure digest is
  unchanged.
  THE REFEREE LESSON (why the defect survived its own card): `test_fhir4_96_multi_source_
  list_query.py` DID cover two stored-list define sources, but both were PATIENT-INDEPENDENT
  literals (`{1,2,3}` / `{4,5,6}`), so the sources could not disagree about which patient
  they belong to and the test passed with the tie gone. It was VACUOUS for this property: it
  covered the SHAPE and was blind to the CORRELATION. Its per-patient case now pairs the
  navigation define with the element-rows define and asserts the EXCLUDED rows;
  `test_wp35_multi_source_patient_correlation.py` is the referee (both source orders, two
  navigation defines, a where clause, the SQL shape, and a list-literal control — red on
  `a7c8fc41463`, `496be0ee272` and `16b966fc64c`). When writing a correlation test: give
  every patient DISJOINT values, assert the whole answer per patient, and assert that
  another patient's values are ABSENT; a one-patient fixture or a subset assertion cannot see
  a cross product at all.
  The sibling gap on the LIST consumers of an INLINE multi-source query (`Count`/`First` over
  `from "G" Y, "Ids" Z return Y`) is FIXED — see the FHIR4-125 bullet below. The TUPLE branch
  (a multi-source query with NO `return` clause over list sources) now receives
  the source tie too — `from "G" Y, "G2" W` went from 6 crossed pairs per patient to 3 — but
  its `list(...)` subquery is still not correlated to `_pt`, so every patient still answers
  every patient's tuples. That is the same `PATIENT_SCALAR` outer-correlation seam the
  parent commit closed with a wrapper, NOT the source tie; do not build the outer correlation
  into the tuple branch without checking that `_pt` is in scope where that branch is emitted.
- **A list consumer of an INLINE multi-source query reads the row's ELEMENT, not its patient
  key (FHIR4-125, 2026-11-29)**: a multi-source query's `return` materializes its rows as
  `(patient_id, <value>)` (`expressions/_query.py`, the `_multi_return_sql` branch — patient_id
  FIRST, because that is what `cte_manager._add_patient_id` prepends everywhere else), and every
  list consumer then REBUILDS its own element list out of that shape. Two rebuilds assumed a
  single-column projection: `_utils._coerce_query_rows_to_list` projected `columns[0]` and
  DROPPED the other columns (so `Count(from "G" Y, "Ids" Z return Y)` answered 1 for a patient
  with two names — the "list" was the patient's own deduplicated patient id), and
  `_lists._translate_first_last_with_window` rebuilt its select from the source's
  `FROM`/`WHERE` only, dropping the JOIN list while its correlation predicate stayed in the
  WHERE (`Binder Error: Referenced table "Z" not found`), then read `<alias>.resource` for its
  tie-breaker, which an element row does not have. The rule is now ONE predicate,
  `_utils._row_element_column`: with ≥2 columns the element is the one that is not a
  `patient_id` column (`columns[0]` is only the element while the select is single-column);
  `_translate_first_last_with_window` additionally carries `joins` through and tie-breaks on
  the element EXPRESSION. `First`/`Last` over a multi-source query of two RETRIEVES was the
  same dropped-JOIN defect and works for the same reason. Referee:
  `duckdb/tests/integration/test_fhir4_125_inline_multi_source_list_consumers.py` (inline ==
  NAMED define per patient, disjoint per-patient values, the EXCLUDED values asserted, the
  empty patient, the SQL shape, and the WP-35 list-literal control — 4 of its 6 tests red on
  `3433120225a`). STILL BROKEN, and NOT this card (each reproduces before and after, in
  `_functions.py` — another lane's file — or in the outer-correlation seam above):
  `Length`/`Tail`/`Take` project `columns[0] AS _val` (`_functions._wrap_list_aggregate`),
  `Min`/`Max`/`Sum`/`Avg` do the same AND aggregate without any patient correlation
  (`_lists.py`'s aggregate-over-query branch has the column bug but its correlation gap is the
  seam), `Skip`/`Take`/`IndexOf`/`Combine` on the inline spelling mis-parse the second ARGUMENT
  as a third query source (`CROSS JOIN 1 AS` → ParserException), `singleton from` feeds a
  2-column subquery to a scalar consumer, and `Distinct` reaches the right element but the
  define wrap still nests it once and does not correlate it. Do NOT fix the column half alone
  where the correlation half is missing: it turns an obvious patient-id answer into a
  plausible cross-patient one.
- **A fold's `let` and `where` apply to the source rows, not to the list (FHIR4-77,
  2026-11-27)**: each `let` of an aggregate is computed in its own derived-table level over
  the cross-joined sources (`__l0` … `__lN`); earlier lets are visible to later lets and to the
  `where`. The values travel in the working table (one `__cN` column per let) and the body reads
  them as plain columns. A `where` on a SINGLE-source fold filters the elements inside the items
  subquery and is never pushed into an unnest-only derived table (DuckDB rejects
  `SELECT unnest(…) AS X WHERE X > 1`). Before this a multi-source `let N: X * 2` was a Binder
  Error (`Referenced column "X" not found`), a single-source let bound the name to the WHOLE
  source list, and a single-source `where` over a list literal did not bind. Folds without a
  `let` keep their previous SQL byte for byte.
  CORRECTED 2026-11-27 (FHIR4-88 was filed on the note below and the note was wrong): the CQL
  grammar makes `aggregateClause` and `returnClause` ALTERNATIVES and puts `sortClause` AFTER
  them (`query : sourceClause letClause? queryInclusionClause* whereClause?
  (aggregateClause | returnClause)? sortClause?`, identical in 1.5.0 and 2.0.0 R2), so
  `sort by`/`return` BEFORE `aggregate` is NOT spec-legal and a ParseError is correct. 192
  permutations of {let, where, sort by, return} before `aggregate` all parse on HEAD apart from
  the `starting <number>: <number>` shape, which was FHIR4-85's Ratio greediness (fixed in
  9cd012f0a5a) wearing a `sort by`. The grammar-legal order works today:
  `from (...) A, (...) B aggregate R starting 0: R + A sort by R`.
  DECIDED 2026-11-27 (FHIR4-93, Joel): this parser is MORE PERMISSIVE than the grammar — it
  accepts `return … aggregate` (the grammar makes `aggregateClause` and `returnClause`
  ALTERNATIVES) and `sort by` in any position (the grammar puts `sortClause` last) — and that
  permissiveness is INTENTIONAL, not an oversight. Tightening would be spec-correct but is a
  ONE-WAY break for any CQL in the wild leaning on the spelling, and nothing in our corpora
  needs the strictness. Pinned by `fhir4ds/cql/tests/unit/test_parser_permissiveness_pin.py`,
  which also pins the grammar-legal spellings so a tightening has an alternative to point
  callers at: change the decision and that file together, never delete the tests to go green.
  Being lenient about CLAUSE ORDER is not leniency about syntax: malformed folds still raise.
  RESOLVED (FHIR4-92, 2026-11-28): a list-valued query was lowered to a SCALAR
  subquery by `cte_manager`'s scalar path, so any list with more than one element was
  `More than one row returned by a subquery used as an expression` — the plain literal
  form (`from ({3,1,2}) D return D`) while the expression form (`return all D * 10`) was
  fine. The cause was ONE shape decision (`_infer_row_shape`: a bare-alias `return`
  inherited the LIST source's own "one list per patient" shape instead of one row per
  element), not `_derived_from_is_patient_independent`; see "A bare-alias `return` over a
  LIST source is one row per ELEMENT" below.
- **The indexer over a define alias reads the define's whole list (FHIR4-81,
  2026-11-27)**: `_translate_indexer_expression` (`expressions/_lists.py`)
  must materialize the source before `LIST_EXTRACT`, exactly where the
  element-rows gate already sat (`meta.shape == RESOURCE_ROWS`): an
  element-rows, resource-rows or inline-query source goes through
  `_list_operator_full_list_source` (the same per-patient list
  Tail/Take/Skip/Length use), and a stored-list define whose element type is
  known (`List<T>`, T != Any) or whose body is not a navigation `Property`
  is indexed in its CTE value column
  (`_stored_list_define_is_a_list`). Indexing the demoted scalar
  (`(SELECT sub.value ... LIMIT 1)`) character-slices the first element
  (`{'abc','d'}[1]` answered 'b') or raises "More than one row returned by a
  subquery". Literal Strings and scalar String-valued defines keep the public
  `Indexer` macro — `_is_string_index_source` is unchanged and
  `test_cql_string_indexer_over_scalar_string_define` pins it.
  RESOLVED for navigation defines by FHIR4-89 (4cd9420f5ab), 2026-11-27: a
  stored-list navigation define now carries its element type
  (`define Given: Patient.name.given` is `List<String>`), so `Given[0]` is
  **'Joel'**, not 'J', and the element-type branch above claims it.
  CLOSED by FHIR4-101 (2026-11-27): the `body is not Property` half turned out
  to be the DEFECT, not a guard. The classes typing still leaves `List<Any>` —
  an untypeable chain and a single-valued navigation — fell through to
  `Indexer(array_extract(value, 1), i)` and answered a CHARACTER:
  `define Fam: First([Patient]).name.family` → `Fam[0]` 'M' (now **'Montavon'**),
  `define Flag: Patient.active` → 't' (now **'true'**),
  `define ExtV: Patient.extension.value` → 'h' (now **'hello'**). The feared
  binder error does not exist: the value column holds a list, so `LIST_EXTRACT`
  reads element i+1 and out-of-range/negative indexes stay NULL. `Fam` IS the
  FHIR4-89 sibling `Patient.name.family` (0..1 in R4, flattened through the
  repeated `name`), which is already `List<String>` — so the list reading is the
  consistent one. `_stored_list_define_is_a_list` now claims every stored-list
  define whose body it can see; a NO-BODY define keeps the string Indexer.
  A genuine scalar String define never reaches it and keeps the character
  Indexer (`'Montavon'[1]` is still 'o'). Pinned by
  `duckdb/tests/integration/test_fhir4_101_stored_list_indexer.py` (values AND
  SQL shape, both engines) and by the re-pinned
  `test_cql_string_indexer_over_scalar_string_define` /
  `test_stored_list_define_classifier`.
  The `bare in ("Any", "List<Any>")` arm of `_is_string_index_source` is now
  unreachable in every shape probed (matrix + 5 constructed Any-typed scalar
  spellings); it is kept as the null-safe fallback for an Any-typed NON-stored
  scalar, not deleted on "could not construct it".

- **A navigation over a SINGLE element is a SCALAR (FHIR4-91, 2026-11-27)**: the indexer
  answers one element (CQL 1.5 §17.6 `Indexer(source List<T>, index Integer) T`), so
  `"Rows"[1].id` is the id of ONE resource — the same cardinality class as
  `First(X).id`, `Last(X).id` and `(singleton from X).id`, and `"Given"[0]` itself. Several
  layers assumed "navigation/indexer body ⇒ multi-valued FHIR element" and mistyped all of
  them, and the value looked right (`'c2'`) inside a one-element list, which is how it hid:
  `translator.py`'s define-materialisation heuristic rewraps any define whose body is a bare
  2-arg `fhirpath_text` as the list projection `from_json(fhirpath(...), '["VARCHAR"]')`
  (`List<Any>` + `DefinitionMeta.stores_list_value`); `_promote_fhirpath_text_list` did the
  same to list-operator operands (`Length("Rows"[1].id)` was the list length 1, not 2); and
  the FHIR4-72 correlated-list hoist moved the operand into a value CTE typed `List<Any>`,
  which routed `"Rows"[1].id = 'c2'` to the LIST equality macro over a VARCHAR
  (`BinderException: array_length(VARCHAR)`). A FIRST, PARTIAL fix repaired only the
  projected VALUE (and hid it from the heuristic with a `CAST(... AS VARCHAR)`); the ALIAS
  still answered a list, because the layer that decides is the META:
  `_list_operator_source_is_retrieve_shaped` treats a `has_resource` define as a rows source
  and materializes its value column as a per-patient LIST, so `Length(<alias of X[0]>)` was 1
  while `Length(<inline>)` was 2. THE LESSON: assert the CONSUMER side (Length/First/Last/
  singleton-from/Distinct/IndexOf/Count/=/Upper over the alias), not just the projection — a
  projection-only test passes a half fix.
  ONE predicate, `_utils.py::_navigation_source_is_single_element` (Indexer, First, Last,
  `singleton from`, `SingletonFrom`), is the single definition of the class, and TWO layers
  consume it: `_property.py::_scalar_navigation_projection` MARKS the scalar accessor
  (`node.scalar_navigation = True`, honoured by the define-materialisation gate,
  `_promote_fhirpath_text_list` and the FHIR4-72 hoist), and
  `inference.py::_single_element_cql_type` types the define as its ELEMENT (`String` for
  `.id`, `Integer` for an indexed integer list, the FHIR type for a resource element) with
  `shape = PATIENT_SCALAR` — so `cql_type`/`stores_list_value`/`has_resource` are right for
  every META-consulting consumer. No value reshaping is done: the `CAST(... AS VARCHAR)`
  workaround from the partial fix is DELETED (one mechanism, not two). An UNTYPED list
  source (`define Lit: ({'c2'}) X` is filed `List<Any>` by the query-list branch) is typed by
  asking its BODY before giving up, so `Lit[0]` is still `String`.
  NOT this card, and do NOT "fix" it by relaxing single-element detection: `_is_list_typed_ast`
  must NOT blanket-return False for `singleton from <List<List<T>>>` (it is a list — the
  clinical `(singleton from { { "Code A" } }) ~ (… "Code B")` transport case depends on it).
  Referees on the completed tree: 121-measure population-SQL digest diff (qi-core-2025 47 +
  us-core-2025 74, `PYTHONHASHSEED=0`, CTE-order-normalised) = **0 content diffs, 0 size
  changes**; DQM qi-core-2025 47/47 and us-core-2025 74/74 at 100%. The only defines in
  either corpus whose AST matches the class are CMS122 "Lowest Glycemic Status Assessment
  Reading on Most Recent Day", CMS128 "IPSD" and CMS137 "First SUD Episode During Measurement
  Period" (plus duplicate library versions) — every one is a `First(<query> return {tuple})`
  whose accessor lowers to `json_extract_string`, never a bare `fhirpath_text`, which is why
  the corpus cannot move.
  Tests: `duckdb/tests/integration/test_fhir4_91_indexer_scalar_result.py` (both spellings;
  the DUCKDB COLUMN TYPE and the definition META as shape assertions; and the CONSUMER
  matrix over an alias — Length alias == Length inline, First/Last/singleton-from over
  `{ alias }`, `Count(Distinct({alias}))`, `IndexOf({alias}, …)`, `Count({alias})`,
  `alias = 'c2'`, `Upper(alias)`).

- **A fold's accumulator is typed by its starting value (FHIR4-76, 2026-11-27)**: the
  anchor of a fold's working table is `CAST(<starting value> AS T)` with T from the
  CQL type of the starting value (`expressions/_utils.py::_fold_accumulator_sql_type`:
  Integer -> INTEGER, Long -> BIGINT, Decimal -> DECIMAL(38,8), String/Date/DateTime/
  Time -> VARCHAR, Boolean -> BOOLEAN; an integral start whose body is statically Long
  or Decimal is widened). Every step's result is cast back to T, so the first shape
  (every multi-source start cast to BIGINT; a single-source accumulator carried
  inside the ELEMENT list through `list_reduce`) truncated or rounded each step:
  `starting 0.5` with `R + 1` answered 7, `starting 0` with `R + 0.5` answered 6,
  Integer and Long overflow raised instead of answering null, and String, Boolean and
  Date starts did not bind. Every fold now uses the working table
  (`_fold_sql`) — including a fold WITHOUT a starting value, whose accumulator is
  typed from its BODY (FHIR4-84, see below). The element the
  body reads is a plain column (`__fold.__cur`), which is what keeps `TRY(...)` and
  numeric typing in the body. A Quantity starting value is not supported (the `+`
  dispatch lowers it to `dateAddQuantity` and answers null). Tests:
  `duckdb/tests/integration/test_fhir4_76_scalar_starting_value.py`.
- **A fold with NO starting value starts from null, typed from its BODY (FHIR4-84,
  2026-11-27)**: CQL 1.5 §Aggregate Queries — "if no starting clause is specified, the
  aggregation result is initially null", which is why the spec's own no-start example is
  `aggregate Result: Coalesce(Result, 1) * Num`; the official fixture
  `AggregateEmptySourceNoStart` answers null, not the body's zero. So the anchor is a
  typed NULL and the type comes from `_fold_body_cql_type` (the translator's static
  inference, NOT `infer_cql_type_compat`, whose missing Coalesce rule answers Any for the
  canonical shape) through `_fold_body_accumulator_sql_type`. That inference failing
  (unknown/Any body, no source alias) keeps the pre-FHIR4-84 `list_reduce` lowering. Two
  defects this closed: the no-start fold was the last one on `list_reduce`, whose
  accumulator lives INSIDE the element list and so was cast to the ELEMENT type on every
  step (`Coalesce(R, 0.0) + 0.5` over `{1,2,3}` answered 0 where `starting 0.0` answers
  1.5; a Decimal body over Integer elements, a Long body answered as INTEGER, a Boolean
  body as 1, a Quantity accumulator as NULL, a list accumulator a binder error), and its
  `let` was translated against the WHOLE source list (binder error). The multi-source
  no-start anchor had the sibling defect — a fixed `CAST(NULL AS BIGINT)` — and now takes
  the body type too. A no-start fold that answers null is CORRECT when the body does not
  normalise the null: it equals the same fold with `starting (null as T)`. Do not "fix"
  that to zero-init, and do not pin the population-surface reading of it (a null
  accumulator reads FALSE at Boolean population membership, by the standing null→FALSE rule).
  Tests: `duckdb/tests/integration/test_fhir4_84_no_start_fold.py` (every case asserts
  the VALUE and the with-start control).
- **A retrieve that appears only inside a fold gets its CTE (FHIR4-82, 2026-11-27)**:
  a fold body cannot carry a `RetrievePlaceholder` (the branches serialize
  `to_sql()` eagerly), so Phase 1 of `retrieve_optimizer.py` moves the placeholder
  into the FROM of a per-patient list subquery. That collection must ALSO walk
  `context._fold_marker_placeholders`, and the fold placeholder swap
  (`expressions/_query.py::_fold_marker_swap`) must copy EVERY dataclass node type —
  the two walks are independent, so fixing one alone leaves
  `Unresolved aggregate-fold retrieve placeholder(s) after Phase 2` (aggregate over a
  retrieve, evol-it8) or a binder error on the placeholder (multi-source WHERE,
  B17). Tests: `test_evol_it8_domain3_historian.py`, `test_parser.py::
  TestExternalReviewB17AggregateWhereAndAuditDemotion`.
- **An empty stored list is empty (FHIR4-75, 2026-11-26)**: a define whose value
  is a list stored in ONE row per patient (`DefinitionMeta.stores_list_value`:
  `{} as List<T>`, `null as List<T>`, a multi-valued property such as
  `Patient.name.given`) answers `exists(X)` from the list's CONTENT
  (`COALESCE(list_count(X), 0) > 0`), never from row presence —
  `EXISTS (SELECT sub.value … WHERE sub.value IS NOT NULL)` was TRUE for `[]`.
  `Count(X)` of an empty or null list is `0` (`COALESCE(len(x), 0)`), not 1 or
  NULL. `({} as List<T>)` / `(null as List<T>)` defines are stored-list,
  patient-scalar CTEs (value column `value`), not resources. A null-list
  LITERAL in `Count`/`Sum` is the constant `0`/NULL, never a row aggregate over
  `_patients`. `X is null` over a stored-list define keeps the strict-spec
  list-never-null rule (empty list: `is null` False) — an intentional asymmetry
  with the query-valued existential doctrine, left alone.
  `expressions/_lists.py::_stored_list_define_name`,
  `expressions/_functions.py::_count_non_null`, `translator.py` (typed-list
  cast defines). Tests:
  `duckdb/tests/integration/test_fhir4_75_empty_list_semantics.py`.
- **`empty` is an operator (FHIR4-75, 2026-11-26)**: the four spellings
  `empty(X)`, `X.empty()`, `X is empty`, `X is not empty` lower through
  `expressions/_functions.py::_translate_empty_source` — a list VALUE becomes
  `list_count(x) = 0` (a null list is null), a row-shaped source becomes `NOT`
  of its exists lowering. It is registered as the pre-translate `empty`
  (`expressions/__init__.py`), as the unary `is empty` / `is not empty`
  (`parser.py::parse_type_expression`, `_operators.py`), and typed Boolean in
  `inference.py::_is_empty_test` and BOTH type maps (`type_map.py`: builder
  `_function_type` and the compat typing — keep them together or the
  differential-drift tripwire fires). At the Boolean population surface a null
  list reads FALSE for every spelling (pinned in the test). Before FHIR4-75 the
  operator did not exist at all (Catalog Error / TranslationError /
  ParseError); the official and DQM corpora contain no use of it.

- **A recursive fold's recursive term reads only the working table (WP-11,
  2026-11-26)**: the CQL `aggregate` lowering (`expressions/_query.py`,
  `_fold_sql`) keeps the accumulator, the step counter, the whole element list
  and the current element as columns of `__fold`, so the recursive term is a
  filter and a projection over `__fold`. Never reintroduce a JOIN, an `unnest`
  of the (correlated) source or a window inside the recursion: the first shape
  joined `__fold` to an `unnest` + `ROW_NUMBER()` table and nothing guaranteed
  that join's build side was complete when the recursion read it, so the same
  SQL answered NULL (the anchor-only row survives an empty element list) or a
  truncated list in about half of its executions at `threads=4` and in 3-9%
  at the default thread count on duckdb-python 1.5.6 — and was always right at
  `threads=1`. The variance is per EXECUTION inside one connection, which is
  what makes the regression test cheap
  (`duckdb/tests/integration/test_wp11_recursive_fold.py`, 200 executions per
  engine) and what hid it from every translate-once, run-once gate. Do not pin
  `threads=1` in a test to make it pass. Keep the current element a plain
  column rather than an inline `list_extract(...)`: the arithmetic overflow
  guard (`TRY(...)`, `_operators._contains_function_call`) and numeric type
  inference apply only to function-call-free operands.
  `SQLRecursiveCTEFold` was deleted (FHIR4-74, 2026-11-26): it had no constructor call
  sites and documented the old join shape — `_fold_sql` is the only fold emitter.

- **A multi-source fold is a query with clauses, not a bare cross join
  (FHIR4-73, 2026-11-26)**: `from (…) P, (…) Q aggregate …` lowers through the
  same `_fold_sql` with one working-table column per source alias
  (`__c0..__cN`, each a `struct_extract` of the current element). Three rules,
  each violated before this fix: (1) the anchor follows the STARTING VALUE —
  a typed null or empty list (`null as List<T>` / `{} as List<T>`,
  `_fold_start_is_typed_list` in `expressions/_utils.py`) gets
  `CAST(NULL AS VARCHAR[])` / `CAST([] AS VARCHAR[])` and
  `result_type = "List<Any>"`; the multi-source path used to cast every anchor
  to BIGINT, so a list accumulator never bound. (2) The query's WHERE clause
  filters the cross-joined rows inside the element-list subquery (`__d`
  columns); it used to be dropped, so the fold ran over rows the query had
  excluded — a wrong answer, not an error. (3) A list-accumulator aggregate is
  already ONE list value per patient: `_is_query_list_source` in
  `_operators._translate_binary_expression` must not coerce its row
  rows-to-list again, or `"X" contains e` tests a one-element list of the whole
  list. Assert CONTENT in fold tests (which elements), never a length. Known
  limits of the multi-source fold, NOT fixed here (each reproduces on dev):
  a LET clause does not bind (`Referenced column "P" not found`); a non-integer
  scalar starting value still gets the BIGINT anchor (`starting 0.5` with the
  body `R + 1` over six rows answers 7 where 6.5 is right, a String start is a
  conversion error); retrieve-typed sources do not lower. Separate finding:
  `exists <list-valued define>` answers TRUE for an empty list (also for
  `define L: {} as List<String>`). Tests:
  `duckdb/tests/integration/test_fhir4_73_multi_source_list_fold.py`.

- **Lateral-dedup portability (FHIR4-15 / CQL20-F, 2026-11-19)**: the
  lateral-dedup pass (`translator/types.py::_dedup_select`) must NEVER nest
  a correlated scalar subquery inside a `CROSS JOIN LATERAL` projection —
  duckdb-wasm's binder rejects it (`Referenced table 'sub' not found!`;
  CMS159 in the fhir4px wasm demo) though desktop DuckDB binds fine.
  Subquery-bearing candidates (bare `SQLSubquery`, or
  `fhirpath/fhirpath_text(<scalar subquery>, ...)`) are hoisted via
  `_direct_lateral_shape` as `LEFT JOIN LATERAL (SELECT <expr> AS value
  FROM <cte> AS sub WHERE sub.patient_id = <outer>.patient_id LIMIT 1)
  AS _latN ON TRUE` — the LEFT JOIN is LOAD-BEARING: the direct derived
  table returns zero rows on no-match and a CROSS JOIN drops the patient
  row entirely (the first CROSS implementation regressed 6 qi-core
  measures to 8-94% accuracy; LEFT restored 47/47). Identical rebuilt
  tables are shared so the subquery executes once per patient. Backstop:
  `_lateral_join_scope_safe` flags any lateral whose derived table
  contains a nested `SQLSubquery`/`SQLExists` as unsafe →
  `_unwrap_scope_unsafe_laterals` restores the inline form; the unwrap
  never restores a projection referencing the lateral's internal alias.
  Regression:
  `fhir4ds/cql/tests/integration/test_cql20_f_lateral_portability.py`.

- **Order is part of the answer (WP-6, 2026-11-26; found by the real-engine
  Tier C gate)**: DuckDB returns rows with equal sort keys, and the rows an
  unordered aggregate consumes, in query-plan order, and desktop and
  duckdb-wasm have different plans. Whatever picks or folds in row order
  therefore answers differently in the browser. Four rules, each with a
  regression in
  `fhir4ds/cql/duckdb/tests/integration/test_sort_tie_break_wp6.py`:
  1. A row-producing `sort by` over resource rows appends the resource id and
     then the resource text as final ORDER BY keys (`_sort_tie_break`), never
     together with DISTINCT or GROUP BY.
  2. `sort by <name>` is evaluated in the scope of the query result (CQL 1.5
     §19.29), so it may name an element of a `return { ... }` tuple. That
     result is ONE `json_object` column, which is why the old alias lookup
     found nothing and dropped the sort silently
     (`_sort_key_of_tuple_projection`).
  3. `(<query> sort by K).field` that feeds an aggregate is listified
     (`_listify_tuple_projection`); that `list(...)` carries `ORDER BY` over
     the sort keys, brought along as hidden columns, plus the resource id. An
     ORDER BY on the derived table alone does not order the aggregate it
     feeds. A key of the form `start of <field>` / `end of <field>` reads the
     bound off the projected field instead of repeating the field expression
     (CMS136: +17 KB of SQL instead of +10 MB). `_fold_marker_swap` rebuilds
     selects and must keep every clause.
  4. `"<resource-rows define>" contains X` and `X in "<resource-rows define>"`
     receive the define as its scalar LIMIT-1 demotion; the membership test
     drops that LIMIT (`_whole_rows_container`), or only the plan's first row
     can match (CMS986 lost every other encounter). FHIR4-65 covers the same
     defect for a PATIENT_MULTI_VALUE define that has no resource column.
  NOT FIXED, filed separately: a define whose value IS an aggregate fold (the
  fold as a correlated scalar subquery in the CTE projection) is plan-sensitive
  on DuckDB 1.5.6. The same SQL answers `['m-a', 'm-b', 'm-c']` with
  `SET disabled_optimizers = 'join_order'` and NULL by default. CMS136's fold
  sits in a LATERAL and is not affected; the behavioural regression therefore
  lifts the list subquery out of the fold and runs it on its own.

- `fhir4ds/cql/duckdb/macros/clinical.py` (`_RESOLVE_MACRO_SQL`) and
  `fhir4ds/cql/loader/fhir_loader.py` (`_register_resolve_macro`): the
  resolve() macro body MUST NOT use `TRIM(BOTH '<char>' FROM x)` — the CQL
  `Trim(s)` macro (macros/string.py) shadows DuckDB's 2-arg builtin
  `trim(x, chars)` on every connection that registers CQL macros, breaking
  resolve() at bind time in the standard register()+FHIRDataLoader flow
  (BOTH load orders; found 2026-09-09 v0.0.14 iter 2 after being latent
  since 2026-05). Use `regexp_replace(x, '^"|"$', '', 'g')`. The two macro
  definitions MUST stay semantically aligned: the clinical.py copy also
  carries the versioned-ref `/_history/{vid}` strip and urn:uuid handling.
  Regression: `test_resolve_macro_survives_cql_macro_registration`
  (fhir4ds/cql/tests/unit/test_fhir_loader.py). General rule: no SQL
  emitted into CQL-macro-bearing connections may call the 3-arg
  TRIM(BOTH/LEADING/TRAILING ... FROM ...) form.
- `fhir4ds/cql/duckdb/udf/valueset.py:544-595` (`fhirpath_in_valueset`
  String-overload branch) and `extensions/cql/src/cql_extension.cpp:4199-4266`
  (`InValuesetFunc` mirror): CQL 1.5.3 §In (Valueset) String overload
  requires scanning the cache for ANY entry with an equivalent `code`
  element when source-system is empty (which is how the translator always
  encodes bare CQL String codes via `_synthetic_code_resource`).
  Multi-system ambiguity MUST surface (the C++ sets `result_mask.SetInvalid`
  for NULL; the Python returns `None`) per the spec's "a run-time error is
  thrown because the operation is ambiguous" rule. If a future refactor
  removes the empty-source-system scan branch and falls back to the
  code-only `("", code)` cache check alone, `'8867-4' in "Vitals"` will
  silently return False again whenever the cache has the code under a real
  (non-empty) system. The Python and C++ implementations MUST stay in
  lockstep. Regression coverage:
  `test_cql_string_in_valueset_overload_matches_per_spec_cql21_skeptic`
  in
  `fhir4ds/cql/duckdb/tests/integration/test_clinical_operator_parity.py`.
- `fhir4ds/cql/translator/expressions/_operators.py:1979-1990` (clinical-
  target as-cast branch): When the source is statically NULL, must return
  bare `SQLNull()` to keep downstream null-guards effective. Watch for any
  future refactors that re-introduce a runtime type-check wrapper for null
  sources.
- `fhir4ds/cql/duckdb/udf/string.py` (`_compile_cql_regex`,
  `cqlRegexMatches`, `cqlRegexReplaceMatches`, `cqlRegexSplitOnMatches`):
  CQL §17 only authorizes `None` when an input argument is null. The ReDoS
  guard (`_REDOS_PATTERNS`) MUST raise `CQLRegexPatternRejected` rather
  than silently return `None`, otherwise the rejection is masked as a
  null-input result and propagates misleadingly through downstream boolean
  logic. Sibling FHIRPath implementation
  (`fhir4ds/fhirpath/duckdb/functions/string.py`) raises
  `FHIRPathFunctionError` on the same guard — keep the two surfaces
  aligned. Regression coverage in
  `fhir4ds/cql/tests/unit/test_cql_regex_udfs.py`.


<a id="CL016"></a>

## Known Fragile Areas (CQL-12 EXPLORER additions)

- `fhir4ds/cql/duckdb/udf/string.py:99-118` (`cqlRegexReplaceMatches`
  substitution-time error handling): MUST raise `CQLRegexPatternRejected`
  on `_re.error` from `regex.sub(...)`, NOT silently return None. Per
  CQL §17, None is authorized only when an input argument is null. The
  prior silent-None behavior violated the spec contract and propagated
  misleadingly through downstream boolean logic. If a future refactor
  reintroduces a try/except that swallows the error, the bug will
  regress.
- `extensions/cql/src/cql_extension.cpp:204-213` (`CompileCqlRegex`):
  catches `std::exception` from `std::regex` construction and returns
  `NullOpt`. For malformed patterns (unterminated `[`, `(`, etc.), this
  produces silent NULL on C++ while Python raises. Documented
  intentional platform diff extending the ReDoS-guard diff. Future C++
  rebuild can align by raising on `std::regex` construction failure
  instead of returning NullOpt.


<a id="CL021"></a>

## Known Fragile Areas

- `fhir4ds/cql/translator/expressions/_operators.py:5253-5289`
  (temporal-operand branch in `_translate_equivalence_op`): MUST run
  BEFORE the string-equivalence fall-through because DateTime literals
  translate to SQLLiteral(VARCHAR). If a future refactor moves this
  branch after string-equivalence, `~` for DateTime will regress to
  raw string comparison.
- `fhir4ds/cql/parser/parser.py:1096-1123` (MINUS handler in
  `parse_unary_expression`): The FunctionRef("ToRatio") sign-
  propagation logic is surgical. If a new ratio-producing parser path
  is added, ensure the leading-MINUS detection still works.
- `fhir4ds/cql/parser/parser.py:1601-1647` (`_maybe_parse_ratio_literal`):
  The lookahead context guard (only commit if token after COLON can
  start a Quantity) is critical to avoid misparsing aggregate
  `starting <int>: <body>` as Ratio.

<a id="CL023"></a>

## Known Fragile Areas (CQL-13 EXPLORER additions)

- `fhir4ds/cql/duckdb/udf/datetime.py:249-296` (`_duration_high_boundary`):
  MUST use `current_idx < 1` (no upper-bound constraint) for the
  month-maxing condition so year-target with year-precision operand
  produces a non-trivial uncertainty interval. The C++ mirror at
  `extensions/cql/src/cql_extension.cpp:3171-3228` must stay in lockstep.
  If a future refactor reintroduces the `<= target_idx` upper bound,
  the asymmetric `years between <day-prec> and <year-prec>` regression
  will reappear.
- `fhir4ds/cql/duckdb/udf/math.py:915-932` (`cqlTimezoneOffset`):
  MUST early-return `0.0` for `Z` suffix. C++ mirror at
  `extensions/cql/src/cql/boundary.cpp:877` must stay in lockstep. The
  `Z` UTC designator is part of the CQL §DateTime ISO-8601 representation
  and must be treated as equivalent to `+00:00`.


<a id="CL026"></a>

## Known Fragile Areas (CQL-03 EXPLORER additions)

- `fhir4ds/cql/duckdb/udf/quantity.py:194-309` (`_compare_offset_temperature`
  helper): MUST run BEFORE the pint-based `_quantity_to_pint` path because
  pint refuses offset-temperature conversion with "Ambiguous operation
  with offset unit". If a future refactor moves this branch after the pint
  call, cross-unit temperature comparisons will regress to None.
- `fhir4ds/cql/parser/parser.py:1651-1660` (sign detection in
  `_maybe_parse_ratio_literal`): The MINUS/PLUS consumption before
  `parse_literal` is surgical. If a new ratio-producing parser path is
  added, ensure sign detection still works for both numerator and
  denominator.
- Native C++ `extensions/cql/src/cql/quantity.cpp:52-71` (`to_base` /
  `from_base` temperature special-cases): Uses Cel as the base unit and
  performs single-step conversion `(value - 32.0) * 5.0 / 9.0` for degF.
  Binary64 representation issues cause non-canonical temperatures (e.g.,
  1C=33.8F) to return False instead of True. Separate from the Python
  offset-handling fix; deferred to a future C++ rebuild.


<a id="CL030"></a>

## Known Fragile Areas (CQL-04 additions)

- `fhir4ds/cql/translator/expressions/_operators.py:982-1018`
  (BinaryExpression arithmetic branch in
  `_infer_static_cql_type_for_logical_operand`): MUST classify binary
  arithmetic operands to their numeric/temporal/quantity types so that
  `_validate_boolean_operand` rejects them. If a future refactor moves
  this branch or removes it, expressions like `1 + 1 and true` will
  regress to raw SQL with DuckDB numeric truthiness. If a new binary
  operator is added to the CQL grammar, ensure this branch is extended
  to classify it.
- `fhir4ds/cql/translator/expressions/_operators.py:1019-1031`
  (UnaryExpression +/- branch): Same fragility as above for unary
  negation/plus/predecessor/successor. Combined with the binary
  branch, both layers must be maintained together when adding new
  operator-class coverage to `_infer_static_cql_type_for_logical_operand`.


<a id="CL031"></a>

## Known Fragile Areas (CQL-05 SKEPTIC additions)

- `fhir4ds/cql/translator/expressions/_operators.py:2134-2167`
  (`_translate_binary_expression` convert dispatch): MUST guard
  identity conversions (Quantity->Quantity, etc., per CQL §9 Table 9-E
  "N/A" cells) BEFORE routing through the target's `ToX` UDF. The
  ToQuantity UDF in particular has no Quantity self-overload per the
  CQL ToQuantity overload list, so passing an existing Quantity JSON
  through ToQuantity silently returns NULL. The guard must be
  case-insensitive: `target_type_name` is lowercased on line 2098 while
  `source_type_name` preserves CQL casing (e.g. "Quantity"). If a new
  `ToX` conversion target is added, ensure it either accepts same-type
  input or extends the identity early-return to cover it.


<a id="CL035"></a>

## Known Fragile Areas (CQL-05 EXPLORER additions)

- `fhir4ds/cql/translator/correlation.py:568-616` (SQLSubquery branch
  of `_correlate_exists_ast`): Drops SELECT-column boolean expression
  when converting scalar subquery to EXISTS form. Affects any
  boolean-returning `First(... return <expr>)` clause promoted through
  `translate_library_to_population_sql`. Direct expression-level
  translation is unaffected. High blast radius if fixed blindly
  (47 DQM measures depend on this path).


<a id="CL054"></a>

## Known Fragile Areas (CQL-14 EXPLORER additions)

- `fhir4ds/cql/duckdb/udf/datetime.py:dateAddQuantity` lines 1294-1320
  (above-seconds decimal truncation guard): MUST run BEFORE any
  Time/Date/DateTime branching. The truncation rule keys off the
  **quantity unit** (year/month/week/day/hour/minute are above
  seconds), not the input precision. If a future refactor moves this
  guard inside a specific branch (Time-only or Date-only), the other
  branch will regress. The C++ mirror at
  `extensions/cql/src/cql_extension.cpp:ApplyQuantityAtInputPrecision`
  line 4697-4704 must stay in lockstep.
- `fhir4ds/cql/duckdb/udf/datetime.py:_ABOVE_SECONDS_UNITS` frozenset
  (line 94-104): MUST list every above-seconds unit alias (year/years/a,
  month/months/mo, week/weeks/wk, day/days/d, hour/hours/h,
  minute/minutes/min). If a new above-seconds unit alias is added to
  `_TIMEDELTA_UNITS` or `_unit_to_prec_idx`, it MUST also be added
  here. The C++ mirror uses rank comparison (`unit_rank < second_rank`)
  which auto-handles new aliases through `UnitPrecisionRank`.


<a id="CL057"></a>

## Known Fragile Areas (CQL-15 SKEPTIC additions)

- `fhir4ds/cql/duckdb/udf/interval.py:3052-3057` and `:3080-3088`
  (time-string dispatch in `_expand_single_interval`): MUST use
  `_is_time_like_string(low_raw)` rather than `':' in raw_str`. The
  raw `:` check incorrectly excludes hour-precision Time literals
  like `'T10'`, causing `expand { Interval[@T10, @T12] } per hour`
  to silently return `[]` on the Python fallback. If a future refactor
  reintroduces the `:`-based check, the regression will be invisible
  to the CQL conformance suite (which uses colon-bearing time strings
  in its existing expand tests) but visible to spec-example parity
  probes.
- `fhir4ds/cql/duckdb/udf/interval.py:3316-3321` (open-bound
  adjustment in `_expand_time`): The `start_ms += 1` / `end_ms -= 1`
  adjustment excludes only the exact boundary millisecond. For Open
  low at hour precision, the spec requires excluding the ENTIRE first
  partition (because the interval does not contain the partition's
  starting boundary). Pre-existing bug tracked as QA-002.


<a id="CL060"></a>

## Known Fragile Areas (CQL-15 HISTORIAN additions)

- `fhir4ds/cql/translator/expressions/_operators.py`   `_translate_contains_op` null-check order: First-arg-null MUST
  short-circuit to False before second-arg-null → None. If a future
  refactor reverts this order, `(null as Interval<T>) contains (null as
  T)` will regress to None.
- `fhir4ds/cql/translator/expressions/_operators.py`   `_translate_contains_op` and `includes` precision-of branches: MUST
  run before the fall-through to plain `intervalContains`. If a future
  refactor removes or reorders these branches, partial-precision Date/
  DateTime/Time bounds will collapse to raw string comparison again.
- `fhir4ds/cql/translator/expressions/_operators.py` `_translate_in_op`
  precision-of early-return: MUST run before the raw-SQL `>=`/`<=`
  fallback. The fallback is intentionally kept for dynamic FHIR Period
  values per CQL-16 EXPLORER notes; do not remove it. If a future
  refactor removes the early-return, all `<point> in <precision> of
  <interval>` cases will regress.
- `fhir4ds/cql/duckdb/udf/interval.py` `intervalContains` line 952:
  Null first arg MUST return False (not None). The existing
  `intervalContainsPrecise` already follows this contract; the plain
  variant was previously inconsistent. Keep both surfaces aligned.
- `extensions/cql/src/cql_extension.cpp` `IntervalContainsFunc` line
  1172-1175: Null first arg MUST set `result_data[i]=false` (not
  `SetInvalid`). Native C++ extension must be rebuilt and copied to
  `fhir4ds/cql/duckdb/extensions/cql.duckdb_extension` whenever this
  path changes. The Python and C++ UDF surfaces must stay in lockstep
  with the translator's null short-circuit semantics.


<a id="CL064"></a>

## Known Fragile Areas (CQL-16 HISTORIAN additions)

- `fhir4ds/cql/duckdb/udf/interval.py` `_interval_bound_equals_nullable`
  (lines ~1869-1898): MUST route temporal raw bounds through
  `_precision_aware_compare` BEFORE falling back to `_bounds_equal` for
  non-temporal types. The `_authored_closed_temporal_raw` helper at
  line 570 ensures open-boundary computed endpoints don't get
  misclassified as authored partial-precision literals. If a future
  refactor moves this branch after `_bounds_equal`, mixed-precision
  Date interval equality will regress to certain-False.
- `fhir4ds/cql/duckdb/udf/interval.py` `_equivalent_nulls_ok` (lines
  ~1956-1964): MUST preserve the Equivalent "always true or false"
  semantics. When one bound is raw-null (`__null__` or None) and the
  other isn't, this returns False (asymmetric nulls are not
  equivalent). Both-null returns True. If a future refactor changes
  this asymmetry, `Interval[1, null] ~ Interval[1, null]` will
  regress.
- `extensions/cql/src/cql/interval.cpp` `bound_equals_nullable` (lines
  ~441-464) + `Interval::equals_nullable` (lines ~898-933): MUST
  return NullOpt when temporal bounds have differing precision ranks
  but agree at the coarser precision. The C++ mirror of the Python
  fix. If a future refactor removes the precision-rank check, the
  no-Python/browser-style C++ surface will regress.
- `extensions/cql/src/cql_extension.cpp` `IntervalEqualsFunc` (lines
  ~1455-1468) and `IntervalEquivalentFunc` (lines ~1475-1502): MUST
  use `equals_nullable` and translate NullOpt to SQL NULL (for
  Equals) or False (for Equivalent). Native C++ extension must be
  rebuilt and copied to
  `fhir4ds/cql/duckdb/extensions/cql.duckdb_extension` whenever this
  path changes.


<a id="CL067"></a>

## Known Fragile Areas (CQL-17 SKEPTIC additions, iteration 1)

- **`Size(null as Interval<T>)` returns 0 instead of null.** The polymorphic
  Size dispatch at `fhir4ds/cql/translator/expressions/_functions.py:1301`
  checks `isinstance(raw_arg, Interval)` to route interval operands to
  `interval_size` UDF. But `null as Interval<Integer>` parses to a
  `BinaryExpression(operator='as', ...)` (not an `Interval` AST node), so
  dispatch falls through to the List Size branch which uses
  `COALESCE(array_length(...), 0)` per CQL §12.4 List semantics — yielding
  Integer 0 instead of null per CQL §19.18 Size spec ("If the argument is
  null, the result is null"). Reproducer:
  `Size(null as Interval<Integer>)` → SQL
  `COALESCE((CASE WHEN ... IS NOT NULL THEN 1 ELSE 0 END), 0)` → 0.
  Affects both native C++ and Python fallback (parity in wrongness).
  QA-001 HIGH, OPEN.

- **`pointFrom` on non-unit interval returns null instead of throwing.**
  Per CQL §19.22 Point From: "If the argument is not a unit interval, a
  run-time error is thrown." The Python implementation at
  `fhir4ds/cql/duckdb/udf/interval.py:775` returns None when
  `abs(low - high) > 5e-13`, silently swallowing the error. The 5e-13
  epsilon is used to treat near-equal decimals as a unit (presumably for
  float noise), which also masks genuinely size>1 decimal intervals like
  `Interval[1.0, 1.00000002]`. Native C++ mirrors this behavior. Not in
  official HL7 CQL conformance suite (no `PointFromError` test case), so
  no regression. QA-002 MEDIUM, OPEN.


<a id="CL069"></a>

## Known Fragile Areas (CQL-17 HISTORIAN additions)

- `extensions/cql/src/cql_extension.cpp:1864-1878` (IntervalSizeFunc UDF
  wrapper): MUST check `iv->bound_type == DateTime || Time` and throw
  `InvalidInputException` BEFORE calling `size_string()`. The
  `Interval::size_string()` itself returns `NullOpt` for these types
  (which the wrapper would silently treat as null), so the wrapper-level
  check is the only place to signal the spec-mandated error. If a
  future refactor moves the check into `size_string()`, the function
  signature would need to change (e.g., to `Expected<std::string,
  Error>` or a sentinel). The C++ mirror at
  `extensions/cql/src/cql/interval.cpp:1203-1207` MUST stay in lockstep
  with the wrapper check.
- `fhir4ds/cql/duckdb/udf/interval.py:901-927` (interval_size Time-
  string detection): MUST detect Time-string intervals (T-prefixed or
  HH:MM:SS pattern in the raw JSON) and raise, mirroring the existing
  `intervalWidth` check at lines 847-860. Time strings parse to ms
  integers in `_parse_interval`, bypassing the `isinstance(low,
  (datetime, date))` check at line 901. If a future refactor moves the
  Time-string detection elsewhere or removes it, `Size(Interval[@T00,
  @T23])` will regress to returning a numeric millisecond value
  instead of raising per spec.
- `fhir4ds/cql/duckdb/udf/interval.py:919-929` (interval_size Quantity
  JSON system field): MUST include `"system":"http://unitsofmeasure.org"`
  in the Quantity JSON output to match the C++ extension's
  `format_quantity_json` shape. If a future refactor rebuilds the dict
  without the system field, backend parity will regress.


<a id="CL072"></a>

## Known Fragile Areas (CQL-17 EXPLORER additions)

- `fhir4ds/cql/duckdb/udf/interval.py:797-808` (`pointFrom` Time-string
  detection): MUST detect Time-prefixed or HH:MM:SS-pattern raw bounds
  and return the raw string directly. The downstream
  `_format_adjusted_bound_for_raw` cannot round-trip Time strings
  because `_parse_interval_bound:366` already converted them to integer
  ms. If a future refactor moves this detection elsewhere or removes
  it, `pointFrom` of Time intervals will regress to returning raw ms
  integers. The same Time-string detection pattern exists in
  `intervalWidth` (lines 851-859) and `interval_size` (lines 913-921)
  for the spec-mandated "not defined for time intervals" error.
- `extensions/cql/src/cql/interval.cpp:255-294` (BoundValue::from_string):
  MUST use `std::strtoll`-first integer parsing for non-decimal strings
  to correctly classify Long MIN..MAX bounds as `BoundType::Integer`
  instead of falling through to the `strtod`-based Decimal
  classification. The `9.22e18` cutoff in the double-based path is too
  narrow — INT64_MAX (~9.223372036854776e18) exceeds it. If a future
  refactor reverts to `strtod`-only parsing, Long MIN..MAX width/size
  will regress to off-by-one float values.
- `extensions/cql/src/cql/interval.cpp:1175-1190` (width_string Integer
  case): MUST use `uint64_t` arithmetic for the Integer width
  computation. The previous `int64_t` arithmetic was signed overflow UB
  for Long MIN..MAX (9.22e18 - (-9.22e18) > INT64_MAX). If a future
  refactor reverts to signed arithmetic, the signed overflow will
  produce wrong values.
- `extensions/cql/src/cql/interval.cpp:1220-1240` (size_string Integer
  case): MUST use `unsigned __int128` for the Integer size computation.
  The previous `int64_t` arithmetic was signed overflow UB, and
  `uint64_t` cannot represent `2^64` exactly. The digit-by-digit
  decimal string emission handles values larger than `uint64_t`. If a
  future refactor reverts to narrower integer types, Long MIN..MAX size
  will regress.


<a id="CL075"></a>

## Known Fragile Areas (CQL-18 SKEPTIC additions)

- `fhir4ds/cql/translator/expressions/_operators.py:6680-6700` (list
  equality fold guard): MUST use the `_cql_numeric_category` helper to
  classify Python literal types into CQL categories before the
  disjointness check. The raw `type().__name__` check previously treated
  int and float as disjoint, folding `{1} = {1.0}` to FALSE in violation
  of CQL §Equal. If a future refactor removes the helper or reverts to
  raw Python types, numeric list equality will regress. The helper must
  also keep Boolean (`bool`) as a separate non-numeric category — Python
  `bool` is an `int` subclass and would otherwise be classified as
  numeric.
- `fhir4ds/cql/translator/expressions/_operators.py:839-882` (new
  `_list_except_call` / `_list_intersect_call` / `_list_index_of_call`
  helpers): MUST dispatch to the temporal-aware macro variant when both
  operands are temporal-typed (via `_use_temporal_list_list_op` /
  `_use_temporal_list_contains`). If a future refactor inlines the macro
  name without the dispatch, Except/Intersect/IndexOf with DateTime
  operands will regress to raw string comparison. The pattern mirrors
  the existing `_list_contains_call` / `_list_has_all_call` /
  `_list_equal_call` helpers — keep all five helpers synchronized when
  adding new list operators that "use equality semantics".
- `fhir4ds/cql/duckdb/macros/list.py:265-273, 288-296, 471-484`
  (`CQLListExceptTemporalEq`, `CQLListIntersectTemporalEq`,
  `CQLIndexOfTemporal` macros): MUST use `CQLListContainsTemporalEq` /
  `CQLListTemporalElementEqual` (not the non-temporal variants). If a
  future refactor reverts to the non-temporal contains/equality macros,
  DateTime tz-mismatch and precision-mismatch in Except/Intersect/IndexOf
  will regress. The temporal variants delegate to `cqlDateTimeEqual`
  which performs timezone-normalized instant comparison.
- `fhir4ds/cql/translator/expressions/_functions.py:1340-1402` (IndexOf
  translator branch): MUST dispatch to `CQLIndexOfTemporal` when both
  operands are temporal-typed via `_use_temporal_list_contains`. The
  check must use `func.arguments[0]` and `func.arguments[1]` (the
  FunctionRef AST arguments), not the translated SQL expressions — the
  dispatch is AST-driven so that DateTime literals and DateTime-typed
  identifiers are both recognized.



<a id="CL079"></a>

## Known Fragile Areas (CQL-19 HISTORIAN additions)

- `fhir4ds/cql/translator/expressions/_operators.py` Case 6a (typed-
  list-union fast path): MUST run BEFORE the jsonConcat fallback
  (line ~3758+ pre-fix) because jsonConcat returns VARCHAR[] which
  mixes with typed CASE arms and raises BinderException. If a future
  refactor moves Case 6a after the fallback, Integer/Long/Decimal/
  Boolean typed-empty-list unions will regress to BinderException.
- `fhir4ds/cql/translator/expressions/_temporal_intervals.py`
  `_is_typed_list_expr`: MUST exclude bare `SQLArray` (untyped) so
  the existing Case 6 (both-SQLArray) and Case 6b (one-SQLArray)
  continue to handle untyped list literals. Only typed expressions
  (SQLCast with `[]` target, list_concat/Distinct function calls,
  SQLCase-wrapping-SQLArray from `(<list> as List<T>)`) should be
  routed through Case 6a.
- `fhir4ds/cql/duckdb/udf/list.py:226` (`jsonConcat` return type):
  Hardcoded to `VARCHAR[]`. This is the root cause of the type-
  mixing in the union fallback. Any future change that adds more
  typed-list-operand paths through the fallback will hit the same
  bug class. The Case 6a fix bypasses this by using `list_concat`
  which preserves element types.


<a id="CL082"></a>

## Known Fragile Areas (CQL-19 EXPLORER additions)

- `fhir4ds/cql/translator/expressions/_operators.py:2484-2516` (properly
  includes list-list overload null-check): MUST use `_is_static_null_case()`
  in addition to `isinstance(SQLNull)` / `isinstance(SQLLiteral(None))`
  to detect typed-null list operands. The same applies to the symmetric
  `properly included in` translator at `:2553-2585`. If a future refactor
  removes the `_is_static_null_case()` check, the typed-null-list
  regression will reappear.
- Recurring pattern (2nd instance after CQL-19 HISTORIAN iter 1): CQL's
  `null as List<T>` translates to a SQLCase wrapper that is structurally
  distinct from bare SQLNull. Any future translator logic that performs
  explicit null-detection on list-typed operands MUST use
  `_is_static_null_case()` rather than only checking for `SQLNull`
  instances. The existing infrastructure is sound; the gap was localized
  to the `properly includes` / `properly included in` translators that
  predated the helper.


<a id="CL088"></a>

## Known Fragile Areas (CQL-21 HISTORIAN additions)

- `fhir4ds/cql/translator/expressions/_operators.py:3112-3144`
  (`_code_entries_from_ast` local function inside `_translate_in_op`):
  MUST handle `ListExpression` for Concept's `codes` field by recursing
  into each Code. The prior Literal-only guard silently dropped
  Concept-with-literal-codes expressions, causing the translator to
  fall through to generic JSON translation producing non-FHIR
  `{"codes":[...]}` shape. If a future refactor re-introduces a
  Literal-only guard or moves the codes handling elsewhere, Concept-in
  ValueSet will regress to always-False. Pattern: the same ListExpression
  recursion may be needed for other Concept-handling static extractors;
  audit `_static_clinical_value_object` for the same shape if Concept
  behaviors regress.


<a id="CL097"></a>

## Known Fragile Areas (Iteration 4 / Domain 6 EXPLORER additions)

The following surfaces in `fhir4ds/cql/loader/` were probed in
iteration 4. All five QA findings (QA-006..QA-010) were RESOLVED in
the iter-4 FIX phase; this section documents the resolved fragility
so engineers understand the now-enforced contracts.

- `fhir4ds/cql/loader/notes_pipeline.py` (`extract_conditions_batch`)
  — **RESOLVED (QA-006, HIGH)**. The method now raises `TypeError`
  for non-list inputs (strings, dicts, generators) at entry, matching
  the `FHIRDataLoader.load_resources` contract. Previously
  silent-string-iteration returned N empty lists, masking caller bugs.

- `fhir4ds/cql/loader/notes_pipeline.py` (`NotesPipelineConfig`) and
  `fhir4ds/cql/loader/auto_coder.py` (`AutoCoderConfig`) — **RESOLVED
  (QA-007, MEDIUM)**. Both frozen dataclasses now have
  `__post_init__` validation that raises `ValueError` for non-positive
  `workers` or `batch_size` (and negative `parallel_threshold` on
  `NotesPipelineConfig`). Previously the runtime `max(1, ...)` clamp
  silently discarded user intent with no warning.

- `fhir4ds/cql/loader/fhir_loader.py` (`load_bundle`) — **RESOLVED
  (QA-008, MEDIUM)**. `Bundle.type` is now validated as 1..1 per
  FHIR R4 (https://hl7.org/fhir/R4/bundle-definitions.html#Bundle.type)
  with required binding to the BundleType value set. Missing, empty,
  non-string, or unknown codes raise `ValueError`. The 9 valid codes
  (`document`, `message`, `transaction`, `transaction-response`,
  `batch`, `batch-response`, `history`, `searchset`, `collection`)
  are encoded in the module-level `_FHIR_BUNDLE_TYPES` frozenset.
  **NOTE**: callers passing typeless Bundles to `load_bundle`,
  `load_file`, or `load_from_url` must now supply a valid `type`.
  The transaction/batch `entry.request` requirement (FHIR R4 §http)
  is NOT enforced; the loader treats all bundle types uniformly as
  resource collections.

- `fhir4ds/cql/loader/fhir_loader.py` (`load_ndjson`) — **RESOLVED
  (QA-009, MEDIUM)**. `strict=True` now validates per-line FHIR shape
  (object type, `resourceType` presence/pattern, `id` pattern, JSON
  serializability) with line-number attribution, symmetric with
  `strict=False`'s warn-and-skip path. Error messages include the
  1-based line number (e.g. `"Invalid FHIR resource at line 2 in
  <path>: ..."`). Previously strict=True only validated JSON syntax
  per-line and deferred FHIR validity to `load_resources`, which
  raised with no line attribution.

- `fhir4ds/cql/loader/fhir_loader.py` (`load_resources` dedup loop)
  — **RESOLVED (QA-010, LOW)**. The dedup overwrite now logs at
  WARNING (was DEBUG) for both source-source duplicate ids and
  cross-source/derived Condition collisions. Last-write-wins
  semantics are unchanged.


<a id="CL101"></a>

## Known Fragile Areas (BENCH-001 Option D — disambiguation macros)

- `fhir4ds/cql/duckdb/macros/clinical.py:50-89` (`cql_value_is_period`,
  `cql_value_is_range`, `cql_value_is_interval_like`,
  `cql_quantity_value`): These four SQL macros encapsulate the inline
  `CASE WHEN starts_with(LTRIM(R), '{') THEN json_extract_string(R,
  '$.start') IS NOT NULL ... ELSE FALSE END` disambiguation blocks that
  `_translate_is_type_check` historically emitted for CQL `is
  Interval<DateTime>`, `is Interval<Quantity>`, `is Period`, `is Range`
  (and the Quantity `$.value` extraction used by arithmetic/comparison
  coercion). The inline-CASE emission pattern is DEPRECATED. Any new
  type-disambiguation need MUST be added as a SQL macro here and
  referenced via `SQLFunctionCall`, NOT emitted as an inline CASE at
  the translation site. SQL macros are globally resolvable from any
  scope, including audit pre-compute CTEs that copy expression
  fragments verbatim — inline LATERAL-alias hoisting (Option A/C)
  breaks because the alias dangles in the copied scope. Registration
  flows through `registerClinicalMacros` → `register_all_macros` so
  both the native C++ extension path (`extension.py:237`) and the
  forced Python fallback path (`core.py:241`) see them.
- `fhir4ds/cql/translator/expressions/_query.py:3254-3375` (the four
  `is`-type-check branches): All four branches now emit
  `SQLFunctionCall(name="cql_value_is_interval_like"/etc., ...)`. If a
  future refactor re-introduces inline CASE emission here, CMS2
  noaudit SQL will balloon back to ~1.55 MB and the regression test at
  `fhir4ds/cql/tests/integration/test_cms2_disambiguation_macros.py`
  will catch it.
- `fhir4ds/cql/translator/expressions/_operators.py:6925-6933` and
  `:7009-7017`, and `fhir4ds/cql/translator/expressions/_functions.py:
  2004-2012` (Quantity `$.value` extraction): These three sites now
  emit `SQLFunctionCall(name="cql_quantity_value", ...)`. Same
  rationale: inline CASE bloats SQL and risks audit-scope alias
  dangling.



<a id="CL111"></a>

## Known Fragile Areas (CQL-10 EXPLORER additions, 2026-08-21)

- `quantityDivide` (udf/quantity.py + native quantity.cpp): pint division
  does NOT reduce commensurable units — `1000 'mg' / 1 'g'` returned
  `1000 'mg/g'` instead of the reference-engine `1.0 '1'`
  (DivideEvaluator.kt uses ucumService.divideBy, which applies the
  conversion factor and cancels). Exponent simplification works
  (`12 'cm2' / 3 'cm'` → `4.0 'cm'`); like-unit and unity-divisor paths are
  fixture-correct.
- Statically-known scalar-vs-Quantity mixtures for `+`/`-`/`/` and Quantity
  inputs to High/LowBoundary silently translate to NULL (reference engine
  throws InvalidOperatorArgument). The HISTORIAN typed guards cover
  String/Boolean but not Quantity. NOT A BUG Registry: `Exp(100)` → null is
  spec-correct (result exceeds the CQL §2.3 Decimal range 10^28; overflow →
  null), and `Quantity / Decimal` → scaled Quantity is fixture-correct
  (Divide1Q1Q family).


