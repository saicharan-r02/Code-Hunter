"""Command-line entry point.

    python -m codehunter <command> [args]
    python codehunter/main.py <command> [args]    (also works, e.g. from PowerShell on Windows)
    hunt <command> [args]                         (after `python -m pip install -e .`; works from any folder)
    bin/hunt <command> [args]                     (without installing; bin\\hunt.cmd on Windows)
    ./your_program.sh <command> [args]            (what CodeCrafters runs)
"""

from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("hunt needs Python 3.11 or newer; this is Python %d.%d.\n"
             "Download a current one from https://www.python.org/downloads/" % sys.version_info[:2])

if __package__ in (None, ""):
    # Started as a plain script. Python then puts the codehunter/ folder itself first on the import path, where
    # files such as bisect.py or config.py would shadow the standard library (and `from . import` fails).
    # Put the project folder there instead and re-enter as the package. This must run before any import.
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [os.path.dirname(_here)] + [p for p in sys.path if os.path.abspath(p or ".") != _here]
    from codehunter.main import main as _main
    sys.exit(_main())

import argparse

from . import __version__, adopt, bisect, blame, hosting, commands, extras, guard, health, insight, loc, push, refcmds, remote, replay, reviewcmds, selfcheck, stash, toolkit, trace, undo, workflow
from .errors import GitError
from .repo import set_action


# How `hunt --help` lists the commands: one table, in the order a person meets them.
HELP_GROUPS = [
    ("Everyday Git", "init clone adopt add commit status log show diff branch switch checkout restore reset rm mv merge "
                     "rebase cherry-pick revert stash tag describe blame grep bisect clean shortlog reflog archive config"),
    ("Remotes", "remote fetch pull push ls-remote host"),
    ("Code review (built in: commit, status, show and log --reviews use it too)",
     "scan review findings reviews index watch forget auto serve worker doctor selftest"),
    ("Project tools", "guard todo tree loc changelog release recap hotspots health undo stats selfcheck version"),
    ("Plumbing", "cat-file hash-object ls-tree write-tree commit-tree ls-files rev-parse fsck rev-list show-ref symbolic-ref "
                 "update-ref count-objects check-ignore merge-base"),
]


def _grouped_help(helps: dict[str, str]) -> str:
    placed: set[str] = set()
    blocks = []
    for title, names in HELP_GROUPS + [("Other", "")]:
        wanted = names.split() if names else [n for n in helps if n not in placed]
        rows = [f"  {n:<14}{helps[n]}" for n in wanted if n in helps and n not in placed]
        placed.update(n for n in wanted if n in helps)
        if rows:
            blocks.append(title + "\n" + "\n".join(rows))
    return "commands:\n\n" + "\n\n".join(blocks) + "\n\nRun `hunt <command> -h` for the options of one command."


