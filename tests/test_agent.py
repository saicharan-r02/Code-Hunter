import os
import sys
import unittest
from typing import Any

from helpers import ROOT, GitTestCase

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from langchain_core.language_models.chat_models import SimpleChatModel   # noqa: E402

from codehunter.repo import Repository                                         # noqa: E402
from codehunter import agent as agent_mod                               # noqa: E402
from codehunter import indexer                                          # noqa: E402
from codehunter.agent import ReviewAgent, summarize                     # noqa: E402
from codehunter.settings import RemoteModelRefused, Settings, ensure_local_url   # noqa: E402
from codehunter.embeddings import HashingEmbedder, make_embedder        # noqa: E402
from codehunter.llm import extract_json, make_chat_model                # noqa: E402
from codehunter.rollup import project_rollup, slice_for                 # noqa: E402
from codehunter.store import Store                                      # noqa: E402

REPORT = '''import os
import json


def totals(rows, tax):
    unused_total = 0
    subtotal = 0
    for row in rows:
        subtotal += row.price * row.qty
    if subtotal > 100:
        subtotal -= 10
    return subtotal * (1 + tax)


def _never_called(x):
    return x + 1
'''
INVOICE = '''import json


def invoice_total(items, vat):
    amount = 0
    for item in items:
        amount += item.price * item.qty
    if amount > 100:
        amount -= 10
    return amount * (1 + vat)


def show(invoice):
    return json.dumps(invoice)


print(show(invoice_total([], 0.2)))
'''
CLEAN = "def hello():\n    return 'hi'\n\n\nprint(hello())\n"


class FakeModel(SimpleChatModel):
    handlers: Any = None
    seen: Any = None
    model: str = "fake-coder"

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _call(self, messages, stop=None, run_manager=None, **kwargs):
        system, user = messages[0].content, messages[-1].content
        self.seen.append((system, user))
        for marker, answer in self.handlers.items():
            if marker in system:
                if isinstance(answer, Exception):
                    raise answer
                return answer(user) if callable(answer) else answer
        return "{}"


def fake(**handlers):
    keyed = {"static analyser": handlers.get("judge", '{"verdicts": []}'),          # words that only one system prompt contains
             "groups of similar code": handlers.get("dup", '{"verdicts": []}'),
             "name helper functions": handlers.get("name", "{}"),
             "could be replaced by one helper": handlers.get("helper", "{}")}
    return FakeModel(handlers=keyed, seen=[])


