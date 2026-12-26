
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# CodeCrafters expects .git; normal hunt mode uses .hunt.
os.environ.setdefault("CODEHUNTER_REPO_DIR", ".git")

from codehunter.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
