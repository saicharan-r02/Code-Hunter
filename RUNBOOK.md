# RUNBOOK: set up, run and test CodeHunter on your laptop

This is the checklist for one question: **"does everything work on my computer?"** It goes in levels. Each level
adds one part, tells you the exact command, what a good result looks like, and what to do when it looks different.
You can stop at any level; the earlier ones are enough to use the project.

| Level | What you prove | Needs |
|---|---|---|
| 0 | The project is unpacked and `codehunter` runs | Python 3.11+ |
| 1 | The Git engine works (the 7 CodeCrafters stages and more) | nothing extra |
| 2 | `commit`, `status` and `scan` report unused code and duplicates, with no setup | nothing extra |
| 3 | The model-backed review is installed, and **`hunt selftest`** passes | `pip install` (free) |
| 4 | Reviews, "only changed files", `log --reviews`, the dashboard, automatic review, and your own server for test folders, by hand | Level 3 |
| 5 | A real local model reviews your code | Ollama (free) |
| 6 | PostgreSQL + pgvector memory, and Redis + Celery workers reviewing in parallel | Docker Desktop (free) |
| 7 | A GitHub push starts a review | a free GitHub account, a tunnel |
| 8 | The project's own 653 unit tests | Level 3 |

Everything here is free. No API key is needed anywhere (the optional hosted-model support was not added).
Commands are for **Windows PowerShell**; Mac/Linux notes are at the end.

**Honest limits.** I built and tested this on Linux. Native Windows, Docker and a real Ollama model could not be run
where I worked, which is exactly why `hunt selftest` exists: it checks all of it on *your* machine. If any
line says `FAIL`, copy the whole output and send it to me.

---

## Level 0: install and unpack

```powershell
python --version        # must say 3.11 or newer
git --version           # optional, but recommended (see below)
```

* No Python, or it says "not recognized"? Install it from <https://www.python.org/downloads/> and **tick "Add
  python.exe to PATH"**. Close and reopen PowerShell.
