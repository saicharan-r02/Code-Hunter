from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
import uuid

from . import hosting
from .errors import GitError
from .store import Db

SESSION_SECONDS = 30 * 24 * 3600
MIN_PASSWORD, MAX_PASSWORD, MAX_USERNAME = 8, 200, 39
TOKEN_PREFIX = "hunt_"
MAX_TOKENS = 50
FAILURES_ALLOWED, FAILURE_WINDOW = 10, 15 * 60          # wrong passwords per caller and name, then wait
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS users(name_key TEXT PRIMARY KEY, username TEXT NOT NULL, password TEXT NOT NULL, "
    "created DOUBLE PRECISION NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, name_key TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tokens(id TEXT PRIMARY KEY, name_key TEXT NOT NULL, label TEXT NOT NULL, "
    "token_hash TEXT NOT NULL UNIQUE, created DOUBLE PRECISION NOT NULL, used DOUBLE PRECISION)",
    "CREATE TABLE IF NOT EXISTS repo_access(repo_key TEXT PRIMARY KEY, visibility TEXT NOT NULL)",
)


class AccountError(Exception):
    """Something the person can act on; ``status`` is the HTTP status that says it."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def password_matches(password: str, stored: str) -> bool:
    try:
        _, salt, key = stored.split("$")
        given = hash_password(password, base64.b64decode(salt)).split("$")[2]
    except (ValueError, UnicodeEncodeError):
        return False
    return hmac.compare_digest(given, key)


def check_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise AccountError(f"the password needs at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise AccountError(f"the password can have at most {MAX_PASSWORD} characters")
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        raise AccountError("the password has a character that cannot be used") from None
    return password


def check_username(username: str) -> str:
    username = (username or "").strip() if isinstance(username, str) else ""
    if len(username) > MAX_USERNAME:
        raise AccountError(f"a user name can have at most {MAX_USERNAME} characters")
    try:
        return hosting.check_name("user", username)
    except GitError as exc:
        raise AccountError(str(exc)) from None


def _repo_key(owner: str, name: str) -> str:
    return f"{owner}/{hosting.clean_repo_name(name)}".lower()


def _public(row: dict) -> dict:
    return {"name": row["username"], "key": row["name_key"], "admin": bool(row["is_admin"]), "created": row["created"]}


class Accounts:
    def __init__(self, db_url: str, signup_code: str = ""):
        self.db = Db(db_url)
        self.signup_code = signup_code
        self._failures: dict[tuple[str, str], list[float]] = {}
        self._guard = threading.Lock()
        self._unknown = hash_password(secrets.token_hex(16))        # to take the same time for a name nobody has
        for statement in SCHEMA:
            self.db.run(statement)

    def close(self) -> None:
        self.db.close()

    def count(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM users")["n"]

    def user(self, name: str) -> dict | None:
        row = self.db.one("SELECT * FROM users WHERE name_key=?", ((name or "").lower(),))
        return _public(row) if row else None

    def register(self, username: str, password: str, code: str = "", caller: str = "") -> dict:
        if self.signup_code:
            who = (caller, "\0invite")                              # no user name can be this
            self._attempt(who)
            if not hmac.compare_digest(str(code or "").strip().encode(), self.signup_code.encode()):
                raise AccountError("this server needs an invite code to sign up, and that one is not right", 403)
            self._succeeded(who)
        username, password = check_username(username), check_password(password)
        key, hashed = username.lower(), hash_password(password)
        taken = AccountError(f"the user name '{username}' is already taken", 409)
        with self.db.tx():
            if self.db.one("SELECT 1 AS x FROM users WHERE name_key=?", (key,)):
                raise taken
            first = 0 if self.db.one("SELECT 1 AS x FROM users LIMIT 1") else 1
            self.db.run("INSERT INTO users(name_key, username, password, created, is_admin) VALUES(?,?,?,?,?)"
                        " ON CONFLICT(name_key) DO NOTHING", (key, username, hashed, time.time(), first))
        row = self.db.one("SELECT * FROM users WHERE name_key=?", (key,))
        if row["password"] != hashed:                               # someone else took the name a moment earlier
            raise taken
        return _public(row)

    def _attempt(self, who: tuple[str, str]) -> None:
        """Count attempts before checking so concurrent failures cannot bypass the limit."""
        now = time.time()
        with self._guard:
            recent = [t for t in self._failures.get(who, ()) if now - t < FAILURE_WINDOW]
            if len(recent) >= FAILURES_ALLOWED:
                self._failures[who] = recent
                raise AccountError("too many wrong tries; wait 15 minutes and try again", 429)
            if len(self._failures) > 10000:                          # never grow without bound
                self._failures.clear()
            self._failures[who] = recent + [now]

    def _succeeded(self, who: tuple[str, str]) -> None:
        with self._guard:
            self._failures.pop(who, None)

    def verify(self, username: str, password: str, caller: str = "") -> dict:

        key = str(username or "").strip().lower()[:MAX_USERNAME + 1]
        who = (caller, key)
        self._attempt(who)
        row = self.db.one("SELECT * FROM users WHERE name_key=?", (key,))
        good = isinstance(password, str) and len(password) <= MAX_PASSWORD and \
            password_matches(password, row["password"] if row else self._unknown)
        if not row or not good:
            raise AccountError("wrong user name or password", 401)
        self._succeeded(who)
        return _public(row)

    def change_password(self, user: dict, old: str, new: str, caller: str = "") -> None:
        self.verify(user["name"], old, caller)
        hashed = hash_password(check_password(new))
        with self.db.tx():
            self.db.run("UPDATE users SET password=? WHERE name_key=?", (hashed, user["key"]))
            self.db.run("DELETE FROM sessions WHERE name_key=?", (user["key"],))        # everyone signs in again

    def start_session(self, user: dict) -> str:
        secret = secrets.token_urlsafe(32)
        self.db.run("DELETE FROM sessions WHERE expires<?", (time.time(),))
        self.db.run("INSERT INTO sessions(token_hash, name_key, expires) VALUES(?,?,?)",
                    (_digest(secret), user["key"], time.time() + SESSION_SECONDS))
        return secret

    def session_user(self, secret: str) -> dict | None:
        if not secret:
            return None
        row = self.db.one("SELECT u.* FROM sessions s JOIN users u ON u.name_key=s.name_key WHERE s.token_hash=? AND s.expires>?",
                          (_digest(secret), time.time()))
        return _public(row) if row else None

    def end_session(self, secret: str) -> None:
        self.db.run("DELETE FROM sessions WHERE token_hash=?", (_digest(secret),))

    def create_token(self, user: dict, label: str) -> tuple[str, str]:
        """Return the secret once; only its hash is stored."""
        label = " ".join(str(label or "").split())[:60] or "access token"
        if len(self.tokens(user)) >= MAX_TOKENS:
            raise AccountError(f"you already have {MAX_TOKENS} access tokens; delete one you do not use", 409)
        ident, secret = uuid.uuid4().hex[:12], TOKEN_PREFIX + secrets.token_urlsafe(32)
        self.db.run("INSERT INTO tokens(id, name_key, label, token_hash, created, used) VALUES(?,?,?,?,?,NULL)",
                    (ident, user["key"], label, _digest(secret), time.time()))
        return ident, secret

    def token_user(self, secret: str) -> dict | None:
        if not secret or not secret.startswith(TOKEN_PREFIX):
            return None
        hashed = _digest(secret)
        row = self.db.one("SELECT u.*, t.used AS used FROM tokens t JOIN users u ON u.name_key=t.name_key WHERE t.token_hash=?", (hashed,))
        if not row:
            return None
        if not row["used"] or time.time() - row["used"] > 60:
            self.db.run("UPDATE tokens SET used=? WHERE token_hash=?", (time.time(), hashed))
        return _public(row)

    def tokens(self, user: dict) -> list[dict]:
        return self.db.all("SELECT id, label, created, used FROM tokens WHERE name_key=? ORDER BY created DESC", (user["key"],))

    def delete_token(self, user: dict, ident: str) -> None:
        self.db.run("DELETE FROM tokens WHERE name_key=? AND id=?", (user["key"], ident))

    def revoke(self, secret: str) -> None:
        self.db.run("DELETE FROM tokens WHERE token_hash=?", (_digest(secret),))

    def visibility(self, owner: str, name: str) -> str:
        row = self.db.one("SELECT visibility FROM repo_access WHERE repo_key=?", (_repo_key(owner, name),))
        return row["visibility"] if row else "private"

    def set_visibility(self, owner: str, name: str, visibility: str) -> None:
        if visibility not in ("public", "private"):
            raise AccountError("visibility is 'public' or 'private'")
        self.db.run("INSERT INTO repo_access(repo_key, visibility) VALUES(?,?) ON CONFLICT(repo_key) DO UPDATE SET visibility=excluded.visibility",
                    (_repo_key(owner, name), visibility))

    def forget_access(self, owner: str, name: str) -> None:
        self.db.run("DELETE FROM repo_access WHERE repo_key=?", (_repo_key(owner, name),))

    @staticmethod
    def can_write(user: dict | None, owner: str) -> bool:
        return bool(user) and user["key"] == str(owner).lower()

    def can_read(self, user: dict | None, owner: str, name: str) -> bool:
        return self.can_write(user, owner) or self.visibility(owner, name) == "public"
