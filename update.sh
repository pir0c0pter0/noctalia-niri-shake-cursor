#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v git >/dev/null 2>&1; then
  echo "git is required for update.sh" >&2
  exit 1
fi

git -C "$repo_dir" pull --ff-only
exec "$repo_dir/install.sh" "$@"
