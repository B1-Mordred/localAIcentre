#!/usr/bin/env bash
set -euo pipefail

for directory in /data /data/cache /data/home /data/jobs /data/output /data/temp; do
  if [[ ! -d "$directory" ]]; then
    echo "FaceFusion data directory is missing: $directory" >&2
    exit 1
  fi
  if [[ "$(stat -c '%u:%g' "$directory")" != "1000:1000" ]]; then
    echo "FaceFusion data directory must be owned by 1000:1000: $directory" >&2
    exit 1
  fi
done

if [[ ! -r /facefusion/.assets/.b1-asset-manifest.json ]]; then
  echo "The read-only B1 FaceFusion asset view is missing its attestation manifest" >&2
  exit 1
fi

exec python3 /usr/local/libexec/b1-facefusion-supervisor.py
