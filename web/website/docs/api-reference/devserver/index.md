---
id: devserver-api
title: devserver
sidebar_label: devserver
description: "API reference for fhir4ds.devserver: the single-user 127.0.0.1 CQL Cleanroom development server behind fhir4ds dev."
---

# `fhir4ds.devserver`

`fhir4ds.devserver` is the single-user development server behind `fhir4ds dev`:
it serves the CQL Cleanroom UI on `127.0.0.1` over a workspace and runs CQL
against the datasets that workspace names. It binds loopback only; it is not
the multi-user HTTP API (that is `fhir4ds serve`, see the [CLI page](/docs/user-guide/interfaces/cli/#serve-command)).

The UI snapshot is a source-checkout artifact and is **not** in the wheel: `fhir4ds dev` needs a clone of the repository.

## 1. At a Glance

```python
from fhir4ds.devserver import load_config, run_dev_server, DevServerConfig, DevConfigError

cfg = load_config("workspace/", port=8765, cql_dirs=["cql"], data_dirs=["fixtures"])
run_dev_server(cfg)   # blocking
```

## 2. Functions and data classes

| Name | Purpose |
|------|---------|
| `load_config(root, *, port=None, cql_dirs=None, valueset_dirs=None, measure_dirs=None, data_dirs=None, view_dirs=None) -> DevServerConfig` | Merge, in order, the convention directories under `root`, the type-cased conventions (`Library`, …), the `[dev]` table of the workspace manifest, and the CLI flags. Relative paths resolve under `root`. Duplicate directories are removed, keeping the first occurrence. An unknown `[dev]` key or a port out of range raises `DevConfigError` naming it. |
| `DevServerConfig(root, port=8765, host='127.0.0.1', cql_dirs, valueset_dirs, measure_dirs, data_dirs, view_dirs)` | The effective configuration after the merge. |
| `run_dev_server(cfg)` | Build and run the server (blocking). |
| `DevConfigError` | Invalid dev-server configuration (the CLI exits `2`). |

## 3. Command line

```bash
fhir4ds dev [dir] [--port PORT] [--cql-dir DIR ...] [--valueset-dir DIR ...]
                  [--measure-dir DIR ...] [--data-dir DIR ...] [--no-open]
```

`--data-dir` holds `*.ndjson` files or JSON bundles; `--no-open` suppresses opening the browser. Defaults: port `8765`.

## 4. Request boundary

- Every mutating request is checked for a loopback `Host` (or the address the
  server is bound to) and, when it carries an `Origin`, for that origin being
  exactly `http://<Host>`; otherwise the server answers `403` with a
  `FORBIDDEN` envelope and mutates nothing (`api._reject_untrusted_request`).
- Every path a route reads, writes or deletes goes through `sandbox`, so an
  absolute path, `..`, a NUL byte or a symlink that leaves the workspace roots
  is refused before anything is read or written.
- Every write lands through an atomic helper: a reader sees the old or the new
  file, never a partial one, and a write the route answered survives a crash.

## 5. `fhir4ds.devserver.sandbox`

| Name | Purpose |
|------|---------|
| `resolve_inside(roots, candidate) -> Path` | Resolve `candidate` (symlinks followed) and require it inside one of `roots`; otherwise `PathEscapeError`. |
| `resolve_write_target(roots, candidate) -> Path` | The path a route may create or rewrite, contained like `resolve_inside`; a new file needs one ordinary name and a parent that resolves inside a root. |
| `PathEscapeError(ValueError)` | A path resolves outside every root, or is not text (a NUL byte or a non-string part). |
| `atomic_write_text(path, text)` / `atomic_write_bytes(path, data)` | Write through a temporary file in the same directory, `fsync`, and `os.replace`; an existing file keeps its mode, a new one gets what `open()` gives. |
| `file_lock(path)` | Context manager that serialises read-modify-write cycles on one file across handler threads. |
