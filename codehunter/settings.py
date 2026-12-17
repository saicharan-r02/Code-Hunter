"""Settings (read from environment variables) and the rule that keeps your code on your own machine."""

from __future__ import annotations

import ipaddress
import os
import socket
from dataclasses import dataclass, field
from urllib.parse import urlparse


class RemoteModelRefused(Exception):
    """The model server is not on this machine or private network, so no code is sent to it."""


def ensure_local_url(url: str, allow_remote: bool = False) -> str:
    """Refuse model servers on the public internet: CodeHunter is meant to keep code local.

    Allowed: localhost, loopback and private/link-local addresses, and host names that resolve only to such
    addresses (a docker-compose service called ``ollama`` is fine). ``CODEHUNTER_ALLOW_REMOTE=1`` overrides it."""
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
    hosted_dir: str = ""            # where `hunt serve` keeps the repositories it hosts (default: <home>/hosted)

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
        s.hosted_dir = os.path.expanduser(env.get("CODEHUNTER_HOSTED_DIR", "")) or os.path.join(s.home, "hosted")
        return s

    @property
    def db_url(self) -> str:
        return self.database_url or "sqlite:///" + os.path.join(self.home, "codehunter.db").replace(os.sep, "/")
