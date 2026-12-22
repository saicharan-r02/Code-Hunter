"""Repository: ties together objects, refs, the index and the working tree."""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from typing import Iterator

from .config import Config, load_config
from .errors import GitError
from .trace import explain
from .ignore import Ignore
from .index import Index, IndexEntry, mode_from_stat
from .objects import (EMPTY_TREE, Commit, ObjectStore, TreeEntry, hash_bytes,
                      is_sha, parse_commit, parse_tag, parse_tree,
                      serialize_commit, serialize_tree)
from .util import format_tz, local_tz_offset

DEFAULT_BRANCH = "main"
ZERO = "0" * 40

# The reflog message used when a caller doesn't give a better one; main() sets it to the
# command being run ("commit", "merge", ...), so every ref move is explained in <repo folder>/logs.
_ACTION = ["update"]


def set_action(name: str) -> None:
    _ACTION[0] = name
_BAD_REF_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def check_ref_name(name: str) -> None:
    bad = (not name or _BAD_REF_CHARS.search(name) or ".." in name or "@{" in name
           or name.startswith(("/", "-")) or name.endswith(("/", ".", ".lock"))
           or "//" in name or any(p.startswith(".") for p in name.split("/")))
    if bad:
        raise GitError(f"'{name}' is not a valid reference name")


_INVISIBLE = re.compile("[\u200c-\u200f\u202a-\u202e\u206a-\u206f\ufeff]")


# hunt keeps its repository (objects, refs, index, config) in its own folder, ".hunt". It never reads, writes or lists
# a ".git" folder, so a project that Git (or anything else) manages keeps that folder exactly as it was. The
# format inside the folder is Git's, which is why real git can still be pointed at it (git --git-dir=.hunt).
# ".git" is accepted only through CODEHUNTER_REPO_DIR=.git, which is for the CodeCrafters tester and the old tests.
DEFAULT_REPO_DIR = ".hunt"
REPO_DIR_CHOICES = (".hunt", ".git")


def repo_dirname() -> str:
    """The name of the folder that holds a repository: ".hunt", always.

    The only other value is ".git", and it exists for one reason: the CodeCrafters tester (and the old tests that
    compare hunt with real git) look for a ".git" folder, so `your_program.sh` and those tests set
    CODEHUNTER_REPO_DIR=.git. Nobody has to set it, and hunt never picks ".git" by itself. Read at call time."""
    name = os.environ.get("CODEHUNTER_REPO_DIR", "").strip()
    if name:
        if name not in REPO_DIR_CHOICES:
            raise GitError(f"CODEHUNTER_REPO_DIR must be .hunt or .git, not '{name}'")
        return name
    return DEFAULT_REPO_DIR


def is_dotgit(part: str) -> bool:
    """True for a repository folder name however a file system may spell it: ".git" or ".hunt" in any case, with
    trailing dots/spaces (Windows drops them), the 8.3 short names ``git~1`` and ``hunt~1``, a ``:stream`` suffix,
    or invisible characters (macOS ignores them). Neither folder is ever added, reviewed or checked out."""
    name = _INVISIBLE.sub("", part).split(":", 1)[0].rstrip(" .").lower()
    return name in (".git", ".hunt", "git~1", "hunt~1")


def validate_path(path: str) -> None:
    """Reject tree entry paths that could escape the work tree or touch .git."""
    for part in path.split("/"):
        unsafe = part in ("", ".", "..") or is_dotgit(part) or "\0" in part
        if os.sep == "\\" and "\\" in part:   # backslash is a separator on Windows
            unsafe = True
        if unsafe:
            raise GitError(f"refusing to check out unsafe path '{path}'")


