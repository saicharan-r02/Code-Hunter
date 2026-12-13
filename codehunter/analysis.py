"""Static analysis: unused variables, unused imports, dead functions and duplicated blocks.

Standard library only. The work is split in two so that a push only costs what changed:

1. ``analyze(path, data)`` reads ONE file and returns small JSON "facts" about it (what it defines, which
   names it uses, which local variables are never read, a fingerprint of every significant line). The facts
   depend only on the file's bytes, so they are cached by git blob id and never recomputed for an unchanged file.
2. ``dead_functions(...)`` and ``find_clones(...)`` combine the facts of ALL files into project-wide findings.
   They never parse anything, so re-running them after a one-file change takes milliseconds.

The rules favour precision over recall (a reviewer that cries wolf gets ignored): anything that could be
reached dynamically, by a framework, or from outside the project is reported with a lower confidence.
Silence a line with ``# noqa`` or ``# codehunter: ignore``.
"""

from __future__ import annotations

import ast
import hashlib
import io
import keyword
import re
import tokenize
from collections import defaultdict

FACTS_VERSION = 4
MAX_FILE_BYTES = 400_000

CODE_EXTS = {".py", ".js", ".jsx", ".mjs", ".ts", ".tsx", ".java", ".kt", ".go", ".rs", ".c", ".h", ".cpp",
             ".cc", ".hpp", ".cs", ".rb", ".php", ".swift", ".sh", ".scala", ".lua", ".dart"}
CONFIG_EXTS = {".toml", ".cfg", ".ini", ".yml", ".yaml", ".json"}

_IGNORE = re.compile(r"#\s*noqa\b|#\s*codehunter:\s*ignore|//\s*codehunter:\s*ignore|//\s*noqa\b", re.I)
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DOTTED = re.compile(r"[\w.:/\-]+")
# decorators that only change how a function is called, not who calls it
_TRANSPARENT = {"staticmethod", "classmethod", "property", "cached_property", "lru_cache", "cache", "wraps",
                "overload", "abstractmethod", "final", "override", "contextmanager", "asynccontextmanager"}
_OTHER_KEYWORDS = {"function", "var", "let", "const", "class", "interface", "public", "private", "protected",
                   "static", "void", "int", "string", "bool", "boolean", "new", "this", "null", "nil", "undefined",
                   "func", "fn", "def", "end", "then", "elif", "elsif", "fi", "done", "do", "switch", "case",
                   "default", "break", "continue", "return", "if", "else", "for", "while", "try", "catch",
                   "finally", "throw", "throws", "import", "export", "from", "package", "namespace", "using"}
_GENERIC_TOKEN = re.compile(r"""[A-Za-z_]\w*|\d[\w.]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`[^`]*`|==|!=|<=|>=|&&|\|\||=>|->|::|\S""")


def language_of(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1].lower()
    dot = name.rfind(".")
    ext = name[dot:] if dot > 0 else ""
    if ext == ".py":
        return "python"
    if ext in CODE_EXTS:
        return "code"
    if ext in CONFIG_EXTS:
        return "config"
    return None


def _h(text: str) -> int:
    return int.from_bytes(hashlib.blake2b(text.encode(), digest_size=6).digest(), "big")


