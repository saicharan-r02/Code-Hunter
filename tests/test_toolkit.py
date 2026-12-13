"""changelog, release, recap, hotspots and the date helpers behind them."""

import datetime
import os
import re

from helpers import GitTestCase

UTC = datetime.timezone.utc
DAY0 = 1_700_006_400            # 2023-11-15 00:00:00 UTC (a Wednesday)


def day(ts):
    return datetime.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


class ToolkitCase(GitTestCase):
    def setUp(self):
        super().setUp()
        self.work = self.pg_repo()
        self.n = 0

    def commit_at(self, ts, msg, files=None, author="Test Author", body=None):
        """Commit with an exact timestamp; each commit changes a file so it is never empty."""
        self.n += 1
        for rel, content in (files or {f"f{self.n}.txt": f"{self.n}\n"}).items():
            self.write(rel, content)
        self.pg("add", ".")
        saved = dict(self.env)
        self.env["GIT_AUTHOR_NAME"] = author
        self.env["GIT_AUTHOR_EMAIL"] = "author@example.com" if author == "Test Author" else f"{author.lower()}@example.com"
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = f"{ts} +0000"
        try:
            self.pg("commit", "-qm", msg, *(["-m", body] if body else []))
        finally:
            self.env.clear()
            self.env.update(saved)
        return self.pg_out("rev-parse", "HEAD").strip()

    def clean_history_with_a_tag(self):
        """chore commit, tag v1.0.0, then five commits of different kinds."""
        t = DAY0
        self.commit_at(t, "chore: initial setup")
        self.pg("tag", "-m", "first release", "v1.0.0")
        self.last = {}
        for i, (msg, body) in enumerate([("feat(parser): add yaml support", None), ("fix: handle empty input", None),
                                         ("docs: update readme", None), ("Update stuff", None),
                                         ("feat!: drop python 3.8", "BREAKING CHANGE: python 3.9+ required")], 1):
            self.last[msg] = self.commit_at(t + i * 3600, msg, body=body)
        self.newest_ts = t + 5 * 3600


class ChangelogTests(ToolkitCase):
    def test_groups_by_type_in_the_conventional_order(self):
        self.clean_history_with_a_tag()
        expected = f"""## 1.1.0 ({day(self.newest_ts)})

### Breaking changes

- drop python 3.8
  - python 3.9+ required

### Features

- **parser:** add yaml support

### Bug fixes

- handle empty input

### Documentation

- update readme

### Other changes

- Update stuff
"""
        self.assertEqual(self.pg_out("changelog", "--no-hash", "--version", "1.1.0"), expected)

    def test_entries_inside_a_group_are_newest_first(self):
        self.commit_at(DAY0, "chore: start")
        for i, name in enumerate(["first fix", "second fix", "third fix"], 1):
            self.commit_at(DAY0 + i * 3600, f"fix: {name}")
        bullets = re.findall(r"^- (.*) \(", self.pg_out("changelog"), re.M)
        self.assertEqual(bullets, ["third fix", "second fix", "first fix", "start"])

    def test_default_range_starts_after_the_latest_tag_and_hashes_are_real(self):
        self.clean_history_with_a_tag()
        text = self.pg_out("changelog")
        self.assertTrue(text.startswith(f"## Unreleased ({day(self.newest_ts)})"))
        self.assertNotIn("initial setup", text)                      # before the tag
        sha = self.last["fix: handle empty input"]
        self.assertIn(f"- handle empty input ({sha[:7]})", text)

    def test_from_to_all_and_output_file(self):
        self.clean_history_with_a_tag()
        self.pg("tag", "-m", "second", "v1.1.0")
        self.commit_at(DAY0 + 10 * 3600, "fix(core): off by one")
        text = self.pg_out("changelog", "--all", "--no-hash")
        headings = re.findall(r"^## (.*)$", text, re.M)
        self.assertEqual([h.split(" (")[0] for h in headings], ["Unreleased", "v1.1.0", "v1.0.0"])
        self.assertTrue(text.startswith("# Changelog\n"))
        self.assertIn("- **core:** off by one", text.split("## v1.1.0")[0])      # newest fix only under Unreleased
        self.assertIn("- add yaml support".replace("add", "**parser:** add"), text.split("## v1.1.0")[1].split("## v1.0.0")[0])
        out = os.path.join(self.work, "NOTES.md")
        self.pg("changelog", "--from", "v1.0.0", "--to", "v1.1.0", "--no-hash", "-o", out)
        self.assertIn("drop python 3.8", self.slurp(out))
        self.assertNotIn("off by one", self.slurp(out))
        nothing = self.pg("changelog", "--from", "HEAD", check=False)
        self.assertNotEqual(nothing.returncode, 0)

    def test_merge_commits_are_skipped_unless_asked_for(self):
        self.commit_at(DAY0, "chore: start")
        self.pg("switch", "-c", "topic")
        self.commit_at(DAY0 + 3600, "feat: topic work")
        self.pg("switch", "main")
        self.commit_at(DAY0 + 7200, "fix: main work")
        saved = dict(self.env)
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = f"{DAY0 + 10800} +0000"
        self.pg("merge", "-m", "Merge branch 'topic'", "topic")
        self.env.update(saved)
        self.assertNotIn("Merge branch", self.pg_out("changelog", "--no-hash"))
        self.assertIn("Merge branch", self.pg_out("changelog", "--no-hash", "--merges"))


