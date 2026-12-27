#!/bin/bash
# Run Ruff for the six Python workspace members (root ruff.toml).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

exec uvx ruff@0.17.3 check "$@"