class Repository:
    def __init__(self, work_tree: str):
        self.work_tree = os.path.abspath(work_tree)
        self.git_dir = os.path.join(self.work_tree, repo_dirname())   # the attribute keeps its old name: it is the repository folder
        self.objects = ObjectStore(self.git_dir)
        self._packed_refs: dict[str, str] | None = None
        self._config: Config | None = None
        self._ignore: Ignore | None = None
        self._mode_cache: dict[str, int] | None = None

    # ------------------------------------------------------------ creation
    @classmethod
    def init(cls, path: str = ".", branch: str = DEFAULT_BRANCH) -> tuple["Repository", bool]:
        """Create the repository skeleton. Returns (repo, newly_created)."""
        repo = cls(path)
        existed = os.path.isdir(os.path.join(repo.git_dir, "objects"))
        for sub in ("objects", "refs/heads", "refs/tags"):
            os.makedirs(os.path.join(repo.git_dir, sub), exist_ok=True)
        head = os.path.join(repo.git_dir, "HEAD")
        if not os.path.exists(head):
            with open(head, "w", newline="\n") as f:
                f.write(f"ref: refs/heads/{branch}\n")
        config = os.path.join(repo.git_dir, "config")
        if not os.path.exists(config):
            with open(config, "w", newline="\n") as f:
                posix = os.name != "nt"          # Windows has no executable bit and usually no symlinks
                f.write("[core]\n\trepositoryformatversion = 0\n"
                        f"\tfilemode = {'true' if posix else 'false'}\n\tbare = false\n\tlogallrefupdates = true\n"
                        + ("" if posix else "\tsymlinks = false\n"))
        return repo, not existed

    @classmethod
    def discover(cls, start: str = ".") -> "Repository":
        """Find the repository containing ``start`` by walking up to a .hunt folder."""
        cur = os.path.abspath(start)
        foreign = None
        while True:
            name = repo_dirname()
            if os.path.isdir(os.path.join(cur, name)):
                return cls(cur)
            if foreign is None and name != ".git" and os.path.isdir(os.path.join(cur, ".git")):
                foreign = cur                 # remembered only to give a better message; never opened
            parent = os.path.dirname(cur)
            if parent == cur:
                msg = f"not a hunt repository (or any of the parent directories). Start one here with: hunt init"
                if foreign:
                    msg += (f"\nThere is a .git folder in {foreign}. hunt does not use it and does not change it: "
                            f"hunt has its own .hunt folder.\n"
                            f"  - a project that real git manages (like the main Code-Hunter folder): use git there\n"
                            f"  - to start hunt on this project from its remote copy: hunt adopt <url>\n"
                            f"  - a new project for hunt's own folder and server: hunt init")
                raise GitError(msg)
            cur = parent

    # -------------------------------------------------------------- config
    @property
    def config(self) -> Config:
        if self._config is None:
            self._config = load_config(self.git_dir)
        return self._config

    def _flag(self, key: str) -> bool:
        return (self.config.get(key) or "true").strip().lower() not in ("false", "0", "no", "off")

    @property
    def filemode(self) -> bool:
        """core.filemode: can the executable bit of a file be trusted? (False on Windows.)"""
        return self._flag("core.filemode")

    @property
    def symlinks(self) -> bool:
        """core.symlinks: can real symbolic links be created? (Usually False on Windows.)"""
        return self._flag("core.symlinks")

    @property
    def ignore(self) -> Ignore:
        if self._ignore is None:
            self._ignore = Ignore(self.work_tree)
        return self._ignore

    # ---------------------------------------------------------------- refs
    def _read_packed_refs(self) -> dict[str, str]:
        if self._packed_refs is None:
            refs: dict[str, str] = {}
            try:
                with open(os.path.join(self.git_dir, "packed-refs")) as f:
                    for line in f:
                        line = line.strip()
                        if not line or line[0] in "#^":
                            continue
                        sha, _, name = line.partition(" ")
                        refs[name] = sha
            except FileNotFoundError:
                pass
            self._packed_refs = refs
        return self._packed_refs

    def read_ref(self, name: str, _depth: int = 0) -> str | None:
        """Resolve a ref (following symbolic refs) to a sha, or None."""
        if _depth > 8:
            raise GitError(f"symbolic ref loop at '{name}'")
        path = os.path.join(self.git_dir, name)
        if os.path.isfile(path):
            with open(path) as f:
                content = f.read().strip()
            if content.startswith("ref: "):
                return self.read_ref(content[5:].strip(), _depth + 1)
            return content or None
        return self._read_packed_refs().get(name)

    def list_refs(self, prefix: str = "refs/") -> dict[str, str]:
        refs = {n: s for n, s in self._read_packed_refs().items() if n.startswith(prefix)}
        base = os.path.join(self.git_dir, prefix.rstrip("/"))
        if os.path.isdir(base):
            for root, _dirs, files in os.walk(base):
                for f in files:
                    if f.endswith(".lock"):
                        continue
                    name = os.path.relpath(os.path.join(root, f), self.git_dir).replace(os.sep, "/")
                    sha = self.read_ref(name)
                    if sha:
                        refs[name] = sha
        return dict(sorted(refs.items()))

    def update_ref(self, name: str, sha: str, msg: str | None = None) -> None:
        if name != "HEAD":
            check_ref_name(name)
        old = self.read_ref(name) or ZERO
        path = os.path.join(self.git_dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp_ref_")
        with os.fdopen(fd, "w", newline="\n") as f:
            f.write(sha + "\n")
        os.replace(tmp, path)
        explain(f"ref {name} now points at {sha[:7]} (a ref is just a file holding a commit id)")
        self._log_ref_move(name, old, sha, msg)

    # -------------------------------------------------------------- reflog
    def _log_ref_move(self, name: str, old: str, new: str, msg: str | None) -> None:
        """Record a ref move in the repository's logs folder, in git's own format (so real git can read it)."""
        msg = msg or _ACTION[0]
        if name == "HEAD":
            targets = ["HEAD"]
        elif name == "refs/stash":
            targets = [name]
        elif name.startswith(("refs/heads/", "refs/remotes/")):
            targets = [name] + (["HEAD"] if name == self.head_ref() else [])
        else:
            return                                        # tags etc. have no reflog
        for target in targets:
            self.append_reflog(target, old, new, msg)

    def append_reflog(self, name: str, old: str, new: str, msg: str) -> None:
        path = os.path.join(self.git_dir, "logs", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = f"{old or ZERO} {new} {self.identity('committer')}\t{' '.join(msg.split())}\n"
        with open(path, "ab") as f:
            f.write(line.encode("utf-8", "surrogateescape"))
        explain(f"reflog: appended to {os.path.basename(self.git_dir)}/logs/{name} ({msg})")

    def log_head_move(self, old: str | None, new: str, msg: str) -> None:
        """For moves of HEAD itself that don't change a branch (checkout/switch)."""
        self.append_reflog("HEAD", old or ZERO, new, msg)

    def read_reflog(self, name: str) -> list[tuple[str, str, str, str]]:
        """[(old, new, who-and-when, message)], oldest first. Empty if there is no log."""
        try:
            with open(os.path.join(self.git_dir, "logs", name), "rb") as f:
                raw = f.read().decode("utf-8", "surrogateescape")
        except FileNotFoundError:
            return []
        rows = []
        for line in raw.splitlines():
            head, _, msg = line.partition("\t")
            parts = head.split(" ", 2)
            if len(parts) == 3:
                rows.append((parts[0], parts[1], parts[2], msg))
        return rows

    def reflog_name(self, rev: str) -> str:
        """Full ref name whose log ``rev`` refers to (HEAD, a branch, a remote branch)."""
        if rev in ("", "@", "HEAD"):
            return "HEAD"
        for cand in (rev, f"refs/{rev}", f"refs/heads/{rev}", f"refs/remotes/{rev}"):
            if os.path.exists(os.path.join(self.git_dir, "logs", cand)) or self.read_ref(cand):
                return cand
        raise GitError(f"ambiguous argument '{rev}': unknown revision or path")

    def write_symbolic_ref(self, name: str, target: str) -> None:
        path = os.path.join(self.git_dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="\n") as f:
            f.write(f"ref: {target}\n")
        explain(f"{name} is now a symbolic ref -> {target}")

    def delete_ref(self, name: str) -> None:
        path = os.path.join(self.git_dir, name)
        if os.path.exists(path):
            os.unlink(path)
        log = os.path.join(self.git_dir, "logs", name)
        if os.path.isfile(log) and name != "HEAD":
            os.unlink(log)
        packed = self._read_packed_refs()
        if name in packed:
            del packed[name]
            lines = ["# pack-refs with: peeled fully-peeled sorted \n"]
            lines += [f"{s} {n}\n" for n, s in sorted(packed.items())]
            with open(os.path.join(self.git_dir, "packed-refs"), "w", newline="\n") as f:
                f.writelines(lines)

    # ---------------------------------------------------------------- HEAD
    def head_ref(self) -> str | None:
        """The ref HEAD points at (e.g. 'refs/heads/main'), or None if detached."""
        try:
            with open(os.path.join(self.git_dir, "HEAD")) as f:
                content = f.read().strip()
        except FileNotFoundError:
            raise GitError(f"not a hunt repository: the {os.path.basename(self.git_dir)} folder has no HEAD file (damaged?)") from None
        return content[5:].strip() if content.startswith("ref: ") else None

    def head_sha(self) -> str | None:
        ref = self.head_ref()
        if ref is not None:
            return self.read_ref(ref)
        with open(os.path.join(self.git_dir, "HEAD")) as f:
            return f.read().strip() or None

    def current_branch(self) -> str | None:
        ref = self.head_ref()
        if ref and ref.startswith("refs/heads/"):
            return ref[len("refs/heads/"):]
        return None

    def set_head_to(self, sha: str, msg: str | None = None) -> None:
        """Advance whatever HEAD points at (the branch, or HEAD itself if detached)."""
        ref = self.head_ref()
        if ref is not None:
            self.update_ref(ref, sha, msg)
        else:
            old = self.head_sha()
            with open(os.path.join(self.git_dir, "HEAD"), "w", newline="\n") as f:
                f.write(sha + "\n")
            self._log_ref_move("HEAD", old or ZERO, sha, msg)

    # ------------------------------------------------------ revision lookup
    def peel(self, sha: str, want: str = "commit") -> str:
        """Follow annotated tags (and commit -> tree) until the wanted type."""
        for _ in range(16):
            kind, data = self.objects.read(sha)
            if kind == want:
                return sha
            if kind == "tag":
                sha = parse_tag(data)[0]
            elif kind == "commit" and want == "tree":
                return parse_commit(data).tree
            else:
                raise GitError(f"object {sha[:7]} is a {kind}, not a {want}")
        raise GitError("tag chain too deep")

    def _resolve_base(self, name: str, original: str) -> str:
        at = re.fullmatch(r"(.*)@\{(\d+)\}", name)
        if at:                                            # <ref>@{n}: where the ref was n moves ago
            log_name = self.reflog_name(at.group(1))
            rows = self.read_reflog(log_name)
            n = int(at.group(2))
            if n >= len(rows):
                raise GitError(f"log for '{at.group(1) or 'HEAD'}' only has {len(rows)} entries")
            return rows[-1 - n][1]
        if name in ("", "HEAD", "@"):
            sha = self.head_sha()
            if not sha:
                raise GitError(f"ambiguous argument '{original}': unknown revision "
                               "(HEAD does not point to a commit yet)")
            return sha
        for cand in (name, f"refs/{name}", f"refs/tags/{name}",
                     f"refs/heads/{name}", f"refs/remotes/{name}",
                     f"refs/remotes/{name}/HEAD"):
            sha = self.read_ref(cand)
            if sha:
                return sha
        if is_sha(name) and self.objects.exists(name):
            return name
        if len(name) >= 4 and all(c in "0123456789abcdefABCDEF" for c in name):
            try:
                return self.objects.expand(name)
            except GitError:
                pass
        raise GitError(f"ambiguous argument '{original}': unknown revision or path")

    _SUFFIX = re.compile(r"\^\{(\w*)\}|\^(\d*)|~(\d*)")

    def resolve(self, rev: str) -> str:
        """Resolve a revision expression to an object id.

        Supports names (HEAD, branches, tags), (short) ids, the suffixes ``^``, ``^N``,
        ``~N``, ``^{commit}``, ``^{tree}``, ``^{blob}``, ``^{tag}`` and ``^{}`` (peel tags),
        and ``<rev>:<path>`` for the object at a path inside that revision's tree.
        """
        colon = rev.find(":")
        if colon > 0:                                  # <rev>:<path>  (refs can't contain ':')
            base_rev, path = rev[:colon], rev[colon + 1:]
            sha = self.resolve_tree(base_rev)
            for part in (p for p in path.split("/") if p):
                entry = next((e for e in self.read_tree(sha) if e.name == part), None)
                if entry is None:
                    raise GitError(f"path '{path}' does not exist in '{base_rev}'")
                sha = entry.sha
            return sha

        m = re.search(r"[~^]", rev)
        pos = m.start() if m else len(rev)
        sha = self._resolve_base(rev[:pos], rev)
        while pos < len(rev):
            tok = self._SUFFIX.match(rev, pos)
            if not tok:
                raise GitError(f"ambiguous argument '{rev}': unknown revision or path")
            pos = tok.end()
            if tok.group(1) is not None:                         # ^{type}
                sha = self._peel_to(sha, tok.group(1), rev)
            elif tok.group(3) is not None:                       # ~N : N-th first-parent ancestor
                commit_sha = self.peel(sha, "commit")
                for _ in range(int(tok.group(3) or 1)):
                    parents = self.read_commit(commit_sha).parents
                    if not parents:
                        raise GitError(f"'{rev}': no such ancestor")
                    commit_sha = parents[0]
                sha = commit_sha
            else:                                                # ^N : N-th parent (^0 = itself)
                n = int(tok.group(2) or 1)
                commit_sha = self.peel(sha, "commit")
                if n == 0:
                    sha = commit_sha
                else:
                    parents = self.read_commit(commit_sha).parents
                    if n > len(parents):
                        raise GitError(f"'{rev}': no such parent")
                    sha = parents[n - 1]
        return sha

    def _peel_to(self, sha: str, kind: str, rev: str) -> str:
        """Implement ``<rev>^{kind}``: '' peels tags only; otherwise reach that object type."""
        if kind in ("commit", "tree"):
            return self.peel(sha, kind)
        for _ in range(16):
            actual, data = self.objects.read(sha)
            if actual == "tag" and kind != "tag":
                sha = parse_tag(data)[0]
                continue
            if kind in ("", actual):
                return sha
            break
        raise GitError(f"'{rev}': object is not a {kind}")

    def resolve_commit(self, rev: str) -> str:
        return self.peel(self.resolve(rev), "commit")

    def resolve_tree(self, rev: str) -> str:
        sha = self.resolve(rev)
        kind, _ = self.objects.read(sha)
        return sha if kind == "tree" else self.peel(sha, "tree")

    # -------------------------------------------------------- object access
    def read_commit(self, sha: str) -> Commit:
        kind, data = self.objects.read(sha)
        if kind != "commit":
            raise GitError(f"object {sha[:7]} is a {kind}, not a commit")
        return parse_commit(data)

    def read_tree(self, sha: str) -> list[TreeEntry]:
        kind, data = self.objects.read(sha)
        if kind != "tree":
            raise GitError(f"object {sha[:7]} is a {kind}, not a tree")
        return parse_tree(data)

    def flatten_tree(self, tree_sha: str, prefix: str = "") -> dict[str, tuple[str, str]]:
        """Expand a tree into {path: (mode, sha)} for every non-tree entry."""
        flat: dict[str, tuple[str, str]] = {}
        for e in self.read_tree(tree_sha):
            path = prefix + e.name
            if e.is_tree:
                flat.update(self.flatten_tree(e.sha, path + "/"))
            else:
                flat[path] = (e.mode, e.sha)
        return flat

    def head_flat(self) -> dict[str, tuple[str, str]]:
        sha = self.head_sha()
        return self.flatten_tree(self.read_commit(sha).tree) if sha else {}

    def write_tree_from_flat(self, flat: dict[str, tuple[str, str]]) -> str:
        """Build (and store) nested tree objects from a flat path map."""
        root: dict = {}
        for path, (mode, sha) in flat.items():
            node = root
            *dirs, leaf = path.split("/")
            for d in dirs:
                node = node.setdefault(d, {})
            node[leaf] = (mode, sha)

        def write(node: dict) -> str:
            entries = []
            for name, value in node.items():
                if isinstance(value, dict):
                    entries.append(TreeEntry("40000", name, write(value)))
                else:
                    entries.append(TreeEntry(value[0], name, value[1]))
            return self.objects.write("tree", serialize_tree(entries))

        return write(root)

    def write_tree_from_directory(self, directory: str | None = None) -> str:
        """Snapshot a directory as a tree, ignoring the repository folders .hunt and .git (CodeCrafters' write-tree)."""
        directory = directory or self.work_tree
        entries = []
        for name in sorted(os.listdir(directory)):
            if is_dotgit(name):
                continue
            full = os.path.join(directory, name)
            st = os.lstat(full)
            if stat.S_ISDIR(st.st_mode):
                sub = self.write_tree_from_directory(full)
                if sub == EMPTY_TREE:   # git cannot store empty directories
                    continue
                entries.append(TreeEntry("40000", name, sub))
            else:
                mode, data = self._read_worktree_blob(full, st)
                entries.append(TreeEntry(format(mode, "o"), name,
                                         self.objects.write("blob", data)))
        return self.objects.write("tree", serialize_tree(entries))

    # ------------------------------------------------------------- identity
    def identity_is_default(self) -> bool:
        """True when nobody has said who the author is (no GIT_AUTHOR_* variables, no user.name/user.email)."""
        env = os.environ
        return not ((env.get("GIT_AUTHOR_NAME") or self.config.get("user.name"))
                    and (env.get("GIT_AUTHOR_EMAIL") or self.config.get("user.email")))

    def identity(self, role: str) -> str:
        """'Name <email> timestamp tz' for 'author' or 'committer'."""
        env = os.environ
        r = role.upper()
        name = env.get(f"GIT_{r}_NAME") or self.config.get("user.name") or "CodeHunter User"
        email = env.get(f"GIT_{r}_EMAIL") or self.config.get("user.email") or "codehunter@example.com"
        date = env.get(f"GIT_{r}_DATE", "")
        m = re.fullmatch(r"@?(\d+) ([+-]\d{4})", date.strip())
        if m:
            ts, tz = m.group(1), m.group(2)
        else:
            now = int(time.time())
            ts, tz = str(now), format_tz(local_tz_offset(now))
        return f"{name} <{email}> {ts} {tz}"

    def create_commit(self, tree: str, parents: list[str], message: str,
                      author: str | None = None) -> str:
        commit = Commit(tree, parents, author or self.identity("author"),
                        self.identity("committer"), message)
        return self.objects.write("commit", serialize_commit(commit))

    # ---------------------------------------------------------------- index
    @property
    def index_path(self) -> str:
        return os.path.join(self.git_dir, "index")

    def load_index(self) -> Index:
        return Index.read(self.index_path)

    def save_index(self, index: Index) -> None:
        self._forget_stale_stats(index)
        index.write(self.index_path)
        self._mode_cache = None

    def _forget_stale_stats(self, index: Index, window: int = 60) -> None:
        """Drop the remembered file times of an entry whose file has been rewritten since (restore --source, stash pop).

        Real git compares whole seconds: rewritten in the same second, with the same size, such a file would look
        unchanged to it. Only files noted in the last ``window`` seconds can be mistaken like that."""
        recent = time.time() - window
        for path, e in list(index.entries.items()):
            if e.mtime_s < recent:
                continue
            try:
                st = os.lstat(self.abs_path(path))
            except OSError:
                continue
            if st.st_mtime_ns != e.mtime_total_ns:
                index.entries[path] = IndexEntry(path, e.sha, e.mode)

    def _indexed_mode(self, rel: str) -> int | None:
        if self._mode_cache is None:
            try:
                self._mode_cache = {p: e.mode for p, e in self.load_index().entries.items()}
            except GitError:
                self._mode_cache = {}
        return self._mode_cache.get(rel)

    def worktree_mode(self, rel: str, st: os.stat_result) -> int:
        """The mode git would record for a working-tree file.

        Normally that is read from the file. Where the file system cannot tell (core.filemode=false or
        core.symlinks=false, i.e. Windows) a tracked file simply keeps the mode it already has in the
        index, and a new file is a plain 100644 file - exactly what git does."""
        if stat.S_ISLNK(st.st_mode):
            return 0o120000
        if self.filemode and self.symlinks:
            return mode_from_stat(st)
        known = self._indexed_mode(rel)
        if known == 0o120000 and not self.symlinks:       # a link stored as a plain file holding its target
            return known
        if not self.filemode:
            return known if known in (0o100644, 0o100755) else 0o100644
        return mode_from_stat(st)

    # ---------------------------------------------------------- working tree
    def abs_path(self, rel: str) -> str:
        return os.path.join(self.work_tree, rel)

    def _read_worktree_blob(self, full: str, st: os.stat_result, rel: str | None = None) -> tuple[int, bytes]:
        if rel is None:
            rel = os.path.relpath(full, self.work_tree).replace(os.sep, "/")
        mode = self.worktree_mode(rel, st)
        if mode == 0o120000 and stat.S_ISLNK(st.st_mode):
            return mode, os.fsencode(os.readlink(full))
        with open(full, "rb") as f:                      # includes a link kept as a plain file
            return mode, f.read()

    def entry_for_file(self, rel: str) -> IndexEntry:
        """Hash a working-tree file into the object store; return its index entry."""
        full = self.abs_path(rel)
        st = os.lstat(full)
        mode, data = self._read_worktree_blob(full, st, rel)
        sha = self.objects.write("blob", data)
        return IndexEntry.from_stat(rel, sha, mode, st)

    def file_state(self, entry: IndexEntry, index_mtime_ns: int = 0) -> str:
        """Compare a tracked file with its index entry: 'ok', 'modified' or 'deleted'."""
        full = self.abs_path(entry.path)
        try:
            st = os.lstat(full)
        except (FileNotFoundError, NotADirectoryError):
            return "deleted"
        if stat.S_ISDIR(st.st_mode):
            return "deleted"
        mode = self.worktree_mode(entry.path, st)
        if mode != entry.mode:
            return "modified"
        # Fast path: same size and mtime means unchanged - unless the file was
        # written in the same instant the index was (the "racily clean" case).
        if (st.st_size == entry.size and st.st_mtime_ns == entry.mtime_total_ns
                and (not index_mtime_ns or st.st_mtime_ns < index_mtime_ns)):
            return "ok"
        _, data = self._read_worktree_blob(full, st, entry.path)
        return "ok" if hash_bytes("blob", data) == entry.sha else "modified"

    def walk_untracked(self, index: Index, rel_dir: str = "",
                       collapse: bool = True) -> Iterator[str]:
        """Yield untracked, non-ignored paths. Directories get a trailing '/'
        when ``collapse`` is set (like ``git status``); otherwise files only."""
        tracked_dirs = index.tracked_dirs()
        yield from self._walk(index, tracked_dirs, rel_dir, collapse)

    def _walk(self, index: Index, tracked_dirs: set[str], rel_dir: str,
              collapse: bool) -> Iterator[str]:
        base = self.abs_path(rel_dir) if rel_dir else self.work_tree
        try:
            entries = sorted(os.scandir(base), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if is_dotgit(e.name):
                continue
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            is_dir = e.is_dir(follow_symlinks=False)
            if self.ignore.is_ignored(rel, is_dir):
                continue
            if is_dir:
                if rel in tracked_dirs:
                    yield from self._walk(index, tracked_dirs, rel, collapse)
                elif collapse:
                    if any(True for _ in self._walk(index, tracked_dirs, rel, False)):
                        yield rel + "/"
                else:
                    yield from self._walk(index, tracked_dirs, rel, collapse)
            elif rel not in index.entries and rel not in index.conflicts:
                yield rel

    # ------------------------------------------------------ checkout engine
    def _safe_target(self, rel: str) -> str:
        """Full path for ``rel``, refusing to write through symlinked directories."""
        validate_path(rel)
        cur = self.work_tree
        for part in rel.split("/")[:-1]:
            cur = os.path.join(cur, part)
            if os.path.islink(cur):
                raise GitError(f"refusing to write through symlink '{os.path.relpath(cur, self.work_tree)}'")
        return os.path.join(self.work_tree, rel)

    def _prune_empty_dirs(self, rel: str) -> None:
        d = os.path.dirname(rel)
        while d:
            try:
                os.rmdir(self.abs_path(d))
            except OSError:
                break
            d = os.path.dirname(d)

    def write_worktree_file(self, rel: str, mode: str, sha: str) -> None:
        target = self._safe_target(rel)
        if mode == "160000":            # submodule: just make the directory
            os.makedirs(target, exist_ok=True)
            return
        kind, data = self.objects.read(sha)
        if kind != "blob":
            raise GitError(f"object {sha[:7]} for '{rel}' is not a blob")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.lexists(target):
            if os.path.isdir(target) and not os.path.islink(target):
                shutil.rmtree(target)
            else:
                os.unlink(target)
        if mode == "120000":
            if self.symlinks:
                try:
                    os.symlink(os.fsdecode(data), target)
                    return
                except (OSError, NotImplementedError):    # e.g. Windows without the privilege: fall back
                    pass
            with open(target, "wb") as f:                 # a plain file holding the link's target path
                f.write(data)
        else:
            with open(target, "wb") as f:
                f.write(data)
            os.chmod(target, 0o755 if mode == "100755" else 0o644)

    def apply_tree(self, old: dict[str, tuple[str, str]],
                   new: dict[str, tuple[str, str]], index: Index,
                   force: bool = False) -> None:
        """Make the working tree and index match ``new``, given the state ``old``.

        Paths whose entry is identical in ``old`` and ``new`` are left alone, so
        local edits (and deletions) to them survive a branch switch exactly as in
        real git.  ``force=True`` (used by ``reset --hard``) rewrites any path
        whose file or index entry has drifted from ``new``.
        """
        for path in sorted(old.keys() - new.keys()):
            full = self.abs_path(path)
            if os.path.lexists(full) and not os.path.isdir(full):
                os.unlink(full)
            elif os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full, ignore_errors=True)
            index.entries.pop(path, None)
            self._prune_empty_dirs(path)
        for path, (mode, sha) in sorted(new.items()):
            if old.get(path) == (mode, sha):
                if not force:
                    continue                  # untouched by this switch: keep local state
                entry = index.entries.get(path)
                if entry is not None and entry.sha == sha and \
                        self.file_state(entry, index.mtime_ns) == "ok":
                    continue
            self.write_worktree_file(path, mode, sha)
            if mode == "160000":
                index.entries[path] = IndexEntry(path, sha, 0o160000)
            else:
                index.entries[path] = IndexEntry.from_stat(
                    path, sha, int(mode, 8), os.lstat(self.abs_path(path)))
