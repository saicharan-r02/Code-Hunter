import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from codehunter.suggest import Occurrence, expand_to_statements, synthesize_helper   # noqa: E402
import ast                                                                            # noqa: E402


def rewrite(result, sources):
    out = {}
    for i, call in enumerate(result["calls"]):
        lines = sources[call["path"]].split("\n")
        lines[call["start"] - 1:call["end"]] = [call["replacement"]]
        out[call["path"]] = "\n".join(lines)
    first = result["calls"][0]["path"]
    out[first] += "\n\n" + result["code"]
    return out


def run_module(source, extra=None):
    ns = dict(extra or {})
    exec(compile(source, "<m>", "exec"), ns)
    return ns


class Row:
    def __init__(self, ok, amount):
        self.ok, self.amount = ok, amount


ROWS = [Row(True, 5), Row(False, 100), Row(True, 7)]

A = '''def report_a(rows):
    header = "Sales"
    total = 0
    for row in rows:
        if row.ok:
            total += row.amount * 2
    print(header, total)
    return total
'''
B = A.replace("report_a", "report_b").replace("rows", "items").replace("* 2", "* 3")


class Synthesis(unittest.TestCase):
    def test_differences_become_parameters_and_behaviour_is_kept(self):
        got = synthesize_helper([Occurrence("a.py", A, 3, 6), Occurrence("b.py", B, 3, 6)])
        self.assertIsNotNone(got)
        self.assertEqual(got["parameters"], ["rows", "value"])
        self.assertEqual(got["returns"], ["total"])
        new = rewrite(got, {"a.py": A, "b.py": B})
        old_ns = {**run_module(A), **run_module(B)}
        new_ns = {**run_module(new["a.py"]), **run_module(new["b.py"], {got["name"]: run_module(new["a.py"])[got["name"]]})}
        self.assertEqual(new_ns["report_a"](ROWS), old_ns["report_a"](ROWS))
        self.assertEqual(new_ns["report_b"](ROWS), old_ns["report_b"](ROWS))
        self.assertEqual(new_ns["report_a"](ROWS), 24)
        self.assertEqual(new_ns["report_b"](ROWS), 36)

    def test_block_starting_mid_statement_is_grown_to_whole_statements(self):
        tree = ast.parse(A)
        lo, hi, stmts, scope = expand_to_statements(tree, 4, 5)           # the loop header and the `if` line only
        self.assertEqual((lo, hi), (4, 6))                                # ... so the whole loop is taken
        self.assertEqual(scope.name, "report_a")
        self.assertEqual(expand_to_statements(tree, 5, 5)[:2], (5, 6))    # a lone `if` line grows to the whole `if`

    def check_functions(self, a, b, names, argument):
        got = synthesize_helper([Occurrence("a.py", a, 1, len(a.rstrip().split("\n"))), Occurrence("b.py", b, 1, len(b.rstrip().split("\n")))])
        self.assertIsNotNone(got)
        new = rewrite(got, {"a.py": a, "b.py": b})
        first = run_module(new["a.py"])
        second = run_module(new["b.py"], {got["name"]: first[got["name"]]})
        self.assertEqual(first[names[0]](argument), run_module(a)[names[0]](argument))
        self.assertEqual(second[names[1]](argument), run_module(b)[names[1]](argument))
        return got

    def test_fstrings_reading_the_blocks_own_variables_keep_them_inside_the_helper(self):
        a = ('def bill(cart):\n    lines = []\n    total = 0\n    for item, cost in sorted(cart.items()):\n        total += cost\n'
             '        lines.append(f"{item} = {cost}")\n    lines.append(f"Total: {total}")\n    return "|".join(lines)\n')
        b = a.replace("def bill", "def daily").replace("total", "sold").replace("Total: ", "Sold today: ")
        got = self.check_functions(a, b, ("bill", "daily"), {"chai": 20, "bun": 15})
        self.assertEqual(got["parameters"], ["cart", "label"])

    def test_fstrings_that_differ_only_in_a_renamed_local_need_no_parameter(self):
        a = 'def f(xs):\n    total = 0\n    for x in xs:\n        total += x\n    return f"{total}"\n'
        b = a.replace("def f", "def g").replace("total", "sold")
        self.assertEqual(self.check_functions(a, b, ("f", "g"), [1, 2, 3])["parameters"], ["xs"])

    def test_fstrings_that_read_different_things_are_refused(self):
        a = 'def f(xs):\n    low = min(xs)\n    high = max(xs)\n    return f"{low}" + str(high)\n'
        b = a.replace("def f", "def g").replace('f"{low}"', 'f"{high}"')
        self.assertIsNone(synthesize_helper([Occurrence("a.py", a, 1, 4), Occurrence("b.py", b, 1, 4)]))

    def test_a_variable_read_only_inside_an_fstring_is_still_passed_in(self):
        a = 'def f(who):\n    out = []\n    for n in range(2):\n        out.append(f"{who}{n}")\n    return out\n'
        got = synthesize_helper([Occurrence("a.py", a, 3, 4), Occurrence("b.py", a.replace("def f", "def g"), 3, 4)])
        self.assertIsNotNone(got)
        self.assertIn("who", got["parameters"])

    def test_an_operator_difference_is_not_a_parameter(self):
        b = B.replace("+=", "-=")
        self.assertIsNone(synthesize_helper([Occurrence("a.py", A, 3, 6), Occurrence("b.py", b, 3, 6)]))

    def test_different_structure_is_refused(self):
        b = B.replace("        if row.ok:\n            total += row.amount * 3", "        total += row.amount * 3")
        self.assertIsNone(synthesize_helper([Occurrence("a.py", A, 3, 6), Occurrence("b.py", b, 3, 6)]))

    def test_early_return_in_the_middle_is_refused(self):
        a = "def f(xs):\n    out = 0\n    for x in xs:\n        if x < 0:\n            return -1\n        out += x * 2\n    return out\n"
        b = a.replace("def f", "def g").replace("* 2", "* 5")
        self.assertIsNone(synthesize_helper([Occurrence("a.py", a, 2, 6), Occurrence("b.py", b, 2, 6)]))

    def test_consistently_renamed_local_is_not_a_parameter_but_output_follows_each_copys_name(self):
        a = ("def f(xs):\n    acc = []\n    for x in xs:\n        acc.append(x * 2)\n    acc.sort()\n    return len(acc) + acc[0]\n")
        b = a.replace("def f", "def g").replace("acc", "bucket")
        got = synthesize_helper([Occurrence("a.py", a, 2, 5), Occurrence("b.py", b, 2, 5)])
        self.assertIsNotNone(got)
        self.assertEqual(got["parameters"], ["xs"])
        self.assertEqual([c["replacement"].strip() for c in got["calls"]],
                         [f"acc = {got['name']}(xs)", f"bucket = {got['name']}(xs)"])
        new = rewrite(got, {"a.py": a, "b.py": b})
        helper = run_module(new["a.py"])[got["name"]]
        self.assertEqual(run_module(new["a.py"])["f"]([3, 1, 2]), 3 + 2)
        self.assertEqual(run_module(new["b.py"], {got["name"]: helper})["g"]([3, 1, 2]), 3 + 2)

    def test_names_from_the_enclosing_function_are_passed_but_module_level_names_are_not(self):
        a = ("LIMIT = 10\n\ndef f(xs, scale):\n    out = []\n    for x in xs:\n        if x > LIMIT:\n            out.append(x * scale)\n    return out\n")
        b = a.replace("def f", "def g").replace("append(x * scale)", "append(x * scale + 1)")
        # the copies differ in structure here (extra `+ 1`), so make them differ only in a literal instead
        b = a.replace("def f", "def g").replace("x > LIMIT", "x > LIMIT + 0").replace(" + 0", "")
        got = synthesize_helper([Occurrence("a.py", a, 4, 7), Occurrence("b.py", b, 4, 7)])
        self.assertIsNotNone(got)
        self.assertEqual(got["parameters"], ["xs", "scale"])
        self.assertNotIn("LIMIT", got["parameters"])

    def test_read_before_write_variable_is_passed_in_and_given_back(self):
        a = "def f(xs):\n    total = 100\n    count = 0\n    for x in xs:\n        count += 1\n        count += x * 2\n    return total + count\n"
        # `count` is created in the block, so it is local; `total` is only read afterwards
        b = a.replace("def f", "def g").replace("* 2", "* 4")
        got = synthesize_helper([Occurrence("a.py", a, 4, 6), Occurrence("b.py", b, 4, 6)])
        self.assertIsNotNone(got)
        self.assertIn("xs", got["parameters"])
        self.assertIn("count", got["code"])

    def test_string_literal_param_named_after_what_it_is_assigned_to(self):
        a = ("def f(db):\n    limit = 10\n    rows = db.fetch('users', limit)\n    names = [r.name for r in rows]\n    return sorted(names)\n")
        b = a.replace("def f", "def g").replace("limit = 10", "limit = 20").replace("'users'", "'admins'")
        got = synthesize_helper([Occurrence("a.py", a, 2, 5), Occurrence("b.py", b, 2, 5)])
        self.assertIsNotNone(got)
        self.assertEqual(got["parameters"], ["limit_value", "db", "value"])

    def test_identical_copies_need_no_parameters(self):
        a = "def f():\n    print('start')\n    log = open('x.log', 'a')\n    log.write('hi')\n    log.close()\n"
        b = a.replace("def f", "def g")
        got = synthesize_helper([Occurrence("a.py", a, 2, 5), Occurrence("b.py", b, 2, 5)])
        self.assertIsNotNone(got)
        self.assertEqual(got["parameters"], [])
        self.assertEqual(got["calls"][0]["replacement"].strip(), f"{got['name']}()")

    def test_two_whole_functions_become_one_shared_function_and_two_thin_wrappers(self):
        fa = ("LIMIT = 10\n\n\ndef price_a(lines, tax):\n    subtotal = 0\n    for line in lines:\n        subtotal += line * 2\n"
              "    if subtotal > LIMIT:\n        subtotal -= 10\n    return subtotal * (1 + tax)\n")
        fb = fa.replace("price_a", "price_b").replace("lines", "rows").replace("line", "row").replace("* 2", "* 3").replace("tax", "vat")
        got = synthesize_helper([Occurrence("a.py", fa, 4, 10), Occurrence("b.py", fb, 4, 10)])
        self.assertIsNotNone(got)
        self.assertTrue(got["code"].startswith("def shared_price_a(lines, tax, value):"))
        self.assertEqual([c["replacement"].split("\n")[0] for c in got["calls"]], ["def price_a(lines, tax):", "def price_b(rows, vat):"])
        new = rewrite(got, {"a.py": fa, "b.py": fb})
        ns_a = run_module(new["a.py"])
        ns_b = run_module(new["b.py"], {got["name"]: ns_a[got["name"]], "LIMIT": 10})
        old_a, old_b = run_module(fa), run_module(fb)
        for data in ([1, 2, 3], [50, 60], []):
            self.assertEqual(ns_a["price_a"](data, 0.5), old_a["price_a"](data, 0.5))
            self.assertEqual(ns_b["price_b"](data, 0.5), old_b["price_b"](data, 0.5))

    def test_whole_functions_with_different_argument_counts_are_refused(self):
        fa = "def f(a, b):\n    x = a + b\n    y = x * 2\n    z = y - 1\n    return z\n"
        fb = "def g(a):\n    x = a + a\n    y = x * 2\n    z = y - 1\n    return z\n"
        self.assertIsNone(synthesize_helper([Occurrence("a.py", fa, 1, 5), Occurrence("b.py", fb, 1, 5)]))

    def test_copies_that_read_different_things_are_not_equivalent_and_are_refused(self):
        # same tokens, but the second copy never initialises the accumulator it adds to (it expects one from outside)
        a = "def f(xs):\n    acc = 0\n    for x in xs:\n        acc += x * 2\n    return acc\n"
        b = "def g(xs):\n    acc = 0\n    for x in xs:\n        tot += x * 2\n    return acc\n"
        self.assertIsNone(synthesize_helper([Occurrence("a.py", a, 2, 4), Occurrence("b.py", b, 2, 4)]))

    def test_unparsable_or_non_python_input_is_declined(self):
        self.assertIsNone(synthesize_helper([Occurrence("a.py", "def (:\n", 1, 2), Occurrence("b.py", "x = 1\n", 1, 1)]))
        self.assertIsNone(synthesize_helper([Occurrence("a.py", A, 3, 6)]))


if __name__ == "__main__":
    unittest.main()
