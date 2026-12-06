/**
 * Cleanroom protocol: typed message contracts mirroring
 * fhir4ds.operations signatures 1:1 (schema: 1 envelopes).
 *
 * Every request maps to exactly one operations capability; the worker
 * never invents protocol-only capabilities. Envelope shapes are shared
 * with Python via the JSON fixtures under
 * fhir4ds/operations/tests/fixtures/.
 */

// ---------------------------------------------------------------------------
// Envelope shapes (mirror of Python envelopes.py)
// ---------------------------------------------------------------------------

import type { ComposeDocument } from "../../../shared/compose/composeDocument";
import type { ComposeConceptSource, ConceptCode } from "../../../shared/compose/conceptMap";
import type { ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";
import { composeTargetOfNode, readNodeTarget, type ComposeTarget, type NodeTarget } from "../../../shared/compose/composeSteps";
export const ENVELOPE_SCHEMA = 1;

export type Severity = "error" | "warning" | "info";

export type DiagnosticCode =
  | "parse_error"
  | "translation_error"
  | "evaluation_error"
  | "input_error"
  | "dataset_error"
  | "not_found"
  | "unsupported_feature"
  | "timeout";

export interface ErrorLocation {
  start_line: number;
  start_column: number;
  end_line?: number;
  end_column?: number;
  library?: string;
}

export interface Diagnostics {
  code: DiagnosticCode;
  severity: Severity;
  message: string;
  detail?: string;
  location?: ErrorLocation;
  data?: Record<string, unknown>;
}

export interface EnvelopeBase {
  schema: number;
  ok: boolean;
  passed?: boolean;
  diagnostics?: Diagnostics[];
}

// LibraryText (Python: envelopes.py LibraryText)
export interface LibraryText {
  name: string;
  text: string;
  version?: string;
}

// DatasetSpec inline forms (browser workers use inline only — no fs)
export interface DatasetSpec {
  resources?: Record<string, unknown>[];
  valueset_resources?: Record<string, unknown>[];
}

export interface TestCase {
  patient: string;
  expect: boolean;
  population?: string;
  define?: string;
  comment?: string;
}

export interface TestsInput {
  schema: number;
  cases: TestCase[];
}

// ---------------------------------------------------------------------------
// Capability envelopes (mirror of Python capability result dataclasses)
// ---------------------------------------------------------------------------

export interface ParseResult extends EnvelopeBase {
  library_name: string;
  definition_names: string[];
  parameter_names: string[];
  declarations: Array<Record<string, unknown>>;
  /** Present only when parse_cql was called with include_ast=true. */
  ast?: {
    library: string;
    statements: Record<string, AstNode | null>;
  };
}

/** Serialized CQL AST node ({"kind", "children"}; leaves inline). */
export interface AstNode {
  kind: string;
  children: Record<string, unknown>;
}

export interface TranslateResult extends EnvelopeBase {
  sql: string;
  column_types: Record<string, string>;
  definitions: string[];
}

export interface FhirpathResult extends EnvelopeBase {
  results: unknown[];
}

export interface ValidateResourceResult extends EnvelopeBase {
  valid: boolean;
  resource_type: string | null;
  resource_id: string | null;
}

export interface SchemaField {
  name: string;
  types: string[];
  cardinality: string;
  choice: boolean;
  reference_targets: string[];
}

export interface ResourceSchemaResult extends EnvelopeBase {
  resource_type: string;
  fields: SchemaField[];
}

export interface SchemaTreeNode {
  name: string;
  type?: string;
  types?: string[];
  cardinality?: string;
  reference_targets?: string[];
  children?: SchemaTreeNode[];
  hatch?: boolean;
  /** Present on choice arms: the shared base name (e.g. "value[x]"). */
  choice_group?: string;
}

export interface SchemaTreeResult extends EnvelopeBase {
  resource_type: string;
  root: SchemaTreeNode | null;
}

export interface EvaluateResult extends EnvelopeBase {
  patient_count: number;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  column_types: Record<string, string>;
  timing_ms: Record<string, number>;
  sql?: string;
  /** Client-side wall-clock of when this result was produced (ms epoch). */
  evaluated_at?: number;
}

export interface VerifyEnvelope extends EnvelopeBase {
  library: string;
  patients_evaluated: number;
  summary: Record<string, number>;
  tests: {
    total: number;
    passed: number;
    failed: number;
    failures: Array<{
      patient: string;
      target: string;
      expected: boolean;
      actual: boolean | null;
      reason: string | null;
    }>;
  };
  timing_ms: Record<string, number>;
}

export interface EvidenceResult extends EnvelopeBase {
  patient_id: string;
  populations: Record<string, boolean>;
  definitions: Array<{
    column: string;
    result: boolean | null;
    evidence: unknown[];
  }>;
}

export interface DatasetResult extends EnvelopeBase {
  resource_counts: Record<string, number>;
  total: number;
  detail?: string;
}

export interface CompareEvidenceResult extends EnvelopeBase {
  changed: boolean;
  summary: {
    moved: number;
    added: number;
    removed: number;
    flipped: number;
  };
  patients: Array<{
    patient_id: string;
    column: string;
    classification: "moved" | "added" | "removed" | "flipped";
    from: boolean | null;
    to: boolean | null;
    rationale: string;
  }>;
}

// ---------------------------------------------------------------------------
// Measure / MeasureReport capabilities (FEATURE_CLEANROOM_MEASURE_REPORTS)
// ---------------------------------------------------------------------------

export const POPULATION_ORDER: readonly string[] = [
  "initial-population",
  "denominator",
  "denominator-exclusion",
  "denominator-exception",
  "numerator",
  "numerator-exclusion",
  "measure-population",
  "measure-population-exclusion",
];

export interface MeasureMappingEntry {
  define: string;
  code: string;
}

export interface MeasureResult extends EnvelopeBase {
  measure: Record<string, unknown>;
  mapping: MeasureMappingEntry[];
}

export interface MeasureReportResult extends EnvelopeBase {
  reports: Array<Record<string, unknown>>;
}

export interface MeasureRowsResult extends EnvelopeBase {
  rows: Array<Record<string, unknown>>;
  columns: string[];
}

export interface FlattenViewResult extends EnvelopeBase {
  sql: string;
  columns: string[];
  rows: Array<Record<string, unknown>>;
}

/**
 * Result of a SQLQuery composition: the three reported steps (Generate,
 * Create, Execute) with the cache report. `steps`/`cache` come from the
 * shared reducer; `reports` says whether the MeasureReports a view needed
 * were there and whether they are older than the CQL.
 */
export interface ComposeSqlQueryResult extends ComposeStepsEnvelope {
  reports?: { missing: boolean; stale: boolean; evaluated_at?: string };
}

/** Whether the installed wheel can compose (probed once at boot). */
export interface ComposeCapability {
  ok: boolean;
  reason: string | null;
}

export type StopAfter = "generate" | "create" | "execute";
export type { ComposeTarget, NodeTarget };
export { composeTargetOfNode, readNodeTarget };

/** Default MeasureReport flatten ViewDefinition (capability twin). */
export const DEFAULT_MEASURE_REPORT_VIEW: Record<string, unknown> = {
  resource: "MeasureReport",
  name: "MeasureReportFlat",
  select: [
    {
      column: [
        { name: "patient_id", path: "%resource.subject.reference", type: "string" },
        { name: "group_id", path: "id", type: "string" },
        { name: "population_code", path: "population.code.coding.code", type: "string" },
        { name: "population_count", path: "population.count", type: "integer" },
      ],
      forEach: "group",
    },
  ],
};

// ---------------------------------------------------------------------------
// Worker protocol: requests 1:1 with operations signatures
// ---------------------------------------------------------------------------

export type WorkerRequest =
  | { id: number; type: "boot" }
  | {
      id: number;
      type: "parse_cql";
      text: string;
      include_ast?: boolean;
    }
  | {
      id: number;
      type: "translate_cql";
      libraries: LibraryText[];
      main: LibraryText;
      audit_mode?: "none" | "population" | "full";
      patient_ids?: string[];
    }
  | {
      id: number;
      type: "fhirpath_eval";
      path: string;
      resource: Record<string, unknown> | null;
    }
  | {
      id: number;
      type: "validate_resource";
      resource: unknown;
    }
  | {
      id: number;
      type: "resource_schema";
      resource_type: string;
    }
  | {
      id: number;
      type: "resource_schema_tree";
      resource_type: string;
      depth?: number;
    }
  | {
      id: number;
      type: "load_dataset";
      dataset: DatasetSpec;
    }
  | {
      id: number;
      type: "evaluate_library";
      libraries: LibraryText[];
      main: LibraryText;
      dataset: DatasetSpec | null;
      parameters?: Record<string, unknown> | null;
      output_columns?: Record<string, string> | null;
      emit_sql?: boolean;
    }
  | {
      id: number;
      type: "run_tests";
      libraries: LibraryText[];
      main: LibraryText;
      dataset: DatasetSpec | null;
      tests: TestsInput;
      parameters?: Record<string, unknown> | null;
      output_columns?: Record<string, string> | null;
    }
  | {
      id: number;
      type: "explain_patient";
      libraries: LibraryText[];
      main: LibraryText;
      dataset: DatasetSpec | null;
      patient_id: string;
      parameters?: Record<string, unknown> | null;
      output_columns?: Record<string, string> | null;
    }
  | {
      id: number;
      type: "evaluate_snippet";
      libraries: LibraryText[];
      main: LibraryText;
      snippet: string;
      dataset: DatasetSpec | null;
      parameters?: Record<string, unknown> | null;
    }
  | {
      id: number;
      type: "compare_evidence";
      baseline: Record<string, unknown>;
      current: Record<string, unknown>;
      output_columns?: Record<string, string> | null;
    }
  | {
      id: number;
      type: "measure_from_definitions";
      libraries: LibraryText[];
      main: LibraryText;
      mapping?: MeasureMappingEntry[] | null;
      library_urls?: string[] | null;
    }
  | {
      id: number;
      type: "dependency_closure";
      libraries: LibraryText[];
      main: LibraryText;
    }
  | {
      id: number;
      type: "measure_population_map";
      measure: Record<string, unknown>;
    }
  | {
      id: number;
      type: "measure_report_from_rows";
      measure: Record<string, unknown>;
      rows: Array<Record<string, unknown>>;
      columns: string[];
      period_start?: string | null;
      period_end?: string | null;
    }
  | {
      id: number;
      type: "rows_from_measure_reports";
      reports: unknown;
      population_codes?: string[] | null;
    }
  | {
      id: number;
      type: "flatten_view";
      view_definition: Record<string, unknown>;
      resources: Array<Record<string, unknown>>;
    }
  | {
      /** SQLQuery composition run up to `stop_after` (feature plan §6.2).
       * `measure_reports` are the session's MeasureReports (the CQL output)
       * with their provenance — both null when the measure was never
       * evaluated; views sourced `dataset` read the loaded dataset table
       * instead. The worker checks the shape (`readMeasureReportsRequest`). */
      id: number;
      type: "compose_sqlquery";
      compose: ComposeDocument;
      stop_after: StopAfter;
      /** The node that runs — the tab the user is on, by index in `compose.nodes` (Amendment 4); checked at the worker boundary. */
      target: NodeTarget;
      composition_id: string;
      measure_reports: MeasureReportsRequest;
      /**
       * The workspace's loaded resources, when the node's Views read the DATASET.
       *
       * The Cleanroom stages `resources` from this — the same table an evaluation stages. It rides the
       * request only when a View of the plan reads `dataset`: a run over MeasureReports sends nothing.
       * (Without it a dataset View ran against a table no request had ever created: the OMOP example,
       * which has no CQL library to evaluate and therefore no evaluation to stage its data, answered
       * 0 rows for every View and every Query.)
       */
      dataset?: DatasetSpec | null;
      /**
       * Identity of the SESSION the run belongs to (the app's token: it changes when the workspace or its
       * data changes). The worker drops the held tables — and the resolved concept map — when it changes,
       * so one workspace's data never answers another's question (owner, 2026-12-04 / 2026-12-05).
       */
      remote_session?: string | null;
      /**
       * The dataset's concept-map input, sent only when the document declares a `source`: the codes its
       * resources carry and the identity the resolution is cached under. A node that reads
       * `concept_map_translations` cannot answer before this is resolved, so it travels with the run — and
       * the load-time `compose_resolve_concepts` has usually resolved it already (the run then reports
       * nothing, because the count is reported once).
       */
      concepts?: ComposeConceptsInput | null;
    }
  | {
      /**
       * Resolve this workspace's OMOP concept map NOW, when it opens (owner, 2026-12-05): translate the
       * loaded dataset's codes against the terminology server and materialise
       * `concept_map_translations`, so the first node that reads it finds the table. The codes come from
       * the app (it holds the loaded resources); the resolution is cached per dataset, so a reload issues
       * no requests at all.
       */
      id: number;
      type: "compose_resolve_concepts";
      source: ComposeConceptSource;
      codes: ConceptCode[];
      /** The dataset's identity for the cache key (a changed dataset re-resolves its own codes). */
      dataset_key: string;
      remote_session?: string | null;
    };

/** The dataset's concept-map input: the codes to translate and the identity they are cached under. */
export interface ComposeConceptsInput {
  codes: ConceptCode[];
  dataset_key: string;
}

/** What a compose request says about the session's MeasureReports (what the pane sends). */
export interface MeasureReportsRequest {
  /** The CQL's output — an array once the measure was evaluated, null before. */
  reports: Array<Record<string, unknown>> | null;
  /** Where those reports came from; null when the measure was never evaluated. */
  provenance: ReportsProvenance | null;
}

/**
 * The same, once checked: the reports and their provenance are either both
 * there (the measure was evaluated and these are ITS reports) or both null
 * (it never was).
 */
export type SessionMeasureReports =
  | { reports: null; provenance: null }
  | { reports: Array<Record<string, unknown>>; provenance: ReportsProvenance };

/**
 * `measure_reports` of a compose request, as the worker accepts it — or a
 * sentence naming what is wrong with it. The worker receives structured-
 * cloned data, so this is the boundary where the protocol's shape is
 * actually enforced: a request that is not this shape is a typed
 * diagnostic of the run (never a TypeError in the worker, and never an
 * empty reports table staged in place of a malformed request).
 */
export function readMeasureReportsRequest(value: unknown): SessionMeasureReports | string {
  const problem = (detail: string) =>
    `measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — ${detail}.`;
  const shown = JSON.stringify(value) ?? String(value);
  if (typeof value !== "object" || value === null || Array.isArray(value)) return problem(`got ${shown}`);
  const { reports, provenance } = value as { reports?: unknown; provenance?: unknown };
  if (provenance === null) {
    if (reports !== null) return problem("provenance is null but reports is not (reports without an evaluation are not the session's)");
    return { reports: null, provenance: null };
  }
  if (
    typeof provenance !== "object" ||
    Array.isArray(provenance) ||
    typeof (provenance as ReportsProvenance).evaluated_at !== "string" ||
    typeof (provenance as ReportsProvenance).stale !== "boolean"
  ) {
    return problem(`provenance must be { evaluated_at, stale } or null; got ${JSON.stringify(provenance) ?? String(provenance)}`);
  }
  if (!Array.isArray(reports)) return problem("provenance is present but reports is not an array (the evaluation's reports are missing)");
  return { reports, provenance: provenance as ReportsProvenance };
}

export interface ReportsProvenance {
  /** When the evaluation that produced these reports ran (ISO). */
  evaluated_at: string;
  /** The CQL or the dataset changed since that evaluation. */
  stale: boolean;
}

export type WorkerResponse =
  | { id: number; type: "boot"; ok: boolean; wheelVersion?: string; error?: string; bootMs?: number; capabilities?: { compose: ComposeCapability } }
  | { id: number; type: string; ok: false; error: string }
  | ({ id: number; type: string; ok: true } & Record<string, unknown>);

/** Payload envelopes are JSON strings crossing the worker boundary. */
export interface EnvelopePayload {
  envelope: string; // JSON-serialized capability envelope (schema: 1)
}
