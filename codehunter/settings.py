from __future__ import annotations

import ipaddress
import os
import socket
from dataclasses import dataclass, field
from urllib.parse import urlparse


class RemoteModelRefused(Exception):
    """The model server is not on this machine or private network, so no code is sent to it."""


def ensure_local_url(url: str, allow_remote: bool = False) -> str:
    """Keep code local by refusing model servers on public addresses."""
    host = urlparse(url).hostname or ""
    if allow_remote:
        return url
    if host == "localhost":
        return url
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, None)]
        except (socket.gaierror, UnicodeError):
            raise RemoteModelRefused(f"cannot resolve '{host}', so it cannot be shown to be local") from None
    if not addresses or not all(a.is_loopback or a.is_private or a.is_link_local for a in addresses):
        raise RemoteModelRefused(
            f"'{host}' is not a local address: CodeHunter keeps your code on your own machine. "
            "Set CODEHUNTER_ALLOW_REMOTE=1 if you really want to use a remote model server.")
    return url


def host_exists(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if host in ("", "localhost"):
        return True
    try:
        socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    return True


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    home: str = field(default_factory=lambda: os.path.expanduser(os.environ.get("CODEHUNTER_HOME", "~/.codehunter")))
    database_url: str = ""          # postgresql://user:pw@host/db  |  sqlite:///path  |  empty = SQLite in `home`
    redis_url: str = "redis://localhost:6379/0"
    ollama_url: str = "http://localhost:11434"
    chat_model: str = "qwen2.5-coder:7b"
    embed_model: str = "nomic-embed-text"
    llm: str = "auto"               # auto | ollama | offline
    embeddings: str = "auto"        # auto | ollama | hash
    similarity: float = 0.0         # 0 = use the embedder's own default
    allow_remote: bool = False
    webhook_secret: str = ""
    api_token: str = ""
    local_only: bool = False         # only this computer can reach the server (docker compose): no token needed
    hosted_dir: str = ""            # where `hunt serve` keeps the repositories it hosts (default: <home>/hosted)
    accounts: bool = False           # people sign up and log in; each has their own repositories (docker compose)
    signup_code: str = ""           # when set, only someone who knows it can make an account
    open_signup: bool = False        # CODEHUNTER_SIGNUP=open: anyone can make an account, no code asked
    account_mb: int = 500            # on a public server: storage for each account that is not the admin
    account_repos: int = 20          # ... and how many repositories it can have
    min_free_mb: int = 2048          # ... and the free disk space below which pushes are refused
    trust_proxy: bool = False        # a proxy or tunnel in front writes the visitor's address in X-Forwarded-For
    auto_review: bool = False        # `hunt serve` reviews every push by itself

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        env = os.environ
        s.database_url = env.get("CODEHUNTER_DATABASE_URL", s.database_url)
        s.redis_url = env.get("CODEHUNTER_REDIS_URL", s.redis_url)
        s.ollama_url = env.get("CODEHUNTER_OLLAMA_URL", s.ollama_url)
        s.chat_model = env.get("CODEHUNTER_CHAT_MODEL", s.chat_model)
        s.embed_model = env.get("CODEHUNTER_EMBED_MODEL", s.embed_model)
        s.llm = env.get("CODEHUNTER_LLM", s.llm).lower()
        s.embeddings = env.get("CODEHUNTER_EMBEDDINGS", s.embeddings).lower()
        s.similarity = float(env.get("CODEHUNTER_SIMILARITY", s.similarity) or 0)
        s.allow_remote = _flag("CODEHUNTER_ALLOW_REMOTE")
        s.webhook_secret = env.get("CODEHUNTER_WEBHOOK_SECRET", s.webhook_secret)
        s.api_token = env.get("CODEHUNTER_API_TOKEN", s.api_token)
        s.local_only = _flag("CODEHUNTER_LOCAL_ONLY")
        s.accounts = _flag("CODEHUNTER_ACCOUNTS")
        s.signup_code = env.get("CODEHUNTER_SIGNUP_CODE", "").strip()
        s.open_signup = env.get("CODEHUNTER_SIGNUP", "").strip().lower() == "open"
        if s.open_signup:
            s.signup_code = ""
        s.account_mb = int(env.get("CODEHUNTER_ACCOUNT_MB") or s.account_mb)
        s.account_repos = int(env.get("CODEHUNTER_ACCOUNT_REPOS") or s.account_repos)
        s.min_free_mb = int(env.get("CODEHUNTER_MIN_FREE_MB") or s.min_free_mb)
        s.trust_proxy = env.get("CODEHUNTER_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
        s.auto_review = env.get("CODEHUNTER_AUTO_REVIEW", "1").strip().lower() not in ("0", "false", "no", "off")
        s.hosted_dir = os.path.expanduser(env.get("CODEHUNTER_HOSTED_DIR", "")) or os.path.join(s.home, "hosted")
        return s

    @property
    def db_url(self) -> str:
        return self.database_url or "sqlite:///" + os.path.join(self.home, "codehunter.db").replace(os.sep, "/")
