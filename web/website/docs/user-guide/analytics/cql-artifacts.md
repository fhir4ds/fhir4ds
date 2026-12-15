---
id: cql-artifacts
title: Distributing CQL Artifacts
sidebar_label: CQL Artifacts
description: "Resolve, pin, and verify a CQL measure's include closure from FHIR packages, wire it into the translator, and report terminology readiness — offline-first and content-addressed."
---

# Distributing CQL Artifacts

A CQL measure is rarely one file. A measure `include`s `FHIRHelpers`, which
includes nothing, while its siblings include `QICoreCommon`, which includes
`FHIRCommon`, which references thirty value sets. Getting that closure onto a
machine — reproducibly, verifiably, and without vendoring it into the wheel — is
the problem this module solves.

`fhir4ds.cql.artifacts` closes four gaps that nothing else in the ecosystem
closes today:

| capability | what it does |
|---|---|
| **Resolve** | walks a FHIR package's dependency closure *and* the CQL `include` graph inside it, and fetches the bytes |
| **Pin** | writes a content-addressed lock so the same closure reproduces later, offline, byte-for-byte |
| **Wire** | drops into the existing `CQLToSQLTranslator(library_loader=…)` seam |
| **Report** | terminology readiness over the closure's value-set *references* — no codes, no expansions, no hosting |

:::info[What this is not]
FHIR4DS is **not** a registry and hosts nothing. It joins the existing FHIR
package federation — a static RSS feed plus tarballs anywhere — and builds only
the layer with no incumbent: the CQL include closure and its readiness.
:::

Nothing here runs unless you ask for it: `library_path=` and `include_paths=`
behave exactly as before, and `import fhir4ds` neither loads this module nor
touches the network.

---

## 1. Quick start

```bash
# Resolve a published package, walk its closure, and pin it
fhir4ds package lock hl7.fhir.uv.cql#2.0.0 --out fhir4ds-lock.json

# Check a warm store against that lock (no network)
fhir4ds package verify fhir4ds-lock.json

# What terminology does this closure actually need?
fhir4ds package readiness fhir4ds-lock.json --json readiness.json --csv readiness.csv
```

`lock` downloads every package in the closure into a content-addressed store
(default `~/.cache/fhir4ds/packages`), writes the lock, and prints the digest:

```text
wrote fhir4ds-lock.json
  digest:           sha256:06cafd58a4bd248b120847bff26419c4816e1ed9e0f6d11b9f32ff609b499a77
  libraries:        13
  terminology refs: 32
  value sets:       13
```

That digest is the identity of the closure. Resolving the same package through a
feed instead of a registry produces the **same** digest, because identity is the
bytes — not the origin, not the version string, not the timestamp.

---

## 2. Wiring it into translation

The resolved closure plugs into the translator's existing seam:

```python
from fhir4ds.cql.artifacts import PackageRef, resolve_closure, PackageLibraryLoader
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator

closure = resolve_closure(PackageRef("hl7.fhir.uv.cql", "2.0.0"))
translator = CQLToSQLTranslator(library_loader=PackageLibraryLoader(closure))

# Every `include` now resolves out of the pinned closure, not a directory
sql = translator.translate_library(parse_cql(measure_cql_text))
```

A library resolved from a package translates to SQL **identical** to the same
library resolved from a directory of `.cql` files; that parity is the referee
for this adapter, not a hand-written expectation table.

Two details worth knowing:

- **The closure is resolved eagerly and the loader is version-blind.** The seam
  carries one name and cannot express a version — that is the point: closure
  walking is what resolves versions, so reproducibility cannot depend on include
  order. If two versions of one library are in the closure, the loader raises
  rather than guessing.
- **The loader raises for an unknown include** instead of returning `None`. The
  translator already catches per candidate and folds the message into its
  `TranslationError`, so a raise produces *more* diagnostics, not fewer — the
  error names the include you asked for.

---

## 3. The lock

The lock is written as `fhir4ds-lock.json`, and also dropped inside a built
artifact at `package/fhir4ds-lock.json`.

