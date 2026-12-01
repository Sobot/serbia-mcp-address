#!/usr/bin/env bash
# Put the newest compatible data release at ../build/addresses.sqlite, where the root Dockerfile expects it
# (the same step as .github/workflows/deploy.yml). Needs uv and network; GH_TOKEN avoids GitHub's rate limit.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"
export SERBIA_ADDRESS_DATA_DIR="$repo/.data"
export SERBIA_ADDRESS_RELEASE_REPO="${SERBIA_ADDRESS_RELEASE_REPO:-Sobot/serbia-mcp-address}"
uv run serbia-address-mcp data pull
mkdir -p build
cp -L .data/current.sqlite build/addresses.sqlite
echo "build/addresses.sqlite <- $(basename "$(readlink .data/current.sqlite)")"
