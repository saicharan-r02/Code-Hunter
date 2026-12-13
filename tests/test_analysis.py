"""CodeHunter's analysis engine: every expectation below is worked out by hand from the fixture text."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from codehunter import analysis as an  # noqa: E402


def facts(path, text):
    return an.analyze(path, text.encode())


def findings(path, text):
    return [(f["kind"], f["name"], f["line"]) for f in an.file_findings(path, facts(path, text))]


class FileEncodings(unittest.TestCase):
    """Files written on Windows: a byte-order mark (Notepad, PowerShell 5 `Set-Content -Encoding utf8`) and CRLF line endings."""
    TEXT = "import os\n\n\ndef total(rows):\n    unused = 0\n    return sum(rows)\n"

    def seen(self, data):
        result = an.analyze_project({"m.py": data})
        return result, sorted((f["kind"], f["name"], f["line"]) for f in result["findings"])

    def test_the_plain_file_has_three_findings(self):
        self.assertEqual(self.seen(self.TEXT.encode())[1], [("dead-function", "total", 4), ("unused-import", "os", 1), ("unused-variable", "unused", 5)])

    def test_a_utf8_byte_order_mark_does_not_hide_the_findings(self):
        result, found = self.seen(b"\xef\xbb\xbf" + self.TEXT.encode())
        self.assertEqual(result["parse_errors"], {})
        self.assertEqual(found, self.seen(self.TEXT.encode())[1])

    def test_windows_line_endings_give_the_same_answer(self):
        self.assertEqual(self.seen(self.TEXT.replace("\n", "\r\n").encode())[1], self.seen(self.TEXT.encode())[1])

    def test_duplicates_are_found_across_files_with_different_line_endings_and_marks(self):
        block = "".join(f"        total += row.price * {n}\n" for n in range(1, 8))
        lf = f"def f(rows):\n    total = 0\n    for row in rows:\n{block}    return total\n"
        crlf_bom = b"\xef\xbb\xbf" + lf.replace("\n", "\r\n").encode()
        result = an.analyze_project({"a.py": lf.encode(), "b.py": crlf_bom})
        self.assertEqual({o["path"] for c in result["clones"] for o in c["occurrences"]}, {"a.py", "b.py"})
        self.assertEqual(result["parse_errors"], {})


class UnusedVariables(unittest.TestCase):
    def test_flags_only_variables_that_are_never_read(self):
        text = (
            "def f(x):\n"             # 1
            "    unused = 1\n"        # 2  <- flagged
            "    used = 2\n"          # 3
            "    _ignored = 3\n"      # 4  underscore: on purpose
            "    a, b = x, x\n"       # 5  tuple unpacking is a common idiom
            "    count = 0\n"         # 6
            "    count += 1\n"        # 7  `+=` reads it
            "    for i in range(3):\n"  # 8  loop variables are not flagged
            "        pass\n"          # 9
            "    return used\n"       # 10
        )
        self.assertEqual(findings("m.py", text), [("unused-variable", "unused", 2)])

    def test_closure_reads_and_dynamic_access_count_as_use(self):
        text = (
            "def outer():\n"          # 1
            "    seen = 1\n"          # 2  read by the inner function
            "    def inner():\n"      # 3
            "        return seen\n"   # 4
            "    return inner\n"      # 5
            "def dynamic():\n"        # 6
            "    hidden = 1\n"        # 7  locals() may read anything
            "    return locals()\n"   # 8
            "def declared():\n"       # 9
            "    global counter\n"    # 10
            "    counter = 1\n"       # 11
        )
        self.assertEqual(findings("m.py", text), [])

    def test_except_and_with_names(self):
        text = (
            "def f(path):\n"                # 1
            "    try:\n"                    # 2
            "        pass\n"                # 3
            "    except ValueError as err:\n"  # 4  flagged
            "        pass\n"                # 5
            "    with open(path) as fh:\n"  # 6  flagged
            "        pass\n"                # 7
        )
        self.assertEqual(findings("m.py", text), [("unused-variable", "err", 4), ("unused-variable", "fh", 6)])

    def test_module_level_and_noqa_are_left_alone(self):
        text = "VALUE = 1\n\ndef f():\n    keep = 1  # noqa\n    drop = 2\n"
        self.assertEqual(findings("m.py", text), [("unused-variable", "drop", 5)])

    def test_scope_names_are_reported_with_the_function(self):
        text = "class A:\n    def m(self):\n        t = 1\n"
        (f,) = an.file_findings("m.py", facts("m.py", text))
        self.assertIn("A.m()", f["message"])


class UnusedImports(unittest.TestCase):
    def test_used_unused_alias_and_forward_references(self):
        text = (
            "import os\n"                        # 1  used below as os.path
            "import sys\n"                       # 2  unused
            "import numpy as np\n"               # 3  unused (alias)
            "from typing import Optional, List\n"  # 4  Optional used in a string annotation, List unused
            "import a.b.c\n"                     # 5  binds `a`; unused
            "from __future__ import annotations\n"
            "def f(x: 'Optional[int]'):\n"
            "    return os.path.join('a', 'b')\n"
        )
        self.assertEqual(findings("m.py", text), [("unused-import", "sys", 2), ("unused-import", "np", 3),
                                                  ("unused-import", "List", 4), ("unused-import", "a", 5)])

    def test_init_files_and_all_and_noqa(self):
        self.assertEqual(findings("pkg/__init__.py", "from .core import thing\n"), [])
        self.assertEqual(findings("m.py", "from .core import thing\n__all__ = ['thing']\n"), [])
        self.assertEqual(findings("m.py", "import os  # noqa\n"), [])

    def test_syntax_errors_do_not_crash(self):
        f = facts("bad.py", "def broken(:\n    pass\n")
        self.assertIn("SyntaxError", f["parse_error"])
        self.assertEqual(an.file_findings("bad.py", f), [])


class DeadFunctions(unittest.TestCase):
    def project(self, **files):
        return {p.replace("__", "/").replace("_py", ".py"): facts(p.replace("__", "/").replace("_py", ".py"), t)
                for p, t in files.items()}

    def names(self, files, **kw):
        return sorted((d["name"], d["confidence"]) for d in an.dead_functions(files, **kw))

    def test_called_imported_referenced_and_exported_functions_are_alive(self):
        files = {
            "lib.py": facts("lib.py", "def called(): pass\ndef imported(): pass\ndef by_attr(): pass\n"
                                      "def by_string(): pass\ndef exported(): pass\ndef dead(): pass\ndef _private(): pass\n"
                                      "__all__ = ['exported']\n"),
            "app.py": facts("app.py", "from lib import imported\nimport lib\ncalls = {'x': 'by_string'}\n"
                                      "def run():\n    lib.called()\n    lib.by_attr()\n    imported()\n"),
        }
        self.assertEqual(self.names(files), [("_private", "high"), ("dead", "medium"), ("run", "medium")])

    def test_recursion_alone_is_not_a_use(self):
        files = {"m.py": facts("m.py", "def fact(n):\n    return 1 if n < 2 else n * fact(n - 1)\n")}
        self.assertEqual(self.names(files), [("fact", "medium")])

    def test_usage_in_another_file_beats_recursion(self):
        files = {"m.py": facts("m.py", "def fact(n):\n    return 1 if n < 2 else n * fact(n - 1)\n"),
                 "n.py": facts("n.py", "import m\nprint(m.fact(3))\n")}
        self.assertEqual(self.names(files), [])

    def test_special_names_never_flagged(self):
        text = "class A:\n    def __init__(self): pass\n    def __repr__(self): return ''\ndef main(): pass\n"
        self.assertEqual(self.names({"m.py": facts("m.py", text)}), [])

    def test_tests_are_entry_points(self):
        text = "class TestA:\n    def test_x(self): pass\n    def helper(self): pass\ndef test_y(): pass\n"
        # test_x / test_y are run by the test runner; an unused helper in a test file is genuinely dead
        self.assertEqual(self.names({"tests/test_a.py": facts("tests/test_a.py", text)}), [("TestA.helper", "medium")])

    def test_decorated_and_overriding_code_is_low_confidence_and_hidden_by_default(self):
        text = ("@app.route('/')\ndef index(): pass\n"
                "class Handler(Base):\n    def handle(self): pass\n"
                "class Plain:\n    def _cache(self): pass\n    def build(self): pass\n"
                "class Util:\n    @staticmethod\n    def make(): pass\n")
        files = {"m.py": facts("m.py", text)}
        self.assertEqual(self.names(files), [("Plain._cache", "high"), ("Plain.build", "medium"), ("Util.make", "medium")])
        self.assertEqual(self.names(files, include_low=True),
                         [("Handler.handle", "low"), ("Plain._cache", "high"), ("Plain.build", "medium"),
                          ("Util.make", "medium"), ("index", "low")])

    def test_config_files_are_references_so_entry_points_survive(self):
        files = {"cli.py": facts("cli.py", "def run(): pass\ndef other(): pass\n"),
                 "pyproject.toml": facts("pyproject.toml", '[project.scripts]\ntool = "pkg.cli:run"\n')}
        self.assertEqual(self.names(files), [("other", "medium")])

    def test_prose_in_docstrings_does_not_hide_dead_code(self):
        files = {"m.py": facts("m.py", '"""Calls process to do things."""\ndef process(): pass\n')}
        self.assertEqual(self.names(files), [("process", "medium")])

    def test_functions_a_test_framework_calls_are_not_dead(self):
        hooks = "\n".join(f"def {n}(): pass" for n in ("setUpModule", "tearDownModule", "load_tests", "setup_module", "teardown_function"))
        self.assertEqual(self.names({"t.py": facts("t.py", hooks + "\ndef really_dead(): pass\n")}), [("really_dead", "medium")])

    def test_line_numbers_and_message(self):
        (d,) = an.dead_functions({"m.py": facts("m.py", "x = 1\n\ndef lonely():\n    return 1\n")})
        self.assertEqual((d["line"], d["end_line"], d["path"]), (3, 4, "m.py"))
        self.assertIn("never called", d["message"])


BLOCK = (
    "def {name}(items, limit):\n"
    "    result = []\n"
    "    for item in items:\n"
    "        if item.value > limit:\n"
    "            result.append(item.value * 2)\n"
    "        else:\n"
    "            result.append(item.value + 1)\n"
    "    total = sum(result)\n"
    "    return total, len(result)\n"
)                                               # 9 significant lines


class Clones(unittest.TestCase):
    def clones(self, files, **kw):
        return an.find_clones({p: an.analyze(p, t.encode()) for p, t in files.items()}, **kw)

    def test_renamed_copies_in_three_files_form_one_group(self):
        a = "import os\n\nX = 1\n\n" + BLOCK.format(name="alpha")                                     # block on lines 5-13
        b = "# header\n" + BLOCK.format(name="beta").replace("result", "out").replace("item", "it")    # lines 2-10
        c = "\n\n\n" + BLOCK.format(name="gamma").replace("limit", "cap") + "\nY = 2\n"                # lines 4-12
        (group,) = self.clones({"a.py": a, "b.py": b, "c.py": c})
        self.assertEqual([(o["path"], o["start"], o["end"]) for o in group["occurrences"]],
                         [("a.py", 5, 13), ("b.py", 2, 10), ("c.py", 4, 12)])
        self.assertEqual(group["lines"], 9)

    def test_a_short_shared_snippet_is_not_a_duplicate(self):
        short = "def f(a):\n    x = a + 1\n    y = x * 2\n    return y\n"
        self.assertEqual(self.clones({"a.py": short, "b.py": short}), [])

    def test_different_code_is_not_matched(self):
        other = ("def g(rows):\n    out = {}\n    for r in rows:\n        out[r.id] = r\n    while out:\n"
                 "        out.popitem()\n    return None\n")
        self.assertEqual(self.clones({"a.py": BLOCK.format(name="a"), "b.py": other}), [])

    def test_a_block_repeated_inside_one_file(self):
        text = BLOCK.format(name="one") + "\nZ = 0\n\n" + BLOCK.format(name="two")                 # lines 1-9 and 13-21
        (group,) = self.clones({"a.py": text})
        self.assertEqual([(o["start"], o["end"]) for o in group["occurrences"]], [(1, 9), (13, 21)])

    def test_javascript_copies_are_found_too(self):
        js = ("function {n}(rows, max) {{\n  const out = [];\n  for (const row of rows) {{\n"
              "    if (row.size > max) {{\n      out.push(row.size * 2);\n    }} else {{\n      out.push(row.size + 1);\n"
              "    }}\n  }}\n  return out.length;\n}}\n")
        (group,) = self.clones({"a.js": "// a\n" + js.format(n="one"), "b.ts": js.format(n="two")})
        self.assertEqual({o["path"] for o in group["occurrences"]}, {"a.js", "b.ts"})

    def test_comments_docstrings_and_imports_are_ignored(self):
        doc_a = '"""Long docstring\nover\nseveral\nlines\nthat\ndiffer in A\n"""\n'
        doc_b = '"""Another docstring\n"""\n'
        a = "import os\nimport sys\n" + doc_a + BLOCK.format(name="a")
        b = "from x import y\n" + doc_b + "# comment\n" + BLOCK.format(name="b")
        (group,) = self.clones({"a.py": a, "b.py": b})
        self.assertEqual(group["lines"], 9)

    def test_bigger_groups_come_first(self):
        small = ("def s(v):\n    a = v + 1\n    b = a * 2\n    c = b - 3\n    d = c / 4\n    e = d ** 5\n"
                 "    f = e % 6\n    return f\n")
        files = {"a.py": BLOCK.format(name="a") + "A = 1\n" + small, "b.py": BLOCK.format(name="b") + "B = [1]\n" + small,
                 "c.py": BLOCK.format(name="c")}
        groups = self.clones(files)
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(groups[0]["occurrences"]), 3)                                          # 9 lines x 3 copies first

    def test_ids_change_when_a_file_changes(self):
        files = {"a.py": BLOCK.format(name="a"), "b.py": BLOCK.format(name="b")}
        (g,) = self.clones(files)
        same = an.clone_id(g, {"a.py": "blob1", "b.py": "blob2"})
        self.assertEqual(same, an.clone_id(g, {"a.py": "blob1", "b.py": "blob2"}))
        self.assertNotEqual(same, an.clone_id(g, {"a.py": "blob1", "b.py": "blob3"}))


class WholeProject(unittest.TestCase):
    def test_quick_scan_combines_everything(self):
        files = {"a.py": ("import os\n" + BLOCK.format(name="alpha")).encode(),
                 "b.py": BLOCK.format(name="beta").encode(), "notes.txt": b"ignored"}
        report = an.analyze_project(files)
        kinds = sorted({f["kind"] for f in report["findings"]})
        self.assertEqual(report["files"], 2)
        self.assertEqual(kinds, ["dead-function", "unused-import"])
        self.assertEqual(len(report["clones"]), 1)

    def test_binary_and_huge_files_are_skipped(self):
        self.assertIsNone(an.analyze("a.py", b"\0\1\2"))
        self.assertIsNone(an.analyze("a.py", b"x = 1\n" * 200_000))
        self.assertIsNone(an.analyze("README.md", b"# hi"))


if __name__ == "__main__":
    unittest.main()


class CloneEdges(unittest.TestCase):
    """A copy should not end on the next function's `def` line or start on an `else:`."""

    def test_clone_does_not_run_into_the_next_function_header(self):
        a = ("def first(items, vat):\n    amount = 0\n    for item in items:\n        amount += item.price * item.qty\n"
             "    if amount > 100:\n        amount -= 10\n    return amount * (1 + vat)\n\n\ndef show(x):\n    return str(x)\n")
        b = a.replace("first", "other").replace("show(x)", "render(y)").replace("str(x)", "repr(y) + '!'")
        found = an.find_clones({p: an.analyze(p, s.encode()) for p, s in {"a.py": a, "b.py": b}.items()})
        self.assertEqual(len(found), 1)
        ends = {o["path"]: (o["start"], o["end"]) for o in found[0]["occurrences"]}
        self.assertEqual(ends["a.py"], (1, 7))                 # the whole function, but not `def show(x):` on line 10
        self.assertEqual(ends["b.py"], (1, 7))
