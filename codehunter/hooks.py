
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .repo import Repository

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def codehunter_command() -> list[str]:
    return [sys.executable, "-I", os.path.join(ROOT, "codehunter", "main.py")]


def hook_path(repo: Repository, name: str = "post-commit") -> str:
    return os.path.join(repo.git_dir, "hooks", name)


def has_hook(repo: Repository, name: str, mark: str) -> bool:
    path = hook_path(repo, name)
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8", errors="replace") as f:
        return mark in f.read()


def install_hook(repo: Repository, name: str, script: str, mark: str, owner: str) -> str:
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


def find_sh(which=shutil.which, env=None, is_file=os.path.isfile) -> str | None:
    found = which("sh")
    if found:
        return found
    # Search Git's install paths when sh.exe is absent from PATH.
    env = os.environ if env is None else env
    roots: list[str] = []
    git = which("git")
    if git:
        folder = os.path.dirname(os.path.abspath(git))
        for _ in range(3):
            folder = os.path.dirname(folder)
            roots.append(folder)
    for var, sub in (("ProgramFiles", "Git"), ("ProgramW6432", "Git"), ("ProgramFiles(x86)", "Git"),
                     ("LOCALAPPDATA", os.path.join("Programs", "Git"))):
        if env.get(var):
            roots.append(os.path.join(env[var], sub))
    for root in roots:
        for rel in (("bin", "sh.exe"), ("usr", "bin", "sh.exe")):
            candidate = os.path.join(root, *rel)
            if is_file(candidate):
                return candidate
    return None


def run_hook(repo: Repository, name: str, *args: str) -> int | None:
    path = os.path.join(repo.git_dir, "hooks", name)
    if not os.path.isfile(path):
        return None
    if os.name == "nt":
        shell = find_sh()
        if shell is None:
            print(f"hint: not running the '{name}' hook: it needs 'sh' (it comes with Git for Windows: https://git-scm.com/download/win)",
                  file=sys.stderr)
            return None
        command = [shell, path.replace("\\", "/"), *args]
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