```json
{
  "schema": "fhir4ds-artifact-lock/1",
  "digest": "sha256:…",
  "identity": {
    "root": { "id": "hl7.fhir.uv.cql", "version": "2.0.0" },
    "packages":  [ { "id": "…", "version": "…", "sha256": "…", "bytes": 699052 } ],
    "libraries": [ { "name": "FHIRHelpers", "version": "4.0.1", "package": "…",
                     "path": "package/Library-FHIRHelpers.json", "sha256": "…",
                     "includes": [ { "path": "…", "version": "…", "alias": "…" } ] } ],
    "valuesets": [ "http://cts.nlm.nih.gov/fhir/ValueSet/…" ]
  },
  "provenance": { "generated_at": "…", "producer": { "name": "fhir4ds", "version": "…" } }
}
```

### Digest over identity only

`digest = sha256(canonical(identity))`. `provenance` is **outside** the projection
by construction: the tarball URL, the source, the feed and the timestamp all
differ per origin and per run for *identical bytes*. So:

- two teams resolving the same bytes through a feed and through a registry get the
  same digest;
- two processes with different `PYTHONHASHSEED` values get the same digest;
- **compare locks by `digest`, never by `diff`** — a diff will show provenance
  churn that is not drift.

`identity.valuesets` is a sorted list of value-set canonicals. It carries no
`code`, no `expansion` and no `contains`: reference-level pinning is what makes
the lock publishable at all.

### Verification is a verdict, not a boolean

`fhir4ds package verify` distinguishes four outcomes, and the distinction is the
point:

| outcome | meaning | what to do |
|---|---|---|
| `match` | every digest reproduced | nothing |
| `changed` | a package or library resolves to **different bytes** than the lock records | upstream republished (a `-snapshot`/`-ballot` moving in place); review the new bytes, then re-pin |
| `missing` | the bytes are absent from the store | resolve online once, or restore the store |
| `mismatch` | the bytes are present but hash wrong | **treat as corruption or tampering** — do not use them |

`changed` and `mismatch` are deliberately different: one means "upstream moved",
the other "this file is not what it claims". Collapsing them would hide the more
dangerous case.

:::warning[Trust model]
A lock proves **"these are the bytes I resolved"**, not **"these are the bytes the
author published"**. Verification is integrity, not authenticity. First resolution
is trust-on-first-use, and a digest change is the detection signal. Feeds
advertise optional signing keys; v0 records the feed URL and `pubDate` so a future
signing implementation has the material, and verifies nothing.
:::

---

## 4. Offline and air-gapped use

`--offline` never constructs a network client at all. The pre-flight diffs the
lock's digests against the store **before** any fetch and fails with every missing
digest at once:

```text
offline resolve cannot start: 2 package(s) absent from the store
(org.fhir4ds.demo#1.0.0 needs 9f2c…; hl7.fhir.uv.cql#2.0.0 needs 41ab…).
No network request was attempted.
```

The usual workflow is: resolve once on a connected machine (populating
`~/.cache/fhir4ds/packages`), copy that directory plus the lock, then work
offline forever.

`resolve --out DIR` materialises the closure as `<id>@<version>/…` plus
`fhir4ds-lock.json`. Materialisation is atomic — a failed resolve leaves nothing
behind, so a later command cannot mistake a half-built closure for a complete one.

---

## 5. Readiness: what the closure needs from terminology

```bash
fhir4ds package readiness fhir4ds-lock.json
```

Every value-set reference in the closure gets one of four verdicts:

| status | meaning |
|---|---|
| `resolved` | the closure ships a `ValueSet` with that canonical. `has_expansion` tells you whether a consumer can enumerate it (`false` = compose-only) |
| `access_gated` | the canonical is a licensed terminology (VSAC, SNOMED CT, ICD-10, CPT, …) that no package ships. A **fact, not a failure** — bring your licence |
| `missing` | absent everywhere and not gated: content the closure genuinely needs and does not have |
| `drifted` | the same canonical appears in two packages with a different version, `lastUpdated` or content hash |

