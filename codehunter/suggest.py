"""Offline "extract a helper function" suggestions for duplicated Python blocks (no model needed).

Given the same block of code in two or more places, this works out what differs between the copies and turns
exactly those differences into parameters (anti-unification):

* literals that differ (numbers, strings)              -> parameters
* a variable that is only *read* and differs           -> a parameter
* a local variable that is renamed consistently         -> not a parameter (it is internal to the block)
* a value the block computes and the code afterwards uses -> returned by the helper
* variables of the surrounding function that the block reads -> passed in

Anything it cannot do safely (the copies differ in operators or structure, early ``return`` in the middle of
the block, ``yield``/``await``, ``break`` outside a loop of the block) gives ``None`` and the caller falls back
to a plain "these blocks are duplicates" report or to a model-written suggestion. Every suggestion is
checked: the helper and each rewritten file must compile.
"""

from __future__ import annotations

import ast
import builtins
import io
import keyword
import textwrap
import tokenize

VERSION = 2          # bump when suggestions change, so cached ones are rewritten

_SKIP = {tokenize.COMMENT, tokenize.NL, tokenize.ENDMARKER}
_FSTRING = {getattr(tokenize, n) for n in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END") if hasattr(tokenize, n)}
_LAYOUT = {tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT}


class Occurrence:
    def __init__(self, path: str, source: str, start: int, end: int):
        self.path, self.source, self.start, self.end = path, source, start, end


def _stmt_range(node: ast.stmt) -> tuple[int, int]:
    first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return first, node.end_lineno or node.lineno


def _stmt_lists(tree: ast.AST):
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            lst = getattr(node, field, None)
            if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
                yield node, lst
        for handler in getattr(node, "handlers", []) or []:
            if handler.body:
                yield handler, handler.body


def expand_to_statements(tree: ast.Module, start: int, end: int):
    """Grow [start, end] to whole sibling statements. Returns (start, end, statements, enclosing_scope) or None."""
    best = None
    for owner, lst in _stmt_lists(tree):
        hit = [s for s in lst if _stmt_range(s)[0] <= end and _stmt_range(s)[1] >= start]
        if not hit:
            continue
        lo, hi = _stmt_range(hit[0])[0], _stmt_range(hit[-1])[1]
        if lo <= start and hi >= end and (best is None or hi - lo < best[1] - best[0]):
            best = (lo, hi, hit, owner)
    if best is None:
        return None
    scope = tree
    for node in ast.walk(tree):                              # the innermost function that contains the block
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lo, hi = _stmt_range(node)
            if lo <= best[0] and hi >= best[1]:
                if scope is tree or lo >= _stmt_range(scope)[0]:
                    scope = node
    return best[0], best[1], best[2], scope


def _bound_names(nodes: list[ast.stmt]) -> set[str]:
    out: set[str] = set()
    for stmt in nodes:
        for n in ast.walk(stmt):
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                out.add(n.id)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(n.name)
            elif isinstance(n, ast.arg):
                out.add(n.arg)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                out.update((a.asname or a.name).split(".")[0] for a in n.names)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                out.add(n.name)
    return out


def _module_level_names(tree: ast.Module) -> set[str]:
    out: set[str] = set()
    for stmt in tree.body:
        out |= {stmt.name} if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else _bound_names([stmt])
    return out


class _Flow(ast.NodeVisitor):
    """Walks code in the order Python runs it, noting names that are read before anything assigned them."""

    def __init__(self):
        self.defined: set[str] = set()
        self.free: set[str] = set()

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load):
            if node.id not in self.defined:
                self.free.add(node.id)
        else:
            self.defined.add(node.id)

    def visit_Assign(self, node):
        self.visit(node.value)
        for target in node.targets:
            self.visit(target)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit(node.value)
        self.visit(node.target)

    def visit_AugAssign(self, node):
        if isinstance(node.target, ast.Name):
            if node.target.id not in self.defined:
                self.free.add(node.target.id)
            self.visit(node.value)
        else:
            self.visit(node.target)
            self.visit(node.value)

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        self.visit(node.target)

    def visit_For(self, node):
        self.visit(node.iter)
        self.visit(node.target)
        for stmt in node.body + node.orelse:
            self.visit(stmt)

    visit_AsyncFor = visit_For

    def visit_ExceptHandler(self, node):
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self.defined.add(node.name)
        for stmt in node.body:
            self.visit(stmt)

    def visit_Import(self, node):
        self.defined.update((a.asname or a.name).split(".")[0] for a in node.names)

    visit_ImportFrom = visit_Import

    def _scoped(self, names, visit):
        saved = set(self.defined)
        self.defined |= names
        visit()
        self.defined = saved

    def _comprehension(self, node):
        saved = set(self.defined)
        for gen in node.generators:
            self.visit(gen.iter)
            self.visit(gen.target)
            for cond in gen.ifs:
                self.visit(cond)
        for part in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
            self.visit(part)
        self.defined = saved

    visit_ListComp = visit_SetComp = visit_GeneratorExp = visit_DictComp = _comprehension

    def visit_Lambda(self, node):
        self._scoped({a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)}, lambda: self.visit(node.body))

    def visit_FunctionDef(self, node):
        for d in node.decorator_list:
            self.visit(d)
        self.defined.add(node.name)
        self._scoped({a.arg for a in ast.walk(node.args) if isinstance(a, ast.arg)} | {node.name},
                     lambda: [self.visit(s) for s in node.body])

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        for base in node.bases:
            self.visit(base)
        self.defined.add(node.name)
        self._scoped({node.name}, lambda: [self.visit(s) for s in node.body])


