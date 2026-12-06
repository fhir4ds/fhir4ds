#!/usr/bin/env bash
# Byte parity for the wheel copies a deploy step places.
#
# WHY: the deploy scripts used to print `md5sum <source> <copy>...` and then
# `echo OK`, so a copy that differed from the built wheel (or a truncated one)
# shipped green and the operator had to eyeball hex. That is the 0.0.27
# "app built over the wrong wheel" failure at the byte level: the app boots,
# then micropip installs a wheel that is not the one that was tested.
#
# Usage (the scripts source this file):
#   verify_wheel_parity <source-wheel> <target-dir>...
#
# Every copy the deploy places (`<target>/<wheel>` and `<target>/assets/<wheel>`)
# is compared against the source; the function exits non-zero and NAMES the
# offending path on the first mismatch, and also when a copy is missing.
verify_wheel_parity() {
  local src="$1"; shift
  local targets=("$@")
  local src_md5
  src_md5=$(md5sum "$src" | awk '{print $1}')
  local wheel
  wheel=$(basename "$src")
  echo "== md5 parity ($wheel) =="
  echo "   $src $src_md5"
  local problems=()
  local target copy md5
  for target in "${targets[@]}"; do
    for copy in "$target/$wheel" "$target/assets/$wheel"; do
      if [ ! -f "$copy" ]; then
        problems+=("$copy (missing)")
        continue
      fi
      md5=$(md5sum "$copy" | awk '{print $1}')
      echo "   $copy $md5"
      [ "$md5" = "$src_md5" ] || problems+=("$copy")
    done
  done
  if [ ${#problems[@]} -gt 0 ]; then
    echo "WHEEL MD5 MISMATCH against $src ($src_md5):" >&2
    local p
    for p in "${problems[@]}"; do
      echo "   $p" >&2
    done
    exit 1
  fi
  echo "OK (every deployed copy matches $src_md5)"
}
