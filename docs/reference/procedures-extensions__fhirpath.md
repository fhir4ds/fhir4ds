# Rules — FHIRPath C++ extension

Rules a maintainer must keep, moved VERBATIM from `extensions/fhirpath/AGENTS.md`. Each entry keeps its id
(`EF###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| EF001 | FHIRPath DuckDB Extension (C++) | extensions/fhirpath/AGENTS.md |
| EF002 | Build | extensions/fhirpath/AGENTS.md |
| EF003 | 1. Ensure submodules are present (duckdb @ v1.5.2, extension-ci-tools) | extensions/fhirpath/AGENTS.md |
| EF004 | 2. Configure | extensions/fhirpath/AGENTS.md |
| EF005 | 3. Build | extensions/fhirpath/AGENTS.md |
| EF006 | 4. Test (72 assertions) | extensions/fhirpath/AGENTS.md |
| EF011 | Test File | extensions/fhirpath/AGENTS.md |

<a id="EF001"></a>

# FHIRPath DuckDB Extension (C++)

Native C++ DuckDB extension implementing a FHIRPath evaluation engine. Evaluates FHIRPath expressions against FHIR JSON resources directly inside DuckDB queries.


<a id="EF002"></a>

## Build

Requires: Visual Studio 2022 (or compatible C++ compiler), CMake 3.5+

```bash

<a id="EF003"></a>

# 1. Ensure submodules are present (duckdb @ v1.5.2, extension-ci-tools)
git submodule update --init --recursive


<a id="EF004"></a>

# 2. Configure
cmake -DDUCKDB_EXTENSION_CONFIGS="$(pwd)/extension_config.cmake" \
      -DCMAKE_BUILD_TYPE=Release -S ./duckdb/ -B build/release


<a id="EF005"></a>

# 3. Build
cmake --build build/release --config Release -j 8


<a id="EF006"></a>

# 4. Test (72 assertions)
./build/release/test/Release/unittest.exe "*fhirpath*"
```

On Windows with VS 2022, use the full cmake path:
```
"C:/Program Files/Microsoft Visual Studio/2022/Community/Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
```


<a id="EF011"></a>

## Test File

`test/sql/fhirpath.test` — 72 assertions covering all UDFs, NULL handling, complex where clauses, string functions, choice types, and malformed input.

---