def _free_reads(stmts: list[ast.stmt]) -> set[str]:
    """Names the block reads that something *before* it must have provided."""
    flow = _Flow()
    for stmt in stmts:
        flow.visit(stmt)
    return flow.free


def _unsafe(stmts: list[ast.stmt]) -> bool:
    """Control flow that would change meaning if the block moved into its own function."""
    def walk(node, in_loop):
        if isinstance(node, (ast.Yield, ast.YieldFrom, ast.Await)):
            return True
        if isinstance(node, (ast.Break, ast.Continue)) and not in_loop:
            return True
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            return False                                     # what happens inside a nested definition stays inside it
        loop = in_loop or isinstance(node, (ast.For, ast.While, ast.AsyncFor))
        return any(walk(child, loop) for child in ast.iter_child_nodes(node))
    for i, s in enumerate(stmts):
        if any(isinstance(n, ast.Return) for n in ast.walk(s)) and not (i == len(stmts) - 1 and isinstance(s, ast.Return)):
            if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return True
        if walk(s, False):
            return True
    return False


def _tokens(text: str) -> list[tokenize.TokenInfo] | None:
    try:
        return [t for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type not in _SKIP]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None


def synthesize_helper(occurrences: list[Occurrence]) -> dict | None:
    if len(occurrences) < 2:
        return None
    blocks = []
    for occ in occurrences:
        try:
            tree = ast.parse(occ.source)
        except (SyntaxError, ValueError, RecursionError):
            return None
        grown = expand_to_statements(tree, occ.start, occ.end)
        if grown is None:
            return None
        lo, hi, stmts, scope = grown
        lines = occ.source.split("\n")[lo - 1:hi]
        text = textwrap.dedent("\n".join(lines)) + "\n"
        toks = _tokens(text)
        if toks is None:
            return None
        indent = lines[0][:len(lines[0]) - len(lines[0].lstrip())]
        blocks.append({"occ": occ, "lo": lo, "hi": hi, "stmts": stmts, "scope": scope, "tree": tree, "text": text, "toks": toks, "indent": indent})

    first = blocks[0]
    n = len(first["toks"])
    if any(len(b["toks"]) != n for b in blocks) or any(_unsafe(b["stmts"]) for b in blocks):
        return None

    # a block that is one whole top-level function in every copy is merged into one shared function
    whole_fn = all(len(b["stmts"]) == 1 and isinstance(b["stmts"][0], ast.FunctionDef) and b["stmts"][0] in b["tree"].body for b in blocks)

    # ---- where do the copies differ? every differing position belongs to a "slot"
    slots: dict[tuple, list[int]] = {}
    for i in range(n):
        column = [b["toks"][i] for b in blocks]
        kinds = {t.type for t in column}
        if len(kinds) != 1:
            return None
        kind = column[0].type
        strings = tuple(t.string for t in column)
        if kind in _LAYOUT or len(set(strings)) == 1:
            continue
        if kind in _FSTRING:
            return None
        if kind == tokenize.NAME:
            if whole_fn and i == 1:
                continue                                     # the functions' own names may differ
            if any(keyword.iskeyword(s) for s in strings) or (i > 0 and first["toks"][i - 1].string in (".", "def", "class", "import", "as", "from")):
                return None
        elif kind not in (tokenize.NUMBER, tokenize.STRING):
            return None                                      # an operator or other structure differs: not a parameter
        slots.setdefault(strings, []).append(i)

    # ---- which names does the block bind, and which must the caller provide?
    tree1 = ast.parse(first["text"])
    bound = _bound_names(tree1.body)
    builtin = set(dir(builtins))
    module_names = _module_level_names(first["tree"])
    at_module_level = first["scope"] is first["tree"]
    free = _free_reads(tree1.body) - builtin
    needed = {n for n in free if not (at_module_level or n in module_names)}
    taken = bound | free | module_names | builtin

    params: list[dict] = []                                  # {name, args: one argument per copy}
    replace_by: dict[int, str] = {}
    for strings, positions in sorted(slots.items(), key=lambda kv: kv[1][0]):
        kind = first["toks"][positions[0]].type
        if kind == tokenize.NAME:
            if strings[0] in bound and strings[0] not in free:
                continue                                      # a local variable renamed consistently: internal to the block
            params.append({"name": strings[0], "args": list(strings), "pos": positions[0]})
            continue
        i = positions[0]
        before = first["toks"][i - 2].string if i >= 2 and first["toks"][i - 1].string == "=" and first["toks"][i - 2].type == tokenize.NAME else ""
        name = before or "value"
        if before and before in taken:
            name = before + "_value"
        base, k = name, 2
        while name in taken or any(p["name"] == name for p in params):
            name, k = f"{base}_{k}", k + 1
        params.append({"name": name, "args": list(strings), "pos": positions[0]})
        for pos in positions:
            replace_by[pos] = name
    for name in sorted(needed - {p["name"] for p in params}):      # read by the block, spelled the same in every copy
        where = next(i for i, t in enumerate(first["toks"]) if t.string == name)
        params.append({"name": name, "args": [name] * len(blocks), "pos": where})
    params.sort(key=lambda p: p["pos"])                             # in the order the block first uses them
    seen_names = {p["name"] for p in params}

    # ---- every copy must read and bind the same things as the first one (after mapping the renamed names)
    first_free, first_bound = _free_reads(tree1.body), bound
    for k, b in enumerate(blocks[1:], 1):
        rename = {strings[0]: strings[k] for strings, pos in slots.items() if first["toks"][pos[0]].type == tokenize.NAME}
        if whole_fn:
            rename[first["stmts"][0].name] = b["stmts"][0].name
        tree_k = ast.parse(b["text"])
        if {rename.get(n, n) for n in first_free} != _free_reads(tree_k.body) or {rename.get(n, n) for n in first_bound} != _bound_names(tree_k.body):
            return None

    if whole_fn:
        return _merge_functions(blocks, params, replace_by, needed, module_names | bound)

    # ---- what does the code after the block need from it?
    ends_in_return = isinstance(first["stmts"][-1], ast.Return)
    outputs: list[str] = []
    if not ends_in_return:
        scope = first["scope"]
        after = {nd.id for nd in ast.walk(scope) if isinstance(nd, ast.Name) and isinstance(nd.ctx, ast.Load) and nd.lineno > first["hi"]}
        outputs = sorted(bound & after)
    slot_of = {strings[0]: strings for strings in slots}

    def out_name(name: str, k: int) -> str:
        return slot_of[name][k] if name in slot_of and first["toks"][slots[slot_of[name]][0]].type == tokenize.NAME else name

    # ---- the helper's body: copy 1 with each literal slot replaced by its parameter name
    lines = first["text"].split("\n")
    edits = sorted(((first["toks"][i].start, first["toks"][i].end, name) for i, name in replace_by.items()), reverse=True)
    for (row, col), (_, ecol), name in edits:
        lines[row - 1] = lines[row - 1][:col] + name + lines[row - 1][ecol:]
    body = "\n".join(lines).rstrip("\n")
    if outputs:
        body += "\nreturn " + ", ".join(outputs)
    helper_name = _pick_name(first["stmts"], outputs, taken | seen_names)
    signature = f"{helper_name}({', '.join(p['name'] for p in params)})"
    code = f"def {signature}:\n" + textwrap.indent(body, "    ") + "\n"
    try:
        compile(code, "<helper>", "exec")
    except SyntaxError:
        return None

    calls = []
    for k, b in enumerate(blocks):
        call = f"{helper_name}({', '.join(p['args'][k] for p in params)})"
        if ends_in_return:
            text = f"return {call}"
        elif outputs:
            text = f"{', '.join(out_name(o, k) for o in outputs)} = {call}"
        else:
            text = call
        calls.append({"path": b["occ"].path, "start": b["lo"], "end": b["hi"], "replacement": b["indent"] + text})

    # ---- check: each rewritten file must still compile
    for k, b in enumerate(blocks):
        src = b["occ"].source.split("\n")
        src[b["lo"] - 1:b["hi"]] = [calls[k]["replacement"]]
        try:
            compile("\n".join(src) + "\n" + (code if k == 0 else ""), b["occ"].path, "exec")
        except SyntaxError:
            return None
    placement = ("same file" if len({b["occ"].path for b in blocks}) == 1 else "shared module")
    return {"name": helper_name, "signature": signature, "code": code, "calls": calls, "parameters": [p["name"] for p in params],
            "returns": outputs or (["(the block's own return value)"] if ends_in_return else []), "placement": placement,
            "explanation": (f"The {len(blocks)} copies are the same code" +
                            (f" working on different inputs ({', '.join(p['name'] for p in params)}); those became the helper's parameters."
                             if params else " with nothing to pass in.")),
            "source": "rules", "verified": True}


