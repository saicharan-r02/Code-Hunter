"""selfcheck: prove on *this* computer that the 7 "Build your own Git" stages work.

    hunt selfcheck              the 7 stages, plus three bonus checks
    hunt selfcheck --offline    skip stage 7 (clone needs the internet)
    hunt selfcheck --no-git     do not use real git as a second opinion, even if it is installed
    hunt selfcheck --keep       keep the temporary folder and print where it is

It repeats what CodeCrafters' tester does for each stage (same commands, same kind of repository,
a separate working directory) and checks the result three ways: against known-correct values computed
here with plain hashlib/zlib, against what `codehunter` reads back, and, when real git is installed,
against git itself. Nothing touches your own repositories: everything happens in a temporary folder.
Needs no CodeCrafters account.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zlib
from dataclasses import dataclass

from .util import out

MAIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
CLONE_URL = "https://github.com/octocat/Hello-World"
ICON = {"pass": "✓", "fail": "✗", "skip": "-"}


class Fail(Exception):
    pass


@dataclass
class Result:
    label: str
    status: str                 # pass | fail | skip
    detail: str = ""


# ---------------------------------------------------------------- reference implementation
# Deliberately tiny and independent of the rest of codehunter: this is what "correct" means.

def ref_sha(kind: str, data: bytes) -> str:
    return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).hexdigest()


def ref_tree(entries: list[tuple[str, str, str]]) -> bytes:
    """entries: (mode, name, sha). Git sorts as if a directory's name ended in '/'."""
    ordered = sorted(entries, key=lambda e: e[1] + ("/" if e[0] == "40000" else ""))
    return b"".join(f"{m} {n}".encode() + b"\0" + bytes.fromhex(s) for m, n, s in ordered)


def write_loose(git_dir: str, kind: str, data: bytes) -> str:
    sha = ref_sha(kind, data)
    path = os.path.join(git_dir, "objects", sha[:2], sha[2:])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(zlib.compress(f"{kind} {len(data)}\0".encode() + data))
    return sha


def _rmtree(path: str) -> None:
    def fix(func, p, _exc):               # git keeps objects read-only; Windows will not delete those
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=fix)


# ---------------------------------------------------------------- the lab

