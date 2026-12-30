# Supported DuckDB versions are exactly the bundled slots (FHIR4-151, 0.0.31)

Moved verbatim from the repository root `AGENTS.md` (section S121).
Edit here when the rule changes; the root file links to this page.

<a id="S121"></a>

## Supported DuckDB versions are exactly the bundled slots (FHIR4-151, 0.0.31)

`fhir4ds/native_slots.py` is the single authority: `SUPPORTED_SLOTS` maps a DuckDB
release to its bundled filename suffix (`1.5.6` → `.duckdb156_extension`,
`2.0.1` → `.duckdb201_extension`), and the FHIRPath and CQL loaders both select
by EXACT release. There is no plain `.duckdb_extension` any more (1.5.5 and
2.0.0 were dropped), so four binaries ship, not eight.

- A DuckDB release with no slot raises `RuntimeError` from `register()` naming
  the supported versions. It used to warn and run on the Python engine, which
  hid the downgrade. `FHIR4DS_ALLOW_PYTHON_FALLBACK=1` restores the fallback
  with a WARNING on every registration; `FHIR4DS_REQUIRE_CPP=1` wins over the
  override. ONLY `1`/`true`/`yes`/`on` turn the override on — `false`, `no` and
  `0` leave it off (a review caught any non-empty value enabling it).
- The tests' forced-Python switch is the `duckdb.__version__` spoof
  `0.0.0-forced-python-fallback` (`FORCED_PYTHON_FALLBACK_VERSION`). It is the
  ONLY version string that stays silent; anything else without a slot (a stub,
  `0.0.0`, an unparseable string) is the same explicit error.
- `fhir4ds/dqm/tests/conformance/database.py` re-raises that error instead of
  printing it: the gate must not run on the Python engine by accident.
- `pyproject.toml` declares the duckdb range in FOUR places (base 1.5 line,
  base 2.0 line, `[duckdb1]`, `[duckdb2]`). `test_duckdb2_dual_support.py::
  test_pin_matches_bundled_slots` fails when a pin admits a release with no
  bundle or a bundle no pin admits, and when a patch-level cap admits a
  release that is not a slot. Move a bound only with a slot in
  `fhir4ds/extension_bundles.json`.
- DECIDED: the 1.5 line stays open-ended (`>=1.5.6,<2`) rather than capped at
  `<1.5.7`. A cap would make a future 1.5.7 uninstallable; the explicit error
  plus the override lets such a user keep running and tells them what to do.
  The 2.0 line keeps `<2.0.2` only because that is today's ceiling.
- `hatch_build.py` reads its bundle list from `fhir4ds/extension_bundles.json`
  and each extension's committed bundle directory, and nothing else (ADR 0018).
  It must never name a dropped slot: on a machine with a build tree it would
  copy a mis-stamped binary into the wheel, or raise for want of a committed
  one. A binary reaches a wheel ONLY by being built with
  `scripts/build_extension_bundles.py --build --abi <abi>`, verified, and
  committed at the slot path; there is no `DUCKDB_<NAME>_EXT` override and no
  build-tree discovery, and the hook never writes into the source tree. A
  manifest slot whose committed file is absent is a build-time WARNING naming
  the runtime consequence; it is not replaced.
- The 1.5 CI jobs (Python 3.10) pin `duckdb==1.5.6` explicitly: the pin is
  open-ended, so an unresolved install would take a newer 1.5.x the day one is
  published and every job would start raising.
- The acceptance text on the card says "six binaries"; it is FOUR (two
  extensions × two slots).
- SEQUENCING: medterm4ds 0.0.17 requires `duckdb<2.0.1`, so once fhir4ds
  requires 2.0.1 the `terminology` and `ner` extras cannot resolve on Python
  3.11+ until a medterm4ds release that admits 2.0.1 is on PyPI (its mirror
  card). Ship the two together.

