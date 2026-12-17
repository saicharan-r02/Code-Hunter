#!/bin/sh
#
# Runs codehunter from any working directory (the CodeCrafters tester calls this
# script from inside its own temp directory, so we must not rely on the CWD).
#
# Not `python3 -m codehunter`: that puts the *current directory* first on the import path, so a
# project that has its own codehunter.py, codehunter/ folder or json.py would shadow our code.
set -e

# CodeCrafters' tester looks for the repository in .git, like real git does. (Run as `hunt`, the program keeps
# it in its own .hunt folder instead.)
CODEHUNTER_REPO_DIR="${CODEHUNTER_REPO_DIR:-.git}"
export CODEHUNTER_REPO_DIR

DIR="$(cd "$(dirname "$0")" && pwd)"
exec python3 -c 'import sys
root = sys.argv.pop(1)
sys.path[:] = [root] + [p for p in sys.path if p not in ("", ".")]
from codehunter.main import main
sys.exit(main())' "$DIR" "$@"
