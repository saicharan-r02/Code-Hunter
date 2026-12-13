"""Line-based three-way merge (the engine behind ``hunt merge``).

Method: find the lines of the common ancestor that survive *unchanged* in both
branches.  Those "stable" lines anchor the merge; whatever sits between two
anchors is a hunk, and for each hunk:

* only one side changed it -> take that side
* both sides made the identical change -> take it once
* the sides changed it differently -> conflict, emit markers
"""

from __future__ import annotations

import difflib


def _anchors(base: list[str], other: list[str]) -> dict[int, int]:
    """Map base line index -> index of the same line in ``other`` (unchanged lines only)."""
    sm = difflib.SequenceMatcher(None, base, other, autojunk=False)
    mapping: dict[int, int] = {}
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            mapping[block.a + k] = block.b + k
    return mapping


def merge3(base: list[str], ours: list[str], theirs: list[str],
           ours_label: str = "HEAD", theirs_label: str = "theirs") -> tuple[list[str], bool]:
    """Merge two edits of ``base``. Returns (merged lines, had_conflict).

    Lines must keep their trailing newline (see ``diff.split_lines``).
    """
    to_ours, to_theirs = _anchors(base, ours), _anchors(base, theirs)
    stable = [i for i in range(len(base)) if i in to_ours and i in to_theirs]
    # Sentinels so the first/last hunks are handled like any other.
    stops = [(-1, -1, -1)] + [(i, to_ours[i], to_theirs[i]) for i in stable] + \
            [(len(base), len(ours), len(theirs))]

    merged: list[str] = []
    conflict = False
    for (b0, o0, t0), (b1, o1, t1) in zip(stops, stops[1:]):
        base_hunk = base[b0 + 1:b1]
        our_hunk = ours[o0 + 1:o1]
        their_hunk = theirs[t0 + 1:t1]
        if our_hunk == base_hunk:
            merged += their_hunk
        elif their_hunk == base_hunk or our_hunk == their_hunk:
            merged += our_hunk
        else:
            conflict = True
            merged.append(f"<<<<<<< {ours_label}\n")
            merged += _with_newline(our_hunk)
            merged.append("=======\n")
            merged += _with_newline(their_hunk)
            merged.append(f">>>>>>> {theirs_label}\n")
        if b1 < len(base):
            merged.append(base[b1])          # the stable anchor line itself
    return merged, conflict


def _with_newline(lines: list[str]) -> list[str]:
    """A conflict marker must start on its own line even if the hunk's last line lacks '\\n'."""
    if lines and not lines[-1].endswith("\n"):
        return lines[:-1] + [lines[-1] + "\n"]
    return lines