def _is_test_path(path: str) -> bool:
    parts = path.lower().split("/")
    name = parts[-1]
    return (any(p in ("tests", "test", "__tests__", "spec") for p in parts[:-1])
            or name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts")))


# ---------------------------------------------------------------- one Python file

OPENS_BLOCK, CONTINUES_BLOCK = 1, 2


def _edge_flags(toks: list[str]) -> int:
    """Lines a duplicated block should not start or end on: one that opens a block whose body is not included
    (``def f():``, ``if x {``) and one that continues a block opened earlier (``else:``, ``}``)."""
    flags = 0
    if toks[-1] in (":", "{") or toks[0] == "@":
        flags |= OPENS_BLOCK
    if toks[0] in ("elif", "else", "except", "finally", "}", ")", "]"):
        flags |= CONTINUES_BLOCK
    return flags


def _py_lines(source: str, tree: ast.AST | None) -> tuple[list[list[int]], set[int]]:
    """Significant lines as [lineno, hash, ntokens, flags]; identifiers/numbers/strings are normalised so a copy
    with renamed variables still matches. Imports and docstrings are left out. Also returns lines marked to ignore."""
    skip: set[int] = set()
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                skip.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                skip.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    rows: dict[int, list[str]] = defaultdict(list)
    ignored: set[int] = set()
    fstart, fend = getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_END", -1)
    skipped = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
    depth = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            kind, text, (row, _), _, _ = tok
            if kind == tokenize.COMMENT:
                if _IGNORE.search(text):
                    ignored.add(row)
                continue
            if kind == fstart:
                depth += 1
                if depth == 1:
                    rows[row].append("STR")
                continue
            if kind == fend:
                depth -= 1
                continue
            if depth or kind in skipped:
                continue
            if kind == tokenize.NAME:
                rows[row].append(text if keyword.iskeyword(text) else "ID")
            elif kind == tokenize.NUMBER:
                rows[row].append("NUM")
            elif kind == tokenize.STRING:
                rows[row].append("STR")
            else:
                rows[row].append(text)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    lines = []
    for row in sorted(rows):
        toks = rows[row]
        if row in skip or all(t in ")]},:" for t in toks):
            continue
        lines.append([row, _h(" ".join(toks)), len(toks), _edge_flags(toks)])
    return lines, ignored


def _decorator_name(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else "?"


class _Collector(ast.NodeVisitor):
    """Walks a module once and gathers definitions, references and unused locals."""

    def __init__(self, ignored: set[int]):
        self.ignored = ignored
        self.defs: list[dict] = []
        self.refs: dict[str, list[int]] = defaultdict(list)
        self.unused_vars: list[dict] = []
        self.exports: list[str] = []
        self.imports: list[tuple[str, int, str]] = []          # (bound name, line, statement text)
        self.class_stack: list[tuple[str, int]] = []           # (name, number of bases)
        self.func_depth = 0

    # -- references ------------------------------------------------------
    def _ref(self, name: str, line: int) -> None:
        lst = self.refs[name]
        if len(lst) < 60:
            lst.append(line)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Load, ast.Del)):
            self._ref(node.id, node.lineno)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self._ref(node.attr, node.lineno)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        # identifier-like strings count as uses: "pkg.mod:func", dispatch tables, __all__. Prose never does.
        if isinstance(node.value, str) and len(node.value) <= 80 and _DOTTED.fullmatch(node.value):
            for part in re.split(r"[.:/\-]+", node.value):
                if part.isidentifier():
                    self._ref(part, node.lineno)

    def visit_alias_names(self, node: ast.Import | ast.ImportFrom) -> None:
        text = ast.unparse(node)
        for alias in node.names:
            if alias.name == "*":
                continue
            bound = alias.asname or alias.name.split(".")[0]
            self.imports.append((bound, node.lineno, text))
            if isinstance(node, ast.ImportFrom):
                self._ref(alias.name, node.lineno)             # `from x import helper` is a use of `helper`

    def visit_Import(self, node: ast.Import) -> None:
        self.visit_alias_names(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module != "__future__":
            self.visit_alias_names(node)

    # -- definitions -----------------------------------------------------
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if self.func_depth == 0:
            self.defs.append({"name": node.name, "qual": ".".join([c for c, _ in self.class_stack] + [node.name]),
                              "kind": "class", "line": node.lineno, "end": node.end_lineno or node.lineno,
                              "decorators": [_decorator_name(d) for d in node.decorator_list], "bases": len(node.bases)})
        for deco in node.decorator_list:
            self.visit(deco)
        for base in node.bases + [k.value for k in node.keywords]:
            self.visit(base)
        self.class_stack.append((node.name, len(node.bases) + len(node.keywords)))
        for stmt in node.body:
            self.visit(stmt)
        self.class_stack.pop()

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        in_class = bool(self.class_stack) and self.func_depth == 0
        if self.func_depth == 0:
            qual = ".".join([c for c, _ in self.class_stack] + [node.name])
            self.defs.append({"name": node.name, "qual": qual, "kind": "method" if in_class else "function",
                              "line": node.lineno, "end": node.end_lineno or node.lineno,
                              "decorators": [_decorator_name(d) for d in node.decorator_list],
                              "bases": self.class_stack[-1][1] if in_class else 0})
            self.unused_vars.extend(_unused_locals(node, qual, self.ignored))
        for deco in node.decorator_list:
            self.visit(deco)
        self.visit(node.args)
        for stmt in node.body:
            self.visit_inner(stmt)

    def visit_inner(self, stmt: ast.AST) -> None:
        self.func_depth += 1
        self.visit(stmt)
        self.func_depth -= 1

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_Assign(self, node: ast.Assign) -> None:
        if self.func_depth == 0 and not self.class_stack:
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    self.exports = [e.value for e in ast.walk(node.value)
                                    if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        self.generic_visit(node)


_DYNAMIC = {"locals", "vars", "eval", "exec"}


def _own_nodes(fn: ast.AST):
    """Nodes that belong to this function's own scope (not nested functions, classes or comprehensions)."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp,
                             ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _unused_locals(fn: ast.FunctionDef | ast.AsyncFunctionDef, qual: str, ignored: set[int]) -> list[dict]:
    stores: dict[str, int] = {}
    declared: set[str] = set()
    for node in _own_nodes(fn):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared.update(node.names)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    stores.setdefault(t.id, t.lineno)
        elif isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
            stores.setdefault(node.target.id, node.target.lineno)
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            stores.setdefault(node.target.id, node.target.lineno)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.optional_vars, ast.Name):
                    stores.setdefault(item.optional_vars.id, item.optional_vars.lineno)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            stores.setdefault(node.name, node.lineno)
    if not stores:
        return []
    loads: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, (ast.Load, ast.Del)):
                loads.add(node.id)
            if node.id in _DYNAMIC:
                return []                                       # locals()/eval(): anything may be read
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            loads.add(node.target.id)                           # `x += 1` reads x
    return [{"scope": qual, "name": name, "line": line}
            for name, line in sorted(stores.items(), key=lambda kv: kv[1])
            if name not in loads and name not in declared and not name.startswith("_") and line not in ignored]


def _analyze_python(path: str, source: str) -> dict:
    facts: dict = {"v": FACTS_VERSION, "lang": "python", "parse_error": None, "defs": [], "refs": {},
                   "unused_vars": [], "unused_imports": [], "exports": [], "lines": [],
                   "is_test": _is_test_path(path), "is_init": path.endswith("__init__.py")}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError) as e:
        facts["parse_error"] = f"{type(e).__name__}: {e}"
        facts["lines"], _ = _py_lines(source, None)
        return facts
    lines, ignored = _py_lines(source, tree)
    col = _Collector(ignored)
    col.visit(tree)
    names_loaded = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Load, ast.Del))}
    in_strings = set()                                           # forward references: def f(x: "Optional[Foo]")
    for node in ast.walk(tree):
        notes = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            notes = [a.annotation for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                     + [x for x in (node.args.vararg, node.args.kwarg) if x] if a.annotation] + [node.returns or ast.Pass()]
        elif isinstance(node, ast.AnnAssign):
            notes = [node.annotation]
        for note in notes:
            for sub in ast.walk(note):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and len(sub.value) < 100:
                    in_strings.update(_IDENT.findall(sub.value))
    seen = set()
    if not facts["is_init"]:
        for name, line, text in col.imports:
            if name in names_loaded or name in in_strings or name in col.exports or line in ignored or (name, line) in seen:
                continue
            seen.add((name, line))
            facts["unused_imports"].append({"name": name, "line": line, "stmt": text})
    facts.update(defs=col.defs, refs={k: v for k, v in col.refs.items()}, unused_vars=col.unused_vars,
                 exports=col.exports, lines=lines)
    return facts


# ---------------------------------------------------------------- other languages and config files

def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"(?m)(?<![:\"'])(//|#(?!\w)).*$", "", text)


def _analyze_code(path: str, source: str) -> dict:
    lines = []
    ignored = {i for i, line in enumerate(source.split("\n"), 1) if _IGNORE.search(line)}
    for no, line in enumerate(_strip_comments(source).split("\n"), 1):
        if no in ignored:
            continue
        toks = []
        for t in _GENERIC_TOKEN.findall(line):
            if t[0].isalpha() or t[0] == "_":
                toks.append(t if t in _OTHER_KEYWORDS else "ID")
            elif t[0].isdigit():
                toks.append("NUM")
            elif t[0] in "\"'`":
                toks.append("STR")
            else:
                toks.append(t)
        if not toks or all(t in "{}[]();,:" for t in toks) or toks[0] in ("import", "package", "using", "namespace"):
            continue
        lines.append([no, _h(" ".join(toks)), len(toks), _edge_flags(toks)])
    return {"v": FACTS_VERSION, "lang": "code", "parse_error": None, "defs": [], "refs": {}, "unused_vars": [],
            "unused_imports": [], "exports": [], "lines": lines, "is_test": _is_test_path(path), "is_init": False}


def _analyze_config(path: str, source: str) -> dict:
    refs: dict[str, list[int]] = {}
    for name in set(_IDENT.findall(source)):
        refs[name] = [1]                                         # entry points: `hunt = "codehunter.main:main"`
    return {"v": FACTS_VERSION, "lang": "config", "parse_error": None, "defs": [], "refs": refs, "unused_vars": [],
            "unused_imports": [], "exports": [], "lines": [], "is_test": False, "is_init": False}


def decode_source(data: bytes) -> str:
    """File bytes as text. A UTF-8 byte-order mark (Notepad and Windows PowerShell write one) is dropped: Python's parser
    rejects it inside a string, and it would otherwise hide every finding in the file."""
    return data.decode("utf-8-sig", "replace")


def analyze(path: str, data: bytes) -> dict | None:
    """Facts for one file, or None if it is not a text source file we look at."""
    lang = language_of(path)
    if lang is None or len(data) > MAX_FILE_BYTES or b"\0" in data[:8000]:
        return None
    text = decode_source(data)
    if lang == "python":
        return _analyze_python(path, text)
    if lang == "code":
        return _analyze_code(path, text)
    return _analyze_config(path, text)


# ---------------------------------------------------------------- project-wide findings

def file_findings(path: str, facts: dict) -> list[dict]:
    """Findings that depend on this file alone: unused local variables and unused imports."""
    out = []
    for v in facts.get("unused_vars", []):
        out.append({"kind": "unused-variable", "path": path, "line": v["line"], "end_line": v["line"],
                    "name": v["name"], "confidence": "high",
                    "message": f"`{v['name']}` is assigned in `{v['scope']}()` but never used"})
    for i in facts.get("unused_imports", []):
        out.append({"kind": "unused-import", "path": path, "line": i["line"], "end_line": i["line"],
                    "name": i["name"], "confidence": "high", "message": f"`{i['name']}` is imported but never used"})
    return out


# Called by a framework, never by the project's own code: unittest and pytest hooks, plus the usual program entry point.
_ENTRY_NAMES = frozenset({"main", "setUp", "tearDown", "setUpClass", "tearDownClass", "setUpModule", "tearDownModule", "load_tests",
                          "asyncSetUp", "asyncTearDown", "setup_module", "teardown_module", "setup_class", "teardown_class",
                          "setup_method", "teardown_method", "setup_function", "teardown_function"})


def _skip_dead(d: dict, is_test: bool) -> bool:
    """Things that are entered from outside the code: dunders, entry points, test hooks, classes."""
    name = d["name"]
    if d["kind"] == "class" or (name.startswith("__") and name.endswith("__")):
        return True
    if name in _ENTRY_NAMES:
        return True
    return is_test and (name.startswith(("test", "Test", "_")))


def dead_functions(files: dict[str, dict], include_low: bool = False) -> list[dict]:
    """Functions and methods that no file in the project calls, imports, mentions or exports."""
    refs: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for path, facts in files.items():
        for name, lines in facts.get("refs", {}).items():
            refs[name].extend((path, ln) for ln in lines)
    out = []
    for path, facts in sorted(files.items()):
        if facts.get("lang") != "python":
            continue
        for d in facts["defs"]:
            if _skip_dead(d, facts["is_test"]):
                continue
            outside = [1 for p, ln in refs.get(d["name"], ()) if p != path or not (d["line"] <= ln <= d["end"])]
            if outside or d["name"] in facts.get("exports", ()):
                continue
            unknown = [x for x in d["decorators"] if x not in _TRANSPARENT]
            if unknown:
                confidence, why = "low", f"decorated with @{unknown[0]}, which may register it somewhere"
            elif d["kind"] == "method" and d["bases"]:
                confidence, why = "low", "it may override or implement a method of a base class"
            elif d["name"].startswith("_"):
                confidence, why = "high", "it is private"
            else:
                confidence, why = "medium", "it is public, so ignore this if outside code uses it"
            if confidence == "low" and not include_low:
                continue
            out.append({"kind": "dead-function", "path": path, "line": d["line"], "end_line": d["end"],
                        "name": d["qual"], "confidence": confidence,
                        "message": f"`{d['qual']}` is never called, imported or referenced anywhere in the project ({why})"})
    return out


class _DSU:
    def __init__(self):
        self.parent: dict = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def find_clones(files: dict[str, dict], min_lines: int = 6, min_tokens: int = 30, max_bucket: int = 12) -> list[dict]:
    """Blocks of at least ``min_lines`` significant lines that appear more than once (renamed variables and
    changed literals do not matter). Returns one entry per group of copies, biggest first."""
    seqs = {p: f["lines"] for p, f in files.items() if len(f.get("lines", ())) >= min_lines}
    buckets: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for path in sorted(seqs):
        seq = seqs[path]
        hs, prefix = [x[1] for x in seq], [0]
        for x in seq:
            prefix.append(prefix[-1] + x[2])
        for i in range(len(seq) - min_lines + 1):
            if prefix[i + min_lines] - prefix[i] >= min_tokens:
                buckets[hash(tuple(hs[i:i + min_lines]))].append((path, i))
    diagonals: dict[tuple[str, str, int], list[int]] = defaultdict(list)
    for occ in buckets.values():
        if len(occ) < 2:
            continue
        occ = occ[:max_bucket]
        for x in range(len(occ)):
            for y in range(x + 1, len(occ)):
                (pa, ia), (pb, ib) = occ[x], occ[y]
                if pa == pb and abs(ia - ib) < min_lines:
                    continue
                diagonals[(pa, pb, ib - ia)].append(ia)
    dsu, nodes = _DSU(), set()
    for (pa, pb, delta), starts in diagonals.items():
        starts.sort()
        run = [starts[0]]
        for s in starts[1:] + [None]:
            if s is not None and s == run[-1] + 1:
                run.append(s)
                continue
            a0, a1 = run[0], run[-1] + min_lines - 1
            seq = seqs[pa]
            while a1 - a0 + 1 >= min_lines and seq[a1][3] & OPENS_BLOCK:        # do not end on `def f():`
                a1 -= 1
            while a1 - a0 + 1 >= min_lines and seq[a0][3] & CONTINUES_BLOCK:    # or start on `else:` / `}`
                a0 += 1
            b0, b1 = a0 + delta, a1 + delta
            if a1 - a0 + 1 >= min_lines and not (pa == pb and a1 >= b0):                      # a block overlapping its own copy is a repeating pattern
                na, nb = (pa, a0, a1), (pb, b0, b1)
                nodes.update((na, nb))
                dsu.union(na, nb)
            run = [s] if s is not None else []
    by_file: dict[str, list[tuple]] = defaultdict(list)
    for node in sorted(nodes):
        by_file[node[0]].append(node)
    for ns in by_file.values():                                  # two blocks sharing most lines are one block
        for i, a in enumerate(ns):
            for b in ns[i + 1:]:
                overlap = min(a[2], b[2]) - max(a[1], b[1]) + 1
                if overlap > 0 and overlap * 2 >= min(a[2] - a[1] + 1, b[2] - b[1] + 1):
                    dsu.union(a, b)
    classes: dict = defaultdict(list)
    for node in nodes:
        classes[dsu.find(node)].append(node)
    out = []
    for members in classes.values():
        occurrences = []                                         # overlapping ranges in one file are one block
        for path in sorted({m[0] for m in members}):
            ranges = sorted((s, e) for p, s, e in members if p == path)
            cur_s, cur_e = ranges[0]
            for s, e in ranges[1:]:
                if s <= cur_e:
                    cur_e = max(cur_e, e)
                else:
                    occurrences.append((path, cur_s, cur_e))
                    cur_s, cur_e = s, e
            occurrences.append((path, cur_s, cur_e))
        if len(occurrences) < 2:
            continue
        occurrences.sort()
        size = min(e - s + 1 for _, s, e in occurrences)
        first = seqs[occurrences[0][0]]
        out.append({"kind": "duplicate", "lines": size,
                    "tokens": sum(x[2] for x in first[occurrences[0][1]:occurrences[0][2] + 1]),
                    "occurrences": [{"path": p, "start": seqs[p][s][0], "end": seqs[p][e][0]} for p, s, e in occurrences],
                    "message": f"{len(occurrences)} copies of a block of about {size} lines"})
    out.sort(key=lambda c: (-c["lines"] * len(c["occurrences"]), c["occurrences"][0]["path"], c["occurrences"][0]["start"]))
    return out


def clone_id(clone: dict, blobs: dict[str, str] | None = None) -> str:
    """Stable id of a duplicate group: changes when any participating file (by blob id) or its range changes."""
    parts = [f"{(blobs or {}).get(o['path'], o['path'])}:{o['start']}:{o['end']}" for o in clone["occurrences"]]
    return hashlib.sha1("\n".join(sorted(parts)).encode()).hexdigest()[:16]


def analyze_project(files: dict[str, bytes], include_low: bool = False, min_lines: int = 6) -> dict:
    """Everything at once, for a quick scan without any database: {path: bytes} -> findings."""
    facts = {p: f for p, d in files.items() if (f := analyze(p, d)) is not None}
    findings: list[dict] = []
    for p in sorted(facts):
        findings.extend(file_findings(p, facts[p]))
    findings.extend(dead_functions(facts, include_low))
    clones = find_clones(facts, min_lines=min_lines)
    return {"files": len(facts), "findings": findings, "clones": clones,
            "parse_errors": {p: f["parse_error"] for p, f in facts.items() if f.get("parse_error")}}
