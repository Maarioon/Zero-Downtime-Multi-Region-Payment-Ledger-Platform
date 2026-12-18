"""RTO / RPO measurement from experiment evidence."""
from __future__ import annotations


def measure(fault_at: float, healthy_samples: list[tuple[float, bool]], lag_samples_s: list[float]) -> dict:
    """healthy_samples: (timestamp, serving_ok) from the synthetic canary; lag in seconds from Aurora replica lag."""
    recovered = next((t for t, ok in sorted(healthy_samples) if t >= fault_at and ok), None)
    if recovered is None:
        raise ValueError("service never recovered in the observation window")
    # RTO counts from the first failure after the fault to the first success after it
    first_fail = next((t for t, ok in sorted(healthy_samples) if t >= fault_at and not ok), fault_at)
    rto = recovered - first_fail if first_fail < recovered else 0.0
    rpo = max(lag_samples_s) if lag_samples_s else 0.0
    return {"rto_s": round(rto, 1), "rpo_s": round(rpo, 3), "rto_ok": rto < 60, "rpo_ok": rpo < 1.0}
