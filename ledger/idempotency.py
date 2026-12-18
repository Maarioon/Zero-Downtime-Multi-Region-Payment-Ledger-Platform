"""Idempotency store. Production uses DynamoDB PutItem with attribute_not_exists(pk)."""
from __future__ import annotations


class IdempotencyStore:
    def __init__(self):
        self._items: dict[str, dict] = {}

    def begin(self, key: str) -> bool:
        """True if this caller owns the key (first writer wins)."""
        if key in self._items:
            return False
        self._items[key] = {"status": "IN_PROGRESS", "result": None}
        return True

    def complete(self, key: str, result: dict) -> None:
        self._items[key] = {"status": "DONE", "result": result}

    def get(self, key: str):
        return self._items.get(key)
