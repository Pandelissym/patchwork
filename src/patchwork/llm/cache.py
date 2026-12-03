"""A provider-agnostic response cache around any ``LLMClient`` (ADR 0015).

The key is a hash of everything that determines the answer: messages, model, tools, settings and
a ``salt``. Re-running an interrupted experiment replays identical calls from disk instead of
billing them again. Experiments pass a different salt per repeat, because two repeats of the
same arm must stay independent samples; with a shared key the second would just replay the first.

A hit returns the stored response unchanged, including its recorded ``usage``, so reported cost
is what the run would cost without the cache. ``saved_usd`` counts what hits avoided billing.
Failures are never cached, and an unreadable cache entry is treated as a miss and counted.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from patchwork.llm.base import LLMClient, LLMResponse, Message


def request_key(
    messages: Sequence[Message],
    *,
    model: str,
    tools: Sequence[dict[str, Any]] | None,
    settings: dict[str, Any],
    salt: str = "",
) -> str:
    payload = {
        "salt": salt,
        "model": model,
        "messages": [m.model_dump(mode="json") for m in messages],
        "tools": list(tools) if tools else None,
        "settings": settings,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


class CachingLLM:
    def __init__(self, inner: LLMClient, cache_dir: Path, *, salt: str = "") -> None:
        self.inner = inner
        self.dir = Path(cache_dir)
        self.salt = salt
        self.hits = 0
        self.misses = 0
        self.corrupt = 0
        self.store_failures = 0
        self.saved_usd = 0.0

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / f"{key}.json"

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: Sequence[dict[str, Any]] | None = None,
        **settings: Any,
    ) -> LLMResponse:
        key = request_key(messages, model=model, tools=tools, settings=settings, salt=self.salt)
        path = self._path(key)
        try:
            cached = LLMResponse.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except OSError, ValueError:  # truncated or hand-edited entry: refetch and overwrite
            self.corrupt += 1
        else:
            self.hits += 1
            self.saved_usd += cached.usage.cost_usd
            return cached
        resp = self.inner.complete(messages, model=model, tools=tools, **settings)
        self.misses += 1
        try:
            self._store(path, resp)
        except OSError:  # never lose a response that was already paid for
            self.store_failures += 1
        return resp

    def _store(self, path: Path, resp: LLMResponse) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(resp.model_dump_json(), encoding="utf-8")
        os.replace(tmp, path)  # atomic: an interrupted write never leaves a half entry
