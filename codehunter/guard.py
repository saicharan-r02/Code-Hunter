"""guard: stop secrets (keys, tokens, passwords) from being committed.

    hunt guard                 what you have staged (only the lines you are adding)
    hunt guard --all           every tracked file, as staged
    hunt guard --history       every line ever added, in every commit reachable from a ref
    (and `hunt commit` runs the staged check itself; --no-guard skips it)

The rules favour precision over recall: a short list of formats that are unmistakably
credentials, plus `password = "..."`-style assignments that survive a placeholder filter.
A finding never prints the whole secret, only its first characters.

To allow something on purpose: put `codehunter:allow` in a comment on the same line, or list the
file / rule in a `.codehunterguard` file at the top of the repository:

    # one entry per line
    tests/fixtures/*          <- a path pattern (fnmatch, * also matches /)
    rule:generic-secret       <- switch a whole rule off
"""

from __future__ import annotations

import difflib
import fnmatch
import math
import os
import re
from dataclasses import dataclass

from .commands import _walk_history, open_repo, short
from .errors import GitError
from .repo import Repository
from .util import err, out, quote_path

MAX_BYTES = 1_000_000

# (rule id, compiled regex, what it is). Group "secret" (or the whole match) is what gets masked.
RULES: list[tuple[str, re.Pattern, str]] = [
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"),
     "a private key"),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "an AWS access key id"),
    ("aws-secret-key", re.compile(r"(?i)aws[\w .-]{0,25}(?:secret|private)[\w .-]{0,25}['\"=: ]+(?P<secret>[0-9a-zA-Z/+]{40})\b"),
     "an AWS secret access key"),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"), "a GitHub token"),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "a Slack token"),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "a Google API key"),
    ("stripe-key", re.compile(r"\b[sr]k_live_[0-9a-zA-Z]{20,}\b"), "a live Stripe key"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "a signed JSON web token"),
    ("url-credentials", re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@'\"<>${}]+:(?P<secret>[^\s@'\"<>/${}]{4,})@[\w.-]+"),
     "a password inside a URL"),
    ("generic-secret", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)\b"
        r"[\"']?\s*[:=]\s*[\"'](?P<secret>[^\"'\s]{8,})[\"']"), "a hard-coded password or key"),
]

_PLACEHOLDER = re.compile(
    r"(?i)example|change.?me|your[_-]|xxxx|placeholder|dummy|sample|fake|test|\*{3,}|<|>|\$\{|\{\{|%\(?s|"
    r"getenv|environ|password|secret|token|api.?key|todo|none|null|true|false|redacted|1234|abcd|qwer")
_URL_PLACEHOLDER = re.compile(r"(?i)^(?:pass|password|passwd|secret|pwd|xxx+|\*+|changeme|token)$")
ALLOW_MARK = "codehunter:allow"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    what: str
    masked: str
    where: str = ""                  # commit id when scanning history

    def render(self) -> str:
        loc = f"{quote_path(self.path)}:{self.line}"
        tail = f"   (commit {self.where})" if self.where else ""
        return f"  {loc:<34} [{self.rule}] {self.what}: {self.masked}{tail}"


def _entropy(text: str) -> float:
    counts = {c: text.count(c) for c in set(text)}
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def mask(secret: str) -> str:
    if len(secret) <= 8:
        return secret[:2] + "…"
    return f"{secret[:4]}…{secret[-2:]} ({len(secret)} chars)"


def _plausible(rule: str, value: str) -> bool:
    """Filter out placeholders and low-entropy values for the two assignment-style rules."""
    if rule == "generic-secret":
        if _PLACEHOLDER.search(value):
            return False
        classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w]"))
        return classes >= 2 and _entropy(value) >= 3.0
    if rule == "url-credentials":
        return not _URL_PLACEHOLDER.match(value) and not _PLACEHOLDER.search(value)
    if rule == "aws-secret-key":
        return _entropy(value) >= 3.5
    return True