The gated prefixes are **data**, not code
(`fhir4ds/cql/resources/artifact/gated_terminology_patterns.json`), loaded lazily
so importing the package never reads a file.

**The report carries references, never content** — no code lists, no expansions.
That is precisely why it can be published and shared where a terminology extract
could not.

### Exit status is a publish gate

`readiness` exits **1** when the report is not `ok` — a `missing` value set, a
dangling edge, an ambiguity or an unresolvable required library. Wire it into CI
and a broken artifact cannot ship.

---

## 6. Closure diagnostics

Terminology status is only half of what a publisher needs, so the same report
surfaces graph defects:

| diagnostic | meaning |
|---|---|
| `dangling_edges` | an edge whose `(canonical, version)` resolves nowhere — the edge, the declaring library, the requested version and the versions actually available |
| `ambiguities` | one canonical resolving to two different contents |
| `unclassified_edges` | a `depends-on` target that is neither a Library/ModelInfo canonical nor a recognisable value-set/code-system URL |
| `unresolved_opaque_required` | an edge targets a `Library` with no readable CQL/ELM that is not a model definition |

Real example — HL7's own `hl7.fhir.uv.cql#2.0.0`:

```text
dangling: …/Library/FHIRHelpers|2.0.0  <- ELMExample       available: FHIRHelpers|4.0.1
dangling: …/qicore/Library/QICore-ModelInfo|4.1.1 <- module-example   (another package)
dangling: …/Library/FHIRHelpers|2.0.0  <- module-example   available: FHIRHelpers|4.0.1
```

:::note[Diagnostics, not repairs]
A dangling edge is **reported and never silently satisfied** — not by another
version, not by a name match, not by a package-id guess. The edge above asks for a
version that package does not contain, and the useful answer is a named diagnostic
that finds this class of authoring defect in any publisher's package.
:::

### How resolution works

Two facts decide it:

1. **Declared edges first.** `Library.relatedArtifact[type=depends-on]` is
   authoritative — the IG Publisher already emits it, and it covers the
   `$data-requirements` contract. Only a library that declares nothing falls back
   to its CQL/ELM `include` graph.
2. **The resolution key is `(canonical url, version)` across the whole closure** —
   never package id, never name, never "nearest version". That is not pedantry:
   when a name-based fallback exists, exactly the broken edge above *silently
   succeeds* and is wrong.

A versionless edge (`…/Library/FHIRCommon`, no `|version`) resolves when the URL
is unambiguous and is reported as an ambiguity when two versions are present.
Edges are classified before they are touched, because `relatedArtifact` mixes
target kinds: Library, ModelInfo (a `model-definition` Library — a legitimate
opaque leaf), ValueSet, and CodeSystem (including FHIR's own
`hl7.org/fhir/observation-status` and `hl7.org/fhir/sid/icd-10-cm`).

---

## 7. Publishing an artifact

```bash
fhir4ds package build ./measures --out-dir dist --id org.example.sepsis --version 1.0.0
fhir4ds package feed dist --base-url https://example.org/packages --out package-feed.xml
```

`build` writes a standard FHIR package: `package.json`, one `Library` per `.cql`
file with the CQL as base64 `content[]`, and — only if you supply it — your ELM,
carried byte-for-byte. **FHIR4DS does not generate ELM.**

What it does add is the one check nobody else can run: **does this compile for
FHIR4DS**. Every library is parsed and translated before the tarball is written,
so a measure that will not translate fails at publish time instead of in your
consumer's support queue. The verdicts are advisory metadata inside the package
(`package/fhir4ds-publish.json`) and, if you ask for it, in the lock:

```bash
fhir4ds package lock org.example.sepsis#1.0.0 --out fhir4ds-lock.json --compile-check
```

which fills `provenance.libraries[].translate = {ok, sql_sha256, fhir4ds_version}`.
A consumer-built lock records explicit `null`s there: it compiled nothing, and
`null` must not be read as "passed".

Two publishing properties worth knowing:

