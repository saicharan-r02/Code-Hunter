"""Put this file at app/main.py in a CodeCrafters checkout (see GUIDE.md, Part D).

The CodeCrafters tester starts `app/main.py`. The real program is the `codehunter/` folder you copied next to `app/`;
this file only points the tester at it, so there is still one program and one source of truth.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The CodeCrafters tester looks for the repository in .git, like real git does. (Run as `hunt`, the program
# keeps it in its own .hunt folder instead.)
os.environ.setdefault("CODEHUNTER_REPO_DIR", ".git")

from codehunter.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
