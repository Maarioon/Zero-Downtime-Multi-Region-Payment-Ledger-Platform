import pytest

from ledger.failover import measure
from ledger.idempotency import IdempotencyStore
from ledger.ledger import Ledger, LedgerError, settle, submit_payment


def test_replay_posts_once():
    store, q, led = IdempotencyStore(), [], Ledger()
    first = submit_payment(store, q, "k1", "alice", "shop", 500)
    for _ in range(99):
        assert submit_payment(store, q, "k1", "alice", "shop", 500)["status"] == "replayed"
    assert first["status"] == "accepted" and len(q) == 1
    assert settle(led, q) == 1
    assert led.balance("shop") == 500 and led.balance("alice") == -500


def test_worker_redelivery_does_not_double_post():
    led = Ledger()
    job = {"txn_id": "t", "payer": "a", "payee": "b", "amount": 10}
    assert settle(led, [dict(job)]) == 1
    assert settle(led, [dict(job)]) == 0
    assert led.balance("b") == 10


def test_ledger_always_balances():
    led = Ledger()
    led.post("t1", [("a", -30), ("b", 20), ("fees", 10)])
    assert sum(a for _, _, a in led.entries) == 0
    with pytest.raises(LedgerError):
        led.post("t2", [("a", -30), ("b", 20)])


def test_invalid_amount():
    with pytest.raises(LedgerError):
        submit_payment(IdempotencyStore(), [], "k", "a", "b", 0)


def test_failover_measure():
    samples = [(0, True), (10, True), (12, False), (30, False), (55, True), (60, True)]
    r = measure(fault_at=11, healthy_samples=samples, lag_samples_s=[0.1, 0.4, 0.2])
    assert r == {"rto_s": 43.0, "rpo_s": 0.4, "rto_ok": True, "rpo_ok": True}
    slow = measure(11, [(12, False), (90, True)], [1.5])
    assert not slow["rto_ok"] and not slow["rpo_ok"]
