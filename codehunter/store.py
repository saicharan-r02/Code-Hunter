
from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from array import array

SCHEMA_COMMON = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS repos(id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS files(repo TEXT NOT NULL, path TEXT NOT NULL, blob TEXT NOT NULL, lang TEXT NOT NULL DEFAULT '',
                                 size INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(repo, path));
CREATE INDEX IF NOT EXISTS files_blob ON files(blob);
CREATE TABLE IF NOT EXISTS facts(blob TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blobs(blob TEXT PRIMARY KEY, chunks INTEGER NOT NULL, embedder TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, repo TEXT NOT NULL, commit_sha TEXT NOT NULL, status TEXT NOT NULL,
                                started DOUBLE PRECISION NOT NULL, finished DOUBLE PRECISION, total INTEGER NOT NULL DEFAULT 0,
                                done INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS runs_repo ON runs(repo, started);
CREATE TABLE IF NOT EXISTS reviews(run TEXT NOT NULL, path TEXT NOT NULL, blob TEXT NOT NULL, status TEXT NOT NULL,
                                   data TEXT NOT NULL, seconds DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY(run, path));
CREATE TABLE IF NOT EXISTS suggestions(key TEXT PRIMARY KEY, data TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
"""


def _vec_text(vec) -> str:
    return "[" + ",".join(f"{float(x):.7g}" for x in vec) + "]"


def _cosine(a, b) -> float:
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    return dot / math.sqrt(na * nb) if na and nb else 0.0


class Db:
    def __init__(self, url: str):
        self.url = url
        self.kind = "sqlite" if url.startswith("sqlite:") else "postgres"
        self._local = threading.local()                         # Each thread owns its connection.
        self._ph = "?" if self.kind == "sqlite" else "%s"
        if self.kind == "sqlite":
            self.path = url[len("sqlite:///"):]
            if os.path.dirname(self.path):
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
        elif not url.startswith(("postgres://", "postgresql://")):
            raise ValueError(f"unsupported database url (use postgresql://... or sqlite:///...): {url!r}")

    def _connect(self):
        if self.kind == "sqlite":
            conn = sqlite3.connect(self.path, timeout=60, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=60000")
            return conn
        import psycopg
        from psycopg.rows import dict_row
        return psycopg.connect(self.url, autocommit=True, row_factory=dict_row)

    @property
    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = self._connect()
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def _sql(self, sql: str) -> str:
        return sql.replace("?", self._ph)

    def run(self, sql: str, params=()) -> None:
        self.conn.execute(self._sql(sql), tuple(params))

    def many(self, sql: str, rows) -> None:
        rows = [tuple(r) for r in rows]
        if not rows:
            return
        if self.kind == "sqlite":
            self.conn.executemany(self._sql(sql), rows)
        else:
            with self.conn.cursor() as cur:
                cur.executemany(self._sql(sql), rows)

    def all(self, sql: str, params=()) -> list[dict]:
        cur = self.conn.execute(self._sql(sql), tuple(params))
        return [dict(r) for r in cur.fetchall()]

    def one(self, sql: str, params=()) -> dict | None:
        rows = self.all(sql, params)
        return rows[0] if rows else None

    @contextlib.contextmanager
    def tx(self):
        if self.kind == "sqlite":
            # Acquire SQLite's write lock before the transaction starts.
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
        else:
            with self.conn.transaction():
                yield


class Store:
    def __init__(self, url: str):
        self.db = Db(url)
        self.kind = self.db.kind
        self._init_schema()

    def _init_schema(self) -> None:
        db = self.db
        if self.kind == "postgres":
            with contextlib.suppress(Exception):
                db.run("SELECT pg_advisory_lock(7263001)")
            try:
                db.run("CREATE EXTENSION IF NOT EXISTS vector")
                for stmt in SCHEMA_COMMON.split(";"):
                    if stmt.strip():
                        db.run(stmt)
            finally:
                db.run("SELECT pg_advisory_unlock(7263001)")
        else:
            for stmt in SCHEMA_COMMON.split(";"):
                if stmt.strip():
                    db.run(stmt)
        self._chunks_table()

    def _chunks_table(self, dim: int | None = None) -> bool:
        db = self.db
        if self.kind == "sqlite":
            db.run("CREATE TABLE IF NOT EXISTS chunks(blob TEXT NOT NULL, ord INTEGER NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,"
                   " start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, text TEXT NOT NULL, embedding BLOB, PRIMARY KEY(blob, ord))")
            return True
        have = db.one("SELECT to_regclass('chunks') AS t")["t"]
        if have:
            return True
        if dim is None:
            return False
        db.run(f"CREATE TABLE IF NOT EXISTS chunks(blob TEXT NOT NULL, ord INTEGER NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,"
               f" start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, text TEXT NOT NULL, embedding vector({int(dim)}), PRIMARY KEY(blob, ord))")
        return True

    def close(self) -> None:
        self.db.close()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.db.one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.db.run("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def use_embedder(self, name: str, dim: int) -> bool:
        current = self.get_meta("embedder")
        reset = current is not None and current != f"{name}/{dim}"
        with self.db.tx():
            if reset:
                # Existing vectors are invalid for a different embedder or dimension.
                self.db.run("DROP TABLE IF EXISTS chunks")
                self.db.run("DELETE FROM blobs")
            self._chunks_table(dim)
            self.set_meta("embedder", f"{name}/{dim}")
        return reset

    def register_repo(self, repo_id: str, path: str, name: str) -> None:
        self.db.run("INSERT INTO repos(id, path, name, created) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET path=excluded.path, name=excluded.name",
                    (repo_id, path, name, time.time()))

    def repos(self) -> list[dict]:
        return self.db.all("SELECT id, path, name, created FROM repos ORDER BY name")

    def file_map(self, repo: str) -> dict[str, str]:
        return {r["path"]: r["blob"] for r in self.db.all("SELECT path, blob FROM files WHERE repo=?", (repo,))}

    def set_files(self, repo: str, upserts: dict[str, tuple[str, str, int]], removed: list[str] = ()) -> None:
        with self.db.tx():
            self.db.many("DELETE FROM files WHERE repo=? AND path=?", [(repo, p) for p in removed])
            self.db.many("INSERT INTO files(repo, path, blob, lang, size) VALUES(?,?,?,?,?) "
                         "ON CONFLICT(repo, path) DO UPDATE SET blob=excluded.blob, lang=excluded.lang, size=excluded.size",
                         [(repo, p, b, lang, size) for p, (b, lang, size) in upserts.items()])

    def files(self, repo: str) -> list[dict]:
        return self.db.all("SELECT path, blob, lang, size FROM files WHERE repo=? ORDER BY path", (repo,))

    def blob_version(self, blob: str) -> int | None:
        row = self.db.one("SELECT version FROM blobs WHERE blob=?", (blob,))
        return row["version"] if row else None

    def current_blobs(self, version: int) -> set[str]:
        return {r["blob"] for r in self.db.all("SELECT blob FROM blobs WHERE version=?", (version,))}

    def put_blob(self, blob: str, facts: dict | None, chunks: list, vectors: list, embedder: str, version: int = 0) -> None:
        # Replace blob data atomically so concurrent workers can safely retry.
        with self.db.tx():
            self.db.run("DELETE FROM chunks WHERE blob=?", (blob,))
            rows = []
            for i, (c, v) in enumerate(zip(chunks, vectors)):
                emb = array("f", v).tobytes() if self.kind == "sqlite" else _vec_text(v)
                rows.append((blob, i, c.kind, c.name, c.start, c.end, c.text, emb))
            marker = "?" if self.kind == "sqlite" else "?::vector"
            self.db.many(f"INSERT INTO chunks(blob, ord, kind, name, start_line, end_line, text, embedding) VALUES(?,?,?,?,?,?,?,{marker})", rows)
            if facts is not None:
                self.db.run("INSERT INTO facts(blob, version, data) VALUES(?,?,?) ON CONFLICT(blob) DO UPDATE SET version=excluded.version, data=excluded.data",
                            (blob, facts.get("v", 0), json.dumps(facts, separators=(",", ":"))))
            self.db.run("INSERT INTO blobs(blob, chunks, embedder, version) VALUES(?,?,?,?) "
                        "ON CONFLICT(blob) DO UPDATE SET chunks=excluded.chunks, embedder=excluded.embedder, version=excluded.version",
                        (blob, len(chunks), embedder, version))

    def put_facts(self, blob: str, facts: dict | None, version: int) -> None:
        with self.db.tx():
            if facts is not None:
                self.db.run("INSERT INTO facts(blob, version, data) VALUES(?,?,?) ON CONFLICT(blob) DO UPDATE SET version=excluded.version, data=excluded.data",
                            (blob, facts.get("v", 0), json.dumps(facts, separators=(",", ":"))))
            else:
                self.db.run("DELETE FROM facts WHERE blob=?", (blob,))
            self.db.run("UPDATE blobs SET version=? WHERE blob=?", (version, blob))

    def get_facts(self, blob: str, version: int | None = None) -> dict | None:
        row = self.db.one("SELECT version, data FROM facts WHERE blob=?", (blob,))
        if not row or (version is not None and row["version"] != version):
            return None
        return json.loads(row["data"])

    def facts_for(self, repo: str, version: int | None = None) -> dict[str, dict]:
        rows = self.db.all("SELECT f.path AS path, x.version AS version, x.data AS data FROM files f JOIN facts x ON x.blob=f.blob WHERE f.repo=?", (repo,))
        return {r["path"]: json.loads(r["data"]) for r in rows if version is None or r["version"] == version}

    def gc(self) -> int:
        orphans = [r["blob"] for r in self.db.all("SELECT b.blob AS blob FROM blobs b LEFT JOIN files f ON f.blob=b.blob WHERE f.blob IS NULL")]
        orphans += [r["blob"] for r in self.db.all("SELECT x.blob AS blob FROM facts x LEFT JOIN files f ON f.blob=x.blob LEFT JOIN blobs b ON b.blob=x.blob "
                                                  "WHERE f.blob IS NULL AND b.blob IS NULL")]
        orphans = sorted(set(orphans))
        with self.db.tx():
            for blob in orphans:
                for table in ("chunks", "facts", "blobs"):
                    self.db.run(f"DELETE FROM {table} WHERE blob=?", (blob,))
        return len(orphans)

    def forget_repo(self, repo: str) -> None:
        with self.db.tx():
            for run in self.db.all("SELECT id FROM runs WHERE repo=?", (repo,)):
                self.db.run("DELETE FROM reviews WHERE run=?", (run["id"],))
            for table in ("runs", "files"):
                self.db.run(f"DELETE FROM {table} WHERE repo=?", (repo,))
            self.db.run("DELETE FROM repos WHERE id=?", (repo,))
        self.gc()

    def counts(self, repo: str | None = None) -> dict:
        if repo:
            files = self.db.one("SELECT COUNT(*) AS n FROM files WHERE repo=?", (repo,))["n"]
            chunks = self.db.one("SELECT COUNT(*) AS n FROM chunks c JOIN files f ON f.blob=c.blob WHERE f.repo=?", (repo,))["n"]
        else:
            files = self.db.one("SELECT COUNT(*) AS n FROM files")["n"]
            chunks = self.db.one("SELECT COUNT(*) AS n FROM chunks")["n"]
        return {"files": files, "chunks": chunks, "blobs": self.db.one("SELECT COUNT(*) AS n FROM blobs")["n"]}

    def neighbours(self, repo: str, path: str, k: int = 3, min_sim: float = 0.85) -> list[dict]:
        if self.kind == "postgres":
            return self._neighbours_pg(repo, path, k, min_sim)
        return self._neighbours_sqlite(repo, path, k, min_sim)

    def _neighbours_pg(self, repo, path, k, min_sim):
        mine = self.db.all("SELECT c.blob AS blob, c.ord AS ord, c.name AS name, c.kind AS kind, c.start_line AS s, c.end_line AS e "
                           "FROM chunks c JOIN files f ON f.blob=c.blob WHERE f.repo=? AND f.path=? ORDER BY c.ord", (repo, path))
        out = []
        for m in mine:
            rows = self.db.all(
                "SELECT f.path AS path, o.name AS name, o.kind AS kind, o.start_line AS s, o.end_line AS e, "
                "1 - (o.embedding <=> src.embedding) AS sim "
                "FROM chunks src, chunks o JOIN files f ON f.blob=o.blob "
                "WHERE src.blob=? AND src.ord=? AND f.repo=? AND f.path<>? AND o.embedding IS NOT NULL "
                "ORDER BY o.embedding <=> src.embedding LIMIT ?", (m["blob"], m["ord"], repo, path, k))
            for r in rows:
                if r["sim"] >= min_sim:
                    out.append(self._pair(m, r, float(r["sim"])))
        return out

    def _neighbours_sqlite(self, repo, path, k, min_sim):
        rows = self.db.all("SELECT f.path AS path, c.blob AS blob, c.ord AS ord, c.name AS name, c.kind AS kind, c.start_line AS s, c.end_line AS e, c.embedding AS emb "
                           "FROM chunks c JOIN files f ON f.blob=c.blob WHERE f.repo=?", (repo,))
        decoded = []
        for r in rows:
            v = array("f")
            v.frombytes(r["emb"])
            decoded.append((r, v))
        mine = [(r, v) for r, v in decoded if r["path"] == path]
        others = [(r, v) for r, v in decoded if r["path"] != path]
        out = []
        for m, mv in sorted(mine, key=lambda t: t[0]["ord"]):
            scored = sorted(((_cosine(mv, ov), o) for o, ov in others), key=lambda t: -t[0])[:k]
            for sim, o in scored:
                if sim >= min_sim:
                    out.append(self._pair(m, o, sim))
        return out

    @staticmethod
    def _pair(m, o, sim):
        return {"chunk": {"name": m["name"], "kind": m["kind"], "start": m["s"], "end": m["e"]},
                "other": {"path": o["path"], "name": o["name"], "kind": o["kind"], "start": o["s"], "end": o["e"]},
                "similarity": round(sim, 4)}

    def start_run(self, repo: str, commit: str, total: int) -> str:
        run = uuid.uuid4().hex[:12]
        self.db.run("INSERT INTO runs(id, repo, commit_sha, status, started, total, done) VALUES(?,?,?,?,?,?,0)",
                    (run, repo, commit, "running" if total else "done", time.time(), total))
        if not total:
            self.db.run("UPDATE runs SET finished=? WHERE id=?", (time.time(), run))
        return run

    def save_review(self, run: str, path: str, blob: str, status: str, data: dict, seconds: float = 0.0) -> tuple[int, int]:
        # Serialize concurrent finishers so only one observes completion.
        with self.db.tx():
            if self.kind == "postgres":
                # Lock the run row while counting concurrent finishers.
                self.db.run("SELECT id FROM runs WHERE id=? FOR UPDATE", (run,))
            self.db.run("INSERT INTO reviews(run, path, blob, status, data, seconds) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(run, path) DO UPDATE SET blob=excluded.blob, status=excluded.status, data=excluded.data, seconds=excluded.seconds",
                        (run, path, blob, status, json.dumps(data, separators=(",", ":")), seconds))
            n = self.db.one("SELECT COUNT(*) AS n FROM reviews WHERE run=?", (run,))["n"]
            self.db.run("UPDATE runs SET done=? WHERE id=?", (n, run))
            total = self.db.one("SELECT total FROM runs WHERE id=?", (run,))["total"]
        return n, total

    def finish_run(self, run: str, status: str, summary: dict) -> None:
        self.db.run("UPDATE runs SET status=?, finished=?, summary=? WHERE id=?", (status, time.time(), json.dumps(summary), run))

    def update_run_summary(self, run: str, extra: dict) -> None:
        lock = " FOR UPDATE" if self.kind == "postgres" else ""         # Serialize concurrent PostgreSQL updates.
        with self.db.tx():
            row = self.db.one("SELECT summary FROM runs WHERE id=?" + lock, (run,))
            merged = {**json.loads(row["summary"]), **extra} if row else dict(extra)
            self.db.run("UPDATE runs SET summary=? WHERE id=?", (json.dumps(merged), run))

    def get_run(self, run: str) -> dict | None:
        row = self.db.one("SELECT * FROM runs WHERE id=?", (run,))
        if row:
            row["summary"] = json.loads(row["summary"])
        return row

    def runs(self, repo: str | None = None, limit: int = 20) -> list[dict]:
        sql = "SELECT * FROM runs" + (" WHERE repo=?" if repo else "") + " ORDER BY started DESC LIMIT ?"
        rows = self.db.all(sql, ((repo, limit) if repo else (limit,)))
        for r in rows:
            r["summary"] = json.loads(r["summary"])
        return rows

    def latest_run(self, repo: str) -> dict | None:
        rows = self.runs(repo, 1)
        return rows[0] if rows else None

    def reviews(self, run: str) -> list[dict]:
        rows = self.db.all("SELECT path, blob, status, data, seconds FROM reviews WHERE run=? ORDER BY path", (run,))
        for r in rows:
            r["data"] = json.loads(r["data"])
        return rows

    def review_paths(self, run: str) -> set[str]:
        return {r["path"] for r in self.db.all("SELECT path FROM reviews WHERE run=?", (run,))}

    def get_review(self, run: str, path: str) -> dict | None:
        row = self.db.one("SELECT path, blob, status, data, seconds FROM reviews WHERE run=? AND path=?", (run, path))
        if row:
            row["data"] = json.loads(row["data"])
        return row

    def last_review_for_blob(self, repo: str, blob: str) -> dict | None:
        row = self.db.one("SELECT r.path AS path, r.blob AS blob, r.status AS status, r.data AS data, r.seconds AS seconds FROM reviews r "
                          "JOIN runs u ON u.id=r.run WHERE u.repo=? AND r.blob=? AND r.status='ok' ORDER BY u.started DESC LIMIT 1", (repo, blob))
        if row:
            row["data"] = json.loads(row["data"])
        return row

    def get_suggestion(self, key: str) -> dict | None:
        row = self.db.one("SELECT data FROM suggestions WHERE key=?", (key,))
        return json.loads(row["data"]) if row else None

    def put_suggestion(self, key: str, data: dict) -> None:
        self.db.run("INSERT INTO suggestions(key, data, created) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET data=excluded.data, created=excluded.created",
                    (key, json.dumps(data), time.time()))
