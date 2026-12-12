#!/usr/bin/env bash
# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# A marker may reuse images only while all build inputs and the public host match.
plane_source_fingerprint() {
  local project_root=$1 public_host=$2
  (
    cd "$project_root"
    printf 'public-host=%s\n' "$public_host"
    # Docker's context includes root-level configuration as well as apps and
    # packages. Conservatively hash everything except local state and outputs.
    local item
    while IFS= read -r -d '' item; do
      if [[ -L "$item" ]]; then
        printf 'symlink\0%s\0%s\0' "$item" "$(readlink -- "$item")"
      else
        sha256sum -- "$item"
      fi
    done < <(
      find . \
        \( -type d \( -name .git -o -name node_modules -o -name .venv -o -name venv -o -name .turbo \
          -o -name .react-router -o -name build -o -name dist -o -name out -o -name __pycache__ \
          -o -name .cache -o -name .pytest_cache -o -name .ruff_cache -o -name logs -o -name coverage \
          -o -name test-results -o -name .plane-hermes-runtime -o -name .plane-hermes-data \) -prune \) -o \
        \( \( -type f -o -type l \) ! -name '*.pyc' ! -name '.env' ! -name '.env.*' \
          ! -name '.plane-admin-password' ! -name '.plane-prebuilt-images*' -print0 \) | LC_ALL=C sort -z
    )
  ) | sha256sum | cut -d ' ' -f 1
}

plane_prebuilt_images_current() {
  local project_root=$1 public_host=$2 marker="$1/.plane-prebuilt-images"
  [[ -f "$marker" && ! -L "$marker" ]] || return 1
  local -a recorded=()
  mapfile -t recorded < "$marker"
  [[ ${#recorded[@]} -eq 5 && "${recorded[0]}" == 'v1' ]] || return 1
  [[ "${recorded[1]}" == "$(plane_source_fingerprint "$project_root" "$public_host")" ]] || return 1
  local actual
  actual=$(docker image inspect --format '{{.Id}}' plane-enterprise-api:local 2>/dev/null) || return 1
  [[ "$actual" == "${recorded[2]}" ]] || return 1
  actual=$(docker image inspect --format '{{.Id}}' plane-enterprise-frontend:local 2>/dev/null) || return 1
  [[ "$actual" == "${recorded[3]}" ]] || return 1
  actual=$(docker image inspect --format '{{.Id}}' plane-enterprise-gateway:nginx-1.30.8 2>/dev/null) || return 1
  [[ "$actual" == "${recorded[4]}" ]]
}
