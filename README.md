# CodeHunter

**A Git written from scratch in Python that reviews your code as you commit it.**

One program, one package (`codehunter/`), one command (`hunt`). It finds unused variables, dead functions and
duplicated code, and writes the helper function that would replace each duplicate. And because it *is* the version
control system, it knows exactly which files a commit changed, so it only ever re-reviews those.

It started as the [CodeCrafters "Build your own Git"](https://codecrafters.io/challenges/git) challenge and grew into a
byte-compatible Git (77 commands, about 14,000 lines of Python) with the code reviewer built into the same engine.

## Why it is one program

Git names every file by the hash of its content (the *blob id*). That hash is also the perfect cache key for a code
review: same id, same content, nothing to do. A reviewer bolted on from outside has to ask Git which files changed;
CodeHunter reads its own object database, so the answer is already there.

```
 you type                       one engine                                   what you get
 ─────────                      ──────────                                   ────────────
 commit ─────────────►  objects (blob ids) ──► instant per-file check ──►  findings printed under the commit
 status ─────────────►  index / work tree  ──► instant per-file check ──►  findings printed under the status
 review ─────────────►  commit vs last review (by blob id): changed files only
                         ├─ analyse + embed the new blobs ──► memory (PostgreSQL + pgvector, or SQLite)
                         └─ one task per changed file ──► Redis queue ──► Celery workers ──► LangGraph agent (local model)
 log --reviews / show ◄─ reviews filed under the commit they checked ◄── dashboard (React): serve
```

A real session (nothing edited):

```
$ hunt init && hunt add . && hunt commit -m "demo project"
[main (root-commit) bc8120d] demo project
 3 files changed, 28 insertions(+)
 create mode 100644 a.py
 create mode 100644 b.py
 create mode 100644 c.py
CodeHunter: 2 findings in the 3 files you changed
  a.py:1     unused-import    `os` is imported but never used
  a.py:5     unused-variable  `unused_total` is assigned in `total()` but never used
  `hunt review` checks the whole project: dead functions, duplicated code and helper suggestions.

$ hunt review --code
run 2db1ccfa205d: 3 of 3 files need a review (0 reused from the last review); executor: inline - no Redis ...
...
Duplicated code
  6 lines x2  a.py:6-11, b.py:2-7  [confirmed]
      suggested helper: compute_result(rows, tax)   (rules, verified to compile)
        def compute_result(rows, tax):
            ...

$ hunt review                       # nothing changed since the last review
run 2db1ccfa205d: 0 of 3 files need a review (3 reused from the last review); executor: none - nothing has changed since this commit was reviewed
no new run was added: this is the review of commit bc8120d that is already in the list (use `hunt review --force` to review every file again)

$ hunt log --reviews
commit bc8120d1dd8d...
    demo project
    CodeHunter: 4 findings (1 dead-function, 1 duplicate, 1 unused-import, 1 unused-variable), run 2db1ccfa205d
```

## Its own folder: `.hunt`, and never `.git`

hunt is its own program, so it keeps its repository in its own folder, **`.hunt`**. It never reads, writes or lists a
`.git` folder. The two never mix:

| | hunt's projects (tests, samples, anything you try) | your main project (`C:\Code-Hunter`, pushed to GitHub) |
|---|---|---|
| Managed by | **hunt** (`hunt init`, `hunt commit`, ...) | **real git** (`git add`, `git commit`, `git push`) |
| Repository folder | `.hunt` | `.git` |
| Where it is pushed | the hunt server (`hunt serve`), on your computer | GitHub |
| Settings for you | `~/.huntconfig` (`hunt config --global`) | `~/.gitconfig` (git's own) |

* **A hunt project** (`C:\demo`, `C:\shop`, anything you test in): `hunt init` makes `.hunt`. Nothing about it touches
  `.git` or github.com. Push it to your own hunt server instead (next section).
* **The main Code-Hunter folder** is a normal git project. Use plain `git` there. Do not run hunt commands in it: hunt
  answers "not a hunt repository" and changes nothing, because that folder has a `.git` and no `.hunt`.
* **Start hunt on files that already have a remote copy** (keeps your files as they are): `hunt adopt <url>` makes `.hunt`,
  downloads the history, stages that commit and changes none of your files. `<url>` is a hunt server address
  (`hunt adopt http://localhost:8765/Isai/demo`) or a GitHub address. It never reads the `.git` next to it.
* `.huntignore` is read after `.gitignore` in each folder, so it wins (it can un-ignore a file).
* **Real git can read `.hunt` too, if you want a second opinion**: `git --git-dir=.hunt log`.
* `CODEHUNTER_REPO_DIR=.git` exists only for the CodeCrafters tester (`your_program.sh` sets it) and for the old tests that
  compare hunt with real git. You never need it. Only `.hunt` and `.git` are accepted.
* Neither `.hunt` nor `.git` is ever added to a commit, reviewed or checked out.

## Your own server: hunt as a small GitHub

`hunt serve` is not only the dashboard. It also **hosts repositories**, so test folders have a remote that is not
GitHub. It speaks Git's smart HTTP protocol, written in Python (no git program is run), so hunt and real `git` can both
push to it, clone from it and pull from it.

```powershell
hunt serve                                          # leave this window open (dashboard + server on port 8765)
```

In a test folder, in a second window:

```powershell
hunt remote add origin http://localhost:8765/Isai/demo
hunt push -u origin main                            # the first push creates the repository: Isai/demo
hunt status                                         # Your branch is up to date with 'origin/main'
hunt clone http://localhost:8765/Isai/demo C:\demo-copy   # a new folder with the whole history
hunt host list                                      # the repositories on this server (also: create, delete)
```

The dashboard has a **Your server** page (the button next to *Reviews*), like the account page on GitHub: every repository,
its latest commit and the newest pushes. Click a repository to open its own page. An empty repository shows the full
setup steps (go to the folder, `hunt init`, your name, `hunt add .`, `hunt commit`, `hunt remote add origin`, `hunt push -u`,
`hunt status`), each with a Copy button, like GitHub's "Quick setup". A repository with commits shows its branches and the
commands to clone it or connect a folder. A list called *Not on your server yet* shows the projects from the Reviews
page that have nothing pushed here, and one button creates the repository for them. The **New repository** form creates
an empty one and opens its setup steps.

* **Address**: `http://localhost:8765/<owner>/<name>`. Owner and name use letters, digits, `.`, `_` and `-`.
  A `.git` ending on the name is ignored. It is plain `http`: `https` needs a certificate, which hunt does not make, and
  `https://Code-Hunter/...` is not a real address on your computer. To get a friendlier name, add `127.0.0.1 code-hunter` to
  your hosts file and start the server with `CODEHUNTER_ALLOWED_HOSTS=code-hunter`; then `http://code-hunter:8765/Isai/demo` works.
* **Where it keeps them**: `~/.codehunter/hosted/<owner>/<name>` (change it with `CODEHUNTER_HOSTED_DIR`). Each one is an
  ordinary hunt repository, so `git --git-dir=<that folder>/.hunt fsck --strict` works on it.
* **Safe by default**: a push that would rewrite history (non-fast-forward, or a moved tag) is refused, a pack with
  missing objects is refused, and the default branch cannot be deleted. `CODEHUNTER_HOST_ALLOW_FORCE=1` allows forced pushes.
  `CODEHUNTER_MAX_PUSH_MB` (default 200) limits the size of a push.
* **Token**: with `CODEHUNTER_API_TOKEN` set, git and hunt must send it as the password (any user name works), for
  example `$env:CODEHUNTER_TOKEN = "<that token>"` in the window that pushes. Without a token the server only listens on
  this computer (127.0.0.1); `hunt serve --host 0.0.0.0` is refused unless a token is set.
* Shallow clones (`--depth`) and partial clones are not supported by the server; real git says so clearly.

## Get started

```sh
python codehunter/main.py --version          # any OS: Windows PowerShell, macOS, Linux (Python 3.11 or newer)
python codehunter/main.py selftest --quick   # builds a throw-away project and proves the whole program works here
python codehunter/main.py --help             # every command, grouped
```

The short command is **`hunt`** (`hunt commit`, `hunt status`, `hunt review`, like `git` but with the review built in).
Install it once with `python -m pip install -e .` from the project folder: pip creates a real `hunt` command that works
in every folder and every new window. Without installing, use the launchers `bin/hunt <command>` (macOS/Linux) and
`bin\hunt.cmd <command>` (Windows), `python -m codehunter <command>`, or `./your_program.sh <command>` (what CodeCrafters runs).

* **[RUNBOOK.md](RUNBOOK.md)**: set up, run and test everything on your own computer, level by level, with what each
  command should print. Start here.
* **[GUIDE.md](GUIDE.md)**: from unpacking the project to your own GitHub repository, and then making it bigger.

Nothing but the standard library is needed for the Git engine, `scan`, and the instant check inside `commit` and
`status`. The model-backed review adds LangChain, LangGraph, Celery, Redis and psycopg:
`python -m pip install -e ".[ai]"`, then `hunt doctor` tells you what is and is not ready.

## What the review does

It reports **unused variables and imports**, **dead functions** (never called, imported or referenced anywhere in the
project; public ones are marked as lower confidence), and **duplicated blocks** (token-normalised, so renamed variables
and changed numbers still match). For each Python duplicate it proposes a helper: a deterministic anti-unification step
finds what differs between the copies, turns those places into parameters, and the result is checked to compile before
it is shown. The model decides whether a finding is real, picks a better name and writes the explanation.

Two levels, so the check is never in your way:

| Level | Runs | Looks at | Needs |
|---|---|---|---|
| **Instant check** | inside `commit` and `status` (switch off: `--no-review`, or `hunt config codehunter.review off`) | the files the change touches: unused imports and variables | nothing; milliseconds; never blocks a commit |
| **Full review** | `hunt review`, `hunt auto on` (after every commit), a GitHub push webhook | the whole project: dead functions, duplicates, helper suggestions, the model's verdicts | `.[ai]`; a local model is optional |

| What the project needed | Where it is | How it works |
|---|---|---|
| **A LangChain + LangGraph agent on local models** | `agent.py`, `llm.py` | One LangGraph graph per file: `load → static → retrieve → judge → suggest → finish`, skipping judge/suggest when nothing needs a verdict. LangChain's `ChatOllama` and `OllamaEmbeddings` talk to a local Ollama server. A model server that is not on this machine or a private network is **refused** (`CODEHUNTER_ALLOW_REMOTE=1` overrides), so no code leaves your machine. Without Ollama, a rule-based reviewer answers instead and says so. |
| **Memory (RAG) in PostgreSQL + pgvector** | `chunks.py`, `embeddings.py`, `store.py` | Code is split into function-sized chunks, embedded, and stored as `vector(N)` with `<=>` similarity search. When the agent reviews a file it retrieves the nearest chunks from *other* files; high-similarity neighbours are how near-duplicates are found. SQLite is the zero-setup default and behaves the same. |
| **Incremental indexing** | `indexer.py`, `pipeline.py` | A commit is compared with the last indexed one by blob id: added, modified, renamed, removed, unchanged. Only new blobs are analysed and embedded. Unchanged files are reviewed again only if what the *project* says about them changed (for example the only caller of one of their functions was deleted). |
| **Redis queue + Celery workers** | `celery_app.py`, `tasks.py` | Each file's review is one Celery task; any number of workers run them at once. A worker killed mid-task has its task redelivered (`acks_late`). If Redis itself loses a task (a worker killed in the one moment between Redis handing it over and the worker writing it down), a small guard notices that a file has no review while Redis holds nothing, and sends that file again; a run therefore never waits for ever for one file. With no Redis or worker running, the same work runs on a thread pool, so nothing is mandatory. |
| **React.js interface** | `server.py`, `web/` | A dashboard (React 19, built with Vite and shipped already built, so Node.js is not needed) served by `hunt serve`: a map of the project (one tile per file, pink where there are findings, lines joining repeated code), runs, findings per file with coloured code, the duplicate groups with the suggested helper, light and dark themes. |
| **What starts a review** | `triggers.py`, `hooks.py` | **No webhook is required.** Pick any: `hunt review` by hand, `hunt auto on` (a `post-commit` hook that starts a background review after every commit), or a GitHub push webhook (`POST /webhook/github`, HMAC-SHA256 checked). |

### Commands

`hunt --help` lists all 75, grouped the way you meet them:

| Group | Commands |
|---|---|
| **Everyday Git** | `init` · `clone` · `adopt` · `add` · `commit` (`-a`, `--amend`, `--allow-empty`, `-F`, `--no-guard`, `--no-review`) · `status` · `diff` · `log` · `show` · `branch` · `switch` · `checkout` · `restore` · `reset` · `rm` · `mv` · `merge` · `rebase` · `cherry-pick` · `revert` · `stash` · `tag` · `describe` · `blame` · `grep` · `bisect` · `clean` · `shortlog` · `reflog` · `archive` · `config` |
| **Remotes** | `remote` · `fetch` · `pull` · `push` · `ls-remote` · `host` (list, create, delete the repositories on your hunt server) |
| **Code review** | `scan` · `review` · `findings` · `reviews` · `index` · `watch` · `auto` · `serve` · `worker` · `doctor` · `selftest` |
| **Project tools** | `guard` · `todo` · `tree` · `loc` · `changelog` · `release` · `recap` · `hotspots` · `health` · `undo` · `stats` · `selfcheck` · `version` |
| **Plumbing** | `cat-file` · `hash-object` · `ls-tree` · `write-tree` · `commit-tree` · `ls-files` · `rev-parse` · `show-ref` · `symbolic-ref` · `update-ref` · `count-objects` · `check-ignore` · `fsck` · `rev-list` · `merge-base` |

`log` filters: `--oneline`, `--format/--pretty`, `-n`, `--all`, `--decorate`, `--author`, `--grep`, `-i`,
`--since/--after`, `--until/--before`, `--merges`, `--no-merges`, and **`--reviews`** (what each commit's review found).
As in git, repeated `--author`/`--grep` are alternatives, different filters must all match, and `-n` counts matching
commits only.

| Review command | What it does |
|---|---|
| `hunt scan` | Quick offline scan of the latest commit (`--worktree` for uncommitted files). No database, no model. `--fail` exits 1 when something is found (for CI), `--json` for tools. |
| `hunt review` | Index the commit and review the files that changed; prints findings and suggested helpers (`--code` shows them in full). `--force` reviews everything, `--executor celery|inline`. |
| `hunt findings` / `reviews` | Print the latest review again / list the reviews so far and what the memory holds. |
| `hunt serve` | Dashboard, JSON API, **your own Git server** (`http://127.0.0.1:8765/<owner>/<name>`) and the GitHub webhook (this computer only unless `--host` and `CODEHUNTER_API_TOKEN`). |
| `hunt worker` | A Celery worker for the Redis queue. Start several, on one machine or many. |
| `hunt watch` | Register this repository; `--remote owner/name` links it to GitHub pushes. |
| `hunt auto on` / `off` | Review in the background after every `hunt commit`. |
| `hunt doctor` | Check every part (packages, database, Redis, workers, Ollama) and print the fix for each missing one. |
| `hunt selftest` | Build a throw-away project and check the whole program on this computer: the 7 Git stages, commit/status findings, review, "only changed files", the hook, the dashboard and webhook, and (when set up) a real model, Redis workers and PostgreSQL. |

### Project tools (no equivalent in Git)

Each one is a single short command and a single short file you can read.

| Command | What it does for a project |
|---|---|
| `hunt guard` | Finds secrets (private keys, AWS/GitHub/Slack/Google/Stripe keys, JWTs, `password = "..."`, passwords in URLs) in what you have **staged**, in **every tracked file** (`--all`) or in **all of history** (`--history`). `hunt commit` runs it automatically and refuses to record a secret. Findings never print the whole secret. Allow a line with a `codehunter:allow` comment, or a file/rule in `.codehunterguard`. `--no-guard` or `hunt config codehunter.guard off` turn it off. |
| `hunt undo` | Takes back the last thing you did: commit, amend, merge, pull, reset, rebase, cherry-pick, revert, checkout. Undoing a commit keeps your work **staged**; other operations restore the files, but refuse if that would overwrite uncommitted changes. `undo --list` shows what it would act on; `--dry-run` shows the effect; undoing an undo is a redo. |
| `hunt release` | Reads your Conventional-Commit messages since the last version tag, picks the next version (`feat` → minor, `fix` → patch, `!` or `BREAKING CHANGE` → major), writes the notes, and creates the annotated tag (and optionally a `chore(release)` commit and a `CHANGELOG.md` entry). `--dry-run` first. |
| `hunt changelog` | Release notes grouped by type (features, fixes, breaking changes ...) for a range, a tag, or the whole history (`--all`). |
| `hunt health` | A checkup with a score out of 100: object integrity, README/LICENSE/.gitignore, secrets, leftover conflict markers, large files (including ones hiding in old history), junk that should be ignored, merged or stale branches, work-tree state, commit-message style, TODO count. `--json` for CI; exits 1 if something is broken. |
| `hunt recap` | "What did I do this week?" for a standup: your commits by day. `--since`, `--author`, `--everyone`, `--brief`. |
| `hunt hotspots` | The files that change most and, with `--owners`, who knows them best. |
| `hunt todo` | Every `TODO`/`FIXME`/`HACK` in tracked files; `--blame` adds who wrote it and when, `--summary` counts per tag, `--json` for tools. |
| `hunt tree` | The project as a tree; `--status` marks changed files, `--sizes`, `-L` depth. |
| `hunt loc` | Lines of code by language at HEAD or any tag, branch or commit; `--json`. The worked example in GUIDE.md for adding your own command. |
| `hunt stats` | Contributors, file types and activity at a glance. |
| `hunt selfcheck` | Checks the 7 "Build your own Git" stages (plus two bonus checks), cross-checked with real git. No CodeCrafters account needed. |
| `hunt --explain <cmd>` | Learning mode: narrates every low-level object, ref and index write on stderr. |

```
$ hunt commit -m "feat: config"
error: hunt guard found what looks like a secret in the changes you are about to commit:
  cfg.py:1      [aws-access-key] an AWS access key id: AKIA…LQ (20 chars)
hint: remove it (and treat it as leaked: rotate it), or mark a deliberate one with `codehunter:allow`
fatal: Aborting commit: possible secret staged.

$ hunt health
 ✓ Integrity         11 objects verified
 ! Project files     missing: LICENSE, .gitignore
 ✓ Secrets           no keys, tokens or passwords found in tracked files
 ✓ Large files       nothing over 1.0 MB (history checked too)
 · Notes to self     1 TODO/FIXME markers (see `hunt todo`)

Score: 94/100 (excellent)

$ hunt --explain commit -m "second"          # learning mode: watch Git work
  -> stored blob (6 bytes): sha1('blob 6\0' + content) = ce01362.. -> zlib -> .hunt/objects/ce/0136..
  -> wrote the staging area (.hunt/index) with 1 entries
  -> stored tree (34 bytes): sha1('tree 34\0' + content) = 78c7c8a.. -> zlib -> .hunt/objects/78/c7c8..
  -> stored commit (126 bytes): ...
  -> ref refs/heads/main now points at e0672db (a ref is just a file holding a commit id)
```

### The Git engine

- **A small, readable, byte-compatible Git.** The format inside its `.hunt` folder is Git's own, so real `git` can read it (`git --git-dir=.hunt log`) and hunt can fetch from and push to any Git server. Same commit ids, same object bytes, `git fsck --strict` clean.
- **A real staging area.** `.hunt/index` is written in Git's binary v2 format (with merge-conflict stages), so real git can read it too (`git --git-dir=.hunt status`).
- **`.gitignore` and `.huntignore`** (nested files, `**`, negation, directory-only rules). Both are read; `.huntignore` is read last, so it wins.
- **Revisions**: `HEAD~2`, `main^`, `v1.0^{tree}`, `HEAD:path/to/file`, `a..b`, abbreviated ids.
- **Safe by default**: switching/merging refuses to overwrite uncommitted work or untracked files; `rm` and `branch -d` protect unsaved work; checkout refuses paths that would escape the repository.
- **Packfile support**: reads packed repositories (both delta encodings), verifies checksums, and writes packs for `push`.
- **A full round trip with a remote**: `clone`, `fetch`/`pull`, `push` with git-style output, refused (not forced) when a push would discard remote work.
- **Credentials without leaking them**: in the URL or `CODEHUNTER_TOKEN`; sent as HTTP Basic auth, never printed, removed from the URL recorded in `.hunt/config`, dropped on cross-host redirects.

## Setting it up

```sh
python -m pip install -e ".[ai]"   # LangChain, LangGraph, Celery, Redis client, psycopg (from the project folder)
hunt doctor                  # checks every part and says what to fix
hunt selftest                # proves the whole program works on this computer
hunt review                  # index the latest commit, review the files that changed
hunt serve                   # dashboard + API: http://127.0.0.1:8765
hunt auto on                 # review automatically after every `hunt commit`
```

For the real thing add the services: Ollama (`ollama pull qwen2.5-coder:7b`, `ollama pull nomic-embed-text`),
PostgreSQL with pgvector (`CODEHUNTER_DATABASE_URL=postgresql://user:pw@host/db`), Redis, and one or more workers
(`hunt worker`). Or run everything with `docker compose up -d --build` (below). All settings are environment
variables; `.env.example` lists them.

### Reviewing on every push (webhook)

1. Register the working copy and the GitHub name its pushes arrive as:
   `hunt watch . --remote your-name/your-repo` (add `--branch main` to pick the reviewed branch).
2. Start the server with a secret: `CODEHUNTER_WEBHOOK_SECRET=<random string> hunt serve`.
3. In GitHub: repository, Settings, Webhooks, Add webhook. Payload URL `https://<your-host>/webhook/github`,
   content type `application/json`, the same secret, event "Just the push event". GitHub has to reach the URL, so on
   a laptop use a tunnel (for example `cloudflared tunnel` or `ngrok`); the server answers `202` at once and
   works in the background. Recent deliveries are on the dashboard.

On each push the server checks the signature (a bad one is rejected before anything else happens), runs
`hunt fetch`, and reviews the pushed commit. Only the registered branch is reviewed; deleted branches and
unknown repositories are ignored.

### With docker compose

```sh
cp .env.example .env               # set CODEHUNTER_API_TOKEN (and CODEHUNTER_WEBHOOK_SECRET)
mkdir repos && cp -r /path/to/your/project repos/project
docker compose up -d --build       # postgres+pgvector, redis, ollama, api, worker (the first start downloads the models)
docker compose up -d --scale worker=4
docker compose exec api hunt watch /repos/project --remote you/project
docker compose exec -w /repos/project api hunt review
```

The dashboard is at http://127.0.0.1:8765 (it asks for the API token). **I could not run Docker where this was
built**, so the compose file is checked for syntax only; `hunt doctor` inside the `api` container tells you what
is and is not reachable.

### Using it inside a CodeCrafters checkout

The CodeCrafters tester starts `app/main.py`. Copy this project's `codehunter/` folder into your
`codecrafters-git-python` checkout and put `stages/codecrafters_main.py` at `app/main.py` (GUIDE.md, Part D, has the
two commands). Keep `.codecrafters/`, `codecrafters.yml` and `pyproject.toml`. `python -m app.main` and
`uv run -m app.main` both work, and the review is only loaded when you run a review command, so the tester never
touches it and needs none of its packages. The tester looks for the repository in `.git`, so `app/main.py` and
`your_program.sh` set `CODEHUNTER_REPO_DIR=.git` for you; plain `hunt` keeps using `.hunt`. Submitting stages 3 to 7 needs a CodeCrafters membership.

### On Windows

CodeHunter runs natively. Where Windows differs from Linux it does what real git does: `core.filemode=false` and
`core.symlinks=false` are written at `init`, tracked files keep their recorded executable bit and a symlink falls back
to a plain file holding its target, all text files it writes use LF, and paths such as `.git.`, `.GIT`, `git~1` or `.hunt` are
refused at checkout. Python files saved with a byte-order mark (Notepad, Windows PowerShell 5) are analysed correctly.
Redis has no official Windows build: run it with Docker (`docker run -p 6379:6379 redis:7`) or in WSL. Celery's default
process pool does not work on Windows, so `hunt worker` uses threads there. The `post-commit` hook is run through
`sh` (it comes with Git for Windows). These were tested by simulating those settings next to real git on Linux; **I
could not run CodeHunter on a real Windows machine**, so `hunt selftest` there is the real test. The full unit-test
suite is written for Linux/macOS (use WSL on Windows); `tests/test_windows.py` holds the Windows-specific checks.

## How it works (read the code in this order)

One package, `codehunter/`, one file per idea. The review modules sit beside the Git modules because they use them.

| File | What to learn there |
|---|---|
| `objects.py` | The object database: `<type> <size>\0<content>` → SHA-1 → zlib → `.hunt/objects/ab/cdef…`; trees, commits, tags |
| `repo.py` | Refs, `HEAD`, packed-refs, identity, building trees, checking out a tree |
| `commands.py` | The stages: `cmd_init`, `cmd_cat_file`, `cmd_hash_object`, `cmd_ls_tree`, `cmd_write_tree`, `cmd_commit_tree`, plus the everyday commands (`commit`, `status`, `show` and `log` also call the review below) |
| `index.py` | The staging area's binary format, including the "racy git" timestamp rule |
| `pack.py` | Packfiles: variable-length headers, delta instructions, the offset encoding Git calls "sneaky" |
| `transport.py` | Smart HTTP: pkt-lines, ref discovery, credentials, `want`/`have`/`done`, side-band demultiplexing |
| `clone.py`, `remote.py`, `push.py` | `clone`, remote bookkeeping, `fetch`, `pull`, and the receive-pack conversation for `push` |
| `adopt.py`, `hosting.py` | `adopt`; the hunt server: repositories on disk, the upload-pack and receive-pack replies that `clone`, `fetch` and `push` talk to, and `hunt host` |
| `merge3.py` + `workflow.py` | Three-way merge: stable-line anchors → per-hunk decisions → conflict markers and index stages |
| `replay.py`, `stash.py` | The shared "apply a commit's change" engine behind `cherry-pick`, `revert` and `rebase`; stash as commits |
| `history.py`, `refcmds.py` | Ancestry, merge-base, topological order; `rev-list`, `show-ref`, `update-ref`, `archive` ... |
| `bisect.py` | Binary search over history, using git's own selection rule so it picks the same commits |
| `blame.py`, `extras.py` | Line ownership across history; `reflog`, `mv`, `clean`, `shortlog`, `describe`, `grep` |
| `guard.py`, `toolkit.py`, `health.py`, `undo.py`, `insight.py`, `loc.py`, `selfcheck.py`, `trace.py` | The project tools: secret scanning; TODOs, tree, changelog, release, recap, hotspots; the checkup; undo; stats; lines of code; the stage self-check; `--explain` |
| `diff.py`, `ignore.py`, `config.py`, `pretty.py` | Unified diffs and `--stat`, ignore rules, git config read/write, `--format` templates |
| `analysis.py` | Static checks: unused variables and imports, dead functions, duplicate blocks (Python by AST, other languages by tokens) |
| `quickcheck.py` | The instant check that `commit` and `status` run on the files a change touches |
| `indexer.py`, `store.py`, `chunks.py`, `embeddings.py` | The memory: the commit-vs-last-index plan by blob id, SQLite or PostgreSQL + pgvector, code chunks and embeddings |
| `agent.py`, `llm.py`, `suggest.py`, `rollup.py`, `report.py` | The LangGraph review per file, the local model and its fallback, helper-function synthesis, the project-wide pass, the report |
| `pipeline.py`, `celery_app.py`, `tasks.py`, `triggers.py`, `hooks.py` | Starting a review, the Redis/Celery workers and their thread-pool fallback, the push webhook, and git hooks |
| `server.py` + `web/` | The dashboard, JSON API, git routes of the hunt server and webhook, and the React app |
| `reviewlog.py`, `reviewcmds.py`, `settings.py`, `selftest.py` | Reading stored reviews back for `show`/`log`; the review commands; settings (all `CODEHUNTER_*` variables); the self-test |

## How it's verified

`python3 -I -m unittest discover -s tests` runs **581 tests** (about thirteen minutes). Install `.[ai]` first, because the
review tests import LangGraph, LangChain and Celery; the ones that need Postgres/pgvector (`pip install pixeltable-pgserver`)
or `redis-server` skip themselves when those are missing. Wherever real git can answer the same question, the tests run the
*same operation through real git* and compare, instead of asserting hard-coded strings:

- **Identical commit ids.** The same `add`/`commit` sequence through CodeHunter and git (with a pinned clock) gives the same hash, so every blob, tree, mode and commit byte matches. Loose objects are byte-identical, and `git fsck --strict` passes on everything CodeHunter writes.
- **Merge engine fuzz-tested** against `git merge-file` (1,500 random edit pairs while developing; the suite re-runs 300).
- **Clone, fetch, pull and push** run offline against git's own `http-backend` served from a thread: delta-heavy history, annotated tags, symlinks, binary files, empty and missing remotes, corrupt packs, right/wrong/missing credentials. The server-side repository is checked with `git fsck --full --strict` after every push.
- **The hunt server** (`tests/test_hosting.py`) is started in the test and used by hunt *and* by real `git` (push, clone, fetch, pull, many rounds, a 3 MB chunked push, tags, branch deletes, tokens). Non-fast-forward pushes, missing objects, damaged packs and path tricks (`../`) are refused, and `git fsck --full --strict` is run on the stored repository.
- **`.hunt` and `.git`** (`tests/test_own_folder.py`): a `.git` folder next to a `.hunt` project is never read, written or listed (checked byte for byte), hunt refuses to work on a folder that has only a `.git`, and `adopt` leaves the `.git` next to it untouched.
- **Rebase, cherry-pick, revert, stash, blame, bisect, archive and the plumbing commands** are driven side by side with git: same resulting commit ids, same output, same exit codes. `bisect` is checked step by step (same commit offered at every step, same culprit, skip handling, `run`).
- **`log` filters, `show-ref`, `rev-list`, `merge-base`, `update-ref`, `symbolic-ref`** are compared with git on branchy histories.
- **The project tools have no git equivalent**, so their tests use hand-computed expectations with a pinned clock (`CODEHUNTER_NOW`). `undo` is additionally checked by comparing the resulting repository (`fsck`, `status`, reflog) with git performing the equivalent reset.
- **The review is tested against real services**: PostgreSQL 16 with pgvector, Redis 7 and real Celery worker processes (including killing a worker mid-task and getting the task redelivered, and a task that Redis loses being sent again), LangGraph, LangChain's `ChatOllama` and `OllamaEmbeddings` against a stand-in HTTP server that speaks Ollama's protocol, the dashboard in Chromium, and the GitHub webhook against a real git HTTP server.
- **Mutation checks.** I broke the code on purpose (delta decoder, pack checksum, fast-forward check, bisect selection, changelog ordering, log filters, ...) to confirm the suite notices. Every mutant I tried was caught.

Tested with Python 3.13 and 3.14 (the review's tests also on 3.11) and git 2.43. On 3.14 all tests ran (one needs the
internet and is opt-in); on 3.13 the Postgres and Redis tests were run as a separate group. Network tests that need the
real internet are opt-in (`CODEHUNTER_NETWORK_TESTS=1`).

**Not** verified: the quality of a real local model's answers (no model could run where this was built; the tests use
scripted models and the rule-based fallback), docker compose, and a real Windows machine beyond the Windows smoke job of the
GitHub Actions file (its first two runs found six real problems, all fixed in this version; see GUIDE.md, D4b). The
parallel speed-up measured was 2.5x with four workers on twelve files that each wait half a second for a scripted model;
real speed-ups depend on your hardware, because a local model usually saturates one GPU.

## Known limits (honest list)

- **77 commands, not Git's 160.** Missing on purpose or not yet built: `worktree`, `submodule`, `sparse-checkout`, `notes`, `bundle`, `apply`/`format-patch`/`am`, `rebase -i`, `log --graph`, hooks other than `post-commit`, `gc`/`repack`, and the rest of the long tail.
- **HTTP(S) remotes only**: no SSH, no `git://`, no credential helpers (use the URL or `CODEHUNTER_TOKEN`). `push` was tested against git's `http-backend`, not against GitHub itself (that needs your credentials).
- `fetch`/`push` speak protocol v0 and do not use shallow or partial clones or push options; `push` sends whole objects (no deltas), so very large pushes are bigger than git's.
- No rename detection in `diff`/`log`/`merge`. `merge` uses the first merge base (Git builds a virtual one when there are several) and refuses directory/file conflicts rather than resolving them.
- Diffs use Python's `difflib`, so on complex edits the hunks can legitimately differ from Git's Myers diff (simple edits match exactly).
- `clone` unpacks to loose objects rather than keeping the pack + `.idx`; large repositories will be slower and bigger on disk.
- Index format v4 is not supported (v2/v3 are).
- **Review:** Python files get the full analysis (unused variables and imports, dead functions, duplicates) and helpers whose code is checked to compile. Other languages (JavaScript, TypeScript, Go, Java, C, Rust and similar, 20 extensions) get **duplicate detection only**, by comparing normalised token lines without a parser; for those, a suggested helper exists only when a model is running, and it is the model's unchecked draft. Dynamic uses (`getattr`, framework entry points, code called only from outside the repository) can make a function look dead, so those findings carry a confidence level and the model judges them.
- `guard` favours precision over recall: it catches well-known credential formats and obvious `password = "..."` assignments, not every possible secret. Treat it as a safety net, not a guarantee.
