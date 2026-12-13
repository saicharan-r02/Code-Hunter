"""Git hooks: scripts in .git/hooks that run at certain moments. codehunter runs ``post-commit`` after a commit.

Like git, a hook that fails does not undo the commit, and (on Linux/macOS) it only runs if the file is
executable. Windows has no executable bit, so there the script is handed to ``sh`` (the one that comes with Git
for Windows); if there is no ``sh`` the hook is skipped with a note instead of failing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .repo import Repository

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def codehunter_command() -> list[str]:
    """The command line that starts this codehunter (so hooks and background jobs do not depend on PATH)."""
    return [sys.executable, "-I", os.path.join(ROOT, "codehunter", "main.py")]


def hook_path(repo: Repository, name: str = "post-commit") -> str:
    return os.path.join(repo.git_dir, "hooks", name)


def has_hook(repo: Repository, name: str, mark: str) -> bool:
    """True when .git/hooks/<name> exists and was written by the tool that left ``mark`` in it."""
    path = hook_path(repo, name)
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8", errors="replace") as f:
        return mark in f.read()


def install_hook(repo: Repository, name: str, script: str, mark: str, owner: str) -> str:
    """Write .git/hooks/<name>. A hook somebody else wrote is never overwritten."""
    path = hook_path(repo, name)
    if os.path.exists(path) and not has_hook(repo, name, mark):
        raise FileExistsError(f"{path} already exists and was not written by {owner}; add the line to it yourself")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="\n") as f:
        f.write(script)
    os.chmod(path, os.stat(path).st_mode | 0o111)
    return path


def uninstall_hook(repo: Repository, name: str, mark: str, owner: str) -> bool:
    path = hook_path(repo, name)
    if not os.path.exists(path):
        return False
    if not has_hook(repo, name, mark):
        raise FileExistsError(f"{path} was not written by {owner}, so it is left alone")
    os.remove(path)
    return True


def run_hook(repo: Repository, name: str, *args: str) -> int | None:
    """Run .git/hooks/<name> if there is one. Returns its exit status, or None if nothing ran."""
    path = os.path.join(repo.git_dir, "hooks", name)
    if not os.path.isfile(path):
        return None
    if os.name == "nt":
        shell = shutil.which("sh")
        if shell is None:
            print(f"hint: not running the '{name}' hook: it needs 'sh' (install Git for Windows or use WSL)", file=sys.stderr)
            return None
        command = [shell, path, *args]
    elif os.access(path, os.X_OK):
        command = [path, *args]
    else:
        print(f"hint: the '{name}' hook was ignored because it is not marked executable (chmod +x {path})", file=sys.stderr)
        return None
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        return subprocess.run(command, cwd=repo.work_tree, env={**os.environ, "CODEHUNTER_HOOK": name}).returncode
    except OSError as exc:
        print(f"warning: could not run the '{name}' hook: {exc}", file=sys.stderr)
        return None
