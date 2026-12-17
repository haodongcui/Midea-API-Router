from __future__ import annotations

import hashlib
import re

SAFE_TOOL_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
MAX_TOOL_NAME_LENGTH = 64


class ToolNameMapper:
    def __init__(self) -> None:
        self._to_flat: dict[tuple[str | None, str], str] = {}
        self._from_flat: dict[str, tuple[str, str | None]] = {}
        self._used: set[str] = set()

    def flatten(self, name: str, namespace: str | None = None) -> str:
        key = (namespace, name)
        existing = self._to_flat.get(key)
        if existing:
            return existing

        raw_name = f"{namespace}__{name}" if namespace else name
        sanitized = SAFE_TOOL_CHARS.sub("_", raw_name).strip("_") or "tool"
        candidate = sanitized[:MAX_TOOL_NAME_LENGTH]
        if candidate in self._used:
            digest = hashlib.sha1(
                f"{namespace or ''}:{name}".encode("utf-8")
            ).hexdigest()[:8]
            prefix_length = MAX_TOOL_NAME_LENGTH - len(digest) - 1
            candidate = f"{sanitized[:prefix_length]}_{digest}"
        self._used.add(candidate)
        self._to_flat[key] = candidate
        self._from_flat[candidate] = (name, namespace)
        return candidate

    def lookup_flat(self, name: str, namespace: str | None = None) -> str:
        return self.flatten(name, namespace)

    def unflatten(self, flat_name: str) -> tuple[str, str | None]:
        return self._from_flat.get(flat_name, (flat_name, None))
