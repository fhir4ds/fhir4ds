#!/usr/bin/env bash
# Deploy the built Viewing Room SPA to its static target — the twin of
# scripts/deploy_cleanroom_app.sh (which explains WHY a full mirror).
#
# The worker resolves its wheel RELATIVE TO ITS OWN BUNDLE
# (<base>/assets/<wheel>), and Vite content-hashes every chunk, so the whole
# dist/ is mirrored and then verified: the wheel at the target root AND in
# assets/, the worker bundle naming that wheel, the app referencing a worker
# that is present.
#
# Usage:
#   scripts/deploy_viewing_room_app.sh            # build + mirror to the live target
#   VIEWING_ROOM_DEPLOY_TARGETS=/tmp/vr-preview \
#   scripts/deploy_viewing_room_app.sh            # rehearse into a scratch directory
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/lib/wheel_parity.sh
. scripts/lib/wheel_parity.sh

echo "== build =="
(cd web/viewing-room && npm run build)

WHEEL=$(basename "$(ls web/viewing-room/dist/fhir4ds_v2-*.whl | head -1)")
TARGETS="${VIEWING_ROOM_DEPLOY_TARGETS:-web/website/static/viewing-room-app}"
echo "== deploy $WHEEL -> $TARGETS =="
for T in $TARGETS; do
  rm -rf "$T"
  mkdir -p "$T"
  cp -a web/viewing-room/dist/. "$T"/
  echo "   $T <- dist/"

  # --- verify ---------------------------------------------------------
  test -f "$T/index.html"                              || { echo "MISSING index.html in $T"; exit 1; }
  test -f "$T/assets/$WHEEL"                           || { echo "MISSING wheel in $T/assets"; exit 1; }
  test -f "$T/$WHEEL"                                  || { echo "MISSING wheel at $T root"; exit 1; }
  WORKER=$(ls "$T"/assets/viewing-room.worker-*.js | head -1)
  grep -q "$WHEEL" "$WORKER"                           || { echo "WORKER does not reference $WHEEL"; exit 1; }
  # The chunk that spawns the worker is not fixed (main-*.js in 0.0.27, App-*.js once the
  # composer landed) - Vite hashes every chunk; ask all of them.
  MAIN=$(grep -l 'viewing-room\.worker-[A-Za-z0-9_-]*\.js' "$T"/assets/*.js | head -1)
  REF=$(grep -ho 'viewing-room\.worker-[A-Za-z0-9_-]*\.js' "$MAIN" | head -1)
  test -n "$REF" && test -f "$T/assets/$REF"           || { echo "APP references missing worker $REF"; exit 1; }
  test -f "$T/extensions/fhirpath.duckdb_extension.wasm" || { echo "MISSING fhirpath wasm extension in $T/extensions"; exit 1; }
  echo "   verified: $REF + $WHEEL (root+assets) + extensions"
done

# Every deployed copy must be the wheel that was built (REV-P-002).
# shellcheck disable=SC2086  # TARGETS is a deliberate word list
verify_wheel_parity "web/viewing-room/dist/$WHEEL" $TARGETS