class Lab:
    def __init__(self, root: str, use_git: bool, program: list[str] | None = None):
        self.root = root
        self.program = program or [sys.executable, "-I", MAIN]
        self.git_exe = shutil.which("git") if use_git else None
        self.home = os.path.join(root, "home")
        os.makedirs(self.home)
        self.counter = 0
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CODEHUNTER_"))}
        # The 7 stages are CodeCrafters' stages: they look for the repository in .git, like real git does.
        # (`hunt` itself keeps its repository in .hunt; the "own folder" check below proves that part.)
        env.update(HOME=self.home, USERPROFILE=self.home, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                   CODEHUNTER_REPO_DIR=".git")
        # Newer git detaches a background "maintenance" job after a commit; it can still hold a lock file in the
        # temporary folder when selfcheck wants to delete it (Windows refuses). Real git here does its work and stops.
        env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.auto", GIT_CONFIG_VALUE_0="false",
                   GIT_CONFIG_KEY_1="gc.auto", GIT_CONFIG_VALUE_1="0")
        self.env = env

    def fresh(self, name: str) -> str:
        self.counter += 1
        path = os.path.join(self.root, f"{self.counter:02d}-{name}")
        os.makedirs(path)
        return path

    def run(self, argv: list[str], cwd: str, env: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
        return subprocess.run(argv, cwd=cwd, env={**self.env, **(env or {})}, capture_output=True, timeout=timeout)

    def codehunter(self, cwd: str, *args: str, env: dict | None = None, ok: bool = True, timeout: int = 120):
        proc = self.run([*self.program, *args], cwd, env, timeout)
        if ok and proc.returncode != 0:
            raise Fail(f"`hunt {' '.join(args)}` failed (exit {proc.returncode}): "
                       f"{proc.stderr.decode('utf-8', 'replace').strip()[-300:]}")
        return proc

    def git(self, cwd: str, *args: str, env: dict | None = None, ok: bool = True):
        assert self.git_exe
        proc = self.run([self.git_exe, "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args], cwd, env)
        if ok and proc.returncode != 0:
            raise Fail(f"real `git {' '.join(args)}` failed: {proc.stderr.decode('utf-8', 'replace').strip()[-300:]}")
        return proc

    def git_version(self) -> str:
        if not self.git_exe:
            return ""
        return self.run([self.git_exe, "--version"], self.root).stdout.decode().strip().removeprefix("git version ")


def _text(proc) -> str:
    return proc.stdout.decode("utf-8", "replace")


def _expect(cond: bool, message: str) -> None:
    if not cond:
        raise Fail(message)


def _put(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


# ---------------------------------------------------------------- the stages

def stage_init(lab: Lab) -> str:
    d = lab.fresh("init")
    lab.codehunter(d, "init")
    with open(os.path.join(d, ".git", "HEAD"), "rb") as f:
        _expect(f.read() == b"ref: refs/heads/main\n", ".git/HEAD should contain exactly `ref: refs/heads/main`")
    for sub in ("objects", "refs"):
        _expect(os.path.isdir(os.path.join(d, ".git", sub)), f".git/{sub} is missing")
    if lab.git_exe:
        _expect(lab.git(d, "rev-parse", "--is-inside-work-tree").stdout.strip() == b"true", "real git does not accept the repository")
        return ".git/HEAD, objects/ and refs/ created; real git accepts the repository"
    return ".git/HEAD, objects/ and refs/ created"


def stage_cat_file(lab: Lab) -> str:
    d = lab.fresh("cat-file")
    lab.codehunter(d, "init")
    checked = 0
    for content in (b"hello world", b"line one\nline two\n", os.urandom(6).hex().encode(), b"\x00\x01binary\xff", b""):
        _put(os.path.join(d, "t.txt"), content)
        if lab.git_exe:
            sha = lab.git(d, "hash-object", "-w", "t.txt").stdout.decode().strip()       # as the tester does
        else:
            sha = write_loose(os.path.join(d, ".git"), "blob", content)
        printed = lab.codehunter(d, "cat-file", "-p", sha).stdout
        _expect(printed == content, f"`cat-file -p` printed {printed!r} but the blob holds {content!r} "
                                    "(it must not add a trailing newline)")
        checked += 1
    return f"printed {checked} blobs exactly, with no trailing newline added"


def stage_hash_object(lab: Lab) -> str:
    d = lab.fresh("hash-object")
    lab.codehunter(d, "init")
    checked = 0
    for content in (b"hello world\n", b"", os.urandom(40), "unicode: héllo ✓\n".encode()):
        _put(os.path.join(d, "f.bin"), content)
        sha = _text(lab.codehunter(d, "hash-object", "-w", "f.bin")).strip()
        _expect(sha == ref_sha("blob", content), f"hash is {sha}, expected {ref_sha('blob', content)}")
        path = os.path.join(d, ".git", "objects", sha[:2], sha[2:])
        _expect(os.path.isfile(path), "`-w` did not write the object file .git/objects/xx/yyyy...")
        with open(path, "rb") as f:
            _expect(zlib.decompress(f.read()) == f"blob {len(content)}\0".encode() + content, "stored object has the wrong bytes")
        if lab.git_exe:
            _expect(lab.git(d, "cat-file", "-p", sha).stdout == content, "real git cannot read the object back")
        checked += 1
    _put(os.path.join(d, "g.bin"), b"only print, do not store\n")
    printed = _text(lab.codehunter(d, "hash-object", "g.bin")).strip()                      # without -w: print only
    _expect(printed == ref_sha("blob", b"only print, do not store\n"), "hash without -w is wrong")
    _expect(not os.path.exists(os.path.join(d, ".git", "objects", printed[:2], printed[2:])), "hash-object stored an object without -w")
    return f"{checked} files hashed and stored correctly" + ("; real git reads them back" if lab.git_exe else "")


def _sample_tree(d: str) -> None:
    _put(os.path.join(d, "test_file_1.txt"), b"hello world\n")
    _put(os.path.join(d, "test_dir_1", "test_file_2.txt"), b"hello world\n")
    _put(os.path.join(d, "test_dir_2", "test_file_3.txt"), b"hello world\n")


def _expected_sample_tree() -> str:
    blob = ref_sha("blob", b"hello world\n")
    sub = lambda name: ref_sha("tree", ref_tree([("100644", name, blob)]))     # noqa: E731
    top = ref_sha("tree", ref_tree([("100644", "test_file_1.txt", blob), ("40000", "test_dir_1", sub("test_file_2.txt")),
                                   ("40000", "test_dir_2", sub("test_file_3.txt"))]))
    return top


def stage_ls_tree(lab: Lab) -> str:
    d = lab.fresh("ls-tree")
    lab.codehunter(d, "init")
    blob_a, blob_b = ref_sha("blob", b"hello"), ref_sha("blob", b"world")
    git_dir = os.path.join(d, ".git")
    write_loose(git_dir, "blob", b"hello")
    write_loose(git_dir, "blob", b"world")
    sub = write_loose(git_dir, "tree", ref_tree([("100644", "file_in_dir_1", blob_b)]))
    sub2 = write_loose(git_dir, "tree", ref_tree([("100644", "a.txt", blob_a), ("100644", "z.txt", blob_b)]))
    top = write_loose(git_dir, "tree", ref_tree([("100644", "file1", blob_a), ("40000", "dir1", sub),
                                                  ("40000", "dir2", sub2), ("100644", "dir1.txt", blob_a)]))
    names = _text(lab.codehunter(d, "ls-tree", "--name-only", top)).split()
    expected = ["dir1.txt", "dir1", "dir2", "file1"]       # '.' sorts before the '/' git appends to a directory name
    _expect(names == expected, f"`ls-tree --name-only` printed {names}, expected {expected}")
    inner = _text(lab.codehunter(d, "ls-tree", "--name-only", sub2)).split()
    _expect(inner == ["a.txt", "z.txt"], f"nested tree printed {inner}")
    if lab.git_exe:
        theirs = _text(lab.git(d, "ls-tree", "--name-only", top)).split()
        _expect(names == theirs, f"git prints {theirs}")
    return "names come out in git's order (a directory sorts as if its name ended in '/'), nested trees too"


def stage_write_tree(lab: Lab) -> str:
    d = lab.fresh("write-tree")
    lab.codehunter(d, "init")
    _sample_tree(d)
    expected = _expected_sample_tree()
    got = _text(lab.codehunter(d, "write-tree")).strip()
    _expect(got == expected, f"tree hash is {got}, expected {expected}")
    detail = "nested directories hashed to the expected tree id"
    if lab.git_exe:
        g = lab.fresh("write-tree-git")
        lab.git(g, "init", "-q")
        _sample_tree(g)
        lab.git(g, "add", ".")
        official = lab.git(g, "write-tree").stdout.decode().strip()
        _expect(got == official, f"real git gets {official}")
        _expect(lab.git(d, "cat-file", "-t", got).stdout.strip() == b"tree", "real git cannot read the tree codehunter wrote")
        detail += "; identical to `git write-tree`"
    return detail


def stage_commit_tree(lab: Lab) -> str:
    d = lab.fresh("commit-tree")
    lab.codehunter(d, "init")
    _sample_tree(d)
    tree = _text(lab.codehunter(d, "write-tree")).strip()
    first = _text(lab.codehunter(d, "commit-tree", tree, "-m", "Initial commit")).strip()
    _expect(re.fullmatch(r"[0-9a-f]{40}", first) is not None, f"expected a 40-character commit id, got {first!r}")
    second = _text(lab.codehunter(d, "commit-tree", tree, "-p", first, "-m", "Second commit")).strip()
    shown = _text(lab.codehunter(d, "cat-file", "-p", second))
    _expect(f"tree {tree}" in shown and f"parent {first}" in shown, "the commit lacks its tree or parent line")
    _expect(re.search(r"^author .+ <.*> \d+ [+-]\d{4}$", shown, re.M) is not None, "the author line is malformed")
    _expect(re.search(r"^committer .+ <.*> \d+ [+-]\d{4}$", shown, re.M) is not None, "the committer line is malformed")
    _expect(shown.rstrip("\n").endswith("Second commit"), "the message is missing")
    detail = "two linked commits written"
    if lab.git_exe:
        info = _text(lab.git(d, "show", "-s", "--format=%T|%P|%s", second)).strip()
        _expect(info == f"{tree}|{first}|Second commit", f"`git show` reads it as {info!r}")
        detail += ", `git show` reads them correctly"
    return detail


def stage_clone(lab: Lab, offline: bool) -> str:
    if offline:
        raise _Skip("skipped (--offline)")
    probe = lab.codehunter(lab.root, "ls-remote", CLONE_URL, ok=False, timeout=40)
    if probe.returncode != 0:
        raise _Skip("skipped: could not reach github.com (" + probe.stderr.decode("utf-8", "replace").strip()[-90:] + ")")
    head = next((l.split("\t")[0] for l in _text(probe).splitlines() if l.endswith("\tHEAD")), "")
    d = lab.fresh("clone")
    target = os.path.join(d, "cloned")
    lab.codehunter(d, "clone", CLONE_URL, target, timeout=180)
    _expect(os.path.isdir(os.path.join(target, ".git")), "no .git folder in the clone")
    files = [n for n in os.listdir(target) if n != ".git"]
    _expect(bool(files), "the work tree is empty")
    tip = _text(lab.codehunter(target, "rev-parse", "HEAD")).strip()
    _expect(tip == head, f"HEAD is {tip[:7]} but the server's HEAD is {head[:7]}")
    detail = f"cloned {len(files)} file(s) at {tip[:7]}"
    if lab.git_exe:
        _expect(lab.git(target, "fsck", "--strict", ok=False).returncode == 0, "`git fsck --strict` found problems in the clone")
        dirty = lab.git(target, "status", "--porcelain").stdout.decode().strip()
        _expect(dirty == "", f"`git status` reports changes right after cloning: {dirty[:80]!r}")
        detail += "; `git fsck` and `git status` are clean"
    return detail


# ---------------------------------------------------------------- bonus checks

def bonus_same_ids(lab: Lab) -> str:
    if not lab.git_exe:
        raise _Skip("skipped (real git not found, nothing to compare with)")
    when = {"GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.com", "GIT_COMMITTER_NAME": "Ada",
            "GIT_COMMITTER_EMAIL": "ada@example.com"}
    ids = {}
    for tool in ("codehunter", "git"):
        d = lab.fresh(f"same-ids-{tool}")
        run = (lambda *a, **k: lab.codehunter(d, *a, **k)) if tool == "codehunter" else (lambda *a, **k: lab.git(d, *a, **k))
        run("init", "-q") if tool == "git" else run("init")
        _put(os.path.join(d, "README.md"), b"# demo\n")
        _put(os.path.join(d, "src", "main.py"), b"print('hi')\n")
        run("add", ".")
        run("commit", "-m", "first", env={**when, "GIT_AUTHOR_DATE": "1700000000 +0000", "GIT_COMMITTER_DATE": "1700000000 +0000"})
        _put(os.path.join(d, "src", "main.py"), b"print('hello')\n")
        run("add", ".")
        run("commit", "-m", "second", env={**when, "GIT_AUTHOR_DATE": "1700003600 +0000", "GIT_COMMITTER_DATE": "1700003600 +0000"})
        ids[tool] = _text(lab.codehunter(d, "rev-parse", "HEAD")).strip()
        if tool == "codehunter":
            _expect(lab.git(d, "fsck", "--strict", ok=False).returncode == 0, "`git fsck --strict` rejects codehunter's repository")
            dirty = lab.git(d, "status", "--porcelain").stdout.decode().strip()
            _expect(dirty == "", f"real git thinks codehunter's repository has changes: {dirty[:80]!r}")
    _expect(ids["codehunter"] == ids["git"], f"same files and dates, different commit ids: hunt {ids['codehunter'][:7]}, git {ids['git'][:7]}")
    return f"add + commit gives the same commit id as git ({ids['git'][:7]}); `git fsck` and `git status` are clean"


def bonus_guard(lab: Lab) -> str:
    d = lab.fresh("guard")
    lab.codehunter(d, "init")
    env = {"GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "a@example.com"}
    _put(os.path.join(d, "ok.txt"), b"nothing secret here\n")
    lab.codehunter(d, "add", ".")
    lab.codehunter(d, "commit", "-qm", "clean", env=env)
    _put(os.path.join(d, "cfg.py"), b'aws_key = "AKIA' + b'IOSFODNN7EXAMPLQ"\n')       # split so this file does not trip codehunter's own scanner
    lab.codehunter(d, "add", "cfg.py")
    blocked = lab.codehunter(d, "commit", "-qm", "oops", env=env, ok=False)
    _expect(blocked.returncode != 0 and b"secret" in blocked.stderr, "`commit` let an AWS key through")
    after = _text(lab.codehunter(d, "log", "--oneline")).strip().splitlines()
    _expect(len(after) == 1, "a blocked commit must not be recorded")
    health = lab.codehunter(d, "health", "--quick", ok=False)
    _expect(b"Score:" in health.stdout, "`health` printed no score")
    return "a staged AWS key blocks the commit; `health` runs"


def _fingerprint(folder: str) -> dict[str, tuple[str, int]]:
    """Every file under ``folder``: path -> (sha1 of the bytes, modification time in ns)."""
    seen = {}
    for here, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(here, name)
            with open(path, "rb") as f:
                seen[os.path.relpath(path, folder)] = (hashlib.sha1(f.read()).hexdigest(), os.stat(path).st_mtime_ns)
    return seen


def bonus_own_folder(lab: Lab) -> str:
    own = {"CODEHUNTER_REPO_DIR": ".hunt"}
    d = lab.fresh("own-folder")
    foreign = os.path.join(d, ".git")                      # somebody else's repository, the way real git leaves it
    _put(os.path.join(foreign, "HEAD"), b"ref: refs/heads/trunk\n")
    _put(os.path.join(foreign, "config"), b"[core]\n\tbare = false\n")
    _put(os.path.join(foreign, "objects", "ab", "cdef"), b"not an object hunt may look at")
    before = _fingerprint(foreign)
    ident = {"GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "Ada",
             "GIT_COMMITTER_EMAIL": "a@example.com", **own}
    lab.codehunter(d, "init", env=own)
    _expect(os.path.isdir(os.path.join(d, ".hunt", "objects")), "`hunt init` did not create the .hunt folder")
    _put(os.path.join(d, "a.txt"), b"one\n")
    lab.codehunter(d, "add", ".", env=own)
    lab.codehunter(d, "commit", "-qm", "first", env=ident)
    _put(os.path.join(d, "a.txt"), b"two\n")
    lab.codehunter(d, "add", ".", env=own)
    lab.codehunter(d, "commit", "-qm", "second", env=ident)
    listed = _text(lab.codehunter(d, "ls-files", env=own)).split()
    _expect(listed == ["a.txt"], f"hunt tracked something besides a.txt (it listed: {listed})")
    log = _text(lab.codehunter(d, "log", "--oneline", env=own)).strip().splitlines()
    _expect(len(log) == 2, f"expected 2 commits in `hunt log`, got {len(log)}")
    status = _text(lab.codehunter(d, "status", env=own))
    _expect("nothing to commit" in status, "`hunt status` did not say the tree is clean:\n" + status[-200:])
    _expect(_fingerprint(foreign) == before, "the .git folder next to the project was changed")
    extra = ""
    if lab.git_exe:
        fsck = lab.git(d, "--git-dir=.hunt", "fsck", "--strict", ok=False)
        _expect(fsck.returncode == 0, "real `git fsck` rejects the .hunt repository: " + fsck.stderr.decode("utf-8", "replace")[-200:])
        extra = "; real git reads .hunt (`git --git-dir=.hunt fsck` is clean)"
    return "init, add, commit, log and status work in .hunt; the .git folder next to it is byte-for-byte unchanged" + extra


class _Skip(Exception):
    pass


# ---------------------------------------------------------------- driver

def run_checks(lab: Lab, offline: bool = False) -> list[Result]:
    plan = [
        ("Stage 1  init", lambda: stage_init(lab)),
        ("Stage 2  cat-file -p", lambda: stage_cat_file(lab)),
        ("Stage 3  hash-object -w", lambda: stage_hash_object(lab)),
        ("Stage 4  ls-tree --name-only", lambda: stage_ls_tree(lab)),
        ("Stage 5  write-tree", lambda: stage_write_tree(lab)),
        ("Stage 6  commit-tree", lambda: stage_commit_tree(lab)),
        ("Stage 7  clone", lambda: stage_clone(lab, offline)),
        ("Bonus    same ids as git", lambda: bonus_same_ids(lab)),
        ("Bonus    secret guard", lambda: bonus_guard(lab)),
        ("Bonus    own .hunt folder", lambda: bonus_own_folder(lab)),
    ]
    results = []
    for label, check in plan:
        try:
            results.append(Result(label, "pass", check()))
        except _Skip as s:
            results.append(Result(label, "skip", str(s)))
        except Fail as f:
            results.append(Result(label, "fail", str(f)))
        except subprocess.TimeoutExpired:
            results.append(Result(label, "fail", "timed out"))
        except Exception as e:                       # a checker must report, never crash
            results.append(Result(label, "fail", f"unexpected {type(e).__name__}: {e}"))
    return results


def cmd_selfcheck(args) -> int:
    root = tempfile.mkdtemp(prefix="codehunter-selfcheck-")
    try:
        lab = Lab(root, use_git=not args.no_git)
        out("hunt selfcheck: the 7 'Build your own Git' stages, run the way CodeCrafters' tester runs them")
        if lab.git_exe:
            out(f"(real git {lab.git_version()} is used as a second opinion; --no-git turns that off)\n")
        else:
            out("(real git not used: checking against values computed here)\n")
        results = run_checks(lab, args.offline)
        width = max(len(r.label) for r in results)
        for r in results:
            out(f" {ICON[r.status]} {r.label:<{width}}  {r.detail}")
        stages = [r for r in results if r.label.startswith("Stage")]
        passed = sum(r.status == "pass" for r in stages)
        failed = [r for r in results if r.status == "fail"]
        skipped = [r for r in stages if r.status == "skip"]
        out(f"\n{passed} of {len(stages)} stages passed" + (f" ({len(skipped)} skipped)" if skipped else "")
            + (f"; {len(failed)} check(s) FAILED" if failed else "."))
        if args.keep:
            out(f"temporary files kept in {root}")
        return 1 if failed else 0
    finally:
        if not args.keep:
            _rmtree(root)