* **Git for Windows** (<https://git-scm.com/download/win>) is optional for CodeHunter itself. Install it anyway: it
  provides `sh` (needed to run git hooks) and the real `git`, which the self-checks use as a second opinion.

Unpack, then install the command **once**. The command is called `hunt`; pip creates it, so there is nothing to paste
into PowerShell and nothing to repeat in new windows:

```powershell
Expand-Archive -Path "$HOME\Downloads\codehunter.zip" -DestinationPath "C:\" -Force
cd C:\Code-Hunter
python -m pip install -e .
hunt --version
```

**You should see:** `hunt version 3.0.0`. Close PowerShell, open a new window, go to any other folder and run
`hunt --version` again: it must work the same. (`python -m pip install -e ".[ai]"` installs the same command plus the
optional model packages; either one is enough.)

* `hunt` "is not recognized"? Python's `Scripts` folder is not on PATH. Add it once, then reopen PowerShell:
  `$s = python -c "import sysconfig; print(sysconfig.get_path('scripts'))"; [Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path","User") + ";$s", "User")`
  Until then `python -m codehunter <command>` does the same thing from any folder.
* **Used the old name `codehunter` before?** Remove it once: `python -m pip uninstall -y codehunter`, delete the line
  `function codehunter ...` from your PowerShell profile if you added one (`notepad $PROFILE`), then install again as above.
  Your reviews in `~\.codehunter` keep working: only the command name changed.
* If PowerShell blocks scripts: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

---

## Level 1: the Git engine

```powershell
hunt selfcheck
```

This runs the 7 CodeCrafters stages the way their tester does, compares CodeHunter with real git, and checks the secret
guard. **You should see** `✓ Stage 1` to `✓ Stage 7`, then three `✓ Bonus` lines (the last one proves `.git` is left alone), and `7 of 7 stages passed`. Stage 7 (clone) needs
the internet. Offline, run `hunt selfcheck --offline`: Stage 7 shows `-` (skipped) and the last line is
`6 of 7 stages passed (1 skipped)`, which is also a pass. Without real git installed the "real git" comparisons are
skipped, which is fine.

Now use it by hand in a scratch folder:

```powershell
mkdir C:\scratch | Out-Null; cd C:\scratch
hunt init
hunt config user.name "Your Name"
hunt config user.email "you@example.com"
Set-Content hello.txt "hello"
hunt add .
hunt commit -m "first commit"
hunt log --oneline
hunt status
```

**You should see:** `Initialized empty hunt repository in C:\scratch\.hunt`, then `[main (root-commit) xxxxxxx] first commit`,
a one-line log with your message, and a clean status. hunt keeps its repository in its own `.hunt` folder and never
touches a `.git` folder. If you have real git, `git --git-dir=.hunt log --oneline` and `git --git-dir=.hunt fsck` agree
(the format inside `.hunt` is Git's, so git can read it).

Set your name once for every project (this writes hunt's own `~\.huntconfig`, never git's `~\.gitconfig`):

```powershell
hunt config --global user.name "Your Name"
hunt config --global user.email "you@example.com"
```

### Which folder does hunt use? Two kinds of project

* **hunt's own projects** (`C:\scratch`, `C:\demo`, `C:\shop`, anything you test in): hunt uses its own `.hunt` folder, as
  above. They are pushed to your own hunt server (Level 4, Test 5), never to GitHub.
* **Your main project** (`C:\Code-Hunter`, the one you push to GitHub) is managed by real **`git`**. hunt never uses its `.git`
  folder, never changes it and never pushes it. Use `git` there:

```powershell
cd C:\Code-Hunter
git status
git add .
git commit -m "your message"
git push origin main
```

  The first push opens a GitHub sign-in window (Git Credential Manager, part of Git for Windows). Never use `--force`.

If you run a repository command of hunt in `C:\Code-Hunter` (`hunt status`, say), it stops with `not a hunt repository` and
`There is a .git folder in C:\Code-Hunter. hunt does not use it and does not change it`. That is correct. These hunt
commands still work there because they need no repository: `hunt --version`, `hunt doctor`, `hunt selftest`,
`hunt selfcheck`, `hunt scan --worktree`.

If an older version of hunt left things behind, clean them once:

```powershell
Remove-Item -Recurse -Force C:\Code-Hunter\.hunt -ErrorAction SilentlyContinue      # made by `hunt adopt` or `hunt init` in that folder
Remove-Item "$env:USERPROFILE\.codehunter\git-folders.txt" -ErrorAction SilentlyContinue   # list written by `hunt use-git` (fix6)
hunt forget --all                                                                    # only if C:\Code-Hunter shows on the dashboard
```

(`hunt forget --all` takes **every** repository off the dashboard; your files and commits are not touched.)

---

## Level 2: the review inside `commit`, `status` and `scan`, with nothing extra installed

Make a small project that has one of everything CodeHunter looks for. Paste this whole block:

```powershell
mkdir C:\demo | Out-Null; cd C:\demo
$a = @'
import os


def total(rows, tax):
    unused_total = 0
    subtotal = 0
    for row in rows:
        subtotal += row.price * row.qty
    if subtotal > 100:
        subtotal -= 10
    return subtotal * (1 + tax)
'@
$b = @'
def cost(items, vat):
    amount = 0
    for item in items:
        amount += item.price * item.qty
    if amount > 100:
        amount -= 10
    return amount * (1 + vat)


print(cost([], 0.2))
'@
$c = @'
def solo():
    return 1


print(solo())
'@
[System.IO.File]::WriteAllText("C:\demo\a.py", $a)
[System.IO.File]::WriteAllText("C:\demo\b.py", $b)
[System.IO.File]::WriteAllText("C:\demo\c.py", $c)
hunt init
hunt config user.name "Your Name"
hunt config user.email "you@example.com"
hunt add .
hunt commit -m "demo project"
hunt scan
```

**You should see** first the ordinary commit lines, with CodeHunter's instant check printed under them (the commit id
differs; this is the review working *inside* `commit`):

```
[main (root-commit) bc8120d] demo project
 3 files changed, 28 insertions(+)
 create mode 100644 a.py
 create mode 100644 b.py
 create mode 100644 c.py
CodeHunter: 2 findings in the 3 files you changed
  a.py:1     unused-import    `os` is imported but never used
  a.py:5     unused-variable  `unused_total` is assigned in `total()` but never used
  `hunt review` checks the whole project: dead functions, duplicated code and helper suggestions.
```

and then, from `scan`, which looks at the whole project and so also finds the dead function and the duplicate:

```
CodeHunter quick scan of 3 files (commit HEAD); offline: no database, no model
  a.py:5     unused-variable  `unused_total` is assigned in `total()` but never used  [high]
  a.py:1     unused-import    `os` is imported but never used  [high]
  a.py:4     dead-function    `total` is never called, imported or referenced anywhere ...  [medium]
  duplicate        6 lines x2: a.py:6-11, b.py:2-7
3 findings, 1 duplicate groups.  `hunt review` adds the model, memory and helper-function suggestions.
```

What each line means: `a.py` has an import nobody uses, a variable nobody reads, and a function nobody calls;
the body of `total()` is copied (with different names) into `b.py`. If your output lists those, the analysis engine
works. (`scan` reads the latest *commit*; add `--worktree` to include uncommitted edits.)

Two more quick checks of the same idea. `hunt status` after you create an unused import in a new file prints the
finding under the usual Git sections, and `hunt commit --no-review` skips the instant check for one commit:

```powershell
[System.IO.File]::WriteAllText("C:\demo\d.py", "import json`n")
hunt status          # ends with: CodeHunter: 1 finding in the 1 file you are changing  /  d.py:1  unused-import ...
Remove-Item d.py
```

---

## Level 3: install the model-backed review, then run the self-test

```powershell
cd C:\Code-Hunter
python -m pip install -e ".[ai]"
hunt doctor
```

`doctor` prints `[ok]` or `[--]` for every part with the exact fix beside each `[--]`. Right now the Python packages
and the database should be `[ok]`; Redis, workers and Ollama will say `[--]`, which is normal: they are optional.

Now the main test:

```powershell
hunt selftest
```

It builds a throw-away project **with CodeHunter**, writes its files the way Windows tools do (one with a byte-order mark,
one with CRLF line endings), and checks the whole chain. It touches none of your files and deletes itself.
**A healthy laptop with nothing optional installed prints:**

```
CodeHunter selftest: builds a temporary project with CodeHunter and checks the whole program on this computer.
Python 3.13.x; temporary folder C:\Users\you\AppData\Local\Temp\codehunter-selftest-xxxx

 The Git engine
  ✓    the 7 stages             6 of 7 stages passed (1 skipped); stage 7 (the clone) needs the internet: `hunt selfcheck` includes it
  ✓    init, add, commit, log   3 files committed as 300be42 (one with a byte-order mark, one with CRLF, as Windows tools write them)
  ✓    real git agrees          `git fsck --strict` is clean and real git reads the same commit id

 Review, inside the Git commands (no model and no database server needed)
  ✓    commit and status        `commit` and `status` report findings in the files you change, with no setup
  ✓    packages                 LangChain and LangGraph are installed
  ✓    scan                     3 findings and 1 duplicate group, as planted
  ✓    review + helper function 3 files reviewed in 0.2s: 4 findings; helper `compute_result` compiles
  ✓    log and show             `log --reviews` and `show` read the review back from the commit's own history
  ✓    nothing changed          0 of 3 files reviewed again, all 3 reused from the last review
  ✓    one file changed         changed 1 of 3 files: 1 reviewed, 2 reused. Only what changed was reviewed
  ✓    fixing a finding         fixed a.py: its unused-import and unused-variable findings are gone (2 file(s) reviewed)
  ✓    auto on / off            install/remove works, and codehunter runs a post-commit hook after `commit`
  ✓    dashboard + webhook      dashboard, API and webhook answered on port 42219; unsigned and foreign requests were refused
  ✓    your own server          pushed the project to hunt's own server (port 43419), cloned it back: same commit 300be42; no GitHub involved

 Optional parts (your real settings; skipped when not set up)
  -    real Ollama model        Ollama is not running, so reviews use the built-in rules. For a real model: install Ollama, then ...
  -    Redis + workers          Redis is not running at redis://localhost:6379/0, so reviews run in threads. To test the queue: ...
  -    PostgreSQL + pgvector    using SQLite, the default. To test PostgreSQL + pgvector set CODEHUNTER_DATABASE_URL (see the RUNBOOK)

14 passed, 3 skipped, 0 failed in 11s.
Everything that could be checked on this computer works. Skipped parts are optional.
```

What each check proves:

| Check | What it proves |
|---|---|
| the 7 stages | the CodeCrafters stages pass (`hunt selfcheck --offline`; the clone needs the internet) |
| init, add, commit, log | the Git layer runs under your Python |
| real git agrees | `git fsck --strict` accepts what CodeHunter wrote, and both read the same commit id (skipped if git is absent) |
| commit and status | `commit` prints the findings of the files it changed, and `status` those of changed and new files, with no setup |
| packages | LangChain and LangGraph, the agent's framework, can be imported |
| scan | unused import, unused variable, dead function and a duplicate are all found |
| review + helper function | the full review runs; the duplicate gets a helper function that compiles |
| log and show | `log --reviews` and `show` read the review back from the commit's own history |
| nothing changed | a second review of the same commit re-reviews **0** files (the "only changed files" promise) |
| one file changed | change 1 file, commit: exactly **1** file is reviewed and 2 are reused |
| fixing a finding | after you fix a problem, it disappears from the report |
| auto on / off | the post-commit hook installs and removes, and CodeHunter runs it after `commit` (needs `sh`; Git for Windows has it) |
| dashboard + webhook | the web dashboard and API answer; an unsigned or foreign request is refused |
| your own server | the sample project is pushed to hunt's own server (`hunt serve`) and cloned back with the same commit id, with no GitHub involved |

Read the result like this: **`0 failed` means everything that could be checked here works.** `skip` is not a failure
(that part is not set up). A `FAIL` line says what went wrong; the usual ones are in "When something is different"
at the end. `hunt selftest --quick` skips the optional section; `--keep` keeps the temporary project so you can look
at it (its folder is printed).

---

## Level 4: use it by hand

In the demo project from Level 2:

```powershell
cd C:\demo
hunt review --code
```

**You should see** `3 of 3 files need a review`, a progress line, then the report: the three findings marked
`[confirmed]` or `[unverified]`, and under *Duplicated code* a suggested helper:

```
  6 lines x2  a.py:6-11, b.py:2-7  [confirmed]
      suggested helper: compute_result(rows, tax)   (rules, verified to compile)
        def compute_result(rows, tax):
            subtotal = 0
            ...
      replace a.py:6-11 with:
            return compute_result(rows, tax)
      replace b.py:2-7 with:
            return compute_result(items, vat)
```

**Test 1: nothing changed means nothing is reviewed.**

```powershell
hunt review
```

Expect `0 of 3 files need a review (3 reused from the last review)` and the line `no new run was added`: it shows the
review that is already there instead of adding a copy of it to the dashboard; the list under it starts with `Saved review ...` (nothing is reviewed again).
(`hunt review --force` reviews everything again on purpose.)

**Test 2: change one file and only that file is reviewed.**

```powershell
Add-Content c.py "`n# a small edit"
hunt commit -am "change c.py"
hunt review
```

Expect `1 of 3 files need a review (2 reused from the last review)`.
(The commit also prints CodeHunter's instant check; `c.py` has nothing to report, so it prints nothing extra.)

**Test 3: the dashboard.**

```powershell
hunt serve
```

The window prints `CodeHunter dashboard: http://localhost:8765` and then stays quiet: that is normal, it is running.
Open that address in your browser. You should see your repository, its runs, the files with their findings, the
duplicate group with a before/after view, and a **Review now** button. Stop it with Ctrl+C. (Windows may ask whether to
allow Python through the firewall: allow it on private networks only.) Port busy? `hunt serve --port 8766`.
To take a repository off the dashboard again, go into its folder and run `hunt forget` (your files and commits are not touched).

**Test 3b: the review is part of the history.** After the reviews above:

```powershell
hunt log --reviews        # under each reviewed commit: CodeHunter: 4 findings (1 dead-function, 1 duplicate, ...)
hunt show                 # the commit and its diff, ending with: CodeHunter review: 4 findings (...)
```

Commits that were never reviewed print exactly what plain `log` and `show` print.

**Test 4: review after every commit, automatically.**

```powershell
hunt auto on
Add-Content c.py "`n# another edit"
hunt commit -am "edit again"
Start-Sleep 5
hunt reviews
```

The commit returns at once and a background review starts. After a few seconds `hunt reviews` lists a new review of
that commit. `hunt auto off` stops it. (It uses a git hook, which needs `sh` from Git for Windows.)

**Test 5: your own server, so test folders never go to GitHub.** `hunt serve` also hosts repositories. In one window:

```powershell
hunt serve
```

Leave it open. In a second window, push the demo project to it:

```powershell
cd C:\demo
hunt remote add origin http://localhost:8765/Isai/demo
hunt push -u origin main
hunt status
hunt remote -v
hunt host list
```

**You should see** `* [new branch]      main -> main` from the push (the first push creates the repository `Isai/demo`),
`Your branch is up to date with 'origin/main'` from `status`, the address `http://localhost:8765/Isai/demo` (never
github.com) from `remote -v`, and `Isai/demo` in the list. Open the dashboard and select **Your server** (next to
*Reviews*): the repository, its newest commit and the push you just made. Click `Isai/demo` for its own page (branches,
commands to clone it). A repository that is still empty, such as one made with **New repository**, opens a page with every
setup step and a Copy button for each. Projects you reviewed but did not push yet are listed under *Not on your server yet*,
with a button that creates the repository for them.

