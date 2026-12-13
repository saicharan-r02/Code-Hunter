"""The local language model: LangChain's ``ChatOllama`` talking to an Ollama server on your own machine.

If no model is reachable, ``make_chat_model`` returns ``None`` and CodeHunter keeps working with its rule-based
reviewer. The server address is checked first: a model server on the public internet is refused, so source code
never leaves your machine or private network unless you explicitly allow it.
"""

from __future__ import annotations

import json
import re
import urllib.request

from .settings import Settings, ensure_local_url


def ollama_models(url: str, timeout: float = 1.5) -> list[str] | None:
    """Names of the models the server has pulled, or None if it is not reachable."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=timeout) as r:
            return [m.get("name", "") for m in json.load(r).get("models", [])]
    except Exception:
        return None


def has_model(models: list[str], wanted: str) -> bool:
    return any(m == wanted or (":" not in wanted and m.split(":")[0] == wanted) for m in models)


def make_chat_model(settings: Settings | None = None):
    """A LangChain chat model, or None for offline mode."""
    s = settings or Settings.from_env()
    if s.llm == "offline":
        return None
    ensure_local_url(s.ollama_url, s.allow_remote)
    if s.llm == "auto":
        models = ollama_models(s.ollama_url)
        if models is None or not has_model(models, s.chat_model):
            return None
    from langchain_ollama import ChatOllama                       # an optional extra: pip install -e '.[ai]'
    return ChatOllama(model=s.chat_model, base_url=s.ollama_url, temperature=0, format="json", num_ctx=8192,
                      client_kwargs={"timeout": 180})


def model_label(llm) -> str:
    if llm is None:
        return "offline"
    return "model:" + str(getattr(llm, "model", None) or getattr(llm, "model_name", None) or type(llm).__name__)


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def extract_json(text: str):
    """Pull the first JSON object out of a model reply (tolerates code fences and chatter around it)."""
    if not isinstance(text, str):
        return None
    for candidate in [m for m in _FENCE.findall(text)] + [text]:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            try:
                value = json.loads(candidate[start:end + 1])
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return None


def ask_json(llm, system: str, user: str) -> tuple[dict | None, str]:
    """One round trip. Returns (parsed JSON or None, error text or '')."""
    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        reply = llm.invoke([SystemMessage(content=system), HumanMessage(content=user)])
    except Exception as exc:                                       # a model that is down must not break the review
        return None, f"{type(exc).__name__}: {exc}"[:300]
    content = reply.content if hasattr(reply, "content") else reply
    if isinstance(content, list):
        content = "".join(p if isinstance(p, str) else p.get("text", "") for p in content)
    parsed = extract_json(content)
    return parsed, "" if parsed is not None else "the model did not return valid JSON"
