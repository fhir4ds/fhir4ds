/**
 * The OMOP concept map, TRANSLATED FOR THE DATA THAT IS LOADED (owner, 2026-12-05).
 *
 * The 3.3-million-row Athena concept map used to be a Parquet file the browser downloaded, pinned by
 * release + md5 + byte length, and every OMOP Query joined it. The owner replaced that design: the map
 * is the terminology server's answer for the codes THIS dataset actually contains, collected at load,
 * translated in batches of 500 (`ConceptMap/$translate`), and materialised as one small table —
 * `concept_map_translations (source_system, source_code, concept_id)`.
 *
 * Why this is better than the file, in the owner's terms: no 27 MB transfer, no 3.3 M-row scan, no
 * "release" to re-pin, and a code the data has never had before is handled on the load that introduces
 * it (a changed dataset re-resolves its own code set — nothing is carried over).
 *
 * The flow, and each step is testable on its own:
 *
 *   1. COLLECT — `collectConceptCodes(resources, source.code_paths)`: every object in every resource
 *      that carries a string `system` AND a string `code`, plus the declared system-less code paths
 *      (`Patient.gender` is a bare `code`: its system is the one the person Query's join names).
 *   2. TRANSLATE — `translateConceptCodes`: one FHIR batch Bundle per 500 codes, every entry a
 *      `ConceptMap/$translate`. A "no correspondence" ANSWER is concept id `0` and is COUNTED, never
 *      dropped silently: `result: false`, a match the map marks `unmatched`/`disjoint` (R4 4.10.15.1), or
 *      the server's own labelled no-correspondence refusal (an OperationOutcome issue of `processing` —
 *      the shape the pinned server uses for a source system no vocabulary covers). A declaration that
 *      names the map's OWN version sends it as `conceptMapVersion` so the version rides the wire.
 *   3. CACHE — a verified result keyed by `(endpoint, map, the map's version when declared, release,
 *      dataset identity, code-set hash)`, so a reload of an unchanged dataset issues ZERO requests and a
 *      changed dataset issues its own.
 *   4. MATERIALISE — `conceptTranslationStatements`: drop + create + insert, the table the
 *      `athena_concept_map` Query reads.
 *
 * NOTHING here invents a mapping: a code the server ANSWERED "no correspondence" for keeps concept id 0,
 * which is OMOP's own "No matching concept". Every other way a batch can come back short THROWS a typed
 * `ConceptTranslationError` naming the operation, the endpoint, the status and the server's own detail,
 * and caches NOTHING — a server that cannot be reached, a batch the server refuses, a per-entry status
 * that is not 2xx (a 5xx, a 429, or a refusal that is about the REQUEST rather than the code), an entry
 * missing from the answer, and a 2xx answer that states nothing at all. A failure must never be
 * indistinguishable from "this code is not in the map" (v0.0.28 QA-17-001): were it read as concept id 0,
 * one transient response would be cached as an all-zero map and every reload would serve it.
 */

import { md5Text } from "./md5";

/** The name the owner chose for the derived table. Every OMOP Query reads it. */
export const CONCEPT_MAP_TABLE = "concept_map_translations";

/** The operation this module performs, named in every failure and in the example's declaration. */
export const CONCEPT_TRANSLATE_OPERATION = "ConceptMap/$translate";

/** The Athena concept map the terminology server serves (medterm4ds), and its target system. */
export const ATHENA_CONCEPT_MAP = "urn:medterm4ds:athena-conceptmap";
export const ATHENA_TARGET_SYSTEM = "urn:athena:concept-id";

/** The default endpoint when a document declares none (the terminology demo server). */
export const TERMINOLOGY_DEMO_ENDPOINT = "https://fhir4ds-terminology-demo-server.hf.space";

/** 500 codes per request: the batch size that keeps the body well under the server's 10 MB cap. */
export const TRANSLATION_BATCH_SIZE = 500;

/** The Cache API the resolved slices live in. A version bump abandons every entry. */
export const CONCEPT_TRANSLATIONS_CACHE = "fhir4ds-concept-translations-v1";

/** OMOP's "No matching concept": what an unmapped code answers, and what is COUNTED as unmapped. */
export const NO_MATCHING_CONCEPT = "0";

/**
 * A resource field that holds a primitive `code` with no `system` beside it, and the system the OMOP
 * mapping reads it as. `Patient.gender` is the one such field the OMOP Views emit
 * (`person-source-view.json`: `gender_source_value <- gender`) and the `person` Query names its system in
 * the join (`cm.source_system = 'http://hl7.org/fhir/administrative-gender'`).
 *
 * Every other OMOP code column reads `…coding.system` / `…coding.code`, i.e. a coding OBJECT, which the
 * walk in `collectConceptCodes` finds by itself. `Encounter.class` is a `Coding` in R4, so `visit_
 * occurrence.source_system` carries its own system and needs no entry here. The example's generator emits
 * this list into the document (it is derived from the Views it ships, never guessed at runtime).
 */
export interface ConceptCodePath {
  /** The FHIR resource type the field belongs to. */
  resource: string;
  /** The field's name on the resource (`gender`). */
  field: string;
  /** The code system the OMOP mapping reads that field as. */
  system: string;
}

/** The generator's derivation, also the fallback when a document declares none. */
export const OMOP_CODE_PATHS: readonly ConceptCodePath[] = [
  { resource: "Patient", field: "gender", system: "http://hl7.org/fhir/administrative-gender" },
];

/**
 * The `source` declaration a document carries (machine provenance, never fetched by the browser):
 * where the translations come from, which server release answered, and the vocabulary names the map's
 * `source_system` URIs are reported under.
 */
