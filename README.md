# CodeHunter

**Version control, written from scratch in Python, that reviews your code as you commit it.**

[![CI](https://github.com/saicharan-r02/Code-Hunter/actions/workflows/ci.yml/badge.svg)](https://github.com/saicharan-r02/Code-Hunter/actions/workflows/ci.yml)
![Python 3.11 or newer](https://img.shields.io/badge/python-3.11%2B-3776AB)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](LICENSE)

`hunt` works like Git, and its server works like a small GitHub. Commit, and it points out unused code at once. Push,
and the server reviews the whole project: dead functions, repeated code, and the helper that could replace each copy.

![A tour of CodeHunter: sign up, push a project from the terminal, then its 3D map and review](docs/demo.gif)

**[Watch the video](docs/demo.mp4)** (about 90 seconds). Every terminal line in it is real output of `hunt`.

[Features](#features) · [Screenshots](#screenshots) · [Quick start](#quick-start) · [Sample project](#try-the-sample-project) ·
[How it works](#how-it-works) · [Deployment](#deployment) · [Documentation](#documentation)

## Features

* **Its own Git, from scratch.** 79 commands, about 15,000 lines of Python, Git's own object and index format. Real
  `git` can push to the server and clone from it.
* **Review built into version control.** A file is checked again only when its content, or what the project says about
  it, has changed.
* **Your own server.** Sign up, get your own address (`/your-name/project`), keep repositories private or public.
* **See the project.** A 3D map of every file, a history slider, and for each commit the problems it added and fixed.
* **Runs on your machine.** An optional local model (Ollama) judges the findings. Without one, built-in rules do.
* **Secret guard.** `hunt commit` refuses to record a key or password it recognises.

## Screenshots

| Sign up: your name becomes your address | Your repositories |
|---|---|
| ![The sign-up page](docs/screenshots/sign-up.png) | ![A user's repositories with their address](docs/screenshots/repositories.png) |
| **A repository as a 3D map, with its history** | **One commit: the problems it added, then its changed lines** |
| ![A repository as a 3D map, with the history slider](docs/screenshots/code-map.png) | ![One commit with its problems and changed lines](docs/screenshots/commit-checks.png) |

**The review of the whole project, one tile per file**

![The review page](docs/screenshots/reviews.png)

## Quick start

### With Docker (the full setup)

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), Git and Python 3.11 or newer.

```sh
git clone https://github.com/saicharan-r02/Code-Hunter.git
cd Code-Hunter
docker compose up -d --build api worker      # web app, worker, PostgreSQL + pgvector, Redis
python -m pip install -e .                   # the `hunt` command
```

Open <http://localhost:8765> and sign up. Your user name is the first part of your repository addresses.

### With Python only

No Docker, no accounts, SQLite instead of PostgreSQL:

```sh
python -m pip install https://github.com/saicharan-r02/Code-Hunter/archive/refs/heads/main.zip
hunt serve                                   # http://localhost:8765
```

### Your own project

```sh
cd my-project
hunt config --global user.name "Your Name"        # once per computer
hunt config --global user.email "you@example.com"
hunt init
hunt add .
hunt commit -m "First commit"
hunt login http://localhost:8765                  # once per computer, only for a server with accounts
hunt remote add origin http://localhost:8765/YOUR-NAME/my-project
hunt push -u origin main
```

hunt keeps its repository in a `.hunt` folder and never reads or writes a `.git` folder.

## Try the sample project

[`docs/sample/chai-shop`](docs/sample/chai-shop) is a small tea-stall till with a few honest mistakes in it. Copy it
**out of** the CodeHunter folder first:

```powershell
Copy-Item -Recurse .\docs\sample\chai-shop C:\chai-shop     # Windows PowerShell
cd C:\chai-shop
```

(macOS or Linux: `cp -r docs/sample/chai-shop ~/chai-shop && cd ~/chai-shop`.) The output below is from a real run
with the built-in rules. Your commit ids will differ.

### 1. Commit: problems in the changed files show at once

```text
$ hunt init
$ hunt add .
$ hunt commit -m "Start the chai shop"
[main (root-commit) 5ee372c] Start the chai shop
 9 files changed, 98 insertions(+)
 ...
CodeHunter: 3 findings in the 7 files you changed
  shop/billing.py:1     unused-import    `json` is imported but never used
  shop/offers.py:8     unused-variable  `spare` is assigned in `happy_hour()` but never used
  shop/report.py:1     unused-import    `os` is imported but never used
  `hunt review` checks the whole project: dead functions, duplicated code and helper suggestions.
```

### 2. Review: the whole project, with a helper for the repeated code

```text
$ hunt review --code
...
shop/billing.py
      1  unused-import    `json` is imported but never used  [confirmed]

shop/cart.py
      9  dead-function    `remove` is never called, imported or referenced anywhere in the project (...)  [unverified]

shop/offers.py
      8  unused-variable  `spare` is assigned in `happy_hour()` but never used  [confirmed]
     14  dead-function    `old_diwali_offer` is never called, imported or referenced anywhere in the project (...)  [unverified]

shop/report.py
      1  unused-import    `os` is imported but never used  [confirmed]

Duplicated code
  9 lines x2  shop/billing.py:5-13, shop/report.py:5-13  [confirmed]
      suggested helper: shared_bill(cart, label)   (rules, verified to compile)
        def shared_bill(cart, label):
            lines = []
            total = 0
            for item, quantity in sorted(cart.items()):
                cost = price_of(item) * quantity
                if cost <= 0:
                    continue
                total += cost
                lines.append(f"{item} x {quantity} = {cost}")
            lines.append(f'{label}{total}')
            return "\n".join(lines)
      replace shop/billing.py:5-15 with:
        def bill(cart):
            return shared_bill(cart, "Total: ")
      replace shop/report.py:5-15 with:
        def daily_report(cart):
            return shared_bill(cart, "Sold today: ")

Totals: 2 dead-function, 1 duplicate, 2 unused-import, 1 unused-variable.  confirmed 4, unverified 2, dismissed 0
```

With a local Ollama model the wording differs, and the model may set some findings aside.

### 3. Push: your server keeps it and reviews it

```text
$ hunt login http://localhost:8765
User name: Isai
Password for Isai:
Signed in to http://localhost:8765 as Isai. push, pull and clone work there now.
Your repositories: http://localhost:8765/Isai/<repository>
$ hunt remote add origin http://localhost:8765/Isai/chai-shop
$ hunt push -u origin main
To http://localhost:8765/Isai/chai-shop
 * [new branch]      main -> main
branch 'main' set up to track 'origin/main'.
```

Use your own user name in place of `Isai`. Then open the web page, **Repositories**, `chai-shop`.

## How it works

```mermaid
flowchart LR
    hunt["hunt (your computer)"] --- repo[(".hunt folder")]
    hunt -- "push, pull, clone" --> web
    browser["Browser"] --> web
    subgraph server["CodeHunter server"]
        web["Web app and Git over HTTP"]
        redis[("Redis queue")]
        worker["Celery workers<br>LangGraph review agent"]
        db[("PostgreSQL + pgvector")]
        files[("Hosted repositories")]
        web --> files
        web --> redis --> worker
        worker --> db
        worker --> files
        web --> db
    end
    worker -. optional .-> model["Ollama local model"]
```

Git names each file's content by a hash. CodeHunter uses the same hash to remember its review of that content, so
unchanged files are not analysed twice. On your own computer, without Redis or PostgreSQL, the same review runs
inside `hunt` with SQLite.

**Built with** Python (the Git engine uses only the standard library), LangChain, LangGraph, Celery, Redis,
PostgreSQL + pgvector, React 19, Vite and Docker.

## Commands

| Group | Examples |
|---|---|
| Everyday Git | `init` `add` `commit` `status` `diff` `log` `branch` `merge` `rebase` `stash` `tag` `blame` `bisect` |
| Remotes | `clone` `fetch` `pull` `push` `remote` `login` `host` |
| Review | `scan` `review` `findings` `reviews` `auto` `serve` `worker` `doctor` |
| Project tools | `guard` `undo` `release` `changelog` `health` `recap` `hotspots` `todo` |

`hunt --help` lists all 79, and `hunt <command> -h` shows one command's options.
Full descriptions: [docs/REFERENCE.md](docs/REFERENCE.md#commands).

## Configuration

Docker reads these from a `.env` file (start from [.env.example](.env.example)).

| Variable | What it does | If not set |
|---|---|---|
| `CODEHUNTER_SIGNUP_CODE` | Invite code needed to sign up | only this computer can sign up |
| `CODEHUNTER_SIGNUP` | `open` lets anyone sign up with no code | off |
| `CODEHUNTER_ACCOUNT_MB` | Storage per account on a public server (the admin has no limit) | 500 |
| `CODEHUNTER_ACCOUNT_REPOS` | Repositories per account on a public server | 20 |
| `POSTGRES_PASSWORD` | Database password (set it before the first start) | a default meant for your own computer |
| `CODEHUNTER_WEBHOOK_SECRET` | Turns on reviews of GitHub pushes | webhook off |
| `CODEHUNTER_CHAT_MODEL` | Ollama model that judges findings | `qwen2.5-coder:7b` |
| `CODEHUNTER_DATABASE_URL` | PostgreSQL address (docker compose sets it) | SQLite |
| `CODEHUNTER_REDIS_URL` | Redis address (docker compose sets it) | `redis://localhost:6379/0` |

## Deployment

| Where | What you get |
|---|---|
| Your computer | `http://localhost:8765`, the setup above |
| Temporary public link | `docker compose --profile public up -d tunnel`, then read the address with `docker compose --profile public logs tunnel`. It changes at every start and works while your computer is on |
| A Linux server | Your own name with HTTPS, always on: [DEPLOY.md](DEPLOY.md) |

The pages show whatever address you open them with. After a move, run `hunt login <new address>` and
`hunt remote set-url origin <new address>/YOUR-NAME/project`.

CodeHunter needs a disk that keeps files and a worker that keeps running, so serverless hosting is not a fit.

## Security

* Repositories are private until their owner makes them public; only the owner can push or delete.
* Passwords are stored as scrypt hashes, sign-in tokens as SHA-256 hashes.
* A model server outside your machine or private network is refused unless you allow it.
* On the internet, use HTTPS. An invite code is safest; open sign-up has limits on new accounts and storage.

## Tests

```sh
python -m pip install -e ".[ai]"
python -I -m unittest discover -s tests      # 653 tests, about 12 minutes
hunt selftest                                # checks the whole program on this computer
```

GitHub Actions runs the tests on every push. The suite is written for Linux and macOS (use WSL on Windows).

## Limits

* HTTP and HTTPS remotes only, no SSH.
* Accounts have no e-mail, password reset or teams.
* Full review is for Python. Other languages get duplicate detection only.
* Suggested helpers are checked to compile, not to behave the same: read and test them before you use them.

The full list is in [docs/REFERENCE.md](docs/REFERENCE.md#known-limits-honest-list).

## Documentation

| File | For |
|---|---|
| [RUNBOOK.md](RUNBOOK.md) | Setting up and testing on your computer, step by step |
| [DEPLOY.md](DEPLOY.md) | Putting it online |
| [GUIDE.md](GUIDE.md) | From the project folder to your own GitHub repository, and adding features |
| [docs/REFERENCE.md](docs/REFERENCE.md) | Design, all commands, review internals, source files, verification |

CodeHunter began as the CodeCrafters [Build your own Git](https://codecrafters.io/challenges/git) challenge.

## License

[MIT](LICENSE)
