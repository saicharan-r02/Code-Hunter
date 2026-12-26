# CodeHunter: the step-by-step guide

From an empty folder to a finished project on your own GitHub, and then how to keep making it bigger.
Written for **Windows + PowerShell**; Mac/Linux differences are noted where they matter.

---

## 0. Where you stand (read this first)

* **CodeHunter** is one program: a Git written from scratch in Python (the 7 CodeCrafters stages are the start of it)
  that also reviews your code. There is one folder of source (`codehunter/`), one command (`hunt`) and one
  self-test (`hunt selftest`). The review is not an add-on: `commit`, `status`, `show` and `log --reviews` report
  what it finds, and it re-reviews only the files a commit changed because Git's own file ids tell it which those are.
* On CodeCrafters your page shows **2 / 7**. That is a CodeCrafters rule, not a problem with your code:
  only the first two stages are free, and stages 3 to 7 need a paid membership to *submit*.
* You already wrote all 7 stages and checked them on your own computer. They are kept in
  `stages/my_first_solution.py`.
* You do **not** need CodeCrafters to prove it works. `hunt selftest` (Part B) checks the whole program on your
  computer, including the 7 stages, and it needs no account.
* For one checklist that sets up, runs and **tests everything** level by level, with what each command should print,
  use **RUNBOOK.md** (next to this file).
* **Two kinds of folder.** `C:\Code-Hunter` is your main project: real `git` manages it and pushes it to GitHub (Part D).
  hunt never uses `.git`. Test folders such as `C:\demo` and `C:\shop` use hunt's own `.hunt` folder and are pushed to your own
  hunt server, not to GitHub (Part C9).

The plan: **A** set it up, **B** prove it works, **C** use it every day (Git and review together), **D** put it on your own
GitHub, **E** decide what to do with your CodeCrafters folder, **F** make it bigger, **G** fix problems.

---

## Part A: Set it up (10 minutes)

### A1. Check you have the tools

Open **PowerShell** and run:

```powershell
python --version
git --version
```

* `python` must say **3.11 or newer**. If it says "not recognized" or an older version, install the newest
  Python from <https://www.python.org/downloads/> and **tick "Add python.exe to PATH"** in the installer.
  Then close and reopen PowerShell. (If only `py` works, use `py -3` wherever this guide says `python`.)