class _CommandParser(argparse.ArgumentParser):
    """The parser of one command. Words and flags may come in any order, on every Python hunt supports.

    Plain argparse before Python 3.12.7 reads `push origin --delete feature` wrongly: the optional word `remote`
    takes `origin`, the list of refspecs closes with nothing in it, and `feature` is left over ("unrecognized
    arguments"). Reading the flags first and the words second (argparse's "intermixed" mode) gives the answer git
    gives, and the same answer on 3.11, 3.12 and 3.13."""

    _reading = False

    def parse_known_args(self, args=None, namespace=None):
        takes_the_rest = any(a.nargs in (argparse.REMAINDER, argparse.PARSER) for a in self._get_positional_actions())
        if self._reading or takes_the_rest or args is None or "--" in args:
            # `hunt bisect run <command...>` must keep every word as it is, and everything after a `--` is a path:
            # argparse already reads those the way git does, so they are left alone.
            return super().parse_known_args(args, namespace)
        self._reading = True                                # on 3.11 the intermixed reader calls this method again
        try:
            return self.parse_known_intermixed_args(args, namespace)
        finally:
            self._reading = False


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hunt", formatter_class=argparse.RawDescriptionHelpFormatter,
                                description="CodeHunter: a Git implementation written from scratch in Python that also reviews\n"
                                            "your code as you work. One program; the Git commands and the review share one engine.")
    p.add_argument("--explain", action="store_true",
                   help="learning mode: narrate low-level object/ref/index writes on stderr")
    p.add_argument("--version", action="version", version=f"hunt version {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>", parser_class=_CommandParser)
    helps: dict[str, str] = {}

    def add(name: str, func, help: str) -> argparse.ArgumentParser:
        helps[name] = help
        sp = sub.add_parser(name, description=help)       # no help= here: the grouped list at the bottom names it
        sp.set_defaults(func=func)
        return sp

    # --- plumbing (the CodeCrafters stages) -------------------------------
    sp = add("init", commands.cmd_init, "create an empty repository")
    sp.add_argument("directory", nargs="?")
    sp.add_argument("-b", "--initial-branch", default="main")

    sp = add("cat-file", commands.cmd_cat_file, "show an object's content, type or size")
    sp.add_argument("-p", dest="pretty", action="store_true", help="pretty-print")
    sp.add_argument("-t", dest="type", action="store_true", help="show type")
    sp.add_argument("-s", dest="size", action="store_true", help="show size")
    sp.add_argument("-e", dest="exists", action="store_true", help="exit 0 if the object exists")
    sp.add_argument("objects", nargs="+", metavar="object")

    sp = add("hash-object", commands.cmd_hash_object, "compute (and optionally store) an object id")
    sp.add_argument("-w", dest="write", action="store_true", help="write the object")
    sp.add_argument("-t", dest="kind", default="blob")
    sp.add_argument("--stdin", action="store_true")
    sp.add_argument("files", nargs="*")

    sp = add("ls-tree", commands.cmd_ls_tree, "list the contents of a tree")
    sp.add_argument("--name-only", "--name-status", dest="name_only", action="store_true")
    sp.add_argument("-r", dest="recursive", action="store_true")
    sp.add_argument("tree", metavar="tree-ish")

    sp = add("write-tree", commands.cmd_write_tree, "write the index (or working directory) as a tree")
    sp.add_argument("--worktree", action="store_true", help="snapshot the directory, ignoring the index")

    sp = add("commit-tree", commands.cmd_commit_tree, "create a commit object from a tree")
    sp.add_argument("tree")
    sp.add_argument("-p", dest="parent", action="append")
    sp.add_argument("-m", dest="message", action="append")

    # --- everyday commands ------------------------------------------------
    sp = add("add", commands.cmd_add, "stage files")
    sp.add_argument("-A", "--all", action="store_true")
    sp.add_argument("paths", nargs="*")

    sp = add("commit", commands.cmd_commit, "record staged changes")
    sp.add_argument("-m", dest="message", action="append")
    sp.add_argument("-F", "--file", help="read the message from a file ('-' for stdin)")
    sp.add_argument("-a", "--all", action="store_true", help="stage tracked changes first")
    sp.add_argument("--amend", action="store_true", help="replace the tip commit")
    sp.add_argument("--allow-empty", action="store_true")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("--no-guard", action="store_true", help="skip the secret scan (see `hunt guard`)")
    sp.add_argument("--no-review", action="store_true", help="skip the instant check of the files you changed")

    sp = add("status", commands.cmd_status, "show working tree status")
    sp.add_argument("-s", "--short", "--porcelain", dest="short", action="store_true")

    sp = add("log", commands.cmd_log, "show commit history")
    sp.add_argument("--oneline", action="store_true")
    sp.add_argument("--format", "--pretty", dest="format", metavar="FORMAT",
                    help="custom layout, e.g. --format='%%h %%an: %%s' (see codehunter/pretty.py for placeholders)")
    sp.add_argument("--all", action="store_true", help="every ref, not just HEAD")
    sp.add_argument("--decorate", action="store_true", help="show ref names (automatic on a terminal)")
    sp.add_argument("-n", "--max-count", type=int)
    sp.add_argument("--author", action="append", metavar="PATTERN", help="only commits whose author matches (regex)")
    sp.add_argument("--grep", action="append", metavar="PATTERN", help="only commits whose message matches (regex)")
    sp.add_argument("-i", "--regexp-ignore-case", action="store_true", help="make --author/--grep case-insensitive")
    sp.add_argument("--since", "--after", dest="since", metavar="DATE", help="only commits newer than this ('3 days ago', 2026-11-01)")
    sp.add_argument("--until", "--before", dest="until", metavar="DATE", help="only commits older than this")
    sp.add_argument("--merges", action="store_true", help="only merge commits")
    sp.add_argument("--no-merges", action="store_true", help="skip merge commits")
    sp.add_argument("--reviews", action="store_true", help="under each commit, what its CodeHunter review found")
    sp.add_argument("rev", nargs="?")

    sp = add("show", commands.cmd_show, "show a commit, tree or blob")
    sp.add_argument("object", nargs="?")

    sp = add("diff", commands.cmd_diff, "show changes")
    sp.add_argument("--cached", "--staged", dest="cached", action="store_true")
    sp.add_argument("--stat", action="store_true")
    sp.add_argument("--name-only", action="store_true")
    sp.add_argument("--name-status", action="store_true")
    sp.add_argument("--exit-code", "--quiet", action="store_true", help="exit 1 if there are changes")
    sp.add_argument("args", nargs="*", help="revisions and/or paths")

    sp = add("branch", commands.cmd_branch, "list, create or delete branches")
    sp.add_argument("-d", "--delete", dest="delete", action="store_true")
    sp.add_argument("-D", dest="force_delete", action="store_true")
    sp.add_argument("-m", "--move", action="store_true", help="rename a branch")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("-r", "--remotes", action="store_true")
    sp.add_argument("-a", "--all", action="store_true")
    sp.add_argument("names", nargs="*")

    sp = add("checkout", commands.cmd_checkout, "switch branches or detach HEAD at a commit")
    sp.add_argument("-b", dest="new_branch", metavar="new-branch")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("target", nargs="?")
    sp.add_argument("paths", nargs="*", help="restore these paths from <target> (or the index)")

    sp = add("tag", commands.cmd_tag, "list, create or delete tags")
    sp.add_argument("-d", "--delete", action="store_true")
    sp.add_argument("-f", "--force", action="store_true", help="replace an existing tag")
    sp.add_argument("-m", dest="message", action="append", help="create an annotated tag")
    sp.add_argument("names", nargs="*")

    sp = add("ls-files", commands.cmd_ls_files, "show files in the index")
    sp.add_argument("-s", "--stage", action="store_true")
    sp.add_argument("-o", "--others", action="store_true", help="show untracked files")

    sp = add("rev-parse", commands.cmd_rev_parse, "resolve names to object ids")
    sp.add_argument("--git-dir", action="store_true", help="print the path of the repository folder (.hunt)")
    sp.add_argument("--show-toplevel", action="store_true", help="print the top of the working tree")
    sp.add_argument("--is-inside-work-tree", action="store_true")
    sp.add_argument("--abbrev-ref", action="store_true", help="print branch/tag names instead of ids")
    sp.add_argument("--short", action="store_true", help="print 7-character ids")
    sp.add_argument("--verify", action="store_true", help="accepted for compatibility (errors are always fatal)")
    sp.add_argument("revs", nargs="*")

    add("fsck", commands.cmd_fsck, "verify the object database")

    sp = add("switch", workflow.cmd_switch, "switch branches")
    sp.add_argument("-c", "--create", metavar="new-branch")
    sp.add_argument("-d", "--detach", action="store_true")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("target", nargs="?")

    sp = add("restore", workflow.cmd_restore, "restore working tree files or unstage changes")
    sp.add_argument("-S", "--staged", action="store_true", help="restore the index")
    sp.add_argument("-W", "--worktree", action="store_true", help="restore the working tree (default)")
    sp.add_argument("-s", "--source", help="restore from this commit instead of the index/HEAD")
    sp.add_argument("paths", nargs="*")

    sp = add("reset", workflow.cmd_reset, "move HEAD, and optionally the index and working tree")
    sp.add_argument("--soft", action="store_true", help="only move HEAD")
    sp.add_argument("--mixed", action="store_true", help="move HEAD and reset the index (default)")
    sp.add_argument("--hard", action="store_true", help="also overwrite the working tree")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("items", nargs="*", metavar="[commit] [-- path...]")

    sp = add("rm", workflow.cmd_rm, "remove files from the working tree and the index")
    sp.add_argument("--cached", action="store_true", help="only remove from the index")
    sp.add_argument("-r", dest="recursive", action="store_true")
    sp.add_argument("-f", "--force", action="store_true")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("paths", nargs="+")

    sp = add("merge", workflow.cmd_merge, "join another branch into the current one")
    sp.add_argument("--abort", action="store_true", help="abandon a conflicted merge")
    sp.add_argument("--no-ff", action="store_true", help="always create a merge commit")
    sp.add_argument("-m", dest="message", action="append")
    sp.add_argument("target", nargs="?")

    sp = add("config", workflow.cmd_config, "read or write configuration values")
    sp.add_argument("--global", dest="use_global", action="store_true")
    sp.add_argument("-l", "--list", dest="list_all", action="store_true")
    sp.add_argument("--unset", action="store_true")
    sp.add_argument("key", nargs="?")
    sp.add_argument("value", nargs="?")

    sp = add("remote", remote.cmd_remote, "manage the repositories you track")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("action", nargs="?", help="add | remove | get-url | set-url (default: list)")
    sp.add_argument("rest", nargs="*")

    sp = add("fetch", remote.cmd_fetch, "download objects and refs from a remote")
    sp.add_argument("--prune", action="store_true", help="delete remote-tracking refs that vanished")
    sp.add_argument("--no-tags", action="store_true")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("remote", nargs="?")

    sp = add("pull", remote.cmd_pull, "fetch, then merge the upstream branch")
    sp.add_argument("--ff-only", action="store_true", help="refuse anything but a fast-forward")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("remote", nargs="?")
    sp.add_argument("branch", nargs="?")

    sp = add("push", push.cmd_push, "send commits to a remote")
    sp.add_argument("-u", "--set-upstream", action="store_true", help="remember this remote branch as upstream")
    sp.add_argument("-f", "--force", action="store_true", help="overwrite even if not a fast-forward")
    sp.add_argument("-d", "--delete", action="store_true", help="delete the named remote branches/tags")
    sp.add_argument("--tags", action="store_true", help="push all tags")
    sp.add_argument("remote", nargs="?")
    sp.add_argument("refspecs", nargs="*", metavar="refspec")

    for name, func, what in (("cherry-pick", replay.cmd_cherry_pick, "apply the change made by existing commits"),
                             ("revert", replay.cmd_revert, "make new commits that undo earlier ones")):
        sp = add(name, func, what)
        sp.add_argument("-n", "--no-commit", action="store_true", help="apply the change but don't commit")
        sp.add_argument("--continue", dest="cont", action="store_true")
        sp.add_argument("--abort", action="store_true")
        sp.add_argument("--skip", action="store_true")
        if name == "cherry-pick":
            sp.add_argument("-x", action="store_true", help="record the original commit id in the message")
        sp.add_argument("commits", nargs="*", metavar="commit")

    sp = add("rebase", replay.cmd_rebase, "re-apply your commits on top of another base")
    sp.add_argument("--onto", help="rebase onto this commit instead of the upstream")
    sp.add_argument("--continue", dest="cont", action="store_true")
    sp.add_argument("--abort", action="store_true")
    sp.add_argument("--skip", action="store_true")
    sp.add_argument("--force", action="store_true", help="re-create commits even if already up to date")
    sp.add_argument("upstream", nargs="?")

    sp = add("reflog", extras.cmd_reflog, "show where HEAD or a branch has pointed before")
    sp.add_argument("-n", "--max-count", type=int)
    sp.add_argument("items", nargs="*", metavar="[show] [ref]")

    sp = add("mv", extras.cmd_mv, "move or rename tracked files")
    sp.add_argument("-f", "--force", action="store_true", help="overwrite an existing destination")
    sp.add_argument("-n", "--dry-run", action="store_true")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("paths", nargs="+", metavar="source... destination")

    sp = add("clean", extras.cmd_clean, "delete untracked files")
    sp.add_argument("-f", "--force", action="store_true", help="really delete (required unless -n)")
    sp.add_argument("-n", "--dry-run", action="store_true", help="only show what would be deleted")
    sp.add_argument("-d", "--directories", action="store_true", help="also delete untracked directories")
    sp.add_argument("-x", "--ignored", action="store_true", help="also delete files matched by .gitignore")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("paths", nargs="*")

    sp = add("shortlog", extras.cmd_shortlog, "summarize history by author")
    sp.add_argument("-s", "--summary", action="store_true", help="only the commit counts")
    sp.add_argument("-n", "--numbered", action="store_true", help="busiest author first")
    sp.add_argument("-e", "--email", action="store_true", help="show email addresses")
    sp.add_argument("rev", nargs="?")

    sp = add("describe", extras.cmd_describe, "name a commit after the nearest tag")
    sp.add_argument("--tags", action="store_true", help="also use lightweight tags")
    sp.add_argument("--always", action="store_true", help="fall back to the abbreviated commit id")
    sp.add_argument("--long", action="store_true", help="always print the long form")
    sp.add_argument("--dirty", action="store_true", help="append -dirty if the work tree has changes")
    sp.add_argument("--abbrev", type=int, default=7, metavar="N")
    sp.add_argument("rev", nargs="?")

    sp = add("grep", extras.cmd_grep, "search tracked files for a pattern")
    sp.add_argument("-n", "--line-number", action="store_true")
    sp.add_argument("-i", "--ignore-case", action="store_true")
    sp.add_argument("-w", "--word", action="store_true", help="match whole words only")
    sp.add_argument("-v", "--invert", action="store_true", help="show lines that do not match")
    sp.add_argument("-F", "--fixed", action="store_true", help="the pattern is plain text, not a regex")
    sp.add_argument("-c", "--count", action="store_true", help="only count matching lines per file")
    sp.add_argument("-l", "--files-with-matches", action="store_true")
    sp.add_argument("--cached", action="store_true", help="search the staged content instead of the work tree")
    sp.add_argument("pattern")
    sp.add_argument("rev", nargs="?", help="a revision to search (default: the work tree)")
    sp.add_argument("paths", nargs="*")

    sp = add("stash", stash.cmd_stash, "shelve uncommitted work (push, list, show, apply, pop, drop, clear)")
    sp.add_argument("action", nargs="?", default="push",
                    choices=["push", "list", "show", "apply", "pop", "drop", "clear"])
    sp.add_argument("stash", nargs="?", help="which stash, e.g. stash@{1} (default: the newest)")
    sp.add_argument("-m", "--message", help="a description for the stash")
    sp.add_argument("-u", "--include-untracked", action="store_true", help="also shelve untracked files")
    sp.add_argument("-p", "--patch", action="store_true", help="with show: print the full diff")
    sp.add_argument("-q", "--quiet", action="store_true")

    sp = add("blame", blame.cmd_blame, "show who last changed each line of a file")
    sp.add_argument("-L", dest="lines", metavar="START,END", help="only these lines, e.g. -L 10,20")
    sp.add_argument("rev", nargs="?", help="revision to blame at (default HEAD)")
    sp.add_argument("path", nargs="?")

    # --- questions about history and refs, and exporting a snapshot -------
    sp = add("merge-base", refcmds.cmd_merge_base, "find where two histories diverged")
    sp.add_argument("--all", action="store_true", help="print every best common ancestor")
    sp.add_argument("--is-ancestor", action="store_true", help="exit 0 if the first commit is an ancestor of the second")
    sp.add_argument("commits", nargs="+", metavar="commit")

    sp = add("rev-list", refcmds.cmd_rev_list, "list commit ids (supports a..b and ^a)")
    sp.add_argument("--count", action="store_true", help="print how many instead of the ids")
    sp.add_argument("-n", "--max-count", type=int)
    sp.add_argument("--reverse", action="store_true")
    sp.add_argument("--merges", action="store_true", help="only merge commits")
    sp.add_argument("--no-merges", action="store_true", help="skip merge commits")
    sp.add_argument("--all", action="store_true", help="start from every ref")
    sp.add_argument("revs", nargs="*", metavar="rev")

    sp = add("show-ref", refcmds.cmd_show_ref, "list refs and the commits they point at")
    sp.add_argument("--heads", action="store_true")
    sp.add_argument("--tags", action="store_true")
    sp.add_argument("--head", action="store_true", help="include HEAD")
    sp.add_argument("--verify", action="store_true", help="the pattern must be an exact ref name")
    sp.add_argument("-d", "--dereference", action="store_true", help="also show what annotated tags point to")
    sp.add_argument("-s", "--hash", nargs="?", type=int, const=0, default=None, metavar="N",
                    help="print only the ids (abbreviated to N digits if given)")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("patterns", nargs="*", metavar="pattern")

    sp = add("symbolic-ref", refcmds.cmd_symbolic_ref, "read or set what HEAD points at")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("--short", action="store_true")
    sp.add_argument("-d", "--delete", action="store_true")
    sp.add_argument("-m", dest="message")
    sp.add_argument("name")
    sp.add_argument("target", nargs="?")

    sp = add("update-ref", refcmds.cmd_update_ref, "move or delete a ref safely")
    sp.add_argument("-d", "--delete", action="store_true")
    sp.add_argument("-m", dest="message", help="reflog message")
    sp.add_argument("ref")
    sp.add_argument("value", nargs="?", help="new value (with -d: the value it must currently have)")
    sp.add_argument("old", nargs="?", help="the value the ref must currently have")

    sp = add("count-objects", refcmds.cmd_count_objects, "count loose objects and their disk use")
    sp.add_argument("-v", "--verbose", action="store_true")

    sp = add("check-ignore", refcmds.cmd_check_ignore, "show which paths .gitignore ignores")
    sp.add_argument("-q", "--quiet", action="store_true")
    sp.add_argument("--stdin", action="store_true")
    sp.add_argument("paths", nargs="*")

    sp = add("version", refcmds.cmd_version, "print the hunt version")

    sp = add("archive", refcmds.cmd_archive, "export a snapshot as .tar, .tar.gz or .zip")
    sp.add_argument("--format", help="tar, tar.gz, tgz or zip (default: from the -o file name, else tar)")
    sp.add_argument("-o", "--output", help="write to this file instead of stdout")
    sp.add_argument("--prefix", help="put everything under this folder, e.g. --prefix=myproj-1.0/")
    sp.add_argument("-l", "--level", type=int, help="compression level 0-9")
    sp.add_argument("treeish", metavar="tree-ish")
    sp.add_argument("paths", nargs="*")

    sp = add("bisect", bisect.cmd_bisect, "find the commit that broke something (binary search)")
    sp.add_argument("action", choices=["start", "good", "bad", "old", "new", "skip", "reset", "run", "log"])
    sp.add_argument("rest", nargs=argparse.REMAINDER, metavar="args",
                    help="start: <bad> [<good>...]  ·  good/bad/skip: [<rev>...]  ·  run: <command...>")

    # --- project toolkit (commands real git does not have) ----------------
    sp = add("guard", guard.cmd_guard, "scan for committed secrets (keys, tokens, passwords)")
    sp.add_argument("--all", action="store_true", help="every tracked file, not just what is staged")
    sp.add_argument("--history", action="store_true", help="every line ever added in any reachable commit")

    sp = add("todo", toolkit.cmd_todo, "list TODO/FIXME/HACK notes left in the code")
    sp.add_argument("--tag", action="append", help="look for this marker instead (repeatable)")
    sp.add_argument("--blame", action="store_true", help="show who wrote each marker and when")
    sp.add_argument("--summary", action="store_true", help="only the counts")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--max", type=int, metavar="N", help="exit 1 if more than N markers (for CI)")
    sp.add_argument("paths", nargs="*")

    sp = add("tree", toolkit.cmd_tree, "show the project as a tree, with change markers")
    sp.add_argument("-L", "--level", type=int, help="descend only this many levels")
    sp.add_argument("--sizes", action="store_true")
    sp.add_argument("--status", action="store_true", help="mark modified (M), added (A), deleted (D), conflicted (U) files")
    sp.add_argument("-a", "--all", action="store_true", help="include untracked files (marked ?)")
    sp.add_argument("path", nargs="?")

    sp = add("changelog", toolkit.cmd_changelog, "write release notes from commit messages")
    sp.add_argument("--from", dest="since_rev", help="start after this revision (default: the latest tag)")
    sp.add_argument("--to", help="end at this revision (default: HEAD)")
    sp.add_argument("--all", action="store_true", help="one section per tag, newest first")
    sp.add_argument("--version", help="heading for the newest section (default: Unreleased)")
    sp.add_argument("--merges", action="store_true", help="include merge commits")
    sp.add_argument("--no-hash", action="store_true", help="leave the commit ids out")
    sp.add_argument("-o", "--output", help="write to this file")

    sp = add("release", toolkit.cmd_release, "choose the next version, write the notes, tag it")
    sp.add_argument("--bump", choices=["auto", "major", "minor", "patch"], default="auto",
                    help="auto: breaking -> major, feat -> minor, otherwise patch")
    sp.add_argument("--version", help="use exactly this version, e.g. 2.0.0")
    sp.add_argument("--prefix", help="tag prefix (default: the one your tags use, else v)")
    sp.add_argument("--changelog", metavar="FILE", help="also add the notes to this file and commit it")
    sp.add_argument("--dry-run", action="store_true", help="show the version and notes, change nothing")
    sp.add_argument("--allow-dirty", action="store_true")
    sp.add_argument("--no-hash", action="store_true")

    sp = add("recap", toolkit.cmd_recap, "what did I do this week (standup summary)")
    sp.add_argument("--since", default="1 week", help="'3 days', 'yesterday', 'last month' or 2026-11-01")
    sp.add_argument("--author", help="name or email to match (default: you)")
    sp.add_argument("--everyone", action="store_true", help="all authors")
    sp.add_argument("--brief", action="store_true", help="leave out per-commit line counts")

    sp = add("hotspots", toolkit.cmd_hotspots, "which files change most, and who knows them")
    sp.add_argument("--top", type=int, default=10)
    sp.add_argument("--since", help="only count history after this date")
    sp.add_argument("--owners", action="store_true", help="name the author of most lines (uses blame)")
    sp.add_argument("paths", nargs="*")

    sp = add("health", health.cmd_health, "checkup: integrity, secrets, large files, clutter, branches, score")
    sp.add_argument("--quick", action="store_true", help="skip the scan of old history for large files")
    sp.add_argument("--json", action="store_true")

    sp = add("undo", undo.cmd_undo, "take back the last operation (commit, merge, reset, pull, rebase ...)")
    sp.add_argument("--list", action="store_true", help="show recent operations instead")
    sp.add_argument("-n", "--limit", type=int, default=10, help="how many operations --list shows")
    sp.add_argument("--dry-run", action="store_true")

    sp = add("stats", insight.cmd_stats, "repository dashboard: authors, file types, activity")
    sp.add_argument("--top", type=int, default=8)

    # --- remote -------------------------------------------------------------
    sp = add("clone", commands.cmd_clone, "clone a repository over smart HTTP")
    sp.add_argument("url")
    sp.add_argument("directory", nargs="?")

    sp = add("adopt", adopt.cmd_adopt, "give this folder its own hunt repository (.hunt) from a remote, without touching your files or any .git")
    sp.add_argument("url", help="where the project lives, e.g. https://github.com/you/project")
    sp.add_argument("directory", nargs="?", help="the project folder (default: here)")
    sp.add_argument("--branch", help="the branch to start from (default: the remote's main branch)")

    sp = add("host", hosting.cmd_host, "your own Git server: list, create or delete the repositories `hunt serve` hosts")
    sp.add_argument("action", choices=["list", "create", "delete"])
    sp.add_argument("name", nargs="?", help="owner/name, for example Isai/demo")
    sp.add_argument("--port", default="8765", help="the port `hunt serve` uses (only for the addresses shown)")
    sp.add_argument("--yes", action="store_true", help="really delete")

    sp = add("ls-remote", commands.cmd_ls_remote, "list refs in a remote repository")
    sp.add_argument("url")

    sp = add("loc", loc.cmd_loc, "count lines of code by language in the committed files")
    sp.add_argument("rev", nargs="?", help="a tag, branch or commit (default HEAD)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = add("selfcheck", selfcheck.cmd_selfcheck,
             "check the 7 'Build your own Git' stages (and a few extras) on this computer")
    sp.add_argument("--offline", action="store_true", help="skip stage 7 (clone needs the internet)")
    sp.add_argument("--no-git", action="store_true", help="do not use real git as a second opinion")
    sp.add_argument("--keep", action="store_true", help="keep the temporary folder and print where it is")
    reviewcmds.register(add)                                     # scan, review, findings, serve ...: same table, same parser
    p.epilog = _grouped_help(helps)
    return p


def _expand_count_shorthand(argv: list[str]) -> list[str]:
    """git lets you write `log -3` instead of `log -n 3`."""
    if "log" not in argv[:3]:
        return argv
    return [part for a in argv for part in (("-n", a[1:]) if a[1:].isdigit() and a[0] == "-" else (a,))]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(_expand_count_shorthand(list(sys.argv[1:] if argv is None else argv)))
    if args.explain:
        trace.enable()
    if getattr(args, "command", None):
        set_action(args.command)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    try:
        return args.func(args) or 0
    except GitError as e:
        sys.stdout.flush()
        print(f"fatal: {e}", file=sys.stderr)
        return 128
    except BrokenPipeError:        # e.g. `hunt log | head`
        try:
            sys.stdout.close()
        except Exception:
            pass
        return 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
