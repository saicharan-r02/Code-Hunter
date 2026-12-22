"""The reviewing agent: a LangGraph state machine that reviews one file.

    load -> static -> retrieve -+-> judge -> suggest -> finish
                                \\--------------------> finish      (nothing to look at)

* load      read the file's source
* static    unused variables/imports (from the file's cached facts) and dead functions (from the project rollup)
* retrieve  RAG: ask the vector database which code elsewhere in the project looks like this file's code
* judge     the local language model decides which findings are real and which duplicates are worth removing
* suggest   write the reusable helper function that would replace a group of duplicates
* finish    assemble the review

With no language model reachable, ``judge`` and ``suggest`` fall back to rules (``codehunter.suggest``), so the
agent always finishes. Nothing here talks to any server except the local model (see ``llm.py``).
"""

from __future__ import annotations

import ast
import re
from typing import Callable, TypedDict

from . import analysis
from .llm import ask_json, model_label
from .suggest import VERSION as SUGGEST_VERSION, Occurrence, synthesize_helper

EXACT_KINDS = {"unused-import", "unused-variable"}            # facts from the syntax tree: a model may doubt them, not hide them
JUDGE_SYSTEM = (
    "You are CodeHunter, a careful code reviewer running entirely on the user's own machine. A static analyser "
    "found the candidate problems listed below. For each one decide whether it is a real problem or a false alarm. "
    "Typical false alarms: the name is used dynamically (getattr, string lookup, registries, decorators), it is part "
    "of a public API or __all__, a framework or test runner calls it, it implements an interface, or it is a "
    "deliberate placeholder. Be conservative: only say real=false when you can give a concrete reason. Reply with JSON only.")
DUPLICATE_SYSTEM = (
    "You are CodeHunter, a careful code reviewer running entirely on the user's own machine. Below are groups of "
    "similar code found in a project. For each group say whether it is worth replacing by one shared helper function "
    "(worth=true), or whether the similarity is incidental, trivial boilerplate, or the copies must stay separate "
    "(worth=false). Reply with JSON only.")
NAME_SYSTEM = (
    "You name helper functions. Given Python code, reply with JSON only: "
    '{"name": "a_clear_snake_case_name", "docstring": "one short sentence"}.')
HELPER_SYSTEM = (
    "You are CodeHunter. These copies of similar code could be replaced by one helper function. Reply with JSON only: "
    '{"name": "snake_case_name", "code": "the complete helper function", "explanation": "how each copy would call it"}. '
    "Turn what differs between the copies into parameters.")

MAX_CANDIDATES = 12
SNIPPET_LINES = 24


class ReviewState(TypedDict, total=False):
    repo: str
    path: str
    blob: str
    source: str
    facts: dict
    project: dict
    static: list
    neighbours: list
    findings: list
    duplicates: list
    similar: list
    notes: list
    result: dict


def _snippet(source: str, start: int, end: int, context: int = 0, limit: int = SNIPPET_LINES) -> str:
    lines = source.split("\n")
    lo, hi = max(start - 1 - context, 0), min(end + context, len(lines))
    chunk = lines[lo:hi][:limit]
    return "\n".join(f"{lo + i + 1:4d} | {line}" for i, line in enumerate(chunk))


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start <= b_end and b_start <= a_end