* `git` is **Git for Windows** (<https://git-scm.com/download/win>). You need the real one for pushing to GitHub,
  so that the self-test can double-check CodeHunter against it, and because it brings `sh`, which git hooks need.

### A2. Unpack the project

Put `codehunter.zip` in your Downloads folder, then:

```powershell
Expand-Archive -Path "$HOME\Downloads\codehunter.zip" -DestinationPath "C:\" -Force
cd C:\Code-Hunter
dir
```

You should see `codehunter`, `tests`, `bin`, `stages`, `README.md`, `GUIDE.md`, `RUNBOOK.md` and more.

### A3. First run

```powershell
python codehunter\main.py --version
python codehunter\main.py --help
```

`--help` lists every command, one line each.

### A4. Install the short command `hunt`

Typing `python C:\Code-Hunter\codehunter\main.py` every time is tedious. Install the command once:

```powershell
cd C:\Code-Hunter
python -m pip install -e .
hunt --version
```

pip creates a real `hunt` command that works in every folder and every new window (no function, no profile line).
If PowerShell says `hunt` is not recognized, see Level 0 of RUNBOOK.md (Python's `Scripts` folder must be on PATH).
If you used the old name `codehunter` before: `python -m pip uninstall -y codehunter`, then install again as above.

The rest of this guide uses `hunt`. Without installing, use `./bin/hunt` (Mac/Linux), `bin\hunt.cmd` (Windows) or
`python -m codehunter`.

### A5. Install the model-backed review (optional, free)

The Git engine, `scan` and the instant check inside `commit` and `status` need nothing. The full review adds LangChain,
LangGraph, Celery, Redis and a database driver:

```powershell
cd C:\Code-Hunter
python -m pip install -e ".[ai]"
hunt doctor
```

`doctor` lists every part (LangChain, LangGraph, Celery, the database, Redis, workers, Ollama) with `[ok]` or `[--]` and the
exact command that fixes each `[--]`. Parts you do not have are optional except LangChain and LangGraph for `review`:
without Redis the work runs in threads, without Ollama a rule-based reviewer answers (and the report says so).

If you are working inside your CodeCrafters checkout (it has its own `pyproject.toml`, so `.[ai]` does not exist there),
install the same packages by name:
`python -m pip install langchain-core langgraph langchain-ollama "celery[redis]" redis "psycopg[binary]"`.

---

## Part B: Prove it works (no CodeCrafters needed)

### B1. Run the self-test

```powershell
hunt selftest
```

It builds a throw-away project **with CodeHunter itself** (your own files are untouched) and checks the whole program in
the order you would use it: the 7 Git stages, commit and log (cross-checked with real git when it is installed), the
findings that `commit` and `status` print, `scan`, the full review and its helper function, "nothing changed means nothing
is reviewed again", "one file changed means one file is reviewed", fixing a finding, `log --reviews`, `auto on`, the dashboard,
the webhook's signature check, and pushing the project to your own hunt server and cloning it back. Every line should be `✓`; `-` means an optional part (Ollama, Redis, PostgreSQL) is
not set up, and `0 failed` at the end is the pass. RUNBOOK.md explains each line and how to turn the optional ones on.

* `✗` means a check failed and the line says why. **Copy the whole output and send it to me** and I'll fix it.
* `-` (skipped) is not a failure.
* `--quick` skips the optional parts; `--keep` keeps the temporary project so you can look at it.

I built and tested CodeHunter on Linux. Windows has its own quirks (no executable bit, CRLF line endings, symlinks, files
saved with a byte-order mark), and I handled them in the code and tested them by simulation, but **`selftest` on your machine
is the real proof.**

### B2. Just the 7 stages

```powershell
hunt selfcheck
```

This is the part of the self-test that does what CodeCrafters' tester does for each stage (in a temporary folder), and
checks every answer against real git when it is installed. Expected result:

```
 ✓ Stage 1  init                 .git/HEAD, objects/ and refs/ created; real git accepts the repository
 ✓ Stage 2  cat-file -p          printed 5 blobs exactly, with no trailing newline added
 ✓ Stage 3  hash-object -w       4 files hashed and stored correctly; real git reads them back
 ✓ Stage 4  ls-tree --name-only  names come out in git's order (...), nested trees too
 ✓ Stage 5  write-tree           nested directories hashed to the expected tree id; identical to `git write-tree`
 ✓ Stage 6  commit-tree          two linked commits written, `git show` reads them correctly
 ✓ Stage 7  clone                cloned 1 file(s) at 7fd1a60; `git fsck` and `git status` are clean
 ✓ Bonus    same ids as git      add + commit gives the same commit id as git (...); `git fsck` and `git status` are clean
 ✓ Bonus    secret guard         a staged AWS key blocks the commit; `health` runs

7 of 7 stages passed.
```

Stage 7 needs the internet; with `--offline` (or no internet) it is skipped and the last line says `6 of 7 stages passed
(1 skipped)`, which is also a pass. Other options: `--no-git` (don't use real git), `--keep` (keep the temp folder).

### B3. Where each CodeCrafters stage lives

| Stage | CodeCrafters task | command | Code |
|---|---|---|---|
| 1 | Initialize the .git directory | `hunt init` | `cmd_init` in `codehunter/commands.py` |
| 2 | Read a blob object | `hunt cat-file -p <sha>` | `cmd_cat_file` in `codehunter/commands.py` |
| 3 | Create a blob object | `hunt hash-object -w <file>` | `cmd_hash_object`, and `codehunter/objects.py` |
| 4 | Read a tree object | `hunt ls-tree --name-only <sha>` | `cmd_ls_tree` |
| 5 | Write a tree object | `hunt write-tree` | `cmd_write_tree` |
| 6 | Create a commit | `hunt commit-tree <tree> -p <parent> -m "msg"` | `cmd_commit_tree` |
| 7 | Clone a repository | `hunt clone <url> <dir>` | `codehunter/clone.py`, `codehunter/transport.py`, `codehunter/pack.py` |

---

## Part C: Use it every day: Git and review in one flow

### C1. Your first project

```powershell
mkdir C:\demo
cd C:\demo
hunt init
hunt config user.name "Your Name"
hunt config user.email "you@example.com"

@'
import os


def total(rows, tax):
    unused_total = 0
    subtotal = 0
    for row in rows:
        subtotal += row.price * row.qty
    if subtotal > 100:
        subtotal -= 10
    return subtotal * (1 + tax)
'@ | Set-Content a.py
@'
def cost(items, vat):
    amount = 0
    for item in items:
        amount += item.price * item.qty
    if amount > 100:
        amount -= 10
    return amount * (1 + vat)


print(cost([], 0.2))
'@ | Set-Content b.py
"# Demo" | Set-Content README.md

hunt status                      # new files, and a CodeHunter note about the unused import
hunt add .
hunt commit -m "feat: first version"
```

The commit prints the usual Git lines and then what CodeHunter found **in the files that commit changed**:

```
CodeHunter: 2 findings in the 3 files you changed
  a.py:1     unused-import    `os` is imported but never used
  a.py:5     unused-variable  `unused_total` is assigned in `total()` but never used
```

That check is instant and needs nothing installed. It never stops a commit: `--no-review` skips it for one commit,
`hunt config codehunter.review off` switches it off for the repository.

### C2. The whole project, quickly

```powershell
hunt scan
```

Also finds the **dead function** (`total` is never called) and the **duplicated block** (the body of `total` is copied into
`cost`). No database, no model. `hunt scan --fail` exits with 1 when it finds something, which is handy in GitHub Actions.

### C3. The full review (needs A5)

```powershell
hunt review --code               # index the latest commit, review it, print the findings and suggested helpers
hunt review                      # again: "0 of 3 files need a review ... no new run was added" (use --force to redo it)
hunt findings                    # the findings again, any time
hunt log --reviews               # each commit with what its review found
hunt show                        # the commit, its diff, and its review
```

Now edit one file, `hunt commit -am "tweak"`, and run `hunt review` again: it reviews that **one** file (plus any
file whose project-wide findings changed because of your edit) and reuses the rest. `--force` reviews everything. That is
the point of the project: CodeHunter's memory is keyed by the same file ids Git uses, so a push that changes three files costs
three reviews however big the repository is.

### C4. The dashboard

```powershell
hunt serve
```

Open **http://127.0.0.1:8765**: runs, files, findings with the code beside them, and each duplicate group with the
suggested helper and a before/after view. The "Review now" button starts a run. Stop it with Ctrl+C.

The top of the dashboard is a **map of your project**: every file is a tile, grouped by folder. A file with findings is pink
(the darker, the more it has) and has a small flag in its corner. A purple line joins two files that contain the same code;
a green line joins code that only looks alike. Move the mouse over a tile or a line to see what it is, and click it to open
the matching findings or the two copies side by side. The small buttons above the map switch each kind on and off. The
round button in the top bar changes between light, dark and "same as your computer". While a review runs, the map is a grid
that fills up file by file, and it turns into the real map when the review is done.

A repository is on the dashboard because you ran `hunt review` (or `hunt index`, `hunt watch`) in it. To take one off
again, go into that folder and run `hunt forget` (`hunt forget --all` clears the whole dashboard). Your files and commits
are not touched; the next `hunt review` in that folder puts it back.

### C5. Review automatically

* **After every commit:** `hunt auto on`. The review runs in the background, so the commit is not slowed down.
  `hunt auto off` stops it; `hunt auto status` says which it is.
* **On every GitHub push:** `hunt watch . --remote YOUR_USERNAME/YOUR_REPO`, then
  `$env:CODEHUNTER_WEBHOOK_SECRET = "a long random string"; hunt serve`, then in GitHub, Settings, Webhooks, Add webhook:
  payload URL `https://<a public address>/webhook/github`, content type `application/json`, the same secret, "Just the
  push event". GitHub cannot reach `localhost`, so use a tunnel (`cloudflared` or `ngrok`) or a server. The server
  checks GitHub's signature first, runs `hunt fetch`, and reviews the pushed commit.

You never *need* a webhook: Git's file ids already tell CodeHunter what changed.

### C6. Add a local model (optional but it is the point)

1. Install **Ollama** from ollama.com, then in PowerShell:
   `ollama pull qwen2.5-coder:7b` and `ollama pull nomic-embed-text`
2. `hunt doctor` should now show `Ollama  answers`.
3. Short of memory? Use a smaller model: `$env:CODEHUNTER_CHAT_MODEL = "qwen2.5-coder:3b"` (after `ollama pull qwen2.5-coder:3b`).

CodeHunter refuses a model server that is not on your computer or private network. That rule is the "no code leaves
your machine" promise, so only change it (`CODEHUNTER_ALLOW_REMOTE=1`) on purpose.

### C7. PostgreSQL, Redis and workers (when you want the full stack)

Install **Docker Desktop**, then:

```powershell
docker run -d --name ch-pg -p 5432:5432 -e POSTGRES_USER=hunter -e POSTGRES_PASSWORD=hunter -e POSTGRES_DB=codehunter pgvector/pgvector:pg16
docker run -d --name ch-redis -p 6379:6379 redis:7-alpine
$env:CODEHUNTER_DATABASE_URL = "postgresql://hunter:hunter@localhost:5432/codehunter"
hunt doctor                      # database: postgres, pgvector 0.x; Redis answers
hunt worker                      # leave this window open; open another for the next command
hunt review                      # now "executor: celery": the workers share the files
```

Open more PowerShell windows and run `hunt worker` in each to review more files at the same time (on Windows a
worker uses threads; on Linux/macOS, processes). Or start everything at once with `docker compose up -d --build`
(see the README and DEPLOY.md). If a `docker` command misbehaves, `hunt doctor` shows which part is unreachable.

### C8. The tools real Git does not have

```powershell
# 1. The secret guard: CodeHunter refuses to commit a key
'aws_key = "AKIAIOSFODNN7EXAMPLQ"' | Set-Content secrets.py
hunt add secrets.py
hunt commit -m "feat: config"            # refused: possible secret staged
hunt restore --staged secrets.py
Remove-Item secrets.py

# 2. A normal commit, then take it back
"def first(items): return items[0] if items else None" | Set-Content lib.py
hunt add .
hunt commit -m "fix: handle empty input"
hunt undo                                # the commit is undone, your work stays staged
hunt commit -m "fix: handle empty input"

# 3. A checkup and a release plan
hunt todo                                # every TODO/FIXME in the project
hunt tree                                # your project as a tree
hunt health                              # score out of 100
hunt release --dry-run                   # next version + release notes, from your commit messages
hunt recap                               # what you did this week
```

Everything is in `hunt --help`; every command also has its own help, e.g. `hunt release --help`.

### C9. Test folders: push them to your own hunt server (not GitHub)

Sample projects such as `C:\demo` and `C:\shop` should never go to your real GitHub repository. `hunt serve` is also a small
Git server for them. Start it with Docker (it has accounts, like GitHub):

```powershell
cd C:\Code-Hunter
docker compose up -d --build api worker
```

Open http://localhost:8765, press **Sign up**, then sign hunt in once:

```powershell
hunt login http://localhost:8765
```

(Without Docker, `hunt serve` in a window that you leave open does the same without accounts; then skip `hunt login`.)

In the test folder (it uses hunt's own `.hunt` folder; `hunt init` made it):

```powershell
cd C:\shop
hunt remote add origin http://localhost:8765/Isai/shop
hunt push -u origin main              # the first push creates Isai/shop on your server
hunt status                           # Your branch is up to date with 'origin/main'
hunt host list                        # every repository on the server
```

Open the dashboard and select **Your server**: the repositories, their newest commit and the latest pushes. Click a
repository to open its page: an empty one shows the complete setup steps (like GitHub's "Quick setup"), each with a Copy
button. The list *Not on your server yet* shows projects that were reviewed but never pushed, with a button that creates
the repository and shows the steps. `hunt clone http://localhost:8765/Isai/shop C:\shop-copy` makes a copy with the whole history; real `git clone` works with the
same address. Rules: the address is plain `http` (no `https`), history can't be rewritten by a push, and an `owner/name` uses
letters, digits, `.`, `_`, `-`. With accounts the owner is your user name, a new repository is private, and every push is
reviewed by itself. Before other people can reach your server, read [DEPLOY.md](DEPLOY.md).

---

## Part D: Put it on your own GitHub

Use real **`git`** for this, not `hunt`. `C:\Code-Hunter` is your main project and it already has a `.git` folder. hunt is the
program you are building: it has its own `.hunt` folder and never uses `.git`, so it stays out of this folder and out of
your GitHub repository. `hunt` is for your test folders (Part C9), where it pushes to its own server.
Git for Windows (installed with Part A) gives you `git`. Never use `--force` on this repository.

### D1. Create the repository on GitHub

1. Sign in at <https://github.com> and click **New repository**.
2. Name it `codehunter`. Leave **README, .gitignore and license unticked** (the project already has them).
3. Create it and copy the URL, like `https://github.com/YOUR_USERNAME/codehunter`. (GitHub also shows it with `.git` at the end; both work, and hunt does not need the ending.)

### D2. Make your name show up in the license

Open `C:\Code-Hunter\LICENSE` and change `The codehunter authors` to your name.

### D3. Commit and push (with `git`)

```powershell
cd C:\Code-Hunter
git status                                      # what changed (look for files that should not be there)
git remote -v                                   # origin should be your GitHub repository
git add .
git commit -m "your message"
git push origin main
```

* The first time, Git for Windows opens a **GitHub sign-in window** (Git Credential Manager). Sign in there. Nothing is
  written into the project, and you do not paste a token anywhere.
* A good push ends with a line like `3fd0d64..72578c5  main -> main`.
* If git says it doesn't know who you are: `git config --global user.name "Your Name"` and
  `git config --global user.email "you@example.com"` (these are git's settings; hunt keeps its own in `~/.huntconfig`).
* If the push is rejected because GitHub has newer commits: `git pull --rebase origin main`, then push again. Never `--force`.
* Do not run `hunt init`, `hunt review`, `hunt watch` or `hunt auto on` in `C:\Code-Hunter`. If the folder shows up on the
  dashboard, `hunt forget` inside it takes it off.
* **Two files must be executable on GitHub.** Windows does not record the "run" permission, so `your_program.sh` and
  `bin/hunt` are stored without it, and then every Linux and macOS test run (GitHub Actions too) fails with
  `PermissionError: ... your_program.sh`. Fix it once:

  ```powershell
  git update-index --chmod=+x your_program.sh bin/hunt
  git ls-files -s your_program.sh bin/hunt       # both lines must start with 100755
  git commit -m "Make the launcher scripts executable"
  git push origin main
  ```

### D4. Check the project before you push

```powershell
cd C:\Code-Hunter
hunt scan --worktree
```

`--worktree` reviews the files on disk, so it needs no hunt repository and does not touch `.git`. It should list no
findings in the source (only duplicated blocks, mostly repeated set-up lines in the tests). For the full health score
(`hunt health`, out of 100), run it inside a hunt project, such as `C:\demo`.

### D4b. If a GitHub Actions job is red

Open https://github.com/saicharan-r02/Code-Hunter/actions, click the newest run, click the red job, and open the step
called **Unit tests**. Scroll to the bottom: the lines that start with `ERROR:` or `FAIL:` name the tests that broke.
The first run of this project found these (all fixed in the project now):

| What the log said | The cause |
|---|---|
| `PermissionError ... your_program.sh` | the file has no run permission in Git (the box above) |
| `unrecognized arguments: feature` on `push origin --delete` | Python 3.11 reads flags among words differently; hunt now reads them the same on every Python |
| `bisect did not converge`, `'bad'` with quotes | newer `git` quotes words in its bisect messages; the tests now compare without the quotes |
| `hunt log --reviews` finds nothing on macOS | macOS temp folders are symlinks: one folder had two ids; the id now uses the real path |
| `100755 not found` on Windows | a Windows disk has no executable bit; the test now sets it through git |
| `objects/maintenance.lock` in a `.git` fingerprint (macOS, `test_own_folder`) | new `git` runs a background clean-up job after a commit and it leaves that file for a moment; hunt did not touch the folder, and the tests now switch that job off |
| `run ... did not finish within 60s (11/12 files)` in `test_celery` (a worker is killed on purpose) | Redis gives a task to a worker one moment before the worker writes it down; a worker killed in that moment takes the task with it. hunt now sends such a file again after a few seconds (`LostTaskGuard` in `pipeline.py`), and the test kills the worker in the middle of a file |

### D5. Make the GitHub page look good

Edit `README.md` and add: a one-line description at the top, a screenshot of `hunt selftest` running,
and the line "Built from CodeCrafters' *Build your own Git* challenge, then extended." Be honest about the limits
(there is a section already) because that's what makes a project credible.

### D6. CodeHunter on your own repository

There is nothing extra to copy: the review, the dashboard (`codehunter/web/dist/`), `Dockerfile` and
`docker-compose.yml` are all in the same project, so everything goes up as one repository. The `.gitignore` already keeps
`node_modules/` out and `codehunter/web/dist/` in. Run `hunt scan` on your own repository before you push; it was run on
CodeHunter's own source while building it and found real unused imports, an unused variable and two dead functions (all
removed now) and a false alarm (unittest's `setUpModule`), which is fixed. Today it reports no findings in the source
and lists only duplicated blocks, mostly repeated set-up lines in the tests.

---

## Part E: Your CodeCrafters folder (`C:\codecrafters-git-python`)

You have two choices. **Choice 1 is the one I recommend.**

**Choice 1: leave it alone.** It holds your CodeCrafters progress (2 / 7) and your original solution. CodeHunter
lives in its own folder and its own GitHub repo (Part D). Nothing to do.

**Choice 2: put CodeHunter inside it too** (the tester starts `app/main.py`, so the real program goes in next to it and
`app/main.py` becomes a three-line pointer to it):

```powershell
cd C:\codecrafters-git-python
Copy-Item C:\Code-Hunter\codehunter . -Recurse -Force
Copy-Item C:\Code-Hunter\stages\codecrafters_main.py app\main.py -Force
python app\main.py selfcheck --offline
git add .
git commit -m "Replace my stage solutions with CodeHunter"
```

Notes:

* Do **not** run `codecrafters submit` unless you have a membership: stages 3 to 7 are locked without one, and
  this changes nothing on the scoreboard. (Stages 1 and 2 still work; the starter command is `uv run -m app.main`,
  which this keeps.)
* Keep `.codecrafters/`, `codecrafters.yml` and `pyproject.toml` untouched.
* To go back to your own version, copy `C:\Code-Hunter\stages\my_first_solution.py` over `app\main.py` and delete the
  `codehunter` folder you copied.

---

## Part F: Make it bigger

### F1. The recipe for a new command (3 small steps)

`hunt loc` was added exactly this way. Use it as your example: `codehunter/loc.py` (the command), the `loc` lines in
`codehunter/main.py` (the registration) and `LocTests` in `tests/test_toolkit.py` (the test).

**Step 1.** Create `codehunter/hello.py`:

```python
"""hello: shows the newest commit, as a template for your own commands."""

from .commands import open_repo
from .util import out


def cmd_hello(args) -> int:
    repo = open_repo()                          # finds the .hunt folder, like every command
    sha = repo.resolve_commit("HEAD")           # "HEAD", a branch, a tag or a short id all work
    commit = repo.read_commit(sha)
    out(f"{sha[:7]}  {commit.subject}")
    return 0                                    # the exit code (0 = fine)
```

**Step 2.** Register it in `codehunter/main.py`: add `hello` to the long `from . import ...` line at the top, and add this
next to the other `add(...)` lines:

```python
sp = add("hello", hello.cmd_hello, "show the newest commit")
sp.add_argument("--shout", action="store_true", help="optional flags go here")
```

**Step 3.** Try it: `hunt hello`. Then write a test (F2) and commit.

The helpers you will use most:

| You want | Use |
|---|---|
| the repository | `repo = open_repo()` |
| a commit from a name | `repo.resolve_commit("main")`, then `repo.read_commit(sha)` (`.subject`, `.message`, `.author`, `.parents`, `.tree`) |
| all files at a commit | `repo.flatten_tree(commit.tree)` gives `{path: (mode, sha)}` |
| a file's bytes | `repo.objects.read(sha)[1]` |
| branches and tags | `repo.list_refs("refs/heads/")`, `repo.current_branch()` |
| walk the history | `_walk_history(repo, sha)` in `codehunter/commands.py` yields `(sha, commit)` |
| print / fail | `out("text")` / `raise GitError("message")` (prints `fatal: message`, exit 128) |
| settings | `repo.config.get("user.name")` |

### F2. The recipe for a test

Tests live in `tests/`. Copy the shape of `LocTests`:

```python
from helpers import GitTestCase

class HelloTests(GitTestCase):
    def test_prints_the_newest_commit(self):
        repo = self.pg_repo()                              # a fresh codehunter repository
        self.write("a.txt", "x\n", cwd=repo)
        self.pg("add", ".", cwd=repo)
        self.pg("commit", "-qm", "feat: first", cwd=repo)
        out = self.pg("hello", cwd=repo).stdout.decode()
        self.assertIn("feat: first", out)
```

When real git has an equivalent, test against it: use `Twin` (see `tests/test_logfilters.py`), which runs
**both** tools and compares. That is how codehunter got its byte-for-byte compatibility.
Run one test file with `python -m unittest discover -s tests -p test_hello.py`.

> The full suite (653 tests) is written for Linux/macOS. On Windows the easiest way to run all of it is
> **WSL**: run `wsl --install` once in an administrator PowerShell, restart, open "Ubuntu", then
> `cd /mnt/c/codehunter && python3 -m unittest discover -s tests`. Day to day on plain Windows, `hunt selftest` is your test.

### F3. A good daily routine

```powershell
git switch -c feature-name          # work on a branch
# ... write the code and the test ...
hunt selftest --quick              # still all green?
hunt scan --worktree               # still no findings?
git add .
git commit -m "feat: what you added"
git push -u origin feature-name     # then open a pull request on GitHub, merge it
```

Use messages like `feat: ...`, `fix: ...`, `docs: ...`: that's what `hunt changelog` and `hunt release` read.
When you've added a few features: `hunt release --dry-run`, then `hunt release` and `git push --tags`.

### F4. What to build next (ranked, easiest first)

| # | Idea | Why it's worth doing | Size |
|---|---|---|---|
| 1 | `hunt conflicts <branch>`: preview merge conflicts **before** merging | Unique: real Git can't do this without trying. The merge engine (`codehunter/merge3.py`) already exists | small |
| 2 | `hunt sizes`: what's making the repository big | Unique; reuses the loops in `health.py` | small |
| 3 | Hooks: run `.hunt/hooks/pre-commit` before `commit` | Real Git feature; about 20 lines in `cmd_commit` | small |
| 4 | `log --graph` (draw branches as `* \|`) | The most-missed `log` option | medium |
| 5 | Add `--stat` to `show` and `log -p` | Finishes the everyday set | medium |
| 6 | Rename detection in `diff`/`log` | Makes history readable | medium |
| 7 | A real Myers `diff` instead of Python's `difflib` | Matches git's hunks exactly | medium |
| 8 | `rebase -i` (pick, squash, reword, drop) | The famous one; `codehunter/replay.py` does the hard part | medium/hard |
| 9 | `worktree`, `bundle`, `format-patch` / `am` | More of Git's 160 commands | medium |
| 10 | Pack files on push and `gc` | Small pushes; real storage efficiency | hard |
| 11 | SSH remotes | `git@github.com:...` URLs | hard |
| 12 | HTTPS for the hunt server, shallow clones, and a web page to browse the files of a hosted repository | Makes the server closer to GitHub | hard |

For each: write the test first (F2), compare with real git where possible, and update the command table in `docs/REFERENCE.md`.

### F5. Make the review better (ranked, easiest first)

| # | Idea | Size |
|---|---|---|
| 1 | Merge the duplicated test set-up that `hunt scan` still lists into helpers, then run `hunt scan --fail` in GitHub Actions | small |
| 2 | Let `status` and `commit` also flag dead functions in the files you touched (it needs the project-wide pass, so cache it) | medium |
| 3 | Dead-function and unused-variable detection for JavaScript (today other languages get duplicates only) | medium |
| 4 | Post the review as a comment on the pull request through GitHub's API | medium |
| 5 | Let `review` apply a suggested helper (write the new function, replace the copies, run your tests) | hard |
| 6 | Compare models: run the same project with two Ollama models and look at where they disagree | medium |

---

## Part G: When something goes wrong

| Message / symptom | Fix |
|---|---|
| `python` is not recognized | Install Python (A1) and tick **Add to PATH**; or use `py -3` |
| `hunt needs Python 3.11 or newer` | Install a newer Python from python.org |
| `No module named 'codehunter'` | Start it as `python C:\Code-Hunter\codehunter\main.py ...` (the full path), not from a different project |
| `fatal: not a hunt repository` | Run `hunt init` first, or `cd` into your project folder. If it also says `There is a .git folder in ...`: that folder is managed by real git, so use `git` there; a test folder needs `hunt init` |
| Push to `http://localhost:8765/...` fails with `connection refused` | `hunt serve` is not running: start it in another window and leave it open |
| `Author identity unknown` / commit asks who you are | `hunt config user.name "Your Name"` and `hunt config user.email "you@example.com"` |
| Odd symbols instead of ✓ / → | Use **Windows Terminal**, or run `chcp 65001` first |
| `selftest` / `selfcheck` stage 7 skipped | No internet or GitHub blocked: not a failure. `--offline` hides the note |
| `selftest` or `selfcheck` shows `✗` | Send me the whole output |
| `error: a package CodeHunter needs is missing` when you run `review` | `python -m pip install -e ".[ai]"` (A5). `scan`, `commit` and `status` never need it |
| You do not want the `CodeHunter:` lines under `commit` or `status` | `hunt commit --no-review` for one commit, or `hunt config codehunter.review off` for the repository |
| `git push` is rejected | `git pull --rebase origin main`, then push again |
| `Remove-Item` can't delete `.hunt\objects\...` | Git marks objects read-only: `Remove-Item -Recurse -Force <folder>` |
| Running both `hunt` and real `git` on one repository on Windows shows strange changes | Real git's `core.autocrlf` rewrites line endings, codehunter does not. In that repository: `git config core.autocrlf false` |

---

## Summary: the whole thing in a few lines

```powershell
Expand-Archive "$HOME\Downloads\codehunter.zip" -DestinationPath C:\ -Force   # A2
cd C:\Code-Hunter
python -m pip install -e ".[ai]" ; hunt --version ; hunt doctor          # A4 + A5: the short command, and the model-backed review
hunt selftest                                                            # B1: proof, the whole program
cd C:\demo ; hunt init ; hunt commit -m "x"                        # C1: commit prints findings
hunt review ; hunt findings ; hunt serve                     # C3, C4: the full review and dashboard
hunt remote add origin http://localhost:8765/Isai/demo ; hunt push -u origin main   # C9: a test folder goes to YOUR server
cd C:\Code-Hunter
hunt scan --worktree                                                     # D4: the review of the files on disk
git add . ; git commit -m "feat: CodeHunter, Git plus a code reviewer"   # D3: the main project is managed by real git
git remote -v                                                            # origin = https://github.com/YOUR_USERNAME/codehunter
git push origin main                                                     # GitHub sign-in window the first time, never --force
# then: pick an idea from F4 or F5, build it (F1), test it (F2), commit, push, repeat
```
