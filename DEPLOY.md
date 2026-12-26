# Running CodeHunter

With Docker, CodeHunter works like a small GitHub: people sign up, each gets repositories under their own name
(`<server>/<user>/<repository>`), private or public, and every push is reviewed by itself.

Pick one way.

| Way | Who can open it | Containers | Redis and PostgreSQL | Cost |
|---|---|---|---|---|
| 1. Your computer | only you | api, worker, postgres, redis | yes | free |
| 2. Your computer + a public link | anyone you give the link to, while your computer is on | the same, plus `tunnel` | yes | free |
| 3. A server on the internet | anyone you give the invite code, day and night | codehunter, worker, postgres, redis, https | yes | the server |

Two extras: the local language model (way 1 with `ollama`, see below), and one single container without Redis and
PostgreSQL.

## Why there are several containers

Each one is a different program:

| Container | What it does | Without it |
|---|---|---|
| api | the web pages and your Git server | nothing works |
| worker | reviews files in parallel (Celery) | reviews run inside the api |
| redis | the queue of review jobs | reviews run inside the api |
| postgres | keeps review results and code memory (pgvector) | a small SQLite file is used |
| ollama | the local language model | built-in rules review the code |

Redis and PostgreSQL are server programs of their own. CodeHunter contains the code that talks to them
(`codehunter/store.py`, `codehunter/celery_app.py`), not the servers themselves. You could install them on the computer
without containers, but on Windows that is more work: Redis has no official Windows build, and the pgvector extension
has to be compiled.

## 1. Your computer

```powershell
cd C:\Code-Hunter
docker compose up -d --build api worker
docker compose ps
```

`ps` shows `api`, `worker`, `postgres` and `redis`. Always name `api worker`: a plain `docker compose up -d` also
starts Ollama and downloads the models.

**Your account.** Open http://localhost:8765 and press **Sign up**. The first account is yours. Repositories that
were already on the server under the same name (for example `Isai/...`) become yours, and they are private.

**Sign hunt in** (once on each computer). It asks for your user name and password, then remembers a token in
`C:\Users\<you>\.codehunter\credentials.json`:

```powershell
pip install -e C:\Code-Hunter
hunt login http://localhost:8765
```

**Push a project.** Create the repository on the web page (or just push: the first push creates it, private):

```powershell
cd C:\shop
hunt remote add origin http://localhost:8765/Isai/shop
hunt push origin main
```

If `remote add` says that `origin` already exists, only run the push. The review appears under **Reviews** by
itself. Nothing else has to be run inside the containers. To get a copy anywhere else: `hunt clone <address>`.

To start it by itself after a restart: Docker Desktop -> Settings -> General -> turn on **Start Docker Desktop when
you sign in to your computer**.

## 2. A public link to your computer (free)

This gives your server an `https://....trycloudflare.com` address, with no account at Cloudflare and no setting on
your router.

**First set an invite code**, so that only people you choose can sign up:

```powershell
cd C:\Code-Hunter
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Write a long code after `CODEHUNTER_SIGNUP_CODE=`, save, then:

```powershell
docker compose up -d api worker
docker compose --profile public up -d tunnel
docker compose --profile public logs tunnel
```

In the log, find the line with `trycloudflare.com`. That is your address. Give it, with the invite code, to the
people you want. They sign up, and push to `https://<that address>/<their name>/<repository>`.

The web pages show the address you opened them with, so nothing has to be changed in the code. A computer that was
signed in to `localhost` signs in to the new address once, and each project is told the new address:

```powershell
hunt login https://<that address>
cd C:\shop
hunt remote set-url origin https://<that address>/<your name>/shop
```

Stop sharing:

```powershell
docker compose --profile public stop tunnel
```

To stop everything while the tunnel is on, name it too, or the tunnel stays running:

```powershell
docker compose --profile public down
```

Know this about the free link: it is a test service of Cloudflare. **The address changes every time the tunnel
starts**, there is no promise that it stays up, one push can be at most about 100 MB, and it works only while your
computer is on. For a fixed address, use way 3.

## Check that everything works

With way 1 running:

```powershell
docker compose exec api hunt selftest
```

