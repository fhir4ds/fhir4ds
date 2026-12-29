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
