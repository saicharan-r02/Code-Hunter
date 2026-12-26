from __future__ import annotations

import getpass
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from .errors import GitError


def origin_of(url: str) -> str:
    parts = urllib.parse.urlsplit(url if "://" in url else "http://" + url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise GitError(f"'{url}' is not the address of a server (it looks like http://localhost:8765)")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}{f':{parts.port}' if parts.port else ''}"


def credentials_path() -> str:
    return os.path.join(os.path.expanduser(os.environ.get("CODEHUNTER_HOME", "~/.codehunter")), "credentials.json")


def _load() -> dict:
    try:
        with open(credentials_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _store(data: dict) -> None:
    path = credentials_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.{os.getpid()}.tmp"
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=1)
    os.replace(temporary, path)


def lookup(url: str) -> tuple[str, str] | None:
    try:
        entry = _load().get(origin_of(url))
    except (GitError, ValueError):
        return None
    if isinstance(entry, dict) and entry.get("username") and entry.get("token"):
        return str(entry["username"]), str(entry["token"])
    return None


def save(url: str, username: str, token: str) -> None:
    data = _load()
    data[origin_of(url)] = {"username": username, "token": token}
    _store(data)


def remove(url: str) -> bool:
    data = _load()
    if data.pop(origin_of(url), None) is None:
        return False
    _store(data)
    return True


def _call(origin: str, path: str, body: dict | None = None, token: str = "") -> dict:
    from .transport import _opener
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    try:
        with _opener.open(urllib.request.Request(origin + path, data=data, headers=headers), timeout=30) as resp:
            answer = json.loads(resp.read(1_000_000))
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read(100_000))["error"]
        except (ValueError, KeyError, TypeError):
            message = f"the server answered HTTP {exc.code}"
        raise GitError(message) from None
    except urllib.error.URLError as exc:
        raise GitError(f"unable to reach '{origin}': {exc.reason}") from None
    except ValueError:
        raise GitError(f"'{origin}' is not a hunt server") from None
    if not isinstance(answer, dict):
        raise GitError(f"'{origin}' is not a hunt server")
    return answer


def has_accounts(origin: str) -> bool:
    # Probe server capabilities without sending credentials.
    try:
        return _call(origin, "/api/config").get("accounts") is True
    except GitError:
        return False


def _warn_if_open(origin: str) -> None:
    host = urllib.parse.urlsplit(origin).hostname
    if origin.startswith("http://") and host not in ("localhost", "127.0.0.1", "::1"):
        print(f"warning: {origin} is not encrypted (http): your password can be read on the way. Use https where you can.",
              file=sys.stderr)


def sign_in(url: str, username: str = "") -> str:
    origin = origin_of(url)
    _warn_if_open(origin)
    try:
        if not username:
            print(f"Sign in to {origin}  (no account yet? open {origin}/#signup)", file=sys.stderr)
            print("User name: ", end="", file=sys.stderr, flush=True)
            username = input().strip()
        password = getpass.getpass(f"Password for {username}: ")
    except (EOFError, KeyboardInterrupt):
        raise GitError("sign-in cancelled") from None
    answer = _call(origin, "/api/tokens/login", {"username": username, "password": password,
                                                  "label": f"hunt on {socket.gethostname()}"})
    save(origin, str(answer["username"]), str(answer["token"]))
    return str(answer["username"])


def offer(url: str) -> bool:
    if urllib.parse.urlsplit(url).username or os.environ.get("CODEHUNTER_TOKEN"):
        return False                                        # they chose how to sign in; do not ask again
    if not (sys.stdin and sys.stdin.isatty() and sys.stderr.isatty()):
        return False
    try:
        origin = origin_of(url)
    except GitError:
        return False
    if not has_accounts(origin):
        return False                                        # never ask for a password on behalf of another service
    sign_in(origin)
    return True


def cmd_login(args) -> int:
    origin = origin_of(args.url)
    if not has_accounts(origin):
        raise GitError(f"'{origin}' is not a hunt server with accounts (is it running? nothing to sign in to)")
    name = sign_in(origin, args.username)
    print(f"Signed in to {origin} as {name}. push, pull and clone work there now.")
    print(f"Your repositories: {origin}/{name}/<repository>")
    return 0


def cmd_logout(args) -> int:
    origin = origin_of(args.url)
    saved = lookup(origin)
    if saved:
        try:
            _call(origin, "/api/logout", {}, token=saved[1])    # Revoke the token on the server.
        except GitError as exc:
            print(f"warning: the server could not be told ({exc}); sign this computer out on its Settings page", file=sys.stderr)
    print(f"Signed out of {origin}." if remove(origin) else f"You were not signed in to {origin}.")
    return 0


def register(add) -> None:
    p = add("login", cmd_login, "sign in to a hunt server: push and clone there without typing a password again")
    p.add_argument("url", help="the server, such as http://localhost:8765")
    p.add_argument("--username", "-u", default="")

    p = add("logout", cmd_logout, "forget the saved sign-in of a hunt server")
    p.add_argument("url")
