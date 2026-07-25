#!/usr/bin/env bash
# Launcher for the glyphs_mini_mcp stdio server (used by `claude mcp add`).
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$DIR/.venv/bin/python" "$DIR/server.py"