export interface ComposeConceptSource {
  /** The FHIR base URL the `$translate` batches are posted to (`…/fhir` is appended). */
  endpoint: string;
  /** The server's release, as IT names it — part of the cache key, so a new release re-asks. */
  release: string;
  /**
   * The ConceptMap's OWN version, when the map is versioned — sent as the operation's
   * `conceptMapVersion` input so the release rides the WIRE, not only the cache key.
   *
   * It is a different thing from `release` above: `release` is the server's artifact release (what its
   * descriptor names), while `conceptMapVersion` selects a version of the ConceptMap resource. The
   * pinned demo server's map is UNVERSIONED (`urn:medterm4ds:crosswalk`), and it refuses every
   * versioned spelling (measured 2026-12-06: `conceptMapVersion` → 400, `url|<version>` → 400, the
   * `conceptMap` parameter → unsupported), so the shipped example declares no version. Declaring one
   * against a server that supports versioned translations pins the answer on the wire; a version a
   * server refuses fails the batch loudly (see `translateBatch`) instead of writing concept id 0.
   */
  concept_map_version?: string;
  /** The operation performed, verbatim (`ConceptMap/$translate`). */
  operation: string;
  /** The concept map translated against. */
  concept_map: string;
  /** The target system a match's code is read from. */
  target_system: string;
  /** The derived table the translations land in. */
  table: string;
  /** Vocabulary id -> the source system URI it names (the descriptor's own map, as `vocabulary_id`). */
  vocabularies: Record<string, string>;
  /** The system-less code fields to collect (see `ConceptCodePath`). */
  code_paths?: ConceptCodePath[];
  /** Labels of the nodes whose SQL reads the table. */
  used_by: string[];
}

/** One distinct code the data carries, and the system it belongs to. */
export interface ConceptCode {
  system: string;
  code: string;
}

/** One resolved code: what the table stores (`concept_id` is `"0"` when the server has no correspondence). */
export interface ConceptTranslation extends ConceptCode {
  conceptId: string;
}

/** What one resolution did, for the line a person reads. */
export interface ConceptTranslationReport {
  /** Distinct codes the dataset carries. */
  codes: number;
  /** Codes the server answered with a concept id. */
  translated: number;
  /** Codes the server ANSWERED "no correspondence" for — stored as concept id 0. */
  unmatched: number;
  /** Batch requests this resolution issued (0 on a cache hit). */
  requests: number;
  /** True when the whole result came from the browser cache (no request at all). */
  cached: boolean;
  /** The table the rows landed in. */
  table: string;
}

/** A translation failure, typed: the operation, the endpoint, and what went wrong. */
export class ConceptTranslationError extends Error {
  readonly endpoint: string;
  /** HTTP status when the server answered with one; null when nothing answered. */
  readonly status: number | null;

  constructor(endpoint: string, message: string, status: number | null = null) {
    super(message);
    this.name = "ConceptTranslationError";
    this.endpoint = endpoint;
    this.status = status;
  }
}

const CODE_KEY_SEPARATOR = "\u0000";