Now clone it into a new folder, to prove the history came through:

```powershell
cd C:\
hunt clone http://localhost:8765/Isai/demo C:\demo-copy
cd C:\demo-copy
hunt log --oneline
```

(`hunt adopt http://localhost:8765/Isai/demo` does the same for a folder that already has the files.) Do the same for
`C:\shop` with `Isai/shop`. If you have real git, it can use the same address: `git clone http://localhost:8765/Isai/demo C:\demo-git`.
The repositories are kept in `~\.codehunter\hosted`. To delete one: `hunt host delete Isai/demo`.

---

## Level 5: a real local model (Ollama)

1. Install Ollama from <https://ollama.com/download> (Windows installer; it runs in the background).
2. In PowerShell:

```powershell
ollama pull qwen2.5-coder:7b        # the reviewer, a download of roughly 4.7 GB; wants about 8 GB of free memory
ollama pull nomic-embed-text        # turns code into numbers for the memory, roughly 0.3 GB
hunt doctor                   # Ollama should now say [ok]
hunt selftest
```

Low on memory? Use the smaller reviewer: `ollama pull qwen2.5-coder:3b`, then
`$env:CODEHUNTER_CHAT_MODEL = "qwen2.5-coder:3b"` in the same window.

**You should see** the `real Ollama model` line turn into
`✓    real Ollama model   3 files reviewed by model:qwen2.5-coder:7b (embeddings: ollama) in 40s: N confirmed, M dismissed`
(your numbers and time will differ; the confirmed/dismissed split is the model's opinion, so it can vary from run to run).
If it adds `; K judgement(s) fell back to the rules`, the model gave an answer CodeHunter could not read for K findings
and the rule-based verdict was used for them. On a CPU-only laptop this one can take a few minutes. In `hunt review` the header now says
`reviewer: model:qwen2.5-coder:7b`: the model decides whether each finding is real and words the explanation; the rules
still write the helper function and check that it compiles. CodeHunter refuses a model server that is not on your
computer or private network, so nothing is sent to an outside service.

A model can be wrong. A small one (`qwen2.5-coder:3b`) once called all three planted problems of the demo false alarms,
while `qwen2.5:7b` confirmed them. So for an unused import or an unused variable (facts read from the code) a model can
only mark the finding `[unverified]`, with its reason; it cannot remove it. Use the biggest model your memory allows.
`hunt findings --all` shows what was dismissed and why.

What I could not check is **how good a real model's judgement is** on your code. Look at a few `confirmed` and
`dismissed` findings in the dashboard and judge for yourself.

---

## Level 6: PostgreSQL + pgvector, and Redis with workers

Install **Docker Desktop** (<https://www.docker.com/products/docker-desktop/>), start it, then:

```powershell
docker run -d --name ch-pg -p 5432:5432 -e POSTGRES_USER=hunter -e POSTGRES_PASSWORD=hunter -e POSTGRES_DB=codehunter pgvector/pgvector:pg16
docker run -d --name ch-redis -p 6379:6379 redis:7-alpine
Start-Sleep 10           # give PostgreSQL a few seconds to start
$env:CODEHUNTER_DATABASE_URL = "postgresql://hunter:hunter@localhost:5432/codehunter"
hunt doctor        # the memory database now says postgres; Redis answers
```

Port 5432 or 6379 already taken (you have PostgreSQL or Redis installed)? Change the left number, for example
`-p 5433:5432`, and use the same number in the URL.

Start a worker and **leave that window open**; run the next commands in a second PowerShell window (set the same
`$env:CODEHUNTER_DATABASE_URL` there too, and in the worker's window before starting it):

```powershell
hunt worker                      # window 1 (on Windows it uses threads automatically)
hunt selftest                    # window 2
```

**You should see** both lines pass:

```
  ✓    Redis + workers          3 files went through Redis to 1 worker(s) (codehunter@YOURPC) in 3s
  ✓    PostgreSQL + pgvector    3 files reviewed in PostgreSQL; 2 code pieces stored as pgvector embeddings
```

Workers and the review command must use **the same** `CODEHUNTER_DATABASE_URL`; if the Redis line fails with a
timeout, that is the first thing to check. The selftest removes its own temporary rows from your database afterwards.
Start more workers (more windows) to review more files at once; in my Linux sandbox 4 workers were about 2.5x faster than
one thread on a batch of files; on yours it depends on your hardware and (with a real model) on how much memory Ollama has.

If a worker is killed while it works, its file is done again by another worker. In the rare case that Redis loses a task
(the worker died in the moment Redis handed it over), hunt notices after about 20 seconds that Redis holds nothing but a file
has no review, and sends that file again. You do not need to do anything; `CODEHUNTER_LOST_CHECK_SECONDS` (default 10) sets
how often it looks.

To run the whole stack (Postgres, Redis, Ollama, dashboard, workers) in one go instead: `docker compose up -d --build`
(see the README). Docker compose has accounts: open http://localhost:8765, sign up, then `hunt login http://localhost:8765`
(see [DEPLOY.md](DEPLOY.md)). Leave `CODEHUNTER_SIGNUP_CODE=` empty while only you use it.

---

## Level 7: reviews on every GitHub push (optional)

You need the project on GitHub (GUIDE.md Part D) and a way for GitHub to reach your laptop (a tunnel such as
`cloudflared tunnel --url http://localhost:8765` or `ngrok http 8765`).

```powershell
cd C:\demo
hunt watch . --remote YOUR_USERNAME/YOUR_REPO
$env:CODEHUNTER_WEBHOOK_SECRET = "a-long-random-string"
hunt serve
```

In GitHub: your repository, Settings, Webhooks, Add webhook: Payload URL `https://<tunnel address>/webhook/github`,
Content type `application/json`, the same secret, "Just the push event". After you push to that GitHub repository, the dashboard shows a new
review of the pushed commit.

**Test the webhook without GitHub** (this sends a correctly signed "ping" to your own server; a wrong secret must be
refused):

```powershell
$secret = "a-long-random-string"
$body = '{"zen":"test"}'
$hmac = New-Object System.Security.Cryptography.HMACSHA256
$hmac.Key = [Text.Encoding]::UTF8.GetBytes($secret)
$sig = "sha256=" + (($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($body)) | ForEach-Object { $_.ToString("x2") }) -join "")
Invoke-RestMethod -Method Post -Uri http://localhost:8765/webhook/github -Body $body -ContentType "application/json" -Headers @{ "X-GitHub-Event" = "ping"; "X-Hub-Signature-256" = $sig }
```

**You should see** a small table with `status` over `pong`. Change one letter of `$sig` and it must answer **401** (PowerShell shows an error:
that is the pass). `hunt selftest` checks the same signature rule automatically.

---

## Level 8: the project's own unit tests (653 of them)

```powershell
cd C:\Code-Hunter
python -m unittest discover -s tests
```

It takes about 13 minutes on Linux. **You should see** `OK` at the end, possibly with `(skipped=N)`: tests that need
PostgreSQL, Redis or the internet skip themselves when those are missing. `FAILED` means a real difference: copy the first
failure and send it to me.

I wrote and ran these on Linux (Python 3.11, 3.13 and 3.14, all passing). **They have not run on native Windows.** Some
tests start `sh` scripts or use Unix-only features, so a few failures there would not surprise me, and each one is
worth reporting. A faster Windows-specific subset:

```powershell
python -m unittest discover -s tests -p "test_windows.py"
```

For a quick, meaningful check without the long run, `hunt selftest` (Level 3, which includes the 7 stages) is the
one command to trust. The repository also has a GitHub Actions file (`.github/workflows/ci.yml`) that runs the tests on
Linux, macOS and Windows every time you push; I could not run it either, so its first result is a real test.

---

## The final checklist

Tick these off. If every line passes, the combined project works on your laptop.

| # | Command | A pass looks like |
|---|---|---|
| 1 | `hunt --version` | `hunt version 3.0.0` |
| 2 | `hunt selfcheck` | `7 of 7 stages passed` |
| 3 | commit the demo, then `hunt scan` | `commit` prints `CodeHunter: 2 findings ...`; `scan` says 3 findings, 1 duplicate group |
| 4 | `hunt selftest` | `0 failed` |
| 5 | `hunt review` twice | second one: `0 of 3 files need a review` and `no new run was added` (the dashboard keeps one row) |
| 6 | change a file, commit, `hunt review` | `1 of 3 files need a review` |
| 7 | `hunt serve`, open the address | the home page opens; **Reviews** shows runs and findings; **Your server** lists the pushed repositories |
| 7b | in `C:\demo`: `hunt remote add origin http://localhost:8765/Isai/demo`, `hunt push -u origin main` | `* [new branch] main -> main`, then `hunt status` says `up to date with 'origin/main'` |
| 7c | click the pushed repository on **Your server** | you see its **3D map** and history slider, **Files**, and **Changes** with the code checks |
| 8 | `hunt auto on`, commit | a review of that commit appears in `hunt reviews`; `hunt log --reviews` shows it under the commit |
| 9 | Ollama running, `hunt selftest` | `real Ollama model` line is `✓` |
| 10 | Docker Postgres + Redis + `hunt worker`, `hunt selftest` | the `Redis + workers` and `PostgreSQL + pgvector` lines are `✓` |
| 11 | the signed-ping snippet | `pong`; a wrong signature gives 401 |
| 12 | `python -m unittest discover -s tests` | `OK` |

## When something is different

| You see | Why | Fix |
|---|---|---|
| `python` or `hunt` "is not recognized" | Python is not on PATH, or `hunt` was never installed, or Python's `Scripts` folder is not on PATH | reinstall Python with "Add to PATH"; run `python -m pip install -e .` in the project folder; see Level 0 |
| `selftest` line `packages` says `missing: langgraph...` | the AI packages are not installed | `python -m pip install -e ".[ai]"` (inside a CodeCrafters checkout: `python -m pip install langchain-core langgraph langchain-ollama "celery[redis]" redis "psycopg[binary]"`) |
| `auto on / off` skipped: "needs `sh`" | no Git for Windows | install it from git-scm.com. CodeHunter finds Git's `sh.exe` itself (no PATH change needed) |
| `real git agrees` skipped | real git not installed | optional; installing it enables the cross-check |
| `Redis + workers` skipped: "Redis is not running" | optional | Level 6 |
| it fails with a timeout | the worker is on a different database | start the worker and the selftest with the same `CODEHUNTER_DATABASE_URL` and `CODEHUNTER_HOME` |
| `PostgreSQL + pgvector` fails: "extension vector" | you used plain `postgres`, not the pgvector image | use `pgvector/pgvector:pg16` as shown |
| `real Ollama model` skipped: "not downloaded" | the model is not pulled | the `ollama pull` line it prints |
| "refused: model server is not local" | `CODEHUNTER_OLLAMA_URL` points elsewhere | point it at `http://localhost:11434`, or set `CODEHUNTER_ALLOW_REMOTE=1` on purpose |
| the dashboard window shows nothing | normal: it only prints one line at the start | open the address it printed |
| webhook answers 401 | the secret differs from the one on the server | use the same `CODEHUNTER_WEBHOOK_SECRET` on both sides |
| `not a hunt repository` and a line `There is a .git folder in ...` | hunt never uses `.git`; that folder is managed by real git | main project: use `git` there; to start hunt from a remote copy: `hunt adopt <url>`; a new hunt project: `hunt init` |
| push to `http://localhost:8765/...` says `connection refused` | `hunt serve` is not running | start it in another window and leave it open |
| push to your server says `sign in with: hunt login ...` or `401` | the server has accounts (docker compose) | run `hunt login http://localhost:8765` |
| push to a `hunt serve` started with `CODEHUNTER_API_TOKEN` says `401` | it wants that token | set `$env:CODEHUNTER_TOKEN` to the same value in the pushing window |
| push to your server says `rejected` (non-fast-forward) | the server keeps history safe: someone pushed first | `hunt pull`, then push again (never needed to force) |
| a Python file shows no findings and a parse error | the file is not valid Python 3 | fix the syntax; the error names the line |

Send me anything unexpected as **the full text of the command's output**, plus `python --version` and which
level you were on.

## Mac and Linux

The same commands work; `python3 -m pip install -e .` creates the `hunt` command there too (or use `./bin/hunt`, or `python3 codehunter/main.py`), `export NAME=value`
instead of `$env:NAME = "value"`, `python3 -m pip install -e ".[ai]"`, and `redis-server` can be installed with
your package manager instead of Docker.
