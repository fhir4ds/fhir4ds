# devserver Contributor Notes

`fhir4ds dev [dir]` — single-user CQL cleanroom dev server (127.0.0.1:8765).

## Structure
- `config.py` — flags > `fhir4ds.toml [dev]` > convention merge (config ADDS to convention).
- `discovery.py` — dir scan → WorkspaceSnapshot; malformed CQL never crashes discovery.
- `watcher.py` — stdlib polling watcher (500ms) + EventBus; data-dir changes emit
  `data-hint` (never auto-reload — kernel restart is explicit; locked decision).
- `kernel.py` — Kernel(conn+datasets) + KernelManager (restart = pointer swap; in-flight
  holders keep the old conn and drain).
- `api.py` — stdlib http.server routes, THIN over fhir4ds.operations capabilities;
  serves the committed UI from static/.
- `sandbox.py` — `resolve_inside` (path containment), `atomic_write_text`,
  `file_lock`: the only path-trust and file-write primitives routes use.
- `ws.py` — stdlib RFC 6455 WebSocket helpers (101 handshake accept key,
  text/close/pong frames, masked client-frame reader). Events channel is
  WebSocket-only per conductor ruling 2026-10-03 (no SSE path, no deps).
- `static/` — built frontend assets (website doctrine: committed).
- `tests/` — pytest (config/discovery/watcher/api/static).

## Rules
- All evaluation behavior comes from the operations layer as-is; no engine seams here.
- Per-define evaluation = output_columns={define: define} narrowing (documented in
  _route_evaluate); do not add a new engine path.
- The server is zero-write: dependency dirs are read-only; the edit loop is in-memory
  buffers + Apply (inline LibraryText).
- Every file a route serves, reads, writes or deletes goes through
  `sandbox.resolve_inside` (reads, deletes, rewrites of an existing file) or
  `sandbox.resolve_write_target` (a file a route creates: its parent must
  resolve inside the root) against its allowed root(s): static root for `/`,
  `/assets/*`, `/cleanroom/*`; workspace root + configured dirs
  (`_workspace_member`) for dataset/valueset/view files; `_baseline_dir()` for
  baseline raw/delete/save; the chosen folder for `/api/package/save`. Never
  `root / rel` on a request-supplied string: pathlib discards the root for an
  absolute right operand (`/cleanroom//etc/x`). A NUL byte in a path is a
  `PathEscapeError`, never a raw `ValueError`. An id that becomes a path
  component must be a FHIR id (`api._is_fhir_id`, which also refuses `.` and
  `..`). A containment root that is itself replaced by a symlink after config
  load is outside the HTTP threat model: roots resolve through symlinks.
- Every file write a route makes lands through `sandbox.atomic_write_text` /
  `atomic_write_bytes` (temp file, `fsync`, `os.replace`, directory `fsync`;
  an existing file keeps its mode, a new one gets `open()`'s `0666 & ~umask`).
  An append is read + atomic rewrite under `sandbox.file_lock`.
- Every request passes `_Handler._reject_untrusted_request`: `Host` must be a
  loopback name or the address the server is bound to (any IP literal on a
  wildcard bind) and a present `Origin` must be `http://<Host>`; anything else
  is 403 and mutates nothing. Raw-socket tests send `Host: 127.0.0.1:<port>`.
- A workspace read-modify-write runs under `sandbox.file_lock(path)` and lands through
  `sandbox.atomic_write_text` (temp file + `os.replace` in the same directory).
- Discovery (`discovery._contained`) skips a symlink whose target leaves the scanned
  directory; a workspace symlink to an outside file is not workspace content.
- Frontend lives in web/dev-server/ (imports wasm-demo components via @wasm-demo alias;
  rebuild with `npm run build` which also typechecks, then commit static/).
