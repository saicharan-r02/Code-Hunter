<div align="center">

# CodeHunter

**Your own Git and your own small GitHub, written from scratch in Python, that reviews your code as you commit it.**

[![Live demo](https://img.shields.io/badge/Live_demo-CodeHunter-1c6e46?style=for-the-badge)](https://codehunter-isai.centralindia.cloudapp.azure.com)

[![CI](https://github.com/saicharan-r02/Code-Hunter/actions/workflows/ci.yml/badge.svg)](https://github.com/saicharan-r02/Code-Hunter/actions/workflows/ci.yml)
![Python 3.11 or newer](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-149eca?logo=react&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](LICENSE)

[Live demo](#live-demo) ·
[Video](#demo) ·
[Screenshots](#screenshots) ·
[How it works](#how-it-works) ·
[Run it yourself](#run-it-yourself) ·
[Deploy](#deploy) ·
[Limits](#what-to-check-yourself)

</div>

---

## Live demo

**<https://codehunter-isai.centralindia.cloudapp.azure.com>**

Sign up, pick a user name, and push a project to it. Your repositories start private.

```sh
# install the hunt command (Python 3.11 or newer)
python -m pip install https://github.com/saicharan-r02/Code-Hunter/archive/refs/heads/main.zip

cd my-project
hunt config --global user.name "Your Name"          # once per computer
hunt config --global user.email "you@example.com"
hunt init
hunt add .
hunt commit -m "First commit"
hunt login https://codehunter-isai.centralindia.cloudapp.azure.com
hunt remote add origin https://codehunter-isai.centralindia.cloudapp.azure.com/YOUR-NAME/my-project
hunt push -u origin main
```

Already using Git? You do not need `hunt`. In a project that has a commit on `main`, run this and give your CodeHunter
user name and password when Git asks:

```sh
git remote add codehunter https://codehunter-isai.centralindia.cloudapp.azure.com/YOUR-NAME/my-project
git push codehunter main
```

> The live demo is a small student project server. It reviews with built-in rules, without a language model. There is
> no password reset, and one push can be at most 50 MB. Do not upload passwords, keys or private work.

## Demo

<p align="center">
  <img src="docs/demo.gif" alt="A tour of CodeHunter: sign up, push a project from the terminal, then its 3D map and review" width="800">
</p>

**[Watch the video](docs/demo.mp4)** (about 90 seconds). It was recorded on a local copy, and every terminal line in it
is real output of `hunt`.

## Why CodeHunter

Most projects collect small problems quietly: an import nobody uses, a function nobody calls, the same ten lines
pasted twice. CodeHunter builds the check into version control, so you see them at the moment you save your work.

| You get | What it is |
| :--- | :--- |
| **Version control** | `hunt`, with 79 commands, using Git's own object and index format |
| **A server** | Accounts, your own address (`/your-name/project`), private or public repositories |
| **Review on commit** | Problems in the files you changed, shown at once |
| **Review on push** | The whole project checked in the background by a worker |
| **A helper suggestion** | For repeated code, one function and the lines that could replace each copy |
| **A 3D code map** | Every file in one picture, with a slider through the history |

### It tells you before it is too late

* An import or a variable that is never used.
* A function that nothing in the project calls.
* The same block of code in two places.
* A key or password in a file you are about to commit. `hunt commit` refuses the ones it recognises.

## Screenshots

| Sign up: your name becomes your address | Your repositories |
| :---: | :---: |
| ![The sign-up page](docs/screenshots/sign-up.png) | ![A user's repositories with their address](docs/screenshots/repositories.png) |
| **A repository as a 3D map** | **One commit: its problems and changed lines** |
| ![A repository as a 3D map, with the history slider](docs/screenshots/code-map.png) | ![One commit with its problems and changed lines](docs/screenshots/commit-checks.png) |

**The review of the whole project, one tile per file**

![The review page](docs/screenshots/reviews.png)

The screenshots were taken on a local copy, so they show `localhost` addresses.

## How it works

```mermaid
flowchart LR
    hunt["hunt or git<br>(your computer)"] -- "push, pull, clone" --> web
    browser["Browser"] --> web
    subgraph server["CodeHunter server"]
        web["Web app and Git over HTTP"]
        redis[("Redis queue")]
        worker["Celery worker<br>LangGraph review agent"]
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

1. **Commit.** `hunt` writes the commit into its own `.hunt` folder and checks the files you changed.
2. **Push.** The server receives the objects over HTTP and stores the repository on disk.
3. **Queue.** The server puts the review in Redis, and a Celery worker picks it up.
4. **Review.** The worker runs the rules. With a local Ollama model, the model also judges the findings.
5. **Remember.** Results are saved in PostgreSQL. Git names each file's content by a hash, so an unchanged file is not
   analysed twice.

Without Redis or PostgreSQL, the same review runs inside `hunt` with SQLite.

**Built with** Python (the Git engine uses only the standard library), LangChain, LangGraph, Celery, Redis,
PostgreSQL + pgvector, React 19, Vite, Docker and Caddy.

## Run it yourself

### With Docker (the full setup)

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), Git and Python 3.11 or newer.

```sh
git clone https://github.com/saicharan-r02/Code-Hunter.git
cd Code-Hunter
docker compose up -d --build api worker      # web app, worker, PostgreSQL + pgvector, Redis
python -m pip install -e .                   # the hunt command
```

Open <http://localhost:8765> and sign up.

### With Python only

No Docker, no accounts, SQLite instead of PostgreSQL:

```sh
python -m pip install https://github.com/saicharan-r02/Code-Hunter/archive/refs/heads/main.zip
hunt serve                                   # http://localhost:8765
```

`hunt` keeps its repository in a `.hunt` folder and never reads or writes a `.git` folder.

## Try the sample project

[`docs/sample/chai-shop`](docs/sample/chai-shop) is a small tea-stall till with a few honest mistakes in it. Copy it
**out of** the CodeHunter folder first:

```powershell
Copy-Item -Recurse .\docs\sample\chai-shop C:\chai-shop     # Windows PowerShell
cd C:\chai-shop
```

On macOS or Linux: `cp -r docs/sample/chai-shop ~/chai-shop && cd ~/chai-shop`.

**Commit.** Problems in the changed files show at once:

```text
$ hunt init
$ hunt add .
$ hunt commit -m "Start the chai shop"
...
CodeHunter: 3 findings in the 7 files you changed
  shop/billing.py:1     unused-import    `json` is imported but never used
  shop/offers.py:8     unused-variable  `spare` is assigned in `happy_hour()` but never used
  shop/report.py:1     unused-import    `os` is imported but never used
  `hunt review` checks the whole project: dead functions, duplicated code and helper suggestions.
```

**Review.** The whole project, with a helper for the repeated code:

```text
$ hunt review --code
...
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

## Commands

| Group | Examples |
| :--- | :--- |
| Everyday Git | `init` `add` `commit` `status` `diff` `log` `branch` `merge` `rebase` `stash` `tag` `blame` `bisect` |
| Remotes | `clone` `fetch` `pull` `push` `remote` `login` `host` |
| Review | `scan` `review` `findings` `reviews` `auto` `serve` `worker` `doctor` |
| Project tools | `guard` `undo` `release` `changelog` `health` `recap` `hotspots` `todo` |

`hunt --help` lists all of them, and `hunt <command> -h` shows one command's options. Full descriptions are in
[docs/REFERENCE.md](docs/REFERENCE.md#commands).

## Configuration

Docker reads these from a `.env` file (start from [.env.example](.env.example)). Never commit `.env`.

| Variable | What it does | If not set |
| :--- | :--- | :--- |
| `CODEHUNTER_SIGNUP` | `open` lets anyone sign up | off |
| `CODEHUNTER_SIGNUP_CODE` | Invite code needed to sign up, when sign-up is not open | only this computer can sign up |
| `CODEHUNTER_ACCOUNT_MB` | Storage per account on a public server (the admin has no limit) | 500 |
| `CODEHUNTER_ACCOUNT_REPOS` | Repositories per account on a public server | 20 |
| `CODEHUNTER_DOMAIN` | Address for HTTPS (server setup) | required there |
| `POSTGRES_PASSWORD` | Database password (set it before the first start) | a default meant for your own computer |
| `CODEHUNTER_WEBHOOK_SECRET` | Turns on reviews of GitHub pushes | webhook off |
| `CODEHUNTER_CHAT_MODEL` | Ollama model that judges findings | `qwen2.5-coder:7b` |

## Security

* Repositories are private until their owner makes them public. Only the owner can push or delete.
* Passwords are stored as scrypt hashes, sign-in tokens as SHA-256 hashes.
* A public server limits new accounts from one network, storage per account and the size of a push.
* Open sign-up has no e-mail check and no moderation tools. For a private group, use an invite code.
* A model server outside your machine or private network is refused unless you allow it.

## Deploy

| Where | What you get |
| :--- | :--- |
| Your computer | `http://localhost:8765` |
| Temporary public link | `docker compose --profile public up -d tunnel`. It changes at every start and works while your computer is on |
| A Linux server | Your own name with HTTPS, always on: [DEPLOY.md](DEPLOY.md) |

CodeHunter needs a disk that keeps files and a worker that keeps running, so serverless hosting is not a fit.

<details>
<summary><b>How the live demo is deployed (Azure for Students)</b></summary>

An Ubuntu 24.04 virtual machine of size `Standard_B2ats_v2` (1 GB of memory), with ports 22, 80 and 443 open and an
Azure DNS name. Caddy gets the HTTPS certificate for that name. On the machine:

```bash
# 2 GB of swap, then Docker
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
curl -fsSL https://get.docker.com | sudo sh

# the project and its settings (use your own DNS name)
git clone https://github.com/saicharan-r02/Code-Hunter.git && cd Code-Hunter
printf 'CODEHUNTER_SIGNUP=open\nPOSTGRES_PASSWORD=%s\nCODEHUNTER_DOMAIN=%s\n' "$(openssl rand -hex 24)" "NAME.REGION.cloudapp.azure.com" > .env
mkdir -p repos && sudo chown 1000 repos

sudo docker compose -f docker-compose.server.yml up -d --build
```

To update it later:

```bash
cd ~/Code-Hunter && git pull && sudo docker compose -f docker-compose.server.yml up -d --build
```

</details>

## Development

```sh
python -m pip install -e ".[ai]"
python -I -m unittest discover -s tests      # about 650 tests
hunt selftest                                # checks the whole program on this computer

cd codehunter/web
npm ci && npm run build                      # the web pages
```

GitHub Actions runs the checks on every push. The test suite is written for Linux and macOS (use WSL on Windows).

| Path | What is there |
| :--- | :--- |
| `codehunter/objects.py`, `repo.py`, `index.py`, `pack.py` | The Git engine |
| `codehunter/analysis.py`, `agent.py`, `suggest.py`, `guard.py` | Review rules, review agent, helper suggestions, secret guard |
| `codehunter/server.py`, `hosting.py`, `accounts.py`, `limits.py` | The server, hosted repositories, sign-in and limits |
| `codehunter/tasks.py`, `celery_app.py`, `store.py` | Background jobs and saved results |
| `codehunter/web/` | React app, built into `codehunter/web/dist` |
| `tests/`, `docs/` | Tests, reference, screenshots and the sample project |

## What to check yourself

CodeHunter points things out. It does not replace your judgement.

* A function marked as never called may still be used by name at run time. Look before you delete it.
* A suggested helper is checked to compile, not to behave the same. Read and test it first.
* Full review is for Python. Other languages get duplicate detection only.
* A result with no findings is not proof that the code is correct.
* Remotes use HTTP or HTTPS, not SSH. Accounts have no e-mail, password reset or teams.

More: [Reference](docs/REFERENCE.md) · [Deployment](DEPLOY.md) · [Guide](GUIDE.md) ·
[Known limits](docs/REFERENCE.md#known-limits-honest-list)

CodeHunter began as the CodeCrafters [Build your own Git](https://codecrafters.io/challenges/git) challenge.

## License

[MIT](LICENSE)