class Allow:
    """The .codehunterguard file: path patterns and `rule:<id>` entries to leave alone."""

    def __init__(self, repo: Repository | None = None, text: str = ""):
        self.paths: list[str] = []
        self.rules: set[str] = set()
        if repo is not None and not text:
            try:
                with open(os.path.join(repo.work_tree, ".codehunterguard"), encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                text = ""
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if line.startswith("rule:"):
                self.rules.add(line[5:].strip())
            elif line:
                self.paths.append(line.lstrip("/"))

    def skips(self, path: str) -> bool:
        return any(fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(path, pat.rstrip("/") + "/*") for pat in self.paths)


def is_text(data: bytes) -> bool:
    return b"\0" not in data[:8000]


def scan_lines(path: str, lines: list[tuple[int, str]], allow: Allow | None = None, where: str = "") -> list[Finding]:
    """Scan ``(line number, text)`` pairs; returns one Finding per match."""
    allow = allow or Allow()
    if allow.skips(path):
        return []
    found: list[Finding] = []
    for number, text in lines:
        if ALLOW_MARK in text or len(text) > 2000:
            continue
        for rule, pattern, what in RULES:
            if rule in allow.rules:
                continue
            for m in pattern.finditer(text):
                secret = m.groupdict().get("secret") or m.group(0)
                if _plausible(rule, secret):
                    shown = m.group(0)[:30] if rule == "private-key" else mask(secret)
                    found.append(Finding(path, number, rule, what, shown, where))
    return found


def scan_text(path: str, data: bytes, allow: Allow | None = None) -> list[Finding]:
    if len(data) > MAX_BYTES or not is_text(data):
        return []
    text = data.decode("utf-8", "replace")
    return scan_lines(path, list(enumerate(text.split("\n"), 1)), allow)


def added_lines(old: bytes | None, new: bytes) -> list[tuple[int, str]]:
    """The lines of ``new`` that are not in ``old`` (everything if ``old`` is None)."""
    new_lines = new.decode("utf-8", "replace").split("\n")
    if not old:
        return list(enumerate(new_lines, 1))
    old_lines = old.decode("utf-8", "replace").split("\n")
    added: list[tuple[int, str]] = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag in ("insert", "replace"):
            added += [(j + 1, new_lines[j]) for j in range(j1, j2)]
    return added


def _blob(repo: Repository, sha: str) -> bytes:
    return repo.objects.read(sha)[1]


def scan_staged(repo: Repository, base_flat: dict | None = None) -> list[Finding]:
    """Findings among the lines you are adding: the index compared with HEAD (or ``base_flat``)."""
    allow = Allow(repo)
    base = repo.head_flat() if base_flat is None else base_flat
    findings: list[Finding] = []
    for path, (mode, sha) in sorted(repo.load_index().flat().items()):
        if mode == "160000" or (path in base and base[path] == (mode, sha)):
            continue
        data = _blob(repo, sha)
        if len(data) > MAX_BYTES or not is_text(data):
            continue
        old = _blob(repo, base[path][1]) if path in base and base[path][0] != "160000" else None
        findings += scan_lines(path, added_lines(old, data), allow)
    return findings


def scan_index(repo: Repository) -> list[Finding]:
    """Every tracked file, as staged."""
    allow = Allow(repo)
    findings: list[Finding] = []
    for path, (mode, sha) in sorted(repo.load_index().flat().items()):
        if mode != "160000":
            findings += scan_text(path, _blob(repo, sha), allow)
    return findings


def scan_history(repo: Repository) -> list[Finding]:
    """Every line added by any commit reachable from a branch, tag or HEAD (first finding per place)."""
    allow = Allow(repo)
    starts = {s for s in repo.list_refs("refs/").values()}
    if repo.head_sha():
        starts.add(repo.head_sha())
    starts = {repo.peel(s, "commit") for s in starts if repo.objects.read(s)[0] in ("commit", "tag")}
    findings: list[Finding] = []
    seen: set[tuple[str, str, str]] = set()
    for sha, commit in _walk_history(repo, sorted(starts)):
        new = repo.flatten_tree(commit.tree)
        old = repo.flatten_tree(repo.read_commit(commit.parents[0]).tree) if commit.parents else {}
        for path, (mode, blob) in sorted(new.items()):
            if mode == "160000" or old.get(path) == (mode, blob):
                continue
            data = _blob(repo, blob)
            if len(data) > MAX_BYTES or not is_text(data):
                continue
            prev = _blob(repo, old[path][1]) if path in old and old[path][0] != "160000" else None
            for f in scan_lines(path, added_lines(prev, data), allow, short(sha)):
                key = (f.path, f.rule, f.masked)
                if key not in seen:                      # the same secret re-added in later commits: report once
                    seen.add(key)
                    findings.append(f)
    return findings


def explain_block(findings: list[Finding]) -> None:
    for f in findings:
        err(f.render())


def cmd_guard(args) -> int:
    repo = open_repo()
    if args.history:
        findings, label = scan_history(repo), "in the history"
    elif args.all:
        findings, label = scan_index(repo), "in the tracked files"
    else:
        findings, label = scan_staged(repo), "in what you have staged"
    if not findings:
        out(f"No secrets found {label}.")
        return 0
    out(f"Possible secrets {label}:")
    for f in findings:
        out(f.render())
    out("\nIf a real secret was committed, treat it as leaked: revoke or rotate it first, then remove it.\n"
        "To allow a line on purpose, add `codehunter:allow` in a comment on it, or list the file in .codehunterguard.")
    return 1


def check_before_commit(repo: Repository, base_flat: dict) -> None:
    """Called by `commit`: refuse to record a commit that adds an apparent secret."""
    if (repo.config.get("codehunter.guard") or "").lower() in ("off", "false", "0", "no"):
        return
    findings = scan_staged(repo, base_flat)
    if not findings:
        return
    err("error: hunt guard found what looks like a secret in the changes you are about to commit:")
    explain_block(findings)
    err("hint: remove it (and treat it as leaked: rotate it), or mark a deliberate one with `codehunter:allow`\n"
        "hint: on that line or in .codehunterguard. To commit anyway: hunt commit --no-guard")
    raise GitError("Aborting commit: possible secret staged.")
