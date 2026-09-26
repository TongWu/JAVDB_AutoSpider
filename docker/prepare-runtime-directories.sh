#!/bin/bash

# Prepare host bind sources before Docker Compose can create root-owned paths.

set -euo pipefail

SPIDER_UID=10001
SPIDER_GID=10001
RUNTIME_ROOT=".docker-runtime"
OPERATOR_UID="$(id -u)"
OPERATOR_GID="$(id -g)"

run_privileged() {
    if [[ "$(id -u)" = "0" ]]; then
        "$@"
    else
        sudo "$@"
    fi
}

require_real_directory_or_missing() {
    # install -d follows a symlink and would re-own and re-mode its target.
    if [[ -L "$1" || ( -e "$1" && ! -d "$1" ) ]]; then
        echo "ERROR: $1 must be a real directory or absent, not a symlink or another file type; refusing privileged preparation."
        exit 1
    fi
}

require_real_directory_or_missing "$RUNTIME_ROOT"
run_privileged install -d -o "$OPERATOR_UID" -g "$OPERATOR_GID" -m 0700 \
    "$RUNTIME_ROOT"
# The invoking operator now owns the parent, so its entries are visible.
require_real_directory_or_missing "$RUNTIME_ROOT/logs"
require_real_directory_or_missing "$RUNTIME_ROOT/reports"
run_privileged install -d -o "$SPIDER_UID" -g "$SPIDER_GID" -m 0700 \
    "$RUNTIME_ROOT/logs" "$RUNTIME_ROOT/reports"

echo "✓ Prepared .docker-runtime/logs and .docker-runtime/reports for UID/GID 10001"