- **Builds are byte-reproducible.** The tarball is a normalised tar compressed with
  a zeroed gzip timestamp, so building the same sources twice yields the same
  digest — otherwise publish-then-pin would be meaningless.
- **The feed is standard RSS 2.0** with `fhir:version`/`fhir:kind`, one item per
  `id#version`, each `<link>` an absolute tarball URL. It can be served from any
  plain host; the tarballs may live elsewhere (a CDN, an object store, a
  sha-pinned mirror).

```xml
<item>
  <title>org.example.sepsis#1.0.0</title>
  <link>https://example.org/packages/org.example.sepsis/1.0.0/package.tgz</link>
  <fhir:version>4.0.1</fhir:version>
</item>
```

Uploading stays a human step — `build` and `feed` write files and nothing else.

---

## 8. CLI reference

| command | purpose |
|---|---|
| `package resolve <id>#<version> [--out DIR] [--offline] [--lock FILE] [--store DIR] [--feed URL] [--compile-check]` | resolve and optionally materialise a closure |
| `package lock <id>#<version> --out FILE [--offline] [--store DIR] [--feed URL] [--compile-check]` | resolve and write the lock |
| `package verify <lock> [--store DIR]` | verdict against the store |
| `package readiness <lock> [--store DIR] [--json FILE] [--csv FILE]` | terminology + closure diagnostics |
| `package build <srcdir> --out-dir DIR [--id ID] [--version V] [--canonical URL] [--no-compile-check]` | build a package |
| `package feed <dist-dir> --base-url URL --out FILE` | write an RSS package feed |

Exit codes: `0` success · `1` the report/verdict says no (readiness problems, or a
non-`match` verification) · `2` a typed artifact error (bad reference, unreadable
lock, transport failure) · `3` resolved, but the closure has diagnostics (dangling
edge, ambiguity, unclassified edge, required-but-opaque library).

`--feed` may be repeated: feeds are consulted before the registry, and the lock's
provenance records which one served the bytes.

---

## 9. Python API

Everything on `fhir4ds.cql.artifacts` (nothing is added to the top-level
`fhir4ds` namespace):

| name | purpose |
|---|---|
| `resolve_closure(root, *, store, transport, offline, lock, feeds, registry_base, out_dir, compile_check)` | resolve a closure into the store |
| `read_lock(path)` / `write_lock(closure, path)` | read a lock / write one and get its digest |
| `verify_closure(closure, lock)` | a `LockVerification` verdict |
| `build_readiness_report(closure)` | a `ReadinessReport` (JSON/CSV helpers alongside) |
| `PackageLibraryLoader(closure)` | the translator seam adapter |
| `build_package(...)` / `build_feed(...)` | the publish side |
| `Store`, `UrllibTransport`, `parse_feed` | the pieces, if you need to substitute them |

Bring your own `Transport` to inject authentication or a proxy; a `store=` lets you
place the cache anywhere.

### The layout

```text
fhir4ds/cql/artifacts/
  types.py  errors.py  feed.py  closure.py  lock.py  readiness.py   # pure: no I/O, no clock
  transport.py  store.py  registry.py  resolve.py  loader.py  publisher.py  resources.py
```

The split is enforced, not merely documented: an AST scan rejects an I/O import or
a clock read in any of the six domain modules, so every defect class in the closure
walker is testable with no network and no disk.

---

## 10. What v0 deliberately does not do

- **No registry service.** No server, no hosting, no write API, no uptime promise.
- **No value-set hosting, expansion or licensed content.** Readiness reports
  references and stops there.
- **No ELM generation.** We read ELM; `cqframework` produces it.
- **No version ranges.** Exact versions only — a dependency declaring `^1.0.0` is a
  typed error rather than a silent pick, because picking is how a closure becomes
  unreproducible.
- **No feed signature verification.** Recorded as a known trust gap, not implied.
- **No `evaluate_measure(package=…)` kwarg.** Ship the loader and the CLI first, and
  let a real measure exercise them.
- **No browser/WASM resolution.** There is no network in the browser; lock-only
  reads are a later feature.
- **No repair of a broken edge.** See §6.
