from __future__ import annotations

import base64
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Iterator

from . import signin
from .errors import GitError
from .trace import explain

AGENT = "codehunter/1.0"
USER_AGENT = f"git/2.43.0 ({AGENT})"
ZERO_SHA = "0" * 40


class AuthRequired(GitError):
    """The remote requires authentication."""


def pkt_line(payload: str | bytes) -> bytes:
    if isinstance(payload, str):
        payload = payload.encode()
    return f"{len(payload) + 4:04x}".encode() + payload


def pkt_lines(data: bytes) -> Iterator[bytes | None]:
    pos, n = 0, len(data)
    while pos < n:
        try:
            length = int(data[pos:pos + 4], 16)
        except ValueError:
            raise GitError("malformed pkt-line from server") from None
        if length < 4:                    # 0000 flush, 0001 delim, 0002 response-end
            yield None
            pos += 4
            continue
        if pos + length > n:
            raise GitError("truncated pkt-line from server")
        yield data[pos + 4:pos + length]
        pos += length


def split_credentials(url: str) -> tuple[str, str | None]:
    """Strip URL credentials and return an HTTP Basic header."""
    parts = urllib.parse.urlsplit(url)
    if parts.username is not None:
        user = urllib.parse.unquote(parts.username)
        password = urllib.parse.unquote(parts.password or "")
        host = parts.hostname or ""
        host = f"[{host}]" if ":" in host else host
        if parts.port:
            host += f":{parts.port}"
        clean = urllib.parse.urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))
    else:
        clean, user, password = url, "", ""
        token = os.environ.get("CODEHUNTER_TOKEN")
        if token:
            user, password = "codehunter", token
        else:
            user, password = signin.lookup(url) or ("", "")
    if not user and not password:
        return clean, None
    return clean, "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class _KeepAuthOnSameHost(urllib.request.HTTPRedirectHandler):
    """Drop credentials when a redirect changes hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and (urllib.parse.urlsplit(newurl).netloc
                                != urllib.parse.urlsplit(req.full_url).netloc):
            new.headers.pop("Authorization", None)
            new.unredirected_hdrs.pop("Authorization", None)
        return new


_opener = urllib.request.build_opener(_KeepAuthOnSameHost)


def open_url(url: str, data: bytes | None = None, headers: dict | None = None,
             auth: str | None = None):
    hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
    if auth:
        hdrs["Authorization"] = auth
    req = urllib.request.Request(url, data=data, headers=hdrs)
    shown = url.split("/info/refs")[0]
    try:
        return _opener.open(req, timeout=120)
    except urllib.error.HTTPError as e:
        hunt = (e.headers.get("Server") or "").startswith("CodeHunter")
        if e.code == 401:
            how = f"; sign in with: hunt login {signin.origin_of(url)}" if hunt else \
                  "; put credentials in the URL (https://user:token@host/path) or set CODEHUNTER_TOKEN"
            raise AuthRequired(f"authentication required for '{shown}' [HTTP 401]{how}") from None
        if e.code in (403, 413) and hunt:                       # our own server says why
            why = e.read(500).decode("utf-8", "replace").strip()
            raise GitError(f"{why} [HTTP {e.code}]") from None
        if e.code in (403, 404):
            raise GitError(f"repository '{shown}' not found (or access denied) "
                           f"[HTTP {e.code}]") from None
        raise GitError(f"server returned HTTP {e.code} for '{shown}'") from None
    except urllib.error.URLError as e:
        raise GitError(f"unable to access '{shown}': {e.reason}") from None


@dataclass
class RemoteInfo:
    base_url: str
    refs: list[tuple[str, str]] = field(default_factory=list)   # (name, sha), incl. HEAD
    caps: dict[str, str] = field(default_factory=dict)
    symrefs: dict[str, str] = field(default_factory=dict)       # e.g. HEAD -> refs/heads/main
    auth: str | None = None

    @property
    def default_branch(self) -> str | None:
        target = self.symrefs.get("HEAD")
        if target and target.startswith("refs/heads/"):
            return target[len("refs/heads/"):]
        head = dict(self.refs).get("HEAD")          # older servers: guess from the sha
        branches = [n[len("refs/heads/"):] for n, s in self.refs
                    if n.startswith("refs/heads/") and s == head]
        for preferred in ("main", "master"):
            if preferred in branches:
                return preferred
        return branches[0] if branches else None


def discover(url: str, service: str = "git-upload-pack") -> RemoteInfo:
    try:
        return _discover(url, service)
    except AuthRequired:
        if not signin.offer(url):               # a hunt server, and someone to ask: sign in and try once more
            raise
        return _discover(url, service)


def _discover(url: str, service: str) -> RemoteInfo:
    url, auth = split_credentials(url.rstrip("/"))
    if not url.startswith(("http://", "https://")):
        raise GitError("only http(s) remotes are supported")
    with open_url(f"{url}/info/refs?service={service}", auth=auth) as resp:
        ctype = resp.headers.get("Content-Type", "")
        body = resp.read()
        final_url = resp.geturl()      # follow redirects (e.g. github.com/x/y -> .../y.git)
    if f"x-{service}-advertisement" not in ctype:
        raise GitError("remote does not support the smart HTTP protocol "
                       "(dumb HTTP servers are not supported)")

    info = RemoteInfo(base_url=final_url.split("/info/refs")[0], auth=auth)
    for pkt in pkt_lines(body):
        if pkt is None or pkt.startswith((b"#", b"version ")):
            continue
        line = pkt.rstrip(b"\n")
        if b"\0" in line:                                  # capabilities ride on the first ref
            line, _, caps = line.partition(b"\0")
            for cap in caps.decode().split():
                key, _, value = cap.partition("=")
                if key == "symref":
                    src, _, dst = value.partition(":")
                    info.symrefs[src] = dst
                else:
                    info.caps[key] = value
        sha, _, name = line.decode().partition(" ")
        if name == "capabilities^{}" or name.endswith("^{}"):   # empty repo / peeled tag
            continue
        info.refs.append((name, sha))
    explain(f"GET {info.base_url}/info/refs?service={service} -> {len(info.refs)} refs, "
            f"capabilities: {', '.join(sorted(info.caps)) or 'none'}")
    return info


def demux_sideband(response: bytes) -> bytes:
    data = bytearray()
    for pkt in pkt_lines(response):
        if not pkt:
            continue
        channel = pkt[0]
        if channel == 1:
            data += pkt[1:]
        elif channel == 3:
            raise GitError("remote error: " + pkt[1:].decode("utf-8", "replace").strip())
        elif channel == 2:
            explain("remote: " + pkt[1:].decode("utf-8", "replace").strip())
        # anything else is an ACK/NAK line sent before the multiplexed data begins
    return bytes(data)


def fetch_pack(info: RemoteInfo, wants: list[str], haves: list[str] = ()) -> bytes:
    caps = [c for c in ("side-band-64k", "ofs-delta", "no-progress") if c in info.caps]
    if "side-band-64k" not in info.caps and "side-band" in info.caps:
        caps.append("side-band")
    caps.append(f"agent={AGENT}")
    sideband = any(c.startswith("side-band") for c in caps)

    body = b"".join(
        pkt_line(f"want {sha}" + (" " + " ".join(caps) if i == 0 else "") + "\n")
        for i, sha in enumerate(wants))
    body += b"0000"
    body += b"".join(pkt_line(f"have {sha}\n") for sha in haves)
    body += pkt_line("done\n")

    with open_url(info.base_url + "/git-upload-pack", data=body, auth=info.auth, headers={
            "Content-Type": "application/x-git-upload-pack-request",
            "Accept": "application/x-git-upload-pack-result"}) as resp:
        response = resp.read()
    pack = extract_pack(response, sideband)
    explain(f"POST {info.base_url}/git-upload-pack: sent {len(wants)} 'want' + {len(haves)} 'have' "
            f"line(s) + 'done'; received a {len(pack):,}-byte packfile (side-band demultiplexed)")
    return pack


def extract_pack(response: bytes, sideband: bool) -> bytes:
    if not sideband:
        start = response.find(b"PACK")
        if start < 0:
            raise GitError("server sent no packfile")
        return response[start:]
    pack = demux_sideband(response)
    if not pack:
        raise GitError("server sent no packfile")
    return pack