class ReleaseTests(ToolkitCase):
    def tagged(self, tag="v1.2.3"):
        self.commit_at(DAY0, "chore: baseline")
        self.pg("tag", "-m", "rel", tag)

    def next_version(self, *args):
        proc = self.pg("release", "--dry-run", *args)
        return re.search(r"Next version: (\S+)", proc.stdout.decode()).group(1), proc.stdout.decode()

    def test_version_is_chosen_from_the_commit_messages(self):
        self.tagged()
        self.commit_at(DAY0 + 3600, "fix: a bug")
        self.assertEqual(self.next_version()[0], "v1.2.4")
        self.commit_at(DAY0 + 7200, "feat: a feature")
        self.assertEqual(self.next_version()[0], "v1.3.0")
        self.commit_at(DAY0 + 10800, "refactor!: rename everything")
        version, text = self.next_version()
        self.assertEqual(version, "v2.0.0")
        self.assertIn("breaking changes", text)
        self.assertEqual(self.next_version("--bump", "patch")[0], "v1.2.4")
        self.assertEqual(self.next_version("--version", "4.5.6")[0], "v4.5.6")
        self.assertEqual(self.pg("tag").stdout.decode().split(), ["v1.2.3"])        # --dry-run changed nothing

    def test_dry_run_prints_the_notes(self):
        self.tagged()
        self.commit_at(DAY0 + 3600, "feat(api): new endpoint")
        _version, text = self.next_version("--no-hash")
        self.assertIn("### Features", text)
        self.assertIn("- **api:** new endpoint", text)

    def test_first_release_and_the_tag_prefix_in_use(self):
        self.commit_at(DAY0, "feat: everything")
        self.assertEqual(self.next_version()[0], "v0.1.0")
        self.assertEqual(self.next_version("--prefix", "")[0], "0.1.0")
        self.pg("tag", "-m", "rel", "release-2.0.0")
        self.commit_at(DAY0 + 3600, "fix: later")
        self.assertEqual(self.next_version()[0], "release-2.0.1")

    def test_release_creates_an_annotated_tag_that_real_git_accepts(self):
        self.tagged()
        self.commit_at(DAY0 + 3600, "feat: shiny")
        head = self.pg_out("rev-parse", "HEAD").strip()
        proc = self.pg("release")
        self.assertIn("tag    v1.3.0", proc.stdout.decode())
        self.assertEqual(self.git_out("cat-file", "-t", "v1.3.0").strip(), "tag")
        self.assertEqual(self.git_out("rev-parse", "v1.3.0^{commit}").strip(), head)
        message = self.git_out("tag", "-n99", "v1.3.0")
        self.assertIn("Release v1.3.0", message)
        self.assertIn("### Features", message)
        self.assertFsckClean()
        again = self.pg("release", check=False)
        self.assertNotEqual(again.returncode, 0)                      # nothing new since v1.3.0
        self.assertIn("nothing to release", again.stderr.decode())

    def test_changelog_file_is_written_committed_and_extended_by_the_next_release(self):
        self.tagged()
        self.commit_at(DAY0 + 3600, "fix: one")
        self.pg("release", "--changelog", "CHANGELOG.md", "--no-hash")
        log = self.pg_out("log", "--oneline")
        self.assertIn("chore(release): v1.2.4", log)
        first = self.slurp(os.path.join(self.work, "CHANGELOG.md"))
        self.assertTrue(first.startswith("# Changelog\n\n## 1.2.4 ("))
        self.assertEqual(self.git_out("rev-parse", "v1.2.4^{commit}").strip(), self.pg_out("rev-parse", "HEAD").strip())
        self.commit_at(DAY0 + 7200, "feat: two")
        self.pg("release", "--changelog", "CHANGELOG.md", "--no-hash")
        second = self.slurp(os.path.join(self.work, "CHANGELOG.md"))
        self.assertLess(second.index("## 1.3.0"), second.index("## 1.2.4"))        # newest first
        self.assertEqual(second.count("# Changelog"), 1)
        self.assertNotIn("one", second.split("## 1.2.4")[0])
        self.assertEqual(self.pg_out("status", "--short").strip(), "")

    def test_refuses_uncommitted_changes_and_existing_tags(self):
        self.tagged()
        self.commit_at(DAY0 + 3600, "fix: one")
        self.write("f1.txt", "edited\n")
        refused = self.pg("release", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("uncommitted changes", refused.stderr.decode())
        self.assertEqual(self.pg("tag").stdout.decode().split(), ["v1.2.3"])
        clash = self.pg("release", "--version", "1.2.3", "--allow-dirty", check=False)
        self.assertNotEqual(clash.returncode, 0)
        self.assertIn("already exists", clash.stderr.decode())


class RecapTests(ToolkitCase):
    def setUp(self):
        super().setUp()
        self.env["CODEHUNTER_NOW"] = str(DAY0 + 5 * 86400 + 3600)               # Mon 2023-11-20 01:00 UTC
        self.commit_at(DAY0 + 10 * 3600, "feat: parser", {"p.py": "a\nb\nc\n"})                      # Wed
        self.commit_at(DAY0 + 11 * 3600, "fix: typo", {"p.py": "a\nb\nC\n"})                          # Wed
        self.commit_at(DAY0 + 86400 + 12 * 3600, "docs: guide", {"g.md": "1\n2\n"})                  # Thu
        self.commit_at(DAY0 + 86400 + 13 * 3600, "feat: bob's work", {"b.py": "x\n"}, author="Bob")  # Thu, Bob
        self.commit_at(DAY0 - 20 * 86400, "chore: ancient", {"old.txt": "o\n"})                      # long ago

    def test_default_is_my_commits_this_week_grouped_by_day(self):
        text = self.pg_out("recap")
        self.assertIn("Recap for author@example.com since 2023-11-13", text)
        self.assertIn("Thu 2023-11-16  ·  1 commit, +2 −0", text)
        self.assertIn("Wed 2023-11-15  ·  2 commits, +4 −1", text)
        self.assertLess(text.index("Thu 2023-11-16"), text.index("Wed 2023-11-15"))       # newest day first
        self.assertRegex(text, r"[0-9a-f]{7}  fix: typo   \(\+1 −1\)")
        self.assertNotIn("bob's work", text)
        self.assertNotIn("ancient", text)
        self.assertTrue(text.rstrip().endswith("3 commits, +6 −1, 2 files touched"), text)

    def test_other_authors_everyone_brief_and_since(self):
        bob = self.pg_out("recap", "--author", "bob")
        self.assertIn("bob's work", bob)
        self.assertNotIn("parser", bob)
        everyone = self.pg_out("recap", "--everyone", "--brief")
        self.assertIn("fix: typo  [Test Author]", everyone)
        self.assertIn("bob's work  [Bob]", everyone)
        self.assertNotIn("(+", everyone.split("commits,")[0].replace("+6", ""))       # --brief: no per-commit counts
        recent = self.pg_out("recap", "--everyone", "--since", "4 days")
        self.assertNotIn("Wed 2023-11-15", recent)                    # the cut-off is Nov 16 01:00
        self.assertIn("Thu 2023-11-16", recent)
        self.assertIn("No commits in that period.", self.pg_out("recap", "--since", "3 hours"))


class HotspotsTests(ToolkitCase):
    def setUp(self):
        super().setUp()
        self.env["CODEHUNTER_NOW"] = str(DAY0 + 30 * 86400)
        t = DAY0
        for i in range(6):                                       # core.py: six commits, one person
            self.commit_at(t + i * 3600, f"change core {i}", {"core.py": "\n".join(f"line{j}" for j in range(i + 3)) + "\n"},
                           author="Alice")
        for i, who in enumerate(["Alice", "Bob", "Cara", "Dev"]):  # shared.py: four commits, four people
            self.commit_at(t + 7 * 3600 + i * 3600, f"shared {i}", {"shared.py": f"v{i}\n"}, author=who)
        self.commit_at(t + 20 * 3600, "once", {"once.txt": "o\n"}, author="Bob")

    def rows(self, *args):
        lines = self.pg_out("hotspots", *args).splitlines()[1:]
        return [l.split() for l in lines]

    def test_ranked_by_how_often_a_file_changes(self):
        rows = self.rows()
        names = [next(w for w in r if "." in w and not w.isdigit()) for r in rows]
        self.assertEqual(names[:3], ["core.py", "shared.py", "once.txt"])
        text = self.pg_out("hotspots")
        core = [l for l in text.splitlines() if "core.py" in l][0]
        shared = [l for l in text.splitlines() if "shared.py" in l][0]
        self.assertRegex(core, r"^\s+6\s+1\s+4 weeks ago\s+core.py\s+single author")
        self.assertRegex(shared, r"^\s+4\s+4\s+.*shared.py\s+many hands")

    def test_owners_top_and_path_filter(self):
        text = self.pg_out("hotspots", "--owners", "--top", "2")
        self.assertEqual(len(text.splitlines()), 3)                       # header + 2 rows
        self.assertIn("owner: Alice 100%", [l for l in text.splitlines() if "core.py" in l][0])
        only = self.pg_out("hotspots", "once.txt")
        self.assertIn("once.txt", only)
        self.assertNotIn("core.py", only)
        recent = self.pg_out("hotspots", "--since", "2023-11-20")
        self.assertIn("No file history in that range.", recent)


class DateHelpers(GitTestCase):
    def test_parse_since_and_ago(self):
        from codehunter.toolkit import ago, human_size, parse_since
        now = DAY0 + 5 * 86400 + 3600
        self.assertEqual(parse_since("3 days ago", now), now - 3 * 86400)
        self.assertEqual(parse_since("2 weeks", now), now - 14 * 86400)
        self.assertEqual(parse_since("last month", now), now - 30 * 86400)
        self.assertEqual(parse_since("yesterday", now), DAY0 + 4 * 86400)
        self.assertEqual(parse_since("today", now), DAY0 + 5 * 86400)
        self.assertEqual(parse_since("2023-11-15", now), DAY0)
        with self.assertRaises(Exception):
            parse_since("whenever", now)
        self.assertEqual(ago(now - 30, now), "just now")
        self.assertEqual(ago(now - 600, now), "10 minutes ago")
        self.assertEqual(ago(now - 3 * 3600, now), "3 hours ago")
        self.assertEqual(ago(now - 86400, now), "1 day ago")
        self.assertEqual(ago(now - 20 * 86400, now), "2 weeks ago")
        self.assertEqual(ago(now - 100 * 86400, now), "3 months ago")
        self.assertEqual(ago(now - 800 * 86400, now), "2 years ago")
        self.assertEqual([human_size(n) for n in (0, 1023, 1024, 1536, 5 * 1024 * 1024)],
                         ["0 B", "1023 B", "1.0 KB", "1.5 KB", "5.0 MB"])


class LocTests(GitTestCase):
    """`hunt loc`: the worked example from GUIDE.md, with hand-counted expectations."""

    def build(self):
        repo = self.pg_repo("loc")
        self.write("a.py", "x = 1\n\ny = 2\n", cwd=repo)                   # 3 lines, 1 blank
        self.write("b.py", "print('hi')\nno newline at end", cwd=repo)     # 2 lines
        self.write("README.md", "# title\n", cwd=repo)                      # 1 line
        self.write("blob.bin", "\x00\x01\x02", cwd=repo)                    # binary: skipped
        self.write("Makefile", "all:\n\techo hi\n", cwd=repo)               # 2 lines
        self.write("LICENSE", "MIT\n", cwd=repo)                            # 1 line, "Text"
        self.pg("add", ".", cwd=repo)
        self.pg("commit", "-qm", "one", cwd=repo)
        return repo

    def test_table(self):
        repo = self.build()
        text = self.pg("loc", cwd=repo).stdout.decode()
        rows = [line.split() for line in text.splitlines()]
        self.assertEqual(rows[0], ["Language", "Files", "Lines", "Blank", "Share"])
        self.assertEqual(rows[1], ["Python", "2", "5", "1", "55.6%"])
        self.assertEqual(rows[2], ["Makefile", "1", "2", "0", "22.2%"])
        self.assertEqual(rows[3], ["Markdown", "1", "1", "0", "11.1%"])
        self.assertEqual(rows[4], ["Text", "1", "1", "0", "11.1%"])
        self.assertEqual(rows[-1], ["Total", "5", "9", "1"])                # blob.bin is not counted

    def test_json_and_a_given_revision(self):
        import json
        repo = self.build()
        self.write("c.py", "z = 3\n", cwd=repo)
        self.pg("add", ".", cwd=repo)
        self.pg("commit", "-qm", "two", cwd=repo)
        now = json.loads(self.pg("loc", "--json", cwd=repo).stdout)
        before = json.loads(self.pg("loc", "HEAD~1", "--json", cwd=repo).stdout)
        self.assertEqual(now["languages"]["Python"], {"files": 3, "lines": 6, "blank": 1})
        self.assertEqual(before["languages"]["Python"], {"files": 2, "lines": 5, "blank": 1})
        self.assertEqual(now["total"]["lines"], before["total"]["lines"] + 1)

    def test_language_names(self):
        from codehunter.loc import language
        self.assertEqual(language("src/App.TSX"), "TypeScript")
        self.assertEqual(language("a/b/Dockerfile"), "Dockerfile")
        self.assertEqual(language("data.parquet"), "PARQUET")
        self.assertEqual(language(".gitignore"), "(no extension)")
        self.assertEqual(language("noext"), "(no extension)")