class ReviewAgent:
    def __init__(self, store, embedder, llm=None, read_source: Callable[[str], str] | None = None,
                 similarity: float = 0.0, neighbours_k: int = 3):
        self.store, self.embedder, self.llm = store, embedder, llm
        self.read_source = read_source or (lambda path: "")
        self.similarity = similarity or getattr(embedder, "default_similarity", 0.9)
        self.k = neighbours_k
        self.mode = model_label(llm)
        self.graph = self._build()

    # ------------------------------------------------------------------ graph
    def _build(self):
        from langgraph.graph import END, START, StateGraph
        g = StateGraph(ReviewState)
        for name, fn in (("load", self.n_load), ("static", self.n_static), ("retrieve", self.n_retrieve),
                         ("judge", self.n_judge), ("suggest", self.n_suggest), ("finish", self.n_finish)):
            g.add_node(name, fn)
        g.add_edge(START, "load")
        g.add_edge("load", "static")
        g.add_edge("static", "retrieve")
        g.add_conditional_edges("retrieve", self.route, {"judge": "judge", "finish": "finish"})
        g.add_edge("judge", "suggest")
        g.add_edge("suggest", "finish")
        g.add_edge("finish", END)
        return g.compile()

    def review_file(self, repo: str, path: str, blob: str, project: dict, source: str | None = None) -> dict:
        """``project`` is this file's slice of the project rollup: {"dead": [...], "clones": [...]}."""
        state: ReviewState = {"repo": repo, "path": path, "blob": blob, "project": project, "notes": []}
        if source is not None:
            state["source"] = source
        return self.graph.invoke(state)["result"]

    # ------------------------------------------------------------------ nodes
    def n_load(self, state: ReviewState):
        source = state.get("source")
        if source is None:
            source = self.read_source(state["path"])
        facts = self.store.get_facts(state["blob"]) or {}
        return {"source": source, "facts": facts}

    def n_static(self, state: ReviewState):
        findings = analysis.file_findings(state["path"], state["facts"]) if state["facts"] else []
        findings += state["project"].get("dead", [])
        findings.sort(key=lambda f: (f["line"], f["kind"], f["name"]))
        return {"static": findings}

    def n_retrieve(self, state: ReviewState):
        """Semantic neighbours that the exact-copy detector did not already report."""
        found = self.store.neighbours(state["repo"], state["path"], k=self.k, min_sim=self.similarity)
        covered = [(o["path"], o["start"], o["end"]) for c in state["project"].get("clones", []) for o in c["occurrences"]]
        fresh, seen = [], set()
        for n in sorted(found, key=lambda n: -n["similarity"]):
            c, o = n["chunk"], n["other"]
            if any(p == state["path"] and _overlap(c["start"], c["end"], s, e) for p, s, e in covered) and \
               any(p == o["path"] and _overlap(o["start"], o["end"], s, e) for p, s, e in covered):
                continue                                       # the token-level detector already found this pair
            key = (c["start"], c["end"], o["path"], o["start"])
            if key in seen or (o["path"], o["start"], c["start"]) in seen:
                continue
            seen.add(key)
            fresh.append(n)
        return {"neighbours": fresh[:MAX_CANDIDATES]}

    def route(self, state: ReviewState) -> str:
        busy = state["static"] or state["project"].get("clones") or state["neighbours"]
        return "judge" if busy else "finish"

    def n_judge(self, state: ReviewState):
        notes = list(state["notes"])
        findings = self._judge_findings(state, notes)
        duplicates = self._judge_duplicates(state, notes)
        similar = self._judge_similar(state, notes)
        return {"findings": findings, "duplicates": duplicates, "similar": similar, "notes": notes}

    def n_suggest(self, state: ReviewState):
        notes = list(state["notes"])
        duplicates = []
        for dup in state["duplicates"]:
            if dup["verdict"] != "dismissed":
                dup = {**dup, "suggestion": self._suggestion(dup, state["path"], state["source"], notes)}
            duplicates.append(dup)
        return {"duplicates": duplicates, "notes": notes}

    def n_finish(self, state: ReviewState):
        findings, duplicates, similar = state.get("findings", []), state.get("duplicates", []), state.get("similar", [])
        tally = lambda items, verdict: sum(1 for i in items if i["verdict"] == verdict)       # noqa: E731
        everything = findings + duplicates + similar
        result = {"path": state["path"], "blob": state["blob"], "mode": self.mode, "findings": findings,
                  "duplicates": duplicates, "similar": similar, "notes": state["notes"],
                  "counts": {"confirmed": tally(everything, "confirmed"), "unverified": tally(everything, "unverified"),
                             "dismissed": tally(everything, "dismissed"), "findings": len(findings),
                             "duplicates": len(duplicates), "similar": len(similar)}}
        return {"result": result}

    # ------------------------------------------------------------------ judging findings
    def _judge_findings(self, state, notes):
        out = []
        for f in state["static"]:
            if f["confidence"] == "high":
                verdict, reason = "confirmed", "reported by the static analyser with high confidence"
            else:
                verdict, reason = "unverified", ("no language model was available to double-check this; "
                                                 "it may be used dynamically" if self.llm is None else "")
            out.append({**f, "verdict": verdict, "reason": reason})
        if self.llm is None or not out:
            return out
        batch = out[:MAX_CANDIDATES]
        listing = "\n\n".join(f"id {i}: {f['kind']} `{f['name']}` (analyser confidence: {f['confidence']}) - {f['message']}\n"
                              f"{_snippet(state['source'], f['line'], f['end_line'], context=2, limit=14)}"
                              for i, f in enumerate(batch))
        reply, error = ask_json(self.llm, JUDGE_SYSTEM,
                                f"File: {state['path']}\n\nCandidates:\n{listing}\n\n"
                                'Reply as {"verdicts": [{"id": <number>, "real": true or false, "reason": "<at most 20 words>"}]}')
        if reply is None:
            notes.append(f"model could not judge findings ({error}); showing the analyser's verdicts")
            return out
        for v in reply.get("verdicts", []) if isinstance(reply.get("verdicts"), list) else []:
            try:
                idx = int(v["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= idx < len(batch) and isinstance(v.get("real"), bool):
                reason = str(v.get("reason", ""))[:240]
                if v["real"]:
                    verdict = "confirmed"
                elif out[idx]["kind"] in EXACT_KINDS and out[idx]["confidence"] == "high":
                    # An unused import or variable is a fact read from the syntax tree. A small model that says "false alarm"
                    # (it did, for all three, in a real run) may doubt it, but it may not make it disappear.
                    verdict = "unverified"
                    reason = ("the model doubts this, but the analyser is certain: " + reason).rstrip(": ")[:240]
                else:
                    verdict = "dismissed"
                out[idx]["verdict"], out[idx]["reason"] = verdict, reason
        return out

    # ------------------------------------------------------------------ judging duplicates
    def _judge_duplicates(self, state, notes):
        dups = []
        for clone in state["project"].get("clones", []):
            lines = clone["lines"]
            verdict = "confirmed"                              # the copies are a fact; whether to merge them is the model's call
            reason = "the same logic appears %d times (%d lines)" % (len(clone["occurrences"]), lines)
            dups.append({"id": clone["id"], "kind": "exact", "lines": lines, "tokens": clone["tokens"],
                         "occurrences": clone["occurrences"], "message": clone["message"], "verdict": verdict,
                         "reason": reason, "suggestion": None})
        if self.llm is not None and dups:
            self._ask_worth(state, dups[:MAX_CANDIDATES], notes, lambda d: [(o["path"], o["start"], o["end"]) for o in d["occurrences"][:3]])
        return dups

    def _judge_similar(self, state, notes):
        sims = []
        for n in state["neighbours"]:
            sims.append({"id": f"s{n['chunk']['start']}-{n['other']['path']}:{n['other']['start']}", "kind": "semantic",
                         "chunk": n["chunk"], "other": n["other"], "similarity": n["similarity"], "verdict": "unverified",
                         "reason": ("found by embedding similarity only; no language model was available to confirm"
                                    if self.llm is None else "")})
        if self.llm is not None and sims:
            self._ask_worth(state, sims, notes, lambda s: [(state["path"], s["chunk"]["start"], s["chunk"]["end"]),
                                                          (s["other"]["path"], s["other"]["start"], s["other"]["end"])])
        return sims

    def _ask_worth(self, state, items, notes, places):
        listing = []
        for i, item in enumerate(items):
            parts = []
            for path, start, end in places(item):
                src = state["source"] if path == state["path"] else self.read_source(path)
                parts.append(f"--- {path}:{start}-{end}\n{_snippet(src, start, end)}")
            listing.append(f"group {i}:\n" + "\n".join(parts))
        reply, error = ask_json(self.llm, DUPLICATE_SYSTEM, "\n\n".join(listing) +
                                '\n\nReply as {"verdicts": [{"id": <group number>, "worth": true or false, "reason": "<at most 20 words>"}]}')
        if reply is None:
            notes.append(f"model could not judge duplicates ({error}); keeping the rule-based verdicts")
            return
        for v in reply.get("verdicts", []) if isinstance(reply.get("verdicts"), list) else []:
            try:
                idx = int(v["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= idx < len(items) and isinstance(v.get("worth"), bool):
                items[idx]["verdict"] = "confirmed" if v["worth"] else "dismissed"
                items[idx]["reason"] = str(v.get("reason", ""))[:240]

    # ------------------------------------------------------------------ the helper function
    def _suggestion(self, dup, path, source, notes):
        key = f"{dup['id']}:{self.mode}:v{SUGGEST_VERSION}"
        cached = self.store.get_suggestion(key)
        if cached is not None:
            return cached or None
        occs, readable = [], True
        for o in dup["occurrences"]:
            src = source if o["path"] == path else self.read_source(o["path"])
            if not src or not o["path"].endswith(".py"):
                readable = False
                break
            occs.append(Occurrence(o["path"], src, o["start"], o["end"]))
        result = synthesize_helper(occs) if readable else None
        if result is not None and self.llm is not None:
            result = self._rename(result, notes)
        if result is None and self.llm is not None:
            result = self._llm_helper(dup, path, source, notes)
        self.store.put_suggestion(key, result or {})
        return result

    def _rename(self, result, notes):
        reply, error = ask_json(self.llm, NAME_SYSTEM, result["code"])
        name = (reply or {}).get("name")
        if not isinstance(name, str) or not name.isidentifier() or name == result["name"] or len(name) > 60:
            return result
        pattern = re.compile(rf"\b{re.escape(result['name'])}\b")
        taken = {p for p in result["parameters"]}
        if name in taken:
            return result
        renamed = {**result, "name": name, "signature": pattern.sub(name, result["signature"]),
                   "code": pattern.sub(name, result["code"]),
                   "calls": [{**c, "replacement": pattern.sub(name, c["replacement"])} for c in result["calls"]]}
        doc = (reply or {}).get("docstring")
        if isinstance(doc, str) and doc.strip():
            renamed["explanation"] = f"{result['explanation']} {doc.strip()}"
        renamed["source"] = f"rules+{self.mode}"
        return renamed

    def _llm_helper(self, dup, path, source, notes):
        parts = []
        for o in dup["occurrences"][:3]:
            src = source if o["path"] == path else self.read_source(o["path"])
            parts.append(f"--- {o['path']}:{o['start']}-{o['end']}\n{_snippet(src, o['start'], o['end'])}")
        reply, error = ask_json(self.llm, HELPER_SYSTEM, "\n".join(parts))
        if not reply or not isinstance(reply.get("code"), str) or not isinstance(reply.get("name"), str):
            notes.append(f"model could not write a helper ({error or 'unusable reply'})")
            return None
        if path.endswith(".py"):
            try:
                ast.parse(reply["code"])
            except SyntaxError:
                notes.append("the model's helper function did not parse, so it was discarded")
                return None
        return {"name": reply["name"], "signature": reply["name"], "code": reply["code"], "calls": [],
                "parameters": [], "returns": [], "placement": "shared module",
                "explanation": str(reply.get("explanation", ""))[:600], "source": self.mode, "verified": False}


def summarize(reviews: list[dict]) -> dict:
    """Totals across a run's file reviews (what the dashboard header shows). Each finding is counted once, and
    a duplicate group once even though every file that contains a copy lists it."""
    total = {"confirmed": 0, "unverified": 0, "dismissed": 0}
    kinds: dict[str, int] = {}
    seen: set = set()
    for r in reviews:
        for f in r.get("findings", []):
            key = ("finding", r["path"], f["kind"], f["line"], f["name"])
            if key in seen:
                continue
            seen.add(key)
            total[f["verdict"]] += 1
            if f["verdict"] != "dismissed":
                kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
        for d in r.get("duplicates", []):
            if ("dup", d["id"]) in seen:
                continue
            seen.add(("dup", d["id"]))
            total[d["verdict"]] += 1
            if d["verdict"] != "dismissed":
                kinds["duplicate"] = kinds.get("duplicate", 0) + 1
        for s in r.get("similar", []):
            key = ("sim", *sorted([(r["path"], s["chunk"]["start"]), (s["other"]["path"], s["other"]["start"])]))
            if key in seen:
                continue
            seen.add(key)
            total[s["verdict"]] += 1
            if s["verdict"] != "dismissed":
                kinds["similar"] = kinds.get("similar", 0) + 1
    return {"files": len(reviews), "by_kind": kinds, **total}