It builds a throw-away project, pushes it to your own server, reviews it through Redis and the worker, stores the
result in PostgreSQL, and removes everything again. The last line must say `0 failed`. The two lines to look for are
`Redis + workers` and `PostgreSQL + pgvector`. Without Ollama, `real Ollama model` is skipped.

## The local language model (optional)

Without it, the built-in rules review the code. To add it (several GB of disk and memory):

```powershell
docker compose run --rm models
docker compose up -d --build
```

To free the space again:

```powershell
docker compose down
docker image rm ollama/ollama:latest
docker volume rm code-hunter_ollama
docker compose up -d api worker
```

## One container (no Redis, no PostgreSQL)

```powershell
docker compose down
docker compose -f docker-compose.one.yml up -d --build
```

Your pushed repositories stay. Accounts and saved reviews are kept in PostgreSQL, so here you sign up again with the
same name (and run `hunt login` again). To go back:

```powershell
docker compose -f docker-compose.one.yml down
docker compose up -d --build api worker
```

**Never add `-v` to `down`.** It deletes your repositories, accounts and reviews.

## 3. A server on the internet

You need:

* a Linux server (Ubuntu) with a public IP address and 2 GB of memory or more;
* a domain name that points to it (a free `something.duckdns.org` name works);
* this project pushed to GitHub, with these files in it.

**Step 1. Get a server.** Any provider works. Choose Ubuntu. Write down its public IP address. In the provider's
firewall (often called "security list" or "security group"), allow incoming TCP ports **22, 80 and 443**.

**Step 2. Get a name.** Sign in at https://www.duckdns.org, type a name (for example `isai-hunt`), press *add domain*,
then put your server's IP address in the box next to it and press *update ip*.

**Step 3. Sign in to the server** from PowerShell (the user name depends on the provider, often `ubuntu` or `root`):

```powershell
ssh ubuntu@YOUR.SERVER.IP
```

**Step 4. Install Docker** (on the server):

```bash
curl -fsSL https://get.docker.com | sudo sh
```

**Step 5. Get the project and make an invite code** (change the domain in the second line):

```bash
git clone https://github.com/saicharan-r02/Code-Hunter.git && cd Code-Hunter
DOMAIN=isai-hunt.duckdns.org
printf 'CODEHUNTER_SIGNUP_CODE=%s\nPOSTGRES_PASSWORD=%s\nCODEHUNTER_DOMAIN=%s\n' "$(openssl rand -hex 16)" "$(openssl rand -hex 24)" "$DOMAIN" > .env
cat .env
```

Copy the invite code to a safe place. Give it only to people who may have an account. Do not commit `.env`.

**Step 6. Start it:**

```bash
mkdir -p repos && sudo chown 1000 repos
sudo docker compose -f docker-compose.server.yml up -d --build
sudo docker compose -f docker-compose.server.yml logs --tail=20
```

After a minute, open `https://isai-hunt.duckdns.org` and press **Sign up**. Sign up first yourself: the invite code is asked.

**Step 7. Push a project from your computer:**

```powershell
hunt login https://isai-hunt.duckdns.org
cd C:\shop
hunt remote add live https://isai-hunt.duckdns.org/Isai/shop
hunt push live main
```

**Update later** (on the server):

```bash
cd Code-Hunter && git pull && sudo docker compose -f docker-compose.server.yml up -d --build
```

**Back up** (on the server; the first line saves repositories, the second accounts and reviews):

```bash
sudo docker compose -f docker-compose.server.yml exec -T codehunter tar -C /data -czf - . > backup.tgz
sudo docker compose -f docker-compose.server.yml exec -T postgres pg_dump -U hunter codehunter > backup.sql
```

### Sign-up without an invite code

To let anyone make an account, like on GitHub, run this on the server, in the project folder:

```bash
echo 'CODEHUNTER_SIGNUP=open' >> .env
sudo docker compose -f docker-compose.server.yml up -d
```

One network address can make 5 new accounts in an hour. To go back to the invite code, remove that line from `.env`
and run the second command again. Accounts that were already made stay.

### What to know before you share the address

* Anyone with the invite code can make an account and push.
* On a public server every account except the first (the admin) can have 20 repositories and 500 MB, and pushes stop
  when less than 2 GB of disk is free. One push on the server setup can be at most 50 MB.
* There is no "forgot password" page and no e-mail.
* The server reviews code with the built-in rules. A language model needs a much bigger server.
