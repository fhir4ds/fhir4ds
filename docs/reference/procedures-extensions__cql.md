# Rules — CQL C++ extension

Rules a maintainer must keep, moved VERBATIM from `extensions/cql/AGENTS.md`. Each entry keeps its id
(`EC###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| EC001 | CQL DuckDB Extension (C++) | extensions/cql/AGENTS.md |
| EC002 | Build | extensions/cql/AGENTS.md |
| EC003 | 1. Ensure submodules are present (duckdb @ v1.5.2, extension-ci-tools) | extensions/cql/AGENTS.md |
| EC004 | 2. Configure | extensions/cql/AGENTS.md |
| EC005 | 3. Build | extensions/cql/AGENTS.md |
| EC006 | 4. Test (628 assertions) | extensions/cql/AGENTS.md |
| EC011 | Test File | extensions/cql/AGENTS.md |

<a id="EC001"></a>

# CQL DuckDB Extension (C++)

Native C++ DuckDB extension implementing Clinical Quality Language (CQL) operations as scalar UDFs. Provides age calculations, datetime operations, interval algebra, clinical functions, quantity/ratio arithmetic, valueset membership, and aggregate statistics.


<a id="EC002"></a>

## Build

Requires: Visual Studio 2022 (or compatible C++ compiler), CMake 3.5+

```bash

<a id="EC003"></a>

# 1. Ensure submodules are present (duckdb @ v1.5.2, extension-ci-tools)
git submodule update --init --recursive


<a id="EC004"></a>

# 2. Configure
cmake -DDUCKDB_EXTENSION_CONFIGS="$(pwd)/extension_config.cmake" \
      -DCMAKE_BUILD_TYPE=Release -S ./duckdb/ -B build/release


<a id="EC005"></a>

# 3. Build
cmake --build build/release --config Release -j 8


<a id="EC006"></a>

# 4. Test (628 assertions)
./build/release/test/Release/unittest.exe "*cql*"
```

On Windows with VS 2022, use the full cmake path:
```
"C:/Program Files/Microsoft Visual Studio/2022/Community/Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
```


<a id="EC011"></a>

## Test File

`test/sql/cql.test` — 746 assertions covering all UDF categories, NULL handling, edge cases (empty lists, zero denominators, unknown profiles, cross-unit arithmetic, profile URL resolution).

---


