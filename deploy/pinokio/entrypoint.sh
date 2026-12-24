#!/usr/bin/env bash
set -euo pipefail

required_directories=(
  /data
  /data/config
  /data/home
  /data/user
  /data/user/.cache
  /data/user/.config
  /data/user/.local
)

for directory in "${required_directories[@]}"; do
  if [[ ! -d "$directory" ]]; then
    echo "Pinokio data directory is missing: $directory" >&2
    exit 1
  fi
  if [[ "$(stat -c '%u:%g' "$directory")" != "1000:1000" ]]; then
    echo "Pinokio data directory must be owned by 1000:1000: $directory" >&2
    exit 1
  fi
done

exec python3 /usr/local/libexec/b1-pinokio-supervisor.py
