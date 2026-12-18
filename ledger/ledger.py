"""Double-entry ledger. Amounts are integer minor units; every transaction must sum to zero."""
from __future__ import annotations

from .idempotency import IdempotencyStore


class LedgerError(ValueError):
    pass


class Ledger:
    def __init__(self):
        self.entries: list[tuple[str, str, int]] = []   # (txn_id, account, amount)
        self._txns: set[str] = set()

    def post(self, txn_id: str, lines: list[tuple[str, int]]) -> bool:
        """Atomically post a balanced transaction. Returns False for a duplicate txn_id (safe redelivery)."""
        if txn_id in self._txns:
            return False
        if sum(a for _, a in lines) != 0 or len(lines) < 2:
            raise LedgerError("transaction does not balance")
        self.entries.extend((txn_id, acc, amt) for acc, amt in lines)
        self._txns.add(txn_id)
        return True

    def balance(self, account: str) -> int:
        return sum(a for _, acc, a in self.entries if acc == account)


def submit_payment(store: IdempotencyStore, queue: list, key: str, payer: str, payee: str, amount: int) -> dict:
    if amount <= 0:
        raise LedgerError("amount must be positive")
    if not store.begin(key):
        existing = store.get(key)
        return {"status": "replayed", "result": existing["result"]}
    job = {"txn_id": key, "payer": payer, "payee": payee, "amount": amount}
    queue.append(job)
    store.complete(key, {"txn_id": key, "accepted": True})
    return {"status": "accepted", "result": {"txn_id": key, "accepted": True}}


def settle(ledger: Ledger, queue: list) -> int:
    n = 0
    while queue:
        j = queue.pop(0)
        if ledger.post(j["txn_id"], [(j["payer"], -j["amount"]), (j["payee"], j["amount"])]):
            n += 1
    return n