def _merge_functions(blocks, params, replace_by, needed, taken) -> dict | None:
    """The copies are whole functions: one shared function takes what differs as extra parameters, and each
    original keeps its name and signature but just calls the shared one."""
    fns = [b["stmts"][0] for b in blocks]
    if needed or any(f.decorator_list or f.args.vararg or f.args.kwarg or f.args.kwonlyargs or f.args.posonlyargs for f in fns):
        return None
    if len({len(f.args.args) for f in fns}) != 1:
        return None
    first, toks = blocks[0], blocks[0]["toks"]
    depth, close = 0, None
    for j in range(2, len(toks)):                            # the `)` that closes the parameter list
        if toks[j].type == tokenize.OP and toks[j].string in "([{":
            depth += 1
        elif toks[j].type == tokenize.OP and toks[j].string in ")]}":
            depth -= 1
            if depth == 0:
                close = j
                break
    if close is None:
        return None
    name, k = "shared_" + fns[0].name.lstrip("_"), 2
    base = name
    while name in taken:
        name, k = f"{base}_{k}", k + 1
    extra = ", ".join(p["name"] for p in params)
    edits = [(toks[1].start, toks[1].end, name)]
    edits += [(toks[i].start, toks[i].end, v) for i, v in replace_by.items()]
    if extra:
        edits.append((toks[close].start, toks[close].start, (", " if toks[3].string != ")" else "") + extra))
    lines = first["text"].split("\n")
    for (row, col), (_, ecol), text in sorted(edits, reverse=True):
        lines[row - 1] = lines[row - 1][:col] + text + lines[row - 1][ecol:]
    code = "\n".join(lines).rstrip("\n") + "\n"
    try:
        compile(code, "<helper>", "exec")
    except SyntaxError:
        return None
    calls = []
    for idx, (b, fn) in enumerate(zip(blocks, fns)):
        sig = f"def {fn.name}({ast.unparse(fn.args)})" + (f" -> {ast.unparse(fn.returns)}" if fn.returns else "")
        args = [a.arg for a in fn.args.args] + [p["args"][idx] for p in params]
        calls.append({"path": b["occ"].path, "start": b["lo"], "end": b["hi"], "replacement": f"{sig}:\n    return {name}({', '.join(args)})"})
    for idx, b in enumerate(blocks):
        src = b["occ"].source.split("\n")
        src[b["lo"] - 1:b["hi"]] = calls[idx]["replacement"].split("\n")
        try:
            compile("\n".join(src) + "\n" + (code if idx == 0 else ""), b["occ"].path, "exec")
        except SyntaxError:
            return None
    originals = [fn.name for fn in fns]
    own = [a.arg for a in fns[0].args.args]
    return {"name": name, "signature": f"{name}({', '.join(own + [p['name'] for p in params])})", "code": code, "calls": calls,
            "parameters": own + [p["name"] for p in params], "returns": ["(the function's own return value)"],
            "placement": "same file" if len({b["occ"].path for b in blocks}) == 1 else "shared module",
            "explanation": ((f"{', '.join(originals)} are the same function with different names; " if not params else
                             f"{', '.join(originals)} are the same function except for {', '.join(p['name'] for p in params)}, "
                             "which became extra parameters; ") + "keep one shared function and let each original call it."),
            "source": "rules", "verified": True}


def _pick_name(stmts: list[ast.stmt], outputs: list[str], taken: set[str]) -> str:
    base = "shared_block"
    if outputs:
        base = "compute_" + outputs[0].lstrip("_")
    else:
        for s in stmts:
            for n in ast.walk(s):
                if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute)):
                    callee = n.func.id if isinstance(n.func, ast.Name) else n.func.attr
                    base = "run_" + callee.lstrip("_")
                    break
            else:
                continue
            break
        if isinstance(stmts[-1], ast.Return):
            base = "compute_result"
    name, k = base, 2
    while name in taken:
        name, k = f"{base}_{k}", k + 1
    return name
