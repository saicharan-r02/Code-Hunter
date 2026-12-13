"""Embeddings: turning a piece of code into numbers that capture what it looks like and does.

Two interchangeable embedders (both follow LangChain's ``Embeddings`` interface, ``embed_documents`` /
``embed_query``):

* ``HashingEmbedder``: works offline with no model at all. It hashes identifier words and the *shape* of the
  code (keywords, operators, identifiers/numbers/strings made anonymous) into a fixed-size vector, so a copy
  with renamed variables still lands next to the original.
* an Ollama model (``nomic-embed-text`` by default) through ``langchain-ollama``: a real semantic embedding,
  which also finds code that does the same thing written differently.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

from .settings import Settings, ensure_local_url

_TOKEN = re.compile(r"""[A-Za-z_]\w*|\d[\w.]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`[^`]*`|==|!=|<=|>=|&&|\|\||=>|->|::|\S""")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_KEYWORDS = {"def", "class", "return", "if", "else", "elif", "for", "while", "try", "except", "finally", "with", "as",
             "import", "from", "in", "is", "not", "and", "or", "lambda", "yield", "raise", "pass", "break", "continue",
             "function", "var", "let", "const", "new", "this", "switch", "case", "catch", "throw", "async", "await",
             "public", "private", "static", "void", "int", "func", "fn", "match", "None", "True", "False", "null"}


class HashingEmbedder:
    """Deterministic, dependency-free embeddings (feature hashing)."""

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.name = f"hash-{dim}"
        self.default_similarity = 0.9

    @staticmethod
    def _sign_index(feature: str, dim: int) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode(), digest_size=5).digest()
        return int.from_bytes(digest[:4], "big") % dim, 1.0 if digest[4] & 1 else -1.0

    def _features(self, text: str) -> Counter:
        feats: Counter = Counter()
        shape: list[str] = []
        for tok in _TOKEN.findall(text):
            if tok[0].isalpha() or tok[0] == "_":
                if tok in _KEYWORDS:
                    shape.append(tok)
                else:
                    shape.append("ID")
                    for word in _WORDS.findall(tok):
                        feats["w:" + word.lower()] += 0.5          # what things are called
            elif tok[0].isdigit():
                shape.append("NUM")
            elif tok[0] in "\"'`":
                shape.append("STR")
            else:
                shape.append(tok)
        for n in (1, 2, 3):                                        # what the code looks like
            for i in range(len(shape) - n + 1):
                feats["s%d:" % n + " ".join(shape[i:i + n])] += 1.0
        return feats

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feature, count in self._features(text).items():
            idx, sign = self._sign_index(feature, self.dim)
            vec[idx] += sign * (1.0 + math.log(count)) if count >= 1 else sign * count
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class LangChainEmbedder:
    """Wraps any LangChain ``Embeddings`` (OllamaEmbeddings in practice) with a name, size and batching."""

    def __init__(self, inner, name: str, default_similarity: float = 0.82, batch: int = 16):
        self.inner, self.name, self.default_similarity, self.batch = inner, name, default_similarity, batch
        self.dim = len(inner.embed_query("def probe(): pass"))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            out.extend(self.inner.embed_documents(texts[i:i + self.batch]))
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.inner.embed_query(text)


def ollama_reachable(url: str, timeout: float = 1.5) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def make_embedder(settings: Settings | None = None):
    """The embedder to use: Ollama when asked for (or when ``auto`` finds it running), otherwise hashing."""
    s = settings or Settings.from_env()
    want = s.embeddings
    if want == "hash":
        return HashingEmbedder()
    ensure_local_url(s.ollama_url, s.allow_remote)
    if want == "auto" and not ollama_reachable(s.ollama_url):
        return HashingEmbedder()
    from langchain_ollama import OllamaEmbeddings                  # imported lazily: it is an optional extra
    try:
        return LangChainEmbedder(OllamaEmbeddings(model=s.embed_model, base_url=s.ollama_url), f"ollama:{s.embed_model}")
    except Exception:
        if want == "ollama":
            raise
        return HashingEmbedder()