/** The key one (system, code) pair is stored and looked up under. */
export function conceptKey(code: ConceptCode): string {
  return `${code.system}${CODE_KEY_SEPARATOR}${code.code}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Every distinct `(system, code)` pair the loaded resources carry.
 *
 * The walk is over the whole resource JSON: a coding object is `{system, code}` wherever it sits (a
 * `CodeableConcept.coding`, a `Coding`, an extension `valueCoding`, a `meta.tag`), and a mapping written
 * for one resource type would miss the rest. Codes are de-duplicated by `system|code`; the result is
 * sorted, so the same data always yields the same list (and therefore the same cache key).
 *
 * `paths` adds the declared system-less code fields (`Patient.gender`): a primitive `code` has no system
 * of its own, and the OMOP mapping reads it as a known vocabulary.
 */
export function collectConceptCodes(
  resources: readonly unknown[],
  paths: readonly ConceptCodePath[] = OMOP_CODE_PATHS,
): ConceptCode[] {
  const seen = new Map<string, ConceptCode>();
  const add = (system: unknown, code: unknown): void => {
    if (typeof system !== "string" || system === "") return;
    if (typeof code !== "string" || code === "") return;
    const key = `${system}${CODE_KEY_SEPARATOR}${code}`;
    if (!seen.has(key)) seen.set(key, { system, code });
  };
  const walk = (node: unknown): void => {
    if (Array.isArray(node)) {
      for (const item of node) walk(item);
      return;
    }
    if (!isRecord(node)) return;
    add(node.system, node.code);
    for (const value of Object.values(node)) walk(value);
  };
  for (const resource of resources) {
    walk(resource);
    if (!isRecord(resource) || typeof resource.resourceType !== "string") continue;
    for (const path of paths) {
      if (path.resource !== resource.resourceType) continue;
      add(path.system, resource[path.field]);
    }
  }
  return [...seen.values()].sort((a, b) =>
    a.system === b.system ? (a.code < b.code ? -1 : a.code > b.code ? 1 : 0) : a.system < b.system ? -1 : 1,
  );
}

/**
 * The loaded resources WITHOUT their ConceptMap resources.
 *
 * The concept map is the terminology server's translation of the codes the data carries (owner,
 * 2026-12-05): a `ConceptMap` in the data is neither the map the OMOP tables join nor a source of clinical
 * codes, so it is dropped when the dataset is staged — its `element.code`/`target.code` pairs would
 * otherwise be translated as if they were patient findings, and a View over ConceptMap would read as
 * though the concept ids depended on it.
 */
export function withoutConceptMapResources<T>(resources: readonly T[]): T[] {
  return resources.filter((resource) => {
    const type = isRecord(resource) ? resource.resourceType : undefined;
    return type !== "ConceptMap";
  });
}

/** The identity of the loaded dataset for the cache key: the sorted `Type/id` list, hashed. */
export function datasetIdentityOf(resources: readonly unknown[]): string {
  const ids: string[] = [];
  for (const resource of resources) {
    if (!isRecord(resource)) continue;
    const type = typeof resource.resourceType === "string" ? resource.resourceType : "";
    const id = typeof resource.id === "string" ? resource.id : "";
    ids.push(`${type}/${id}`);
  }
  ids.sort();
  return md5Text(ids.join("\n"));
}

/**
 * The hash of a code set: a changed dataset means a changed set, and so a different cache entry.
 *
 * SORTED inside, so the key never depends on the order the codes were collected in: the same data hashes
 * the same way however it was walked, and a reversed list cannot miss a cache entry it should hit.
 */
export function conceptCodeSetHash(codes: readonly ConceptCode[]): string {
  const lines = codes.map((c) => `${c.system}\u0001${c.code}`).sort();
  return md5Text(lines.join("\n"));
}

/**
 * The cache key of one resolved code set. EVERY input of the answer is in it: a different endpoint, map,
 * target system or server release is a different answer, and so is another dataset (its identity) or
 * another code set (its hash). A key that missed one of these would serve a stale map — the silent
 * wrong-answer class this project treats as a defect, not a speed-up.
 */
export function conceptTranslationCacheKey(
  source: Pick<
    ComposeConceptSource,
    "endpoint" | "concept_map" | "target_system" | "release" | "concept_map_version"
  >,
  datasetIdentity: string,
  codeSetHash: string,
): string {
  const params = new URLSearchParams({
    map: source.concept_map,
    target: source.target_system,
    release: source.release,
    dataset: datasetIdentity,
    codes: codeSetHash,
  });
  // A versioned map's version is part of the ANSWER: two versions of one map can translate the same
  // code differently. Absent (the common case) it is left out of the key, so an unversioned
  // declaration keeps the entry it already wrote.
  if (source.concept_map_version !== undefined) params.set("mapversion", source.concept_map_version);
  return `${source.endpoint.replace(/\/+$/, "")}/${CONCEPT_TRANSLATE_OPERATION}?${params.toString()}`;
}

/**
 * Why a run that declares `source` cannot materialise the map, or null when it can (REV-W-006).
 *
 * `translations` is wired whenever the document declares `source`, and the workers then materialised
 * `concept_map_translations` from `concepts?.codes ?? []`. A run that carried NO concept input therefore
 * built an empty table and answered 0 rows for the map node while reporting "Translated 0 of 0 codes" —
 * a 0-row answer from a missing INPUT, presented as data, which is the class this project calls a defect.
 *
 * An EMPTY code set is a real answer (the dataset carries no codable codes, and the FHIR-vocabulary
 * anchors still populate the table), so only `concepts` being ABSENT refuses.
 */
export function conceptTranslationInputProblem(
  source: Pick<ComposeConceptSource, "concept_map" | "target_system"> | null | undefined,
  concepts: { codes: readonly ConceptCode[] } | null | undefined,
): string | null {
  if (!source) return null;
  if (concepts) return null;
  return (
    `this run declares the concept map "${source.concept_map}" (target system ${source.target_system}) ` +
    `but carries no concept input for the dataset, so ${CONCEPT_MAP_TABLE} cannot be materialised. ` +
    `The run stops rather than answering 0 rows from a missing input.`
  );
}

/**
 * The IN-SESSION memo key: "this session already materialised this answer" (REV-W-001).
 *
 * It carries everything `conceptTranslationCacheKey` carries — endpoint, concept map, target system,
 * release, dataset identity, code-set hash — because the memo SHORT-CIRCUITS before the cache is ever
 * consulted. The workers used to key the memo on `${endpoint}|${release}|${datasetKey}|<codes>`, which
 * omitted the map and the target system, so re-pointing a workspace's `source` mid-session (another
 * concept map, or another target vocabulary) kept the previous map's concept ids for the rest of the
 * session: stale rows, no request, no notice. One expression, both workers.
 *
 * `session` is the app's remote-session identity where it has one (the Cleanroom's remote copies): a
 * different session is a different engine state, so it must not be served from the memo either.
 */
export function conceptTranslationMemoKey(
  source: Pick<
    ComposeConceptSource,
    "endpoint" | "concept_map" | "target_system" | "release" | "concept_map_version"
  >,
  datasetIdentity: string,
  codes: readonly ConceptCode[],
  session?: string | null,
): string {
  const cacheKey = conceptTranslationCacheKey(source, datasetIdentity, conceptCodeSetHash(codes));
  return session === undefined || session === null || session === "" ? cacheKey : `${session}\u0000${cacheKey}`;
}

/** Does `sql` read the derived table? Then its rows depend on the resolved translations. */
export function readsConceptMap(sql: string): boolean {
  return new RegExp(`\\b${CONCEPT_MAP_TABLE}\\b`).test(sql);
}

/** The batches one code set is translated in (500 per request). */
export function translationBatches(
  codes: readonly ConceptCode[],
  size: number = TRANSLATION_BATCH_SIZE,
): ConceptCode[][] {
  if (!Number.isInteger(size) || size <= 0) {
    throw new ConceptTranslationError("", `the translation batch size must be a positive integer (got ${String(size)})`);
  }
  const out: ConceptCode[][] = [];
  for (let at = 0; at < codes.length; at += size) out.push(codes.slice(at, at + size));
  return out;
}

/** What a `$translate` batch was told about the map — the parts of the declaration it needs. */
export interface TranslationTarget {
  endpoint: string;
  concept_map: string;
  target_system: string;
  /** The map's own version, sent as `conceptMapVersion`; absent for an unversioned map. */
  concept_map_version?: string;
}

/** One `part` of a `match` group: its equivalence, its concept, its source. */
interface MatchPart {
  name?: string;
  valueCode?: string;
  valueCoding?: { code?: string; system?: string };
  /**
   * `match.source` as R4 defines it: the canonical of the concept map the mapping came from.
   * (The pinned server reuses the same part name for the SOURCE CODING of a match, as a `valueCoding`
   * naming the code that was asked about — that is not a map and cannot contradict one.)
   */
  valueUri?: string;
  valueString?: string;
}

/** One entry of the batch response, as far as this module reads it. */
interface BatchResponseEntry {
  response?: {
    status?: string;
    outcome?: { issue?: Array<{ code?: string; diagnostics?: string }> };
  };
  resource?: {
    resourceType?: string;
    /** The entry's own OperationOutcome, when the server answers 4xx and carries no `response.outcome`. */
    issue?: Array<{ code?: string; diagnostics?: string }>;
    parameter?: Array<{
      name?: string;
      valueBoolean?: boolean;
      valueString?: string;
      part?: MatchPart[];
    }>;
  };
}

/**
 * One batch entry, read: a mapping, a stated absence of one, or a FAILURE that is not an answer.
 *
 * The distinction is the whole point of this module (v0.0.28 QA-17-001): only `mapped` and `unmapped`
 * say anything about the code, and only those may become a table row or a cached entry.
 */
type EntryReading =
  | { kind: "mapped"; conceptId: string }
  | { kind: "unmapped" }
  | { kind: "failed"; status: number | null; detail: string };

/** The `result` flag of a `$translate` answer, or null when the server omitted it. */
function answerResult(entry: BatchResponseEntry): boolean | null {
  for (const parameter of entry.resource?.parameter ?? []) {
    if (parameter.name !== "result") continue;
    if (typeof parameter.valueBoolean === "boolean") return parameter.valueBoolean;
  }
  return null;
}

/**
 * The R4 ConceptMap equivalence codes that say "there is NO mapping here".
 *
 * R4 4.10.15.1 defines `result` as "can only be true if at least one returned match has an
 * equivalence which is not unmatched or disjoint", i.e. the operation itself names `unmatched` and
 * `disjoint` as the two NON-mappings; a match carrying either is a note that a mapping is excluded,
 * never a concept id. This is a DENY-list on purpose: an allow-list would drop `specializes`,
 * `inexact`, `relatedto`, `wider`/`narrower` and `subsumes`/`subsumed-by`, all of which ARE mappings
 * (they qualify one, and the reference OMOP map answers `equivalent`).
 */
const NON_MAPPING_EQUIVALENCE = new Set(["unmatched", "disjoint"]);

/** One `match` group's equivalence code (`match.equivalence`, 0..1 in R4), or null when absent. */
function matchEquivalence(parts: MatchPart[] | undefined): string | null {
  for (const part of parts ?? []) {
    if (part.name !== "equivalence") continue;
    if (typeof part.valueCode === "string" && part.valueCode !== "") return part.valueCode;
  }
  return null;
}

/**
 * The concept map a `match` says it came from (`match.source`, 0..1 in R4), or null when it names none.
 *
 * Only a URI/string source can contradict the map that was asked for: R4 defines `match.source` as "the
 * canonical reference to the concept map from which this mapping comes from". The pinned server puts the
 * match's SOURCE CODING under the same part name as a `valueCoding` (measured 2026-12-06:
 * `{name:"source", valueCoding:{system:"http://loinc.org", code:"8480-6"}}`), which names the code that was
 * asked about, not a map — an absent or coding-shaped source is therefore "no statement", never a mismatch.
 */
function matchSourceMap(parts: MatchPart[] | undefined): string | null {
  for (const part of parts ?? []) {
    if (part.name !== "source") continue;
    if (typeof part.valueUri === "string" && part.valueUri.trim() !== "") return part.valueUri.trim();
    if (typeof part.valueString === "string" && part.valueString.trim() !== "") return part.valueString.trim();
  }
  return null;
}

/** Is `candidate` the concept map `declared`, ignoring a `|version` suffix and a trailing slash? */
function sameConceptMap(candidate: string, declared: string): boolean {
  const canonical = (value: string): string =>
    value.trim().replace(/\|.*$/, "").replace(/\/+$/, "");
  return canonical(candidate) === canonical(declared);
}

/**
 * The concept id a `Parameters` answer carries, or null when it reports no mapping.
 *
 * Four rules, all from R4 4.10.15.1:
 *  - `result: false` means "no correspondence" for the whole answer, whatever else it carries;
 *  - a match whose `equivalence` is `unmatched`/`disjoint` is not a mapping and is SKIPPED, so a real
 *    match later in the answer still wins (the first-match-wins reading let an `unmatched` match beat
 *    the `equivalent` one — v0.0.28 QA-13-001);
 *  - a match the server attributes to ANOTHER concept map is skipped too, when it says so at all
 *    (`match.source`, 0..1 — an absent source is not a mismatch; v0.0.28 QA-17-002);
 *  - only a coding in the declared target system is that code's concept id.
 */
function conceptIdOf(entry: BatchResponseEntry, target: TranslationTarget): string | null {
  if (answerResult(entry) === false) return null;
  for (const parameter of entry.resource?.parameter ?? []) {
    if (parameter.name !== "match") continue;
    const equivalence = matchEquivalence(parameter.part);
    if (equivalence !== null && NON_MAPPING_EQUIVALENCE.has(equivalence.toLowerCase())) continue;
    const from = matchSourceMap(parameter.part);
    if (from !== null && !sameConceptMap(from, target.concept_map)) continue;
    for (const part of parameter.part ?? []) {
      if (part.name !== "concept") continue;
      const coding = part.valueCoding ?? {};
      if (coding.system !== target.target_system) continue;
      if (typeof coding.code === "string" && coding.code !== "") return coding.code;
    }
  }
  return null;
}

/**
 * The HTTP status one batch-response entry reports, or null when it reports none this module can read.
 *
 * `Bundle.entry.response.status` is 1..1 ("the status code returned by processing this entry"), but it is
 * a STRING and servers do spell it `"200 OK"` as well as `"200"`, so the leading three digits are the code.
 */
function statusCodeOf(entry: BatchResponseEntry): number | null {
  const status = entry.response?.status;
  if (typeof status !== "string") return null;
  const match = /^(\d{3})(?:\b|$)/.exec(status.trim());
  return match === null ? null : Number(match[1]);
}

/** The first issue an entry reports (its own OperationOutcome, else its `response.outcome`). */
function issueOf(entry: BatchResponseEntry): { code?: string; diagnostics?: string } {
  return entry.response?.outcome?.issue?.[0] ?? entry.resource?.issue?.[0] ?? {};
}

/**
 * The R4 `IssueType` codes with which a server states an outcome about the CODE it was asked about, rather
 * than a defect in the request it was sent.
 *
 * Measured on the pinned server (2026-12-06), which expresses "no correspondence" two ways: a `200` with
 * `result: false` (the ordinary case), and — for a source SYSTEM no vocabulary covers, e.g.
 * `http://hl7.org/fhir/administrative-gender` — a per-entry `400` whose OperationOutcome says
 * `code: "processing"`, "Source system '…' has no Athena vocabulary correspondence". A request it refuses
 * answers `400` too but labels it `code: "invalid"` (`conceptMapVersion is not supported…`, an unsupported
 * parameter, a versioned map reference).
 *
 * So a 4xx is an ANSWER only when the server labels it `processing`; every other 4xx — `invalid`,
 * `forbidden`, `not-supported`, `security`, an unlabelled refusal — is a failure that must be loud. The set
 * is deliberately narrow: reading an unlabelled refusal as "no correspondence" is exactly the all-zero map
 * this module refuses (QA-17-001), while a wrongly-loud failure names the status and the server's detail
 * and caches nothing.
 */
const ANSWER_ISSUE_CODES = new Set(["processing"]);

/** Does a 2xx answer state anything about the code at all (`result` 1..1, or at least one `match`)? */
function statesAnAnswer(entry: BatchResponseEntry): boolean {
  for (const parameter of entry.resource?.parameter ?? []) {
    if (parameter.name === "result" && typeof parameter.valueBoolean === "boolean") return true;
    if (parameter.name === "match") return true;
  }
  return false;
}

/**
 * Read one batch entry as an ANSWER or a FAILURE (v0.0.28 QA-17-001).
 *
 * (a) A 2xx answer that states something about the code is an ANSWER: a concept id in the declared target
 *     system, or "no correspondence" (`result: false`, an `unmatched`/`disjoint` match, a match in another
 *     system). A 4xx the server labels `processing` is its own no-correspondence answer — the pinned
 *     server's second shape, see ANSWER_ISSUE_CODES.
 * (b) A 5xx, a 429, any other non-2xx, a status that is missing or unreadable, and a 2xx that carries
 *     neither a `result` nor a `match` are FAILURES: nothing was said about this code.
 */
function readEntry(entry: BatchResponseEntry, target: TranslationTarget): EntryReading {
  const status = statusCodeOf(entry);
  if (status === null) {
    const reported = entry.response?.status;
    return {
      kind: "failed",
      status: null,
      detail:
        reported === undefined
          ? "the answer carries no per-entry status"
          : `the answer's per-entry status is not an HTTP status (${JSON.stringify(reported)})`,
    };
  }
  if (status >= 200 && status < 300) {
    const conceptId = conceptIdOf(entry, target);
    if (conceptId !== null) return { kind: "mapped", conceptId };
    if (statesAnAnswer(entry)) return { kind: "unmapped" };
    // R4 makes `result` 1..1: an answer that carries neither `result` nor `match` states nothing, so it is
    // not "this code is not in the map".
    return { kind: "failed", status, detail: `${status} with neither a result nor a match` };
  }
  const issue = issueOf(entry);
  const issueCode = typeof issue.code === "string" ? issue.code.trim().toLowerCase() : "";
  if (status >= 400 && status < 500 && ANSWER_ISSUE_CODES.has(issueCode)) return { kind: "unmapped" };
  const detail = [
    `${status}`,
    issueCode === "" ? "" : ` ${issueCode}`,
    typeof issue.diagnostics === "string" && issue.diagnostics !== "" ? `: ${issue.diagnostics}` : "",
  ].join("");
  return { kind: "failed", status, detail };
}

/**
 * POST one batch and return one concept id per code (index-aligned; `null` = no correspondence).
 *
 * A response that is not OK is a THROW: the whole batch failed, so nothing about those codes is known and
 * a 0-fill would be a lie. A per-ENTRY answer is read by `readEntry`: a stated "no correspondence" (a
 * `result: false`, an `unmatched`/`disjoint` match, or the server's own `processing`-labelled refusal) is
 * concept id 0, and EVERYTHING ELSE — a 5xx, a 429, a refusal about the request itself, a missing entry, a
 * 2xx that states nothing — is a THROW naming the code, the endpoint, the status and the server's detail.
 * Reading a failed entry as "no correspondence" is the all-zero map of v0.0.28 QA-17-001, which then gets
 * CACHED and served on every reload.
 *
 * There is deliberately NO retry: this module cannot tell a transient failure from a permanent one without
 * guessing, a guessed retry hides the first failure, and nothing is cached on the failure path — so the
 * next load (or the user's next run) asks the server again, which is the honest retry.
 */
async function translateBatch(
  batch: readonly ConceptCode[],
  target: TranslationTarget,
  fetchImpl: typeof fetch,
): Promise<Array<string | null>> {
  const url = `${target.endpoint.replace(/\/+$/, "")}/fhir`;
  const entries = batch.map((code, index) => ({
    fullUrl: `urn:uuid:concept-${index}`,
    request: { method: "POST", url: CONCEPT_TRANSLATE_OPERATION },
    resource: {
      resourceType: "Parameters",
      parameter: [
        { name: "url", valueUri: target.concept_map },
        { name: "system", valueUri: code.system },
        { name: "code", valueCode: code.code },
        // R4 names this input `targetsystem` (lowercase). The pinned demo server accepts any casing,
        // but a strict server that does not recognize the name IGNORES it and then answers matches in
        // any target system — every one of which this module filters out, giving concept id 0 for the
        // whole dataset with no error naming the cause (v0.0.28 QA-13-003).
        { name: "targetsystem", valueUri: target.target_system },
        // The map's own version rides the WIRE when the declaration names one (v0.0.28 QA-13-002).
        ...(target.concept_map_version === undefined
          ? []
          : [{ name: "conceptMapVersion", valueString: target.concept_map_version }]),
      ],
    },
  }));
  let response: Response;
  try {
    response = await fetchImpl(url, {
      method: "POST",
      headers: { "Content-Type": "application/fhir+json", Accept: "application/fhir+json" },
      body: JSON.stringify({ resourceType: "Bundle", type: "batch", entry: entries }),
      credentials: "omit",
    });
  } catch (err) {
    throw new ConceptTranslationError(
      target.endpoint,
      `${CONCEPT_TRANSLATE_OPERATION} could not be reached at ${url} (${err instanceof Error ? err.message : String(err)}); no concept map is available for this dataset`,
    );
  }
  if (!response.ok) {
    // The demo server refuses an origin it does not allow with a JSON body saying so: it goes in the
    // message, because "403" alone would send a reader looking in the wrong place.
    let detail = "";
    try {
      const body = (await response.json()) as { detail?: unknown; issue?: Array<{ diagnostics?: string }> };
      if (typeof body.detail === "string" && body.detail !== "") detail = body.detail;
      else if (typeof body.issue?.[0]?.diagnostics === "string") detail = body.issue[0].diagnostics;
    } catch {
      // A refusal without a readable body still fails, just with less to say.
    }
    throw new ConceptTranslationError(
      target.endpoint,
      `${CONCEPT_TRANSLATE_OPERATION} at ${url} answered HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ""}${detail ? ` (${detail})` : ""}; no concept map is available for this dataset`,
      response.status,
    );
  }
  let bundle: { entry?: BatchResponseEntry[] };
  try {
    bundle = (await response.json()) as { entry?: BatchResponseEntry[] };
  } catch (err) {
    throw new ConceptTranslationError(
      target.endpoint,
      `${CONCEPT_TRANSLATE_OPERATION} at ${url} answered something that is not a FHIR Bundle (${err instanceof Error ? err.message : String(err)})`,
      response.status,
    );
  }
  const answer = bundle.entry ?? [];
  if (answer.length !== batch.length) {
    // A short or long answer would silently pair codes with other codes' concept ids.
    throw new ConceptTranslationError(
      target.endpoint,
      `${CONCEPT_TRANSLATE_OPERATION} answered ${answer.length} entries for ${batch.length} codes; the batch's answers cannot be paired with its questions`,
      response.status,
    );
  }
  const readings = answer.map((entry) => readEntry(entry, target));
  const failures = readings
    .map((reading, index) => ({ reading, index }))
    .filter(
      (item): item is { reading: Extract<EntryReading, { kind: "failed" }>; index: number } =>
        item.reading.kind === "failed",
    );
  if (failures.length > 0) {
    const first = failures[0];
    const code = batch[first.index];
    const one = batch.length === 1;
    if (target.concept_map_version !== undefined && failures.length === answer.length) {
      // A version-pinned request that was refused for EVERY entry is a refusal of the REQUEST, not N
      // independent "no correspondence" answers: the same codes answer fine without the pin. Were it
      // read as "nothing mapped", the whole dataset would silently become concept id 0 with a count
      // that looks like a bad map — the class this project refuses to ship (v0.0.28 QA-13-002).
      throw new ConceptTranslationError(
        target.endpoint,
        `${CONCEPT_TRANSLATE_OPERATION} at ${url} refused every entry of this batch for concept map version ` +
          `${JSON.stringify(target.concept_map_version)} (${answer.length} of ${batch.length}${first ? `, first: ${first.reading.detail}` : ""}); ` +
          `a server that cannot translate a versioned concept map refuses every entry, so this run stops rather than ` +
          `writing concept id ${NO_MATCHING_CONCEPT} for the whole dataset`,
        first.reading.status,
      );
    }
    throw new ConceptTranslationError(
      target.endpoint,
      `${CONCEPT_TRANSLATE_OPERATION} at ${url} did not answer ${failures.length} of ${batch.length} ` +
        `${one ? "code" : "codes"} (first: ${code.system} ${code.code} — ${first.reading.detail}); ` +
        `a failed answer is not "no correspondence", so this run stops rather than writing concept id ` +
        `${NO_MATCHING_CONCEPT} for a code the server never answered, and nothing is cached`,
      first.reading.status,
    );
  }
  return readings.map((reading) => (reading.kind === "mapped" ? reading.conceptId : null));
}

/** The Cache API surface this module uses — injected so the tests need no browser. */
export interface CacheLike {
  match(request: string): Promise<Response | undefined>;
  put(request: string, response: Response): Promise<void>;
  delete(request: string): Promise<boolean>;
}

export interface CacheStorageLike {
  open(name: string): Promise<CacheLike>;
}

export interface ResolveTranslationsOptions {
  fetchImpl?: typeof fetch;
  /** Injected in tests; defaults to the platform's `caches` (absent → every load asks the server). */
  caches?: CacheStorageLike | null;
  batchSize?: number;
  onProgress?: (done: number, total: number) => void;
}

/** The rows of a stored resolution: `[system, code, conceptId]` triples, exactly what the table holds. */
type StoredResolution = Array<[string, string, string]>;

function rowsOf(translations: readonly ConceptTranslation[]): StoredResolution {
  return translations.map((t) => [t.system, t.code, t.conceptId]);
}

function translationsOf(rows: unknown): ConceptTranslation[] | null {
  if (!Array.isArray(rows)) return null;
  const out: ConceptTranslation[] = [];
  for (const row of rows) {
    if (!Array.isArray(row) || row.length !== 3) return null;
    const [system, code, conceptId] = row as unknown[];
    if (typeof system !== "string" || typeof code !== "string" || typeof conceptId !== "string") return null;
    out.push({ system, code, conceptId });
  }
  return out;
}

/** A cache we cannot use is a NOTE (the load still works, it just asks the server); never silence. */
export interface ResolutionOutcome {
  translations: ConceptTranslation[];
  report: ConceptTranslationReport;
  notes: string[];
}

async function cacheStorageOf(injected: CacheStorageLike | null | undefined): Promise<CacheStorageLike | null> {
  if (injected !== undefined) return injected;
  return ((globalThis as { caches?: CacheStorageLike }).caches ?? null) as CacheStorageLike | null;
}

/**
 * Resolve a code set against the terminology server: a cache hit answers with ZERO requests, a miss asks
 * in batches of 500 and stores the result.
 *
 * An unchanged dataset therefore costs nothing on a reload, and a changed one asks for its OWN codes —
 * including a code the data has never carried before, which is the owner's explicit requirement.
 */
export async function resolveConceptTranslations(
  source: Pick<
    ComposeConceptSource,
    "endpoint" | "concept_map" | "target_system" | "release" | "concept_map_version"
  >,
  codes: readonly ConceptCode[],
  datasetIdentity: string,
  options: ResolveTranslationsOptions = {},
): Promise<ResolutionOutcome> {
  const target: TranslationTarget = {
    endpoint: source.endpoint,
    concept_map: source.concept_map,
    target_system: source.target_system,
    ...(source.concept_map_version === undefined ? {} : { concept_map_version: source.concept_map_version }),
  };
  const notes: string[] = [];
  const key = conceptTranslationCacheKey(source, datasetIdentity, conceptCodeSetHash(codes));
  const storage = await cacheStorageOf(options.caches);
  let cache: CacheLike | null = null;
  if (!storage) {
    notes.push(
      "the browser cache is unavailable in this context, so this dataset's codes are translated on every load",
    );
  } else {
    try {
      cache = await storage.open(CONCEPT_TRANSLATIONS_CACHE);
    } catch (err) {
      notes.push(
        `the browser cache could not be opened (${err instanceof Error ? err.message : String(err)}), so this dataset's codes are translated on every load`,
      );
    }
  }
  if (cache) {
    let hit: Response | undefined;
    try {
      hit = await cache.match(key);
    } catch (err) {
      notes.push(
        `the browser cache could not be read (${err instanceof Error ? err.message : String(err)}), so this dataset's codes were translated again`,
      );
    }
    if (hit) {
      let stored: unknown = null;
      try {
        stored = await hit.json();
      } catch (err) {
        notes.push(
          `the cached translation of this dataset could not be read (${err instanceof Error ? err.message : String(err)}), so it was translated again`,
        );
      }
      const translations = translationsOf(stored);
      // A cached list that does not cover THIS code set is a damaged entry: drop it and ask.
      if (translations && translations.length === codes.length && covers(codes, translations)) {
        return {
          translations,
          report: reportOf(codes, translations, 0, true),
          notes,
        };
      }
      if (translations) {
        notes.push("the cached translation of this dataset did not cover its codes, so it was dropped and translated again");
        try {
          await cache.delete(key);
        } catch {
          // A stale entry we cannot drop is re-tried next time; the answer is still right.
        }
      }
    }
  }

  const batches = translationBatches(codes, options.batchSize);
  const collected: Array<string | null> = [];
  const fetchImpl = options.fetchImpl ?? fetch;
  for (const [index, batch] of batches.entries()) {
    const answers = await translateBatch(batch, target, fetchImpl);
    collected.push(...answers);
    options.onProgress?.(
      Math.min((index + 1) * (options.batchSize ?? TRANSLATION_BATCH_SIZE), codes.length),
      codes.length,
    );
  }
  const translations: ConceptTranslation[] = codes.map((code, index) => ({
    system: code.system,
    code: code.code,
    conceptId: collected[index] ?? NO_MATCHING_CONCEPT,
  }));
  if (cache) {
    try {
      await cache.put(
        key,
        new Response(JSON.stringify(rowsOf(translations)), {
          headers: { "content-type": "application/json", "x-fhir4ds-release": source.release },
        }),
      );
    } catch (err) {
      notes.push(
        `the resolved translation could not be stored (${err instanceof Error ? err.message : String(err)}), so the next load asks the server again`,
      );
    }
  }
  return { translations, report: reportOf(codes, translations, batches.length, false), notes };
}

/** Does a cached list answer every code of this set? (Same set, same order — the key is its hash.) */
function covers(codes: readonly ConceptCode[], translations: readonly ConceptTranslation[]): boolean {
  return codes.every((code, index) => translations[index]?.system === code.system && translations[index]?.code === code.code);
}

function reportOf(
  codes: readonly ConceptCode[],
  translations: readonly ConceptTranslation[],
  requests: number,
  cached: boolean,
): ConceptTranslationReport {
  const unmatched = translations.filter((t) => t.conceptId === NO_MATCHING_CONCEPT).length;
  return {
    codes: codes.length,
    translated: translations.length - unmatched,
    unmatched,
    requests,
    cached,
    table: CONCEPT_MAP_TABLE,
  };
}

/** `Translated 71 of 79 codes; 8 could not be mapped` — the ONE line a resolution is reported with. */
export function translationLine(report: ConceptTranslationReport): string {
  const codes = `${report.translated} of ${report.codes} ${report.codes === 1 ? "code" : "codes"}`;
  const misses = `${report.unmatched} could not be mapped`;
  return `Translated ${codes}; ${misses}`;
}

function sqlLiteral(text: string): string {
  return `'${text.replace(/'/g, "''")}'`;
}

/**
 * The statements that materialise `concept_map_translations`: drop, create, then one INSERT per
 * `batch` rows (a single giant VALUES list spikes DuckDB-WASM's parse memory).
 *
 * The shape is fixed by the owner: `(source_system VARCHAR, source_code VARCHAR, concept_id VARCHAR)`.
 * `concept_id` is text on purpose — OMOP concept ids are identifiers, and an unmapped code's 0 must be
 * distinguishable from "no row" at the join site.
 */
export function conceptTranslationStatements(
  report: { table: string },
  translations: readonly ConceptTranslation[],
  batch = 500,
): string[] {
  const table = `"${report.table.replace(/"/g, '""')}"`;
  const statements = [
    `DROP TABLE IF EXISTS ${table}`,
    `CREATE TABLE ${table} (source_system VARCHAR, source_code VARCHAR, concept_id VARCHAR)`,
  ];
  for (let at = 0; at < translations.length; at += batch) {
    const values = translations
      .slice(at, at + batch)
      .map((t) => `(${sqlLiteral(t.system)}, ${sqlLiteral(t.code)}, ${sqlLiteral(t.conceptId)})`)
      .join(", ");
    statements.push(`INSERT INTO ${table} VALUES ${values}`);
  }
  return statements;
}

/** The declaration's problem, or null when it is well-shaped. */
export function conceptSourceProblem(source: unknown, at = "source"): string | null {
  if (!isRecord(source)) return `${at} must be an object describing the terminology server.`;
  for (const key of ["endpoint", "release", "operation", "concept_map", "target_system", "table"] as const) {
    if (typeof source[key] !== "string" || String(source[key]).trim() === "") {
      return `${at}.${key} must be a non-empty string.`;
    }
  }
  if (!/^https:\/\//.test(String(source.endpoint))) return `${at}.endpoint must be an HTTPS base URL.`;
  if (source.operation !== CONCEPT_TRANSLATE_OPERATION) {
    return `${at}.operation must be ${CONCEPT_TRANSLATE_OPERATION}.`;
  }
  if (source.table !== CONCEPT_MAP_TABLE) return `${at}.table must be ${CONCEPT_MAP_TABLE}.`;
  if (source.concept_map_version !== undefined) {
    if (typeof source.concept_map_version !== "string" || source.concept_map_version.trim() === "") {
      return `${at}.concept_map_version must be a non-empty string when present (it is sent as conceptMapVersion).`;
    }
  }
  const vocabularies = source.vocabularies;
  if (!isRecord(vocabularies) || Object.keys(vocabularies).length === 0) {
    return `${at}.vocabularies must name at least one vocabulary id -> system URI.`;
  }
  for (const [label, uri] of Object.entries(vocabularies)) {
    if (typeof uri !== "string" || uri.trim() === "") return `${at}.vocabularies["${label}"] must be a system URI.`;
  }
  if (source.code_paths !== undefined) {
    if (!Array.isArray(source.code_paths)) return `${at}.code_paths must be a list of code fields.`;
    for (const [i, path] of source.code_paths.entries()) {
      if (!isRecord(path)) return `${at}.code_paths[${i}] must be an object.`;
      for (const key of ["resource", "field", "system"] as const) {
        if (typeof path[key] !== "string" || String(path[key]).trim() === "") {
          return `${at}.code_paths[${i}].${key} must be a non-empty string.`;
        }
      }
    }
  }
  if (!Array.isArray(source.used_by) || source.used_by.length === 0) {
    return `${at}.used_by must list the labels of the nodes that read the table.`;
  }
  for (const label of source.used_by) {
    if (typeof label !== "string" || label.trim() === "") return `${at}.used_by must name node labels.`;
  }
  return null;
}