class AgentBase(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        for rel, text in {"report.py": REPORT, "invoice.py": INVOICE, "clean.py": CLEAN}.items():
            self.write(rel, text)
        self.pg("add", ".")
        self.pg("commit", "-m", "init")
        self.repo = Repository(self.work)
        self.store = Store("sqlite:///" + os.path.join(self.tmp, "memory.db").replace(os.sep, "/"))
        self.addCleanup(self.store.close)
        self.emb = HashingEmbedder()
        self.stats = indexer.index_commit(self.repo, self.store, self.emb)
        self.repo_id = self.stats["repo"]
        self.rollup = project_rollup(self.store, self.repo_id)
        self.files = self.store.file_map(self.repo_id)
        self.sources = {"report.py": REPORT, "invoice.py": INVOICE, "clean.py": CLEAN}

    def agent(self, llm=None, **kw):
        return ReviewAgent(self.store, self.emb, llm, read_source=self.sources.__getitem__, **kw)

    def review(self, agent, path):
        return agent.review_file(self.repo_id, path, self.files[path], slice_for(self.rollup, path), self.sources[path])


class Offline(AgentBase):
    def test_reports_unused_things_and_duplicates_with_a_ready_made_helper(self):
        got = self.review(self.agent(), "report.py")
        self.assertEqual(got["mode"], "offline")
        kinds = {(f["kind"], f["name"]) for f in got["findings"]}
        self.assertIn(("unused-import", "os"), kinds)
        self.assertIn(("unused-variable", "unused_total"), kinds)
        self.assertIn(("dead-function", "_never_called"), kinds)
        self.assertTrue(all(f["verdict"] in ("confirmed", "unverified") for f in got["findings"]))
        self.assertEqual(len(got["duplicates"]), 1)
        dup = got["duplicates"][0]
        self.assertEqual({o["path"] for o in dup["occurrences"]}, {"report.py", "invoice.py"})
        self.assertEqual(dup["suggestion"]["source"], "rules")
        self.assertTrue(dup["suggestion"]["verified"])
        self.assertIn("def ", dup["suggestion"]["code"])

    def test_json_unused_import_is_reported_in_report_py(self):
        got = self.review(self.agent(), "report.py")
        self.assertIn(("unused-import", "json"), {(f["kind"], f["name"]) for f in got["findings"]})

    def test_clean_file_goes_straight_to_finish_without_asking_the_model(self):
        model = fake()
        got = self.review(self.agent(model), "clean.py")
        self.assertEqual(model.seen, [])
        self.assertEqual((got["findings"], got["duplicates"], got["similar"]), ([], [], []))
        self.assertEqual(got["counts"]["confirmed"], 0)

    def test_medium_confidence_findings_are_marked_unverified_offline(self):
        self.sources["lib.py"] = "def helper_public(x):\n    return x + 1\n"
        self.write("lib.py", self.sources["lib.py"])
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-m", "lib")
        indexer.index_commit(self.repo, self.store, self.emb)
        self.files = self.store.file_map(self.repo_id)
        self.rollup = project_rollup(self.store, self.repo_id)
        got = self.review(self.agent(), "lib.py")
        medium = [f for f in got["findings"] if f["confidence"] == "medium"]
        self.assertTrue(medium)
        self.assertEqual({f["verdict"] for f in medium}, {"unverified"})

    def test_near_duplicates_that_are_not_exact_copies_are_found_by_similarity(self):
        a = ("def total_price(lines, tax):\n    subtotal = 0\n    for line in lines:\n        subtotal += line.price * line.qty\n"
             "    if subtotal > 100:\n        subtotal -= 10\n    return subtotal * (1 + tax)\n")
        b = ("def order_cost(rows, vat):\n    running = 0\n    for row in rows:\n        running += row.price * row.qty\n        log(row)\n"
             "    if running > 250:\n        running -= 25\n    return running * (1 + vat)\n")
        c = ("def parse_header(raw):\n    parts = raw.split(':', 1)\n    if len(parts) != 2:\n        raise ValueError(raw)\n"
             "    name, value = parts\n    return name.strip().lower(), value.strip()\n")
        for rel, text in {"a.py": a, "b.py": b, "c.py": c}.items():
            self.write(rel, text)
            self.sources[rel] = text
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-m", "more")
        indexer.index_commit(self.repo, self.store, self.emb)
        self.files = self.store.file_map(self.repo_id)
        self.rollup = project_rollup(self.store, self.repo_id)
        got = self.review(self.agent(), "a.py")
        others = {s["other"]["path"] for s in got["similar"]}
        self.assertIn("b.py", others)
        self.assertNotIn("c.py", others)
        self.assertEqual({s["verdict"] for s in got["similar"]}, {"unverified"})

    def test_summary_counts_a_shared_duplicate_once(self):
        reviews = [self.review(self.agent(), p) for p in ("report.py", "invoice.py", "clean.py")]
        total = summarize(reviews)
        self.assertEqual(total["files"], 3)
        self.assertEqual(total["by_kind"]["duplicate"], 1)
        self.assertEqual(total["by_kind"]["unused-import"], 2)         # os and json in report.py


class WithModel(AgentBase):
    def test_model_can_dismiss_a_false_alarm_and_its_reason_is_kept(self):
        def judge(user):
            self.assertIn("unused_total", user)                         # the code around the finding is in the prompt
            self.assertIn("File: report.py", user)
            ids = [int(line.split()[1].rstrip(":")) for line in user.splitlines() if line.startswith("id ")]
            names = {int(line.split()[1].rstrip(":")): line for line in user.splitlines() if line.startswith("id ")}
            dismiss = next(i for i in ids if "_never_called" in names[i])
            verdicts = [{"id": i, "real": i != dismiss, "reason": "called by a plugin" if i == dismiss else "really unused"} for i in ids]
            return '```json\n{"verdicts": %s}\n```' % str(verdicts).replace("True", "true").replace("False", "false").replace("'", '"')
        model = fake(judge=judge)
        got = self.review(self.agent(model), "report.py")
        by_name = {f["name"]: f for f in got["findings"]}
        self.assertEqual(by_name["_never_called"]["verdict"], "dismissed")
        self.assertEqual(by_name["_never_called"]["reason"], "called by a plugin")
        self.assertEqual(by_name["unused_total"]["verdict"], "confirmed")
        self.assertEqual(got["mode"], "model:fake-coder")
        self.assertGreaterEqual(got["counts"]["dismissed"], 1)

    def test_a_model_cannot_make_an_unused_import_or_variable_disappear(self):
        def judge(user):
            ids = [int(line.split()[1].rstrip(":")) for line in user.splitlines() if line.startswith("id ")]
            verdicts = [{"id": i, "real": False, "reason": "looks fine"} for i in ids]
            return '{"verdicts": %s}' % str(verdicts).replace("False", "false").replace("'", '"')
        got = self.review(self.agent(fake(judge=judge)), "report.py")
        by_kind = {}
        for f in got["findings"]:
            by_kind.setdefault(f["kind"], []).append(f)
        self.assertTrue(by_kind["unused-import"] and by_kind["unused-variable"])
        for f in by_kind["unused-import"] + by_kind["unused-variable"]:
            self.assertEqual(f["verdict"], "unverified")
            self.assertEqual(f["reason"], "the model doubts this, but the analyser is certain: looks fine")
        self.assertEqual({f["verdict"] for f in by_kind["dead-function"]}, {"dismissed"})   # a guess about use stays the model's call
        self.assertGreaterEqual(got["counts"]["unverified"], 3)

    def test_model_can_decide_a_duplicate_is_not_worth_extracting(self):
        model = fake(dup='{"verdicts": [{"id": 0, "worth": false, "reason": "intentionally separate"}]}')
        got = self.review(self.agent(model), "report.py")
        dup = got["duplicates"][0]
        self.assertEqual((dup["verdict"], dup["reason"]), ("dismissed", "intentionally separate"))
        self.assertIsNone(dup["suggestion"])                           # no helper is written for a dismissed duplicate

    def test_model_chooses_the_helpers_name_and_every_call_site_follows(self):
        model = fake(dup='{"verdicts": [{"id": 0, "worth": true, "reason": "same pricing rule twice"}]}',
                     name='{"name": "discounted_total", "docstring": "Sum price*qty and apply the bulk discount."}')
        got = self.review(self.agent(model), "report.py")
        s = got["duplicates"][0]["suggestion"]
        self.assertEqual(s["name"], "discounted_total")
        self.assertIn("def discounted_total(", s["code"])
        self.assertTrue(all("discounted_total(" in c["replacement"] for c in s["calls"]))
        self.assertTrue(s["source"].startswith("rules+model:"))
        compile(s["code"], "<helper>", "exec")

    def test_a_silly_name_from_the_model_is_ignored(self):
        model = fake(name='{"name": "not a valid name!", "docstring": "x"}')
        got = self.review(self.agent(model), "report.py")
        self.assertEqual(got["duplicates"][0]["suggestion"]["source"], "rules")

    def test_suggestions_are_cached_so_the_second_file_does_not_ask_again(self):
        model = fake(name='{"name": "discounted_total", "docstring": "x"}')
        agent = self.agent(model)
        self.review(agent, "report.py")
        asked = sum(1 for system, _ in model.seen if 'name helper functions' in system)
        got = self.review(agent, "invoice.py")
        again = sum(1 for system, _ in model.seen if 'name helper functions' in system)
        self.assertEqual((asked, again), (1, 1))
        self.assertEqual(got["duplicates"][0]["suggestion"]["name"], "discounted_total")

    def test_garbage_from_the_model_falls_back_to_rules_and_says_so(self):
        model = fake(judge="I think this is all fine!", dup="not json either")
        got = self.review(self.agent(model), "report.py")
        self.assertTrue(any("could not judge findings" in n for n in got["notes"]))
        self.assertTrue(any("could not judge duplicates" in n for n in got["notes"]))
        self.assertIn(("unused-import", "os"), {(f["kind"], f["name"]) for f in got["findings"]})
        self.assertEqual(got["duplicates"][0]["verdict"], "confirmed")     # the detector's own verdict stands

    def test_a_model_that_crashes_does_not_break_the_review(self):
        model = fake(judge=ConnectionError("model server went away"), dup=ConnectionError("gone"), name=ConnectionError("gone"))
        got = self.review(self.agent(model), "report.py")
        self.assertTrue(any("ConnectionError" in n for n in got["notes"]))
        self.assertTrue(got["findings"])
        self.assertEqual(got["duplicates"][0]["suggestion"]["source"], "rules")

    def test_helper_written_by_the_model_when_the_rules_do_not_cover_the_language(self):
        js = ("function sumPositive(xs) {\n  let total = 0;\n  for (const x of xs) {\n    if (x > 0) { total += x * 2; }\n"
              "    total -= 1;\n    console.log(total);\n  }\n  return total;\n}\n")
        for rel, text in {"p.js": js, "q.js": js.replace("sumPositive", "addUp").replace("* 2", "* 5")}.items():
            self.write(rel, text)
            self.sources[rel] = text
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-m", "js")
        indexer.index_commit(self.repo, self.store, self.emb)
        self.files = self.store.file_map(self.repo_id)
        self.rollup = project_rollup(self.store, self.repo_id)
        helper = '{"name": "scan", "code": "def scan(xs, factor):\\n    return 0", "explanation": "pass factor=2 or 5"}'
        model = fake(dup='{"verdicts": [{"id": 0, "worth": true, "reason": "same loop"}]}', helper=helper)
        got = self.review(self.agent(model), "p.js")
        dups = [d for d in got["duplicates"] if any(o["path"] == "q.js" for o in d["occurrences"])]
        self.assertTrue(dups, got["duplicates"])
        s = dups[0]["suggestion"]
        self.assertEqual(s["name"], "scan")
        self.assertFalse(s["verified"])                                 # a model-written helper is never called "verified"
        self.assertEqual(s["source"], "model:fake-coder")

    def test_without_a_model_a_javascript_duplicate_is_reported_but_gets_no_helper(self):
        js = ("function sumPositive(xs) {\n  let total = 0;\n  for (const x of xs) {\n    if (x > 0) { total += x * 2; }\n"
              "    total -= 1;\n    console.log(total);\n  }\n  return total;\n}\n")
        for rel, text in {"p.js": js, "q.js": js.replace("sumPositive", "addUp")}.items():
            self.write(rel, text)
            self.sources[rel] = text
        self.pg("add", ".")
        self.tick()
        self.pg("commit", "-m", "js")
        indexer.index_commit(self.repo, self.store, self.emb)
        self.files = self.store.file_map(self.repo_id)
        self.rollup = project_rollup(self.store, self.repo_id)
        got = self.review(self.agent(), "p.js")
        dups = [d for d in got["duplicates"] if any(o["path"] == "q.js" for o in d["occurrences"])]
        self.assertTrue(dups)
        self.assertIsNone(dups[0]["suggestion"])


class KeepingCodeLocal(unittest.TestCase):
    def test_local_addresses_are_allowed(self):
        for url in ("http://localhost:11434", "http://127.0.0.1:11434", "http://192.168.1.20:11434", "http://10.0.0.5:11434", "http://[::1]:11434"):
            self.assertEqual(ensure_local_url(url), url)

    def test_public_addresses_are_refused(self):
        for url in ("http://8.8.8.8:11434", "https://93.184.216.34/", "http://[2606:4700:4700::1111]/"):
            with self.assertRaises(RemoteModelRefused):
                ensure_local_url(url)

    def test_unresolvable_host_is_refused_rather_than_trusted(self):
        with self.assertRaises(RemoteModelRefused):
            ensure_local_url("http://no-such-host.invalid:11434")

    def test_override_exists_but_must_be_asked_for(self):
        self.assertEqual(ensure_local_url("http://8.8.8.8", allow_remote=True), "http://8.8.8.8")

    def test_make_chat_model_refuses_a_remote_server_before_connecting(self):
        s = Settings(llm="ollama", ollama_url="http://8.8.8.8:11434")
        with self.assertRaises(RemoteModelRefused):
            make_chat_model(s)

    def test_offline_setting_never_builds_a_model(self):
        self.assertIsNone(make_chat_model(Settings(llm="offline", ollama_url="http://8.8.8.8:11434")))

    def test_auto_without_a_server_is_offline_not_an_error(self):
        self.assertIsNone(make_chat_model(Settings(llm="auto", ollama_url="http://127.0.0.1:9")))

    def test_auto_without_the_ollama_container_uses_the_built_in_rules(self):
        url = "http://no-such-host.invalid:11434"
        self.assertIsNone(make_chat_model(Settings(llm="auto", ollama_url=url)))
        self.assertIsInstance(make_embedder(Settings(embeddings="auto", ollama_url=url)), HashingEmbedder)

    def test_asking_for_ollama_by_name_still_fails_when_it_cannot_be_found(self):
        url = "http://no-such-host.invalid:11434"
        with self.assertRaises(RemoteModelRefused):
            make_chat_model(Settings(llm="ollama", ollama_url=url))
        with self.assertRaises(RemoteModelRefused):
            make_embedder(Settings(embeddings="ollama", ollama_url=url))

    def test_extract_json_is_forgiving(self):
        self.assertEqual(extract_json('Sure!\n```json\n{"a": 1}\n```'), {"a": 1})
        self.assertIsNone(extract_json("nothing here"))
        self.assertIsNone(extract_json("[1, 2]"))


if __name__ == "__main__":
    unittest.main()
