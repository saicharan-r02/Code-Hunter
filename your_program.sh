#!/bin/sh
# Keep project imports ahead of modules that could shadow them.
set -e

# CodeCrafters uses .git; normal hunt mode uses .hunt.
CODEHUNTER_REPO_DIR="${CODEHUNTER_REPO_DIR:-.git}"
export CODEHUNTER_REPO_DIR

DIR="$(cd "$(dirname "$0")" && pwd)"
exec python3 -c 'import sys
root = sys.argv.pop(1)
sys.path[:] = [root] + [p for p in sys.path if p not in ("", ".")]
from codehunter.main import main
sys.exit(main())' "$DIR" "$@"
